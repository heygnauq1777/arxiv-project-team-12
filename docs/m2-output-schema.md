# M2 output schema, version 1

This document is the output contract for `src/parse_arxiv.py`. It is frozen
before the full manifest run. Each file is UTF-8 JSON Lines: one JSON object
per non-empty line, with no enclosing array. Records from different versions
are concatenated in manifest order. A version is identified by
`version_id = arxiv_id + "v" + version` (for example, `2601.03156v1`).

All output records must preserve the source version. Do not deduplicate across
versions in this stage. Citation matching and bibliography matching are also
version-local.

## `elements.jsonl`

One record per parsed document/tree node.

Required fields:

| Field | Type | Meaning |
|---|---|---|
| `element_id` | string | Unique within the corpus; currently `{arxiv_id with dot replaced by hyphen}#v{version}-n{six digit counter}` |
| `arxiv_id` | string | Base arXiv ID, without version suffix |
| `version_id` | string | Version key, such as `2601.03156v1` |
| `version` | integer | arXiv version number |
| `kind` | string | Node type: document, heading/section, sentence, list/list_item, block_formula, figure, table, theorem/proof, appendix_section, acknowledgements, and other parser-recognized containers |
| `content` | string | Extracted text or representation for the node |

`caption` is an optional string on figure/table nodes when extracted. Other
future node-specific fields must be documented before adding them to the
corpus output.

## `hierarchy.jsonl`

One record per parent-child relationship. The document root has no parent and
therefore has no edge record.

Required fields:

| Field | Type | Meaning |
|---|---|---|
| `arxiv_id` | string | Base arXiv ID |
| `version_id` | string | Version key, such as `2601.03156v1` |
| `version` | integer | arXiv version number |
| `element_id` | string | Child node ID; must exist in `elements.jsonl` |
| `parent_id` | string | Parent node ID; must exist in `elements.jsonl` and belong to the same version |

For a successfully parsed version, `hierarchy_edge_count` should equal
`element_count - 1` because the output is a tree with exactly one root.

## `bibtex.jsonl`

One record per extracted BibTeX or `\\bibitem` bibliography entry. Citation
keys are version-local; duplicate keys within one version may produce multiple
records and should not be silently overwritten.

Required fields:

| Field | Type | Meaning |
|---|---|---|
| `version_id`, `arxiv_id` | string | Source version identity |
| `version` | integer | arXiv version number |
| `citation_key` | string | Bibliography key |
| `entry_type` | string | BibTeX entry type, e.g. `article`, `book`, `misc` |
| `source_kind` | string | `bib_file` or `bibitem` |
| `source_file` | string | Relative source path within the version package |
| `raw_bibtex` | string | Original entry text, or source reference text for `bibitem` |
| `bibtex_entry` | string | Entry in BibTeX-like form, preserving the full `bibitem` reference in `note` |
| `cited` | boolean | Whether the key occurs in extracted citation markers |
| `citation_count` | integer | Number of marker occurrences for the key in this version |

For `source_kind = "bibitem"`, `parsed_fields` (object of inferred author,
title, journal, and/or year strings) and `field_parse_status` are optional.
`field_parse_status` is `partial_structured` when at least one field was
inferred and `note_only` when the complete reference is retained only in
`note`. These heuristics do not guarantee bibliographic correctness. `.bib`
records retain their original BibTeX and do not need these two fields.

## `citations.jsonl`

One record per distinct citation key per version, after citation macros are
normalized to markers.

| Field | Type | Meaning |
|---|---|---|
| `version_id`, `arxiv_id` | string | Citing version identity |
| `version` | integer | arXiv version number |
| `citation_key` | string | Cited bibliography key |
| `citation_count` | integer | Number of occurrences in parsed content |
| `element_ids` | array of strings | Elements containing a citation marker for this key |
| `bibliography_match` | boolean | Whether an extracted bibliography entry with this key exists in this version |
| `bibliography_sources` | array of strings | Relative source paths for matching extracted entries; empty when unmatched |

Every unmatched key must remain in this file with `bibliography_match: false`.
Do not drop citations because a `.bib` or `.bbl` source is missing.

## `parse_status.jsonl`

Exactly one summary record per manifest version selected for the run.

Required fields:

| Field | Type | Meaning |
|---|---|---|
| `version_id`, `arxiv_id` | string | Version identity |
| `version` | integer | arXiv version number |
| `status` | string | Parser lifecycle status (values below) |
| `root_tex` | string | Relative selected root TeX path, or empty string when none is found |
| `compilation_files` | array of strings | Reachable TeX files selected for parsing |
| `element_count`, `hierarchy_edge_count` | integer | Counts for this version |
| `bibliography_entry_count` | integer | Extracted entries for this version |
| `citation_key_count` | integer | Distinct citation keys for this version |
| `matched_citation_key_count` | integer | Distinct keys matched to extracted bibliography records |
| `missing_citation_keys` | array of strings | Citation keys without extracted bibliography matches |
| `uncited_bibliography_key_count` | integer | Distinct extracted keys not cited in parsed content |
| `structured_bibitem_count` | integer | `bibitem` records with at least one inferred field |
| `issues` | array of strings | Warnings and failures encountered while processing this version |

Allowed lifecycle statuses:

- `parsed`: document parsing completed. `issues` may still contain warnings,
  including missing bibliography files; check `issues` and citation counts.
- `parse_error`: an exception occurred while parsing document content.
- `empty_no_tex`: the M1 source status is terminal and contains no parseable
  TeX source (for example `pdf_only`, `not_found`, `not_tex`, or `no_tex`).
- `blocked_by_source_status`: M1 recorded a source status outside `ok` and
  outside the terminal empty-source group.
- `no_document_root`: source status was `ok`, but no TeX root containing
  `\\documentclass` could be selected.

An issue does not automatically change `status` from `parsed`; for example,
an absent `.bbl` is recorded in `issues`, and all its unmatched citation keys
remain in `citations.jsonl` and `missing_citation_keys`.

## Cross-file invariants

Before accepting a full run, validate these rules:

1. `parse_status.jsonl` contains one row for each selected manifest `version_id`.
2. Every element/edge/bibliography/citation row belongs to a version present
   in `parse_status.jsonl`; `version_id`, `arxiv_id`, and `version` agree.
3. `element_count` and `hierarchy_edge_count` equal the actual per-version row
   counts in the corresponding files.
4. Every hierarchy `element_id` and `parent_id` resolves to an element in the
   same version. Each parsed version has exactly one document root.
5. `bibliography_entry_count` and `citation_key_count` equal the row counts in
   their files. `matched_citation_key_count` equals the number of citation
   rows whose `bibliography_match` is true.
6. `missing_citation_keys` equals the citation keys whose
   `bibliography_match` is false; no unmatched key is discarded.
7. Records may include only the required fields and the explicitly optional
   fields described above. Any schema change increments this document's
   version and must be made before the full run, not midway through it.

## Run destination

Keep pilot outputs separate from corpus outputs. From the repository root,
write the full parse to a new destination such as:

```bash
python3 src/parse_arxiv.py --all --out data/arxiv/parsed_m2
```

The current parser refuses to overwrite existing output unless `--force` is
used, and it opens output files in write mode. It does not resume interrupted
runs. Do not use `--force` on the full output unless intentionally restarting
from the beginning; implement or choose a separate recovery plan before a long
corpus run.

After a full run, validate the generated files and cross-file references with:

```bash
python3 src/validate_m2_output.py --input data/arxiv/parsed_m2
```
