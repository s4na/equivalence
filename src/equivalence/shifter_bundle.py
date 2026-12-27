"""Verify a private snapshot of a generated application with an explicit local CLI."""

import hashlib
import os
import stat
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

from .model import require
from .observation_json import observation_key, read_json

_FILE_LIMIT = 4 * 1024 * 1024
_TOTAL_LIMIT = 32 * 1024 * 1024
_TARGETS = {
    "to-go": ("main.go", "//", "to-rails"),
    "to-rails": ("config/environment.rb", "#", "to-go"),
}


def _snapshot(root, dest, tool):
    """Copy regular files without following links or opening devices and pipes."""
    remaining = _TOTAL_LIMIT
    entries = 0
    identity = tool.stat()

    def visit(fd, directory, depth):
        nonlocal remaining, entries
        require(depth <= 5, "generated tree too deep")
        directory.mkdir()
        with os.scandir(fd) as children:
            for child in children:
                entries += 1
                require(entries <= 128, "too many generated files")
                info = child.stat(follow_symlinks=False)
                folder = stat.S_ISDIR(info.st_mode)
                require(
                    folder or stat.S_ISREG(info.st_mode),
                    "expected regular files and directories",
                )
                require(not os.path.samestat(info, identity), "tool inside application")
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                f = os.open(child.name, flags, dir_fd=fd)
                try:
                    require(os.path.samestat(info, os.fstat(f)), "source changed")
                    path = directory / child.name
                    if folder:
                        visit(f, path, depth + 1)
                    else:
                        limit = min(_FILE_LIMIT, remaining)
                        with os.fdopen(f, "rb", closefd=False) as stream:
                            data = stream.read(limit + 1)
                        require(len(data) <= limit, "generated bundle too large")
                        remaining -= len(data)
                        with path.open("xb") as output:
                            output.write(data)
                finally:
                    os.close(f)

    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        visit(fd, dest, 0)
    finally:
        os.close(fd)


def _manifest(directory):
    require(
        not (directory / "shifter-project.json").exists(),
        "editable projects have no reversible application evidence",
    )
    path = directory / "shifter.json"
    require(path.is_file(), "missing Shifter application manifest")
    raw = path.read_bytes()
    doc = read_json(raw)
    require(
        isinstance(doc, dict)
        and doc.get("format") == "shifter-app-v1"
        and doc.get("target") in tuple(_TARGETS)
        and doc.get("origin") in ("go", "rails"),
        "unsupported Shifter application",
    )
    entry, prefix, direction = _TARGETS[doc["target"]]
    seal = f"{prefix} shifter.json SHA-256: {hashlib.sha256(raw).hexdigest()}\n"
    require((directory / entry).read_bytes().endswith(seal.encode()), "stale manifest")
    return doc, direction


def _verify(tool, directory, direction, document):
    # A reverse inspection with no destination asks Shifter to regenerate and
    # compare every file. A manifest digest alone cannot detect edited handlers.
    result = subprocess.run(
        [tool, "app", direction, directory],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        cwd=directory.parent,
        env={"PATH": os.defpath, "TMPDIR": str(directory.parent)},
        timeout=30,
        check=False,
    )
    require(result.returncode == 0, "Shifter could not verify generated files")
    expected = {k: v for k, v in document.items() if k not in ("target", "format")}
    require(
        observation_key(read_json(result.stdout)) == observation_key(expected),
        "Shifter returned a different application plan",
    )


def _application(root, tool):
    root = Path(root)
    require(
        not root.is_symlink() and root.is_dir(), "expected an application directory"
    )
    root = root.resolve(strict=True)
    require(
        not tool.is_relative_to(root),
        "expected a trusted executable outside the application",
    )
    require(
        not Path(gettempdir()).resolve().is_relative_to(root),
        "temporary directory inside application",
    )
    return root


@contextmanager
def verified_bundles(roots, executable):
    """Reject links to the tool in either input before running any inspection."""
    tool = Path(executable)
    require(tool.is_absolute(), "expected an absolute Shifter executable path")
    tool = tool.resolve(strict=True)
    require(
        tool.is_file() and os.access(tool, os.X_OK), "expected a Shifter executable"
    )
    roots = [_application(root, tool) for root in roots]
    with TemporaryDirectory() as temporary:
        snapshots = []
        for index, root in enumerate(roots):
            directory = Path(temporary) / f"app{index}"
            _snapshot(root, directory, tool)
            snapshots.append((directory, *_manifest(directory)))
        for directory, document, direction in snapshots:
            _verify(tool, directory, direction, document)
        yield [(directory, document) for directory, document, _ in snapshots]
