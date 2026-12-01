#!/usr/bin/env python3
"""Build the six-table final Parquet dataset and optionally publish it to HF.

The exporter streams the large M2 JSONL tables in bounded batches. It copies
the already validated Milestone 1 Parquet shards, flattens optional BibTeX
parsed_fields into primitive columns, and exports M3 top-five predictions.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
from pathlib import Path
from typing import Any, Iterable

import pyarrow as pa
import pyarrow.parquet as pq


DEFAULT_REPO = "heygnauq/arxiv-team12-2601-03156-08155"
PAPERS_SCHEMA = pa.schema([
    ("arxiv_id", pa.string()), ("title", pa.string()),
    ("authors", pa.list_(pa.string())), ("submission_date", pa.string()),
    ("revised_dates", pa.list_(pa.string())), ("venue", pa.string()),
])
REFERENCES_SCHEMA = pa.schema([
    ("arxiv_id", pa.string()), ("ref_arxiv_id", pa.string()),
    ("ref_title", pa.string()), ("ref_authors", pa.list_(pa.string())),
    ("ref_submission_date", pa.string()), ("ref_s2_id", pa.string()),
])
ELEMENTS_SCHEMA = pa.schema([
    ("element_id", pa.string()), ("arxiv_id", pa.string()),
    ("version_id", pa.string()), ("version", pa.int32()),
    ("kind", pa.string()), ("content", pa.string()), ("caption", pa.string()),
])
HIERARCHY_SCHEMA = pa.schema([
    ("arxiv_id", pa.string()), ("version_id", pa.string()),
    ("version", pa.int32()), ("element_id", pa.string()), ("parent_id", pa.string()),
])
BIBTEX_SCHEMA = pa.schema([
    ("version_id", pa.string()), ("arxiv_id", pa.string()), ("version", pa.int32()),
    ("citation_key", pa.string()), ("entry_type", pa.string()),
    ("source_kind", pa.string()), ("source_file", pa.string()),
    ("raw_bibtex", pa.string()), ("bibtex_entry", pa.string()),
    ("cited", pa.bool_()), ("citation_count", pa.int32()),
    ("parsed_author", pa.string()), ("parsed_title", pa.string()),
    ("parsed_journal", pa.string()), ("parsed_year", pa.string()),
    ("field_parse_status", pa.string()),
])
PREDICTIONS_SCHEMA = pa.schema([
    ("arxiv_id", pa.string()), ("partition", pa.string()),
    ("citation_key", pa.string()), ("groundtruth_arxiv_id", pa.string()),
    ("cand_1", pa.string()), ("cand_2", pa.string()), ("cand_3", pa.string()),
    ("cand_4", pa.string()), ("cand_5", pa.string()),
])


def write_shards(rows: Iterable[dict[str, Any]], out_dir: Path, schema: pa.Schema,
                 shard_rows: int) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    batch: list[dict[str, Any]] = []
    index = 0
    total = 0

    def flush() -> None:
        nonlocal index, batch
        if not batch:
            return
        table = pa.Table.from_pylist(batch, schema=schema)
        path = out_dir / f"train-{index:05d}.parquet"
        pq.write_table(table, path, compression="zstd", use_dictionary=True)
        index += 1
        batch = []

    for row in rows:
        batch.append(row)
        total += 1
        if len(batch) >= shard_rows:
            flush()
    flush()
    return total


def jsonl_rows(path: Path, columns: list[str]):
    with path.open(encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            yield {column: row.get(column) for column in columns}


def bibtex_rows(path: Path):
    columns = [
        "version_id", "arxiv_id", "version", "citation_key", "entry_type",
        "source_kind", "source_file", "raw_bibtex", "bibtex_entry", "cited",
        "citation_count",
    ]
    with path.open(encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            parsed = row.get("parsed_fields") or {}
            yield {
                **{key: row.get(key) for key in columns},
                "parsed_author": parsed.get("author"),
                "parsed_title": parsed.get("title"),
                "parsed_journal": parsed.get("journal"),
                "parsed_year": str(parsed["year"]) if parsed.get("year") is not None else None,
                "field_parse_status": row.get("field_parse_status"),
            }


def csv_rows(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            yield {key: (value if value != "" else None) for key, value in row.items()}


def dataset_card() -> str:
    names = ("papers", "references", "elements", "hierarchy", "bibtex", "predictions")
    configs = "\n".join(
        f"  - config_name: {name}\n    data_files:\n      - split: train\n        path: data/{name}/*.parquet"
        for name in names
    )
    return f'''---
configs:
{configs}
---

# arXiv Project — Team 12

Final six-table Parquet dataset for the assigned arXiv IDs `2601.03156` through
`2601.08155`. Tables are separate dataset configurations and can be streamed
independently with Hugging Face Datasets.

## Tables

- `papers`: one row per assigned arXiv paper.
- `references`: arXiv-keyed Semantic Scholar references.
- `elements`: parsed content nodes, preserving version identity.
- `hierarchy`: per-version parent-child edges.
- `bibtex`: standardized bibliography entries; optional inferred fields are
  flattened as primitive strings.
- `predictions`: one row per M3 BibTeX entry in the 505 selected publications,
  with its partition, nullable ground truth, and ranked top-five candidates.

## M3 labels and evaluation

The manual pool has 100 reviewed labels across five publications. The automatic
pool covers 500 publications and labels every extracted BibTeX entry using
exact arXiv/DOI matches and documented title-author heuristics. Automatic labels
are pseudo-labels; they are not equivalent to manual ground truth. The model is
fit using train publications, selected using validation publications, and
evaluated on test publications. Test MRR@5 is 0.582090 overall: 0.700000 on the
20 manually labeled entries and 0.531915 on 47 automatically labeled entries.
The latter is measured against heuristic pseudo-labels, not independent human
ground truth. Feature definitions and benchmark details are in the source
repository README.

## Streaming example

```python
from datasets import load_dataset
predictions = load_dataset(
    "{DEFAULT_REPO}", "predictions", split="train", streaming=True
)
print(next(iter(predictions)))
```

See the public [source repository](https://github.com/heygnauq1777/arxiv-project-team-12)
for crawling, parsing, matching, and export code.
'''


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--m3-dir", type=Path, default=Path("data/m3"))
    parser.add_argument("--m2-dir", type=Path, default=Path("data/arxiv/parsed_m2"))
    parser.add_argument("--m1-dir", type=Path, default=Path("data/hf_m1_export"))
    parser.add_argument("--out", type=Path, default=Path("data/hf_final_export"))
    parser.add_argument("--repo-id", default=DEFAULT_REPO)
    parser.add_argument("--shard-rows", type=int, default=100_000)
    parser.add_argument("--upload", action="store_true", help="Publish staged Parquet files and card to the HF dataset")
    args = parser.parse_args()

    out = args.out.resolve()
    if out.exists() and any(out.iterdir()):
        parser.error(f"Output directory is not empty; choose a fresh --out path: {out}")
    if args.shard_rows < 1:
        parser.error("--shard-rows must be positive")

    # Reuse the already generated and schema-validated M1 shards.
    for table in ("papers", "references"):
        source = args.m1_dir / "data" / table
        target = out / "data" / table
        files = sorted(source.glob("*.parquet"))
        if not files:
            raise SystemExit(f"No M1 Parquet shards found under {source}")
        target.mkdir(parents=True, exist_ok=True)
        for file in files:
            shutil.copy2(file, target / file.name)

    table_counts: dict[str, int] = {}
    for table in ("papers", "references"):
        table_counts[table] = sum(
            pq.ParquetFile(path).metadata.num_rows
            for path in (out / "data" / table).glob("*.parquet")
        )
    table_counts["elements"] = write_shards(
        jsonl_rows(args.m2_dir / "elements.jsonl", ["element_id", "arxiv_id", "version_id", "version", "kind", "content", "caption"]),
        out / "data/elements", ELEMENTS_SCHEMA, args.shard_rows,
    )
    table_counts["hierarchy"] = write_shards(
        jsonl_rows(args.m2_dir / "hierarchy.jsonl", ["arxiv_id", "version_id", "version", "element_id", "parent_id"]),
        out / "data/hierarchy", HIERARCHY_SCHEMA, args.shard_rows,
    )
    table_counts["bibtex"] = write_shards(
        bibtex_rows(args.m2_dir / "bibtex.jsonl"), out / "data/bibtex", BIBTEX_SCHEMA, args.shard_rows,
    )
    table_counts["predictions"] = write_shards(
        csv_rows(args.m3_dir / "predictions.csv"), out / "data/predictions", PREDICTIONS_SCHEMA, args.shard_rows,
    )
    readme = dataset_card()
    (out / "README.md").write_text(readme, encoding="utf-8")
    (out / "export_summary.json").write_text(json.dumps({
        "repo_id": args.repo_id,
        "table_rows": table_counts,
        "schemas": {name: str(schema) for name, schema in {
            "papers": PAPERS_SCHEMA, "references": REFERENCES_SCHEMA,
            "elements": ELEMENTS_SCHEMA, "hierarchy": HIERARCHY_SCHEMA,
            "bibtex": BIBTEX_SCHEMA, "predictions": PREDICTIONS_SCHEMA,
        }.items()},
        "parquet_shards": {name: len(list((out / "data" / name).glob("*.parquet")))
                           for name in ("papers", "references", "elements", "hierarchy", "bibtex", "predictions")},
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"export": str(out), "table_rows": table_counts,
                      "shards": {name: len(list((out / "data" / name).glob("*.parquet")))
                                 for name in ("papers", "references", "elements", "hierarchy", "bibtex", "predictions")}}, indent=2), flush=True)

    if args.upload:
        from huggingface_hub import HfApi

        api = HfApi()
        info = api.dataset_info(args.repo_id)
        if info.private or info.gated:
            raise SystemExit("Target dataset must be public and ungated for course submission")
        print(f"Uploading final six-table Parquet dataset to {args.repo_id} ...", flush=True)
        commit = api.upload_folder(
            repo_id=args.repo_id,
            repo_type="dataset",
            folder_path=str(out),
            commit_message="Publish final six-table Parquet dataset with M3 predictions",
            ignore_patterns=["export_summary.json"],
        )
        print(f"Upload commit: {commit.commit_url}", flush=True)
        refreshed = api.dataset_info(args.repo_id, files_metadata=True)
        remote_paths = {entry.rfilename for entry in refreshed.siblings}
        expected_paths = {
            str(path.relative_to(out)).replace("\\", "/")
            for path in out.glob("data/**/*.parquet")
        }
        missing = sorted(expected_paths - remote_paths)
        if missing:
            raise SystemExit(f"Remote verification missing {len(missing)} Parquet files: {missing[:10]}")
        if "README.md" not in remote_paths:
            raise SystemExit("Remote dataset card README.md was not found after upload")
        print(f"Verified {len(expected_paths)} remote Parquet shards and README.md", flush=True)
        print(f"Dataset URL: https://huggingface.co/datasets/{args.repo_id}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
