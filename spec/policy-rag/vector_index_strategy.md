# Vector Index Strategy

## Vector Index

Purpose: Semantic similarity search against chunk embeddings.

Indexed fields:
- `text`

## Text Index

Purpose: Keyword search.

Indexed fields:
- `title`
- `section_title`

## Metadata Index

Purpose: Filtering and compliance.

Indexed fields:
- `source_id`
- `version`
- `effective_date`
- `status`
- `access_label`
- `document_type`

## Filtering Rules

Filters required by the spec, using the same field names as the metadata model and retrieval contract:

| Filter | Field | Rule |
|---|---|---|
| Document type | `document_type` | In `filters.document_type`, when given |
| Effective version | `status`, `effective_date` | `status = Approved` and in force on `filters.effective_on` (default today); superseded versions such as `KB-001-OLD` are never returned |
| Access label | `access_label` | `access_label == user_access_level`: Analyst sees `Internal`; Supervisor sees `Internal` and `Restricted` |
| Source | `source_id` | In `filters.source_ids`, when given |

## Citation Requirements

Every retrieved chunk must show:

| Question | Field |
|---|---|
| Which document was used? | `source_id`, `title` |
| Which section of that document? | `section_title` |
| Which version of the document? | `version`, `effective_date` |
| Was the user allowed to access that document? | `access_label` |

Example source: Escalation, Approval and Decision Authority Standard v2.1, Section: 3. Financial Redress Thresholds [KB-002#c003]
