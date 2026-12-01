#!/usr/bin/env python3
"""Run classic heuristic/regex automatic citation matching on M3 auto publications.

This script:
1. Benchmarks the heuristic matcher on the 100 manually labeled entries.
2. Extracts ALL distinct BibTeX entries (not capped at 20) for all 500 `auto`
   publications in `data/m3/publication_splits.csv`.
3. Matches each BibTeX entry against the arXiv-keyed Semantic Scholar reference
   candidates of the same publication using deterministic IDs (arXiv ID, DOI)
   and string-similarity heuristics (title, authors, year).
4. Writes `auto_labels.csv`, `auto_entries.csv`, `auto_candidate_options.csv`,
   and `auto_matching_summary.json` under `data/m3/`.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import time
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from prepare_m3_labeling import field_richness, read_jsonl, ref_authors, ref_year
from quick_review_m3_labels import assignment_value, bib_field, clean_tex


DEFAULT_BIBTEX = Path("data/arxiv/parsed_m2/bibtex.jsonl")
DEFAULT_REFERENCES = Path("data/s2/references.jsonl")
DEFAULT_M3_DIR = Path("data/m3")

ARXIV_RE = re.compile(
    r"(?:arxiv\s*:\s*|arxiv\.org/(?:abs|pdf)/|eprint\s*=\s*[\{\"]\s*)"
    r"((?:\d{4}\.\d{4,5}|[a-z\-]+(?:\.[a-z\-]+)?/\d{7}))(?:v\d+)?",
    re.IGNORECASE,
)
BARE_ARXIV_RE = re.compile(r"\b(\d{4}\.\d{4,5}|[a-z\-]+/\d{7})(?:v\d+)?\b", re.IGNORECASE)
DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\}\],;\"]+)", re.IGNORECASE)
STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "by", "for", "from", "in", "into",
    "of", "on", "or", "the", "to", "with", "via", "using", "based",
}


def strip_accents(text: str) -> str:
    """Fold Unicode accents to ASCII for robust author/title matching."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_text(text: str) -> str:
    """Lowercase, strip LaTeX/punctuation, and collapse whitespace."""
    text = strip_accents(text).lower()
    text = re.sub(r"\\[a-zA-Z]+", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def normalize_doi(doi: str) -> str:
    """Normalize a DOI string for exact comparison."""
    doi = doi.strip().lower()
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi)
    return doi.rstrip(".,;}")


def extract_arxiv_ids(text: str) -> set[str]:
    """Extract candidate arXiv IDs mentioned in raw BibTeX or note text."""
    found = {m.group(1).lower() for m in ARXIV_RE.finditer(text)}
    if not found:
        for m in BARE_ARXIV_RE.finditer(text):
            found.add(m.group(1).lower())
    return found


def extract_dois(bib_entry: str, parsed_doi: str) -> set[str]:
    """Extract normalized DOIs from parsed field or raw BibTeX."""
    dois: set[str] = set()
    if parsed_doi:
        norm = normalize_doi(parsed_doi)
        if norm:
            dois.add(norm)
    for m in DOI_RE.finditer(bib_entry):
        norm = normalize_doi(m.group(1))
        if norm:
            dois.add(norm)
    return dois


def extract_surnames(author_str: str) -> set[str]:
    """Extract normalized author surnames from BibTeX or S2 author strings."""
    if not author_str:
        return set()
    cleaned = strip_accents(author_str).lower()
    # Split on ';' or ' and ' or ','
    parts = re.split(r";|\band\b", cleaned)
    surnames: set[str] = set()
    for part in parts:
        part = part.strip()
        if not part or part in {"others", "et al", "et al."}:
            continue
        if "," in part:
            # "Last, First" format
            surname = part.split(",", 1)[0].strip()
        else:
            tokens = re.findall(r"[a-z]{2,}", part)
            surname = tokens[-1] if tokens else ""
        surname = re.sub(r"[^a-z]", "", surname)
        if len(surname) >= 2 and surname not in {"al", "et", "others"}:
            surnames.add(surname)
    return surnames


