"""Keep inspection on bounded private copies, with trusted tools outside every input."""

import os
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

from .model import require

_FILE_LIMIT = 4 * 1024 * 1024
_TOTAL_LIMIT = 32 * 1024 * 1024


@dataclass(frozen=True)
class Inputs:
    apps: tuple[Path, ...]
    source: Path | None
    shifter: Path
    ruby: Path | None


def _snapshot(root, dest, tools, *, source=False):
    """Copy regular files without following links or opening devices and pipes."""
    remaining = _TOTAL_LIMIT
    entries = 0
    identities = [tool.stat() for tool in tools]

    def visit(fd, directory, depth):
        nonlocal remaining, entries
        require(depth <= (16 if source else 5), "input tree too deep")
        directory.mkdir()
        with os.scandir(fd) as children:
            for child in children:
                entries += 1
                require(entries <= (4096 if source else 128), "too many input files")
                info = child.stat(follow_symlinks=False)
                folder = stat.S_ISDIR(info.st_mode)
                require(
                    folder or stat.S_ISREG(info.st_mode),
                    "expected regular files and directories",
                )
                require(
                    not any(os.path.samestat(info, ident) for ident in identities),
                    "tool inside application",
                )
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
                        require(len(data) <= limit, "input too large")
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


def _application(root, tools):
    root = Path(root)
    require(
        not root.is_symlink() and root.is_dir(), "expected an application directory"
    )
    root = root.resolve(strict=True)
    require(
        not any(tool.is_relative_to(root) for tool in tools),
        "expected a trusted executable outside the application",
    )
    require(
        not Path(gettempdir()).resolve().is_relative_to(root),
        "temporary directory inside application",
    )
    return root


def _tool(path):
    path = Path(path)
    require(path.is_absolute(), "expected an absolute executable path")
    path = path.resolve(strict=True)
    require(path.is_file() and os.access(path, os.X_OK), "expected an executable")
    return path


@contextmanager
def snapshots(roots, executable, *, source=None, ruby=None):
    """Reject links to either tool in every input before starting a subprocess."""
    shifter = _tool(executable)
    tools = [shifter]
    if ruby is not None:
        require(source is not None, "Ruby is only used with a source directory")
        ruby = _tool(ruby)
        tools.append(ruby)
    roots = [_application(root, tools) for root in roots]
    if source is not None:
        source = _application(source, tools)
        require(
            len(roots) == 1
            and not roots[0].is_relative_to(source)
            and not source.is_relative_to(roots[0]),
            "expected separate source and output trees",
        )
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        apps = []
        for index, root in enumerate(roots):
            app = directory / f"app{index}"
            _snapshot(root, app, tools)
            apps.append(app)
        original = None
        if source is not None:
            original = directory / "source"
            _snapshot(source, original, tools, source=True)
        yield Inputs(tuple(apps), original, shifter, ruby)
