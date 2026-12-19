from __future__ import annotations

import errno
import os
import random
import struct
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Optional, Set

import pytest

from zincback import chain as chainmod
from zincback import fileio
from zincback.cli import main


def pytest_configure(config):
    # --basetemp=.tmp/pytest needs the parent folder; pytest only creates the last level.
    basetemp = config.option.basetemp
    if basetemp:
        Path(basetemp).parent.mkdir(parents=True, exist_ok=True)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """Every run gets its own second, so chain, zip and log names never collide."""
    state = {"t": datetime(2026, 1, 1, 12, 0, 0)}

    def fake_now():
        state["t"] += timedelta(seconds=1)
        return state["t"]

    monkeypatch.setattr(chainmod, "now", fake_now)
    return state


class _FailingFile:
    def __init__(self, path: str):
        self.path = path

    def read(self, *args):
        raise OSError(errno.EIO, "Input/output error (injected)", self.path)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Faults:
    """Inject read errors into ``fileio.open_for_read`` for chosen files."""

    def __init__(self, real_open):
        self._real_open = real_open
        self.rules: Dict[str, Optional[Set[int]]] = {}
        self.counts: Dict[str, int] = {}

    @staticmethod
    def _key(path) -> str:
        return os.path.normcase(os.path.abspath(str(path)))

    def fail(self, path, calls: Optional[Set[int]] = None) -> None:
        """Make reads of ``path`` fail: always, or only on the given 1-based open calls."""
        self.rules[self._key(path)] = calls
        self.counts[self._key(path)] = 0

    def clear(self) -> None:
        self.rules.clear()
        self.counts.clear()

    def open(self, path):
        key = self._key(path)
        if key in self.rules:
            self.counts[key] += 1
            calls = self.rules[key]
            if calls is None or self.counts[key] in calls:
                return _FailingFile(str(path))
        return self._real_open(path)


@pytest.fixture
def faults(monkeypatch):
    f = Faults(fileio.open_for_read)
    monkeypatch.setattr(fileio, "open_for_read", f.open)
    return f


def make_files(root: Path, files: Dict[str, bytes]) -> None:
    for rel, data in files.items():
        p = root.joinpath(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def tree(root: Path) -> Dict[str, bytes]:
    """Relative path (with /) -> content of every file below root."""
    out = {}
    for dirpath, _, filenames in os.walk(str(root)):
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, str(root)).replace(os.sep, "/")
            out[rel] = Path(full).read_bytes()
    return out


def random_bytes(n: int, seed: int = 1) -> bytes:
    rnd = random.Random(seed)
    return bytes(rnd.getrandbits(8) for _ in range(n))


def chains(target: Path):
    return sorted(p for p in target.iterdir() if p.name.startswith("chain_"))


def zips(chain_dir: Path):
    return sorted(p for p in chain_dir.iterdir() if p.name.endswith(".zip"))


def zip_names(zip_path: Path):
    with zipfile.ZipFile(str(zip_path)) as zf:
        return sorted(zf.namelist())


def corrupt_entry(zip_path: Path, name: str) -> None:
    """Flip bytes in the middle of an entry's compressed data."""
    with zipfile.ZipFile(str(zip_path)) as zf:
        info = zf.getinfo(name)
    with open(str(zip_path), "r+b") as f:
        f.seek(info.header_offset)
        header = f.read(30)
        n, m = struct.unpack("<HH", header[26:30])
        start = info.header_offset + 30 + n + m
        f.seek(start + info.compress_size // 2)
        chunk = f.read(8)
        f.seek(start + info.compress_size // 2)
        f.write(bytes(b ^ 0xFF for b in chunk))


def logs(log_dir: Path):
    return sorted(p.name for p in log_dir.iterdir()) if log_dir.is_dir() else []


def tmp_leftovers(root: Path):
    return [p for p in root.rglob("*") if p.name.endswith(".zincback-tmp")]


@pytest.fixture
def run():
    def _run(*args) -> int:
        return main([str(a) for a in args])

    return _run


@pytest.fixture
def src(tmp_path) -> Path:
    """A small source folder named 'photos' with nested folders."""
    root = tmp_path / "photos"
    make_files(
        root,
        {
            "a.txt": b"alpha\n",
            "sub/b.txt": b"bravo\n" * 100,
            "sub/deeper/c.bin": random_bytes(3000, seed=3),
        },
    )
    return root


@pytest.fixture
def target(tmp_path) -> Path:
    return tmp_path / "backup"
