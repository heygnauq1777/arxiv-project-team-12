# arXiv Project — Team 12

This repository contains the source code for Team 12's Introduction to Data Science arXiv project. The pipeline resolves the assigned arXiv papers, collects metadata and all available versions, downloads `.tex`/`.bib` source files, and retrieves reference metadata from Semantic Scholar.

## Project scope

- Assigned base IDs: `2601.03156` through `2601.08155` (inclusive; 5,000 IDs).
- The crawlers write working data under `data/`. That directory is intentionally excluded from Git; do not commit API keys or crawl output to this source repository.

## Requirements

- Linux or WSL with Bash
- Python 3 and `venv`
- A Semantic Scholar API key for the reference crawl
- Internet access to the arXiv and Semantic Scholar APIs

## Environment setup

Run these commands from the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r src/requirements.txt
```

For arXiv API etiquette, set `ARXIV_CONTACT` to an email address where the project team can be contacted. This value is used in the crawler's User-Agent; it is optional in the code but should be set when crawling.

```bash
export ARXIV_CONTACT="your-email@example.com"  # replace with your contact email
```

## Configure the Semantic Scholar API key

Do not put the API key in this README, a Python file, a command-line argument, or a committed `.env` file. The following Bash commands prompt for the key without displaying it, save it in a private file outside the repository, and set restrictive permissions:

```bash
install -d -m 700 "$HOME/.config/arxiv-project-team-12"
read -rsp "Semantic Scholar API key: " S2_API_KEY
printf '\n'
printf 'export S2_API_KEY=%q\n' "$S2_API_KEY" > "$HOME/.config/arxiv-project-team-12/secrets.sh"
chmod 600 "$HOME/.config/arxiv-project-team-12/secrets.sh"
unset S2_API_KEY
```

Before running the Semantic Scholar crawler in a new terminal, load the private file and verify that the variable is set without printing its value:

```bash
source "$HOME/.config/arxiv-project-team-12/secrets.sh"
test -n "$S2_API_KEY" && echo "S2_API_KEY is configured" || echo "S2_API_KEY is not configured"
```

## Run the crawlers

Run one crawler at a time from the repository root. Each command can be rerun after interruption; completed records are skipped and failed records can be retried. Use the assigned ID range explicitly:

```bash
# 1. Discover metadata and revision dates for the assigned papers
python -u src/crawl_arxiv.py meta 3156 8155

# 2. Download every version's source and extract only .tex/.bib files
python -u src/crawl_arxiv.py src 3156 8155

