"""vector_index_acceptance_tests.json, offline: a fake replaces the AI API call."""
import json

import pytest

from src.rag.embedding_service import build_index, validate_index
from src.rag.vector_store import VectorStore

CONFIG = {"dimensions": None, "batch_size": 2, "normalize": True}


def fake_embed(texts, config):
    return [[float(len(t)), 1.0] for t in texts], 5 * len(texts)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr("src.rag.embedding_service.time.sleep", lambda s: None)
    chunks = tmp_path / "chunks.jsonl"
    chunks.write_text("".join(json.dumps({"chunk_id": f"c{i:03d}", "source_id": "KB-001", "version": "3.0",
                                          "access_label": "Internal", "text": "x" * i}) + "\n"
                              for i in range(1, 6)))
    return VectorStore(tmp_path / "chroma_db"), chunks


def test_vector_count_matches_chunks_and_all_have_source_id(setup):
    store, chunks = setup
    build_index(CONFIG, store, fake_embed, chunks)
    report = validate_index(store, chunks)
    assert report["passed"] and report["vectors"] == 5


def test_retry_and_rebuild_have_no_duplicates(setup):
    store, chunks = setup
    calls = []

    def flaky(texts, config):   # first call fails, the retry succeeds
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError
        return fake_embed(texts, config)

    run = build_index(CONFIG, store, flaky, chunks)
    build_index(CONFIG, store, fake_embed, chunks)   # full rebuild
    assert run["batches"][0]["attempts"] == 2
    assert validate_index(store, chunks)["acceptance_tests"]["rebuild_has_no_duplicates"]
    assert len(store.records()) == 5
