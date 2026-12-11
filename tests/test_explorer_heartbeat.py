# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""``ninshubur explore run`` writes one heartbeat per run: URLs waiting (due), a page read (worked), and why not."""
from __future__ import annotations

import pytest

from ninshubur import heartbeat
from ninshubur.__main__ import main
from ninshubur.explorer import cycle
from tests.conftest import NOW, write_config, write_profiles


@pytest.fixture
def cli(home, capsys, monkeypatch):
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    write_config(home, admit=False)
    write_profiles(home)

    def call(*args: str) -> tuple[int, str]:
        code = main(list(args))
        out = capsys.readouterr()
        return code, out.out + out.err

    return call


def beats(home):
    return [b for b in heartbeat.read(home, 0, 4_000_000_000) if b["who"] == "explorer"]


def fake_cycle(monkeypatch, report):
    async def run(gate, sandbox, limit, **kw):
        return report
    monkeypatch.setattr("ninshubur.explorer.cycle.run_cycle", run)
    monkeypatch.setattr("ninshubur.explorer.sandbox.Sandbox.unavailable", lambda self: None)


def test_a_run_that_read_a_page_beats_worked(cli, home, monkeypatch):
    cli("explore", "offer", "https://ex.org/a")
    fake_cycle(monkeypatch, cycle.CycleReport(lines=[cycle.Line(url="https://ex.org/a", code="ok", status=200)]))
    code, _ = cli("explore", "run")
    assert code == 0
    (b,) = beats(home)
    assert (b["due"], b["worked"], b["why"], b["online"], b["period_s"]) == (True, True, "", None, 3600.0)
    assert b["at"] == NOW


def test_a_run_with_nothing_queued_beats_not_due(cli, home, monkeypatch):
    fake_cycle(monkeypatch, cycle.CycleReport())
    cli("explore", "run")
    (b,) = beats(home)
    assert (b["due"], b["worked"]) == (False, False)


def test_a_run_halted_offline_beats_offline_and_online_false(cli, home, monkeypatch):
    cli("explore", "offer", "https://ex.org/a")
    fake_cycle(monkeypatch, cycle.CycleReport(halted=cycle.OFFLINE))
    code, _ = cli("explore", "run")
    assert code == 0  # waiting for the network is no failure
    (b,) = beats(home)
    assert (b["due"], b["worked"], b["online"], b["why"]) == (True, False, False, "offline")


def test_a_run_halted_by_three_errors_beats_not_worked(cli, home, monkeypatch):
    cli("explore", "offer", "https://ex.org/a")
    lines = [cycle.Line(url=f"https://ex.org/{i}", code="cycle_error:KeyError", error_step="parse") for i in range(3)]
    fake_cycle(monkeypatch, cycle.CycleReport(lines=lines, halted=cycle.TOO_MANY_ERRORS))
    cli("explore", "run")
    (b,) = beats(home)
    assert (b["worked"], b["why"]) == (False, "too_many_errors")


def test_a_run_refused_by_the_stop_file_beats_due_not_worked(cli, home):
    cli("explore", "offer", "https://ex.org/a")
    (home / "explorer" / "STOP").write_text("test")
    code, _ = cli("explore", "run")
    assert code == 2
    (b,) = beats(home)
    assert (b["due"], b["worked"], b["why"]) == (True, False, "stop_file")


def test_a_run_refused_for_want_of_the_sandbox_beats_sandbox(cli, home, monkeypatch):
    monkeypatch.setattr("ninshubur.explorer.sandbox.shutil.which", lambda name: None)
    cli("explore", "offer", "https://ex.org/a")
    cli("explore", "run")
    (b,) = beats(home)
    assert (b["due"], b["worked"], b["why"]) == (True, False, "sandbox")


def test_a_dry_run_beats_nothing(cli, home, monkeypatch):
    monkeypatch.setattr("ninshubur.explorer.sandbox.shutil.which", lambda name: "/usr/bin/bwrap")
    cli("explore", "offer", "https://ex.org/a")
    cli("explore", "run", "--dry-run")
    assert beats(home) == []


@pytest.mark.parametrize("sentence,code", [
    (cycle.OFFLINE, "offline"), (cycle.TOO_MANY_ERRORS, "too_many_errors"), (cycle.NO_BUDGET, "byte_budget"),
    (cycle.NO_SANDBOX, "sandbox"), ("the STOP file exists (/x/STOP)", "stop_file"), ("something new", "halted"), (None, "")])
def test_halt_sentences_become_short_codes(sentence, code):
    assert heartbeat.halt_code(sentence) == code
