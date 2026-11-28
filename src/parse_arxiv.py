"""Pilot LaTeX hierarchy parser driven by the M1 version manifest.

This first implementation targets the structural parsing pilot, not final
cross-version deduplication or BibTeX consolidation.

Examples (run from repository root):
    python src/parse_arxiv.py --samples
    python src/parse_arxiv.py --sample-ids 2601.03157v1,2601.03162v1
    python src/parse_arxiv.py --all --out data/arxiv/parsed_pilot
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


BS = re.escape(chr(92))
DEFAULT_SAMPLES = [
    "2601.03156v1",  # multi-file, lists, figures, appendix
    "2601.03157v1",  # single file, formulas, figure, bibitem
    "2601.03158v1",  # single file, appendix, figure
    "2601.03159v1",  # input files, macros/glossary, list
    "2601.03162v1",  # main root plus included appendix/diagram TeX
    "2601.03163v1",  # many included TeX files, tables and formulas
    "2601.05012v1",  # standalone paper, formula/list/figure
    "2601.03175v1",  # nested itemize/enumerate lists (depth 3)
    "2601.03160v1",  # alternate root, .bib bibliography and caption
    "2601.03189v1",  # bibitem bibliography and captions
]

INCLUDE_RE = re.compile(
    BS + r"(?:input|include)\s*(?:\[[^\]]*\]\s*)?\{([^{}]+)\}"
)
DOCUMENTCLASS_RE = re.compile(BS + r"documentclass(?:\[[^\]]*\])?\s*\{")
DOCUMENT_BEGIN_RE = re.compile(BS + r"begin\s*\{document\}")
DOCUMENT_END_RE = re.compile(BS + r"end\s*\{document\}")
TITLE_RE = re.compile(BS + r"title\s*\{")
AFTERPAGE_RE = re.compile(BS + r"afterpage\s*\{")
CAPTIONOF_RE = re.compile(BS + r"captionof\s*\{(?P<kind>figure|table)\}\s*\{")
BIB_RESOURCE_RE = re.compile(
    BS + r"(?:bibliography|addbibresource)\*?(?:\s*\[[^\]]*\])?\s*\{([^{}]+)\}"
)
BIB_OUTPUT_RE = re.compile(BS + r"(?:input|include)\s*(?:\[[^\]]*\]\s*)?\{([^{}]+\.bbl)\}", re.I)
BIBITEM_RE = re.compile(BS + r"bibitem\*?(?:\s*\[[^\]]*\])?\s*\{([^{}]+)\}")
CITATION_MARKER_RE = re.compile(r"\[CITE:\s*([^\]]+)\]")
CAPTION_RE = re.compile(BS + r"caption\*?(?:\s*\[[^\]]*\])?\s*\{")
HEADING_RE = re.compile(
    BS
    + r"(?P<command>part|chapter|section|subsection|subsubsection|paragraph|subparagraph)"
    + r"(?P<star>\*)?\s*(?:\[[^\]]*\]\s*)?\{"
)
BLOCK_ENV_RE = re.compile(
    BS
    + r"begin\s*\{(?P<env>figure\*?|table\*?|wraptable\*?|longtable|tabular\*?|equation\*?|align\*?|alignat\*?|"
    + r"gather\*?|multline\*?|flalign\*?|eqnarray\*?|itemize\*?|enumerate\*?|description\*?|tcolorbox|"
    + r"thebibliography|verbatim\*?|Verbatim|lstlisting|minted|algorithm\*?|"
    + r"theorem\*?|lemma\*?|proposition\*?|corollary\*?|definition\*?|defn\*?|"
    + r"axiom\*?|constraint\*?|assumption\*?|claim\*?|fact\*?|notation\*?|observation\*?|"
    + r"proof|remark\*?|example\*?|ack|acknowledg(?:e)?ments?|tikzpicture|landscape)\}"
)
LIST_TOKEN_RE = re.compile(
    BS
    + r"(?P<begin>begin|end)\s*\{(?P<env>itemize\*?|enumerate\*?|description\*?)\}"
    + r"|"
    + BS
    + r"item(?:\s*\[[^\]]*\])?"
)
HEADING_LEVELS = {
    "part": 0,
    "chapter": 1,
    "section": 2,
    "subsection": 3,
    "subsubsection": 4,
    "paragraph": 5,
    "subparagraph": 6,
}
LIST_ENVS = {"itemize", "itemize*", "enumerate", "enumerate*", "description", "description*"}
PROSE_ENV_KINDS = {
    "tcolorbox": "callout",
    "theorem": "theorem", "theorem*": "theorem", "lemma": "theorem", "lemma*": "theorem",
    "proposition": "theorem", "proposition*": "theorem", "corollary": "theorem", "corollary*": "theorem",
    "axiom": "theorem", "axiom*": "theorem", "constraint": "theorem", "constraint*": "theorem",
    "assumption": "theorem", "assumption*": "theorem", "claim": "theorem", "claim*": "theorem",
    "fact": "theorem", "fact*": "theorem", "notation": "theorem", "notation*": "theorem",
    "observation": "theorem", "observation*": "theorem",
    "definition": "definition", "definition*": "definition", "defn": "definition", "defn*": "definition",
    "proof": "proof", "remark": "remark", "remark*": "remark", "example": "example", "example*": "example",
}
MATH_ENVS = {
    "equation",
    "equation*",
    "align",
    "align*",
    "alignat",
    "alignat*",
    "gather",
    "gather*",
    "multline",
    "multline*",
    "flalign",
    "flalign*",
    "eqnarray",
    "eqnarray*",
}
FIGURE_ENVS = {"figure", "figure*", "tikzpicture", "table", "table*", "wraptable", "wraptable*", "longtable", "tabular", "tabular*"}
VERBATIM_ENVS = {"verbatim", "verbatim*", "Verbatim", "lstlisting", "minted"}
TERMINAL_EMPTY_SOURCE = {"pdf_only", "not_found", "not_tex", "no_tex"}


def strip_comments(text: str) -> str:
    """Remove TeX comments while preserving escaped percent signs and newlines."""
    out: list[str] = []
    i = 0
    while i < len(text):
        if text.startswith(chr(92) + "begin{", i):
            match = re.match(
                BS + r"begin\{(?P<env>verbatim\*?|Verbatim|lstlisting|minted)\}",
                text[i:],
            )
            if match:
                env = match.group("env")
                end_marker = chr(92) + f"end{{{env}}}"
                end = text.find(end_marker, i + match.end())
                if end >= 0:
                    end += len(end_marker)
                    out.append(text[i:end])
                    i = end
                    continue
        if text[i] == "%":
            slash_count = 0
            j = i - 1
            while j >= 0 and text[j] == chr(92):
                slash_count += 1
                j -= 1
            if slash_count % 2 == 0:
                newline = text.find("\n", i)
                if newline < 0:
                    break
                out.append("\n")
                i = newline + 1
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


def mask_verbatim(text: str) -> str:
    """Blank verbatim-like environments without changing offsets/newlines."""
    out = list(text)
    for match in list(BLOCK_ENV_RE.finditer(text)):
        env = match.group("env")
        if env not in VERBATIM_ENVS:
            continue
        end = find_matching_environment(text, env, match.end())
        if end is None:
            continue
        for pos in range(match.start(), end):
            if out[pos] != "\n":
                out[pos] = " "
    return "".join(out)


def read_braced(text: str, open_brace: int) -> tuple[str, int] | None:
    """Read a balanced {...} group; open_brace points at the opening brace."""
    if open_brace >= len(text) or text[open_brace] != "{":
        return None
    depth = 0
    i = open_brace
    while i < len(text):
        char = text[i]
        if char == "{" and (i == 0 or text[i - 1] != chr(92)):
            depth += 1
        elif char == "}" and (i == 0 or text[i - 1] != chr(92)):
            depth -= 1
            if depth == 0:
                return text[open_brace + 1 : i], i + 1
        i += 1
    return None


def resolve_include(including_file: Path, include_name: str, version_dir: Path) -> Path | None:
    name = include_name.strip().replace(chr(92), "/")
    candidate = (including_file.parent / name).resolve()
    options = [candidate]
    if not candidate.suffix:
        options = [candidate.with_suffix(".tex"), candidate]
    root = version_dir.resolve()
    for option in options:
        try:
            option.relative_to(root)
        except ValueError:
            continue
        if option.is_file():
            return option
    return None


def is_external_include(include_name: str) -> bool:
    """Bibliography/style/graphics inputs are not TeX source fragments."""
    suffix = Path(include_name.strip()).suffix.lower()
    return suffix in {".bbl", ".bib", ".bst", ".sty", ".cls", ".png", ".jpg", ".jpeg", ".pdf", ".eps"}


def include_targets(path: Path, version_dir: Path) -> tuple[list[tuple[int, int, Path]], list[str]]:
    source = strip_comments(path.read_text(encoding="utf-8", errors="replace"))
    scan_text = mask_verbatim(source)
    targets: list[tuple[int, int, Path]] = []
    issues: list[str] = []
    for match in INCLUDE_RE.finditer(scan_text):
        if is_external_include(match.group(1)):
            continue
        target = resolve_include(path, match.group(1), version_dir)
        if target is None:
            issues.append(f"unresolved include {match.group(1).strip()} in {path.name}")
        else:
            targets.append((match.start(), match.end(), target))
    return targets, issues


def reachable_files(root_file: Path, version_dir: Path) -> tuple[list[Path], list[str]]:
    visited: set[Path] = set()
    ordered: list[Path] = []
    issues: list[str] = []

    def visit(path: Path, stack: set[Path]) -> None:
        path = path.resolve()
        if path in stack:
            issues.append(f"include cycle at {path.relative_to(version_dir.resolve())}")
            return
        if path in visited:
            return
        visited.add(path)
        ordered.append(path)
        targets, file_issues = include_targets(path, version_dir)
        issues.extend(file_issues)
        next_stack = stack | {path}
        for _, _, target in targets:
            visit(target, next_stack)

    visit(root_file, set())
    return ordered, issues


def expand_file(path: Path, version_dir: Path, stack: set[Path] | None = None) -> tuple[str, list[Path], list[str]]:
    path = path.resolve()
    stack = set() if stack is None else stack
    if path in stack:
        return "", [], [f"include cycle at {path.relative_to(version_dir.resolve())}"]
    try:
        source = strip_comments(path.read_text(encoding="utf-8", errors="replace"))
    except OSError as exc:
        return "", [], [f"cannot read {path}: {exc}"]

    targets, issues = include_targets(path, version_dir)
    expanded: list[str] = []
    used_files = [path]
    cursor = 0
    next_stack = stack | {path}
    for start, end, target in targets:
        expanded.append(source[cursor:start])
        child_text, child_files, child_issues = expand_file(target, version_dir, next_stack)
        expanded.append("\n" + child_text + "\n")
        used_files.extend(child_files)
        issues.extend(child_issues)
        cursor = end
    expanded.append(source[cursor:])
    return "".join(expanded), used_files, issues


def find_root(version_dir: Path) -> tuple[Path | None, list[Path], list[str]]:
    tex_files = sorted(version_dir.rglob("*.tex"))
    candidates: list[tuple[int, int, int, Path, list[Path], list[str]]] = []
    for path in tex_files:
        try:
            source = strip_comments(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if not DOCUMENTCLASS_RE.search(mask_verbatim(source)):
            continue
        reachable, issues = reachable_files(path, version_dir)
        basename_rank = 0 if path.name.lower() in {"main.tex", "paper.tex", "article.tex"} else 1
        candidates.append((-len(reachable), basename_rank, len(path.parts), path, reachable, issues))

    if not candidates:
        return None, [], ["no .tex file containing \\documentclass"]
    candidates.sort(key=lambda item: (item[0], item[1], item[2], str(item[3])))
    winner = candidates[0]
    issues = list(winner[5])
    if len(candidates) > 1:
        top = candidates[0][:3]
        tied = [candidate for candidate in candidates if candidate[:3] == top]
        if len(tied) > 1:
            issues.append(
                "multiple plausible document roots; selected "
                + str(winner[3].relative_to(version_dir.resolve()))
            )
    return winner[3], winner[4], issues


def find_matching_environment(text: str, env: str, content_start: int) -> int | None:
    pattern = re.compile(
        BS + r"(?P<op>begin|end)\s*\{" + re.escape(env) + r"\}"
    )
    depth = 1
    for match in pattern.finditer(text, content_start):
        depth += 1 if match.group("op") == "begin" else -1
        if depth == 0:
            return match.end()
    return None


def mask_block_environments(text: str) -> str:
    out = list(mask_verbatim(text))
    masked_text = "".join(out)
    for match in list(BLOCK_ENV_RE.finditer(masked_text)):
        env = match.group("env")
        if env in VERBATIM_ENVS:
            continue
        end = find_matching_environment(masked_text, env, match.end())
        if end is None:
            continue
        for pos in range(match.start(), end):
            if out[pos] != "\n":
                out[pos] = " "
    return "".join(out)


def normalize_text(text: str) -> str:
    # Keep the contents of abstracts, but never retain their environment tags.
    text = re.sub(BS + r"(?:begin|end)\s*\{abstract\}", " ", text)
    text = re.sub(BS + r"textmu\b", "µ", text)
    text = re.sub(BS + r"texttimes(?![A-Za-z])", "×", text)
    for macro, value in (("milli", "m"), ("volt", "V"), ("keV", "keV")):
        text = re.sub(BS + macro + r"(?![A-Za-z])", value, text)
    text = re.sub(r"µ\s+", "µ", text)
    for command in ("SI", "qty"):
        pattern = re.compile(BS + command + r"\s*\{")
        while True:
            match = pattern.search(text)
            if not match:
                break
            first = read_braced(text, text.find("{", match.start(), match.end()))
            if first is None:
                break
            second_open = re.match(r"\s*\{", text[first[1]:])
            if not second_open:
                break
            second = read_braced(text, first[1] + second_open.end() - 1)
            if second is None:
                break
            unit = second[0]
            for macro, value in (("um", "µm"), ("nm", "nm"), ("mm", "mm"), ("MeV", "MeV"),
                                 ("ucurie", "µCi"), ("Mbecquerel", "MBq"), ("K", "K")):
                unit = re.sub(BS + macro + r"\b", value, unit)
            text = text[:match.start()] + first[0] + " " + unit + text[second[1]:]
    # Normalize citations/references to explicit markers so the keys survive for M2 BibTeX linking.
    for command, label in (("cite", "CITE"), ("citep", "CITE"), ("citet", "CITE"),
                           ("citeauthor", "CITE"), ("citeyear", "CITE"),
                           ("parencite", "CITE"), ("textcite", "CITE"),
                           ("ref", "REF"), ("eqref", "REF"), ("autoref", "REF"),
                           ("cref", "REF"), ("Cref", "REF")):
        command_re = re.compile(BS + command + r"\*?(?:\s*\[[^\]]*\]){0,2}\s*\{")
        while True:
            match = command_re.search(text)
            if not match:
                break
            group = read_braced(text, text.find("{", match.start(), match.end()))
            if group is None:
                break
            keys, end = group
            marker = f"[{label}: {normalize_text(keys)}]"
            text = text[:match.start()] + marker + text[end:]

    # Hyperlinks should contribute their visible label; bare URLs remain readable.
    for command in ("href", "hyperref"):
        command_re = re.compile(BS + command + r"\s*\{")
        while True:
            match = command_re.search(text)
            if not match:
                break
            first = read_braced(text, text.find("{", match.start(), match.end()))
            if first is None:
                break
            second = re.match(r"\s*\{", text[first[1]:])
            if second:
                visible = read_braced(text, first[1] + second.end() - 1)
                if visible:
                    text = text[:match.start()] + visible[0] + text[visible[1]:]
                    continue
            text = text[:match.start()] + first[0] + text[first[1]:]
    text = re.sub(BS + r"url\s*\{([^{}]*)\}", r"\1", text)
    text = re.sub(BS + r"(?:label|index|vspace|hspace)\*?\s*(?:\[[^\]]*\])?\s*\{[^{}]*\}", " ", text)
    text = re.sub(BS + r"(?:centering|noindent|raggedright|small|footnotesize|scriptsize|large|normalsize|singlespacing)\b", " ", text)
    text = re.sub(BS + r"(?:glsdisablehyper|and|newline|linebreak|bigskip|smallskip|medskip|par|qed|qedsymbol|hfill|begingroup|endgroup|em)\b", " ", text)
    # Remove common layout-only commands/environments while retaining their prose.
    text = re.sub(BS + r"(?:setlength|addtolength)\s*\{[^{}]*\}\s*\{[^{}]*\}", " ", text)
    text = re.sub(BS + r"(?:maketitle|tableofcontents|newpage|clearpage|pagebreak|appendix)\b", " ", text)
    text = re.sub(BS + r"(?:begin|end)\s*\{(?:spacing|flushleft|flushright|center|landscape)\}(?:\s*\{[^{}]*\})?", " ", text)
    text = re.sub(BS + r"(?:toprule|midrule|bottomrule|hline|cline)(?:\{[^{}]*\})?", " ", text)
    text = re.sub(BS + r"rowcolors\s*\{[^{}]*\}\s*\{[^{}]*\}\s*\{[^{}]*\}", " ", text)
    text = re.sub(BS + r"rowcolor\s*\{[^{}]*\}", " ", text)
    text = re.sub(BS + r"renewcommand\s*\{[^{}]*\}\s*\{[^{}]*\}", " ", text)
    for command in ("textbf", "textit", "emph", "textrm", "texttt", "mbox", "caption", "footnote",
                    "say", "afterpage", "textsubscript", "textsuperscript", "cd", "gls", "glspl", "Gls", "Glspl"):
        pattern = re.compile(BS + command + r"\s*\{")
        while True:
            match = pattern.search(text)
            if not match:
                break
            open_brace = text.find("{", match.start())
            group = read_braced(text, open_brace)
            if group is None:
                break
            inner, end = group
            text = text[: match.start()] + inner + text[end:]
    text = text.replace("~", " ")
    text = re.sub(BS + r"\\\s*", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def remove_metadata_commands(text: str) -> str:
    """Remove author/title/frontmatter commands while preserving abstract prose."""
    commands = (
        "title", "subtitle", "author", "authorrunning", "institute", "affiliation",
        "address", "email", "ead", "journal", "date", "thanks", "cortext",
        "fntext", "fnref", "corref", "orcid", "orcidID", "titlerunning",
        "keywords", "ccsdesc", "sisetup",
        "bibliography", "bibliographystyle", "input", "include",
    )
    for command in commands:
        pattern = re.compile(BS + command + r"\*?(?:\s*\[[^\]]*\])?\s*\{")
        while True:
            match = pattern.search(text)
            if not match:
                break
            group = read_braced(text, text.find("{", match.start(), match.end()))
            if group is None:
                break
            text = text[:match.start()] + " " + text[group[1]:]
    for command in ("newcommand", "renewcommand", "providecommand"):
        pattern = re.compile(BS + command + r"\*?(?:\s*\[[^\]]*\])?\s*\{")
        while True:
            match = pattern.search(text)
            if not match:
                break
            first = read_braced(text, text.find("{", match.start(), match.end()))
            if first is None:
                break
            pos = first[1]
            optional = re.match(r"\s*\[[^\]]*\]", text[pos:])
            if optional:
                pos += optional.end()
            second_open = re.match(r"\s*\{", text[pos:])
            if not second_open:
                break
            second = read_braced(text, pos + second_open.end() - 1)
            if second is None:
                break
            text = text[:match.start()] + " " + text[second[1]:]
    for command in ("printbibliography", "nocite"):
        pattern = re.compile(BS + command + r"\*?(?:\s*\[[^\]]*\])?(?:\s*\{[^{}]*\})?")
        text = pattern.sub(" ", text)
    return text


def strip_frontmatter(body: str) -> str:
    """Drop publisher metadata and wrappers, retaining abstract content."""
    pattern = re.compile(BS + r"begin\s*\{frontmatter\}(?P<inner>.*?)" + BS + r"end\s*\{frontmatter\}", re.S)
    body = pattern.sub(lambda match: remove_metadata_commands(match.group("inner")), body)
    body = re.sub(BS + r"(?:begin|end)\s*\{(?:frontmatter|abstract)\}", " ", body)
    # Keywords and ACM classification XML are metadata rather than article prose.
    for env in ("keyword", "keywords", "CCSXML"):
        body = re.sub(BS + rf"begin\s*\{{{env}\}}.*?" + BS + rf"end\s*\{{{env}\}}", " ", body, flags=re.S | re.I)
    return body


def expand_simple_macros(text: str) -> str:
    """Expand no-argument newcommand definitions used in article prose/captions."""
    definition_re = re.compile(BS + r"(?:newcommand|renewcommand|providecommand)\*?\s*\{")
    definitions: dict[str, str] = {}
    spans: list[tuple[int, int]] = []
    for match in definition_re.finditer(text):
        name_group = read_braced(text, text.find("{", match.start(), match.end()))
        if name_group is None:
            continue
        pos = name_group[1]
        arity = re.match(r"\s*\[(\d+)\]", text[pos:])
        argument_count = int(arity.group(1)) if arity else 0
        if arity:
            pos += arity.end()
        body_open = re.match(r"\s*\{", text[pos:])
        if not body_open:
            continue
        body = read_braced(text, pos + body_open.end() - 1)
        if body is None:
            continue
        name = name_group[0].strip().lstrip(chr(92))
        if name and argument_count == 0:
            definitions[name] = body[0]
            spans.append((match.start(), body[1]))
    for start, end in reversed(spans):
        text = text[:start] + " " + text[end:]
    for _ in range(max(1, len(definitions))):
        changed = False
        for name, value in definitions.items():
            pattern = re.compile(BS + re.escape(name) + r"(?![A-Za-z])")
            text, count = pattern.subn(lambda _: value, text)
            changed = changed or bool(count)
        if not changed:
            break
    return text


def split_sentences(text: str) -> list[str]:
    text = normalize_text(text)
    if not text:
        return []
    protected: dict[str, str] = {}

    def protect(match: re.Match[str]) -> str:
        token = f"ZXQPROTECT{len(protected)}ZXQ"
        protected[token] = match.group(0)
        return token

    text = re.sub(r"https?://[^\s{}]+", protect, text)
    text = re.sub(r"\b\d+\.\d+\b", protect, text)
    text = re.sub(
        r"\b(?:e\.g|i\.e|et al|Fig|Figs|Eq|Eqs|Sec|Ref|Dr|Prof|vs|etc|No)\.",
        protect,
        text,
        flags=re.IGNORECASE,
    )
    # Inline math is protected from sentence splitting.
    text = re.sub(r"\$[^$\n]+\$|\\\([^\n]*?\\\)", protect, text)
    pieces = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'“‘(])", text)
    result = []
    for piece in pieces:
        for token, value in protected.items():
            piece = piece.replace(token, value)
        piece = piece.strip()
        if piece:
            result.append(piece)
    return result


def new_node(state: dict[str, Any], kind: str, content: str, parent_id: str | None) -> str:
    index = state["counter"]
    state["counter"] += 1
    node_id = f"{state['paper_key']}#v{state['version']}-n{index:06d}"
    state["elements"].append(
        {
            "element_id": node_id,
            "arxiv_id": state["arxiv_id"],
            "version_id": f"{state['arxiv_id']}v{state['version']}",
            "version": state["version"],
            "kind": kind,
            "content": content,
        }
    )
    if parent_id is not None:
        state["hierarchy"].append(
            {
                "arxiv_id": state["arxiv_id"],
                "version_id": f"{state['arxiv_id']}v{state['version']}",
                "version": state["version"],
                "element_id": node_id,
                "parent_id": parent_id,
            }
        )
    return node_id


def add_caption_node(state: dict[str, Any], kind: str, caption: str, parent_id: str) -> None:
    """Attach captionof text to the immediately preceding same-parent figure/table when possible."""
    parent_by_id = {edge["element_id"]: edge["parent_id"] for edge in state["hierarchy"]}
    for element in reversed(state["elements"]):
        if element["kind"] == kind and parent_by_id.get(element["element_id"]) == parent_id:
            element["caption"] = caption
            element["content"] = element["content"].rstrip() + "\nCaption: " + caption
            return
    node_id = new_node(state, kind, caption, parent_id)
    state["elements"][-1]["caption"] = caption


def extract_caption(text: str) -> str:
    match = CAPTION_RE.search(text)
    if not match:
        return ""
    group = read_braced(text, text.find("{", match.start(), match.end()))
    return normalize_text(group[0]) if group else ""


def add_prose(state: dict[str, Any], text: str, parent_id: str) -> None:
    for paragraph in re.split(r"\n\s*\n", text):
        for sentence in split_sentences(paragraph):
            new_node(state, "sentence", sentence, parent_id)


def list_item_ranges(text: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    depth = 0
    item_start: int | None = None
    for match in LIST_TOKEN_RE.finditer(text):
        if match.group("env"):
            if match.group("begin") == "begin":
                depth += 1
            else:
                depth = max(0, depth - 1)
        elif depth == 0:
            if item_start is not None:
                ranges.append((item_start, match.start()))
            item_start = match.end()
    if item_start is not None:
        ranges.append((item_start, len(text)))
    return ranges


def parse_list(state: dict[str, Any], env: str, inner: str, parent_id: str) -> None:
    list_id = new_node(state, "list", env, parent_id)
    ranges = list_item_ranges(inner)
    if not ranges:
        add_prose(state, inner, list_id)
        return
    for start, end in ranges:
        item_content = inner[start:end]
        label_match = re.match(r"\s*\[[^\]]*\]\s*", item_content)
        if label_match:
            item_content = item_content[label_match.end() :]
        item_id = new_node(state, "list_item", "", list_id)
        parse_blocks(state, item_content, item_id)


def parse_blocks(state: dict[str, Any], text: str, parent_id: str) -> None:
    block_re = re.compile(
        BLOCK_ENV_RE.pattern + r"|\$\$|(?<!\\)" + BS + r"\["
    )
    heading_stack: list[tuple[int, str]] = [(-1, parent_id)]
    cursor = 0
    while True:
        match = block_re.search(text, cursor)
        heading = HEADING_RE.search(text, cursor)
        afterpage = AFTERPAGE_RE.search(text, cursor)
        caption = CAPTIONOF_RE.search(text, cursor)
        events = [(m.start(), kind, m) for kind, m in (("block", match), ("heading", heading), ("afterpage", afterpage), ("caption", caption)) if m]
        if not events:
            add_prose(state, text[cursor:], heading_stack[-1][1])
            return
        _, event_kind, event = min(events, key=lambda item: item[0])
        if event_kind == "heading":
            heading = event
            current_parent = heading_stack[-1][1]
            add_prose(state, text[cursor : heading.start()], current_parent)
            title, title_end = heading_title(text, heading)
            command = heading.group("command")
            level = HEADING_LEVELS[command]
            while len(heading_stack) > 1 and heading_stack[-1][0] >= level:
                heading_stack.pop()
            section_id = new_node(state, command, title, heading_stack[-1][1])
            heading_stack.append((level, section_id))
            cursor = title_end
            continue
        current_parent = heading_stack[-1][1]
        if event_kind == "afterpage":
            afterpage = event
            add_prose(state, text[cursor : afterpage.start()], current_parent)
            group = read_braced(text, text.find("{", afterpage.start(), afterpage.end()))
            if group is None:
                state["issues"].append("unclosed \\afterpage argument")
                add_prose(state, text[afterpage.start() :], current_parent)
                return
            parse_blocks(state, group[0], current_parent)
            cursor = group[1]
            continue
        if event_kind == "caption":
            caption = event
            add_prose(state, text[cursor : caption.start()], current_parent)
            group = read_braced(text, caption.end() - 1)
            if group is None:
                state["issues"].append("unclosed \\captionof argument")
                add_prose(state, text[caption.start() :], current_parent)
                return
            add_caption_node(state, caption.group("kind"), normalize_text(group[0]), current_parent)
            cursor = group[1]
            continue
        match = event
        add_prose(state, text[cursor : match.start()], current_parent)

        if match.group(0) == "$$":
            close = text.find("$$", match.end())
            if close < 0:
                state["issues"].append("unclosed $$ display math")
                add_prose(state, text[match.start() :], current_parent)
                return
            formula = normalize_text(text[match.end() : close])
            new_node(state, "block_formula", f"\\begin{{equation}} {formula} \\end{{equation}}", current_parent)
            cursor = close + 2
            continue

        if text.startswith(chr(92) + "[", match.start()):
            close = text.find(chr(92) + "]", match.end())
            if close < 0:
                state["issues"].append("unclosed \\[ display math")
                add_prose(state, text[match.start() :], current_parent)
                return
            formula = normalize_text(text[match.end() : close])
            new_node(state, "block_formula", f"\\begin{{equation}} {formula} \\end{{equation}}", current_parent)
            cursor = close + 2
            continue

        env = match.group("env")
        end = find_matching_environment(text, env, match.end())
        if end is None:
            state["issues"].append(f"unclosed environment {env}")
            add_prose(state, text[match.start() :], current_parent)
            return
        env_matcher = re.compile(BS + r"(?P<op>begin|end)\s*\{" + re.escape(env) + r"\}")
        env_matches = list(env_matcher.finditer(text, match.end(), end))
        content_end = env_matches[-1].start() if env_matches else end
        block_content = text[match.end() : content_end]
        begin_prefix = re.match(r"\s*(?:\[[^\]]*\])?", block_content)
        env_title = ""
        if begin_prefix:
            option = re.search(r"\[([^\]]*)\]", begin_prefix.group(0))
            env_title = normalize_text(option.group(1)) if option else ""
            block_content = block_content[begin_prefix.end() :]

        if env == "thebibliography":
            state["issues"].append("thebibliography environment excluded from hierarchy")
        elif env in VERBATIM_ENVS:
            # Code/verbatim blocks are intentionally not sentence-parsed in this pilot.
            pass
        elif env in LIST_ENVS:
            parse_list(state, env, block_content, current_parent)
        elif env in FIGURE_ENVS:
            kind = "table" if env.startswith(("table", "wraptable", "longtable", "tabular")) else "figure"
            caption_text = extract_caption(block_content)
            new_node(state, kind, normalize_text(block_content), current_parent)
            if caption_text:
                state["elements"][-1]["caption"] = caption_text
        elif env in MATH_ENVS:
            new_node(state, "block_formula", normalize_text(block_content), current_parent)
        elif env in PROSE_ENV_KINDS:
            container_id = new_node(state, PROSE_ENV_KINDS[env], env_title, current_parent)
            parse_blocks(state, block_content, container_id)
        elif env == "landscape":
            parse_blocks(state, block_content, current_parent)
        elif env in {"ack", "acknowledgement", "acknowledgements"}:
            ack_id = new_node(state, "acknowledgements", "Acknowledgements", current_parent)
            parse_blocks(state, block_content, ack_id)
        elif env.startswith("algorithm"):
            new_node(state, "algorithm", normalize_text(block_content), current_parent)
        cursor = end


def heading_title(text: str, match: re.Match[str]) -> tuple[str, int]:
    opening = text.find("{", match.start(), match.end())
    group = read_braced(text, opening)
    if group is None:
        return "", match.end()
    title, end = group
    return normalize_text(title), end


def reference_heading(title: str) -> bool:
    return bool(re.fullmatch(r"\s*(?:references?|bibliography|works\s+cited)\s*", title, re.I))


def parse_document(state: dict[str, Any], expanded: str, root_title: str) -> str:
    begin = DOCUMENT_BEGIN_RE.search(expanded)
    if not begin:
        raise ValueError("root source has no \\begin{document}")
    end = DOCUMENT_END_RE.search(expanded, begin.end())
    body_end = end.start() if end else len(expanded)
    body = remove_metadata_commands(strip_frontmatter(expanded[begin.end() : body_end]))
    root_id = new_node(state, "document", root_title or "Document", None)

    scan_text = mask_block_environments(body)
    headings: list[tuple[int, int, int, str, str]] = []
    for match in HEADING_RE.finditer(scan_text):
        title, title_end = heading_title(body, match)
        command = match.group("command")
        headings.append(
            (match.start(), title_end, HEADING_LEVELS[command], command, title)
        )

    stack: list[tuple[int, str]] = [(-1, root_id)]
    cursor = 0
    skipping_references = False
    reference_level = 99
    for start, finish, level, command, title in headings:
        appendix_mode = bool(re.search(BS + r"appendix\b", body[:start]))
        if skipping_references:
            if level <= reference_level and not reference_heading(title):
                skipping_references = False
            else:
                cursor = finish
                continue
        parse_blocks(state, body[cursor:start], stack[-1][1])
        if reference_heading(title):
            skipping_references = True
            reference_level = level
            cursor = finish
            continue

        while len(stack) > 1 and stack[-1][0] >= level:
            stack.pop()
        if re.search(r"acknowledg(?:e)?ments?", title, re.I):
            kind = "acknowledgements"
        elif appendix_mode and level >= HEADING_LEVELS["section"]:
            kind = "appendix_section"
        else:
            kind = command
        section_id = new_node(state, kind, title, stack[-1][1])
        stack.append((level, section_id))
        cursor = finish

    if not skipping_references:
        parse_blocks(state, body[cursor:], stack[-1][1])
    return root_id


def iter_bibtex_entries(text: str):
    """Yield (type, key, raw entry); supports nested braces and quoted values."""
    cursor = 0
    entry_start_re = re.compile(r"@(?P<type>[A-Za-z]+)\s*(?P<open>[{(])")
    while True:
        match = entry_start_re.search(text, cursor)
        if not match:
            return
        opening = match.group("open")
        closing = "}" if opening == "{" else ")"
        stack = [closing]
        quoted = False
        escaped = False
        end = match.end()
        while end < len(text) and stack:
            char = text[end]
            if escaped:
                escaped = False
            elif char == chr(92):
                escaped = True
            elif char == '"' and len(stack) == 1:
                quoted = not quoted
            elif not quoted:
                if char == "{":
                    stack.append("}")
                elif char == "(":
                    stack.append(")")
                elif stack and char == stack[-1]:
                    stack.pop()
            end += 1
        if stack:
            cursor = match.end()
            continue
        raw = text[match.start() : end]
        inner = text[match.end() : end - 1].strip()
        comma = inner.find(",")
        if comma >= 0:
            key = inner[:comma].strip()
            entry_type = match.group("type").lower()
            if entry_type not in {"comment", "string", "preamble"} and key:
                yield entry_type, key, raw
        cursor = end


def resolve_bib_path(tex_file: Path, resource_name: str, version_dir: Path) -> Path | None:
    name = resource_name.strip().replace(chr(92), "/")
    candidate = tex_file.parent / name
    options = [candidate] if candidate.suffix.lower() == ".bib" else [candidate.with_suffix(".bib"), candidate]
    version_root = version_dir.resolve()
    for option in options:
        option = option.resolve()
        try:
            option.relative_to(version_root)
        except ValueError:
            continue
        if option.is_file():
            return option
    return None


def resolve_aux_path(tex_file: Path, resource_name: str, version_dir: Path) -> Path | None:
    candidate = (tex_file.parent / resource_name.strip().replace(chr(92), "/")).resolve()
    try:
        candidate.relative_to(version_dir.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def parse_bibitem_fields(reference: str) -> dict[str, str]:
    """Conservatively infer common fields from author-year BibTeX bibliography prose."""
    cleaned_reference = normalize_text(re.sub(BS + r"newblock\b", " ", reference))
    match = re.match(
        r"\s*(?P<author>.+?)\s*\((?P<year>(?:18|19|20|21)\d{2}[a-z]?)\)\.?\s*(?P<rest>.*)",
        reference,
        re.S,
    )
    if not match:
        return {"note": cleaned_reference} if cleaned_reference else {}

    # In many compact bibliography styles the year is at the end, after the
    # journal and page numbers. Do not mislabel the entire citation as author.
    if not match.group("rest").strip():
        return {"note": cleaned_reference} if cleaned_reference else {}

    fields = {
        "author": normalize_text(match.group("author")).strip(" .;"),
        "year": match.group("year"),
    }
    rest = match.group("rest").strip()
    journal_marker = re.search(
        r"\{\s*" + BS + r"(?:em|emph|textit)\s+([^{}]+)\}", rest
    )
    if journal_marker:
        title = normalize_text(rest[: journal_marker.start()]).strip(" .;:")
        journal = normalize_text(journal_marker.group(1)).strip(" .;:")
        if journal:
            fields["journal"] = journal
    else:
        parts = re.split(r"(?<=[.!?])\s+", rest, maxsplit=1)
        title = normalize_text(parts[0]).strip(" .;:") if parts else ""
    if title:
        fields["title"] = title
    fields["note"] = cleaned_reference
    return fields


def render_bibitem_entry(key: str, fields: dict[str, str]) -> str:
    """Render inferred fields as BibTeX and keep the complete source reference in note."""
    entry_type = "article" if fields.get("journal") else "misc"
    output_fields = [name for name in ("author", "title", "journal", "year", "note") if fields.get(name)]
    body = ",\n".join(f"  {name} = {{{fields[name]}}}" for name in output_fields)
    return f"@{entry_type}{{{key},\n{body}\n}}"


def extract_bibliography(
    version_id: str,
    arxiv_id: str,
    version: int,
    version_dir: Path,
    tex_files: list[Path],
    elements: list[dict],
) -> tuple[list[dict], list[dict], list[str], list[str], list[str]]:
    """Extract BibTeX and bibitem references and compare them with citation markers."""
    bib_records: list[dict] = []
    issues: list[str] = []
    bib_paths: dict[Path, None] = {}
    bibitem_paths: dict[Path, None] = {}
    for tex_file in tex_files:
        try:
            source = strip_comments(tex_file.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:
            issues.append(f"cannot read bibliography directives in {tex_file.name}: {exc}")
            continue
        for match in BIB_RESOURCE_RE.finditer(source):
            for name in match.group(1).split(","):
                bib_path = resolve_bib_path(tex_file, name, version_dir)
                if bib_path:
                    bib_paths[bib_path] = None
                else:
                    issues.append(f"bibliography source not found: {name.strip()} in {tex_file.name}")
        for match in BIB_OUTPUT_RE.finditer(source):
            name = match.group(1).strip()
            bbl_path = resolve_aux_path(tex_file, name, version_dir)
            if bbl_path:
                bibitem_paths[bbl_path] = None
            else:
                issues.append(f"bibliography output not found: {name} in {tex_file.name}")

    # Some source packages contain a .bib file but omit its directive; retain it as a fallback.
    if not bib_paths:
        for path in sorted(version_dir.rglob("*.bib")):
            bib_paths[path.resolve()] = None

    for path in bib_paths:
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            issues.append(f"cannot read bibliography file {path.name}: {exc}")
            continue
        for entry_type, key, raw in iter_bibtex_entries(content):
            bib_records.append({
                "version_id": version_id,
                "arxiv_id": arxiv_id,
                "version": version,
                "citation_key": key,
                "entry_type": entry_type,
                "source_kind": "bib_file",
                "source_file": str(path.relative_to(version_dir.resolve())),
                "raw_bibtex": raw.strip(),
                "bibtex_entry": raw.strip(),
            })

    for tex_file in [*tex_files, *bibitem_paths]:
        try:
            source = strip_comments(tex_file.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        env_matches = list(re.finditer(BS + r"begin\s*\{thebibliography\}(?:\s*\{[^{}]*\})?(.*?)" + BS + r"end\s*\{thebibliography\}", source, re.S))
        bodies = [match.group(1) for match in env_matches]
        if not bodies and tex_file.suffix.lower() == ".bbl":
            bodies = [source]
        for body in bodies:
            matches = list(BIBITEM_RE.finditer(body))
            for index, item in enumerate(matches):
                end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
                reference = body[item.end() : end]
                reference = re.sub(BS + r"newblock\b", " ", reference)
                key = item.group(1).strip()
                fields = parse_bibitem_fields(reference)
                generated = render_bibitem_entry(key, fields)
                bib_records.append({
                    "version_id": version_id,
                    "arxiv_id": arxiv_id,
                    "version": version,
                    "citation_key": key,
                    "entry_type": "article" if fields.get("journal") else "misc",
                    "source_kind": "bibitem",
                    "source_file": str(tex_file.relative_to(version_dir.resolve())),
                    "raw_bibtex": reference.strip(),
                    "bibtex_entry": generated,
                    "parsed_fields": {name: fields[name] for name in ("author", "title", "journal", "year") if fields.get(name)},
                    "field_parse_status": "partial_structured" if any(name in fields for name in ("author", "title", "year")) else "note_only",
                })

    citation_counts: Counter[str] = Counter()
    citation_elements: dict[str, list[str]] = defaultdict(list)
    for element in elements:
        for match in CITATION_MARKER_RE.finditer(element.get("content", "")):
            for key in re.split(r"[,;]", match.group(1)):
                key = key.strip()
                if key:
                    citation_counts[key] += 1
                    citation_elements[key].append(element["element_id"])
    entries_by_key: dict[str, list[dict]] = defaultdict(list)
    for record in bib_records:
        entries_by_key[record["citation_key"]].append(record)
    citation_records = []
    for key in sorted(citation_counts):
        sources = entries_by_key.get(key, [])
        citation_records.append({
            "version_id": version_id,
            "arxiv_id": arxiv_id,
            "version": version,
            "citation_key": key,
            "citation_count": citation_counts[key],
            "element_ids": citation_elements[key],
            "bibliography_match": bool(sources),
            "bibliography_sources": [record["source_file"] for record in sources],
        })
    for record in bib_records:
        record["cited"] = record["citation_key"] in citation_counts
        record["citation_count"] = citation_counts[record["citation_key"]]
    missing_keys = sorted(key for key in citation_counts if key not in entries_by_key)
    uncited_keys = sorted({record["citation_key"] for record in bib_records} - set(citation_counts))
    return bib_records, citation_records, missing_keys, uncited_keys, issues


def parse_version(row: dict[str, str], paper_root: Path) -> tuple[dict[str, Any], list[dict], list[dict], list[dict], list[dict]]:
    version_id = row["version_id"]
    arxiv_id = row["arxiv_id"]
    version = int(row["version"])
    version_dir = (paper_root / arxiv_id.replace(".", "-") / f"v{version}").resolve()
    root_file, reachable, issues = find_root(version_dir)
    status = "parsed"
    elements: list[dict] = []
    hierarchy: list[dict] = []
    bibtex_rows: list[dict] = []
    citation_rows: list[dict] = []
    missing_citation_keys: list[str] = []
    uncited_bibliography_keys: list[str] = []
    state = {
        "arxiv_id": arxiv_id,
        "version": version,
        "paper_key": arxiv_id.replace(".", "-"),
        "counter": 0,
        "elements": elements,
        "hierarchy": hierarchy,
        "issues": issues,
    }

    if row.get("source_status") in TERMINAL_EMPTY_SOURCE:
        status = "empty_no_tex"
    elif row.get("source_status") != "ok":
        status = "blocked_by_source_status"
    elif root_file is None:
        status = "no_document_root"
    else:
        expanded, included_files, expand_issues = expand_file(root_file, version_dir)
        expanded = expand_simple_macros(expanded)
        issues.extend(expand_issues)
        title_match = TITLE_RE.search(expanded)
        title = ""
        if title_match:
            group = read_braced(expanded, expanded.find("{", title_match.start(), title_match.end()))
            if group:
                title = normalize_text(group[0])
        try:
            parse_document(state, expanded, title)
        except Exception as exc:
            status = "parse_error"
            issues.append(f"{type(exc).__name__}: {exc}")
        reachable = included_files or reachable

    if root_file is not None and row.get("source_status") == "ok":
        bibtex_rows, citation_rows, missing_citation_keys, uncited_bibliography_keys, bib_issues = extract_bibliography(
            version_id, arxiv_id, version, version_dir, reachable, elements
        )
        issues.extend(bib_issues)

    result = {
        "version_id": version_id,
        "arxiv_id": arxiv_id,
        "version": version,
        "status": status,
        "root_tex": str(root_file.relative_to(version_dir)) if root_file else "",
        "compilation_files": [str(path.relative_to(version_dir.resolve())) for path in reachable],
        "element_count": len(elements),
        "hierarchy_edge_count": len(hierarchy),
        "bibliography_entry_count": len(bibtex_rows),
        "citation_key_count": len(citation_rows),
        "matched_citation_key_count": sum(row["bibliography_match"] for row in citation_rows),
        "missing_citation_keys": missing_citation_keys,
        "uncited_bibliography_key_count": len(uncited_bibliography_keys),
        "structured_bibitem_count": sum(
            record.get("source_kind") == "bibitem" and record.get("field_parse_status") == "partial_structured"
            for record in bibtex_rows
        ),
        "issues": issues,
    }
    return result, elements, hierarchy, bibtex_rows, citation_rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=Path("data/arxiv/m1_manifest.csv"))
    parser.add_argument("--paper-root", type=Path, default=Path("data/arxiv/papers"))
    parser.add_argument("--out", type=Path, default=Path("data/arxiv/parser_pilot"))
    parser.add_argument("--samples", action="store_true", help="Parse the checked-in pilot samples")
    parser.add_argument("--sample-ids", help="Comma-separated version IDs")
    parser.add_argument("--all", action="store_true", help="Parse every manifest version")
    parser.add_argument("--force", action="store_true", help="Replace existing pilot outputs")
    args = parser.parse_args()

    if not (args.samples or args.sample_ids or args.all):
        parser.error("choose --samples, --sample-ids, or --all")
    if sum(bool(x) for x in (args.samples, args.sample_ids, args.all)) != 1:
        parser.error("choose exactly one of --samples, --sample-ids, or --all")
    output_files = [args.out / name for name in ("parse_status.jsonl", "elements.jsonl", "hierarchy.jsonl", "bibtex.jsonl", "citations.jsonl")]
    existing = [str(path) for path in output_files if path.exists()]
    if existing and not args.force:
        parser.error("output exists; use another --out directory or pass --force")

    with args.manifest.open(encoding="utf-8", newline="") as stream:
        manifest = list(csv.DictReader(stream))
    available = {row["version_id"]: row for row in manifest}
    if args.samples:
        selected_ids = DEFAULT_SAMPLES
    elif args.sample_ids:
        selected_ids = [item.strip() for item in args.sample_ids.split(",") if item.strip()]
    else:
        selected_ids = [row["version_id"] for row in manifest]

    missing = sorted(set(selected_ids) - set(available))
    if missing:
        raise SystemExit(f"Version IDs missing from manifest: {missing}")

    args.out.mkdir(parents=True, exist_ok=True)
    total = 0
    with (
        (args.out / "parse_status.jsonl").open("w", encoding="utf-8") as status_file,
        (args.out / "elements.jsonl").open("w", encoding="utf-8") as elements_file,
        (args.out / "hierarchy.jsonl").open("w", encoding="utf-8") as hierarchy_file,
        (args.out / "bibtex.jsonl").open("w", encoding="utf-8") as bibtex_file,
        (args.out / "citations.jsonl").open("w", encoding="utf-8") as citations_file,
    ):
        for version_id in selected_ids:
            result, elements, hierarchy, bibtex_rows, citation_rows = parse_version(available[version_id], args.paper_root)
            status_file.write(json.dumps(result, ensure_ascii=False) + "\n")
            for row in elements:
                elements_file.write(json.dumps(row, ensure_ascii=False) + "\n")
            for row in hierarchy:
                hierarchy_file.write(json.dumps(row, ensure_ascii=False) + "\n")
            for row in bibtex_rows:
                bibtex_file.write(json.dumps(row, ensure_ascii=False) + "\n")
            for row in citation_rows:
                citations_file.write(json.dumps(row, ensure_ascii=False) + "\n")
            total += 1
            print(
                f"{version_id}: {result['status']}; root={result['root_tex'] or '-'}; "
                f"files={len(result['compilation_files'])}; elements={result['element_count']}; "
                f"edges={result['hierarchy_edge_count']}; bib={result['bibliography_entry_count']}; "
                f"citations={result['matched_citation_key_count']}/{result['citation_key_count']} matched; "
                f"issues={len(result['issues'])}"
            )
    print(f"Processed {total} version(s). Pilot outputs: {args.out}")
    print("Cross-version deduplication and bibliography merging are not implemented yet.")


if __name__ == "__main__":
    main()
