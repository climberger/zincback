from __future__ import annotations

import zipfile

import pytest

from zincback import backup as backupmod
from zincback import fileio
from zincback.errors import ZincbackError

from conftest import chains, logs, make_files, random_bytes, tree, zip_names, zips


def test_full_creates_chain_with_all_files(run, src, target):
    assert not target.exists()
    assert run("backup", "--source", src, "--target", target, "--full") == 0
    [chain] = chains(target)
    [z] = zips(chain)
    assert chain.name.startswith("chain_")
    ts = chain.name[len("chain_"):]
    assert z.name == "photos_000_%s.zip" % ts
    assert zip_names(z) == ["photos/a.txt", "photos/sub/b.txt", "photos/sub/deeper/c.bin"]
    with zipfile.ZipFile(str(z)) as zf:
        assert zf.read("photos/sub/deeper/c.bin") == (src / "sub/deeper/c.bin").read_bytes()
        assert all(i.compress_type == zipfile.ZIP_DEFLATED for i in zf.infolist())


def test_increments_hold_only_new_files(run, src, target):
    assert run("backup", "--source", src, "--target", target, "--full") == 0
    make_files(src, {"new1.txt": b"n1", "sub/new2.txt": b"n2"})
    assert run("backup", "--source", src, "--target", target) == 0
    make_files(src, {"sub/deeper/new3.txt": b"n3"})
    assert run("backup", "--source", src, "--target", target) == 0

    [chain] = chains(target)
    z0, z1, z2 = zips(chain)
    assert "_001_" in z1.name and "_002_" in z2.name
    assert zip_names(z1) == ["photos/new1.txt", "photos/sub/new2.txt"]
    assert zip_names(z2) == ["photos/sub/deeper/new3.txt"]


def test_nothing_new_writes_no_zip(run, src, target, capsys):
    run("backup", "--source", src, "--target", target, "--full")
    capsys.readouterr()
    assert run("backup", "--source", src, "--target", target) == 0
    out = capsys.readouterr().out
    [chain] = chains(target)
    [z0] = zips(chain)
    assert "Nothing new since %s." % z0.name in out


def test_dry_run_writes_nothing(run, src, target, capsys):
    assert run("backup", "--source", src, "--target", target, "--full", "--dry-run") == 0
    out = capsys.readouterr().out
    assert chains(target) == []
    assert "photos/sub/deeper/c.bin" in out and "photos/a.txt" in out
    assert "Files: 3" in out

    run("backup", "--source", src, "--target", target, "--full")
    make_files(src, {"x/new.txt": b"new"})
    capsys.readouterr()
    assert run("backup", "--source", src, "--target", target, "--dry-run") == 0
    out = capsys.readouterr().out
    [chain] = chains(target)
    assert len(zips(chain)) == 1
    assert "photos/x/new.txt" in out
    assert "photos/a.txt" not in out
    assert "Files: 1" in out
    assert not list(chain.glob("*.partial"))


def test_backup_without_chain_hints_at_full(run, src, target, capsys):
    target.mkdir()
    assert run("backup", "--source", src, "--target", target) == 1
    err = capsys.readouterr().err
    assert "--full" in err
    assert "Traceback" not in err


