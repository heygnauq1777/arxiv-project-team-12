# M2 parser pilot review

Review date: 2026-11-25

## Scope and method

Reviewed ten pilot versions configured in `src/parse_arxiv.py`. The audit
compared source headings and list markers with `elements.jsonl` and
`hierarchy.jsonl`, checked hierarchy edge integrity, scanned sentence nodes for
remaining TeX commands, and inspected bibliography/caption examples from both
`.bib` and `thebibliography`/`\bibitem` sources. This pilot does not verify
every formula, table cell, or scientific statement and does not establish that
all arXiv TeX styles are supported.

## Findings and fixes

1. The BibTeX parser previously missed `atil2024non` in
   `2601.03156v1/example.bib`: a quote inside a brace-delimited field toggled
   the parser's quote state incorrectly. Quote state is now changed only at
   the outer entry-field level. The citation now matches; this sample has 79
   bibliography entries and all 67 cited keys match.
2. `2601.03163v1/main.tex` includes `main.bbl`, but that file is absent from
   the downloaded source package. No `.bib` fallback is present either. The
   parser records `bibliography output not found: main.bbl in main.tex`, keeps
   all 51 citation keys in `citations.jsonl` as unmatched, and emits zero
   bibliography entries. The references must remain unresolved unless the
   missing `.bbl` or original `.bib` is obtained; do not fabricate records.
3. Added bibliography/caption samples exposed another source-package gap:
   `2601.03160v1/aa_main_semilinear.tex` calls `\bibliography{bibliography}`,
   but the version directory contains no `.bib` file. The parser records this
   missing source and preserves all 43 cited keys as unmatched. Its three
   captions (two figures and one table) are captured.
4. `\bibitem` references are converted to BibTeX entries with the complete
   cleaned reference in `note`. A conservative heuristic separates author,
   title, journal, and year when the source has a recognizable author-year
   form. It structured all 42 entries in `2601.03157v1` (for example,
   `bkak2016interfacial`); the additional compact-style sample
   `2601.03189v1` has 40 entries for which the parser now leaves fields empty
   and preserves the full reference in `note`, rather than incorrectly
   assigning the whole author-plus-journal string to `author`. Thus generated
   entries are useful for key matching and partial metadata, but author/title
   extraction remains style-dependent and should be refined with more formats.
5. The additional caption sample `2601.03189v1` yields 11 figure captions.
   Together, current pilot outputs contain 100 caption-bearing figure/table
   nodes. Manual samples from `2601.03156v1`, `2601.03160v1`, and
   `2601.03189v1` retain readable caption text, including inline math and
   citation/reference markers. This is a spot check, not proof that all
   caption macros or subfigure layouts work.
6. The new samples also exposed `eqnarray` formula environments, now classified
   as block formulas, and `tcolorbox` wrappers, now retained as `callout`
   containers. `2601.03160v1` still has six sentence nodes with legacy `\bf`
   formatting or inline TeX that need separate cleanup/review.

## Pilot results

All ten samples parse and have one document root; no hierarchy edge points to
a missing element. Source list environment/item counts match tree counts in
each sample. The generated outputs contain 3,978 elements, 536 bibliography
records, and 412 distinct citation keys; 318 citation keys match extracted
bibliography entries. The unmatched keys are concentrated in the two
source-package gaps described above (51 for `2601.03163v1`, 43 for
`2601.03160v1`).

| Version | Root | TeX files | Elements | Bibliography/caption notes |
|---|---|---:|---:|---|
| `2601.03156v1` | `example.tex` | 4 | 472 | 79 BibTeX entries; 67/67 cited keys matched after fixing `atil2024non`; 16 caption nodes |
| `2601.03157v1` | `main.tex` | 1 | 148 | 42 `\bibitem` entries with author/title/journal/year fields; 42/42 matched |
| `2601.03158v1` | `main.tex` | 1 | 87 | 57 BibTeX entries; 29/29 matched |
| `2601.03159v1` | `main.tex` | 2 | 171 | 37 BibTeX entries; 30/30 matched |
| `2601.03162v1` | `neurips_2025.tex` | 3 | 369 | 61 BibTeX entries; 57/57 matched |
| `2601.03163v1` | `main.tex` | 8 | 437 | Missing `main.bbl`; 0 entries, all 51 citation keys retained as unmatched |
| `2601.05012v1` | `squirrel_parser.tex` | 1 | 504 | 20 BibTeX entries; 14/14 matched |
| `2601.03175v1` | `main.tex` | 1 | 1,072 | 200 BibTeX entries; 39/39 matched; nested lists to depth 3 |
| `2601.03160v1` | `aa_main_semilinear.tex` | 1 | 487 | Missing `bibliography.bib`; 0 entries, 43 unmatched keys; 3 captions |
| `2601.03189v1` | `main.tex` | 1 | 231 | 40 `\\bibitem` entries retained as note-only; 40/40 matched; 11 figure captions |

The nested-list sample `2601.03175v1` has 12 list environments and 44
`\item` markers in source; the tree has the same counts, nesting depth 3, and
four nested list nodes parented by list items.

## Remaining review and limitations

- Manually inspect the 40 note-only `\bibitem` entries in `2601.03189v1` and
  add a separate recognizer only for bibliographic forms that can be parsed
  reliably. Do not infer titles where the source does not provide one.
- Obtain or explicitly document the missing bibliography sources for
  `2601.03163v1` and `2601.03160v1`; unresolved keys are intentionally not
  discarded.
- Clean up and inspect the six remaining TeX-bearing sentence nodes in
  `2601.03160v1`.
- Sample captions across more figure/table environments, including subfigures,
  `captionof`, long tables, and papers that define custom caption macros.
- Pilot coverage is only ten versions. Parser status `parsed` means the parser
  completed, not that every extracted node is semantically correct. Full
  corpus parsing, error categorization, cross-version deduplication, and
  bibliography merging remain future work.

## Reproduce the review

From the repository root:

```bash
python3 -m py_compile src/parse_arxiv.py src/audit_parser_pilot.py
python3 src/parse_arxiv.py --samples --force
python3 src/audit_parser_pilot.py
```

Pilot JSONL outputs are generated under `data/arxiv/parser_pilot/`; the data
directory is not committed. Audit output helps locate mismatches, but manual
source comparison remains necessary for unusual macros, captions, formulas,
and bibliography styles.
