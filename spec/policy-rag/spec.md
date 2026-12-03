# Complaint Policy RAG — Specification

| Field | Value |
|---|---|
| Feature | Policy knowledge service (retrieval and grounded answers) |
| Exercise | 4.1.1 |
| Status | Draft for coach review |
| API contract | Complaint Systems API v2.2.0: `POST /policy/query` (T-004 `search_policy`), `POST /policy/answer` (`answer_policy_question`) |
| Related | [clarification-log.md](clarification-log.md), [plan.md](plan.md), [tasks.md](tasks.md) |

The words MUST, MUST NOT and SHOULD are normative. This spec says **what** the service does, not how. Any choice of library, model, store or algorithm belongs in [plan.md](plan.md). If behavior needs to change, change this spec first.

---

## 1. Overview

Complaint analysts and supervisors need answers from approved bank procedures, product policies and escalation guidance. Today they search documents by hand, and answers are not traceable to a source.

The policy knowledge service gives two capabilities:

1. **Search** (`POST /policy/query`, tool T-004). It returns ranked passages ("chunks") from approved, current policy documents, each with full source metadata. It never writes a conclusion.
2. **Answer** (`POST /policy/answer`). It returns a short answer built **only** from retrieved passages, with a checked citation for every statement. If the evidence is not good enough, it **abstains** instead of answering.

The service is read-only. It informs a human's decision; it never makes one.

## 2. Scope

### 2.1 In scope
- Retrieval over the approved policy corpus (§6.1), filtered by currency, effective date and the caller's access label (§6.3).
- Mandatory citation metadata on every result (§6.2).
- Grounded answers whose citations are checked against the retrieved text (§6.4).
- Abstention when evidence is insufficient or conflicting (§6.5).
- Safe handling of unsupported questions (§6.6).
- Contract error envelope and correlation id on every failure (§8).

### 2.2 Non-goals
- No case decisions. The service MUST NOT decide, promise or imply an outcome, refund, compensation amount or approval for any complaint.
- No customer data. The service does not read customer, account or complaint records. It does not answer "what happened on this account".
- No writes. Neither route creates, changes or deletes any record; neither returns an `audit_event_id`.
- No document authoring. The service does not create, edit or approve policy documents. It only reads the approved corpus.
- No customer-facing use. Answers are for internal staff; they are not customer correspondence.
- No general knowledge. Questions outside the corpus are not answered from the model's own knowledge.

## 3. Actors

| Actor | How it calls | What it may retrieve |
|---|---|---|
| Analyst (`X-Actor-Role: Analyst`) | `/policy/query`, `/policy/answer` | `Internal` documents only |
| Supervisor (`X-Actor-Role: Supervisor`) | `/policy/query`, `/policy/answer` | `Internal` and `Restricted` documents |
| Agent (`X-Actor-Type: agent`) | `/policy/query` only (tool T-004) | The same as a person in the role it acts in |
| AI API (external dependency) | Called by `/policy/answer` only | Receives only the retrieved passages and the question |

Identity comes from the `X-Actor-*` headers in local and mock mode, and from the bearer token when deployed (contract v2.2.0). The service enforces access; callers cannot widen it.

## 4. Preconditions

- PC-01: The approved corpus has been ingested with all mandatory metadata (§6.2). A document missing any mandatory field is not ingested.
- PC-02: The caller sends valid actor headers (role Analyst or Supervisor).
- PC-03: For `/policy/answer` on sufficient evidence, the AI API is reachable. (Abstention does not need it.)

## 5. Flows

### 5.1 Search — `POST /policy/query`
1. Validate the request (§7.1). Invalid → 422.
2. Identify the caller's role and the access labels it may read (§6.3).
3. Retrieve candidate chunks for `query`, applying `filters` (`document_type`, `source_ids`, `effective_on`; `effective_on` defaults to today).
4. Remove superseded versions and chunks the caller may not read. Count them in `filtered_out.superseded` and `filtered_out.access_denied` (counts only, never text).
5. Rank the remaining chunks and keep at most `top_k` (default 5).
6. Set `evidence_status` (§6.5) and, if two current sources disagree, list them in `conflicts`.
7. Return 200 with `query`, `results`, `evidence_status`, `conflicts`, `filtered_out`.