def _explorer_zip(path, base, files):
    """A zip like Windows Explorer writes it: with directory entries."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(base + "/", b"")
        dirs = set()
        for rel in files:
            parts = rel.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                d = base + "/" + "/".join(parts[:i]) + "/"
                if d not in dirs:
                    dirs.add(d)
                    zf.writestr(d, b"")
            zf.writestr(base + "/" + rel, files[rel])


def test_handmade_explorer_zip_is_accepted_as_000(run, src, target):
    chain = target / "chain_2025-11-02_00-39-44"
    _explorer_zip(
        chain / "photos_000_2025-11-02_00-39-44.zip",
        "photos",
        {"a.txt": b"alpha\n", "sub/b.txt": b"bravo\n" * 100},
    )
    assert run("backup", "--source", src, "--target", target) == 0
    z0, z1 = zips(chain)
    assert zip_names(z1) == ["photos/sub/deeper/c.bin"]


def _copy_zip(z, new_path):
    new_path.write_bytes(z.read_bytes())


def test_chain_validation_gap(run, src, target, capsys):
    run("backup", "--source", src, "--target", target, "--full")
    [chain] = chains(target)
    [z0] = zips(chain)
    _copy_zip(z0, chain / z0.name.replace("_000_", "_002_"))
    assert run("backup", "--source", src, "--target", target) == 1
    assert "001 is missing" in capsys.readouterr().err


def test_chain_validation_duplicate(run, src, target, capsys):
    run("backup", "--source", src, "--target", target, "--full")
    [chain] = chains(target)
    [z0] = zips(chain)
    _copy_zip(z0, chain / z0.name.replace("12-00-01", "12-00-59"))
    assert run("backup", "--source", src, "--target", target) == 1
    assert "duplicate" in capsys.readouterr().err


def test_chain_validation_foreign_base(run, src, target, capsys):
    run("backup", "--source", src, "--target", target, "--full")
    [chain] = chains(target)
    [z0] = zips(chain)
    z0.rename(chain / z0.name.replace("photos_", "music_"))
    assert run("backup", "--source", src, "--target", target) == 1
    assert "belongs to music" in capsys.readouterr().err


def test_chain_validation_entries_not_under_base(run, src, target, capsys):
    chain = target / "chain_2025-11-02_00-39-44"
    _explorer_zip(chain / "photos_000_2025-11-02_00-39-44.zip", "other", {"a.txt": b"alpha\n"})
    assert run("backup", "--source", src, "--target", target) == 1
    assert "none under photos/" in capsys.readouterr().err


def test_invalid_zip_name_in_chain(run, src, target, capsys):
    run("backup", "--source", src, "--target", target, "--full")
    [chain] = chains(target)
    (chain / "random.zip").write_bytes(b"x")
    assert run("backup", "--source", src, "--target", target) == 1
    assert "does not match" in capsys.readouterr().err


def test_leftover_partial_warns_but_works(run, src, target, capsys):
    run("backup", "--source", src, "--target", target, "--full")
    [chain] = chains(target)
    (chain / "photos_001_2026-01-01_00-00-00.zip.partial").write_bytes(b"x")
    (chain / "README.txt").write_text("notes")
    make_files(src, {"n.txt": b"n"})
    capsys.readouterr()
    assert run("backup", "--source", src, "--target", target) == 0
    assert "leftover" in capsys.readouterr().err
    assert len(zips(chain)) == 2


def test_full_on_existing_chain_starts_second_chain(run, src, target):
    run("backup", "--source", src, "--target", target, "--full")
    make_files(src, {"n1.txt": b"1"})
    run("backup", "--source", src, "--target", target)
    assert run("backup", "--source", src, "--target", target, "--full") == 0
    first, second = chains(target)
    assert len(zips(first)) == 2
    [s0] = zips(second)
    assert "photos/n1.txt" in zip_names(s0)

    make_files(src, {"n2.txt": b"2"})
    assert run("backup", "--source", src, "--target", target) == 0
    assert len(zips(first)) == 2
    s0, s1 = zips(second)
    assert zip_names(s1) == ["photos/n2.txt"]


def test_target_inside_source_is_refused(run, src, capsys):
    assert run("backup", "--source", src, "--target", src / "bk", "--full") == 1
    assert "inside the source" in capsys.readouterr().err


def test_missing_source(run, tmp_path, target, capsys):
    assert run("backup", "--source", tmp_path / "nope", "--target", target, "--full") == 1
    assert "does not exist" in capsys.readouterr().err


# ---------------------------------------------------------------- safe writing


@pytest.mark.parametrize("full", [True, False])
def test_failure_midway_leaves_nothing(run, src, target, monkeypatch, full):
    if not full:
        run("backup", "--source", src, "--target", target, "--full")
        make_files(src, {"n1.txt": b"1", "n2.txt": b"2", "n3.txt": b"3"})
    before = {c.name: [z.name for z in zips(c)] for c in chains(target)} if target.exists() else {}
    real_add = backupmod.add_file
    calls = {"n": 0}

    def failing_add(zf, path, arc):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError(28, "No space left on device (injected)")
        return real_add(zf, path, arc)

    monkeypatch.setattr(backupmod, "add_file", failing_add)
    args = ["backup", "--source", src, "--target", target] + (["--full"] if full else [])
    assert run(*args) == 1
    after = {c.name: [z.name for z in zips(c)] for c in chains(target)}
    assert after == before
    assert not list(target.rglob("*.partial"))
    assert any(n.endswith("_backup_ERRORS.log") for n in logs(target / "logs"))


def test_interrupt_midway_cleans_up(run, src, target, monkeypatch):
    real_add = backupmod.add_file
    calls = {"n": 0}

    def interrupting_add(zf, path, arc):
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt
        return real_add(zf, path, arc)

    monkeypatch.setattr(backupmod, "add_file", interrupting_add)
    assert run("backup", "--source", src, "--target", target, "--full") == 130
    assert chains(target) == []
    assert not list(target.rglob("*.partial"))


def test_two_runs_in_the_same_second_are_refused(src, target):
    ts = "2026-01-01_00-00-00"
    backupmod.run_backup(src, target, ts, full=True)
    with pytest.raises(ZincbackError, match="already exists"):
        backupmod.run_backup(src, target, ts, full=True)
    [chain] = chains(target)
    assert len(zips(chain)) == 1


# ---------------------------------------------------------------- read check


@pytest.mark.parametrize("bad", ["n1.txt", "n3.txt", "n5.txt"])
def test_unreadable_file_is_skipped_and_retried(run, src, target, faults, capsys, bad):
    run("backup", "--source", src, "--target", target, "--full")
    make_files(src, {"n%d.txt" % i: b"%d" % i for i in range(1, 6)})
    faults.fail(src / bad)
    capsys.readouterr()
    assert run("backup", "--source", src, "--target", target) == 3
    out = capsys.readouterr().out
    assert "photos/" + bad in out
    [chain] = chains(target)
    z0, z1 = zips(chain)
    expected = sorted("photos/n%d.txt" % i for i in range(1, 6) if "n%d.txt" % i != bad)
    assert zip_names(z1) == expected
    [log] = [n for n in logs(target / "logs") if n.endswith("_backup_ERRORS.log")]
    text = (target / "logs" / log).read_text(encoding="utf-8")
    assert "READ ERROR" in text and "photos/" + bad in text

    faults.clear()
    assert run("backup", "--source", src, "--target", target) == 0
    z0, z1, z2 = zips(chain)
    assert zip_names(z2) == ["photos/" + bad]


def test_all_new_files_unreadable_writes_no_zip(run, src, target, faults):
    run("backup", "--source", src, "--target", target, "--full")
    make_files(src, {"n1.txt": b"1", "n2.txt": b"2"})
    faults.fail(src / "n1.txt")
    faults.fail(src / "n2.txt")
    assert run("backup", "--source", src, "--target", target) == 3
    [chain] = chains(target)
    assert len(zips(chain)) == 1
    assert not list(chain.glob("*.partial"))


def test_all_unreadable_with_full_leaves_no_chain(run, src, target, faults):
    for rel in ("a.txt", "sub/b.txt", "sub/deeper/c.bin"):
        faults.fail(src / rel)
    assert run("backup", "--source", src, "--target", target, "--full") == 3
    assert chains(target) == []


@pytest.mark.parametrize("full", [True, False])
def test_fail_fast_stops(run, src, target, faults, capsys, full):
    if not full:
        run("backup", "--source", src, "--target", target, "--full")
        make_files(src, {"n1.txt": b"1", "n2.txt": b"2", "n3.txt": b"3"})
        faults.fail(src / "n2.txt")
    else:
        faults.fail(src / "sub/b.txt")
    capsys.readouterr()
    args = ["backup", "--source", src, "--target", target, "--fail-fast"] + (["--full"] if full else [])
    assert run(*args) == 1
    err = capsys.readouterr().err
    assert "--fail-fast" in err and "Traceback" not in err
    if full:
        assert chains(target) == []
    else:
        [chain] = chains(target)
        assert len(zips(chain)) == 1
    assert not list(target.rglob("*.partial"))
    errors_logs = [n for n in logs(target / "logs") if n.endswith("_backup_ERRORS.log")]
    assert errors_logs
    text = (target / "logs" / errors_logs[-1]).read_text(encoding="utf-8")
    assert "READ ERROR" in text


def test_large_file_uses_check_pass_and_restores(run, src, target, tmp_path, monkeypatch):
    monkeypatch.setattr(backupmod, "MEMORY_THRESHOLD", 1000)
    monkeypatch.setattr(fileio, "CHUNK_SIZE", 777)
    used = {"large": 0}
    real_large = backupmod._add_large

    def spy(zf, path, arc):
        used["large"] += 1
        return real_large(zf, path, arc)

    monkeypatch.setattr(backupmod, "_add_large", spy)
    big = random_bytes(10000, seed=9)
    make_files(src, {"big.bin": big})
    assert run("backup", "--source", src, "--target", target, "--full") == 0
    assert used["large"] == 2  # big.bin and the 3000-byte c.bin
    into = tmp_path / "restored"
    assert run("restore", "--target", target, "--into", into) == 0
    assert tree(into / "photos") == tree(src)


def test_large_file_failing_second_pass_stops_run(run, src, target, faults, monkeypatch, capsys):
    monkeypatch.setattr(backupmod, "MEMORY_THRESHOLD", 1000)
    faults.fail(src / "sub/deeper/c.bin", calls={2})
    assert run("backup", "--source", src, "--target", target, "--full") == 1
    assert "after the check pass" in capsys.readouterr().err
    assert chains(target) == []


def test_dry_run_reports_read_errors(run, src, target, faults, capsys):
    run("backup", "--source", src, "--target", target, "--full")
    make_files(src, {"n1.txt": b"1", "n2.txt": b"2"})
    faults.fail(src / "n1.txt")
    capsys.readouterr()
    assert run("backup", "--source", src, "--target", target, "--dry-run") == 3
    out = capsys.readouterr().out
    assert "photos/n1.txt" in out and "photos/n2.txt" in out
    [chain] = chains(target)
    assert len(zips(chain)) == 1


def test_empty_file_is_packed_with_warning(run, src, target, capsys):
    make_files(src, {"empty.txt": b""})
    assert run("backup", "--source", src, "--target", target, "--full") == 0
    out = capsys.readouterr().out
    assert "Empty files (1" in out and "photos/empty.txt" in out
    [chain] = chains(target)
    [z0] = zips(chain)
    assert "photos/empty.txt" in zip_names(z0)
    [log] = logs(target / "logs")
    assert not log.endswith("_ERRORS.log")
    assert "EMPTY" in (target / "logs" / log).read_text(encoding="utf-8")


# ---------------------------------------------------------------- log


def _single_new_log(log_dir, before):
    [name] = sorted(set(logs(log_dir)) - set(before))
    return name, (log_dir / name).read_text(encoding="utf-8")


def test_log_for_every_kind_of_run(run, src, target, tmp_path):
    log_dir = target / "logs"
    run("backup", "--source", src, "--target", target, "--full")
    name, text = _single_new_log(log_dir, [])
    assert name.endswith("_backup.log")
    assert text.count(" ADDED ") == 3
    assert "result: photos_000_" in text and "exit 0" in text
    assert "zincback 0.1.0 backup" in text

    before = logs(log_dir)
    run("backup", "--source", src, "--target", target)
    name, text = _single_new_log(log_dir, before)
    assert name.endswith("_backup.log") and "Nothing new" in text and "result: none" in text

    before = logs(log_dir)
    make_files(src, {"n.txt": b"n"})
    run("backup", "--source", src, "--target", target, "--dry-run")
    name, text = _single_new_log(log_dir, before)
    assert "dry run" in text and "WOULD ADD" in text and " ADDED " not in text

    before = logs(log_dir)
    run("backup", "--source", tmp_path / "nope", "--target", target)
    name, text = _single_new_log(log_dir, before)
    assert name.endswith("_backup_ERRORS.log")
    assert "ERROR" in text and "exit 1" in text

    other = tmp_path / "elsewhere"
    run("backup", "--source", src, "--target", target, "--log-dir", other)
    [name] = logs(other)
    assert name.endswith("_backup.log")
    assert "ADDED" in (other / name).read_text(encoding="utf-8")


def test_no_log_folder_created_for_missing_target(run, src, tmp_path):
    target = tmp_path / "typo"
    assert run("restore", "--target", target, "--into", tmp_path / "r") == 1
    assert not target.exists()
