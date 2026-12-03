# Tasks — Complaint Policy RAG

Each task can be built and reviewed on its own. "Done when" lists the acceptance criteria from [spec.md](spec.md) §10 that must pass. Build order follows [plan.md](plan.md) §4.

| ID | Task | Spec | Depends on | Done when |
|---|---|---|---|---|
| T-01 | Fixture corpus and evaluation set | §6.1, §6.6, §10 | none | Fixture chunks cover Internal, Restricted, superseded and two effective dates; evaluation set has ≥ 20 answerable and ≥ 10 unanswerable questions (CL-11) |
| T-02 | Ingestion with metadata validation | RAG-SRC-01–04, RAG-META-01–05, PC-01 | T-01 | AC-01; a document missing a mandatory field is rejected; re-ingesting the same version keeps the same `evidence_ref`s |
| T-03 | Retrieval: currency, effective date and ranking | §5.1, RAG-SRC-04–05, RAG-META-03 | T-02 | AC-02, AC-06, AC-07, AC-21 |
| T-04 | Retrieval: access labels and `filtered_out` | RAG-ACC-01–04 | T-03 | AC-08, AC-09 |
| T-05 | Evidence status | RAG-ABS-01, RAG-ABS-03–04 | T-03 | `insufficient_evidence` and `conflicting_evidence` (simulated, CL-16) returned as specified |
| T-06 | `POST /policy/query` route and schemas | §7, §8 | T-04, T-05 | AC-17, AC-18, AC-19 (store down), AC-20 |
| T-07 | Citation checker | RAG-CIT-01–05 | T-01 | AC-03, AC-04 (unit level, without the route) |
| T-08 | Answer service with abstention | §5.2, RAG-ABS-02, RAG-ABS-05, RAG-SAFE | T-05, T-07 | AC-05, AC-10, AC-11, AC-12, AC-13, with the fake AI client called 0 times on abstention |
| T-09 | `POST /policy/answer` route | §7, §8, CL-10 | T-06, T-08 | AC-18, AC-19 (AI API down), AC-20 |
| T-10 | Evaluation run and threshold | AC-14–16, CL-08, CL-11 | T-06, T-08 | Evaluation results committed; targets met; chosen threshold recorded in plan.md |