def parse_bib_metadata(bibtex_entry: str) -> dict[str, Any]:
    """Extract structured and fallback text fields from a BibTeX entry."""
    title = bib_field(bibtex_entry, "title")
    author = bib_field(bibtex_entry, "author")
    year_raw = bib_field(bibtex_entry, "year")
    doi = bib_field(bibtex_entry, "doi")
    note = clean_tex(assignment_value(bibtex_entry, "note"))

    year_match = re.search(r"\b(19\d{2}|20\d{2})\b", year_raw or note or bibtex_entry)
    year = int(year_match.group(1)) if year_match else None

    # Some bibitem parsers place author+title in author/note and leave title as pages/noise.
    title_norm = normalize_text(title)
    is_title_noisy = (
        not title_norm
        or len(title_norm.split()) <= 2
        or bool(re.fullmatch(r"(?:\d+|p\d+|r\d+|no|arxiv\s+\d+\s+\d+)", title_norm))
    )
    fallback_text = normalize_text(f"{author} {note}" if is_title_noisy else title)
    if not fallback_text:
        fallback_text = normalize_text(bibtex_entry)

    return {
        "title": title,
        "title_norm": title_norm,
        "is_title_noisy": is_title_noisy,
        "fallback_text": fallback_text,
        "author": author,
        "surnames": extract_surnames(author),
        "year": year,
        "arxiv_ids": extract_arxiv_ids(bibtex_entry),
        "dois": extract_dois(bibtex_entry, doi),
        "raw_norm": normalize_text(bibtex_entry),
    }


def prepare_candidate(cand: dict[str, str]) -> dict[str, Any]:
    """Precompute normalized fields for a reference candidate."""
    title_norm = normalize_text(cand.get("candidate_title", ""))
    tokens = [t for t in title_norm.split() if t not in STOPWORDS]
    year_str = str(cand.get("candidate_year") or "")[:4]
    year = int(year_str) if year_str.isdigit() else None
    return {
        **cand,
        "id_lower": cand["candidate_arxiv_id"].strip().lower(),
        "title_norm": title_norm,
        "title_tokens": set(title_norm.split()),
        "content_tokens": set(tokens),
        "surnames": extract_surnames(cand.get("candidate_authors", "")),
        "doi_norm": normalize_doi(cand.get("candidate_doi", "")),
        "year_int": year,
    }


