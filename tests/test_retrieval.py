"""Exercise 4.3.2: retrieval and failure tests, offline. A fake store returns fixed scores."""
import pytest

from src.rag.retrieval_service import RetrievalService, VectorStoreUnavailable


def chunk(ref, score, document_type="Policy", status="Approved", access_label="Internal", text="complaint"):
    return score, {"id": ref, "text": text, "metadata": {
        "source_id": ref.split("#")[0], "section_title": "1. S", "document_type": document_type,
        "status": status, "effective_date": "2026-01-01", "access_label": access_label}}


CORPUS = [
    chunk("KB-002#c003", 0.90, access_label="Restricted"),
    chunk("KB-001-OLD#c001", 0.85, status="Superseded"),
    chunk("KB-001#c005", 0.80),
    chunk("KB-009#c007", 0.75, document_type="FAQ", text="supervisor approval required"),
]


class FakeStore:
    def __init__(self, hits=CORPUS, fail=False):
        self.hits, self.fail = hits, fail

    def count(self):
        if self.fail:
            raise ConnectionError
        return len(self.hits)

    def search(self, vector, top_k):
        return self.hits[:top_k]


def search(query="complaint", store=None, **kwargs):
    return RetrievalService(store or FakeStore(), embed_query=lambda q: [1.0]).search(query, **kwargs)


def refs(results):
    return [r["evidence_ref"] for r in results]


# Step 1
def test_returns_text_score_and_metadata():
    [result] = search(top_k=1)
    assert result["text"] and result["score"] == 0.8 and result["metadata"]["source_id"] == "KB-001"


# Step 2
def test_document_type_effective_version_and_access_label_filters():
    assert refs(search(filters={"document_type": ["FAQ"]})) == ["KB-009#c007"]
    assert "KB-001-OLD#c001" not in refs(search(filters={"access_label": "Restricted"}))   # superseded
    assert "KB-002#c003" not in refs(search())                                             # Internal user
    assert "KB-002#c003" in refs(search(filters={"access_label": "Restricted"}))           # Restricted user


# Step 3
def test_reranking_is_optional_and_keeps_original_score():
    assert all("rerank_score" not in r for r in search("supervisor approval required"))
    top = search("supervisor approval required", rerank=True)[0]
    assert top["evidence_ref"] == "KB-009#c007" and top["score"] == 0.75 and top["rerank_score"] > 0.75


# Step 4
def test_empty_query():
    with pytest.raises(ValueError):
        search("")


def test_no_matches_is_safe():
    assert search(store=FakeStore(hits=[chunk("KB-003#c001", 0.40)])) == []


def test_unavailable_vector_store():
    with pytest.raises(VectorStoreUnavailable):
        search(store=FakeStore(fail=True))
