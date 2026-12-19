"""The ``check`` command: compare the source with the chain, repair on request.

Without repair options nothing is changed. Repairs take the intact copy from
the chain, move the damaged original into a quarantine outside source and
target, and put the copy in place with an atomic rename.
"""

from __future__ import annotations

import os
import zipfile
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from . import chain as chainmod
from . import fileio
from .backup import check_source
from .errors import ZincbackError
from .restore import set_mtime
from .runlog import Progress, RunLog

OK = "OK"
READ_ERROR = "READ ERROR"
DIFFERS = "DIFFERS"
NOT_BACKED_UP = "NOT BACKED UP"
MISSING = "MISSING"
BACKUP_DAMAGED = "BACKUP DAMAGED"
REPAIRED = "REPAIRED"
RESTORED = "RESTORED"
REPAIR_FAILED = "REPAIR FAILED"

# Statuses that leave the source damaged at the end of a run (exit code 3).
BAD = (READ_ERROR, DIFFERS, BACKUP_DAMAGED, REPAIR_FAILED)

TMP_SUFFIX = ".zincback-tmp"
QUARANTINE_NAME = "zincback-quarantine"


@dataclass
class CheckResult:
    chain_name: str
    base: str
    ok: int = 0
    read_errors: List[Tuple[str, str, bool]] = field(default_factory=list)  # path, error, in chain
    differs: List[Tuple[str, str]] = field(default_factory=list)
    not_backed_up: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    repaired: List[Tuple[str, str]] = field(default_factory=list)  # path, quarantine path
    restored: List[str] = field(default_factory=list)
    backup_damaged: List[Tuple[str, str]] = field(default_factory=list)
    repair_failed: List[Tuple[str, str]] = field(default_factory=list)
    unmatched_patterns: List[str] = field(default_factory=list)
    quarantine: Optional[Path] = None
    status: Dict[str, str] = field(default_factory=dict)

    @property
    def still_bad(self) -> List[Tuple[str, str]]:
        return sorted((p, s) for p, s in self.status.items() if s in BAD)

    @property
    def exit_code(self) -> int:
        return 3 if self.still_bad else 0


class _BackupDamaged(Exception):
    pass


class _ZipCache:
    """Keeps each zip of the chain open while it is needed for several files."""

    def __init__(self) -> None:
        self._open: Dict[Path, zipfile.ZipFile] = {}

    def get(self, path: Path) -> zipfile.ZipFile:
        zf = self._open.get(path)
        if zf is None:
            try:
                zf = zipfile.ZipFile(str(path))
            except chainmod.ZIP_READ_ERRORS as e:
                raise _BackupDamaged("cannot read %s: %s" % (path.name, e))
            self._open[path] = zf
        return zf

    def close(self) -> None:
        for zf in self._open.values():
            zf.close()
        self._open.clear()


def _extract_to(zips: _ZipCache, entry: chainmod.Entry, tmp: Path) -> None:
    """Extract one entry to ``tmp``.

    Reading a zip entry to its end makes zipfile compare the data with the CRC
    stored at backup time, so a damaged backup copy raises _BackupDamaged.
    Errors writing ``tmp`` raise OSError.
    """
    zf = zips.get(entry.zip.path)
    try:
        src = zf.open(entry.info)
    except chainmod.ZIP_READ_ERRORS as e:
        raise _BackupDamaged("%s: %s" % (entry.zip.name, e))
    with src, open(str(tmp), "wb") as dst:
        while True:
            try:
                chunk = src.read(fileio.CHUNK_SIZE)
            except chainmod.ZIP_READ_ERRORS as e:
                raise _BackupDamaged("%s: %s" % (entry.zip.name, e))
            if not chunk:
                break
            dst.write(chunk)


def _copy_into_quarantine(arc: str, path: str, dest: Path) -> Optional[Path]:
    """Copy a damaged file into the quarantine (the other-volume case).

    If the file cannot be read, a note with the error replaces the copy and its
    path is returned. Errors writing into the quarantine raise OSError.
    """
    try:
        src = fileio.open_for_read(path)
    except OSError as e:
        return _write_note(arc, dest, e)
    read_error: Optional[OSError] = None
    with src, open(str(dest), "wb") as dst:
        while True:
            try:
                chunk = src.read(fileio.CHUNK_SIZE)
            except OSError as e:
                read_error = e
                break
            if not chunk:
                break
            dst.write(chunk)
    if read_error is not None:
        dest.unlink()
        return _write_note(arc, dest, read_error)
    return None


