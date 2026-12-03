# Implementation Plan — Complaint Policy RAG

This plan says how to build [spec.md].

## 1. Approach
Extend the existing Week 3 FastAPI app rather than building a separate service. The policy routes reuse what Week 3 already proved:
- the app factory (`create_app(db=..., service=...)`) for swapping fakes in tests;
- `get_actor` for roles and the 401;
- the error envelope, correlation id and JSON logging from Exercise 3.3.2;
- the layering: router → service → repository, with no rules in the router.

## 2. Components

| Component | Location (proposed) | Responsibility | Spec |
|---|---|---|---|
| Ingestion | `src/policy/ingest.py` | Read the approved corpus and manifest, split into chunks, reject documents missing mandatory metadata, store chunks with stable `chunk_id`s | RAG-SRC, RAG-META, PC-01 |
| Chunk store | `src/policy/store.py` | Persist chunks and metadata; query by text plus filters | RAG-META-05 |
| Retrieval service | `src/policy/retrieval.py` | Filter (approved, current, effective date, access label), rank, cut to `top_k`, set `evidence_status`, count `filtered_out` | §5.1, RAG-ACC, RAG-ABS-01 |
| Citation checker | `src/policy/citations.py` | Validate every citation against the retrieved chunks | RAG-CIT |
| Answer service | `src/policy/answer.py` | Abstain without the AI API when not sufficient; otherwise call it, parse, check, withhold on failure | §5.2, RAG-ABS-02 |
| AI client | `src/policy/ai_client.py` | Thin wrapper over the AI API; a fake in tests | NFR-05 |
| Router and schemas | `src/api/routers/policy.py`, `src/api/schemas.py` | Contract request/response models and the two POST routes | §7 |

## 3. Technical decisions (to confirm in Exercise 4.1.2+)
- **Retrieval method:** start with keyword (BM25-style) ranking, which is deterministic and needs no network (NFR-01, NFR-05). Add embeddings only if the evaluation set misses the AC-14 target.
- **Store:** a table in the project database, so tests use the same savepoint pattern as Week 3.
- **Score:** normalize to 0–1 so the threshold (CL-08) is comparable across queries.
- **Threshold:** calibrate on the evaluation set (CL-11); record the chosen value here once agreed.
- **AI output:** request JSON in the `GroundedAnswer` shape; anything that fails parsing is withheld (AC-05).

## 4. Delivery order
1. Fixture corpus and evaluation set (unblocks every test).
2. Ingestion with metadata validation.
3. Retrieval with filters and `filtered_out`.
4. `/policy/query` route.
5. Citation checker.
6. Answer service with abstention and the fake AI client.
7. `/policy/answer` route.
8. Evaluation run and threshold calibration.

Steps 1–4 deliver tool T-004 for the agent; steps 5–7 deliver the answer route.

## 5. Test strategy

| Level | What | How |
|---|---|---|
| Unit | Filters, ranking order, `evidence_status`, citation checker, abstention | Fixture corpus, fake AI client; no network |
| API | Validation, 401/403/405/422/503/504, envelope, logging | `TestClient` with fakes, as in Week 3 |
| Integration | Ingestion and retrieval against the real store | Savepoint-and-rollback fixtures from Week 3 |
| Evaluation | AC-14–16 | Script over the evaluation set; results committed as evidence |

The AI API is never called in unit or API tests. AC-10 and AC-11 assert the fake was called 0 times.

## 6. Risks

| Risk | Mitigation |
|---|---|
| Document inventory unknown (CL-07) | Build against a fixture corpus first; swap in the real corpus when available |
| Threshold too strict or too loose | Calibrate on the evaluation set; keep it in config |
| AI paraphrases instead of quoting | Exact-substring check withholds it (RAG-CIT-03) |
| Prompt injection in chunks | Chunks passed as data; citations still checked; access enforced before the AI call |
| Restricted text leaking to Analysts | Filter before ranking and before the AI call; AC-08 checks the whole response |

## 7. Quality gates
- Every task in [tasks.md](tasks.md) is done only when its acceptance criteria pass.
- Full test suite green; Week 3 tests still pass.
- Evaluation results meet the agreed targets (CL-11).
- No open clarification blocks a shipped behavior; open items are listed in the PR.
