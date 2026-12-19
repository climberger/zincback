"""The ``backup`` command: full and incremental zips with a read check of every file."""

from __future__ import annotations

import os
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Set, Tuple

from . import chain as chainmod
from . import fileio
from .errors import ZincbackError
from .runlog import Progress, RunLog

# Files up to this size are read into memory once and written from there. Larger
# files get a separate check pass first, so memory use stays bounded.
MEMORY_THRESHOLD = 64 * 1024 * 1024

COMPRESS_LEVEL = 6


@dataclass
class Problem:
    path: str
    error: str


@dataclass
class BackupResult:
    source: Path
    base: str
    chain_name: str
    zip_name: str
    full: bool
    dry_run: bool
    zip_path: Optional[Path] = None
    written: bool = False
    nothing_new: bool = False
    last_zip: Optional[str] = None
    added: List[Tuple[str, int]] = field(default_factory=list)
    skipped: List[Problem] = field(default_factory=list)
    empty: List[str] = field(default_factory=list)
    total_size: int = 0
    zip_size: int = 0

    @property
    def exit_code(self) -> int:
        return 3 if self.skipped else 0


class _Unreadable(Exception):
    def __init__(self, error: OSError):
        super().__init__(str(error))
        self.error = error


def source_base(source: Path) -> str:
    """The source folder name; it is the top folder inside every zip and the zip name prefix."""
    base = os.path.basename(os.path.normpath(os.path.abspath(str(source))))
    if not base:
        raise ZincbackError("cannot use %s as source: it has no folder name" % source)
    return base


def check_source(source: Path, target: Path) -> str:
    if not source.is_dir():
        raise ZincbackError("source %s does not exist or is not a folder" % source)
    if fileio.is_inside(target, source):
        raise ZincbackError("target %s lies inside the source %s" % (target, source))
    return source_base(source)


def _zipinfo(path: str, arcname: str) -> zipfile.ZipInfo:
    # strict_timestamps=False clamps mtimes before 1980 instead of failing.
    info = zipfile.ZipInfo.from_file(path, arcname, strict_timestamps=False)
    info.compress_type = zipfile.ZIP_DEFLATED
    return info


def _add_small(zf: zipfile.ZipFile, path: str, arcname: str) -> Tuple[int, int]:
    # The file is read completely before anything goes into the zip: only a
    # file that was read without error is written, and a read error in the
    # middle never leaves a half entry behind.
    try:
        data = fileio.read_all(path)
        info = _zipinfo(path, arcname)
    except OSError as e:
        raise _Unreadable(e)
    zf.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=COMPRESS_LEVEL)
    return len(data), info.CRC


def _add_large(zf: zipfile.ZipFile, path: str, arcname: str) -> Tuple[int, int]:
    # Too large to hold in memory: a check pass proves the file is readable,
    # then it is streamed into the zip. A zip entry cannot be removed again, so
    # a failure in the second pass stops the whole run.
    try:
        size, crc = fileio.crc_of(path)
        info = _zipinfo(path, arcname)
    except OSError as e:
        raise _Unreadable(e)
    info.file_size = size
    try:
        with fileio.open_for_read(path) as src, zf.open(info, "w") as dst:
            while True:
                chunk = src.read(fileio.CHUNK_SIZE)
                if not chunk:
                    break
                dst.write(chunk)
    except OSError as e:
        raise ZincbackError("%s: packing failed after the check pass: %s" % (arcname, e))
    if info.CRC != crc:
        raise ZincbackError(
            "%s changed while it was packed (check crc=%08x, zip crc=%08x)" % (arcname, crc, info.CRC)
        )
    return size, crc


def add_file(zf: zipfile.ZipFile, path: str, arcname: str) -> Tuple[int, int]:
    """Write one source file into the zip; returns (size, crc). Raises _Unreadable."""
    try:
        st_size = os.stat(path).st_size
    except OSError as e:
        raise _Unreadable(e)
    if st_size > MEMORY_THRESHOLD:
        return _add_large(zf, path, arcname)
    return _add_small(zf, path, arcname)


