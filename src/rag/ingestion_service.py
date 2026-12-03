"""Policy document ingestion (Exercise 4.2.1).

One command:  python -m src.rag.ingestion_service

1. Load manifest and files: reject missing, duplicate or unlisted files.
2. Extract headings, sections and paragraphs; preserve source and section identity.
3. Create document and pre-chunk records matching the approved schema
   (spec/policy-rag/document_metadata_model.md); calculate checksum/version evidence.
4. Record accepted, rejected and warning counts in ingestion_run_log.json.

Exercise 4.2.2 consumes data/processed/documents.jsonl and must not re-read raw files.
"""
import csv
import hashlib
import json
import re
import sys
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
import xml.etree.ElementTree as ET

from src.logging_config import configure_logging, get_logger

SOURCE_ROOT = Path("data/raw/supporting_documents")      # Supporting Documents
MANIFEST_RELPATH = Path("05_Manifests_and_Guides/knowledge_base_manifest.csv")
INVENTORY = Path("spec/policy-rag/knowledge_base_inventory.csv")   # category (4.1.2)
OUTPUT = Path("data/processed/documents.jsonl")
RUN_LOG = Path("ingestion_run_log.json")

MANIFEST_COLUMNS = ("source_id", "title", "document_type", "version",
                    "effective_date", "access_label", "status", "relative_path")

# Allowed values: document_metadata_model.md, Validation rules.
DOCUMENT_TYPES = ("Policy", "Playbook", "Guide", "FAQ", "Casebook", "Bulletin")
STATUSES = ("Approved", "Superseded")
ACCESS_LABELS = ("Internal", "Restricted")

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
HEADING_STYLES = ("Heading1", "Heading2")


class IngestionError(Exception):
    """The run cannot start (no manifest, or manifest columns missing)."""


@dataclass
class RunResult:
    records: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


# ---------- Step 1: load manifest and files ----------

def load_manifest(path):
    """Manifest rows as dicts, each with its CSV line number for error messages."""
    if not path.is_file():
        raise IngestionError(f"Manifest not found: {path}. Add knowledge_base_manifest.csv.")
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = [c for c in MANIFEST_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise IngestionError(f"Manifest is missing column(s): {', '.join(missing)}.")
        return [{**{k: (v or "").strip() for k, v in row.items() if k}, "_line": n}
                for n, row in enumerate(reader, start=2)]


def validate_row(row):
    """Validation rules from the metadata model, as actionable messages."""
    where = f"manifest line {row['_line']}"
    errors = []
    if not row["source_id"]:
        errors.append(f"source_id cannot be empty ({where}).")
    if not row["version"]:
        errors.append(f"version is mandatory ({where}).")
    try:
        date.fromisoformat(row["effective_date"])
    except ValueError:
        errors.append(f"effective_date '{row['effective_date']}' must be a valid date YYYY-MM-DD ({where}).")
    for name, allowed in (("document_type", DOCUMENT_TYPES), ("status", STATUSES),
                          ("access_label", ACCESS_LABELS)):
        if row[name] not in allowed:
            errors.append(f"{name} '{row[name]}' must be one of {', '.join(allowed)} ({where}).")
    return errors


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def unlisted_files(root, listed):
    """.docx files under Supporting Documents that no manifest row lists."""
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*.docx")
                  if p.resolve() not in listed)


# ---------- Step 2: extract structured content ----------

def _text(element):
    """Text of a paragraph or table cell, whitespace cleaned; wording unchanged."""
    raw = "".join(node.text or "" for node in element.iter(W + "t"))
    return re.sub(r"\s+", " ", raw).strip()


def _style(paragraph):
    style = paragraph.find(f"{W}pPr/{W}pStyle")
    return style.get(W + "val") if style is not None else None


def extract_docx(path):
    """(version in the file's header table, sections [(heading, [paragraphs])]).

    Every heading starts a section; paragraphs and table rows belong to the heading
    above them, so each section keeps one source and one heading.
    """
    with zipfile.ZipFile(path) as z:
        body = ET.fromstring(z.read("word/document.xml")).find(W + "body")
    version, sections = None, []
    for element in body:
        if element.tag == W + "p":
            text = _text(element)
            if not text:
                continue
            if _style(element) in HEADING_STYLES:
                sections.append((text, []))
            elif sections:
                sections[-1][1].append(text)
        elif element.tag == W + "tbl":
            for tr in element.findall(W + "tr"):
                cells = [_text(tc) for tc in tr.findall(W + "tc")]
                if not any(cells):
                    continue
                if sections:
                    sections[-1][1].append(" | ".join(cells))
                elif len(cells) == 2 and cells[0] == "Version":
                    version = cells[1]
    return version, sections


# ---------- Step 3: apply metadata ----------

def load_categories(path):
    """category by source_id from the 4.1.2 inventory (the manifest has no category)."""
    if not path.is_file():
        return {}
    with path.open(newline="", encoding="utf-8") as f:
        return {r["source_id"]: r.get("category", "") for r in csv.DictReader(f)}


