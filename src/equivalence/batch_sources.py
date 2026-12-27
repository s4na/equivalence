"""Walk batch sources and enforce shared parse limits for both languages."""

import os
from pathlib import Path

from .inventory import _SKIP
from .model import require


def parse_sources(ctx, paths, parser):
    # Keep the trees alive as long as their node IDs key the source map.
    for path in paths:
        relative = path.relative_to(ctx.root)
        if path.is_symlink() or not path.is_file():
            ctx.gap(f"non-regular file skipped: {relative}")
            continue
        with path.open("rb") as stream:
            data = stream.read(4 * 1024 * 1024 + 1)
        ctx.bytes_read += len(data)
        require(
            len(ctx.trees) < 4096 and ctx.bytes_read <= 64 * 1024 * 1024,
            "batch source budget exceeded",
        )
        if len(data) > 4 * 1024 * 1024:
            ctx.gap(f"oversized source: {relative}")
            continue
        try:
            data.decode("utf8")
        except UnicodeDecodeError:
            ctx.gap(f"unsupported encoding: {relative}")
            continue
        tree = parser.parse(data)
        if tree.root_node.has_error:
            ctx.gap(f"source syntax error: {relative}")
            continue
        ctx.files[tree.root_node.id] = str(relative)
        ctx.trees[relative] = tree
        yield tree.root_node


def source_files(ctx, folder, suffix):
    top = ctx.root / folder
    if top.parent.is_symlink() or top.is_symlink():
        ctx.gap(f"symlink skipped: {folder}")
        return
    if not top.is_dir():
        return

    def unreadable(_):
        ctx.gap(f"unreadable directory in {folder}")

    for base, dirs, files in os.walk(top, onerror=unreadable):
        if suffix == ".go":
            dirs[:] = [
                name for name in dirs if name not in _SKIP and not name.startswith(".")
            ]
            files = [
                name
                for name in files
                if not name.startswith(".") and not name.endswith("_test.go")
            ]
        dirs.sort()
        for name in dirs:
            if (Path(base) / name).is_symlink():
                ctx.gap(
                    "symlink skipped: " + str((Path(base) / name).relative_to(ctx.root))
                )
        for name in sorted(files):
            if name.endswith(suffix):
                yield Path(base) / name
