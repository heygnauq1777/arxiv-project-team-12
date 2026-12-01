#!/usr/bin/env python3
"""Interactively review M3 labels in the terminal and checkpoint each decision."""

from __future__ import annotations

import argparse
import csv
import os
import re
import tempfile
import textwrap
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path


FIELDS = [
    "arxiv_id",
    "citation_key",
    "groundtruth_arxiv_id",
    "label_source",
    "annotator",
    "notes",
]


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        return list(reader.fieldnames or []), list(reader)


def write_csv_atomic(path: Path, rows: list[dict[str, str]]) -> None:
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def braced_value(text: str, open_index: int) -> str:
    """Return a balanced brace group's contents, respecting escaped braces."""
    if open_index >= len(text) or text[open_index] != "{":
        return ""
    depth, escaped, out = 1, False, []
    for char in text[open_index + 1 :]:
        if escaped:
            out.append(char)
            escaped = False
        elif char == "\\":
            out.append(char)
            escaped = True
        elif char == "{":
            depth += 1
            out.append(char)
        elif char == "}":
            depth -= 1
            if depth == 0:
                return re.sub(r"\s+", " ", "".join(out)).strip()
            out.append(char)
        else:
            out.append(char)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def assignment_value(entry: str, field: str) -> str:
    match = re.search(r"\b" + re.escape(field) + r"\s*=\s*", entry, flags=re.IGNORECASE)
    if not match:
        return ""
    i = match.end()
    while i < len(entry) and entry[i].isspace():
        i += 1
    if i >= len(entry):
        return ""
    if entry[i] == "{":
        return braced_value(entry, i)
    if entry[i] == '"':
        out, escaped = [], False
        for char in entry[i + 1 :]:
            if escaped:
                out.append(char)
                escaped = False
            elif char == "\\":
                out.append(char)
                escaped = True
            elif char == '"':
                break
            else:
                out.append(char)
        return re.sub(r"\s+", " ", "".join(out)).strip()
    end = entry.find(",", i)
    return entry[i : end if end >= 0 else len(entry)].strip()


def macro_group(text: str, macro: str, field: str) -> str:
    pattern = rf"\\{macro}\s*\{{\s*{re.escape(field)}\s*\}}\s*"
    match = re.search(pattern, text, flags=re.IGNORECASE)
    if not match:
        return ""
    i = match.end()
    while i < len(text) and text[i].isspace():
        i += 1
    return braced_value(text, i)


def command_group(text: str, command: str) -> str:
    match = re.search(rf"\\{re.escape(command)}\s*", text, flags=re.IGNORECASE)
    if not match:
        return ""
    i = match.end()
    while i < len(text) and text[i].isspace():
        i += 1
    return braced_value(text, i)


def clean_tex(text: str) -> str:
    text = re.sub(r"\\(?:enquote|textit|emph|textbf|textrm|textnormal)\s*", "", text)
    text = re.sub(r"\\[a-zA-Z]+\s*", "", text)
    text = text.replace("~", " ")
    text = re.sub(r"[{}]", "", text)
    return re.sub(r"\s+", " ", text).strip(" ,")


def bib_field(entry: str, field: str) -> str:
    """Extract normal BibTeX fields and common REVTeX \bibfield/\bibinfo notes."""
    value = assignment_value(entry, field)
    if value:
        return clean_tex(value)

    note = assignment_value(entry, "note")
    block = macro_group(note, "bibfield", field)
    if field.lower() == "author" and block:
        names = []
        pattern = r"\\bibinfo\s*\{\s*author\s*\}\s*"
        for match in re.finditer(pattern, block, flags=re.IGNORECASE):
            start = match.end()
            while start < len(block) and block[start].isspace():
                start += 1
            author = braced_value(block, start)
            if not author:
                continue
            first = command_group(author, "bibfnamefont")
            last = command_group(author, "bibnamefont")
            if first or last:
                names.append(clean_tex((first + " " + last).strip()))
            else:
                names.append(clean_tex(author))
        return "; ".join(name for name in names if name)

    if field.lower() in {"title", "journal", "year", "volume", "pages", "doi"}:
        value = macro_group(block or note, "bibinfo", field)
        if value:
            return clean_tex(value)
        if field.lower() == "title":
            return clean_tex(block)
    return clean_tex(block)