def _write_note(arc: str, dest: Path, err: OSError) -> Path:
    note = dest.with_name(dest.name + ".unreadable.txt")
    note.write_text(
        "%s could not be copied into the quarantine because it could not be read:\n%s\n" % (arc, err),
        encoding="utf-8",
    )
    return note


def _remove_quietly(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def _recheck(path: str, entry: chainmod.Entry) -> Optional[str]:
    """None if the file now matches the chain entry, else the reason."""
    try:
        size, crc = fileio.crc_of(path)
    except OSError as e:
        return "re-check read failed: %s" % e
    if size != entry.size or crc != entry.crc:
        return "re-check mismatch: size %d crc=%08x, backup size %d crc=%08x" % (
            size,
            crc,
            entry.size,
            entry.crc,
        )
    return None


def _safe_parts(rel: str) -> Optional[List[str]]:
    parts = rel.split("/")
    if any(p in ("", ".", "..") or ":" in p or "\\" in p for p in parts):
        return None
    return parts


def run_check(
    source,
    target,
    ts: str,
    chain_name: Optional[str] = None,
    repair: bool = False,
    repair_differs: bool = False,
    restore_missing: Optional[Sequence[str]] = None,
    quarantine_dir=None,
    log: Optional[RunLog] = None,
) -> CheckResult:
    log = log or RunLog.null()
    source = Path(source)
    target = Path(target)
    base = check_source(source, target)
    chain = chainmod.load_chain(chainmod.select_chain(target, chain_name), expected_base=base)
    entries = chainmod.load_entries(chain)
    for w in chain.warnings:
        log.warning(w)
    result = CheckResult(chain.name, base)

    if repair or repair_differs:
        qbase = Path(quarantine_dir) if quarantine_dir else Path.cwd() / QUARANTINE_NAME
        if fileio.is_inside(qbase, source):
            raise ZincbackError("the quarantine %s must not lie inside the source %s" % (qbase, source))
        if fileio.is_inside(qbase, target):
            raise ZincbackError("the quarantine %s must not lie inside the target %s" % (qbase, target))
        result.quarantine = qbase / ts

    log.info(
        "chain: %s (%d zip%s, %d files)"
        % (chain.name, len(chain.zips), "" if len(chain.zips) == 1 else "s", len(entries))
    )

    unreadable_dirs: List[str] = []

    def dir_error(arc_dir: str, err: OSError) -> None:
        unreadable_dirs.append(arc_dir)
        result.read_errors.append((arc_dir, str(err), False))
        result.status[arc_dir] = READ_ERROR
        log.event(READ_ERROR, "%s: %s (folder cannot be listed; not repairable)" % (arc_dir, err))

    files = fileio.walk_source(source, base, on_dir_error=dir_error)
    paths = dict(files)
    progress = Progress("checked", len(files))
    for arc, path in files:
        entry = entries.get(arc)
        try:
            size, crc = fileio.crc_of(path)
        except OSError as e:
            in_chain = entry is not None
            result.read_errors.append((arc, str(e), in_chain))
            result.status[arc] = READ_ERROR
            note = "" if in_chain else " (not in the chain, cannot be repaired)"
            log.event(READ_ERROR, "%s: %s%s" % (arc, e, note))
        else:
            if entry is None:
                result.not_backed_up.append(arc)
                result.status[arc] = NOT_BACKED_UP
                log.event(NOT_BACKED_UP, arc, flush=False)
            elif size == entry.size and crc == entry.crc:
                result.ok += 1
                result.status[arc] = OK
            else:
                detail = "damaged or changed: size %d crc=%08x, backup %s has size %d crc=%08x" % (
                    size,
                    crc,
                    entry.zip.name,
                    entry.size,
                    entry.crc,
                )
                result.differs.append((arc, detail))
                result.status[arc] = DIFFERS
                log.event(DIFFERS, "%s: %s" % (arc, detail))
        progress.step()

    for arc in sorted(entries):
        if arc in paths:
            continue
        if any(arc.startswith(d) for d in unreadable_dirs):
            continue
        result.missing.append(arc)
        result.status[arc] = MISSING
        log.event(MISSING, arc)

    zips = _ZipCache()
    try:
        if result.quarantine is not None:
            todo = []
            if repair:
                todo += [arc for arc, _, in_chain in result.read_errors if in_chain]
            if repair_differs:
                todo += [arc for arc, _ in result.differs]
            for arc in sorted(todo):
                _repair(arc, paths[arc], entries[arc], result, zips, log)
        if restore_missing is not None:
            _restore_missing(source, list(restore_missing), entries, result, zips, log)
    finally:
        zips.close()

    if result.read_errors:
        log.info(
            "files could not be read: check the disk (SMART values, chkdsk / fsck); "
            "repaired files are written to the same disk"
        )
    return result


def _repair(arc: str, path: str, entry: chainmod.Entry, result: CheckResult, zips: _ZipCache, log: RunLog) -> None:
    p = Path(path)
    # The temporary copy lies next to the file, so the final step is an atomic
    # rename on the same volume and the file is never half written.
    tmp = p.with_name("." + p.name + TMP_SUFFIX)
    moved_to: Optional[Path] = None
    try:
        try:
            _extract_to(zips, entry, tmp)
        except _BackupDamaged as e:
            result.backup_damaged.append((arc, str(e)))
            result.status[arc] = BACKUP_DAMAGED
            log.event(BACKUP_DAMAGED, "%s: %s; source file left as it is" % (arc, e))
            return

        dest = result.quarantine.joinpath(*arc.split("/"))
        dest.parent.mkdir(parents=True, exist_ok=True)
        quarantined: Path = dest
        try:
            fileio.rename(path, str(dest))
            moved_to = dest
        except OSError:
            # Another volume (or a refused rename): fall back to a copy.
            note = _copy_into_quarantine(arc, path, dest)
            if note is not None:
                quarantined = note
        log.event("QUARANTINED", "%s -> %s" % (arc, quarantined))

        os.replace(str(tmp), path)
        moved_to = None
        set_mtime(path, entry.info)

        failure = _recheck(path, entry)
        if failure is None:
            result.repaired.append((arc, str(quarantined)))
            result.status[arc] = REPAIRED
            log.event(REPAIRED, "%s (original in %s)" % (arc, quarantined))
        else:
            result.repair_failed.append((arc, failure))
            result.status[arc] = REPAIR_FAILED
            log.event(REPAIR_FAILED, "%s: %s" % (arc, failure))
    except BaseException as e:
        if moved_to is not None and not os.path.lexists(path):
            try:
                fileio.rename(str(moved_to), path)
            except OSError:
                pass
        if not isinstance(e, OSError):
            raise
        result.repair_failed.append((arc, str(e)))
        result.status[arc] = REPAIR_FAILED
        log.event(REPAIR_FAILED, "%s: %s" % (arc, e))
    finally:
        _remove_quietly(tmp)


def _restore_missing(
    source: Path,
    patterns: List[str],
    entries: Dict[str, chainmod.Entry],
    result: CheckResult,
    zips: _ZipCache,
    log: RunLog,
) -> None:
    prefix = result.base + "/"
    missing = list(result.missing)
    if patterns:
        selected = []
        for arc in missing:
            rel = arc[len(prefix):]
            if any(fnmatchcase(rel, pat) for pat in patterns):
                selected.append(arc)
        for pat in patterns:
            if not any(fnmatchcase(arc[len(prefix):], pat) for arc in missing):
                result.unmatched_patterns.append(pat)
                log.warning("--restore-missing pattern %r matches no missing file" % pat)
    else:
        selected = missing

    for arc in selected:
        parts = _safe_parts(arc[len(prefix):])
        if parts is None:
            log.warning("%s: unsafe path in the backup, not restored" % arc)
            continue
        path = source.joinpath(*parts)
        _restore_one(arc, path, entries[arc], result, zips, log)


def _restore_one(arc: str, path: Path, entry: chainmod.Entry, result: CheckResult, zips: _ZipCache, log: RunLog) -> None:
    tmp = path.with_name("." + path.name + TMP_SUFFIX)
    try:
        if os.path.lexists(str(path)):
            log.warning("%s exists and is not overwritten" % arc)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            _extract_to(zips, entry, tmp)
        except _BackupDamaged as e:
            result.backup_damaged.append((arc, str(e)))
            result.status[arc] = BACKUP_DAMAGED
            log.event(BACKUP_DAMAGED, "%s: %s; not restored" % (arc, e))
            return
        if os.path.lexists(str(path)):
            log.warning("%s exists and is not overwritten" % arc)
            return
        os.replace(str(tmp), str(path))
        set_mtime(str(path), entry.info)
        failure = _recheck(str(path), entry)
        if failure is None:
            result.restored.append(arc)
            result.status[arc] = RESTORED
            log.event(RESTORED, arc)
        else:
            result.repair_failed.append((arc, failure))
            result.status[arc] = REPAIR_FAILED
            log.event(REPAIR_FAILED, "%s: %s" % (arc, failure))
    except OSError as e:
        result.repair_failed.append((arc, str(e)))
        result.status[arc] = REPAIR_FAILED
        log.event(REPAIR_FAILED, "%s: %s" % (arc, e))
    finally:
        _remove_quietly(tmp)
