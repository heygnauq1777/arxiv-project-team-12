"""Build an auditable one-row-per-version Milestone 1 manifest.

Run from the repository root:
    python src/build_m1_manifest.py --start 3156 --end 8155

Outputs are written under data/arxiv/ and do not modify the crawl JSONL files.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


def load_latest(path: Path, key: str) -> tuple[dict[str, dict], int, int]:
    """Return latest valid JSONL record per key, valid-line count, bad-line count."""
    latest: dict[str, dict] = {}
    valid_lines = 0
    malformed_lines = 0
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                row = json.loads(line)
                latest[str(row[key])] = row
                valid_lines += 1
            except (json.JSONDecodeError, KeyError, TypeError):
                malformed_lines += 1
    return latest, valid_lines, malformed_lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", default="2601", help="arXiv month prefix")
    parser.add_argument("--start", type=int, default=3156, help="Inclusive numeric ID")
    parser.add_argument("--end", type=int, default=8155, help="Inclusive numeric ID")
    parser.add_argument("--data", type=Path, default=Path("data"), help="Data root")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("data/arxiv/m1_manifest.csv"),
        help="CSV manifest output path",
    )
    parser.add_argument(
        "--summary",
        type=Path,
        default=Path("data/arxiv/m1_manifest_summary.json"),
        help="JSON audit summary output path",
    )
    parser.add_argument(
        "--force", action="store_true", help="Allow replacing existing output files"
    )
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("--start must be less than or equal to --end")

    outputs = [args.manifest, args.summary]
    existing = [str(path) for path in outputs if path.exists()]
    if existing and not args.force:
        parser.error(
            "Output already exists; choose other --manifest/--summary paths or pass "
            f"--force: {', '.join(existing)}"
        )

    arxiv_dir = args.data / "arxiv"
    metadata, meta_lines, bad_meta = load_latest(arxiv_dir / "meta.jsonl", "arxiv_id")
    revisions, revision_lines, bad_revisions = load_latest(
        arxiv_dir / "revisions.jsonl", "version_id"
    )
    sources, source_lines, bad_sources = load_latest(
        arxiv_dir / "sources_log.jsonl", "version_id"
    )
    s2, s2_lines, bad_s2 = load_latest(args.data / "s2/references.jsonl", "arxiv_id")

    assigned_ids = {
        f"{args.month}.{number:05d}" for number in range(args.start, args.end + 1)
    }
    missing_metadata = sorted(
        aid for aid in assigned_ids if aid not in metadata or metadata[aid].get("missing")
    )
    if missing_metadata:
        raise SystemExit(
            f"Cannot build a complete version manifest: {len(missing_metadata)} assigned "
            f"papers have no metadata. Examples: {missing_metadata[:10]}"
        )

    expected: dict[str, tuple[str, int, dict]] = {}
    for aid in sorted(assigned_ids):
        n_versions = metadata[aid].get("n_versions")
        if not isinstance(n_versions, int) or n_versions < 1:
            raise SystemExit(f"Invalid n_versions for {aid}: {n_versions!r}")
        for version in range(1, n_versions + 1):
            version_id = f"{aid}v{version}"
            expected[version_id] = (aid, version, metadata[aid])

    expected_ids = set(expected)
    logged_ids = set(sources)
    missing_source_rows = sorted(expected_ids - logged_ids)
    extra_source_rows = sorted(logged_ids - expected_ids)
    revision_dates = {
        version_id: row.get("date") for version_id, row in revisions.items()
    }

    source_reasons = {
        "pdf_only": "Source endpoint returned PDF content; no TeX/Bib extracted",
        "not_found": "Source endpoint returned HTTP 404",
        "not_tex": "Downloaded content was not recognized as TeX, an archive, or PDF",
        "no_tex": "Archive contained no .tex or .bib files",
    }
    fields = [
        "arxiv_id",
        "version",
        "version_id",
        "n_versions",
        "metadata_status",
        "submission_date",
        "reported_version_date",
        "source_status",
        "source_terminal",
        "has_tex_bib",
        "source_attempt_count",
        "raw_bytes",
        "kept_bytes",
        "n_files",
        "source_diagnostic",
        "paper_s2_status",
        "paper_s2_n_refs",
        "m2_initial_status",
    ]

    rows: list[dict] = []
    for version_id in sorted(
        expected, key=lambda vid: (expected[vid][0], expected[vid][1])
    ):
        aid, version, meta = expected[version_id]
        source = sources.get(version_id, {})
        source_status = source.get("status", "not_crawled")
        terminal = source_status in {
            "ok",
            "no_tex",
            "pdf_only",
            "not_tex",
            "not_found",
            "bad_archive",
        }
        has_tex_bib = source_status == "ok"
        if has_tex_bib:
            m2_status = "pending_parse"
        elif source_status in {"no_tex", "pdf_only", "not_tex", "not_found"}:
            m2_status = "empty_no_tex"
        elif source_status == "bad_archive":
            m2_status = "needs_source_review"
        else:
            m2_status = "blocked_by_source_status"

        date = meta.get("submission_date") if version == 1 else revision_dates.get(version_id)
        diagnostic = source.get("error") or source_reasons.get(source_status, "")
        paper_s2 = s2.get(aid, {})
        rows.append(
            {
                "arxiv_id": aid,
                "version": version,
                "version_id": version_id,
                "n_versions": meta["n_versions"],
                "metadata_status": "ok",
                "submission_date": meta.get("submission_date") or "",
                "reported_version_date": date or "",
                "source_status": source_status,
                "source_terminal": terminal,
                "has_tex_bib": has_tex_bib,
                "source_attempt_count": 0,
                "raw_bytes": source.get("raw_bytes", 0),
                "kept_bytes": source.get("kept_bytes", 0),
                "n_files": source.get("n_files", 0),
                "source_diagnostic": diagnostic,
                "paper_s2_status": paper_s2.get("status", "not_crawled"),
                "paper_s2_n_refs": paper_s2.get("n_refs", ""),
                "m2_initial_status": m2_status,
            }
        )

    # Count every source attempt separately from the latest status.
    source_attempts: Counter[str] = Counter()
    with (arxiv_dir / "sources_log.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            try:
                source_attempts[str(json.loads(line)["version_id"])] += 1
            except (json.JSONDecodeError, KeyError, TypeError):
                continue
    for row in rows:
        row["source_attempt_count"] = source_attempts.get(row["version_id"], 0)

    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    with args.manifest.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    source_counts = Counter(row["source_status"] for row in rows)
    s2_counts = Counter(
        row.get("status", "not_crawled")
        for row in metadata_rows_for_ids(assigned_ids, s2)
    )
    summary = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "assigned_range": {
            "month": args.month,
            "start": args.start,
            "end": args.end,
            "paper_count_expected": len(assigned_ids),
        },
        "metadata": {
            "valid_jsonl_lines": meta_lines,
            "unique_papers_in_range": len(assigned_ids - set(missing_metadata)),
            "malformed_lines": bad_meta,
            "total_versions_from_metadata": len(expected),
        },
        "revisions": {
            "valid_jsonl_lines": revision_lines,
            "unique_version_rows": len(revisions),
            "malformed_lines": bad_revisions,
        },
        "sources": {
            "valid_jsonl_lines_total": source_lines,
            "expected_versions": len(expected),
            "latest_status_counts": dict(sorted(source_counts.items())),
            "latest_rows_missing": len(missing_source_rows),
            "latest_rows_extra": len(extra_source_rows),
            "malformed_lines": bad_sources,
        },
        "semantic_scholar": {
            "valid_jsonl_lines": s2_lines,
            "unique_papers_in_range": len(assigned_ids & set(s2)),
            "latest_status_counts": dict(sorted(s2_counts.items())),
            "malformed_lines": bad_s2,
        },
        "manifest_rows": len(rows),
        "manifest_path": str(args.manifest),
        "interpretation": {
            "source_status_is_latest_attempt": True,
            "source_attempt_count_includes_retries": True,
            "paper_s2_fields_repeat_on_each_version": True,
            "m2_initial_status_pending_parse_for_source_ok": True,
            "m2_initial_status_empty_for_terminal_non_tex_source": True,
        },
    }
    with args.summary.open("w", encoding="utf-8") as stream:
        json.dump(summary, stream, ensure_ascii=False, indent=2)
        stream.write("\n")

    print(f"Manifest rows: {len(rows)} (expected versions: {len(expected)})")
    print(f"Latest source statuses: {dict(sorted(source_counts.items()))}")
    print(f"Missing source log rows: {len(missing_source_rows)}")
    print(f"Extra source log rows: {len(extra_source_rows)}")
    print(f"Source attempts including retries: {sum(source_attempts.values())}")
    print(f"S2 latest statuses by paper: {dict(sorted(s2_counts.items()))}")
    print(f"Malformed JSONL lines: meta={bad_meta}, revisions={bad_revisions}, "
          f"sources={bad_sources}, s2={bad_s2}")
    print(f"Wrote: {args.manifest}")
    print(f"Wrote: {args.summary}")


def metadata_rows_for_ids(assigned_ids: set[str], s2: dict[str, dict]):
    """Yield latest per-paper S2 rows in the requested range."""
    for aid in assigned_ids:
        if aid in s2:
            yield s2[aid]


if __name__ == "__main__":
    main()