def normalized(text: str) -> str:
    text = text.lower()
    text = re.sub(r"\\[a-zA-Z]+", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def candidate_score(title: str, candidate_title: str) -> float:
    left, right = normalized(title), normalized(candidate_title)
    if not left or not right:
        return 0.0
    a, b = set(left.split()), set(right.split())
    overlap = len(a & b) / max(len(a | b), 1)
    return 0.65 * SequenceMatcher(None, left, right).ratio() + 0.35 * overlap


def print_progress(rows: list[dict[str, str]]) -> None:
    complete = sum(
        bool(row["annotator"])
        and (bool(row["groundtruth_arxiv_id"]) or row["notes"] == "reviewed_no_match")
        for row in rows
    )
    uncertain = sum((row["notes"] or "").lower().startswith("uncertain:") for row in rows)
    print(f"Progress: complete {complete}/{len(rows)}; uncertain/incomplete {len(rows)-complete} (uncertain={uncertain})")


def show_candidates(rows: list[dict[str, str]], limit: int | None = None) -> None:
    display = rows if limit is None else rows[:limit]
    for index, row in enumerate(display, start=1):
        title = row.get("candidate_title", "") or "(title unavailable)"
        print(f"  {index:>3}. {row.get('candidate_arxiv_id','')} | {title}")
        detail = " | ".join(
            part for part in (
                row.get("candidate_authors", ""),
                row.get("candidate_year", ""),
                row.get("candidate_doi", ""),
            ) if part
        )
        if detail:
            print("       " + textwrap.shorten(detail, width=170, placeholder="..."))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/m3"))
    parser.add_argument("--partition", choices=("train", "valid", "test"), help="Review only one manual split")
    parser.add_argument("--annotator", help="Your name or identifier; otherwise prompted once")
    args = parser.parse_args()

    labels_path = args.data_dir / "manual_labels.csv"
    fields, labels = read_csv(labels_path)
    if fields != FIELDS:
        raise SystemExit(f"Unexpected manual_labels.csv schema: {fields}")
    _, entries = read_csv(args.data_dir / "manual_entries.csv")
    _, candidates = read_csv(args.data_dir / "manual_candidate_options.csv")
    split_fields, splits = read_csv(args.data_dir / "publication_splits.csv")
    if not {"arxiv_id", "label_source", "partition"}.issubset(split_fields):
        raise SystemExit("publication_splits.csv is missing required columns")

    split_by_paper = {row["arxiv_id"]: row for row in splits}
    manual_papers = {row["arxiv_id"] for row in labels}
    if any(paper not in split_by_paper or split_by_paper[paper]["label_source"] != "manual" for paper in manual_papers):
        raise SystemExit("A manual label publication has no matching manual split assignment")
    partition_counts = Counter(split_by_paper[paper]["partition"] for paper in manual_papers)
    if partition_counts != Counter({"train": 3, "valid": 1, "test": 1}):
        raise SystemExit(f"Manual split must remain 3/1/1; found {dict(partition_counts)}")

    entry_by_key = {}
    for row in entries:
        key = (row["arxiv_id"], row["citation_key"])
        if key in entry_by_key:
            raise SystemExit(f"Duplicate manual_entries key: {key}")
        entry_by_key[key] = row
    candidates_by_key: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for row in candidates:
        candidates_by_key[(row["arxiv_id"], row["citation_key"])].append(row)

    label_by_key = {}
    for row in labels:
        key = (row["arxiv_id"], row["citation_key"])
        if key in label_by_key:
            raise SystemExit(f"Duplicate manual_labels key: {key}")
        label_by_key[key] = row
        groundtruth = row["groundtruth_arxiv_id"]
        if groundtruth and not any(c["candidate_arxiv_id"] == groundtruth for c in candidates_by_key.get(key, [])):
            raise SystemExit(f"Existing groundtruth is not a candidate for {key}: {groundtruth}")

    annotator = args.annotator or input("Annotator name/ID (used after each reviewed row): ").strip()
    if not annotator:
        raise SystemExit("Annotator name/ID is required")

    target_rows = []
    for key, row in label_by_key.items():
        partition = split_by_paper[row["arxiv_id"]]["partition"]
        if args.partition and partition != args.partition:
            continue
        completed = bool(row["annotator"]) and (bool(row["groundtruth_arxiv_id"]) or row["notes"] == "reviewed_no_match")
        if not completed:
            target_rows.append((key, row, partition))
    print(f"Manual split train/valid/test={partition_counts['train']}/{partition_counts['valid']}/{partition_counts['test']}")
    print(f"Rows to review in this run: {len(target_rows)}")
    if not target_rows:
        print("No incomplete rows in the selected scope.")
        return 0

    for number, (key, row, partition) in enumerate(target_rows, start=1):
        entry = entry_by_key.get(key)
        if not entry:
            raise SystemExit(f"No BibTeX entry found for {key}")
        options = candidates_by_key.get(key, [])
        citation_title = bib_field(entry.get("bibtex_entry", ""), "title")
        citation_author = bib_field(entry.get("bibtex_entry", ""), "author")
        citation_year = bib_field(entry.get("bibtex_entry", ""), "year")
        citation_doi = bib_field(entry.get("bibtex_entry", ""), "doi")
        citation_note = clean_tex(assignment_value(entry.get("bibtex_entry", ""), "note"))
        print("\n" + "=" * 100)
        print(f"[{number}/{len(target_rows)}] {row['arxiv_id']} | {row['citation_key']} | partition={partition} | candidates={len(options)}")
        if citation_title:
            print(f"Citation title: {citation_title}")
            print(f"Citation author: {textwrap.shorten(citation_author, width=240, placeholder='...') or '(not parsed)'}")
            print(f"Citation year: {citation_year or '(not parsed)'} | DOI: {citation_doi or '(not parsed)'}")
        else:
            print("This entry stores the citation as an unstructured BibTeX note; review its text below:")
            for line in textwrap.wrap(citation_note or "(no note text)", width=116):
                print("  " + line)
        print(f"BibTeX source: {entry.get('source_version_id','')} / {entry.get('source_file','')}")

        ranked = sorted(options, key=lambda c: candidate_score(citation_title, c.get("candidate_title", "")), reverse=True)
        if ranked and citation_title:
            print("Top title-overlap suggestions (not labels; verify manually):")
            for candidate in ranked[:5]:
                score = candidate_score(citation_title, candidate.get("candidate_title", ""))
                print(f"  {candidate.get('candidate_arxiv_id','')} | {score:.0%} | {candidate.get('candidate_title','')}")
        print("Commands: type a candidate arxiv ID to match; search <words>; list; n after list; u:reason; s skip; q quit")

        listed_all = False
        while True:
            command = input("Choice> ").strip()
            lower = command.lower()
            if lower in {"q", "quit"}:
                print("Stopped. Decisions already entered were saved after each row.")
                return 0
            if lower in {"s", "skip"}:
                break
            if lower == "list":
                show_candidates(options)
                listed_all = True
                continue
            if lower.startswith("search "):
                query = normalized(command[7:])
                matches = [c for c in options if query in normalized(" ".join((c.get("candidate_title", ""), c.get("candidate_authors", ""), c.get("candidate_doi", ""))))]
                print(f"Found {len(matches)} candidate(s):")
                show_candidates(matches)
                continue
            if lower == "n":
                if not listed_all:
                    print("To record no match, first use 'list' to display every candidate for this citation.")
                    continue
                row["groundtruth_arxiv_id"] = ""
                row["annotator"] = annotator
                row["notes"] = "reviewed_no_match"
                write_csv_atomic(labels_path, labels)
                print("Saved reviewed_no_match.")
                print_progress(labels)
                break
            if lower.startswith("u:"):
                reason = command[2:].strip()
                if not reason:
                    print("Add a reason, e.g. u: title similar but author/year differ")
                    continue
                row["groundtruth_arxiv_id"] = ""
                row["annotator"] = annotator
                row["notes"] = "uncertain: " + reason
                write_csv_atomic(labels_path, labels)
                print("Saved as uncertain; it remains incomplete.")
                print_progress(labels)
                break
            match = next((c for c in options if c["candidate_arxiv_id"] == command), None)
            if match:
                row["groundtruth_arxiv_id"] = match["candidate_arxiv_id"]
                row["annotator"] = annotator
                row["notes"] = input("Optional notes (Enter to leave blank): ").strip()
                write_csv_atomic(labels_path, labels)
                print("Saved this label.")
                print_progress(labels)
                break
            print("Enter a listed candidate_arxiv_id, search <words>, list, n, u:<reason>, s, or q.")

        if row["notes"] == "reviewed_no_match":
            print("This row already records reviewed_no_match; it is not changed by skip.")

    print("Reached the end of the selected rows. Rerun the script to revisit uncertain or skipped rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
