"""Embedding and vector index pipeline (Exercise 4.3.1).

One command:  python -m src.rag.embedding_service
"""
import json
import math
import os
import sys
import time
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

from src.rag.vector_store import VectorStore

CONFIG = Path("embedding_config.json")
CHUNKS = Path("data/processed/chunks_selected.jsonl")   # selected chunks (4.2.2)
INDEX = Path("chroma_db")   # Chroma persistent storage
RUN_LOG = Path("embedding_run_log.json")
VALIDATION = Path("vector_index_validation.json")
MAX_RETRIES = 3
# Chunk fields that cannot be empty (document_metadata_model.md, Validation rules).
REQUIRED = ("chunk_id", "source_id", "version", "access_label")


# Step 1: the embedding model; endpoint, key and model name come only from .env.
def embed(texts, config):
    """(vectors in input order, tokens used)."""
    body = {"model": os.environ["AI_EMBEDDING_MODEL"], "input": texts}
    if config["dimensions"]:
        body["dimensions"] = config["dimensions"]
    request = urllib.request.Request(
        os.environ["AI_API_BASE_URL"].rstrip("/") + "/embeddings", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {os.environ['AI_API_KEY']}"})
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.load(response)
    # Vectors come back in input order; Gemini sends no "index" and no "usage".
    return [d["embedding"] for d in payload["data"]], (payload.get("usage") or {}).get("total_tokens")


def embed_with_retry(texts, config, embed_fn):
    """(vectors, tokens, attempts). Retries a failed batch, then gives up."""
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            return (*embed_fn(texts, config), attempt)
        except Exception:
            if attempt == MAX_RETRIES:
                raise
            # Gemini free tier: 100 texts per minute (166 chunks need two minutes),
            # so wait 30s then 60s to reach the next minute's quota.
            time.sleep(30 * attempt)


def normalize(vector):
    norm = math.sqrt(sum(x * x for x in vector))
    return [x / norm for x in vector]


def load_chunks(path=CHUNKS):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line]


# Steps 2, 3 and 5: embed in batches, rebuild the index, record batch size, duration and usage.
def build_index(config, store, embed_fn=embed, chunks_path=CHUNKS):
    """A batch is kept only once it succeeds, and the index is rebuilt whole at the end,
    so neither a retry nor a rerun duplicates a record."""
    chunks, size, records, batches = load_chunks(chunks_path), config["batch_size"], [], []
    started = time.perf_counter()
    for i in range(0, len(chunks), size):
        batch, t0 = chunks[i:i + size], time.perf_counter()
        vectors, tokens, attempts = embed_with_retry([c["text"] for c in batch], config, embed_fn)
        for chunk, vector in zip(batch, vectors):
            records.append({"id": f"{chunk['source_id']}#{chunk['chunk_id']}",   # evidence_ref
                            "vector": normalize(vector) if config["normalize"] else vector,
                            "text": chunk["text"],
                            "metadata": {k: v for k, v in chunk.items() if k != "text"}})
        batches.append({"size": len(batch), "attempts": attempts, "tokens": tokens,
                        "duration_ms": round((time.perf_counter() - t0) * 1000)})
    store.rebuild(records)
    return {"batch_size": size, "total_duration_ms": round((time.perf_counter() - started) * 1000),
            # None = the API reported no usage (Gemini doesn't).
            "total_tokens": sum(b["tokens"] for b in batches) if all(b["tokens"] for b in batches) else None,
            "batches": batches}


# Step 4: vector count, dimensions, metadata completeness and the acceptance tests.
def validate_index(store, chunks_path=CHUNKS):
    expected, records = len(load_chunks(chunks_path)), store.records()
    ids = [r["id"] for r in records]
    dimensions = sorted({len(r["vector"]) for r in records})
    missing = [r["id"] for r in records if not r["text"] or not all(r["metadata"].get(f) for f in REQUIRED)]
    tests = {   # vector_index_acceptance_tests.json
        "vector_count_matches_chunks": len(records) == expected,
        "all_vectors_have_source_id": all(r["metadata"].get("source_id") for r in records),
        "rebuild_has_no_duplicates": len(ids) == len(set(ids)),
    }
    return {"chunks": expected, "vectors": len(records), "dimensions": dimensions,
            "records_missing_metadata": missing, "acceptance_tests": tests,
            "passed": all(tests.values()) and len(dimensions) == 1 and not missing}


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def main():
    load_dotenv()
    config, store = json.loads(CONFIG.read_text(encoding="utf-8")), VectorStore(INDEX)
    write_json(RUN_LOG, build_index(config, store))
    report = validate_index(store)
    write_json(VALIDATION, report)
    print(f"vectors={report['vectors']} chunks={report['chunks']} passed={report['passed']}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