def match_entry(
    meta: dict[str, Any], candidates: list[dict[str, Any]]
) -> tuple[str, str, float, str]:
    """Match one BibTeX entry against its publication's arXiv candidates.

    Returns (matched_arxiv_id, match_method, match_score, notes).
    """
    if not candidates:
        return "", "auto_no_match", 0.0, "auto_no_match"

    # 1. Deterministic arXiv ID match
    if meta["arxiv_ids"]:
        for cand in candidates:
            if cand["id_lower"] in meta["arxiv_ids"]:
                return cand["candidate_arxiv_id"], "exact_arxiv_id", 1.0, "auto_match:exact_arxiv_id"

    # 2. Deterministic DOI match
    if meta["dois"]:
        for cand in candidates:
            if cand["doi_norm"] and cand["doi_norm"] in meta["dois"]:
                return cand["candidate_arxiv_id"], "exact_doi", 1.0, "auto_match:exact_doi"

    # 3. Heuristic title + author + year matching
    best_cand = None
    best_score = 0.0
    best_method = "auto_no_match"

    cit_title_tokens = set(meta["title_norm"].split())
    cit_content_tokens = {t for t in cit_title_tokens if t not in STOPWORDS}
    raw_tokens = set(meta["raw_norm"].split())

    for cand in candidates:
        cand_tokens = cand["title_tokens"]
        cand_content = cand["content_tokens"]
        if not cand_tokens:
            continue

        # Author surname overlap (check structured surnames or raw text for unstructured notes)
        if meta["surnames"]:
            matched_surnames = meta["surnames"] & cand["surnames"]
            author_overlap = len(matched_surnames) / max(min(len(meta["surnames"]), len(cand["surnames"])), 1)
        else:
            matched_surnames = {s for s in cand["surnames"] if s in raw_tokens}
            author_overlap = len(matched_surnames) / max(len(cand["surnames"]), 1)

        year_ok = True
        if meta["year"] is not None and cand["year_int"] is not None:
            diff = meta["year"] - cand["year_int"]
            # Allow preprint-to-journal lag up to 5 years or minor 1-year discrepancy
            year_ok = -1 <= diff <= 5

        if not meta["is_title_noisy"]:
            union_len = max(len(cit_title_tokens | cand_tokens), 1)
            jaccard = len(cit_title_tokens & cand_tokens) / union_len
            if jaccard < 0.35:
                continue
            seq_ratio = SequenceMatcher(None, meta["title_norm"], cand["title_norm"]).ratio()
            title_sim = 0.65 * seq_ratio + 0.35 * jaccard
            content_overlap = len(cit_content_tokens & cand_content) / max(len(cand_content), 1)

            is_match = (
                (title_sim >= 0.88 and (author_overlap >= 0.25 or len(cand_tokens) >= 5))
                or (title_sim >= 0.78 and author_overlap >= 0.50 and year_ok)
                or (content_overlap >= 0.85 and author_overlap >= 0.50 and year_ok and len(cand_content) >= 4)
            )
            score = 0.75 * title_sim + 0.25 * author_overlap
            method = "title_author_heuristic"
        else:
            # Unstructured note or misparsed title: check full candidate title containment in raw text
            if len(cand_content) < 3:
                continue
            containment = len(cand_content & raw_tokens) / len(cand_content)
            substring_hit = cand["title_norm"] in meta["raw_norm"]
            is_match = (
                (substring_hit and author_overlap >= 0.34 and year_ok)
                or (containment >= 0.85 and author_overlap >= 0.50 and year_ok)
            )
            score = 0.70 * containment + 0.30 * author_overlap
            method = "unstructured_note_heuristic"

        if is_match and score > best_score:
            best_score = score
            best_cand = cand
            best_method = method

    if best_cand is not None:
        return best_cand["candidate_arxiv_id"], best_method, round(best_score, 4), f"auto_match:{best_method}"
    return "", "auto_no_match", 0.0, "auto_no_match"


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_csv(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def benchmark_on_manual(m3_dir: Path) -> dict[str, Any]:
    """Evaluate the heuristic matcher against the 100 manually labeled rows."""
    labels = read_csv_rows(m3_dir / "manual_labels.csv")
    entries = {(r["arxiv_id"], r["citation_key"]): r for r in read_csv_rows(m3_dir / "manual_entries.csv")}
    cands_by_key: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in read_csv_rows(m3_dir / "manual_candidate_options.csv"):
        cands_by_key[(row["arxiv_id"], row["citation_key"])].append(prepare_candidate(row))

    tp = fp = fn = tn = wrong_id = 0
    for row in labels:
        key = (row["arxiv_id"], row["citation_key"])
        meta = parse_bib_metadata(entries[key]["bibtex_entry"])
        pred, _, _, _ = match_entry(meta, cands_by_key[key])
        gt = row["groundtruth_arxiv_id"]
        if pred and gt:
            if pred == gt:
                tp += 1
            else:
                wrong_id += 1
                fp += 1
                fn += 1
        elif pred and not gt:
            fp += 1
        elif not pred and gt:
            fn += 1
        else:
            tn += 1

    precision = tp / max(tp + fp, 1)
    recall = tp / max(tp + fn, 1)
    f1 = 2 * precision * recall / max(precision + recall, 1e-12)
    accuracy = (tp + tn) / max(len(labels), 1)
    return {
        "total": len(labels),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "wrong_id": wrong_id,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "accuracy": round(accuracy, 4),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bibtex", type=Path, default=DEFAULT_BIBTEX)
    parser.add_argument("--references", type=Path, default=DEFAULT_REFERENCES)
    parser.add_argument("--m3-dir", type=Path, default=DEFAULT_M3_DIR)
    args = parser.parse_args()

    t0 = time.time()
    print("Benchmarking heuristic matcher on 100 manual labels ...", flush=True)
    manual_eval = benchmark_on_manual(args.m3_dir)
    print(f"Manual benchmark: {manual_eval}", flush=True)

    splits = read_csv_rows(args.m3_dir / "publication_splits.csv")
    auto_splits = {r["arxiv_id"]: r["partition"] for r in splits if r["label_source"] == "auto"}
    auto_ids = set(auto_splits)
    print(f"Loaded {len(auto_ids)} automatic publications from publication_splits.csv", flush=True)

    print(f"Loading arXiv-keyed candidates for {len(auto_ids)} auto publications ...", flush=True)
    candidates_by_paper: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in read_jsonl(args.references):
        aid = row.get("arxiv_id")
        if aid not in auto_ids or row.get("status") != "ok":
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
            norm = {
                "arxiv_id": aid,
                "candidate_arxiv_id": ref_id,
                "candidate_title": ref.get("title") or "",
                "candidate_authors": ref_authors(ref),
                "candidate_year": ref_year(ref),
                "candidate_doi": external_ids.get("DOI") or "",
            }
            old = candidates_by_paper[aid].get(ref_id)
            score = sum(bool(v) for v in norm.values())
            old_score = sum(bool(v) for v in old.values()) if old else -1
            if score > old_score:
                candidates_by_paper[aid][ref_id] = norm

    prepared_cands = {
        aid: [prepare_candidate(c) for c in sorted(cands.values(), key=lambda x: x["candidate_arxiv_id"])]
        for aid, cands in candidates_by_paper.items()
    }

    print(f"Streaming ALL BibTeX entries for {len(auto_ids)} auto publications from {args.bibtex} ...", flush=True)
    auto_entries_by_paper: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in read_jsonl(args.bibtex):
        aid, key = row.get("arxiv_id"), row.get("citation_key")
        if aid not in auto_ids or not key:
            continue
        current = auto_entries_by_paper[aid].get(key)
        if current is None or field_richness(row) > field_richness(current):
            auto_entries_by_paper[aid][key] = row

    auto_labels: list[dict[str, Any]] = []
    auto_entries: list[dict[str, Any]] = []
    auto_cand_rows: list[dict[str, Any]] = []
    method_counts: Counter[str] = Counter()
    partition_counts: Counter[str] = Counter()

    for aid in sorted(auto_ids):
        partition = auto_splits[aid]
        cands = prepared_cands.get(aid, [])
        for c in cands:
            auto_cand_rows.append({
                "arxiv_id": aid,
                "candidate_arxiv_id": c["candidate_arxiv_id"],
                "candidate_title": c["candidate_title"],
                "candidate_authors": c["candidate_authors"],
                "candidate_year": c["candidate_year"],
                "candidate_doi": c["candidate_doi"],
            })
        for key in sorted(auto_entries_by_paper[aid]):
            row = auto_entries_by_paper[aid][key]
            bib_entry = row.get("bibtex_entry") or row.get("raw_bibtex") or ""
            meta = parse_bib_metadata(bib_entry)
            gt_id, method, score, notes = match_entry(meta, cands)
            method_counts[method] += 1
            partition_counts[partition] += 1
            auto_labels.append({
                "arxiv_id": aid,
                "citation_key": key,
                "groundtruth_arxiv_id": gt_id,
                "label_source": "auto",
                "match_method": method,
                "match_score": score,
                "notes": notes,
            })
            auto_entries.append({
                "arxiv_id": aid,
                "citation_key": key,
                "partition": partition,
                "entry_type": row.get("entry_type") or "",
                "source_kind": row.get("source_kind") or "",
                "source_version_id": row.get("version_id") or "",
                "source_file": row.get("source_file") or "",
                "cited": int(bool(row.get("cited"))),
                "citation_count": int(row.get("citation_count") or 0),
                "bibtex_entry": bib_entry,
            })

    write_csv(
        args.m3_dir / "auto_labels.csv",
        ["arxiv_id", "citation_key", "groundtruth_arxiv_id", "label_source", "match_method", "match_score", "notes"],
        auto_labels,
    )
    write_csv(
        args.m3_dir / "auto_entries.csv",
        ["arxiv_id", "citation_key", "partition", "entry_type", "source_kind", "source_version_id", "source_file", "cited", "citation_count", "bibtex_entry"],
        auto_entries,
    )
    write_csv(
        args.m3_dir / "auto_candidate_options.csv",
        ["arxiv_id", "candidate_arxiv_id", "candidate_title", "candidate_authors", "candidate_year", "candidate_doi"],
        auto_cand_rows,
    )

    matched_total = sum(1 for r in auto_labels if r["groundtruth_arxiv_id"])
    summary = {
        "auto_publications": len(auto_ids),
        "total_auto_entries": len(auto_labels),
        "matched_entries": matched_total,
        "no_match_entries": len(auto_labels) - matched_total,
        "match_rate": round(matched_total / max(len(auto_labels), 1), 4),
        "entries_by_partition": dict(partition_counts),
        "match_methods": dict(method_counts),
        "manual_benchmark": manual_eval,
        "elapsed_seconds": round(time.time() - t0, 2),
    }
    (args.m3_dir / "auto_matching_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Done in {summary['elapsed_seconds']}s: {summary}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
