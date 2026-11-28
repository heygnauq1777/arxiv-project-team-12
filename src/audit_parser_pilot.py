"""Review pilot parser outputs for common structural mismatches.

Run from the repository root after ``parse_arxiv.py --samples``.
This is a heuristic audit aid; it does not replace reading each TeX sample.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

import parse_arxiv as parser


HEADING_KINDS = set(parser.HEADING_LEVELS) | {"appendix_section", "acknowledgements"}
LATEX_COMMAND = re.compile(r"\\(?:begin|end)\s*\{|\\[A-Za-z]+")
INLINE_MATH = re.compile(r"\$[^$]*\$|\\\([^\n]*?\\\)")
REF_WORD = re.compile(r"references?|bibliography|works\s+cited", re.I)
LIST_ENV_TOKEN = re.compile(
    parser.BS + r"(?P<op>begin|end)\s*\{(?P<env>itemize\*?|enumerate\*?|description\*?)\}"
)


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        raise SystemExit(f"Missing {path}; run src/parse_arxiv.py --samples first")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def source_headings(status: dict, paper_root: Path) -> list[str]:
    version_dir = paper_root / status["arxiv_id"].replace(".", "-") / f"v{status['version']}"
    root = version_dir / status["root_tex"]
    expanded, _, _ = parser.expand_file(root, version_dir)
    begin = parser.DOCUMENT_BEGIN_RE.search(expanded)
    if not begin:
        return []
    end = parser.DOCUMENT_END_RE.search(expanded, begin.end())
    body = expanded[begin.end() : end.start() if end else len(expanded)]
    scan = parser.mask_block_environments(body)
    titles = []
    for match in parser.HEADING_RE.finditer(scan):
        title, _ = parser.heading_title(body, match)
        titles.append(title)
    return titles


def find_nested_sample(manifest: Path, paper_root: Path) -> None:
    with manifest.open(encoding="utf-8", newline="") as stream:
        rows = csv.DictReader(stream)
        for row in rows:
            if row.get("source_status") != "ok":
                continue
            version_dir = paper_root / row["arxiv_id"].replace(".", "-") / f"v{row['version']}"
            if not version_dir.is_dir():
                continue
            root_file, reachable, _ = parser.find_root(version_dir.resolve())
            if root_file is None:
                continue
            compiled = {path.resolve() for path in reachable}
            for source in sorted(version_dir.rglob("*.tex")):
                if source.resolve() not in compiled:
                    continue
                try:
                    content = parser.mask_verbatim(parser.strip_comments(source.read_text(encoding="utf-8", errors="replace")))
                except OSError:
                    continue
                stack: list[str] = []
                maximum = 0
                for token in LIST_ENV_TOKEN.finditer(content):
                    env = token.group("env")
                    if token.group("op") == "begin":
                        stack.append(env)
                        maximum = max(maximum, len(stack))
                    elif stack and stack[-1] == env:
                        stack.pop()
                    elif env in stack:
                        while stack and stack[-1] != env:
                            stack.pop()
                        if stack:
                            stack.pop()
                if maximum > 1:
                    print(f"version_id: {row['version_id']}")
                    print(f"root_tex: {root_file.relative_to(version_dir.resolve())}")
                    print(f"nested_list_tex: {source.resolve().relative_to(version_dir.resolve())}")
                    print(f"maximum_list_depth: {maximum}")
                    return
    print("No nested-list source found in reachable TeX files listed in the manifest.")


def find_bibliography_caption_samples(manifest: Path, paper_root: Path) -> None:
    """Find new versions combining bibliography sources with figure/table captions."""
    existing_arxiv_ids = {sample[:-2] for sample in parser.DEFAULT_SAMPLES}
    found_modes: set[str] = set()
    with manifest.open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            version_id = row["version_id"]
            if row["arxiv_id"] in existing_arxiv_ids or row.get("source_status") != "ok":
                continue
            version_dir = paper_root / row["arxiv_id"].replace(".", "-") / f"v{row['version']}"
            if not version_dir.is_dir():
                continue
            root_file, reachable, _ = parser.find_root(version_dir.resolve())
            if root_file is None:
                continue
            combined = []
            for source in reachable:
                try:
                    combined.append(parser.strip_comments(source.read_text(encoding="utf-8", errors="replace")))
                except OSError:
                    continue
            source_text = "\n".join(combined)
            has_bibitem = bool(parser.BIBITEM_RE.search(source_text))
            has_bib_resource = bool(parser.BIB_RESOURCE_RE.search(source_text)) or bool(list(version_dir.rglob("*.bib")))
            has_caption = bool(re.search(parser.BS + r"caption(?:of)?\s*\*?\s*\{", source_text))
            if not has_caption:
                continue
            mode = "bibitem" if has_bibitem else "bibfile" if has_bib_resource else "none"
            if mode not in {"bibitem", "bibfile"} or mode in found_modes:
                continue
            print(
                f"{version_id}: root={root_file.relative_to(version_dir.resolve())}; "
                f"bibliography={mode}; captions present"
            )
            found_modes.add(mode)
            if found_modes == {"bibitem", "bibfile"}:
                return
    if not found_modes:
        print("No additional version combining reachable bibliography sources and captions was found.")
    elif found_modes != {"bibitem", "bibfile"}:
        print("Only one bibliography style was found among the additional caption samples.")


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", type=Path, default=Path("data/arxiv/parser_pilot"))
    cli.add_argument("--paper-root", type=Path, default=Path("data/arxiv/papers"))
    cli.add_argument("--manifest", type=Path, default=Path("data/arxiv/m1_manifest.csv"))
    cli.add_argument("--find-nested", action="store_true", help="Find a reachable source version with nested lists")
    cli.add_argument("--find-bib-caption-samples", action="store_true", help="Find more bibliography/caption samples")
    args = cli.parse_args()

    if args.find_nested:
        find_nested_sample(args.manifest, args.paper_root)
        return
    if args.find_bib_caption_samples:
        find_bibliography_caption_samples(args.manifest, args.paper_root)
        return

    statuses = load_jsonl(args.input / "parse_status.jsonl")
    elements = load_jsonl(args.input / "elements.jsonl")
    edges = load_jsonl(args.input / "hierarchy.jsonl")
    by_version: dict[str, list[dict]] = defaultdict(list)
    for element in elements:
        by_version[element["version_id"]].append(element)
    edges_by_version: dict[str, list[dict]] = defaultdict(list)
    for edge in edges:
        edges_by_version[f"{edge['arxiv_id']}v{edge['version']}"] .append(edge)

    for status in statuses:
        vid = status["version_id"]
        rows = by_version.get(vid, [])
        kinds = Counter(row["kind"] for row in rows)
        ids = {row["element_id"] for row in rows}
        row_by_id = {row["element_id"]: row for row in rows}
        version_edges = edges_by_version.get(vid, [])
        bad_edges = [edge for edge in version_edges if edge["element_id"] not in ids or edge["parent_id"] not in ids]
        actual_titles = [row["content"] for row in rows if row["kind"] in HEADING_KINDS]
        expected_titles = source_headings(status, args.paper_root)
        missing_titles = [title for title in expected_titles if title not in actual_titles and not REF_WORD.fullmatch(title)]
        version_dir = args.paper_root / status["arxiv_id"].replace(".", "-") / f"v{status['version']}"
        source_text, _, _ = parser.expand_file(version_dir / status["root_tex"], version_dir)
        list_envs_in_source = len(re.findall(parser.BS + r"begin\s*\{(?:itemize\*?|enumerate\*?|description\*?)\}", source_text))
        list_items_in_source = len(re.findall(parser.BS + r"item(?![A-Za-z])(?:\s*\[[^\]]*\])?", source_text))
        source_list_depth = 0
        max_source_list_depth = 0
        list_tokens = re.compile(parser.BS + r"(?P<op>begin|end)\s*\{(?:itemize\*?|enumerate\*?|description\*?)\}")
        for token in list_tokens.finditer(source_text):
            source_list_depth += 1 if token.group("op") == "begin" else -1
            max_source_list_depth = max(max_source_list_depth, source_list_depth)
        nested_lists = 0
        parent_of = {edge["element_id"]: edge["parent_id"] for edge in version_edges}
        for row in rows:
            if row["kind"] != "list":
                continue
            ancestor = parent_of.get(row["element_id"])
            while ancestor in parent_of:
                if row_by_id.get(ancestor, {}).get("kind") == "list_item":
                    nested_lists += 1
                    break
                ancestor = parent_of.get(ancestor)
        raw_sentences = []
        for row in rows:
            if row["kind"] != "sentence":
                continue
            prose_only = INLINE_MATH.sub(" ", row["content"])
            if LATEX_COMMAND.search(prose_only):
                raw_sentences.append(row)
        ref_nodes = [row for row in rows if row["kind"] in HEADING_KINDS and REF_WORD.fullmatch(row["content"])]
        child_counts = Counter(edge["parent_id"] for edge in version_edges)
        roots = [row for row in rows if row["kind"] == "document"]

        print(f"\n=== {vid} | root={status['root_tex']} | files={len(status['compilation_files'])} | status={status['status']} ===")
        print("kinds:", dict(sorted(kinds.items())))
        print(f"integrity: nodes={len(rows)}, edges={len(version_edges)}, bad_edges={len(bad_edges)}, document_roots={len(roots)}")
        if "bibliography_entry_count" in status:
            print(
                "bibliography:",
                f"{status['bibliography_entry_count']} entries; citation keys matched "
                f"{status['matched_citation_key_count']}/{status['citation_key_count']}"
            )
            if status.get("missing_citation_keys"):
                print("unmatched citation keys:", status["missing_citation_keys"][:12])
        if status.get("issues"):
            print("parser notes:", "; ".join(status["issues"]))
        if missing_titles:
            print("source headings not found in tree:", missing_titles)
        if list_envs_in_source != kinds.get("list", 0) or list_items_in_source != kinds.get("list_item", 0):
            print(
                "list count mismatch: source envs/items="
                f"{list_envs_in_source}/{list_items_in_source}, tree lists/items="
                f"{kinds.get('list', 0)}/{kinds.get('list_item', 0)}"
            )
        else:
            print(
                f"list check: source and tree agree ({list_envs_in_source} lists, {list_items_in_source} items; "
                f"source max nesting={max_source_list_depth}, tree nested lists={nested_lists})"
            )
        if max_source_list_depth > 1 and nested_lists == 0:
            print("nested-list shape needs visual review: source nesting and tree nesting differ")
        if ref_nodes:
            print("reference heading nodes (check these are absent):", [n["content"] for n in ref_nodes])
        if raw_sentences:
            print(f"sentences with possible LaTeX ({len(raw_sentences)}; inspect manually):")
            for row in raw_sentences[:8]:
                print(" ", row["element_id"], repr(row["content"][:180]))
            if len(raw_sentences) > 8:
                print("  ...")
        if bad_edges:
            print("broken edges:", bad_edges[:3])
        if len(roots) == 1 and roots[0]["element_id"] in child_counts:
            print("root has children:", child_counts[roots[0]["element_id"]])
        print("review manually: section parents, nested list structure, captions, appendix and acknowledgements")


if __name__ == "__main__":
    main()
