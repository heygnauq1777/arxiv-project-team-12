#!/usr/bin/env python3
"""Safely copy the six manual-label fields from the M3 review workbook to CSV."""

from __future__ import annotations

import argparse
import csv
from collections import Counter
from pathlib import Path

from openpyxl import load_workbook


FIELDS = [
    "arxiv_id",
    "citation_key",
    "groundtruth_arxiv_id",
    "label_source",
    "annotator",
    "notes",
]
KEY = ("arxiv_id", "citation_key")


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        return list(reader.fieldnames or []), list(reader)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, default=Path("data/m3"))
    parser.add_argument("--apply", action="store_true", help="Write validated workbook labels into manual_labels.csv")
    args = parser.parse_args()

    labels_path = args.data_dir / "manual_labels.csv"
    split_path = args.data_dir / "publication_splits.csv"
    candidates_path = args.data_dir / "manual_candidate_options.csv"
    source_fields, source_rows = read_csv(labels_path)
    if source_fields != FIELDS:
        raise SystemExit(f"Unexpected manual_labels.csv schema: {source_fields}")

    workbook = load_workbook(args.workbook, read_only=True, data_only=True)
    if "Labels" not in workbook.sheetnames:
        raise SystemExit("Workbook must contain a Labels sheet")
    sheet = workbook["Labels"]
    headers = {sheet.cell(5, col).value: col for col in range(2, 10)}
    expected_workbook_fields = {
        "partition_reference_only", "candidate_count_reference_only", *FIELDS
    }
    if set(headers) != expected_workbook_fields:
        raise SystemExit(f"Unexpected Labels sheet headers: {sorted(headers)}")

    workbook_rows = []
    for row_index in range(6, sheet.max_row + 1):
        workbook_rows.append({
            field: "" if sheet.cell(row_index, headers[field]).value is None
            else str(sheet.cell(row_index, headers[field]).value).strip()
            for field in expected_workbook_fields
        })

    def key_of(row):
        return tuple(row[field] for field in KEY)

    source_by_key = {key_of(row): row for row in source_rows}
    review_by_key = {key_of(row): row for row in workbook_rows}
    if len(source_by_key) != len(source_rows) or len(review_by_key) != len(workbook_rows):
        raise SystemExit("Duplicate arxiv_id + citation_key found; resolve duplicates before importing")
    if set(source_by_key) != set(review_by_key):
        raise SystemExit("Workbook keys do not exactly match manual_labels.csv; no changes written")

    splits_fields, split_rows = read_csv(split_path)
    if not {"arxiv_id", "label_source", "partition"}.issubset(splits_fields):
        raise SystemExit("publication_splits.csv is missing required columns")
    split_by_paper = {row["arxiv_id"]: row for row in split_rows}
    manual_papers = {row["arxiv_id"] for row in source_rows}
    partition_counts = Counter()
    for paper in manual_papers:
        split = split_by_paper.get(paper)
        if split is None or split["label_source"] != "manual":
            raise SystemExit(f"Missing or non-manual split assignment for {paper}")
        partition_counts[split["partition"]] += 1
    if partition_counts != Counter({"train": 3, "valid": 1, "test": 1}):
        raise SystemExit(f"Manual publication split is not 3/1/1: {dict(partition_counts)}")

    candidate_fields, candidate_rows = read_csv(candidates_path)
    if not {"arxiv_id", "citation_key", "candidate_arxiv_id"}.issubset(candidate_fields):
        raise SystemExit("manual_candidate_options.csv is missing required columns")
    valid_candidates = {
        (row["arxiv_id"], row["citation_key"], row["candidate_arxiv_id"])
        for row in candidate_rows
    }

    updated = []
    complete = no_match = uncertain = incomplete = 0
    for original in source_rows:
        review = review_by_key[key_of(original)]
        expected_partition = split_by_paper[original["arxiv_id"]]["partition"]
        if review["partition_reference_only"] != expected_partition:
            raise SystemExit(f"Partition reference changed for {original['arxiv_id']}; no changes written")
        if review["label_source"] != original["label_source"]:
            raise SystemExit(f"label_source changed for {original['arxiv_id']} / {original['citation_key']}")

        groundtruth = review["groundtruth_arxiv_id"]
        annotator = review["annotator"]
        notes = review["notes"]
        if groundtruth and (original["arxiv_id"], original["citation_key"], groundtruth) not in valid_candidates:
            raise SystemExit(
                f"Ground truth is not a candidate for {original['arxiv_id']} / {original['citation_key']}: {groundtruth}"
            )
        if notes == "reviewed_no_match" and groundtruth:
            raise SystemExit(f"reviewed_no_match must have blank groundtruth: {original['arxiv_id']} / {original['citation_key']}")
        if notes == "reviewed_no_match":
            no_match += 1
            if annotator:
                complete += 1
            else:
                incomplete += 1
        elif groundtruth:
            if not annotator:
                raise SystemExit(f"Annotator is required for a matched row: {original['arxiv_id']} / {original['citation_key']}")
            complete += 1
        elif notes.lower().startswith("uncertain:"):
            uncertain += 1
        else:
            incomplete += 1

        if not groundtruth and original["groundtruth_arxiv_id"]:
            raise SystemExit(f"Refusing to erase existing groundtruth for {original['arxiv_id']} / {original['citation_key']}")
        if not annotator and original["annotator"]:
            raise SystemExit(f"Refusing to erase existing annotator for {original['arxiv_id']} / {original['citation_key']}")
        if not notes and original["notes"]:
            raise SystemExit(f"Refusing to erase existing notes for {original['arxiv_id']} / {original['citation_key']}")

        updated.append({field: review[field] for field in FIELDS})

    print(
        f"Validated {len(updated)} rows; complete={complete}, reviewed_no_match={no_match}, "
        f"uncertain={uncertain}, incomplete={incomplete}; manual split train/valid/test="
        f"{partition_counts['train']}/{partition_counts['valid']}/{partition_counts['test']}"
    )
    if not args.apply:
        print("Dry run only. Add --apply to write the six validated fields to manual_labels.csv.")
        return 0

    temp_path = labels_path.with_suffix(labels_path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(updated)
    temp_path.replace(labels_path)
    print(f"Updated {labels_path} using only the original six label fields.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
