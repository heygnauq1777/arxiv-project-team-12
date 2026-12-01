#!/usr/bin/env python3
"""Validate M3 candidate scope and row labels against source labels/options."""

from __future__ import annotations

import argparse
import csv
import gzip
import json
from collections import defaultdict
from pathlib import Path

from run_m3_auto_matcher import read_csv_rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--m3-dir", type=Path, default=Path("data/m3"))
    args = parser.parse_args()
    root = args.m3_dir

    split_rows = read_csv_rows(root / "publication_splits.csv")
    splits = {row["arxiv_id"]: row for row in split_rows}
    manual_labels = read_csv_rows(root / "manual_labels.csv")
    auto_labels = read_csv_rows(root / "auto_labels.csv")
    labels = manual_labels + auto_labels
    labels_by_key = {}
    for row in labels:
        key = (row["arxiv_id"], row["citation_key"])
        if key in labels_by_key:
            raise SystemExit(f"Duplicate label key: {key}")
        labels_by_key[key] = row

    candidate_ids: dict[str, set[str]] = defaultdict(set)
    for filename in ("manual_candidate_options.csv", "auto_candidate_options.csv"):
        for row in read_csv_rows(root / filename):
            aid = row["arxiv_id"]
            if aid not in splits:
                raise SystemExit(f"Candidate options reference unknown publication: {aid}")
            candidate_ids[aid].add(row["candidate_arxiv_id"])

    errors: list[str] = []
    counts = {
        "matrix_rows": 0,
        "positive_rows": 0,
        "negative_rows": 0,
        "no_match_entries": 0,
        "matched_entries": 0,
        "entries_checked": 0,
    }
    completed_entries: set[tuple[str, str]] = set()
    current_key: tuple[str, str] | None = None
    current_candidates: set[str] = set()
    current_positive = 0
    current_rows = 0
    current_label: dict[str, str] | None = None

    def finish_entry() -> None:
        nonlocal current_key, current_candidates, current_positive, current_rows, current_label
        if current_key is None or current_label is None:
            return
        aid, citation_key = current_key
        expected_ids = candidate_ids.get(aid, set())
        gt = (current_label.get("groundtruth_arxiv_id") or "").strip()
        counts["entries_checked"] += 1
        counts["matched_entries" if gt else "no_match_entries"] += 1
        if current_rows != len(expected_ids):
            errors.append(
                f"{aid}/{citation_key}: matrix rows={current_rows}, candidate options={len(expected_ids)}"
            )
        if current_positive != (1 if gt and gt in expected_ids else 0):
            errors.append(
                f"{aid}/{citation_key}: positive rows={current_positive}, expected={1 if gt and gt in expected_ids else 0}"
            )
        if gt and gt not in expected_ids:
            errors.append(f"{aid}/{citation_key}: ground truth absent from same-publication candidates: {gt}")
        if not gt and current_positive:
            errors.append(f"{aid}/{citation_key}: no-match entry has a positive matrix cell")
        if gt and current_positive != 1:
            errors.append(f"{aid}/{citation_key}: matched entry must have exactly one positive matrix cell")
        current_key = None
        current_candidates = set()
        current_positive = 0
        current_rows = 0
        current_label = None

    matrix_path = root / "candidate_feature_matrix.csv.gz"
    with gzip.open(matrix_path, "rt", encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"arxiv_id", "citation_key", "candidate_arxiv_id", "partition", "label_source", "label", "has_positive_in_row"}
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise SystemExit(f"Feature matrix missing columns: {sorted(missing)}")
        for row in reader:
            counts["matrix_rows"] += 1
            key = (row["arxiv_id"], row["citation_key"])
            label_row = labels_by_key.get(key)
            if label_row is None:
                errors.append(f"Matrix entry has no source label: {key}")
                continue
            if key != current_key:
                finish_entry()
                if key in completed_entries:
                    errors.append(f"Entry rows are not contiguous: {key}")
                completed_entries.add(key)
                current_key = key
                current_label = label_row
            aid, citation_key = key
            cand_id = row["candidate_arxiv_id"]
            if cand_id not in candidate_ids.get(aid, set()):
                errors.append(f"Cross-publication/unknown candidate {cand_id} in {aid}/{citation_key}")
            if cand_id in current_candidates:
                errors.append(f"Duplicate candidate row {cand_id} in {aid}/{citation_key}")
            current_candidates.add(cand_id)
            current_rows += 1
            expected_gt = (label_row.get("groundtruth_arxiv_id") or "").strip()
            expected_label = int(bool(expected_gt) and cand_id == expected_gt)
            expected_positive = int(bool(expected_gt))
            try:
                actual_label = int(row["label"])
                actual_positive = int(row["has_positive_in_row"])
            except ValueError:
                errors.append(f"Non-integer label at {aid}/{citation_key}/{cand_id}")
                continue
            if actual_label != expected_label:
                errors.append(f"Wrong pair label at {aid}/{citation_key}/{cand_id}: {actual_label} != {expected_label}")
            if actual_positive != expected_positive:
                errors.append(f"Wrong has_positive_in_row at {aid}/{citation_key}/{cand_id}")
            if actual_label:
                current_positive += 1
                counts["positive_rows"] += 1
            else:
                counts["negative_rows"] += 1
            split = splits.get(aid)
            if split is None:
                errors.append(f"Matrix row references unknown publication: {aid}")
            else:
                if row["partition"] != split["partition"]:
                    errors.append(f"Partition mismatch for {aid}/{citation_key}")
                if row["label_source"] != split["label_source"]:
                    errors.append(f"Label source mismatch for {aid}/{citation_key}")
            if len(errors) >= 100:
                break
    finish_entry()

    missing_entries = set(labels_by_key) - completed_entries
    if missing_entries:
        errors.append(f"{len(missing_entries)} labeled entries have no feature-matrix rows")
    expected_pubs = {row["arxiv_id"] for row in split_rows}
    if len(expected_pubs) != 505:
        errors.append(f"Expected 505 selected publications, found {len(expected_pubs)}")
    manual_pubs = {row["arxiv_id"] for row in split_rows if row["label_source"] == "manual"}
    auto_pubs = {row["arxiv_id"] for row in split_rows if row["label_source"] == "auto"}
    if len(manual_pubs) != 5 or len(auto_pubs) != 500:
        errors.append(f"Expected 5 manual/500 auto publications, found {len(manual_pubs)}/{len(auto_pubs)}")

    print(json.dumps({**counts, "selected_publications": len(expected_pubs), "manual_publications": len(manual_pubs), "auto_publications": len(auto_pubs), "validation_error_count": len(errors), "errors_sample": errors[:25]}, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
