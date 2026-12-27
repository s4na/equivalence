"""Read the working tree and committed blobs as data, without checking out BASE."""

import os
import subprocess
from pathlib import Path

ROOT = Path("src/equivalence")


def working_tree() -> dict[Path, str]:
    def files(folder):
        for path in folder.iterdir():
            if path.is_symlink():
                raise ValueError(f"Unexpected symlink at {path}")
            if path.is_dir():
                yield from files(path)
            elif path.suffix == ".py":
                if not path.is_file():
                    raise ValueError(f"Expected a regular file at {path}")
                yield path

    if ROOT.parent.is_symlink() or ROOT.is_symlink():
        raise ValueError(f"Expected a real directory at {ROOT}")
    return {path: path.read_text(encoding="utf-8-sig") for path in files(ROOT)}


def committed(base: str) -> dict[Path, str]:
    def git(*args):
        return subprocess.check_output(["git", *args])

    tree = git("rev-parse", "--verify", "--end-of-options", base + "^{tree}").strip()
    entries = git("ls-tree", "-rz", tree, "--", ROOT)
    sources = {}
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        metadata, name = entry.split(b"\t", 1)
        mode, kind, oid = metadata.split()
        path = Path(os.fsdecode(name))
        if kind != b"blob" or mode == b"120000":
            raise ValueError(f"Expected a regular file at {path} in BASE")
        if path.suffix == ".py":
            sources[path] = git("cat-file", "blob", oid).decode("utf-8-sig")
    return sources
