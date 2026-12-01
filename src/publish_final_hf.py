#!/usr/bin/env python3
"""Publish a reviewed six-table Parquet export to the public HF dataset."""

from __future__ import annotations

import argparse
from pathlib import Path

from huggingface_hub import HfApi


DEFAULT_REPO = "heygnauq/arxiv-team12-2601-03156-08155"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-id", default=DEFAULT_REPO)
    parser.add_argument("--export", type=Path, default=Path("data/hf_final_export"))
    parser.add_argument("--check-only", action="store_true", help="Verify staged files without publishing")
    parser.add_argument("--card-only", action="store_true", help="Publish an updated README without uploading Parquet again")
    args = parser.parse_args()
    root = args.export.resolve()
    card = root / "README.md"
    tables = ("papers", "references", "elements", "hierarchy", "bibtex", "predictions")
    parquet_files = sorted(root.glob("data/**/*.parquet"))
    if not card.is_file() or not parquet_files:
        raise SystemExit(f"Missing staged dataset card or Parquet files under {root}")
    for table in tables:
        shards = list((root / "data" / table).glob("*.parquet"))
        if not shards:
            raise SystemExit(f"No Parquet shards staged for table {table}")

    api = HfApi()
    info = api.dataset_info(args.repo_id)
    if info.private or info.gated:
        raise SystemExit("Target dataset must be public and ungated for course submission")
    if args.check_only:
        print(f"Staging check passed: {len(parquet_files)} Parquet shards for {args.repo_id}")
        return 0

    if args.card_only:
        card_commit = api.upload_file(
            path_or_fileobj=str(card),
            path_in_repo="README.md",
            repo_id=args.repo_id,
            repo_type="dataset",
            commit_message="Update final dataset card with M3 evaluation results",
        )
        print(f"Updated dataset card: {card_commit.commit_url}")
        return 0

    print(f"Uploading {len(parquet_files)} Parquet shards and dataset card to {args.repo_id} ...", flush=True)
    commit = api.upload_folder(
        repo_id=args.repo_id,
        repo_type="dataset",
        folder_path=str(root),
        ignore_patterns=["export_summary.json"],
        commit_message="Publish final six-table Parquet dataset with M3 predictions",
    )
    print(f"Upload commit: {commit.commit_url}", flush=True)

    refreshed = api.dataset_info(args.repo_id, files_metadata=True)
    remote = {entry.rfilename: getattr(entry, "size", None) for entry in refreshed.siblings}
    expected = {str(path.relative_to(root)).replace("\\", "/"): path.stat().st_size for path in parquet_files}
    mismatches = [(name, size, remote.get(name)) for name, size in expected.items() if remote.get(name) != size]
    if mismatches:
        raise SystemExit(f"Remote Parquet verification failed for {len(mismatches)} files: {mismatches[:5]}")
    if "README.md" not in remote:
        raise SystemExit("Dataset card README.md missing on the Hub after upload")
    print(f"Verified all {len(expected)} remote Parquet shards by path and byte size, plus README.md")
    print(f"Dataset URL: https://huggingface.co/datasets/{args.repo_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
