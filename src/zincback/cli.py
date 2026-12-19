"""Command line interface: argument parsing, console output and exit codes."""

from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path
from typing import List, Optional, Sequence

from . import __version__
from . import chain as chainmod
from .backup import BackupResult, run_backup
from .check import CheckResult, run_check
from .errors import ZincbackError
from .restore import RestoreResult, run_restore
from .runlog import RunLog, human_size

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_PROBLEMS = 3
EXIT_INTERRUPTED = 130


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zincback",
        description="Back up a folder as a chain of zip files: one full zip, then increments "
        "with only the new files. Every file is read completely before it is packed.",
    )
    parser.add_argument("--version", action="version", version="zincback %s" % __version__)
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    b = sub.add_parser("backup", help="write the next zip of the chain (or start a chain with --full)")
    b.add_argument("--source", required=True, help="folder to back up")
    b.add_argument("--target", required=True, help="backup folder holding the chains")
    b.add_argument("--full", action="store_true", help="start a new chain with a full zip")
    b.add_argument("--dry-run", action="store_true", help="read and report, but write no zip")
    b.add_argument("--fail-fast", action="store_true", help="stop at the first unreadable file")
    b.add_argument("--log-dir", help="folder for the log file (default: <target>/logs)")
    b.set_defaults(func=_cmd_backup)

    r = sub.add_parser("restore", help="extract a chain into an empty folder")
    r.add_argument("--target", required=True, help="backup folder holding the chains")
    r.add_argument("--into", required=True, help="empty or new folder to restore into")
    r.add_argument("--chain", help="chain folder name (default: the current chain)")
    r.add_argument("--log-dir", help="folder for the log file (default: <target>/logs)")
    r.set_defaults(func=_cmd_restore)

    c = sub.add_parser("check", help="read the whole source and compare it with the chain")
    c.add_argument("--source", required=True, help="folder that was backed up")
    c.add_argument("--target", required=True, help="backup folder holding the chains")
    c.add_argument("--chain", help="chain folder name (default: the current chain)")
    c.add_argument("--repair", action="store_true", help="repair unreadable files from the chain")
    c.add_argument(
        "--repair-differs",
        action="store_true",
        help="also replace files whose content differs from the chain",
    )
    c.add_argument(
        "--restore-missing",
        nargs="*",
        metavar="PATTERN",
        help="restore missing files (all, or those matching the fnmatch patterns)",
    )
    c.add_argument(
        "--quarantine-dir",
        help="where damaged originals are moved (default: ./%s)" % "zincback-quarantine",
    )
    c.add_argument("--log-dir", help="folder for the log file (default: <target>/logs)")
    c.set_defaults(func=_cmd_check)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(args_list)
    return args.func(args, args_list)


def _quote(arg: str) -> str:
    return '"%s"' % arg if (" " in arg or not arg) else arg


def _open_log(args, command: str, ts: str, may_create_target: bool) -> RunLog:
    if args.log_dir:
        return RunLog(Path(args.log_dir), command, ts)
    target = Path(args.target)
    if not target.is_dir() and not may_create_target:
        # Do not create a stray folder for a mistyped target just to hold a log.
        return RunLog(None, command, ts)
    return RunLog(target / "logs", command, ts)


