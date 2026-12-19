"""Chains: naming, finding, validating and reading their entries.

A chain is a folder ``chain_<timestamp>`` holding ``<base>_<seq>_<timestamp>.zip``
files with contiguous sequence numbers starting at 000. The zips themselves are
the only state: there is no manifest, the entry names in their central
directories say what is backed up.
"""

from __future__ import annotations

import re
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from .errors import ZincbackError

TS_FORMAT = "%Y-%m-%d_%H-%M-%S"
_TS = r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}"
CHAIN_RE = re.compile(r"^chain_(?P<ts>" + _TS + r")$")
ZIP_RE = re.compile(r"^(?P<base>.+)_(?P<seq>\d{3,})_(?P<ts>" + _TS + r")\.zip$")
PARTIAL_SUFFIX = ".partial"

# Everything that reading a damaged or unusual zip entry can raise.
ZIP_READ_ERRORS = (
    zipfile.BadZipFile,
    zlib.error,
    EOFError,
    OSError,
    ValueError,
    RuntimeError,
    NotImplementedError,
)


def now() -> datetime:
    return datetime.now().replace(microsecond=0)


def format_ts(dt: datetime) -> str:
    return dt.strftime(TS_FORMAT)


def zip_name(base: str, seq: int, ts: str) -> str:
    return "%s_%03d_%s.zip" % (base, seq, ts)


def chain_dir_name(ts: str) -> str:
    return "chain_" + ts


@dataclass
class ChainZip:
    path: Path
    base: str
    seq: int
    ts: str

    @property
    def name(self) -> str:
        return self.path.name


@dataclass
class Entry:
    """A file entry of a chain: normalised name, the zip it is in, its ZipInfo."""

    name: str
    zip: ChainZip
    info: zipfile.ZipInfo

    @property
    def size(self) -> int:
        return self.info.file_size

    @property
    def crc(self) -> int:
        return self.info.CRC


@dataclass
class Chain:
    path: Path
    base: str
    zips: List[ChainZip]
    warnings: List[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def last_zip(self) -> ChainZip:
        return self.zips[-1]

    @property
    def next_seq(self) -> int:
        return len(self.zips)


def list_chains(target: Path) -> List[Path]:
    """All chain folders in ``target``, oldest first (the timestamp sorts chronologically)."""
    if not target.is_dir():
        return []
    return sorted(p for p in target.iterdir() if p.is_dir() and CHAIN_RE.match(p.name))


def select_chain(target: Path, name: Optional[str] = None) -> Path:
    """The chain named by ``name`` (``chain_<ts>`` or ``<ts>``), else the current one."""
    if not target.is_dir():
        raise ZincbackError("target %s does not exist" % target)
    if name:
        folder = Path(name).name
        if not folder.startswith("chain_"):
            folder = chain_dir_name(folder)
        path = target / folder
        if not CHAIN_RE.match(folder) or not path.is_dir():
            raise ZincbackError("chain %s not found in %s" % (name, target))
        return path
    chains = list_chains(target)
    if not chains:
        raise ZincbackError("no chain found in %s" % target)
    return chains[-1]


def load_chain(chain_dir: Path, expected_base: Optional[str] = None) -> Chain:
    """Read the zip names of a chain folder and validate them.

    Checks that every zip follows the name pattern, that all zips share one
    base (equal to ``expected_base`` if given) and that the sequence numbers
    are exactly 0..n. Other files are ignored; leftover ``.zip.partial`` files
    from an interrupted run only produce a warning.
    """
    zips: List[ChainZip] = []
    warnings: List[str] = []
    for entry in sorted(chain_dir.iterdir()):
        if not entry.is_file():
            continue
        name = entry.name
        if name.endswith(".zip" + PARTIAL_SUFFIX):
            warnings.append(
                "leftover %s in %s (from an interrupted run, not part of the chain)"
                % (name, chain_dir.name)
            )
            continue
        if not name.lower().endswith(".zip"):
            continue
        m = ZIP_RE.match(name)
        if not m:
            raise ZincbackError(
                "invalid chain %s: %s does not match <base>_<seq>_<timestamp>.zip"
                % (chain_dir.name, name)
            )
        zips.append(ChainZip(entry, m.group("base"), int(m.group("seq")), m.group("ts")))

    if not zips:
        raise ZincbackError("invalid chain %s: it contains no zip" % chain_dir.name)

    if expected_base is not None:
        for z in zips:
            if z.base != expected_base:
                raise ZincbackError(
                    "chain %s belongs to %s, not to %s (%s)"
                    % (chain_dir.name, z.base, expected_base, z.name)
                )
        base = expected_base
    else:
        bases = sorted({z.base for z in zips})
        if len(bases) > 1:
            raise ZincbackError(
                "invalid chain %s: zips of different folders (%s)"
                % (chain_dir.name, ", ".join(bases))
            )
        base = bases[0]

    zips.sort(key=lambda z: (z.seq, z.name))
    for expected, z in enumerate(zips):
        if z.seq != expected:
            if z.seq < expected:
                raise ZincbackError(
                    "invalid chain %s: duplicate sequence number %03d (%s)"
                    % (chain_dir.name, z.seq, z.name)
                )
            raise ZincbackError(
                "invalid chain %s: sequence number %03d is missing (next zip is %s)"
                % (chain_dir.name, expected, z.name)
            )
    return Chain(chain_dir, base, zips, warnings)


def iter_file_entries(z: ChainZip):
    """Yield (normalised name, ZipInfo) for every file entry of one zip.

    Backslashes are normalised to ``/`` and directory entries (as written by
    e.g. Windows Explorer) are skipped.
    """
    try:
        zf = zipfile.ZipFile(str(z.path))
    except ZIP_READ_ERRORS as e:
        raise ZincbackError("cannot read %s: %s" % (z.path, e))
    with zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if name.endswith("/"):
                continue
            yield name, info


def load_entries(chain: Chain) -> Dict[str, Entry]:
    """All file entries under ``<base>/`` of the chain; a later zip wins over an earlier one.

    Raises if the chain has file entries but none under ``<base>/``: comparing
    such a chain with the source would declare every file new.
    """
    entries: Dict[str, Entry] = {}
    prefix = chain.base + "/"
    outside = 0
    for z in chain.zips:
        for name, info in iter_file_entries(z):
            if not name.startswith(prefix):
                outside += 1
                continue
            entries[name] = Entry(name, z, info)
    if outside and not entries:
        raise ZincbackError(
            "invalid chain %s: its zips have %d file entries, but none under %s"
            % (chain.name, outside, prefix)
        )
    if outside:
        chain.warnings.append(
            "%d entries of chain %s are not under %s and are ignored" % (outside, chain.name, prefix)
        )
    return entries
