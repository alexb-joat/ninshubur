# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A ``.env`` in the current folder that names the data folder names it for every command, the stop switch first of all."""
import argparse
import os
import re
from pathlib import Path

import pytest

import ninshubur
from ninshubur import __main__ as cli_mod
from ninshubur.__main__ import build_parser, main
from ninshubur.home import data_home

OWN_HOME = {("demo",), ("bench",)}  # they build a throwaway folder and read nothing of yours


def commands(parser: argparse.ArgumentParser, path: tuple[str, ...] = (), above: dict | None = None):
    """Every command the parser knows, as (its words, the settings the parser gives it without any argument)."""
    given = {**(above or {}), **{a.dest: a.default for a in parser._actions if a.default is not argparse.SUPPRESS}, **parser._defaults}
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not subs or "fn" in parser._defaults:
        yield path, given
    for a in subs:
        for word, p in a.choices.items():
            yield from commands(p, (*path, word), given)


ALL = dict(commands(build_parser()))


@pytest.fixture
def places(tmp_path, monkeypatch):
    """(the project folder you stand in, the data folder its .env names, the folder used without it)"""
    for k in list(os.environ):
        if k.startswith("NINSHUBUR_") or k == "SAMPLE_KEY":
            monkeypatch.delenv(k)
    here, mine, user = tmp_path / "project", tmp_path / "mydata", tmp_path / "user"
    for d in (here, mine, user):
        d.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("USERPROFILE", str(user))
    monkeypatch.chdir(here)
    write_env(here, f"NINSHUBUR_HOME={mine}\nSAMPLE_KEY=k1\n")
    before = dict(os.environ)
    yield here, mine, user / ".ninshubur"
    for k in set(os.environ) - set(before):  # what a command loaded from the .env must not reach the next test
        del os.environ[k]


def write_env(folder: Path, text: str) -> None:
    (folder / ".env").write_text(text, encoding="utf-8")
    (folder / ".env").chmod(0o600)


def test_the_walk_finds_the_commands():
    assert {("stop",), ("resume",), ("run",), ("serve",), ("recipe", "list"), ("order", "list"), ("explore", "stop"), *OWN_HOME} <= set(ALL)


@pytest.mark.parametrize("words", sorted(ALL), ids=" ".join)
def test_every_command_acts_on_the_folder_the_env_file_names(words, places, monkeypatch):
    _, mine, default = places
    seen = {}

    def probe(args, app):
        seen.update(home=data_home(), app=app.home if app else None, key=os.environ.get("SAMPLE_KEY"))
        return 0

    class Parser:
        def parse_args(self, argv):
            return argparse.Namespace(**{**ALL[words], "fn": probe})

    monkeypatch.setattr(cli_mod, "build_parser", Parser)
    assert main([]) == 0
    if words in OWN_HOME:
        assert seen == {"home": default, "app": None, "key": None}
        return
    assert seen["home"] == mine and seen["app"] in (None, mine)
    assert not default.exists()
    if seen["app"] is None:  # these never needed a key, so the file's keys stay in the file
        assert seen["key"] is None


def test_only_one_place_knows_the_default_folder():
    src = Path(ninshubur.__file__).parent
    found = [str(p.relative_to(src)) for p in sorted(src.rglob("*.py")) if re.search(r"""["']\.ninshubur["']""", p.read_text("utf-8"))]
    assert found == ["home.py"]


def test_stop_stops_the_folder_run_uses(places, capsys):
    _, mine, default = places
    assert main(["stop", "testing"]) == 0
    assert (mine / "STOP").is_file() and not default.exists()
    assert main(["run"]) == 2
    assert "stopped" in capsys.readouterr().err
    assert main(["resume"]) == 0
    assert not (mine / "STOP").exists()


def test_a_real_variable_wins_over_the_env_file(places, tmp_path, monkeypatch):
    _, mine, default = places
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path / "real"))
    assert main(["stop"]) == 0
    assert (tmp_path / "real" / "STOP").is_file() and not (mine / "STOP").exists() and not default.exists()


def test_stop_says_when_it_cannot_know_the_folder(places, capsys):
    here, _, default = places
    (here / ".env").write_bytes("NINSHUBUR_HOME=/x/é\n".encode("cp1252"))
    assert main(["stop"]) == 3
    out = capsys.readouterr()
    assert "stopped" not in out.out and not default.exists()
    assert "Save the file again as UTF-8" in out.err and "set NINSHUBUR_HOME" in out.err


def test_stop_works_beside_a_broken_env_file_when_the_folder_is_known(places, tmp_path, monkeypatch, capsys):
    here, _, _ = places
    (here / ".env").write_bytes("SOME_KEY=hunter2é\n".encode("cp1252"))
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path / "real"))
    assert main(["stop"]) == 0
    assert (tmp_path / "real" / "STOP").is_file()
    err = capsys.readouterr().err
    assert "warning: cannot read" in err and "hunter2" not in err


def test_the_demo_reads_no_env_file(places, tmp_path):
    from ninshubur.demo import _cli
    was = {k: os.environ.get(k) for k in ("NINSHUBUR_HOME", "NINSHUBUR_CONFIG", "NINSHUBUR_PROFILES")}
    try:
        assert _cli(tmp_path / "demo", "status") == 0
        assert "SAMPLE_KEY" not in os.environ
    finally:
        for k, v in was.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
