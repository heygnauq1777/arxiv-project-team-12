# M2 full-run validation summary

Validation date: 2026-11-25

## Scope

Validated the complete `data/arxiv/parsed_m2/` output against the 7,561
version IDs in `data/arxiv/m1_manifest.csv` using
`src/validate_m2_output.py`. The validator streamed all five JSONL files and
checked record schemas, per-version counts, version identity, tree structure,
hierarchy endpoints, citation element references, bibliography matches, and
unmatched citation key retention.

## Validation result

**Consistency validation passed with 0 errors.**

| Output | Records |
|---|---:|
| `parse_status.jsonl` | 7,561 |
| `elements.jsonl` | 3,186,670 |
| `hierarchy.jsonl` | 3,179,676 |
| `bibtex.jsonl` | 1,871,675 |
| `citations.jsonl` | 319,463 |

The status IDs exactly cover the M1 manifest. Every `parsed` version has one
document root and a tree edge count equal to elements minus one. All hierarchy
child/parent IDs and citation element IDs resolve within the same version.
Per-version status counts match the corresponding JSONL files. Citation match
flags agree with bibliography keys, and the listed unmatched keys are
preserved.

## Parse status

| Status | Versions | Interpretation |
|---|---:|---|
| `parsed` | 6,994 | Document parsing completed; this does not mean every source element is perfect |
| `empty_no_tex` | 540 | M1 source package has no parseable TeX, including PDF-only or unavailable source cases |
| `parse_error` | 19 | Parser raised an exception; details remain in the version's `issues` |
| `no_document_root` | 8 | M1 marked the source as available, but no supported document root was selected |

There are 7,021 M1 versions with `source_status=ok`; 27 of these ended as
`parse_error` or `no_document_root`. These remain in the output and were not
removed from the denominator.

## Recorded issues and limitations

There are 3,292 versions with one or more issue messages, for 11,115 messages
total. Frequent issue categories include:

- 1,357 `thebibliography` environment exclusions from the hierarchy; the
  bibliography entries are handled separately.
- 869 `bibliography source not found` messages and 68 missing bibliography
  output (`.bbl`) messages.
- 184 unclosed `$$` display-math warnings.
- 548 messages reporting no `.tex` file containing `\documentclass`.
- 30 messages indicating multiple plausible document roots.
- 19 parser exceptions; these correspond to the 19 `parse_error` versions.

The output contains 319,463 distinct citation records, of which 282,175 match
an extracted bibliography record and 37,288 remain unmatched. Unmatched keys
were retained. A `parsed` status can still have issues, including missing
bibliography sources, unresolved includes, or math warnings. This run confirms
output integrity and accounting, not full semantic correctness of all 3.18
million extracted nodes or coverage of every LaTeX dialect.

## Reproduce

```bash
python3 src/validate_m2_output.py --input data/arxiv/parsed_m2
```

The validator reads JSONL incrementally and uses a temporary SQLite index for
cross-file ID checks. It does not modify parser outputs.
