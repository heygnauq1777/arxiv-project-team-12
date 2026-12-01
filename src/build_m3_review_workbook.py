#!/usr/bin/env python3
"""Build a Calc-friendly review workbook from the M3 manual-label CSV files."""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.table import Table, TableStyleInfo


LABEL_FIELDS = [
    "arxiv_id",
    "citation_key",
    "groundtruth_arxiv_id",
    "label_source",
    "annotator",
    "notes",
]
ENTRY_FIELDS = [
    "arxiv_id",
    "citation_key",
    "entry_type",
    "source_kind",
    "source_version_id",
    "source_file",
    "bibtex_entry",
]
CANDIDATE_FIELDS = [
    "arxiv_id",
    "citation_key",
    "candidate_arxiv_id",
    "candidate_title",
    "candidate_authors",
    "candidate_year",
    "candidate_doi",
]


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_table(ws, headers, rows, name, widths, row_height=26):
    start_row = 5
    for col, header in enumerate(headers, start=2):
        cell = ws.cell(start_row, col, header)
        cell.fill = PatternFill("solid", fgColor="17365D")
        cell.font = Font(name="Helvetica Neue", size=10, bold=True, color="FFFFFF")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for row_index, row in enumerate(rows, start=start_row + 1):
        for col_index, value in enumerate(row, start=2):
            cell = ws.cell(row_index, col_index, "" if value is None else value)
            cell.font = Font(name="Helvetica Neue", size=10, color="1F2937")
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.border = Border(bottom=Side(style="hair", color="E5E7EB"))
        ws.row_dimensions[row_index].height = row_height

    last_row = start_row + len(rows)
    last_col = len(headers) + 1
    ref = f"B{start_row}:{ws.cell(1, last_col).column_letter}{last_row}"
    table = Table(displayName=name, ref=ref)
    table.tableStyleInfo = TableStyleInfo(
        name="TableStyleMedium2",
        showFirstColumn=False,
        showLastColumn=False,
        showRowStripes=True,
        showColumnStripes=False,
    )
    ws.add_table(table)
    for column, width in widths.items():
        ws.column_dimensions[column].width = width
    ws.freeze_panes = "B6"
    ws.sheet_view.showGridLines = False
    return last_row


def setup_sheet(ws, tab_color: str, last_row: int, last_col: int):
    ws.sheet_properties.tabColor = tab_color
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 2.8
    ws.row_dimensions[1].height = 15
    ws.row_dimensions[4].height = 6
    for row in ws.iter_rows(min_row=1, max_row=max(last_row, 4), min_col=1, max_col=last_col):
        for cell in row:
            cell.font = Font(name="Helvetica Neue", size=10, color="1F2937")
            cell.alignment = Alignment(vertical="center")


def add_title(ws, last_col: int, text: str):
    ws.cell(2, 2, text)
    line = Side(style="thin", color="9FBAD0")
    for col in range(2, last_col + 1):
        cell = ws.cell(2, col)
        cell.font = Font(name="Helvetica Neue", size=14, bold=True, color="17365D")
        cell.border = Border(bottom=line)
        cell.alignment = Alignment(vertical="center")
    ws.row_dimensions[2].height = 26


