"""Chunking strategies (Exercise 4.2.2).

One command:  python -m src.rag.chunking

1. Baseline: fixed token windows (BASELINE_SIZE tokens, BASELINE_OVERLAP overlap).
2. Structure-aware: one chunk per heading section, split at paragraph boundaries only
   if a section exceeds MAX_TOKENS.
3. Validate: unique IDs, source lineage, empty chunks, excessive size.
4. Retrieval spot test with the supplied queries: relevant chunk presence.
5. Select the strategy with the better retrieval evidence; write
   data/processed/chunks_baseline.jsonl and data/processed/chunks_selected.jsonl.

Reads data/processed/documents.jsonl (4.2.1). Tokens are whitespace-separated words.
"""
import json
import math
import re
from collections import Counter
from pathlib import Path

DOCUMENTS = Path("data/processed/documents.jsonl")
CASES = Path("data/raw/supporting_documents/Test_Data/chunking_experiment_cases.json")
BASELINE_OUT = Path("data/processed/chunks_baseline.jsonl")
SELECTED_OUT = Path("data/processed/chunks_selected.jsonl")

BASELINE_SIZE = 64      # tokens per baseline chunk
BASELINE_OVERLAP = 16   # tokens repeated from the previous baseline chunk
MAX_TOKENS = 200        # structure-aware limit; also the "excessive size" threshold
TOP_K = 5               # spec: top_k default

# Document metadata copied onto every chunk, so metadata survives chunking.
DOCUMENT_FIELDS = ("source_id", "title", "document_type", "category", "version",
                   "effective_date", "status", "access_label", "filename", "checksum",
                   "ingestion_date")


def make_chunk(document, sequence, section_title, text):
    """Document metadata + chunk fields. chunk_id is the position in the document,
    so it is deterministic."""
    chunk = {field: document[field] for field in DOCUMENT_FIELDS}
    chunk.update({"chunk_id": f"c{sequence:03d}", "section_title": section_title,
                  "sequence": sequence, "text": text})
    return chunk


# ---------- Step 1: baseline ----------

def baseline_chunks(document):
    """Fixed windows of BASELINE_SIZE tokens overlapping by BASELINE_OVERLAP, inside each
    section (so section_title stays true), ignoring paragraph and table-row boundaries."""
    chunks = []
    for section in document["chunks"]:
        words = section["text"].split()
        for start in range(0, max(len(words) - BASELINE_OVERLAP, 1), BASELINE_SIZE - BASELINE_OVERLAP):
            chunks.append(make_chunk(document, len(chunks) + 1, section["section_title"],
                                     " ".join(words[start:start + BASELINE_SIZE])))
    return chunks


# ---------- Step 2: structure-aware ----------

def structure_chunks(document):
    """One chunk per heading section, so a section's conditions, table rows and exceptions
    stay together. A section over MAX_TOKENS is split at paragraph boundaries."""
    chunks = []
    for section in document["chunks"]:
        current = []
        for paragraph in section["text"].split("\n"):
            if current and len(" ".join(current + [paragraph]).split()) > MAX_TOKENS:
                chunks.append(make_chunk(document, len(chunks) + 1, section["section_title"], "\n".join(current)))
                current = []
            current.append(paragraph)
        chunks.append(make_chunk(document, len(chunks) + 1, section["section_title"], "\n".join(current)))
    return chunks


# ---------- Step 3: validate ----------

def validate(chunks, documents):
    """Unique IDs, source lineage, empty chunks and excessive size (lists the failures)."""
    sections = {(d["source_id"], d["version"], s["section_title"]) for d in documents for s in d["chunks"]}
    ids = Counter((c["source_id"], c["version"], c["chunk_id"]) for c in chunks)
    ref = lambda c: f"{c['source_id']}#{c['chunk_id']}"
    return {
        "chunks": len(chunks),
        "duplicate_ids": [f"{s}#{c}" for (s, _v, c), n in ids.items() if n > 1],
        "broken_lineage": [ref(c) for c in chunks
                           if (c["source_id"], c["version"], c["section_title"]) not in sections],
        "empty": [ref(c) for c in chunks if not c["text"].strip()],
        "excessive_size": [ref(c) for c in chunks if len(c["text"].split()) > MAX_TOKENS],
    }


# ---------- Step 4: retrieval spot test ----------

def _terms(text):
    return re.findall(r"[a-z0-9]+", text.lower())


def rank(chunks, query, k1=1.5, b=0.75):
    """BM25 keyword ranking over title, section_title and text. BM25 adjusts for chunk
    length, so the strategy with longer chunks is not favoured just for being longer."""
    docs = [_terms(f"{c['title']} {c['section_title']} {c['text']}") for c in chunks]
    avg, n = sum(map(len, docs)) / len(docs), len(docs)
    df = Counter(t for d in docs for t in set(d))

    def score(d):
        tf = Counter(d)
        return sum(math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                   * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * len(d) / avg))
                   for t in _terms(query) if t in tf)

    order = sorted(range(n), key=lambda i: (-score(docs[i]), i))
    return [chunks[i] for i in order]


def spot_test(chunks, cases):
    """Per case: how many chunks hold the expected section, the rank of the first one,
    and whether it is in the top TOP_K."""
    results = []
    for case in cases:
        expected = (case["expected_source"], case["expected_section"])
        ranked = rank(chunks, case["query"])
        position = next(i + 1 for i, c in enumerate(ranked) if (c["source_id"], c["section_title"]) == expected)
        results.append({
            "case_id": case["case_id"],
            "section_chunks": sum((c["source_id"], c["section_title"]) == expected for c in chunks),
            "rank": position,
            "in_top_k": position <= TOP_K,
            "top_k": [f"{c['source_id']}#{c['chunk_id']} {c['section_title']}" for c in ranked[:TOP_K]],
        })
    return results


# ---------- Step 5: select ----------

def select(measured):
    """Most cases with the relevant chunk in the top TOP_K; tie -> lower total rank."""
    return min(measured, key=lambda name: (-sum(r["in_top_k"] for r in measured[name]["spot_test"]),
                                           sum(r["rank"] for r in measured[name]["spot_test"])))


def write_jsonl(path, chunks):
    path.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in chunks), encoding="utf-8")


def main():
    documents = [json.loads(line) for line in DOCUMENTS.read_text(encoding="utf-8").splitlines()]
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    chunks, measured = {}, {}
    for name, strategy in (("baseline", baseline_chunks), ("structure_aware", structure_chunks)):
        chunks[name] = [c for d in documents for c in strategy(d)]
        measured[name] = {"validation": validate(chunks[name], documents),
                          "spot_test": spot_test(chunks[name], cases)}
    selected = select(measured)
    write_jsonl(BASELINE_OUT, chunks["baseline"])
    write_jsonl(SELECTED_OUT, chunks[selected])
    print(json.dumps({"measured": measured, "selected": selected}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
