"""Retrieval service (Exercise 4.3.2). Contract: docs/retrieval_contract.md.

One command (writes retrieval_sample_results.json):  python -m src.rag.retrieval_service
"""
import json
import re
import sys
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

from src.rag.embedding_service import CONFIG, INDEX, embed
from src.rag.vector_store import VectorStore

# Below this cosine score a chunk is not a match, so "no matches" can happen (Step 4).
# Measured: relevant questions 0.75-0.81, out-of-corpus 0.59-0.62.
RELEVANCE_THRESHOLD = 0.70
# document_metadata_model.md, Access filtering: access_label == user_access_level.
VISIBLE_LABELS = {"Internal": {"Internal"}, "Restricted": {"Internal", "Restricted"}}
TEST_SET = Path("data/raw/supporting_documents/Test_Data/retrieval_test_set.json")
SAMPLE_RESULTS = Path("retrieval_sample_results.json")


class VectorStoreUnavailable(Exception):
    pass


class RetrievalService:
    def __init__(self, store, embed_query):
        self.store, self.embed_query = store, embed_query

    # Step 1: query and top_k in; text, score and metadata out.
    def search(self, query, top_k=5, filters=None, rerank=False):
        return self.retrieve(query, top_k, filters, rerank)["results"]

    def retrieve(self, query, top_k=5, filters=None, rerank=False):
        """search() plus what POST /policy/query returns (spec §5.1): filtered_out counts
        and evidence_status."""
        if not query or not query.strip():
            raise ValueError("query is empty")
        try:
            # Rank every chunk, so filtering cannot leave fewer than top_k by accident.
            hits = self.store.search(self.embed_query(query), self.store.count())
        except Exception as exc:
            raise VectorStoreUnavailable("vector store or embedding API unavailable") from exc

        # Step 2: filters, by the metadata model's field names.
        filters = filters or {}
        effective_on = filters.get("effective_on") or date.today().isoformat()
        visible = VISIBLE_LABELS[filters.get("access_label", "Internal")]
        results, filtered_out = [], {"superseded": 0, "access_denied": 0}
        for score, r in hits:
            m = r["metadata"]
            if (score < RELEVANCE_THRESHOLD                                   # not a match
                    or m["document_type"] not in filters.get("document_type", [m["document_type"]])
                    or m["source_id"] not in filters.get("source_ids", [m["source_id"]])):
                continue
            if m["status"] != "Approved":            # RAG-SRC-04, e.g. KB-001-OLD
                filtered_out["superseded"] += 1
            elif m["effective_date"] > effective_on:  # RAG-SRC-05: not in force yet
                continue
            elif m["access_label"] not in visible:   # RAG-ACC-02: counted, never shown
                filtered_out["access_denied"] += 1
            else:
                results.append({"evidence_ref": r["id"], "text": r["text"], "score": round(score, 4),
                                "metadata": m})

        if rerank:
            results = rerank_results(query, results)
        results = results[:top_k]
        return {"results": results, "filtered_out": filtered_out,
                # RAG-ABS-01. Conflict detection is undefined (CL-16), so conflicts is always empty.
                "evidence_status": "sufficient" if results else "insufficient_evidence",
                "conflicts": []}


# Step 3: deterministic fallback reranker; "score" is kept, "rerank_score" is added.
def rerank_results(query, results):
    """rerank_score = mean of the semantic score and the share of the query's words
    (over 3 letters) that appear in the chunk's section title and text."""
    def words(text):
        return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 3}

    asked = words(query)
    for r in results:
        found = asked & words(f"{r['metadata']['section_title']} {r['text']}")
        r["rerank_score"] = round((r["score"] + len(found) / max(len(asked), 1)) / 2, 4)
    return sorted(results, key=lambda r: -r["rerank_score"])


def default_service():
    load_dotenv()
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    return RetrievalService(VectorStore(INDEX), lambda q: embed([q], config)[0][0])


def main():
    """retrieval_sample_results.json: each test case without and with reranking, and the
    rank of the expected source in each, so reranking is measurable."""
    service = default_service()
    samples = []
    for case in json.loads(TEST_SET.read_text(encoding="utf-8")):
        sample = {"case": case}
        for run in ("baseline", "reranked"):
            results = service.search(case["query"], filters=case["filter"], rerank=run == "reranked")
            sample[f"{run}_expected_source_rank"] = next(
                (i for i, r in enumerate(results, 1) if r["metadata"]["source_id"] in case["expected_source_ids"]), None)
            # Chunk text left out: it is course material; look it up by evidence_ref.
            sample[run] = [{k: v for k, v in r.items() if k != "text"} for r in results]
        samples.append(sample)
    SAMPLE_RESULTS.write_text(json.dumps(samples, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for s in samples:
        print(s["case"]["case_id"], s["baseline_expected_source_rank"], s["reranked_expected_source_rank"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