def _run(command: str, args, args_list: List[str], may_create_target: bool, work, report, footer) -> int:
    ts = chainmod.format_ts(chainmod.now())
    log = _open_log(args, command, ts, may_create_target)
    log.info("zincback %s %s" % (__version__, " ".join(_quote(a) for a in args_list)))
    for key in ("source", "target", "into", "chain"):
        value = getattr(args, key, None)
        if value:
            log.info("%s: %s" % (key, value))
    try:
        result = work(ts, log)
    except ZincbackError as e:
        log.event("ERROR", str(e))
        log.info("result: error, %d s, exit %d" % (log.elapsed(), EXIT_ERROR))
        path = log.close(EXIT_ERROR)
        print("zincback: error: %s" % e, file=sys.stderr)
        if path is not None:
            print("Log: %s" % path, file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        log.event("ERROR", "interrupted")
        log.info("result: interrupted, %d s, exit %d" % (log.elapsed(), EXIT_INTERRUPTED))
        log.close(EXIT_INTERRUPTED)
        print("zincback: interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED
    except Exception as e:
        log.event("ERROR", "unexpected error: %r" % e)
        for line in traceback.format_exc().splitlines():
            log.event("ERROR", line)
        log.close(EXIT_ERROR)
        raise
    code = result.exit_code
    log.info("result: %s, %d s, exit %d" % (footer(result), log.elapsed(), code))
    path = log.close(code)
    report(result)
    if path is not None:
        print("Log: %s" % path)
    return code


# ---------------------------------------------------------------- backup


def _cmd_backup(args, args_list: List[str]) -> int:
    mode = "full" if args.full else "incremental"
    if args.dry_run:
        mode += ", dry run"
    if args.fail_fast:
        mode += ", fail fast"

    def work(ts: str, log: RunLog) -> BackupResult:
        log.info("mode: %s" % mode)
        return run_backup(
            args.source,
            args.target,
            ts,
            full=args.full,
            dry_run=args.dry_run,
            fail_fast=args.fail_fast,
            log=log,
        )

    return _run("backup", args, args_list, args.full, work, _report_backup, _footer_backup)


def _footer_backup(r: BackupResult) -> str:
    if r.dry_run:
        zip_part = "dry run, would write %s" % r.zip_name if r.added else "dry run, no zip"
    else:
        zip_part = r.zip_name if r.written else "none"
    return "%s, %d added, %d skipped, %d empty, %s uncompressed, %s zip" % (
        zip_part,
        len(r.added),
        len(r.skipped),
        len(r.empty),
        human_size(r.total_size),
        human_size(r.zip_size),
    )


def _report_backup(r: BackupResult) -> None:
    if r.nothing_new:
        if r.last_zip:
            print("Nothing new since %s." % r.last_zip)
        else:
            print("The source contains no files; no zip written.")
    elif r.dry_run:
        print("Dry run: nothing was written.")
        if r.added:
            print("Would create %s in %s" % (r.zip_name, r.chain_name))
        else:
            print("No zip would be created: no new file is readable.")
        print("Files: %d, total size %s" % (len(r.added), human_size(r.total_size)))
        for arc, _ in r.added:
            print("  %s" % arc)
    elif r.written:
        print("Created %s in %s" % (r.zip_name, r.chain_name))
        print("Files added: %d" % len(r.added))
        print("Size: %s uncompressed, %s zip" % (human_size(r.total_size), human_size(r.zip_size)))
    else:
        print("No zip written: none of the new files could be read.")
    if r.skipped:
        print("Skipped, unreadable (%d):" % len(r.skipped))
        for p in r.skipped:
            print("  %s: %s" % (p.path, p.error))
    if r.empty:
        print("Empty files (%d, packed):" % len(r.empty))
        for arc in r.empty:
            print("  %s" % arc)


# ---------------------------------------------------------------- restore


def _cmd_restore(args, args_list: List[str]) -> int:
    def work(ts: str, log: RunLog) -> RestoreResult:
        return run_restore(args.target, args.into, chain_name=args.chain, log=log)

    return _run("restore", args, args_list, False, work, _report_restore, _footer_restore)


def _footer_restore(r: RestoreResult) -> str:
    return "%s, %d zips, %d files restored, %d problems" % (
        r.chain_name,
        r.zip_count,
        len(r.files),
        len(r.problems),
    )


def _report_restore(r: RestoreResult) -> None:
    print("Restored chain %s into %s" % (r.chain_name, r.into))
    print("Zips: %d, files: %d" % (r.zip_count, len(r.files)))
    if r.problems:
        print("Restore errors (%d):" % len(r.problems))
        for p in r.problems:
            print("  %s in %s: %s" % (p.path, p.zip_name, p.error))


# ---------------------------------------------------------------- check


def _cmd_check(args, args_list: List[str]) -> int:
    def work(ts: str, log: RunLog) -> CheckResult:
        options = [
            name
            for name, on in (
                ("--repair", args.repair),
                ("--repair-differs", args.repair_differs),
                ("--restore-missing", args.restore_missing is not None),
            )
            if on
        ]
        log.info("mode: %s" % (", ".join(options) if options else "check only"))
        return run_check(
            args.source,
            args.target,
            ts,
            chain_name=args.chain,
            repair=args.repair,
            repair_differs=args.repair_differs,
            restore_missing=args.restore_missing,
            quarantine_dir=args.quarantine_dir,
            log=log,
        )

    return _run("check", args, args_list, False, work, _report_check, _footer_check)


def _footer_check(r: CheckResult) -> str:
    return "%d ok, %d read errors, %d differ, %d missing, %d not backed up, %d backup damaged, " \
        "%d repaired, %d restored, %d repair failed" % (
            r.ok,
            len(r.read_errors),
            len(r.differs),
            len(r.missing),
            len(r.not_backed_up),
            len(r.backup_damaged),
            len(r.repaired),
            len(r.restored),
            len(r.repair_failed),
        )


def _report_check(r: CheckResult) -> None:
    print("Checked against chain %s" % r.chain_name)
    print("  OK:             %d" % r.ok)
    print("  read errors:    %d" % len(r.read_errors))
    print("  differs:        %d" % len(r.differs))
    print("  missing:        %d" % len(r.missing))
    print("  not backed up:  %d" % len(r.not_backed_up))
    if r.repaired or r.restored or r.backup_damaged or r.repair_failed:
        print("  repaired:       %d" % len(r.repaired))
        print("  restored:       %d" % len(r.restored))
        print("  backup damaged: %d" % len(r.backup_damaged))
        print("  repair failed:  %d" % len(r.repair_failed))
    if r.read_errors:
        print("READ ERROR:")
        for arc, err, in_chain in r.read_errors:
            print("  %s: %s%s" % (arc, err, "" if in_chain else " (not in the chain, cannot be repaired)"))
    if r.differs:
        print("DIFFERS (damaged or changed):")
        for arc, detail in r.differs:
            print("  %s: %s" % (arc, detail))
    if r.missing:
        print("MISSING:")
        for arc in r.missing:
            print("  %s" % arc)
    for title, items in (("REPAIRED", r.repaired), ("BACKUP DAMAGED", r.backup_damaged), ("REPAIR FAILED", r.repair_failed)):
        if items:
            print("%s:" % title)
            for arc, detail in items:
                print("  %s: %s" % (arc, detail))
    if r.restored:
        print("RESTORED:")
        for arc in r.restored:
            print("  %s" % arc)
    if r.read_errors:
        print(
            "Some files could not be read: check the disk (SMART values, chkdsk / fsck). "
            "Repaired files are written to the same disk."
        )
    still = r.still_bad
    if still:
        print("Still damaged at the end of the run: %d" % len(still))
