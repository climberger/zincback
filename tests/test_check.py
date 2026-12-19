from __future__ import annotations

import errno
import zipfile
import zlib

import pytest

from zincback import check as checkmod
from zincback import fileio

from conftest import chains, corrupt_entry, logs, make_files, random_bytes, tmp_leftovers, tree, zips


@pytest.fixture
def backed_up(run, src, target):
    """Source with a chain of two zips, plus a file that is not backed up."""
    run("backup", "--source", src, "--target", target, "--full")
    make_files(src, {"inc/d.txt": b"delta\n" * 50})
    run("backup", "--source", src, "--target", target)
    return src


def _last_log(target, suffix="_check"):
    names = [n for n in logs(target / "logs") if "_check" in n]
    name = names[-1]
    return name, (target / "logs" / name).read_text(encoding="utf-8")


def test_untouched_source_is_ok_and_unchanged(run, backed_up, target, capsys):
    src = backed_up
    make_files(src, {"fresh.txt": b"fresh"})
    before = tree(src)
    capsys.readouterr()
    assert run("check", "--source", src, "--target", target) == 0
    out = capsys.readouterr().out
    assert "OK:             4" in out
    assert "not backed up:  1" in out
    assert tree(src) == before
    name, text = _last_log(target)
    assert name.endswith("_check.log")
    assert "NOT BACKED UP" in text and "photos/fresh.txt" in text
    assert "DIFFERS" not in text and "READ ERROR" not in text
    assert tmp_leftovers(src) == []


def test_read_error_reported_untouched_without_options(run, backed_up, target, faults):
    src = backed_up
    before = tree(src)
    faults.fail(src / "sub/b.txt")
    assert run("check", "--source", src, "--target", target) == 3
    assert tree(src) == before
    name, text = _last_log(target)
    assert name.endswith("_check_ERRORS.log")
    assert "READ ERROR" in text and "photos/sub/b.txt" in text
    assert "check the disk" in text


def test_repair_read_error_with_quarantine_dir(run, backed_up, target, faults, tmp_path, capsys):
    src = backed_up
    before = tree(src)
    original = (src / "sub/b.txt").read_bytes()
    faults.fail(src / "sub/b.txt", calls={1})
    q = tmp_path / "quarantine"
    capsys.readouterr()
    assert run("check", "--source", src, "--target", target, "--repair", "--quarantine-dir", q) == 0
    out = capsys.readouterr().out
    assert "REPAIRED" in out
    assert tree(src) == before
    [run_dir] = list(q.iterdir())
    assert (run_dir / "photos" / "sub" / "b.txt").read_bytes() == original
    name, text = _last_log(target)
    assert name.endswith("_check.log")
    assert "QUARANTINED" in text and "REPAIRED" in text
    assert tmp_leftovers(src) == []


def test_repair_default_quarantine_in_cwd(run, backed_up, target, faults, tmp_path, monkeypatch):
    src = backed_up
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    faults.fail(src / "a.txt", calls={1})
    assert run("check", "--source", src, "--target", target, "--repair") == 0
    [run_dir] = list((work / "zincback-quarantine").iterdir())
    assert (run_dir / "photos" / "a.txt").read_bytes() == b"alpha\n"
    assert (src / "a.txt").read_bytes() == b"alpha\n"


def test_quarantine_copy_fails_on_other_volume(run, backed_up, target, faults, tmp_path, monkeypatch):
    src = backed_up

    def cross_device(a, b):
        raise OSError(errno.EXDEV, "Invalid cross-device link (injected)")

    monkeypatch.setattr(fileio, "rename", cross_device)
    faults.fail(src / "sub/b.txt", calls={1, 2})
    q = tmp_path / "q"
    assert run("check", "--source", src, "--target", target, "--repair", "--quarantine-dir", q) == 0
    [run_dir] = list(q.iterdir())
    note = run_dir / "photos" / "sub" / "b.txt.unreadable.txt"
    assert "Input/output error" in note.read_text(encoding="utf-8")
    assert not (run_dir / "photos" / "sub" / "b.txt").exists()
    assert (src / "sub/b.txt").read_bytes() == b"bravo\n" * 100