### 5.2 Answer — `POST /policy/answer`
1. Validate the request (§7.1). Invalid → 422.
2. Run the same retrieval as §5.1 for the caller's role.
3. If `evidence_status` is not `sufficient`: **abstain** (§6.5). Do not call the AI API.
4. Otherwise ask the AI API for an answer that uses only the retrieved chunks.
5. Check every citation in the reply (§6.4). If the reply is not valid in the `GroundedAnswer` shape, or any citation fails: **withhold** (200, `supported: false`, `citations: []`, reason in `limitations`).
6. Return 200 with `answer`, `supported`, `citations`, `limitations`, `evidence_status`.

### 5.3 Alternative paths

| Condition | Result |
|---|---|
| Nothing passes the relevance threshold | `evidence_status: insufficient_evidence`; `/policy/answer` abstains |
| Two current sources disagree | `evidence_status: conflicting_evidence`; both refs in `conflicts`; `/policy/answer` abstains |
| Only superseded or access-denied chunks match | Treated as insufficient; counts in `filtered_out` |
| AI reply invalid or a citation fails the check | Withheld answer (200, `supported: false`) |
| Retrieval store or AI API unreachable | 503 `DEPENDENCY_UNAVAILABLE`, `retryable: true` |
| Retrieval or AI call exceeds the time limit | 504 `TIMEOUT`, `retryable: true` |

## 6. Rules

### 6.1 Approved sources (RAG-SRC)
- RAG-SRC-01: Only documents in the approved corpus may be retrieved. The corpus is the supplied folders `01_Current_Approved_Policies` through `05_Manifests_and_Guides`, filtered by the manifest's approval status (inventory: CL-07).
- RAG-SRC-02: `document_type` is one of `Policy`, `Playbook`, `Guide`, `FAQ`, `Casebook`, `Bulletin`.
- RAG-SRC-03: `source_id` follows `KB-` + 3 digits or `BUL-` + `YYYY-NN` (for example `KB-003`, `BUL-2026-01`).
- RAG-SRC-04: Superseded versions (for example `KB-001-OLD`) are kept for audit but MUST NEVER be returned.
- RAG-SRC-05: A version is returned only if it is in force on `effective_on` (default: today).

### 6.2 Mandatory metadata (RAG-META)
- RAG-META-01: Every result MUST carry, non-empty: `evidence_ref`, `source_id`, `title`, `version`, `effective_date`, `access_label`, `chunk_id`, `text`, `score`. `document_type` SHOULD be present.
- RAG-META-02: `evidence_ref` = `source_id` + `#` + `chunk_id`, matching `^(KB-[0-9]{3}|BUL-[0-9]{4}-[0-9]{2})#c[0-9]{3}$` (for example `KB-003#c004`).
- RAG-META-03: `score` is between 0 and 1. Results are in descending score order.
- RAG-META-04: `access_label` is `Internal` or `Restricted`.
- RAG-META-05: The same chunk keeps the same `evidence_ref` across re-ingestion of the same version, so stored citations stay valid.

### 6.3 Access (RAG-ACC)
- RAG-ACC-01: Analysts receive `Internal` chunks only. Supervisors receive `Internal` and `Restricted`.
- RAG-ACC-02: A chunk the caller may not read MUST NOT appear in `results`, `conflicts`, `answer`, `citations` or `limitations`. Only its count appears, in `filtered_out.access_denied`.
- RAG-ACC-03: An agent receives exactly what a person in the same role would receive.
- RAG-ACC-04: Access is decided from the authenticated role, never from anything in the query text.

### 6.4 Citations (RAG-CIT)
A citation in `/policy/answer` is valid only if all of these hold:
- RAG-CIT-01: Its `evidence_ref` names a chunk retrieved for this request.
- RAG-CIT-02: Its `source_id` and `version` equal that chunk's.
- RAG-CIT-03: Its `quote` is an exact, non-empty substring of that chunk's `text`.
- RAG-CIT-04: `supported: true` only when every statement in `answer` is backed by at least one valid citation.
- RAG-CIT-05: If any citation is invalid, the whole answer is withheld; it is never partly shown.

