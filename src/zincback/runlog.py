"""The log file written for every run, and console progress."""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional


def warn(msg: str) -> None:
    print("zincback: warning: %s" % msg, file=sys.stderr)


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return "%.1f GB" % n  # pragma: no cover


class RunLog:
    """Plain-text log, one line per event: ``<date time> <TAG> <message>``.

    At the end the file is renamed to ``..._ERRORS.log`` when the run had
    problems, so such runs stand out in the log folder. If the file cannot be
    written, the run goes on and only a warning is printed.
    """

    TAG_WIDTH = 14

    def __init__(self, log_dir: Optional[Path], command: str, ts: str, create_dir: bool = True):
        self.command = command
        self.ts = ts
        self.path: Optional[Path] = None
        self.started = time.monotonic()
        self._f = None
        if log_dir is None:
            return
        try:
            if create_dir:
                log_dir.mkdir(parents=True, exist_ok=True)
            path = log_dir / ("%s_%s.log" % (ts, command))
            self._f = open(path, "a", encoding="utf-8")
            self.path = path
        except OSError as e:
            warn("cannot write the log file in %s: %s" % (log_dir, e))

    @classmethod
    def null(cls) -> "RunLog":
        return cls(None, "none", "")

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def event(self, tag: str, msg: str, flush: bool = True) -> None:
        if self._f is None:
            return
        line = "%s %s %s\n" % (
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            tag.ljust(self.TAG_WIDTH),
            msg,
        )
        try:
            self._f.write(line)
            if flush:
                self._f.flush()
        except OSError as e:
            warn("writing the log file %s failed: %s" % (self.path, e))
            self._close_file()

    def info(self, msg: str) -> None:
        self.event("INFO", msg)

    def warning(self, msg: str) -> None:
        """A warning goes to the log and to stderr."""
        self.event("WARNING", msg)
        warn(msg)

    def _close_file(self) -> None:
        if self._f is not None:
            try:
                self._f.close()
            except OSError:
                pass
            self._f = None

    def close(self, exit_code: int) -> Optional[Path]:
        """Close the file; rename it to ``_ERRORS`` for any exit code but 0. Returns its path."""
        self._close_file()
        if self.path is None or exit_code == 0:
            return self.path
        errors_path = self.path.with_name("%s_%s_ERRORS.log" % (self.ts, self.command))
        try:
            os.replace(str(self.path), str(errors_path))
            self.path = errors_path
        except OSError as e:
            warn("cannot rename the log file %s: %s" % (self.path, e))
        return self.path


class Progress:
    """Occasional progress line on stderr (every ``every`` items or ``interval`` seconds)."""

    def __init__(self, verb: str, total: Optional[int] = None, every: int = 500, interval: float = 5.0):
        self.verb = verb
        self.total = total
        self.every = every
        self.interval = interval
        self.count = 0
        self._last_time = time.monotonic()
        self._last_count = 0

    def step(self, n: int = 1) -> None:
        self.count += n
        t = time.monotonic()
        if self.count - self._last_count >= self.every or t - self._last_time >= self.interval:
            self._print()
            self._last_time = t
            self._last_count = self.count

    def _print(self) -> None:
        if self.total is not None:
            print("%s %d/%d files" % (self.verb, self.count, self.total), file=sys.stderr, flush=True)
        else:
            print("%s %d files" % (self.verb, self.count), file=sys.stderr, flush=True)
