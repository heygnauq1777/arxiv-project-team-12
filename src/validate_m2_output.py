"""Validate full-corpus M2 JSONL outputs against the M2 output schema.

Run from the repository root:
    python3 src/validate_m2_output.py --input data/arxiv/parsed_m2

The validator streams JSONL files and uses a temporary SQLite database for
element/edge lookups, avoiding an in-memory copy of the full parsed corpus.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterator


FILES = {
    "status": "parse_status.jsonl",
    "elements": "elements.jsonl",
    "hierarchy": "hierarchy.jsonl",
    "bibtex": "bibtex.jsonl",
    "citations": "citations.jsonl",
}
ALLOWED_STATUSES = {
    "parsed", "parse_error", "empty_no_tex", "blocked_by_source_status", "no_document_root"
}
REQUIRED = {
    "status": {
        "version_id", "arxiv_id", "version", "status", "root_tex", "compilation_files",
        "element_count", "hierarchy_edge_count", "bibliography_entry_count", "citation_key_count",
        "matched_citation_key_count", "missing_citation_keys", "uncited_bibliography_key_count",
        "structured_bibitem_count", "issues",
    },
    "elements": {"element_id", "arxiv_id", "version_id", "version", "kind", "content"},
    "hierarchy": {"arxiv_id", "version_id", "version", "element_id", "parent_id"},
    "bibtex": {
        "version_id", "arxiv_id", "version", "citation_key", "entry_type", "source_kind",
        "source_file", "raw_bibtex", "bibtex_entry", "cited", "citation_count",
    },
    "citations": {
        "version_id", "arxiv_id", "version", "citation_key", "citation_count", "element_ids",
        "bibliography_match", "bibliography_sources",
    },
}
OPTIONAL = {
    "status": set(),
    "elements": {"caption"},
    "hierarchy": set(),
    "bibtex": {"parsed_fields", "field_parse_status"},
    "citations": set(),
}


def records(path: Path, label: str, errors: list[str]) -> Iterator[tuple[int, dict[str, Any]]]:
    try:
        stream = path.open(encoding="utf-8")
    except OSError as exc:
        errors.append(f"cannot open {path}: {exc}")
        return
    with stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                errors.append(f"{label}:{line_number}: invalid JSON: {exc.msg}")
                continue
            if not isinstance(row, dict):
                errors.append(f"{label}:{line_number}: JSON record is not an object")
                continue
            yield line_number, row


def identity_errors(row: dict[str, Any], label: str, line: int, versions: dict[str, dict]) -> None:
    version_id = row.get("version_id")
    if not isinstance(version_id, str) or version_id not in versions:
        raise ValueError(f"{label}:{line}: unknown version_id {version_id!r}")
    status = versions[version_id]
    if row.get("arxiv_id") != status["arxiv_id"] or row.get("version") != status["version"]:
        raise ValueError(f"{label}:{line}: identity fields disagree with parse_status for {version_id}")


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", type=Path, default=Path("data/arxiv/parsed_m2"))
    cli.add_argument("--manifest", type=Path, default=Path("data/arxiv/m1_manifest.csv"))
    args = cli.parse_args()

    errors: list[str] = []
    warnings: list[str] = []
    counts: Counter[str] = Counter()
    statuses: dict[str, dict[str, Any]] = {}
    issue_kinds: Counter[str] = Counter()
    cited_keys: dict[str, set[str]] = defaultdict(set)
    unmatched_keys: dict[str, set[str]] = defaultdict(set)

    try:
        status_path = args.input / FILES["status"]
        for line, row in records(status_path, FILES["status"], errors):
            counts["status"] += 1
            unknown = set(row) - REQUIRED["status"]
            missing = REQUIRED["status"] - set(row)
            if unknown or missing:
                errors.append(f"{FILES['status']}:{line}: schema keys missing={sorted(missing)} extra={sorted(unknown)}")
            version_id = row.get("version_id")
            if not isinstance(version_id, str) or version_id in statuses:
                errors.append(f"{FILES['status']}:{line}: invalid or duplicate version_id {version_id!r}")
                continue
            if row.get("status") not in ALLOWED_STATUSES:
                errors.append(f"{FILES['status']}:{line}: unknown status {row.get('status')!r}")
            if version_id != f"{row.get('arxiv_id')}v{row.get('version')}":
                errors.append(f"{FILES['status']}:{line}: version_id does not match arxiv_id/version")
            if not isinstance(row.get("issues"), list) or not isinstance(row.get("missing_citation_keys"), list):
                errors.append(f"{FILES['status']}:{line}: issues and missing_citation_keys must be arrays")
            for issue in row.get("issues", []):
                issue_kinds[str(issue).split(":", 1)[0]] += 1
            statuses[version_id] = row
    except Exception as exc:
        errors.append(f"failed to read parse status: {type(exc).__name__}: {exc}")

    try:
        import csv

        with args.manifest.open(encoding="utf-8", newline="") as stream:
            manifest_ids = [row["version_id"] for row in csv.DictReader(stream)]
        if len(manifest_ids) != len(set(manifest_ids)):
            errors.append("M1 manifest contains duplicate version_id values")
        missing_status = set(manifest_ids) - set(statuses)
        unexpected_status = set(statuses) - set(manifest_ids)
        if missing_status or unexpected_status:
            errors.append(
                f"manifest/status coverage differs: missing={len(missing_status)}, unexpected={len(unexpected_status)}"
            )
    except (OSError, KeyError) as exc:
        errors.append(f"cannot compare M1 manifest: {exc}")

    with tempfile.TemporaryDirectory(prefix="m2-validation-") as temp_dir:
        db = sqlite3.connect(Path(temp_dir) / "ids.sqlite")
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        db.execute("PRAGMA temp_store=FILE")
        db.executescript(
            """
            CREATE TABLE elements(element_id TEXT PRIMARY KEY, version_id TEXT NOT NULL, kind TEXT NOT NULL);
            CREATE INDEX elements_by_version ON elements(version_id);
            CREATE TABLE edges(element_id TEXT PRIMARY KEY, version_id TEXT NOT NULL, parent_id TEXT NOT NULL);
            CREATE INDEX edges_by_version ON edges(version_id);
            CREATE TABLE bibkeys(version_id TEXT NOT NULL, citation_key TEXT NOT NULL);
            CREATE INDEX bibkeys_lookup ON bibkeys(version_id, citation_key);
            CREATE TABLE citation_keys(version_id TEXT NOT NULL, citation_key TEXT NOT NULL,
                                       matched INTEGER NOT NULL, PRIMARY KEY(version_id, citation_key));
            CREATE TABLE citation_elements(version_id TEXT NOT NULL, element_id TEXT NOT NULL);
            """
        )

        for name in ("elements", "hierarchy", "bibtex", "citations"):
            filename = FILES[name]
            path = args.input / filename
            batch: list[tuple] = []
            print(f"Scanning {filename}...", flush=True)
            try:
                for line, row in records(path, filename, errors):
                    counts[name] += 1
                    missing = REQUIRED[name] - set(row)
                    extra = set(row) - REQUIRED[name] - OPTIONAL[name]
                    if missing or extra:
                        errors.append(f"{filename}:{line}: schema keys missing={sorted(missing)} extra={sorted(extra)}")
                    try:
                        identity_errors(row, filename, line, statuses)
                    except ValueError as exc:
                        errors.append(str(exc))
                        continue
                    version_id = row["version_id"]
                    if name == "elements":
                        batch.append((row.get("element_id"), version_id, row.get("kind")))
                    elif name == "hierarchy":
                        batch.append((row.get("element_id"), version_id, row.get("parent_id")))
                    elif name == "bibtex":
                        batch.append((version_id, row.get("citation_key")))
                    else:
                        key = row.get("citation_key")
                        matched = row.get("bibliography_match")
                        if not isinstance(key, str) or not isinstance(matched, bool):
                            errors.append(f"{filename}:{line}: citation_key must be string and bibliography_match boolean")
                            continue
                        if key in cited_keys[version_id]:
                            errors.append(f"{filename}:{line}: duplicate citation key {key!r} in {version_id}")
                        cited_keys[version_id].add(key)
                        if not matched:
                            unmatched_keys[version_id].add(key)
                        batch.append((version_id, key, int(matched)))
                        for element_id in row.get("element_ids", []):
                            db.execute("INSERT INTO citation_elements VALUES (?, ?)", (version_id, element_id))
                    if len(batch) >= 10000:
                        table = {"elements": "elements", "hierarchy": "edges", "bibtex": "bibkeys", "citations": "citation_keys"}[name]
                        if name == "elements":
                            db.executemany("INSERT OR IGNORE INTO elements VALUES (?, ?, ?)", batch)
                        elif name == "hierarchy":
                            db.executemany("INSERT OR IGNORE INTO edges VALUES (?, ?, ?)", batch)
                        elif name == "bibtex":
                            db.executemany("INSERT INTO bibkeys VALUES (?, ?)", batch)
                        else:
                            db.executemany("INSERT OR IGNORE INTO citation_keys VALUES (?, ?, ?)", batch)
                        batch.clear()
                if batch:
                    if name == "elements":
                        db.executemany("INSERT OR IGNORE INTO elements VALUES (?, ?, ?)", batch)
                    elif name == "hierarchy":
                        db.executemany("INSERT OR IGNORE INTO edges VALUES (?, ?, ?)", batch)
                    elif name == "bibtex":
                        db.executemany("INSERT INTO bibkeys VALUES (?, ?)", batch)
                    else:
                        db.executemany("INSERT OR IGNORE INTO citation_keys VALUES (?, ?, ?)", batch)
                db.commit()
                print(f"Scanned {filename}: {counts[name]:,} rows", flush=True)
            except (sqlite3.Error, OSError) as exc:
                errors.append(f"failed validating {filename}: {type(exc).__name__}: {exc}")
                db.rollback()

        # Validate that every hierarchy endpoint and citation element resolves in the same version.
        missing_child, missing_parent, cross_version = db.execute("""
            SELECT
              SUM(CASE WHEN child.element_id IS NULL THEN 1 ELSE 0 END),
              SUM(CASE WHEN parent.element_id IS NULL THEN 1 ELSE 0 END),
              SUM(CASE WHEN child.element_id IS NOT NULL AND parent.element_id IS NOT NULL
                        AND (child.version_id != e.version_id OR parent.version_id != e.version_id)
                       THEN 1 ELSE 0 END)
            FROM edges e
            LEFT JOIN elements child ON child.element_id=e.element_id
            LEFT JOIN elements parent ON parent.element_id=e.parent_id
        """).fetchone()
        if missing_child or missing_parent or cross_version:
            errors.append(f"hierarchy references invalid: missing_child={missing_child}, missing_parent={missing_parent}, cross_version={cross_version}")
        dangling_citation_nodes = db.execute("""
            SELECT COUNT(*) FROM citation_elements c LEFT JOIN elements e
              ON e.element_id=c.element_id AND e.version_id=c.version_id
            WHERE e.element_id IS NULL
        """).fetchone()[0]
        if dangling_citation_nodes:
            errors.append(f"citation element references unresolved: {dangling_citation_nodes}")

        for version_id, status in statuses.items():
            actual_elements = db.execute("SELECT COUNT(*) FROM elements WHERE version_id=?", (version_id,)).fetchone()[0]
            actual_edges = db.execute("SELECT COUNT(*) FROM edges WHERE version_id=?", (version_id,)).fetchone()[0]
            actual_bib = db.execute("SELECT COUNT(*) FROM bibkeys WHERE version_id=?", (version_id,)).fetchone()[0]
            actual_citations = db.execute("SELECT COUNT(*) FROM citation_keys WHERE version_id=?", (version_id,)).fetchone()[0]
            actual_matched = db.execute("SELECT COUNT(*) FROM citation_keys WHERE version_id=? AND matched=1", (version_id,)).fetchone()[0]
            roots = db.execute("SELECT COUNT(*) FROM elements WHERE version_id=? AND kind='document'", (version_id,)).fetchone()[0]
            expected = {
                "element_count": actual_elements,
                "hierarchy_edge_count": actual_edges,
                "bibliography_entry_count": actual_bib,
                "citation_key_count": actual_citations,
                "matched_citation_key_count": actual_matched,
            }
            for key, actual in expected.items():
                if status.get(key) != actual:
                    errors.append(f"{version_id}: parse_status.{key}={status.get(key)} but JSONL has {actual}")
            if status["status"] == "parsed" and (roots != 1 or actual_edges != actual_elements - 1):
                errors.append(f"{version_id}: parsed tree roots={roots}, elements={actual_elements}, edges={actual_edges}")
            if set(status.get("missing_citation_keys", [])) != unmatched_keys.get(version_id, set()):
                errors.append(f"{version_id}: missing_citation_keys does not match citations.jsonl")

        # A matched citation must have a bibliography record with the same version/key.
        unmatched_claims = db.execute("""
            SELECT COUNT(*) FROM citation_keys c
            WHERE (c.matched=1 AND NOT EXISTS (
                SELECT 1 FROM bibkeys b WHERE b.version_id=c.version_id AND b.citation_key=c.citation_key
            )) OR (c.matched=0 AND EXISTS (
                SELECT 1 FROM bibkeys b WHERE b.version_id=c.version_id AND b.citation_key=c.citation_key
            ))
        """).fetchone()[0]
        if unmatched_claims:
            errors.append(f"citation bibliography_match disagrees with bibtex.jsonl for {unmatched_claims} keys")

        db.close()

    status_counts = Counter(row.get("status") for row in statuses.values())
    issue_rows = sum(bool(row.get("issues")) for row in statuses.values())
    issue_messages = sum(len(row.get("issues", [])) for row in statuses.values())
    summary = {
        "manifest_versions": len(manifest_ids) if "manifest_ids" in locals() else None,
        "status_rows": counts["status"],
        "parse_status_counts": dict(sorted(status_counts.items())),
        "issue_rows": issue_rows,
        "issue_messages": issue_messages,
        "issue_categories": dict(issue_kinds.most_common(20)),
        "jsonl_record_counts": dict(counts),
        "elements": sum(row.get("element_count", 0) for row in statuses.values()),
        "hierarchy_edges": sum(row.get("hierarchy_edge_count", 0) for row in statuses.values()),
        "bibliography_entries": sum(row.get("bibliography_entry_count", 0) for row in statuses.values()),
        "citation_keys": sum(row.get("citation_key_count", 0) for row in statuses.values()),
        "matched_citation_keys": sum(row.get("matched_citation_key_count", 0) for row in statuses.values()),
        "unmatched_citation_keys": sum(len(row.get("missing_citation_keys", [])) for row in statuses.values()),
        "validation_error_count": len(errors),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if errors:
        print("\nValidation errors (first 50):")
        for error in errors[:50]:
            print(f"- {error}")
        return 1
    print("\nM2 output consistency validation passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