def test_quarantine_copy_on_other_volume_succeeds(run, backed_up, target, tmp_path, monkeypatch):
    src = backed_up
    monkeypatch.setattr(fileio, "rename", lambda a, b: (_ for _ in ()).throw(OSError(errno.EXDEV, "x")))
    (src / "a.txt").write_bytes(b"ALPHA\n")
    q = tmp_path / "q"
    assert run("check", "--source", src, "--target", target, "--repair-differs", "--quarantine-dir", q) == 0
    [run_dir] = list(q.iterdir())
    assert (run_dir / "photos" / "a.txt").read_bytes() == b"ALPHA\n"
    assert (src / "a.txt").read_bytes() == b"alpha\n"


def test_read_error_on_file_not_in_chain(run, backed_up, target, faults, tmp_path, capsys):
    src = backed_up
    make_files(src, {"fresh.txt": b"fresh"})
    faults.fail(src / "fresh.txt")
    capsys.readouterr()
    assert run("check", "--source", src, "--target", target, "--repair", "--quarantine-dir", tmp_path / "q") == 3
    out = capsys.readouterr().out
    assert "cannot be repaired" in out
    assert (src / "fresh.txt").read_bytes() == b"fresh"


def test_differs_needs_repair_differs(run, backed_up, target, tmp_path):
    src = backed_up
    (src / "sub/b.txt").write_bytes(b"BRAVO\n" * 100)  # same size, other content
    q = tmp_path / "q"
    assert run("check", "--source", src, "--target", target) == 3
    name, text = _last_log(target)
    assert "DIFFERS" in text and "damaged or changed" in text

    assert run("check", "--source", src, "--target", target, "--repair", "--quarantine-dir", q) == 3
    assert (src / "sub/b.txt").read_bytes() == b"BRAVO\n" * 100

    assert run("check", "--source", src, "--target", target, "--repair-differs", "--quarantine-dir", q) == 0
    assert (src / "sub/b.txt").read_bytes() == b"bravo\n" * 100
    quarantined = [p for p in q.rglob("b.txt")]
    assert len(quarantined) == 1 and quarantined[0].read_bytes() == b"BRAVO\n" * 100


def test_backup_damaged(run, backed_up, target, faults, tmp_path):
    src = backed_up
    [chain] = chains(target)
    z0 = zips(chain)[0]
    corrupt_entry(z0, "photos/sub/deeper/c.bin")
    before = tree(src)
    faults.fail(src / "sub/deeper/c.bin", calls={1})
    q = tmp_path / "q"
    assert run("check", "--source", src, "--target", target, "--repair", "--quarantine-dir", q) == 3
    name, text = _last_log(target)
    assert "BACKUP DAMAGED" in text
    assert tree(src) == before
    assert tmp_leftovers(src) == []
    assert not q.exists() or not list(q.rglob("c.bin"))


def test_missing_file(run, backed_up, target, tmp_path, capsys):
    src = backed_up
    (src / "sub/b.txt").unlink()
    (src / "inc/d.txt").unlink()
    q = tmp_path / "q"
    capsys.readouterr()
    assert run("check", "--source", src, "--target", target) == 0
    out = capsys.readouterr().out
    assert "MISSING" in out and "photos/sub/b.txt" in out

    assert run("check", "--source", src, "--target", target, "--repair", "--quarantine-dir", q) == 0
    assert not (src / "sub/b.txt").exists()

    capsys.readouterr()
    assert run("check", "--source", src, "--target", target, "--restore-missing", "nomatch/*") == 0
    assert "matches no missing file" in capsys.readouterr().err
    assert not (src / "sub/b.txt").exists()

    assert run("check", "--source", src, "--target", target, "--restore-missing", "sub/*") == 0
    assert (src / "sub/b.txt").read_bytes() == b"bravo\n" * 100
    assert not (src / "inc/d.txt").exists()

    (src / "inc").rmdir()
    assert run("check", "--source", src, "--target", target, "--restore-missing") == 0
    assert (src / "inc/d.txt").read_bytes() == b"delta\n" * 50
    assert tmp_leftovers(src) == []


