# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A ``.env`` that can't be read never keeps ``stop`` from stopping; ``resume`` starts no more than was asked."""
import os

import pytest

from ninshubur.__main__ import main

POSIX_USER = os.name == "posix" and os.geteuid() != 0


def _latin1(env):
    env.write_bytes("NINSHUBUR_HOME=/x/é\n".encode("cp1252"))


def _utf16(env):
    env.write_bytes("NINSHUBUR_HOME=/x\n".encode("utf-16"))


def _nul(env):
    env.write_bytes(b"NINSHUBUR_HOME=/x\x00y\n")


def _locked(env):
    env.write_text("NINSHUBUR_HOME=/x\n", encoding="utf-8")
    env.chmod(0)


def _shut_folder(env):
    env.write_text("NINSHUBUR_HOME=/x\n", encoding="utf-8")
    env.parent.chmod(0o600)  # may be listed, may not be searched


BROKEN = {"latin-1": _latin1, "utf-16": _utf16, "nul byte": _nul, "mode 000": _locked, "folder": _shut_folder}
NEEDS_POSIX = {"mode 000", "folder"}


@pytest.fixture
def places(tmp_path, monkeypatch):
    """(the project folder you stand in, the default data folder)"""
    for k in list(os.environ):
        if k.startswith("NINSHUBUR_"):
            monkeypatch.delenv(k)
    here, user = tmp_path / "project", tmp_path / "user"
    here.mkdir()
    user.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("USERPROFILE", str(user))
    monkeypatch.chdir(here)
    before = dict(os.environ)
    yield here, user / ".ninshubur"
    here.chmod(0o700)
    for k in set(os.environ) - set(before):
        del os.environ[k]


@pytest.fixture(params=BROKEN)
def broken(request, places):
    if request.param in NEEDS_POSIX and not POSIX_USER:
        pytest.skip("needs file modes that hold")
    BROKEN[request.param](places[0] / ".env")
    return places


def test_stop_stops_the_known_folder_and_says_the_env_file_may_name_another(broken, capsys):
    _, default = broken
    assert main(["stop", "testing"]) == 3
    assert (default / "STOP").is_file()
    out = capsys.readouterr()
    assert "stopped" in out.out
    assert "cannot read" in out.err and "may name another data folder" in out.err
    assert "NINSHUBUR_HOME=" in out.err and "ninshubur stop" in out.err


def test_stop_beside_a_broken_env_file_stops_the_folder_of_the_shell(broken, tmp_path, monkeypatch, capsys):
    _, default = broken
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path / "real"))
    assert main(["stop"]) == 0
    assert (tmp_path / "real" / "STOP").is_file() and not default.exists()
    assert "warning:" in capsys.readouterr().err


def test_resume_starts_nothing_when_the_folder_is_unsure(broken, capsys):
    _, default = broken
    default.mkdir()
    (default / "STOP").write_text("{}", encoding="utf-8")
    assert main(["resume"]) == 3
    assert (default / "STOP").is_file()
    err = capsys.readouterr().err
    assert "NINSHUBUR_HOME=" in err and "ninshubur resume" in err


@pytest.mark.parametrize("words", ["health", "uptime", "score --no-store", "uptime-backfill", "order list", "order log", "recipe list"])
def test_reading_commands_warn_and_go_on(broken, words, capsys):
    plain_code = main(words.split())
    err = capsys.readouterr().err
    assert "warning:" in err and "cannot read" in err and "refusing" not in err
    assert plain_code in (0, 1, 2)


@pytest.mark.parametrize("words", ["serve", "health --no-daemon", "uptime-backfill --write", "order pause x", "recipe retire x"])
def test_commands_that_change_something_still_refuse(broken, words, monkeypatch, capsys):
    monkeypatch.setattr("ninshubur.web.run", lambda port: pytest.fail("the page was started"))
    assert main(words.split()) == 3
    assert "refusing to run" in capsys.readouterr().err


def test_stop_says_when_the_named_folder_cannot_be_written(places, capsys):
    here, _ = places
    (here / "afile").write_text("", encoding="utf-8")
    (here / ".env").write_text(f"NINSHUBUR_HOME={here / 'afile'}\n", encoding="utf-8")
    (here / ".env").chmod(0o600)
    assert main(["stop"]) == 3
    out = capsys.readouterr()
    assert "stopped:" not in out.out and "NOT stopped" in out.err and str(here / "afile") in out.err


def test_stop_and_resume_name_the_folder_they_acted_on(places, tmp_path, capsys):
    here, default = places
    (here / ".env").write_text(f"NINSHUBUR_HOME={tmp_path / 'mine'}\n", encoding="utf-8")
    (here / ".env").chmod(0o600)
    for words in (["stop"], ["stop"], ["resume", "--dry-run"], ["resume"], ["resume"]):
        assert main(words) == 0
        out = capsys.readouterr().out
        assert f"data folder: {tmp_path / 'mine'}\n" in out, words
        assert "was not touched" not in out  # there is no default folder here


def test_stop_says_that_the_default_folder_was_not_touched(places, tmp_path, monkeypatch, capsys):
    _, default = places
    default.mkdir()
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path / "mine"))
    assert main(["stop"]) == 0
    lines = [x for x in capsys.readouterr().out.splitlines() if "was not touched" in x]
    assert len(lines) == 1 and str(default) in lines[0] and "NINSHUBUR_HOME=" in lines[0] and "ninshubur stop" in lines[0]
    assert not (default / "STOP").exists()


def test_stop_in_the_default_folder_says_nothing_of_another(places, monkeypatch, capsys):
    _, default = places
    default.mkdir()
    monkeypatch.setenv("NINSHUBUR_HOME", str(default) + os.sep)
    assert main(["stop"]) == 0
    out = capsys.readouterr().out
    assert f"data folder: {default}\n" in out and "was not touched" not in out
