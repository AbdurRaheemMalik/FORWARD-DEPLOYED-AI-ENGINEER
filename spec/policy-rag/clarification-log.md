# Clarification Log — Complaint Policy RAG

Answers to the template `rag_clarification_questions.md`, plus questions raised while writing [spec.md](spec.md).

**Sources:** contract v2.2.0 (`openapi_contract.yaml`: `/policy/query`, `/policy/answer` and their schemas) and the Week 3 API. **Status:** `Resolved` = answered from a supplied source; `Open` = needs a coach decision or a document not yet available.

## Template questions

| ID | Question | Answer | Source | Status | Spec |
|---|---|---|---|---|---|
| CL-01 | Which documents are approved? | Documents in the supplied corpus (`01_Current_Approved_Policies` to `05_Manifests_and_Guides`) whose manifest marks them current and approved. Types: Policy, Playbook, Guide, FAQ, Casebook, Bulletin. Superseded versions are excluded. The exact list is CL-07. | Contract `PolicyQueryRequest.filters.document_type`; `/policy/query` description | Resolved (rule); Open (inventory) | RAG-SRC-01–05 |
| CL-02 | Which metadata is mandatory? | `evidence_ref`, `source_id`, `title`, `version`, `effective_date`, `access_label`, `chunk_id`, `text`, `score`. `document_type` recommended. Whether `section` is also mandatory is CL-13. | Contract `PolicyEvidence.required` | Resolved | RAG-META-01 |
| CL-03 | What forms a valid citation? | `evidence_ref` of a chunk retrieved for this request, with the same `source_id` and `version`, and a `quote` that is an exact substring of its text. One bad citation withholds the whole answer. | Contract `/policy/answer` description, `PolicyCitation` | Resolved | RAG-CIT-01–05 |
| CL-04 | What should happen when evidence is insufficient? | Abstain without calling the AI API: fixed abstain text, `supported: false`, `citations: []`, reason in `limitations`, HTTP 200. Conflicting evidence also abstains and lists both refs. | Contract `/policy/answer` description and `abstained` example; BR-024, BR-026 | Resolved | RAG-ABS-01–05 |
| CL-05 | Which access labels may each role retrieve? | Analyst: `Internal`. Supervisor: `Internal` and `Restricted`. An agent gets what its role gets. Filtered chunks appear only as counts. | Contract `/policy/query` ("Restricted documents are returned to Supervisors only"), `filtered_out` | Resolved | RAG-ACC-01–04 |
| CL-06 | How are superseded versions handled? | Never returned (e.g. `KB-001-OLD`); counted in `filtered_out.superseded`. Only the version in force on `effective_on` (default today) is returned. | Contract `/policy/query` description, `filters.effective_on` | Resolved | RAG-SRC-04–05 |

## Raised while writing the spec

| ID | Question | Proposed answer / why it matters | Status | Spec |
|---|---|---|---|---|
| CL-07 | What is the exact document inventory (ids, titles, versions, labels)? | The supporting-document folders were not available while writing. Needed for the fixture corpus and AC-06/AC-08 test data. | **Open** | RAG-SRC-01 |
| CL-08 | What is the relevance threshold for "sufficient"? | The contract says "above the threshold" without a value. It is a tuning choice, so it belongs in the plan once measured, but the coach should agree the method (fixed value vs. calibrated on the evaluation set). | **Open** | RAG-ABS-01 |
| CL-09 | Which `complaint_id` format applies on `/policy/query`? | The contract uses `^CP[0-9]{5}$`; this project's Week 3 API uses `CMP` + 3 digits. Proposed: follow the project's format, as the Week 3 routes do, and note it in the README. | **Open** | §7.1 |
| CL-10 | May an agent (`X-Actor-Type: agent`) call `/policy/answer`? | The contract says agents use `search_policy`, "not this route", but does not state a refusal code. Proposed: 403 `FORBIDDEN_ROLE`. | **Open** | §3, §8 |
| CL-11 | What evaluation set and targets prove retrieval quality? | Proposed: at least 20 answerable questions with expected `source_id`, and at least 10 unanswerable ones (one per RAG-SAFE row). Targets: hit rate in top 5 ≥ 90%, abstention 100%, citation validity 100%. | **Open** | AC-14–16 |
| CL-12 | What is the latency target? | Proposed p95 ≤ 2 s for `/policy/query` on the local corpus; `/policy/answer` excludes AI API time. | **Open** | NFR-02 |
| CL-13 | Is `section` mandatory metadata? | Some reference material lists `section`; the contract's `PolicyEvidence` does not. Proposed: optional, contract wins. | **Open** | RAG-META-01 |
| CL-14 | When a Bulletin and a KB document disagree (e.g. `BUL-2026-01` thresholds), which wins? | Either "newer Bulletin overrides" or "surface both as conflicting". Proposed: treat as `conflicting_evidence` unless the manifest records an explicit override. | **Open** | RAG-ABS-01, RAG-ABS-03 |
| CL-15 | Is an FAQ authoritative, or only a pointer to a KB section? | The contract example adds a limitation when an FAQ points to a KB section that was not retrieved. Proposed: FAQs may be cited, and a missing authoritative section is listed in `limitations`. | **Open** | RAG-ABS-05 |
| CL-16 | What counts as "two sources disagree"? | Needed to test `conflicting_evidence`. The reference service never returns it, so the trigger must be defined or simulated. Proposed: simulated in tests only until defined. | **Open** | RAG-ABS-01, AC-11 |
