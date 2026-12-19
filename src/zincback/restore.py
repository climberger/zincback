"""The ``restore`` command: extract a chain, zip by zip, into an empty folder."""

from __future__ import annotations

import os
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Set

from . import chain as chainmod
from .errors import ZincbackError
from .runlog import Progress, RunLog


@dataclass
class RestoreProblem:
    path: str
    zip_name: str
    error: str


@dataclass
class RestoreResult:
    chain_name: str
    base: str
    into: Path
    zip_count: int = 0
    files: Set[str] = field(default_factory=set)
    problems: List[RestoreProblem] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        return 3 if self.problems else 0


def entry_mtime(info: zipfile.ZipInfo) -> float:
    # Zip timestamps carry no time zone; they are local time by convention.
    return time.mktime(tuple(info.date_time) + (0, 0, -1))


def set_mtime(path: str, info: zipfile.ZipInfo) -> None:
    """Best effort: a timestamp that cannot be set is not an error."""
    try:
        t = entry_mtime(info)
        os.utime(path, (t, t))
    except (OSError, ValueError, OverflowError):
        pass


def _expected_path(into: str, member: str) -> str:
    # Where ZipFile.extract puts a member; used only to delete a half-written
    # file after a failed extraction.
    arcname = member.replace("/", os.path.sep)
    if os.path.altsep:
        arcname = arcname.replace(os.path.altsep, os.path.sep)
    arcname = os.path.splitdrive(arcname)[1]
    parts = [p for p in arcname.split(os.path.sep) if p not in ("", os.path.curdir, os.path.pardir)]
    return os.path.normpath(os.path.join(into, *parts))


def check_into(into: Path) -> None:
    if into.exists():
        if not into.is_dir():
            raise ZincbackError("--into %s exists and is not a folder" % into)
        if any(into.iterdir()):
            raise ZincbackError("--into %s is not empty" % into)


def run_restore(target, into, chain_name: Optional[str] = None, log: Optional[RunLog] = None) -> RestoreResult:
    log = log or RunLog.null()
    target = Path(target)
    into = Path(into)
    chain_dir = chainmod.select_chain(target, chain_name)
    chain = chainmod.load_chain(chain_dir)
    for w in chain.warnings:
        log.warning(w)
    log.info("chain: %s (%d zip%s)" % (chain.name, len(chain.zips), "" if len(chain.zips) == 1 else "s"))
    check_into(into)
    try:
        into.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ZincbackError("cannot create %s: %s" % (into, e))

    result = RestoreResult(chain.name, chain.base, into, zip_count=len(chain.zips))
    progress = Progress("restored")
    into_s = str(into)

    def problem(path: str, zip_name: str, err: object) -> None:
        log.event("RESTORE ERROR", "%s in %s: %s" % (path, zip_name, err))
        result.problems.append(RestoreProblem(path, zip_name, str(err)))

    # Extracting in sequence order makes a later zip win if a path occurs twice.
    for z in chain.zips:
        try:
            zf = zipfile.ZipFile(str(z.path))
        except chainmod.ZIP_READ_ERRORS as e:
            problem("(whole zip)", z.name, e)
            continue
        with zf:
            log.info("extracting %s" % z.name)
            for info in zf.infolist():
                name = info.filename.replace("\\", "/")
                if name.endswith("/"):
                    continue
                try:
                    out = zf.extract(info, into_s)
                except chainmod.ZIP_READ_ERRORS as e:
                    half = _expected_path(into_s, info.filename)
                    try:
                        if os.path.isfile(half):
                            os.remove(half)
                    except OSError:
                        pass
                    result.files.discard(name)
                    problem(name, z.name, e)
                    continue
                set_mtime(out, info)
                result.files.add(name)
                progress.step()
    return result
