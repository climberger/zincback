from __future__ import annotations

import subprocess
import sys

import pytest

from zincback import __version__
from zincback.cli import main

from conftest import chains, make_files, tree, zip_names, zips


def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == "zincback %s" % __version__


def test_usage_error_exit_2(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["backup", "--source", "x"])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2


def test_exit_codes_0_1_3(run, src, target, faults):
    assert run("backup", "--source", src, "--target", target, "--full") == 0
    assert run("restore", "--target", target, "--into", src) == 1  # not empty
    make_files(src, {"n.txt": b"n"})
    faults.fail(src / "n.txt")
    assert run("backup", "--source", src, "--target", target) == 3


def test_python_m_zincback():
    out = subprocess.run(
        [sys.executable, "-m", "zincback", "--version"], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "zincback %s" % __version__


def test_spaces_and_non_ascii_paths(run, tmp_path):
    src = tmp_path / "my fotos ä"
    make_files(
        src,
        {
            "Sommer ä/Strand ö.txt": "Grüße".encode("utf-8"),
            "x y/z.bin": b"\x00\x01\x02" * 50,
            "ß.txt": b"sz",
        },
    )
    target = tmp_path / "back up é"
    assert run("backup", "--source", src, "--target", target, "--full") == 0
    make_files(src, {"neu ü/datei €.txt": b"neu"})
    assert run("backup", "--source", src, "--target", target) == 0
    [chain] = chains(target)
    z0, z1 = zips(chain)
    assert z0.name.startswith("my fotos ä_000_")
    assert zip_names(z1) == ["my fotos ä/neu ü/datei €.txt"]

    into = tmp_path / "zurück"
    assert run("restore", "--target", target, "--into", into) == 0
    assert tree(into / "my fotos ä") == tree(src)

    assert run("check", "--source", src, "--target", target) == 0
    (src / "ß.txt").unlink()
    assert run("check", "--source", src, "--target", target, "--restore-missing", "ß.*") == 0
    assert (src / "ß.txt").read_bytes() == b"sz"
