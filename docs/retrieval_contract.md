# Retrieval Contract

Exercise 4.3.2. Exercise 4.4.1 uses this contract unchanged.

```python
from src.rag.retrieval_service import default_service
results = default_service().search(query, top_k=5, filters=None, rerank=False)
```

## Input

| Field | Type | Rule |
|---|---|---|
| `query` | string | Required, not empty |
| `top_k` | integer | Maximum results; default 5 |
| `filters.document_type` | list | `Policy`, `Playbook`, `Guide`, `FAQ`, `Casebook`, `Bulletin`; optional |
| `filters.source_ids` | list | e.g. `["KB-003"]`; optional |
| `filters.effective_on` | `YYYY-MM-DD` | Only versions in force that day; default today |
| `filters.access_label` | `Internal` \| `Restricted` | The user's access level; default `Internal` |
| `rerank` | bool | Default `false` |

Field names and rules come from [document_metadata_model.md](../spec/policy-rag/document_metadata_model.md), Access filtering:

| Filter | Rule |
|---|---|
| Effective version | `status == "Approved"` and `effective_date <= effective_on`; superseded versions such as `KB-001-OLD` are never returned |
| Access label | `Internal` sees `Internal`; `Restricted` sees `Internal` and `Restricted` |
| Document type, source id | Kept only if listed, when given |

## Output

A list, best first, at most `top_k` items:

```json
[
  {
    "evidence_ref": "KB-002#c004",
    "text": "…",
    "score": 0.7638,
    "rerank_score": 0.5819,
    "metadata": {
      "source_id": "KB-002", "title": "Escalation, Approval and Decision Authority Standard",
      "document_type": "Policy", "version": "2.1", "effective_date": "2026-02-15",
      "status": "Approved", "access_label": "Restricted", "chunk_id": "c004",
      "section_title": "…", "sequence": 4, "category": "General",
      "filename": "…", "checksum": "…", "ingestion_date": "…"
    }
  }
]
```

| Field | Meaning |
|---|---|
| `evidence_ref` | `source_id#chunk_id`; cite with this |
| `score` | Cosine similarity of query and chunk. Always the original score |
| `rerank_score` | Only when `rerank=true`; results are then ordered by it |
| `metadata` | All approved metadata stored with the chunk in 4.3.1 |

**No matches:** a chunk only matches if `score >= 0.70`. Measured on the Gemini index: relevant questions 0.75–0.81, out-of-corpus 0.59–0.62. If nothing matches, the result is `[]`, never an error; 4.4.1 must not answer from an empty list.

## Reranking

Optional deterministic fallback: `rerank_score = (score + share of query words over 3 letters found in the section title and text) / 2`. Measured on `retrieval_test_set.json` (`retrieval_sample_results.json`): the expected source is rank 1 for both cases without reranking; with it RET-001 stays 1 and RET-002 drops to 4, so it is **off by default**.

## Errors

| Exception | When |
|---|---|
| `ValueError` | `query` is empty |
| `VectorStoreUnavailable` | The vector store or the embedding API cannot be reached |

## HTTP route: `POST /policy/query` (T-004 `search_policy`)

Wraps `retrieve()`, which is `search()` plus spec §5.1's extra fields. Schemas follow contract v2.2.0 (`PolicyQueryRequest`, `PolicyEvidence`, `PolicyQueryResponse`).

- **Access** comes from the `X-Actor-Role` header, never the body: Analyst → `Internal`, Supervisor → `Restricted`. An agent gets what its role gets.
- **Request:** `query` (3–500 characters, not only spaces), `top_k` (1–10, default 5), `filters` {`document_type`, `source_ids`, `effective_on`}, `complaint_id` (optional). Unknown fields → 422.
- **200:** `query`, `evidence_status`, `results[]` (contract fields only), `conflicts[]`, `filtered_out{superseded, access_denied}`.
  - `evidence_status` is `sufficient` if any result passes, otherwise `insufficient_evidence`.
  - `filtered_out` counts relevant chunks removed as superseded or access-denied: counts only, never text.
  - `conflicts` is always `[]`: "two sources disagree" is not defined yet (CL-16).
- **Errors:** 401 (actor headers), 405 (not POST), 422 (validation), 503 `DEPENDENCY_UNAVAILABLE` "Policy retrieval store unavailable." (`VectorStoreUnavailable`).
