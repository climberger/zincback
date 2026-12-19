"""Access to source files.

Every read of a source file goes through ``open_for_read`` and every move into
the quarantine starts with ``rename``, so that tests can inject read errors
(bad sectors) and cross-volume moves without touching real hardware.
"""

from __future__ import annotations

import os
import zlib
from pathlib import Path
from typing import BinaryIO, Callable, List, Optional, Tuple

CHUNK_SIZE = 1024 * 1024


def open_for_read(path: str) -> BinaryIO:
    return open(path, "rb")


def rename(src: str, dst: str) -> None:
    os.rename(src, dst)


def read_all(path: str) -> bytes:
    with open_for_read(path) as f:
        return f.read()


def crc_of(path: str) -> Tuple[int, int]:
    """Read a file completely; return (size, crc32). Raises OSError if unreadable."""
    size = 0
    crc = 0
    with open_for_read(path) as f:
        while True:
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                break
            size += len(chunk)
            crc = zlib.crc32(chunk, crc)
    return size, crc


def is_inside(child: Path, parent: Path) -> bool:
    """True if ``child`` is ``parent`` or lies below it (after resolving both)."""
    try:
        c = child.resolve()
        p = parent.resolve()
    except OSError:
        return False
    return c == p or p in c.parents


def walk_source(
    source: Path,
    base: str,
    on_dir_error: Optional[Callable[[str, OSError], None]] = None,
) -> List[Tuple[str, str]]:
    """List all files below ``source`` as sorted (archive name, file system path).

    The archive name is ``<base>/<relative path with />``, the same form the
    zips use, so it can be compared directly with zip entry names. Directory
    symlinks are not followed.
    """
    out: List[Tuple[str, str]] = []
    src = str(source)

    def onerror(err: OSError) -> None:
        if on_dir_error is None:
            return
        path = err.filename if isinstance(err.filename, str) else src
        rel = os.path.relpath(path, src)
        arc = base if rel == "." else base + "/" + rel.replace(os.sep, "/")
        on_dir_error(arc + "/", err)

    for dirpath, dirnames, filenames in os.walk(src, onerror=onerror, followlinks=False):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, src)
        prefix = base + "/" if rel_dir == "." else base + "/" + rel_dir.replace(os.sep, "/") + "/"
        for name in filenames:
            out.append((prefix + name, os.path.join(dirpath, name)))
    out.sort()
    return out