def build(data_dir: Path, output: Path):
    labels = read_csv(data_dir / "manual_labels.csv")
    entries = read_csv(data_dir / "manual_entries.csv")
    candidates = read_csv(data_dir / "manual_candidate_options.csv")
    splits = read_csv(data_dir / "publication_splits.csv")
    partition_by_paper = {row["arxiv_id"]: row["partition"] for row in splits}
    candidate_counts = Counter((row["arxiv_id"], row["citation_key"]) for row in candidates)

    wb = Workbook()
    guide = wb.active
    guide.title = "Guide"
    label_ws = wb.create_sheet("Labels")
    entry_ws = wb.create_sheet("Entries")
    candidate_ws = wb.create_sheet("Candidates")

    # Guide tab
    setup_sheet(guide, "73869A", 21, 7)
    add_title(guide, 7, "M3 manual labeling review")
    guide["B3"] = "Review instructions and source data for the 100 manual-label rows."
    guide["B3"].font = Font(name="Helvetica Neue", size=10, italic=True, color="56616F")
    guide["B4"] = None
    guide["B5"] = "Workflow"
    for col in range(2, 8):
        guide.cell(5, col).fill = PatternFill("solid", fgColor="DCE6F1")
        guide.cell(5, col).font = Font(name="Helvetica Neue", size=10, bold=True, color="17365D")
    steps = [
        "Filter Labels by arxiv_id and citation_key. Use partition_reference_only to preserve the train/valid/test assignment.",
        "Find the same pair in Entries and inspect the full bibtex_entry, source version, and source file.",
        "Filter Candidates by the same arxiv_id and citation_key. Compare title, authors, year, and DOI against the cited work.",
        "After review, enter the matching candidate_arxiv_id in groundtruth_arxiv_id and your name in annotator.",
        "If no candidate matches after review, leave groundtruth_arxiv_id blank and write exactly reviewed_no_match in notes. If uncertain, explain why in notes and leave the row incomplete.",
    ]
    for row, text in enumerate(steps, start=6):
        guide.cell(row, 2, str(row - 5))
        guide.cell(row, 2).font = Font(name="Helvetica Neue", size=10, bold=True, color="17365D")
        guide.cell(row, 2).alignment = Alignment(horizontal="center", vertical="center")
        guide.merge_cells(start_row=row, start_column=3, end_row=row, end_column=7)
        guide.cell(row, 3, text)
        guide.cell(row, 3).alignment = Alignment(vertical="center", wrap_text=True)
        guide.row_dimensions[row].height = 42

    guide["B12"] = "Data and partitions"
    for col in range(2, 8):
        guide.cell(12, col).fill = PatternFill("solid", fgColor="DCE6F1")
        guide.cell(12, col).font = Font(name="Helvetica Neue", size=10, bold=True, color="17365D")
    facts = [
        ("Manual labels", f"{len(labels)} rows. The Labels sheet includes two reference-only columns before the six original label fields."),
        ("BibTeX entries", f"{len(entries)} rows, joined using arxiv_id + citation_key."),
        ("Candidate options", f"{len(candidates)} rows. Filter by both arxiv_id and citation_key."),
        ("Manual publication split", "3 train, 1 valid, 1 test."),
        ("Automatic publication split", "498 train, 1 valid, 1 test; source split assignments are unchanged."),
    ]
    for row, (label, description) in enumerate(facts, start=13):
        guide.cell(row, 2, label).font = Font(name="Helvetica Neue", size=10, bold=True, color="17365D")
        guide.merge_cells(start_row=row, start_column=3, end_row=row, end_column=7)
        guide.cell(row, 3, description)
        guide.cell(row, 3).alignment = Alignment(vertical="center", wrap_text=True)
        guide.row_dimensions[row].height = 30

    guide["B19"] = "Important"
    guide["B19"].fill = PatternFill("solid", fgColor="FCE8B2")
    guide["B19"].font = Font(name="Helvetica Neue", size=10, bold=True, color="6B4F00")
    guide.merge_cells("C19:G19")
    guide["C19"] = "Partition and candidate_count columns are display-only references. Do not copy them into manual_labels.csv. Copy back only the six original label fields."
    guide["C19"].alignment = Alignment(vertical="center", wrap_text=True)
    guide.merge_cells("B20:G20")
    guide["B20"] = "No candidate has been selected and no row has been marked reviewed_no_match. Ground-truth decisions require human source review."
    guide["B20"].font = Font(name="Helvetica Neue", size=10, color="6B4F00")
    guide["B20"].alignment = Alignment(vertical="center", wrap_text=True)
    guide.row_dimensions[19].height = 42
    guide.row_dimensions[20].height = 36
    guide.column_dimensions["B"].width = 22
    guide.column_dimensions["C"].width = 27
    for col in "DEFG":
        guide.column_dimensions[col].width = 22

    # Label sheet: partition and candidate count are informative only.
    setup_sheet(label_ws, "C58B39", len(labels) + 4, 9)
    add_title(label_ws, 9, "Manual labels and split reference")
    label_ws.merge_cells("B3:I3")
    label_ws["B3"] = "Match arxiv_id + citation_key across Entries and Candidates. The first two columns are reference-only; the last six fields match manual_labels.csv."
    label_ws["B3"].font = Font(name="Helvetica Neue", size=10, italic=True, color="56616F")
    label_ws["B3"].alignment = Alignment(wrap_text=True, vertical="center")
    label_ws.row_dimensions[3].height = 30
    label_headers = ["partition_reference_only", "candidate_count_reference_only", *LABEL_FIELDS]
    label_rows = []
    for row in labels:
        label_rows.append([
            partition_by_paper.get(row["arxiv_id"], "missing_split"),
            candidate_counts[(row["arxiv_id"], row["citation_key"])],
            *(row.get(field, "") or "" for field in LABEL_FIELDS),
        ])
    last_label = write_table(
        label_ws, label_headers, label_rows, "M3ManualLabels",
        {"B": 22, "C": 22, "D": 16, "E": 34, "F": 22, "G": 16, "H": 22, "I": 50},
        row_height=30,
    )
    for row in range(6, last_label + 1):
        for col in (2, 3):
            label_ws.cell(row, col).fill = PatternFill("solid", fgColor="EEF2F6")
        for col in (6, 8, 9):
            label_ws.cell(row, col).fill = PatternFill("solid", fgColor="FFF2CC")
    label_ws.auto_filter.ref = f"B5:I{last_label}"

    # BibTeX input sheet
    setup_sheet(entry_ws, "527C91", len(entries) + 4, 8)
    add_title(entry_ws, 8, "BibTeX entries")
    entry_ws.merge_cells("B3:H3")
    entry_ws["B3"] = "Find the matching arxiv_id + citation_key and inspect the complete BibTeX entry and its source location."
    entry_ws["B3"].font = Font(name="Helvetica Neue", size=10, italic=True, color="56616F")
    entry_ws["B3"].alignment = Alignment(wrap_text=True, vertical="center")
    entry_ws.row_dimensions[3].height = 28
    entry_rows = [[row.get(field, "") or "" for field in ENTRY_FIELDS] for row in entries]
    last_entry = write_table(
        entry_ws, ENTRY_FIELDS, entry_rows, "M3BibEntries",
        {"B": 16, "C": 34, "D": 16, "E": 18, "F": 22, "G": 42, "H": 96},
        row_height=58,
    )
    entry_ws.auto_filter.ref = f"B5:H{last_entry}"

    # Candidate sheet
    setup_sheet(candidate_ws, "527C91", len(candidates) + 4, 8)
    add_title(candidate_ws, 8, "Reference candidate options")
    candidate_ws.merge_cells("B3:H3")
    candidate_ws["B3"] = "Filter by arxiv_id and citation_key. Each row is one candidate; compare the available metadata before labeling."
    candidate_ws["B3"].font = Font(name="Helvetica Neue", size=10, italic=True, color="56616F")
    candidate_ws["B3"].alignment = Alignment(wrap_text=True, vertical="center")
    candidate_ws.row_dimensions[3].height = 28
    candidate_rows = [[row.get(field, "") or "" for field in CANDIDATE_FIELDS] for row in candidates]
    last_candidate = write_table(
        candidate_ws, CANDIDATE_FIELDS, candidate_rows, "M3CandidateOptions",
        {"B": 16, "C": 34, "D": 20, "E": 62, "F": 46, "G": 14, "H": 42},
        row_height=34,
    )
    candidate_ws.auto_filter.ref = f"B5:H{last_candidate}"

    output.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output)

    # Verify the saved workbook has expected rows, schemas, blank annotation fields, and partitions.
    check = load_workbook(output, data_only=True, read_only=False)
    assert check.sheetnames == ["Guide", "Labels", "Entries", "Candidates"]
    assert check["Labels"].max_row == len(labels) + 5
    assert check["Entries"].max_row == len(entries) + 5
    assert check["Candidates"].max_row == len(candidates) + 5
    assert [check["Labels"].cell(5, col).value for col in range(4, 10)] == LABEL_FIELDS
    assert all(check["Labels"].cell(row, 6).value in (None, "") for row in range(6, last_label + 1))
    assert all(check["Labels"].cell(row, 8).value in (None, "") for row in range(6, last_label + 1))
    assert all(check["Labels"].cell(row, 9).value in (None, "") for row in range(6, last_label + 1))
    assert all(
        check["Labels"].cell(row, 2).value == partition_by_paper[labels[row - 6]["arxiv_id"]]
        for row in range(6, last_label + 1)
    )
    print(json.dumps({
        "output": str(output),
        "rows": {"labels": len(labels), "entries": len(entries), "candidates": len(candidates), "splits": len(splits)},
        "candidate_keys": len(candidate_counts),
        "manual_partition_counts": {
            partition: sum(partition_by_paper.get(row["arxiv_id"]) == partition for row in labels)
            for partition in ("train", "valid", "test")
        },
        "label_headers": [check["Labels"].cell(5, col).value for col in range(2, 10)],
    }, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/m3"))
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("outputs/m3-manual-review/m3_manual_label_review.xlsx"),
    )
    args = parser.parse_args()
    build(args.data_dir, args.output)


if __name__ == "__main__":
    main()
