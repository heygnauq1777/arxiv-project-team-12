# Milestone 3 — Labeling, Candidate Matrix & Feature Engineering

## 1. Manual Ground-Truth Audit (100 Rows, Partition Unchanged)

- **Scope:** 5 manually labeled publications (`2601.07198`, `2601.04801`, `2601.04671` in `train`; `2601.05965` in `valid`; `2601.05073` in `test`) — **20 entries each = 100 entries total** in `data/m3/manual_labels.csv`.
- **Partition integrity:** `data/m3/publication_splits.csv` remains untouched (`train=3`, `valid=1`, `test=1` for manual; `train=498`, `valid=1`, `test=1` for auto).
- **Verification:** All 100 rows were audited against `manual_entries.csv` and `manual_candidate_options.csv`:
  - **60 matched entries:** Every `groundtruth_arxiv_id` exists in the publication's candidate pool and matches the citation title, authors, and year/DOI (including unstructured `\bibitem` notes in `2601.05965` and misparsed title-in-author entries in `2601.04671`).
  - **40 no-match entries (`reviewed_no_match`):** Verified that none of the publication's arXiv-keyed candidates match the cited work.

## 2. Automatic Matching on 500 Publications

Implemented in `src/run_m3_auto_matcher.py` using classic regex and string-similarity heuristics (no ML or external LLMs):

1. **Deterministic IDs:** Extract arXiv IDs (`arXiv:...`, `arxiv.org/abs/...`, `eprint={...}`, or bare `YYMM.NNNNN` / `archive/YYMMNNN`) and normalized DOIs (`10.\d{4,9}/...`).
2. **Structured Title + Author + Year Heuristic:** For normal BibTeX entries, compute normalized title `SequenceMatcher` + token Jaccard + non-stopword content overlap + author surname overlap + year-lag tolerance (`-1 <= cit_year - cand_year <= 5`).
3. **Unstructured Note / Misparsed Fallback:** For `\bibitem` notes or entries where title was misparsed into `author`/noise, check candidate title containment and surname overlap against the full normalized entry text.

### Benchmark on 100 Manual Labels
- `TP = 51`, `FP = 0`, `FN = 9`, `TN = 40`, `wrong_id = 0`
- **Precision = 1.0000**, **Recall = 0.8500**, **F1 = 0.9189**, **Accuracy = 0.9100**

### Full Run on 500 Auto Publications (All BibTeX Entries)
Every distinct `(arxiv_id, citation_key)` across all 500 `auto` publications was labeled (not capped at 20 per paper):
- **Total auto entries:** `75,641` (`train`: `75,539`, `valid`: `55`, `test`: `47`)
- **Matched:** `19,591` (`25.90%`) — `exact_arxiv_id`: `8,744`, `title_author_heuristic`: `7,023`, `exact_doi`: `3,298`, `unstructured_note_heuristic`: `526`
- **No match (`auto_no_match`):** `56,050` (`74.10%`)

## 3. Candidate Matrix & Label Handling

Implemented in `src/build_m3_feature_matrix.py`, outputting `data/m3/candidate_feature_matrix.csv.gz` and `data/m3/feature_matrix_summary.json`.

For each publication with $m$ labeled BibTeX entries and $n$ arXiv-keyed reference candidates, we construct the $m \times n$ candidate matrix row-wise:

- **Positive (`label = 1`):** The single cell `(entry_i, cand_j)` where `cand_j == groundtruth_arxiv_id`.
- **Negative (`label = 0`):** All remaining $n - 1$ cells in a matched entry's row.
- **No-match handling (`has_positive_in_row = 0`):** When an entry has no matching arXiv-keyed candidate (`reviewed_no_match` or `auto_no_match`), **all $n$ cells** in that entry's row are labeled `label = 0` (an all-negative row). Keeping `has_positive_in_row` allows ranking/MRR@5 evaluation to filter to entries with a known positive ground truth while still training binary classifiers/rankers with full negative coverage.

### Summary Counts (505 Publications)
- **Total labeled entries:** `75,741` (`19,651` with positive match, `56,090` all-negative no-match)
- **Total `(entry, reference)` pairs:** `3,895,790` (`19,651` positive, `3,876,139` negative)
  - By source: `manual = 3,220`, `auto = 3,892,570`
  - By partition: `train = 3,890,805`, `valid = 2,950`, `test = 2,035`

## 4. Pairwise & Context Features (19 Features)

| Feature | Type | Rationale |
|---|---|---|
| `exact_arxiv_id_match` | Binary | Direct arXiv ID match in BibTeX/note |
| `exact_doi_match` | Binary | Direct normalized DOI match |
| `title_token_jaccard` | Float | Token-level Jaccard between entry title (or fallback) and candidate title |
| `title_token_dice` | Float | Dice similarity on title tokens |
| `title_content_containment` | Float | Fraction of candidate non-stopword title tokens in raw entry text (handles unstructured notes) |
| `title_char3_jaccard` | Float | Character 3-gram Jaccard (robust to hyphenation/spelling variants) |
| `title_len_ratio` | Float | Character-length ratio between entry title and candidate title |
| `author_surname_jaccard` | Float | Jaccard similarity of normalized author surnames |
| `author_surname_containment` | Float | Fraction of candidate surnames present in entry authors/text |
| `first_author_match` | Binary | First-author surname match |
| `year_exact_match` | Binary | Exact publication year match |
| `year_diff_abs` | Int | Absolute year difference (`-1` if missing) |
| `year_preprint_lag_ok` | Binary | `1` if `-1 <= cit_year - cand_year <= 5` (arXiv preprint vs journal lag) |
| `entry_is_bibitem` | Binary | Whether entry came from `\bibitem` vs `.bib` |
| `entry_has_doi` | Binary | Whether entry contains a DOI |
| `entry_has_arxiv_id` | Binary | Whether entry explicitly cites an arXiv ID |
| `entry_cited` | Binary | M2 hierarchy/citation signal: whether key is cited in body text |
| `entry_citation_count` | Int | M2 hierarchy/citation signal: number of in-text citation occurrences |
| `num_candidates` | Int | Candidate pool size $n$ of the publication |
