"""Check paired guides, runnable examples and local documentation links."""

import argparse
import html
import os
import re
import subprocess
import unicodedata
from functools import cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

INDEXES = {Path(name) / "README.md" for name in (".", "docs", "demo")}
FENCE = re.compile(
    r"^ {0,3}(`{3,}|~{3,})[ \t]*([^\n]*)\n.*?(?:^ {0,3}\1[`~]*[ \t]*$|\Z)",
    re.MULTILINE | re.DOTALL,
)
LINK = re.compile(
    r"(?<!\\)\[([^\]]*)\]\(\s*(<[^>\n]+>|(?:\\.|[^\s()\\]|\([^()\s]*\))+)"
    r"""(?:\s+(?:"[^"]*"|'[^']*'|\([^)]*\)))?\s*\)"""
)


def changed_files(base):
    if not base or base == "0" * 40:
        return set()
    paths = subprocess.check_output(
        ["git", "diff", "--name-only", "--no-renames", "-z", base, "--"]
    )
    return {Path(os.fsdecode(p)) for p in paths.split(b"\0") if p}


def pair(path):
    stem = path.stem.removesuffix(".ja")
    return path.with_name(stem + ".md"), path.with_name(stem + ".ja.md")


@cache
def document(path):
    examples = []

    def extract(match):
        if match[2].strip() in {"sh", "bash", "shell", "python", "json"}:
            examples.append(match[0])
        return ""

    prose = FENCE.sub(extract, path.read_text(encoding="utf-8"))
    return prose, examples


@cache
def anchors(path):
    """GitHub-style IDs for ATX headings, including Japanese and duplicates."""
    prose, _ = document(path)
    seen = set()
    for title in re.findall(r"^ {0,3}#{1,6}[ \t]+(.+)$", prose, re.MULTILINE):
        title = html.unescape(LINK.sub(r"\1", title)).strip().lower()
        title = re.sub(r"\s+#+$", "", title)
        stem = "".join(
            "-" if char == " " else char
            for char in title
            if char in " -_" or unicodedata.category(char)[0] in "LMN"
        )
        name = stem
        index = 0
        while name in seen:
            index += 1
            name = f"{stem}-{index}"
        seen.add(name)
    return seen


def check_links(path, prose, other=None, guides=None):
    # Ignore links shown as examples inside inline code.
    prose = re.sub(r"(`+)[^\n]*?\1", "", prose)
    linked = set()
    for _, raw in LINK.findall(prose):
        url = re.sub(r"\\([()\\])", r"\1", html.unescape(raw.strip("<>")))
        if re.match(r"[a-zA-Z][\w+.-]*:|//", url):
            continue
        parts = urlsplit(url)
        name = unquote(parts.path)
        target = path.parent / name if name else path
        if name.startswith("/"):
            target = Path(name.lstrip("/"))
        target = target.resolve()
        if not target.is_relative_to(Path.cwd()) or not target.exists():
            yield f"{path}: missing target {raw}"
            continue
        linked.add(target)
        if (
            parts.fragment
            and target.suffix == ".md"
            and target.is_file()
            and unquote(parts.fragment) not in anchors(target)
        ):
            yield f"{path}: missing heading {raw}"
    if guides is not None:
        locale = int(path.name.endswith(".ja.md"))
        index = pair(Path("docs/README.md"))[locale]
        if path == index:
            for guide in sorted(guides - INDEXES):
                entry = pair(guide)[locale]
                if entry.resolve() not in linked:
                    yield f"{path}: add a link to {entry}."
        elif path.parent == Path(".") and index.resolve() not in linked:
            yield f"{path}: add a link to {index}."
    if other and other.resolve() not in linked:
        yield f"Add a language link from {path} to {other.name}."


def check(changed):
    # Diff entries also include removed files, absent from the current tree.
    for path in sorted(changed):
        if path.suffix != ".md":
            continue
        english, japanese = pair(path)
        if english not in INDEXES and not path.is_relative_to("docs"):
            continue
        if not {english, japanese} <= changed:
            yield f"Update {english} and {japanese} together. Only {path} changed."

    guides = INDEXES | {pair(p)[0] for p in Path("docs").rglob("*.md")}
    for english in sorted(guides):
        japanese = pair(english)[1]
        examples = []
        for path, other in ((english, japanese), (japanese, english)):
            if not path.is_file() or path.is_symlink():
                yield f"Expected a regular file at {path}."
                continue
            prose, blocks = document(path.resolve())
            examples.append(blocks)
            yield from check_links(path, prose, other, guides)
        if len(examples) == 2 and examples[0] != examples[1]:
            yield f"Keep shell, Python and JSON examples identical in {english} and {japanese}."

    for path in (Path("PLAN.md"), Path("AGENTS.md")):
        if not path.is_file() or path.is_symlink():
            yield f"Expected a regular file at {path}."
        else:
            yield from check_links(path, document(path.resolve())[0])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base", help="also check paired edits against this Git revision"
    )
    errors = list(check(changed_files(parser.parse_args().base)))
    for error in errors:
        print(error)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
