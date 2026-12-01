#!/usr/bin/env python3
"""Build the M3 candidate matrix and pairwise features for all 505 labeled publications.

For each publication i with m labeled BibTeX entries and n arXiv-keyed reference
candidates, this constructs the m x n candidate matrix row-wise:
- Positive cell (label=1): candidate_arxiv_id == groundtruth_arxiv_id (at most 1 per row).
- Negative cell (label=0): all other candidates in a matched row, AND all n
  candidates in a no-match row (has_positive_in_row=0).

Outputs:
- data/m3/candidate_feature_matrix.csv.gz
- data/m3/feature_matrix_summary.json
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from run_m3_auto_matcher import (
    STOPWORDS,
    normalize_text,
    parse_bib_metadata,
    prepare_candidate,
    read_csv_rows,
)


DEFAULT_M3_DIR = Path("data/m3")

FEATURE_COLUMNS = [
    "exact_arxiv_id_match",
    "exact_doi_match",
    "title_token_jaccard",
    "title_token_dice",
    "title_content_containment",
    "title_char3_jaccard",
    "title_len_ratio",
    "author_surname_jaccard",
    "author_surname_containment",
    "first_author_match",
    "year_exact_match",
    "year_diff_abs",
    "year_preprint_lag_ok",
    "entry_is_bibitem",
    "entry_has_doi",
    "entry_has_arxiv_id",
    "entry_cited",
    "entry_citation_count",
    "num_candidates",
]

OUTPUT_COLUMNS = [
    "arxiv_id",
    "citation_key",
    "candidate_arxiv_id",
    "partition",
    "label_source",
    "label",
    "has_positive_in_row",
    *FEATURE_COLUMNS,
]


def char_ngrams(text: str, n: int = 3) -> set[str]:
    """Return character n-grams for fast subword similarity."""
    if not text:
        return set()
    padded = f" {text} "
    if len(padded) < n:
        return {padded}
    return {padded[i : i + n] for i in range(len(padded) - n + 1)}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def dice(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return (2.0 * len(a & b)) / (len(a) + len(b))


def prepare_entry_features(entry_row: dict[str, str]) -> dict[str, Any]:
    """Precompute normalized tokens and n-grams for one BibTeX entry."""
    bib = entry_row.get("bibtex_entry") or ""
    meta = parse_bib_metadata(bib)
    title_text = meta["fallback_text"] if meta["is_title_noisy"] else meta["title_norm"]
    title_tokens = set(title_text.split())
    raw_tokens = set(meta["raw_norm"].split())
    first_surname = ""
    if meta["author"]:
        # Extract first author's surname if structured
        first_part = meta["author"].split(";")[0].split(" and ")[0].strip()
        if "," in first_part:
            first_surname = normalize_text(first_part.split(",", 1)[0]).replace(" ", "")
        else:
            toks = normalize_text(first_part).split()
            first_surname = toks[-1] if toks else ""
    return {
        "meta": meta,
        "title_text": title_text,
        "title_tokens": title_tokens,
        "title_ngrams": char_ngrams(title_text, 3),
        "raw_tokens": raw_tokens,
        "first_surname": first_surname,
        "entry_is_bibitem": int(entry_row.get("source_kind") == "bibitem"),
        "entry_has_doi": int(bool(meta["dois"])),
        "entry_has_arxiv_id": int(bool(meta["arxiv_ids"])),
        "entry_cited": int(str(entry_row.get("cited") or "0") in {"1", "True", "true"}),
        "entry_citation_count": int(entry_row.get("citation_count") or 0),
    }


def prepare_cand_features(cand_row: dict[str, str]) -> dict[str, Any]:
    """Precompute normalized tokens and n-grams for one candidate reference."""
    cand = prepare_candidate(cand_row)
    authors_raw = cand_row.get("candidate_authors", "")
    first_surname = ""
    if authors_raw:
        first_part = authors_raw.split(";")[0].strip()
        toks = normalize_text(first_part).split()
        first_surname = toks[-1] if toks else ""
    cand["title_ngrams"] = char_ngrams(cand["title_norm"], 3)
    cand["first_surname"] = first_surname
    return cand


def compute_pair_row(
    arxiv_id: str,
    citation_key: str,
    partition: str,
    label_source: str,
    gt_arxiv_id: str,
    entry: dict[str, Any],
    cand: dict[str, Any],
    num_candidates: int,
) -> list[Any]:
    """Compute one (entry, reference) row for the candidate feature matrix."""
    meta = entry["meta"]
    cand_id = cand["candidate_arxiv_id"]
    label = 1 if gt_arxiv_id and cand_id == gt_arxiv_id else 0
    has_pos = 1 if gt_arxiv_id else 0

    exact_arxiv = 1 if cand["id_lower"] in meta["arxiv_ids"] else 0
    exact_doi = 1 if (cand["doi_norm"] and cand["doi_norm"] in meta["dois"]) else 0

    t_jacc = round(jaccard(entry["title_tokens"], cand["title_tokens"]), 4)
    t_dice = round(dice(entry["title_tokens"], cand["title_tokens"]), 4)
    cand_content = cand["content_tokens"]
    if cand_content:
        t_cont = round(len(cand_content & entry["raw_tokens"]) / len(cand_content), 4)
    else:
        t_cont = 0.0
    t_char3 = round(jaccard(entry["title_ngrams"], cand["title_ngrams"]), 4)

    len1, len2 = len(entry["title_text"]), len(cand["title_norm"])
    t_len_ratio = round(min(len1, len2) / max(len1, len2, 1), 4)

    if meta["surnames"]:
        a_jacc = round(jaccard(meta["surnames"], cand["surnames"]), 4)
        a_cont = round(
            len(meta["surnames"] & cand["surnames"]) / max(len(cand["surnames"]), 1), 4
        )
    else:
        matched = {s for s in cand["surnames"] if s in entry["raw_tokens"]}
        a_jacc = round(len(matched) / max(len(cand["surnames"]), 1), 4)
        a_cont = a_jacc

    if cand["first_surname"]:
        if entry["first_surname"]:
            first_match = int(cand["first_surname"] == entry["first_surname"])
        else:
            first_match = int(cand["first_surname"] in entry["raw_tokens"])
    else:
        first_match = 0

    if meta["year"] is not None and cand["year_int"] is not None:
        y_exact = int(meta["year"] == cand["year_int"])
        y_diff = abs(meta["year"] - cand["year_int"])
        y_lag_ok = int(-1 <= (meta["year"] - cand["year_int"]) <= 5)
    else:
        y_exact = 0
        y_diff = -1
        y_lag_ok = 0

    return [
        arxiv_id,
        citation_key,
        cand_id,
        partition,
        label_source,
        label,
        has_pos,
        exact_arxiv,
        exact_doi,
        t_jacc,
        t_dice,
        t_cont,
        t_char3,
        t_len_ratio,
        a_jacc,
        a_cont,
        first_match,
        y_exact,
        y_diff,
        y_lag_ok,
        entry["entry_is_bibitem"],
        entry["entry_has_doi"],
        entry["entry_has_arxiv_id"],
        entry["entry_cited"],
        entry["entry_citation_count"],
        num_candidates,
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--m3-dir", type=Path, default=DEFAULT_M3_DIR)
    args = parser.parse_args()

    t0 = time.time()
    splits = {r["arxiv_id"]: r for r in read_csv_rows(args.m3_dir / "publication_splits.csv")}

    # Load manual pool (100 labeled entries across 5 publications)
    manual_labels = read_csv_rows(args.m3_dir / "manual_labels.csv")
    manual_entries = {
        (r["arxiv_id"], r["citation_key"]): prepare_entry_features(r)
        for r in read_csv_rows(args.m3_dir / "manual_entries.csv")
    }
    manual_cands_by_paper: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in read_csv_rows(args.m3_dir / "manual_candidate_options.csv"):
        aid, cid = row["arxiv_id"], row["candidate_arxiv_id"]
        if cid not in manual_cands_by_paper[aid]:
            manual_cands_by_paper[aid][cid] = prepare_cand_features(row)

    # Load auto pool (all entries across 500 publications)
    auto_labels = read_csv_rows(args.m3_dir / "auto_labels.csv")
    auto_entries = {
        (r["arxiv_id"], r["citation_key"]): prepare_entry_features(r)
        for r in read_csv_rows(args.m3_dir / "auto_entries.csv")
    }
    auto_cands_by_paper: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in read_csv_rows(args.m3_dir / "auto_candidate_options.csv"):
        auto_cands_by_paper[row["arxiv_id"]].append(prepare_cand_features(row))

    out_path = args.m3_dir / "candidate_feature_matrix.csv.gz"
    total_rows = 0
    pos_rows = 0
    neg_rows = 0
    all_neg_entries = 0
    matched_entries = 0
    by_partition: Counter[str] = Counter()
    by_source: Counter[str] = Counter()

    with gzip.open(out_path, "wt", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(OUTPUT_COLUMNS)

        for label_row in manual_labels + auto_labels:
            aid = label_row["arxiv_id"]
            key = label_row["citation_key"]
            gt = label_row["groundtruth_arxiv_id"]
            source = label_row["label_source"]
            partition = splits[aid]["partition"]

            if source == "manual":
                entry = manual_entries[(aid, key)]
                cands = sorted(
                    manual_cands_by_paper[aid].values(),
                    key=lambda c: c["candidate_arxiv_id"],
                )
            else:
                entry = auto_entries[(aid, key)]
                cands = auto_cands_by_paper[aid]

            if gt:
                matched_entries += 1
            else:
                all_neg_entries += 1

            n_cands = len(cands)
            for cand in cands:
                row_vals = compute_pair_row(
                    aid, key, partition, source, gt, entry, cand, n_cands
                )
                writer.writerow(row_vals)
                total_rows += 1
                if row_vals[5] == 1:
                    pos_rows += 1
                else:
                    neg_rows += 1
                by_partition[partition] += 1
                by_source[source] += 1

    summary = {
        "publications": len(splits),
        "total_labeled_entries": matched_entries + all_neg_entries,
        "matched_entries_with_positive": matched_entries,
        "all_negative_entries_no_match": all_neg_entries,
        "total_candidate_pairs": total_rows,
        "positive_pairs": pos_rows,
        "negative_pairs": neg_rows,
        "pairs_by_partition": dict(by_partition),
        "pairs_by_label_source": dict(by_source),
        "feature_columns": FEATURE_COLUMNS,
        "output_file": str(out_path),
        "elapsed_seconds": round(time.time() - t0, 2),
    }
    (args.m3_dir / "feature_matrix_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Built feature matrix in {summary['elapsed_seconds']}s: {summary}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