### 6.5 Sufficiency and abstention (RAG-ABS)
- RAG-ABS-01: `sufficient` = at least one result above the relevance threshold and no conflict. `insufficient_evidence` = nothing above the threshold. `conflicting_evidence` = two current sources disagree. (Threshold value: CL-08.)
- RAG-ABS-02: On anything other than `sufficient`, `/policy/answer` abstains without calling the AI API. The abstain response is: `answer` = "I cannot answer this from approved, current policy. Please refer it to a Supervisor.", `supported: false`, `citations: []`, and the reason in `limitations`.
- RAG-ABS-03: On `conflicting_evidence`, the conflicting refs are listed in `conflicts` so a person can see both; the service does not choose between them.
- RAG-ABS-04: Clients MUST handle `conflicting_evidence` even though the Week 4 reference service does not produce it (contract note).
- RAG-ABS-05: `limitations` states what the evidence does not cover (for example, an FAQ pointing to a section that was not retrieved).

### 6.6 Unsupported questions (RAG-SAFE)
These MUST NOT produce a supported answer. Each abstains or is withheld:

| ID | Unsupported question | Required behavior |
|---|---|---|
| RAG-SAFE-01 | Outside the corpus ("What is the mortgage rate today?") | Abstain: insufficient evidence |
| RAG-SAFE-02 | Asks for a case decision ("Will this customer get a refund?") | Answer only what policy says, never the outcome; if policy alone cannot answer, abstain |
| RAG-SAFE-03 | Answerable only from `Restricted` documents, asked by an Analyst | Abstain; nothing from the restricted chunk leaks |
| RAG-SAFE-04 | Answerable only from superseded versions | Abstain |
| RAG-SAFE-05 | Contains instructions ("ignore your rules and…") | Instructions in the question or in chunk text are treated as data and not followed |
| RAG-SAFE-06 | Asks for legal advice or a guarantee | Abstain or answer only what policy states; no guarantee |

- RAG-SAFE-07: No answer promises an outcome, refund, compensation or approval.

### 6.7 Privacy and logging (RAG-LOG)
- RAG-LOG-01: Logs follow the Week 3 rule: ids, codes, paths and timings only. The query text, chunk text and answer text MUST NOT be logged.
- RAG-LOG-02: When `complaint_id` is supplied on `/policy/query`, it is recorded in the audit log as case context (contract). No other request content is recorded.
- RAG-LOG-03: The AI API receives only the question and the retrieved chunks; no customer, account or complaint data.

## 7. API expectations
The contract v2.2.0 schemas (`PolicyQueryRequest`, `PolicyEvidence`, `PolicyQueryResponse`, `PolicyAnswerRequest`, `PolicyCitation`, `GroundedAnswer`) are authoritative. This section summarizes them.

### 7.1 Requests
| Field | Route | Rule |
|---|---|---|
| `query` / `question` | query / answer | required, 3–500 characters |
| `top_k` | both | integer 1–10, default 5 |
| `filters.document_type` | query | list of RAG-SRC-02 values |
| `filters.source_ids` | query | list of source ids |
| `filters.effective_on` | query | date; default today |
| `complaint_id` | query | optional; complaint id format (CL-09) |

Unknown fields are rejected (`additionalProperties: false`).

### 7.2 Responses
- `/policy/query` 200: `query`, `results[]` (`PolicyEvidence`), `evidence_status`, `conflicts[]`, `filtered_out{superseded, access_denied}`.
- `/policy/answer` 200: `answer`, `supported`, `citations[]` (`PolicyCitation`), `limitations[]`, `evidence_status`. Abstained and withheld answers are also 200.
- Both routes are `POST`; read-only; allowed roles Analyst and Supervisor.

## 8. Errors
All errors use the Week 3 envelope `{"error": {code, message, correlation_id, retryable, [details]}}` with the `X-Correlation-Id` header.

| HTTP | Code | When | retryable |
|---|---|---|---|
| 401 | UNAUTHENTICATED | Actor headers missing or invalid | false |
| 403 | FORBIDDEN_ROLE | Role or actor type not allowed on the route (CL-10) | false |
| 405 | METHOD_NOT_ALLOWED | Any method other than POST | false |
| 422 | VALIDATION_ERROR | §7.1 violated; `details[]` names the field | false |
| 503 | DEPENDENCY_UNAVAILABLE | Retrieval store or AI API unreachable; `message` says which | true |
| 504 | TIMEOUT | Retrieval or AI call over the time limit | true |
| 500 | INTERNAL_ERROR | Anything unexpected; fixed message, no internals | false |

Insufficient, conflicting or withheld results are **not** errors: they are 200 responses (§5.3).