# 3. Fetch reference metadata (load S2_API_KEY first)
source "$HOME/.config/arxiv-project-team-12/secrets.sh"
python -u src/crawl_s2.py 3156 8155
```

The Semantic Scholar script also accepts another inclusive range, for example `python -u src/crawl_s2.py 3156 3175` for a small run. The arXiv crawler accepts `meta` or `src` followed by the inclusive start and end numeric IDs.

## Output files

- `data/arxiv/meta.jsonl` — one metadata record per base arXiv ID.
- `data/arxiv/revisions.jsonl` — revision dates for versions after `v1`.
- `data/arxiv/papers/` — extracted `.tex` and `.bib` files, organized by paper and version.
- `data/arxiv/sources_log.jsonl` — source download/extraction status and per-version measurements.
- `data/arxiv/source_inventory.csv` — tabular inventory, if generated during local auditing.
- `data/s2/references.jsonl` — Semantic Scholar response and status for each paper.

Statuses such as `pdf_only`, `not_found`, and `not_tex` are retained as records so unavailable or non-TeX sources are counted rather than silently dropped. `failed` means the attempt did not reach a terminal result; rerunning the relevant crawler retries those records.

## Monitor progress

The arXiv crawler prints metadata/revision progress and reports source progress every 25 versions. The Semantic Scholar crawler prints progress every 50 papers (or every paper for runs of at most 50). For a separate terminal, line counts show how many log attempts have been appended; retries may mean the line count is greater than the number of unique papers or versions:

```bash
watch -n 10 'wc -l data/arxiv/meta.jsonl data/arxiv/revisions.jsonl data/arxiv/sources_log.jsonl data/s2/references.jsonl'
```

Press `Ctrl-C` to stop `watch`; this does not stop a crawler running in another terminal. Let the crawler finish or stop it with `Ctrl-C`; rerun the same command to resume.

## Dependencies

The Python dependencies are listed in [`src/requirements.txt`](src/requirements.txt). Install them with `python -m pip install -r src/requirements.txt` after activating the virtual environment.

## Milestone 3 — Reference matching

M3 matches each extracted bibliography entry to an arXiv-keyed reference candidate
from the same citing publication. The publication-level split is stored in
`data/m3/publication_splits.csv`: five manually labeled publications (3 train,
1 valid, 1 test) and 500 heuristic-labeled publications (498 train, 1 valid,
1 test). The manual pool contains 100 reviewed entries, 20 per publication.

### Labels and automatic matcher

Manual labels are in `data/m3/manual_labels.csv`. A non-empty
`groundtruth_arxiv_id` is a positive association; an empty value with
`reviewed_no_match` in `notes` means the annotator reviewed the candidates and
found no matching reference. Uncertain rows must not be treated as complete.

The deterministic automatic matcher labels every BibTeX entry in the 500
`auto` publications. It checks explicit arXiv IDs, normalized DOI equality,
then title/author/year similarity. These are heuristic pseudo-labels. On the
100 manual entries in the current run it achieved precision 1.00, recall 0.85,
F1 0.9189 (51 true positives, 0 false positives, 9 false negatives, and 40
reviewed no-match entries). This benchmark is reported separately from test
performance because auto labels are not independent ground truth.

```bash
python src/quick_review_m3_labels.py --partition train --annotator Quang
python src/run_m3_auto_matcher.py
python src/build_m3_feature_matrix.py
python src/validate_m3_feature_matrix.py
python src/run_m3_ranker.py
```

### Candidate-pair features

`data/m3/candidate_feature_matrix.csv.gz` contains one row per labeled
entry-candidate pair. `label=1` only for the ground-truth candidate; other
candidates are `label=0`. A no-match entry has `has_positive_in_row=0` and all
candidate labels are negative. The validator checks that candidate IDs are
scoped to the entry's citing publication, that positive labels agree with the
ground truth, and that no-match rows contain no positive cell.

The model uses the following features:

| Feature | Meaning |
| --- | --- |
| `exact_arxiv_id_match` | The citation text contains this candidate's arXiv ID. |
| `exact_doi_match` | Normalized citation DOI equals the candidate DOI. |
| `title_token_jaccard` | Jaccard overlap of normalized citation-title and candidate-title tokens. |
| `title_token_dice` | Dice overlap of the same title-token sets. |
| `title_content_containment` | Fraction of candidate non-stopword title tokens found in the full citation text. |
| `title_char3_jaccard` | Jaccard overlap of character trigrams from normalized titles. |
| `title_len_ratio` | Shorter normalized title length divided by the longer title length. |
| `author_surname_jaccard` | Jaccard overlap between extracted citation and candidate author surnames. |
| `author_surname_containment` | Fraction of candidate surnames found among citation surnames. |
| `first_author_match` | Whether the first author surname matches. |
| `year_exact_match` | Whether citation and candidate publication years are equal. |
| `year_diff_abs` | Absolute year difference; `-1` means a year was unavailable. |
| `year_preprint_lag_ok` | Whether candidate year is from one year after to five years before the cited publication year. |
| `entry_is_bibitem` | Whether the parsed entry came from a LaTeX `\\bibitem`. |
| `entry_has_doi` | Whether the citation contains a DOI. |
| `entry_has_arxiv_id` | Whether the citation contains an arXiv ID. |
| `entry_cited` | Whether the bibliography key is cited in the source paper. |
| `entry_citation_count` | Number of citation-marker occurrences for this key. |
| `num_candidates` | Number of arXiv-keyed references available for this citing paper. |

### Ranking model and evaluation

`src/run_m3_ranker.py` fits a class-balanced logistic linear scorer using only
candidate pairs from `train`. Standardization statistics are also fit on train
only. It compares L2 regularization values using validation MRR@5; test rows are
not used for fitting or selection. Each BibTeX entry is ranked against the
candidates from its own publication. MRR@5 averages reciprocal rank over all
labeled entries; entries with no ground-truth reference, or whose correct
candidate is outside the top five, contribute zero and remain in the
denominator.

For the current run, validation selected alpha `1e-5` (all three tested values
tied at validation MRR@5 `0.673333`). Test MRR@5 is `0.582090` over 67 entries:
manual test `0.700000` (20 entries) and auto test `0.531915` (47 entries).
The auto-test score is against heuristic pseudo-labels and should not be
interpreted as an independent human-ground-truth score. Detailed label and
feature rationale is in [`docs/m3-labeling-and-features.md`](docs/m3-labeling-and-features.md).
Machine-readable results are in `data/m3/mrr5_report.json`; top-five output is in
`data/m3/predictions.csv` with columns `arxiv_id,partition,citation_key,
groundtruth_arxiv_id,cand_1,...,cand_5`.

### Final Hugging Face Parquet dataset

The final exporter stages six separate Parquet configurations: `papers`,
`references`, `elements`, `hierarchy`, `bibtex`, and `predictions`. It reuses the
M1 Parquet shards in `data/hf_m1_export/`, streams M2 JSONL into Parquet shards,
and flattens optional inferred BibTeX fields into primitive string columns.

```bash
python src/export_final_hf.py
# Review data/hf_final_export/export_summary.json and the generated README.
# Check the staged files, then publish them to the configured public dataset:
python src/publish_final_hf.py --check-only
python src/publish_final_hf.py
```

The uploader verifies that every local Parquet shard and the dataset card are
present in the Hub repository after upload. Streaming can be checked with:

```python
from datasets import load_dataset
rows = load_dataset(
    "heygnauq/arxiv-team12-2601-03156-08155",
    "predictions", split="train", streaming=True,
)
print(next(iter(rows)))
```
