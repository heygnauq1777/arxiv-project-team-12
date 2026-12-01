"""Prepare publication splits and human-labeling sheets for M3.

This creates empty manual ground-truth labels; it never predicts or fills them.
BibTeX records are currently deduplicated only by (arxiv_id, citation_key) for
selection. Rebuild/reconcile the sheets if M2 later changes keys during its
required cross-version deduplication.

Run from repository root:
    python src/prepare_m3_labeling.py --members 1
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
from collections import defaultdict
from pathlib import Path
from typing import Any


DEFAULT_BIBTEX = Path("data/arxiv/parsed_m2/bibtex.jsonl")
DEFAULT_REFERENCES = Path("data/s2/references.jsonl")
DEFAULT_OUT = Path("data/m3")


def read_jsonl(path: Path):
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as exc:
                raise SystemExit(f"Invalid JSON in {path}:{line_number}: {exc}") from exc


def field_richness(row: dict[str, Any]) -> tuple[int, int, int]:
    fields = row.get("parsed_fields") or {}
    bibtex = row.get("bibtex_entry") or ""
    present = set(fields)
    for name in ("author", "title", "year", "doi", "journal", "url"):
        if re.search(rf"\b{re.escape(name)}\s*=", bibtex, re.I):
            present.add(name)
    return (len(present), int(bool(row.get("cited"))), len(bibtex))


def ref_year(row: dict[str, Any]) -> str:
    year = row.get("year")
    if year is not None:
        return str(year)
    date = row.get("publicationDate") or row.get("publication_date") or ""
    return str(date)[:4] if date else ""


def ref_authors(row: dict[str, Any]) -> str:
    authors = row.get("authors") or []
    names = []
    for author in authors:
        if isinstance(author, dict):
            name = author.get("name") or author.get("authorName") or ""
        else:
            name = str(author)
        if name:
            names.append(name)
    return "; ".join(names)


def write_csv(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--members", type=int, required=True, help="Number of team members (k)")
    cli.add_argument("--bibtex", type=Path, default=DEFAULT_BIBTEX)
    cli.add_argument("--references", type=Path, default=DEFAULT_REFERENCES)
    cli.add_argument("--out", type=Path, default=DEFAULT_OUT)
    cli.add_argument("--min-bibtex", type=int, default=20)
    cli.add_argument("--min-candidates", type=int, default=20)
    cli.add_argument("--manual-entry-count", type=int, default=20)
    cli.add_argument("--seed", type=int, default=20261201)
    args = cli.parse_args()
    if args.members < 1 or args.min_bibtex < 20 or args.min_candidates < 1 or args.manual_entry_count < 20:
        cli.error("members/minimums must be positive; per-publication manual minimum cannot be below 20")

    manual_publication_count = 5 * args.members
    manual_entry_floor = 100 * args.members
    auto_publication_count = max(
        (10 * (5000 - manual_publication_count) + 99) // 100,
        2 * args.members,
    )
    if args.manual_entry_count * manual_publication_count < manual_entry_floor:
        cli.error("manual-entry-count does not meet the required total manual labeling floor")

    # Count distinct keys without retaining the multi-gigabyte record payloads.
    print(f"Counting BibTeX keys from {args.bibtex} ...", flush=True)
    bib_keys_by_paper: dict[str, set[str]] = defaultdict(set)
    for row in read_jsonl(args.bibtex):
        arxiv_id, key = row.get("arxiv_id"), row.get("citation_key")
        if not arxiv_id or not key:
            continue
        bib_keys_by_paper[arxiv_id].add(key)

    print(f"Loading arXiv-keyed reference candidates from {args.references} ...", flush=True)
    references: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in read_jsonl(args.references):
        arxiv_id = row.get("arxiv_id")
        if not arxiv_id or row.get("status") != "ok":
            continue
        paper_data = row.get("data") or {}
        for ref in paper_data.get("references") or []:
            external_ids = ref.get("externalIds") or {}
            ref_id = external_ids.get("ArXiv")
            if not ref_id:
                continue
            ref_id = str(ref_id).strip()
            if not ref_id:
                continue
            normalized = {
                "candidate_arxiv_id": ref_id,
                "candidate_title": ref.get("title") or "",
                "candidate_authors": ref_authors(ref),
                "candidate_year": ref_year(ref),
                "candidate_doi": (external_ids.get("DOI") or ""),
            }
            # Keep the most informative record if S2 repeats an arXiv reference.
            old = references[arxiv_id].get(ref_id)
            score = sum(bool(value) for value in normalized.values())
            old_score = sum(bool(value) for value in old.values()) if old else -1
            if score > old_score:
                references[arxiv_id][ref_id] = normalized

    eligible = [
        aid for aid in bib_keys_by_paper
        if len(bib_keys_by_paper[aid]) >= args.min_bibtex
        and len(references.get(aid, {})) >= args.min_candidates
    ]
    eligible.sort()

    manual_pool = [aid for aid in eligible if len(bib_keys_by_paper[aid]) <= 100]
    if len(manual_pool) < manual_publication_count:
        manual_pool = eligible
    rng = random.Random(args.seed)
    rng.shuffle(manual_pool)
    if len(manual_pool) < manual_publication_count:
        raise SystemExit(
            f"Need {manual_publication_count} manual publications; found {len(manual_pool)} eligible."
        )
    manual_ids = manual_pool[:manual_publication_count]

    manual_set = set(manual_ids)
    auto_pool = [aid for aid in eligible if aid not in manual_set]
    rng.shuffle(auto_pool)
    if len(auto_pool) < auto_publication_count:
        raise SystemExit(
            f"Need {auto_publication_count} automatic publications; found {len(auto_pool)} eligible after manual selection."
        )
    auto_ids = auto_pool[:auto_publication_count]
    print(f"Selected {len(manual_ids)} manual and {len(auto_ids)} automatic publications; preparing manual rows ...", flush=True)

    def assign_splits(ids: list[str], train_n: int, valid_n: int, test_n: int) -> dict[str, str]:
        shuffled = list(ids)
        rng.shuffle(shuffled)
        result = {}
        cursor = 0
        for split, count in (("train", train_n), ("valid", valid_n), ("test", test_n)):
            for aid in shuffled[cursor : cursor + count]:
                result[aid] = split
            cursor += count
        if cursor != len(shuffled):
            raise ValueError("split counts do not sum to selected publication count")
        return result

    manual_splits = assign_splits(manual_ids, 3 * args.members, args.members, args.members)
    auto_splits = assign_splits(
        auto_ids,
        auto_publication_count - 2 * args.members,
        args.members,
        args.members,
    )

    split_rows = []
    for aid in manual_ids:
        split_rows.append({
            "arxiv_id": aid,
            "label_source": "manual",
            "partition": manual_splits[aid],
            "distinct_bibtex_entries": len(bib_keys_by_paper[aid]),
            "arxiv_reference_candidates": len(references[aid]),
        })
    for aid in auto_ids:
        split_rows.append({
            "arxiv_id": aid,
            "label_source": "auto",
            "partition": auto_splits[aid],
            "distinct_bibtex_entries": len(bib_keys_by_paper[aid]),
            "arxiv_reference_candidates": len(references[aid]),
        })

    label_rows = []
    entry_rows = []
    candidate_rows = []
    manual_entries_by_paper: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in read_jsonl(args.bibtex):
        aid, key = row.get("arxiv_id"), row.get("citation_key")
        if aid not in manual_set or not key:
            continue
        current = manual_entries_by_paper[aid].get(key)
        if current is None or field_richness(row) > field_richness(current):
            manual_entries_by_paper[aid][key] = row

    for aid in manual_ids:
        selected_entries = sorted(
            manual_entries_by_paper[aid].values(),
            key=lambda row: (field_richness(row), row["citation_key"]),
            reverse=True,
        )[: args.manual_entry_count]
        if len(selected_entries) < args.manual_entry_count:
            raise SystemExit(f"{aid} has too few distinct BibTeX entries for the manual sheet")
        for row in selected_entries:
            key = row["citation_key"]
            label_rows.append({
                "arxiv_id": aid,
                "citation_key": key,
                "groundtruth_arxiv_id": "",
                "label_source": "manual",
                "annotator": "",
                "notes": "",
            })
            entry_rows.append({
                "arxiv_id": aid,
                "citation_key": key,
                "entry_type": row.get("entry_type") or "",
                "source_kind": row.get("source_kind") or "",
                "source_version_id": row.get("version_id") or "",
                "source_file": row.get("source_file") or "",
                "bibtex_entry": row.get("bibtex_entry") or row.get("raw_bibtex") or "",
            })
            for candidate in sorted(references[aid].values(), key=lambda ref: ref["candidate_arxiv_id"]):
                candidate_rows.append({"arxiv_id": aid, "citation_key": key, **candidate})

    args.out.mkdir(parents=True, exist_ok=True)
    write_csv(
        args.out / "publication_splits.csv",
        ["arxiv_id", "label_source", "partition", "distinct_bibtex_entries", "arxiv_reference_candidates"],
        split_rows,
    )
    write_csv(
        args.out / "manual_labels.csv",
        ["arxiv_id", "citation_key", "groundtruth_arxiv_id", "label_source", "annotator", "notes"],
        label_rows,
    )
    write_csv(
        args.out / "manual_entries.csv",
        ["arxiv_id", "citation_key", "entry_type", "source_kind", "source_version_id", "source_file", "bibtex_entry"],
        entry_rows,
    )
    write_csv(
        args.out / "manual_candidate_options.csv",
        ["arxiv_id", "citation_key", "candidate_arxiv_id", "candidate_title", "candidate_authors", "candidate_year", "candidate_doi"],
        candidate_rows,
    )

    summary = {
        "team_members_k": args.members,
        "seed": args.seed,
        "min_distinct_bibtex_entries_per_publication": args.min_bibtex,
        "min_arxiv_reference_candidates_per_publication": args.min_candidates,
        "eligible_publications": len(eligible),
        "manual_publications": len(manual_ids),
        "manual_entry_labels_to_fill": len(label_rows),
        "automatic_publications": len(auto_ids),
        "manual_partition_counts": {split: list(manual_splits.values()).count(split) for split in ("train", "valid", "test")},
        "automatic_partition_counts": {split: list(auto_splits.values()).count(split) for split in ("train", "valid", "test")},
        "manual_publication_ids": manual_ids,
        "automatic_publication_ids": auto_ids,
        "warning": "Provisional: M2 BibTeX is deduplicated here by arxiv_id and citation_key only; reconcile after required cross-version BibTeX deduplication.",
    }
    (args.out / "selection_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    print(f"Eligible publications (>= {args.min_bibtex} distinct BibTeX keys and >= {args.min_candidates} arXiv candidates): {len(eligible)}")
    print(f"Manual: {len(manual_ids)} publications; {len(label_rows)} blank label rows; split={summary['manual_partition_counts']}")
    print(f"Automatic: {len(auto_ids)} publications; split={summary['automatic_partition_counts']}")
    print(f"Created labeling files in {args.out}")
    print("Manual publication IDs:", ", ".join(manual_ids))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
