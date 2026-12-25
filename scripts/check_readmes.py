"""Check the English/Japanese README pairs in the current checkout."""

import argparse
import re
import subprocess
from pathlib import Path

# Keep runnable examples in sync while allowing localized Mermaid labels.
EXAMPLES = re.compile(r"^```(?:sh|python|json)\n.*?^```$", re.MULTILINE | re.DOTALL)


def changed_files(base):
    if not base or base == "0" * 40:
        # A local content check or the first push of the default branch.
        return set()
    paths = subprocess.check_output(
        ["git", "diff", "--name-only", "--no-renames", "-z", base, "--"]
    )
    return set(paths.split(b"\0"))


def check_pair(folder, changed):
    english = folder / "README.md"
    japanese = folder / "README.ja.md"
    paths = (english, japanese)
    modified = [path for path in paths if bytes(path) in changed]
    if len(modified) == 1:
        yield f"Update {english} and {japanese} together. Only {modified[0]} changed."

    texts = []
    for path, other in (paths, paths[::-1]):
        if not path.is_file() or path.is_symlink():
            yield f"Expected a regular file at {path}."
            continue
        text = path.read_text(encoding="utf-8")
        if f"]({other.name})" not in text:
            yield f"Add a language link from {path} to {other.name}."
        texts.append(text)
    if len(texts) == 2 and EXAMPLES.findall(texts[0]) != EXAMPLES.findall(texts[1]):
        yield f"Keep shell, Python and JSON examples identical in {english} and {japanese}."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base", help="also check paired edits against this Git revision"
    )
    changed = changed_files(parser.parse_args().base)
    errors = [
        error
        for folder in (Path("."), Path("demo"))
        for error in check_pair(folder, changed)
    ]
    for error in errors:
        print(error)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