def test_restore_missing_never_overwrites(run, backed_up, target, monkeypatch):
    src = backed_up
    (src / "a.txt").write_bytes(b"changed")
    assert run("check", "--source", src, "--target", target, "--restore-missing") == 3
    assert (src / "a.txt").read_bytes() == b"changed"

    # A file that appears while the backup copy is being extracted is kept.
    (src / "sub/b.txt").unlink()
    real_extract = checkmod._extract_to

    def racing_extract(zips_, entry, tmp):
        real_extract(zips_, entry, tmp)
        (src / "sub/b.txt").write_bytes(b"someone else")

    monkeypatch.setattr(checkmod, "_extract_to", racing_extract)
    run("check", "--source", src, "--target", target, "--restore-missing")
    assert (src / "sub/b.txt").read_bytes() == b"someone else"
    assert tmp_leftovers(src) == []


def test_recheck_failure_gives_repair_failed(run, backed_up, target, faults, tmp_path):
    src = backed_up
    (src / "a.txt").write_bytes(b"ALPHA\n")
    faults.fail(src / "a.txt", calls={2})
    q = tmp_path / "q"
    assert run("check", "--source", src, "--target", target, "--repair-differs", "--quarantine-dir", q) == 3
    name, text = _last_log(target)
    assert "REPAIR FAILED" in text
    assert tmp_leftovers(src) == []


def test_error_while_extracting_leaves_no_tmp(run, backed_up, target, faults, tmp_path, monkeypatch):
    src = backed_up
    monkeypatch.setattr(fileio, "CHUNK_SIZE", 256)
    real_read = zipfile.ZipExtFile.read
    calls = {"n": 0}

    def failing_read(self, n=-1):
        calls["n"] += 1
        if calls["n"] == 2:
            raise zlib.error("injected")
        return real_read(self, n)

    monkeypatch.setattr(zipfile.ZipExtFile, "read", failing_read)
    faults.fail(src / "sub/deeper/c.bin", calls={1})
    before = tree(src)
    assert run("check", "--source", src, "--target", target, "--repair", "--quarantine-dir", tmp_path / "q") == 3
    assert tree(src) == before
    assert tmp_leftovers(src) == []
    name, text = _last_log(target)
    assert "BACKUP DAMAGED" in text


def test_replace_failure_moves_original_back(run, backed_up, target, tmp_path, monkeypatch):
    src = backed_up
    (src / "a.txt").write_bytes(b"ALPHA\n")
    real_replace = checkmod.os.replace

    def failing_replace(a, b):
        if str(a).endswith(".zincback-tmp"):
            raise OSError(errno.EACCES, "Permission denied (injected)")
        return real_replace(a, b)

    monkeypatch.setattr(checkmod.os, "replace", failing_replace)
    assert run("check", "--source", src, "--target", target, "--repair-differs", "--quarantine-dir", tmp_path / "q") == 3
    assert (src / "a.txt").read_bytes() == b"ALPHA\n"
    assert tmp_leftovers(src) == []


def test_quarantine_inside_source_is_refused(run, backed_up, target, capsys):
    src = backed_up
    assert run("check", "--source", src, "--target", target, "--repair", "--quarantine-dir", src / "q") == 1
    assert "inside the source" in capsys.readouterr().err


def test_check_api_directly(backed_up, target):
    result = checkmod.run_check(backed_up, target, "2026-01-01_00-00-00")
    assert result.ok == 4 and result.exit_code == 0