def previous_ingestion_dates(path):
    """ingestion_date of each unchanged (source_id, version, checksum) from the last
    run, so a rerun produces consistent records."""
    dates = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                dates[(r["source_id"], r["version"], r["checksum"])] = r["ingestion_date"]
    return dates


def build_record(row, category, checksum, ingestion_date, sections):
    """Document record with its pre-chunk records (one per section with text)."""
    chunks = []
    for heading, paragraphs in sections:
        if not paragraphs:
            continue
        sequence = len(chunks) + 1
        chunks.append({
            "chunk_id": f"c{sequence:03d}",
            "source_id": row["source_id"],
            "version": row["version"],
            "section_title": heading,
            "sequence": sequence,
            "access_label": row["access_label"],
            "text": "\n".join(paragraphs),
        })
    return {
        "source_id": row["source_id"],
        "title": row["title"],
        "document_type": row["document_type"],
        "category": category,
        "version": row["version"],
        "effective_date": row["effective_date"],
        "status": row["status"],
        "access_label": row["access_label"],
        "filename": row["relative_path"],
        "checksum": checksum,
        "ingestion_date": ingestion_date,
        "chunks": chunks,
    }


# ---------- Step 4: one-command run with logging ----------

class IngestionService:
    def __init__(self, source_root=SOURCE_ROOT, inventory=INVENTORY, output=OUTPUT,
                 run_log=RUN_LOG, today=None, logger=None):
        self.root = Path(source_root)
        self.inventory = Path(inventory)
        self.output = Path(output)
        self.run_log = Path(run_log)
        self.today = today or date.today().isoformat()
        self.log = logger or get_logger()

    def run(self):
        rows = load_manifest(self.root / MANIFEST_RELPATH)
        categories = load_categories(self.inventory)
        known_dates = previous_ingestion_dates(self.output)
        result = RunResult()
        seen_ids, seen_paths, seen_checksums, listed = {}, {}, {}, set()

        for row in rows:
            sid, rel = row["source_id"], row["relative_path"]

            def reject(reason):
                result.rejected.append({"source_id": sid or None, "file": rel or None, "reason": reason})
                self.log.warning(f"rejected {sid or rel}: {reason}")

            path = (self.root / rel).resolve() if rel else None
            if path:
                listed.add(path)

            if sid and sid in seen_ids:
                reject(f"duplicate source_id: already on manifest line {seen_ids[sid]}. "
                       f"Remove one row or give it a unique source_id.")
                continue
            if rel and rel in seen_paths:
                reject(f"duplicate file: same path already on manifest line {seen_paths[rel]}.")
                continue
            seen_ids.setdefault(sid, row["_line"])
            seen_paths.setdefault(rel, row["_line"])

            errors = validate_row(row)
            if errors:
                reject("; ".join(errors))
                continue
            if path is None or not path.is_file():
                reject(f"missing file: '{rel}' not found under Supporting Documents. "
                       f"Add the file or correct relative_path on manifest line {row['_line']}.")
                continue

            checksum = sha256(path)
            if checksum in seen_checksums:
                reject(f"duplicate file: identical content to {seen_checksums[checksum]}.")
                continue

            try:
                file_version, sections = extract_docx(path)
            except (zipfile.BadZipFile, KeyError, ET.ParseError) as exc:
                reject(f"cannot read '{rel}' as .docx ({exc.__class__.__name__}). Replace the file.")
                continue
            if file_version != row["version"]:
                reject(f"version mismatch: file says '{file_version}', manifest says '{row['version']}'. "
                       f"Update the manifest or replace the file.")
                continue

            record = build_record(row, categories.get(sid, ""), checksum,
                                  known_dates.get((sid, row["version"], checksum), self.today), sections)
            if not record["chunks"]:
                reject(f"no sections found in '{rel}'; section identity cannot be preserved.")
                continue
            if not record["category"]:
                result.warnings.append({"source_id": sid, "file": rel,
                                        "message": f"no category for {sid} in {self.inventory}."})
                self.log.warning(f"warning {sid}: no category")

            seen_checksums[checksum] = sid
            result.records.append(record)
            self.log.info(f"accepted {sid} v{row['version']}")

        for rel in unlisted_files(self.root, listed):
            result.rejected.append({"source_id": None, "file": rel,
                                    "reason": "unlisted file: not in knowledge_base_manifest.csv. "
                                              "Add it to the manifest to ingest it."})
            self.log.warning(f"rejected {rel}: unlisted")

        self._write(result)
        return result

    def _write(self, result):
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self.output.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n"
                                       for r in result.records), encoding="utf-8")
        log = {
            "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "counts": {"accepted": len(result.records), "rejected": len(result.rejected),
                       "warnings": len(result.warnings)},
            "accepted": [{"source_id": r["source_id"], "version": r["version"],
                          "checksum": r["checksum"]} for r in result.records],
            "rejected": result.rejected,
            "warnings": result.warnings,
        }
        self.run_log.write_text(json.dumps(log, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main():
    logger = configure_logging()
    try:
        result = IngestionService(logger=logger).run()
    except IngestionError as exc:
        logger.error(str(exc))
        return 1
    logger.info(f"accepted={len(result.records)} rejected={len(result.rejected)} "
                f"warnings={len(result.warnings)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
