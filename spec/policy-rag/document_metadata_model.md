# Metadata Model

## Document fields

| Field | Description |
|---|---|
| `source_id` | Unique document identifier; used for citation and filtering |
| `title` | Document title; human-readable citation |
| `document_type` | Document classification used by the retrieval filter |
| `category` | Subject or business category, distinct from document type |
| `version` | Document version; current-version logic |
| `effective_date` | Date the document becomes active |
| `status` | Approved / Superseded; authority filtering |
| `access_label` | Internal, Restricted; authorization |
| `filename` | Physical file name |
| `checksum` | Detects document changes, even when the version number wasn't updated (SHA256 hash) |
| `ingestion_date` | Date added to KB |

## Chunk fields

| Field | Description |
|---|---|
| `chunk_id` | Unique chunk identifier |
| `source_id` | Original document ID |
| `version` | Source version |
| `section_title` | Document heading; passage-level citation |
| `sequence` | Position in document |
| `access_label` | Security label |
| `text` | Chunk content |

Example:

```json
{
  "chunk_id": "c003",
  "source_id": "KB-002",
  "version": "2.1",
  "section_title": "3. Financial Redress Thresholds",
  "sequence": 3,
  "access_label": "Restricted"
}
```

## Validation rules

Documents:
- `source_id` cannot be empty
- `source_id` must be unique
- `version` is mandatory
- `effective_date` must be a valid date (`YYYY-MM-DD`)
- `document_type` must be `Policy`, `Playbook`, `Guide`, `FAQ`, `Casebook` or `Bulletin`
- `status` must be `Approved` or `Superseded`
- `access_label` must be `Internal` or `Restricted`
- `filename` must exist
- `checksum` must be generated

Chunks:
- `chunk_id`, `source_id`, `version`, `access_label` and `text` cannot be empty
- `chunk_id` is `c` + 3 digits; `evidence_ref` = `source_id` + `#` + `chunk_id` (e.g. `KB-003#c004`)
- The same chunk keeps the same `evidence_ref` when the same version is re-ingested
- Every chunk traces to one source and section

## Access filtering

| Filter | Field | Rule |
|---|---|---|
| Document type | `document_type` | In `filters.document_type`, when given |
| Effective version | `status`, `effective_date` | `status = Approved` and in force on `filters.effective_on` (default today); superseded versions such as `KB-001-OLD` are never returned |
| Access label | `access_label` | `access_label == user_access_level`: Analyst sees `Internal`; Supervisor sees `Internal` and `Restricted` |
| Source | `source_id` | In `filters.source_ids`, when given |

## Citation mapping

Each chunk maps to its source document (`source_id`, `title`, `version`) and section (`section_title`), so the result can be cited:

| Citation element | Field |
|---|---|
| Evidence reference | `source_id` + `#` + `chunk_id` |
| Document | `title` |
| Version | `version` |
| Section | `section_title` |

Example source: Escalation, Approval and Decision Authority Standard v2.1, Section: 3. Financial Redress Thresholds [KB-002#c003]
