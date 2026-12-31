# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A ``forget`` stopped after its database part: the files may still name the person, and ``status`` says so until the same
``forget`` is run again."""
import json

import pytest

from ninshubur import erase, forget_orders
from ninshubur.__main__ import main
from ninshubur.sinks.ics import IcsSink
from tests.test_erase import env  # noqa: F401 (the fixture)

NAME = "Orla Vantongeren"
NOW = 1_800_000_000.0
SAYS = "`forget person` did not finish"


@pytest.fixture
def handed(env, home):  # noqa: F811
    path = home / "explorer" / "out" / "a.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"id": "x1", "order": "a", "fields": {"note": f"hosted by {NAME}"}}) + "\n", encoding="utf-8")
    return path


def _forget(env, home):  # noqa: F811
    return erase.forget(env.conn, erase.find(env.conn, "person", NAME, home=home), NOW, home=home)


def _status(home, capsys) -> str:
    assert main(["status"]) == 0
    return capsys.readouterr().out


def test_a_forget_stopped_before_the_files_says_so_until_it_is_run_again(env, home, handed, monkeypatch, capsys):  # noqa: F811
    def stopped(*a, **k):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(forget_orders, "apply_files", stopped)
        with pytest.raises(KeyboardInterrupt):
            _forget(env, home)
    assert NAME in handed.read_text(encoding="utf-8")
    out = _status(home, capsys)
    assert SAYS in out and NAME not in out
    assert not [r for r in env.conn.execute("SELECT value FROM meta") if "Vantongeren" in str(r["value"])]
    _forget(env, home)
    assert NAME not in handed.read_text(encoding="utf-8")
    assert SAYS not in _status(home, capsys)


def test_a_forget_that_finishes_leaves_no_note(env, home, handed, capsys):  # noqa: F811
    _forget(env, home)
    assert SAYS not in _status(home, capsys)


def test_a_file_that_could_not_be_rewritten_keeps_the_note(env, home, handed, monkeypatch, capsys):  # noqa: F811
    with monkeypatch.context() as m:
        m.setattr(forget_orders.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("read-only")))
        assert _forget(env, home)["order_files_not_read"]
    assert SAYS in _status(home, capsys)


def test_lifting_the_name_takes_the_note_away(env, home, handed, monkeypatch, capsys):  # noqa: F811
    def stopped(*a, **k):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(forget_orders, "apply_files", stopped)
        with pytest.raises(KeyboardInterrupt):
            _forget(env, home)
    assert SAYS in _status(home, capsys)
    assert erase.lift(env.conn, "person", NAME.upper())
    assert SAYS not in _status(home, capsys)


def test_a_stop_while_the_calendar_is_rewritten_is_said_too(env, home, handed, monkeypatch, capsys):  # noqa: F811
    def stopped(*a, **k):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(IcsSink, "write_all", stopped)
        try:
            assert main(["forget", "person", NAME, "--yes"]) != 0
        except KeyboardInterrupt:
            pass
    assert SAYS in _status(home, capsys)
    assert main(["forget", "person", NAME, "--yes"]) == 0
    assert SAYS not in _status(home, capsys)
