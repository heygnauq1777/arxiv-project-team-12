"""Export Milestone 1 tables as sharded Parquet for Hugging Face Datasets.

Run from the repository root, for example:
    python src/export_m1_hf.py --start 3156 --end 8155 --out data/hf_m1_export

The raw crawl logs are read-only. Existing output files are never overwritten.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path
from typing import Iterable

import pyarrow as pa
import pyarrow.parquet as pq


PAPERS_SCHEMA = pa.schema(
    [
        ("arxiv_id", pa.string()),
        ("title", pa.string()),
        ("authors", pa.list_(pa.string())),
        ("submission_date", pa.string()),
        ("revised_dates", pa.list_(pa.string())),
        ("venue", pa.string()),
    ]
)

REFERENCES_SCHEMA = pa.schema(
    [
        ("arxiv_id", pa.string()),
        ("ref_arxiv_id", pa.string()),
        ("ref_title", pa.string()),
        ("ref_authors", pa.list_(pa.string())),
        ("ref_submission_date", pa.string()),
        ("ref_s2_id", pa.string()),
    ]
)


def latest_objects(path: Path, key: str) -> tuple[dict[str, dict], int]:
    """Read JSONL and retain only the latest valid record for each key."""
    latest: dict[str, dict] = {}
    malformed = 0
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                row = json.loads(line)
                latest[str(row[key])] = row
            except (json.JSONDecodeError, KeyError, TypeError):
                malformed += 1
    return latest, malformed


def latest_lines(path: Path, key: str) -> tuple[dict[str, str], int]:
    """Retain raw JSONL lines for the latest record without loading nested data."""
    latest: dict[str, str] = {}
    malformed = 0
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                row = json.loads(line)
                latest[str(row[key])] = line
            except (json.JSONDecodeError, KeyError, TypeError):
                malformed += 1
    return latest, malformed


def write_shards(
    rows: Iterable[dict], out_dir: Path, schema: pa.Schema, shard_rows: int
) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    batch: list[dict] = []
    shard_index = 0
    total = 0

    def flush(items: list[dict], index: int) -> None:
        table = pa.Table.from_pylist(items, schema=schema)
        path = out_dir / f"train-{index:05d}.parquet"
        pq.write_table(table, path, compression="zstd")

    for row in rows:
        batch.append(row)
        total += 1
        if len(batch) >= shard_rows:
            flush(batch, shard_index)
            shard_index += 1
            batch = []
    if batch:
        flush(batch, shard_index)
    return total


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=int, default=3156, help="Inclusive numeric ID")
    parser.add_argument("--end", type=int, default=8155, help="Inclusive numeric ID")
    parser.add_argument("--month", default="2601", help="arXiv month prefix")
    parser.add_argument("--data", type=Path, default=Path("data"), help="Crawl data root")
    parser.add_argument(
        "--out", type=Path, default=Path("data/hf_m1_export"), help="New export directory"
    )
    parser.add_argument("--shard-rows", type=int, default=50_000)
    args = parser.parse_args()

    if args.start > args.end or args.shard_rows < 1:
        parser.error("start must be <= end and shard-rows must be positive")

    out = args.out.resolve()
    if out.exists() and any(out.iterdir()):
        parser.error(f"Output directory is not empty; choose a new --out path: {out}")

    expected = {f"{args.month}.{n:05d}" for n in range(args.start, args.end + 1)}
    meta_path = args.data / "arxiv/meta.jsonl"
    revisions_path = args.data / "arxiv/revisions.jsonl"
    refs_path = args.data / "s2/references.jsonl"

    metadata, bad_meta = latest_objects(meta_path, "arxiv_id")
    revisions, bad_revisions = latest_objects(revisions_path, "version_id")
    latest_s2_lines, bad_s2 = latest_lines(refs_path, "arxiv_id")

    missing_metadata = sorted(
        aid for aid in expected if aid not in metadata or metadata[aid].get("missing")
    )
    if missing_metadata:
        raise SystemExit(
            f"Cannot export: {len(missing_metadata)} assigned IDs have no metadata; "
            f"examples: {missing_metadata[:10]}"
        )

    revisions_by_paper: dict[str, list[tuple[int, str]]] = {}
    version_pattern = re.compile(r"^(.+)v(\d+)$")
    for version_id, row in revisions.items():
        match = version_pattern.match(version_id)
        if not match or match.group(1) not in expected:
            continue
        version = int(match.group(2))
        if version > 1 and row.get("date"):
            revisions_by_paper.setdefault(match.group(1), []).append(
                (version, str(row["date"]))
            )

    def paper_rows():
        for aid in sorted(expected):
            row = metadata[aid]
            dates = [
                date
                for _, date in sorted(revisions_by_paper.get(aid, []), key=lambda item: item[0])
            ]
            yield {
                "arxiv_id": aid,
                "title": row.get("title"),
                "authors": [str(a) for a in (row.get("authors") or [])],
                "submission_date": row.get("submission_date"),
                "revised_dates": dates,
                "venue": row.get("venue") or None,
            }

    papers_dir = out / "data/papers"
    paper_count = write_shards(paper_rows(), papers_dir, PAPERS_SCHEMA, args.shard_rows)

    def reference_rows():
        for aid in sorted(expected):
            raw_line = latest_s2_lines.get(aid)
            if raw_line is None:
                continue
            record = json.loads(raw_line)
            if record.get("status") != "ok":
                continue
            refs = ((record.get("data") or {}).get("references") or [])
            for ref in refs:
                external_ids = ref.get("externalIds") or {}
                ref_arxiv_id = external_ids.get("ArXiv")
                if not ref_arxiv_id:
                    continue
                authors = [
                    str(author["name"])
                    for author in (ref.get("authors") or [])
                    if isinstance(author, dict) and author.get("name")
                ]
                yield {
                    "arxiv_id": aid,
                    "ref_arxiv_id": str(ref_arxiv_id),
                    "ref_title": ref.get("title"),
                    "ref_authors": authors,
                    "ref_submission_date": ref.get("publicationDate"),
                    "ref_s2_id": ref.get("paperId"),
                }

    ref_dir = out / "data/references"
    reference_count = write_shards(
        reference_rows(), ref_dir, REFERENCES_SCHEMA, args.shard_rows
    )

    readme = """---
configs:
  - config_name: papers
    data_files:
      - split: train
        path: data/papers/*.parquet
  - config_name: references
    data_files:
      - split: train
        path: data/references/*.parquet
---

# arXiv Project — Milestone 1 (Team 12)

Milestone 1 tables for the assigned arXiv ID range. `papers` contains one row per
paper. `references` contains Semantic Scholar references with an arXiv identifier.
Missing dates are represented as null. See the project source repository for the
crawling code and the course statement for the table definitions.
"""
    out.mkdir(parents=True, exist_ok=True)
    readme_path = out / "README.md"
    if readme_path.exists():
        raise SystemExit(f"Refusing to overwrite existing file: {readme_path}")
    readme_path.write_text(readme, encoding="utf-8")

    print(f"papers rows: {paper_count}")
    print(f"arXiv-keyed references rows: {reference_count}")
    print(
        "malformed JSONL lines skipped: "
        f"meta={bad_meta}, revisions={bad_revisions}, references={bad_s2}"
    )
    print(f"export directory: {out}")
    print("M1-only export: contains papers and references, not M2/M3 tables.")


if __name__ == "__main__":
    main()
