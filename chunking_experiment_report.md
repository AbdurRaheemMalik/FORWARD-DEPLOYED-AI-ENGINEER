# Chunking Experiment

Exercise 4.2.2. Input: `data/processed/documents.jsonl` from 4.2.1 (13 documents, 166 sections). Run: `python -m src.rag.chunking`. Two runs produce identical outputs.

## Configurations

| | Baseline | Structure-aware |
|---|---|---|
| Method | Fixed token windows inside each section | One chunk per heading section; split at paragraph boundaries only above 200 tokens |
| Size | 64 tokens | Up to 200 tokens |
| Overlap | 16 tokens | None |
| Chunks | 193 | 166 |

Both strategies:
- A token is a whitespace-separated word.
- `chunk_id` is `c` + the chunk's position in its document, so IDs are deterministic.
- Every chunk keeps the document metadata (`source_id`, `title`, `document_type`, `category`, `version`, `effective_date`, `status`, `access_label`, `filename`, `checksum`, `ingestion_date`) plus `section_title`, `sequence` and `text`.

## Locked queries

The supplied `chunking_experiment_cases.json`, run unchanged against both strategies:

| Case | Query | Expected source | Expected section |
|---|---|---|---|
| CH-001 | When is supervisor approval required? | KB-002 | 3. Financial Redress Thresholds |
| CH-002 | What evidence is needed for a fee complaint? | KB-003 | 2. Required Intake Fields |
| CH-003 | When should suspected account takeover be escalated? | KB-004 | 4. Security Escalation Indicators |

## Retrieval evidence

**Validation:** both strategies pass every check.

| Check | Baseline | Structure-aware |
|---|---|---|
| Duplicate IDs | 0 | 0 |
| Broken source lineage | 0 | 0 |
| Empty chunks | 0 | 0 |
| Excessive size (> 200 tokens) | 0 | 0 |

**Relevant chunk presence:** BM25 keyword ranking over `title`, `section_title` and `text`, with top 5.

| Case | Baseline: chunks holding expected section | Baseline: rank | Structure-aware: chunks holding expected section | Structure-aware: rank |
|---|---|---|---|---|
| CH-001 | 3 | 11 | 1 | 9 |
| CH-002 | 1 | 47 | 1 | 45 |
| CH-003 | 1 | 49 | 1 | 42 |
| **In top 5** | | **0 / 3** | | **0 / 3** |

## Failure analysis

**Baseline splits the CH-001 answer into three chunks.** KB-002 §3 is a threshold table. Fixed windows cut it mid-row:
- one chunk ends "Supervisor approval before communication or action. | Evidence, calculation,";
- the next starts "System must not auto-apply. CAD 1,000.01–10,000.00 …", with no table header;
- the "Policy exception requested" row ends up in a different chunk from the thresholds it is an exception to.

Structure-aware keeps the whole table, exception row included, in one chunk.

**Neither strategy puts the expected section in the top 5.**
- **CH-001:** KB-009 FAQ-005, titled "When is supervisor approval required?", outranks the KB-002 table because it repeats the query's words.
- **CH-002 and CH-003:** the expected sections share almost no words with the queries. KB-004 §4 never says "account takeover", and KB-003 §2 never says "evidence".

Keyword ranking cannot close that gap.

## Selected strategy

**Structure-aware**, written to `data/processed/chunks_selected.jsonl` for 4.3.1.

Selection rule: the most cases with the relevant chunk in the top 5, and on a tie, the lower total rank.
- Top-5 hits tie at 0/3.
- Total rank is 96 for structure-aware against 107 for baseline. Structure-aware ranks the expected section higher in all three cases.

Trade-offs:
- **Structure-aware:**
  - each chunk is one whole section, so conditions, table rows and exceptions stay together;
  - it produces 27 fewer chunks;
  - but chunk sizes vary (8 to 190 tokens), so a long section gives broader context.
- **Baseline:** uniform size, but it cuts sections mid-row.

## Limitations

- **The evidence is weak.** Neither strategy reaches the top 5, so the choice rests on rank alone. Repeat the spot test once 4.3.1 adds embeddings.
- **Only three cases.**
- **Tokens are approximate.** They are whitespace words, not embedding-model tokens.
- **The 200-token split was never triggered.** No section is longer than 190 tokens.
- **FAQ entries outrank authoritative policy** for exact-wording questions (KB-GUIDE §2: an FAQ "does not override policy").
- **The spot test does not filter by `status` or `access_label`.** That happens at query time (spec RAG-SRC-04, RAG-ACC-01).
