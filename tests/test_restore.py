from __future__ import annotations

import os
import time

from conftest import chains, corrupt_entry, logs, make_files, random_bytes, tree, zips


def _build_chain(run, src, target):
    run("backup", "--source", src, "--target", target, "--full")
    make_files(src, {"inc1/x.txt": b"x" * 500, "y.txt": b"y"})
    run("backup", "--source", src, "--target", target)
    make_files(src, {"inc2/z.bin": random_bytes(4000, seed=5)})
    run("backup", "--source", src, "--target", target)


def test_restore_reproduces_source(run, src, target, tmp_path, capsys):
    _build_chain(run, src, target)
    into = tmp_path / "restored"
    capsys.readouterr()
    assert run("restore", "--target", target, "--into", into) == 0
    out = capsys.readouterr().out
    assert "Zips: 3, files: 6" in out
    assert tree(into / "photos") == tree(src)
    assert [p.name for p in into.iterdir()] == ["photos"]
    # Modification times come from the zip entries (2-second resolution).
    for rel in ("a.txt", "inc2/z.bin"):
        assert abs(os.path.getmtime(str(into / "photos" / rel)) - os.path.getmtime(str(src / rel))) <= 2
    assert any(n.endswith("_restore.log") for n in logs(target / "logs"))


def test_restore_older_chain(run, src, target, tmp_path):
    run("backup", "--source", src, "--target", target, "--full")
    old = tree(src)
    make_files(src, {"later.txt": b"later"})
    run("backup", "--source", src, "--target", target, "--full")
    first, second = chains(target)
    into = tmp_path / "old"
    assert run("restore", "--target", target, "--into", into, "--chain", first.name) == 0
    assert tree(into / "photos") == old
    into2 = tmp_path / "new"
    assert run("restore", "--target", target, "--into", into2) == 0
    assert tree(into2 / "photos") == tree(src)


def test_restore_refuses_non_empty_into(run, src, target, tmp_path, capsys):
    run("backup", "--source", src, "--target", target, "--full")
    into = tmp_path / "busy"
    make_files(into, {"keep.txt": b"keep"})
    assert run("restore", "--target", target, "--into", into) == 1
    assert "not empty" in capsys.readouterr().err
    assert tree(into) == {"keep.txt": b"keep"}


def test_restore_into_existing_empty_folder(run, src, target, tmp_path):
    run("backup", "--source", src, "--target", target, "--full")
    into = tmp_path / "empty"
    into.mkdir()
    assert run("restore", "--target", target, "--into", into) == 0
    assert tree(into / "photos") == tree(src)


def test_restore_unknown_chain(run, src, target, tmp_path, capsys):
    run("backup", "--source", src, "--target", target, "--full")
    assert run("restore", "--target", target, "--into", tmp_path / "r", "--chain", "chain_2000-01-01_00-00-00") == 1
    assert "not found" in capsys.readouterr().err


def test_corrupted_entry_gives_restore_error(run, src, target, tmp_path, capsys):
    _build_chain(run, src, target)
    [chain] = chains(target)
    z0, z1, z2 = zips(chain)
    corrupt_entry(z0, "photos/sub/deeper/c.bin")
    into = tmp_path / "restored"
    capsys.readouterr()
    assert run("restore", "--target", target, "--into", into) == 3
    out = capsys.readouterr().out
    assert "photos/sub/deeper/c.bin" in out
    restored = tree(into / "photos")
    expected = tree(src)
    del expected["sub/deeper/c.bin"]
    assert restored == expected
    [log] = [n for n in logs(target / "logs") if n.endswith("_restore_ERRORS.log")]
    text = (target / "logs" / log).read_text(encoding="utf-8")
    assert "RESTORE ERROR" in text and z0.name in text
