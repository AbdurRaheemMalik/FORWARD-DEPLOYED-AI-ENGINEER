"""POST /policy/query (T-004), offline: the real RetrievalService over a fake store.
Each test names the spec acceptance criterion it checks."""
import pytest
from fastapi.testclient import TestClient

from src.api.main import create_app
from src.rag.retrieval_service import RetrievalService
from src.services.complaint_service import ComplaintService
from tests.api.conftest import ANALYST, SUPERVISOR
from tests.fakes import FakeDB, fake_repositories


def chunk(ref, score, access_label="Internal", status="Approved", effective_date="2026-01-01"):
    source_id, chunk_id = ref.split("#")
    return score, {"id": ref, "text": f"text of {ref}", "metadata": {
        "source_id": source_id, "chunk_id": chunk_id, "title": "T", "document_type": "Policy",
        "version": "1.0", "effective_date": effective_date, "status": status,
        "access_label": access_label, "section_title": "1. S", "checksum": "leak bait"}}


CORPUS = [chunk("KB-002#c003", 0.90, access_label="Restricted"),
          chunk("KB-001-OLD#c001", 0.85, status="Superseded"),
          chunk("KB-001#c005", 0.80),
          chunk("KB-003#c001", 0.40)]   # below the threshold


class FakeStore:
    def __init__(self, hits=CORPUS, fail=False):
        self.hits, self.fail = hits, fail

    def count(self):
        if self.fail:
            raise ConnectionError
        return len(self.hits)

    def search(self, vector, top_k):
        return self.hits[:top_k]


@pytest.fixture
def make_client(store):
    def make(fake_store=None):
        db = FakeDB(store)
        retrieval = RetrievalService(fake_store or FakeStore(), embed_query=lambda q: [1.0])
        return TestClient(create_app(db=db, service=ComplaintService(db, fake_repositories(store)),
                                     retrieval=retrieval))
    return make


def query(client, headers=ANALYST, **body):
    return client.post("/policy/query", headers=headers, json={"query": "approval limits", **body})


def test_results_carry_contract_fields_only(make_client):            # AC-01, AC-02
    body = query(make_client()).json()
    assert body["evidence_status"] == "sufficient" and body["conflicts"] == []
    [result] = body["results"]
    assert result["evidence_ref"] == "KB-001#c005" and result["score"] == 0.8
    assert "checksum" not in result and "status" not in result


def test_access_comes_from_role(make_client):                        # AC-08, AC-09
    client = make_client()
    analyst = query(client).json()
    assert "KB-002#c003" not in str(analyst) and analyst["filtered_out"]["access_denied"] == 1
    agent = query(client, headers={**ANALYST, "X-Actor-Type": "agent"}).json()
    assert agent["results"] == analyst["results"]
    supervisor = query(client, headers=SUPERVISOR).json()
    assert [r["evidence_ref"] for r in supervisor["results"]] == ["KB-002#c003", "KB-001#c005"]


def test_superseded_never_returned_but_counted(make_client):         # AC-06
    body = query(make_client(), headers=SUPERVISOR).json()
    assert "KB-001-OLD" not in str(body["results"]) and body["filtered_out"]["superseded"] == 1


def test_filters(make_client):                                        # AC-07, §7.1
    client = make_client()
    assert query(client, filters={"source_ids": ["KB-003"]}).json()["results"] == []
    assert query(client, filters={"effective_on": "2025-12-31"}).json()["results"] == []


def test_no_match_is_insufficient_evidence(make_client):              # AC-10
    body = query(make_client(FakeStore(hits=[chunk("KB-003#c001", 0.40)]))).json()
    assert body["results"] == [] and body["evidence_status"] == "insufficient_evidence"


@pytest.mark.parametrize("body", [{"query": "ab"}, {"query": "x" * 501}, {"query": "   "},
                                  {"query": "abc", "top_k": 0}, {"query": "abc", "top_k": 11},
                                  {"query": "abc", "unknown": 1}])
def test_invalid_request_is_422(make_client, body):                   # AC-17
    response = make_client().post("/policy/query", headers=ANALYST, json=body)
    assert response.status_code == 422 and response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_method_and_headers(make_client):                             # AC-18
    client = make_client()
    assert client.get("/policy/query", headers=ANALYST).status_code == 405
    assert client.post("/policy/query", json={"query": "abc"}).status_code == 401


def test_store_down_is_503(make_client):                              # AC-19
    response = query(make_client(FakeStore(fail=True)))
    error = response.json()["error"]
    assert response.status_code == 503 and error["code"] == "DEPENDENCY_UNAVAILABLE"
    assert error["retryable"] is True and "retrieval store" in error["message"]
