"""Create private output files for local command results."""

import os


def output(path, data):
    # Do not overwrite an existing artifact or follow a destination symlink.
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
        "w",
        encoding="utf-8",
    ) as stream:
        stream.write(data)