def verify_zip(path: Path, expected_names: List[str]) -> None:
    """Reopen the finished zip, check every CRC and that it holds exactly the expected files."""
    try:
        with zipfile.ZipFile(str(path)) as zf:
            bad = zf.testzip()
            if bad is not None:
                raise ZincbackError("verification of %s failed: bad CRC for %s" % (path.name, bad))
            names = zf.namelist()
    except chainmod.ZIP_READ_ERRORS as e:
        raise ZincbackError("verification of %s failed: %s" % (path.name, e))
    if len(names) != len(set(names)) or set(names) != set(expected_names):
        raise ZincbackError(
            "verification of %s failed: its entries differ from the files added" % path.name
        )


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def run_backup(
    source,
    target,
    ts: str,
    full: bool = False,
    dry_run: bool = False,
    fail_fast: bool = False,
    log: Optional[RunLog] = None,
) -> BackupResult:
    """Back up ``source`` into ``target``. Raises ZincbackError for errors that stop the run."""
    log = log or RunLog.null()
    source = Path(source)
    target = Path(target)
    base = check_source(source, target)

    known: Set[str] = set()
    if full:
        chain_dir = target / chainmod.chain_dir_name(ts)
        if chain_dir.exists():
            raise ZincbackError("%s already exists" % chain_dir)
        seq = 0
        last_zip = None
        log.info("new chain: %s" % chain_dir.name)
    else:
        chains = chainmod.list_chains(target)
        if not chains:
            raise ZincbackError("no chain found in %s; start one with --full" % target)
        chain = chainmod.load_chain(chains[-1], expected_base=base)
        known = set(chainmod.load_entries(chain))
        for w in chain.warnings:
            log.warning(w)
        chain_dir = chain.path
        seq = chain.next_seq
        last_zip = chain.last_zip.name

    name = chainmod.zip_name(base, seq, ts)
    final = chain_dir / name
    result = BackupResult(
        source=source,
        base=base,
        chain_name=chain_dir.name,
        zip_name=name,
        full=full,
        dry_run=dry_run,
        zip_path=final,
        last_zip=last_zip,
    )

    def unreadable(arc: str, err: OSError) -> None:
        log.event("READ ERROR", "%s: %s" % (arc, err))
        if fail_fast:
            raise ZincbackError("stopped by --fail-fast: %s is unreadable: %s" % (arc, err))
        result.skipped.append(Problem(arc, str(err)))

    files = fileio.walk_source(source, base, on_dir_error=unreadable)
    new = [(arc, path) for arc, path in files if arc not in known]
    if full:
        log.info("source: %d files" % len(files))
    else:
        log.info(
            "chain: %s (%d zip%s, %d files), %d new files"
            % (chain_dir.name, seq, "" if seq == 1 else "s", len(known), len(new))
        )

    if not new:
        result.nothing_new = True
        if last_zip is not None:
            log.info("Nothing new since %s." % last_zip)
        else:
            log.info("The source contains no files.")
        return result

    if final.exists():
        raise ZincbackError("%s already exists" % final)

    if dry_run:
        _dry_run(new, result, unreadable, log)
    else:
        _write(new, chain_dir, final, full, result, unreadable, log)
    return result


def _record(result: BackupResult, arc: str, size: int, crc: int, tag: str, log: RunLog) -> None:
    result.added.append((arc, size))
    result.total_size += size
    log.event(tag, "%s %d crc=%08x" % (arc, size, crc), flush=False)
    if size == 0:
        result.empty.append(arc)
        log.event("EMPTY", arc)


def _dry_run(new, result: BackupResult, unreadable, log: RunLog) -> None:
    progress = Progress("checked", len(new))
    for arc, path in new:
        try:
            size, crc = fileio.crc_of(path)
        except OSError as e:
            unreadable(arc, e)
        else:
            _record(result, arc, size, crc, "WOULD ADD", log)
        progress.step()


def _write(new, chain_dir: Path, final: Path, full: bool, result: BackupResult, unreadable, log: RunLog) -> None:
    # The zip is written under a .partial name and renamed only after it has
    # been verified, so an interrupted run never leaves something that looks
    # like a part of the chain.
    partial = final.with_name(final.name + chainmod.PARTIAL_SUFFIX)
    if partial.exists():
        raise ZincbackError("%s already exists" % partial)
    created_dir = False
    if full:
        try:
            chain_dir.mkdir(parents=True)
        except OSError as e:
            raise ZincbackError("cannot create %s: %s" % (chain_dir, e))
        created_dir = True
    progress = Progress("packed", len(new))
    try:
        with zipfile.ZipFile(
            str(partial), "w", zipfile.ZIP_DEFLATED, allowZip64=True, compresslevel=COMPRESS_LEVEL
        ) as zf:
            for arc, path in new:
                try:
                    size, crc = add_file(zf, path, arc)
                except _Unreadable as u:
                    unreadable(arc, u.error)
                else:
                    _record(result, arc, size, crc, "ADDED", log)
                progress.step()
        if not result.added:
            _cleanup(partial, chain_dir if created_dir else None)
            log.info("no readable new file; no zip written")
            return
        verify_zip(partial, [arc for arc, _ in result.added])
        if final.exists():
            raise ZincbackError("%s already exists" % final)
        os.replace(str(partial), str(final))
    except BaseException as e:
        _cleanup(partial, chain_dir if created_dir else None)
        if isinstance(e, OSError):
            raise ZincbackError("writing %s failed: %s" % (final.name, e))
        raise
    result.written = True
    result.zip_size = final.stat().st_size


def _cleanup(partial: Path, new_chain_dir: Optional[Path]) -> None:
    try:
        _remove(partial)
    except OSError:
        pass
    if new_chain_dir is not None:
        try:
            new_chain_dir.rmdir()
        except OSError:
            pass