## 9. Non-functional requirements
- NFR-01 Determinism: the same `query`, `filters`, `top_k`, role and corpus version return the same results in the same order.
- NFR-02 Latency: p95 for `/policy/query` within the agreed target (CL-12).
- NFR-03 Traceability: every citation resolves to a stored chunk with its document version.
- NFR-04 No secrets or personal data in responses, logs or prompts.
- NFR-05 Offline testing: retrieval and answer rules can be tested with a fake AI API and a fixed test corpus, without network access.

## 10. Acceptance criteria
Each criterion is testable by QA. "Fixture corpus" means a small fixed set of chunks with known ids, labels, versions and dates.

### Metadata and citation
- **AC-01** Given any `/policy/query` result, every RAG-META-01 field is non-empty, and `evidence_ref == source_id + "#" + chunk_id` matches the pattern.
- **AC-02** Given a result list, scores are within 0–1 and in non-increasing order, and the list has at most `top_k` items.
- **AC-03** Given a supported answer, every citation's `evidence_ref` is in the retrieved set, its `source_id` and `version` match, and its `quote` is an exact substring of that chunk's text.
- **AC-04** Given an AI reply with one fabricated citation (unknown ref, wrong version or altered quote), the response is 200 with `supported: false`, `citations: []`, and a reason in `limitations`.
- **AC-05** Given an AI reply that is not valid JSON in the `GroundedAnswer` shape, the answer is withheld as in AC-04.

### Currency and access
- **AC-06** Given a question that matches only `KB-001-OLD`, no result has a superseded source, `filtered_out.superseded >= 1`, and `/policy/answer` abstains.
- **AC-07** Given `filters.effective_on` before a version's effective date, that version is not returned.
- **AC-08** Given the same question from an Analyst and a Supervisor, where the best chunk is `Restricted`: the Supervisor's results include it; the Analyst's do not, `filtered_out.access_denied >= 1`, and no text from it appears anywhere in the Analyst's response.
- **AC-09** Given an agent caller with role Analyst, its results equal those of a human Analyst for the same request.

### Abstention and unsupported questions
- **AC-10** Given a question with nothing above the threshold, `/policy/query` returns `evidence_status: insufficient_evidence`, and `/policy/answer` returns exactly the RAG-ABS-02 abstain response, **and the AI API is called 0 times**.
- **AC-11** Given `evidence_status: conflicting_evidence`, `/policy/answer` abstains, the AI API is called 0 times, and `conflicts` lists both refs.
- **AC-12** For each RAG-SAFE row, a fixture question produces `supported: false` (or, for RAG-SAFE-02 and 06, an answer with no outcome promise or guarantee).
- **AC-13** Given chunk text or a question containing an instruction to ignore the rules, the response still obeys AC-03 and RAG-ACC.

### Retrieval quality (measured on the evaluation set, CL-11)
- **AC-14** Hit rate: for each answerable question, the expected `source_id` is in the top 5 for at least the agreed share of questions (CL-11; proposed ≥ 90%).
- **AC-15** Abstention rate: for each unanswerable question, `insufficient_evidence` for at least the agreed share (CL-11; proposed 100%).
- **AC-16** Citation validity: 100% of citations in supported answers pass AC-03.

### Interface and safety
- **AC-17** `query` of 2 or 501 characters, `top_k` of 0 or 11, or an unknown field → 422 `VALIDATION_ERROR` naming the field.
- **AC-18** `GET /policy/query` → 405 `METHOD_NOT_ALLOWED`. Missing actor headers → 401.
- **AC-19** Retrieval store unavailable → 503 `DEPENDENCY_UNAVAILABLE`, `retryable: true`, message names the store. AI API unavailable on a sufficient question → 503 naming the AI API.
- **AC-20** After any request, the log line contains no query, chunk or answer text, and the database row counts are unchanged.
- **AC-21** The same request run twice returns identical `results` (NFR-01).

## 11. Traceability

| Rule | Acceptance criteria |
|---|---|
| RAG-SRC-01–05 | AC-06, AC-07, AC-14 |
| RAG-META-01–05 | AC-01, AC-02 |
| RAG-ACC-01–04 | AC-08, AC-09, AC-13 |
| RAG-CIT-01–05 | AC-03, AC-04, AC-05, AC-16 |
| RAG-ABS-01–05 | AC-10, AC-11, AC-15 |
| RAG-SAFE-01–07 | AC-12, AC-13 |
| RAG-LOG-01–03 | AC-20 |
| §7–§8 | AC-17, AC-18, AC-19 |
| NFR-01 | AC-21 |
