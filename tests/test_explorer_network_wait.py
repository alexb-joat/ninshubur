# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur explore run`` waits for the network before its cycle (18 Dec).

A laptop's timer fires the missed run as the machine wakes, before Wi-Fi is back. The run then ended "offline" on its
first request and the hour's pages were lost: 10 of 115 runs over 11 to 18 Dec, each with the daemon fetching again
5 to 99 s after the halt. The run now asks the cycle's own check (nothing is sent) for up to two minutes first.
"""
from __future__ import annotations

import pytest

from ninshubur import heartbeat
from ninshubur.__main__ import main
from ninshubur.explorer import cli as explorer_cli
from ninshubur.explorer import cycle
from ninshubur.logs import read_jsonl
from tests.conftest import NOW, write_config, write_profiles


class Clock:
    """A clock that only a sleep moves, and the sleeps it was asked for."""

    def __init__(self):
        self.t, self.slept = 1000.0, []

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s


def answers(*seq: bool):
    """An ``online`` check that gives ``seq`` in turn, then its last answer for good; ``asked`` counts the calls."""
    left = list(seq)

    def online() -> bool:
        online.asked += 1
        return left.pop(0) if len(left) > 1 else left[0]
    online.asked = 0
    return online


def wait(online, clock, wait_s=120.0, every_s=10.0):
    return explorer_cli.wait_for_network(online, wait_s=wait_s, every_s=every_s, sleep=clock.sleep, clock=clock)


def test_a_machine_that_is_online_does_not_wait():
    clock, online = Clock(), answers(True)
    assert wait(online, clock) == 0.0
    assert clock.slept == [] and online.asked == 1


def test_the_wait_ends_as_soon_as_the_network_is_back():
    clock, online = Clock(), answers(False, False, False, True)
    assert wait(online, clock) == 30.0
    assert clock.slept == [10.0, 10.0, 10.0]


def test_the_wait_gives_up_after_its_limit():
    clock, online = Clock(), answers(False)
    assert wait(online, clock) is None
    assert sum(clock.slept) == 120.0 and online.asked == 13


def test_a_slow_check_counts_toward_the_limit():
    clock = Clock()

    def online() -> bool:
        clock.t += 50.0  # a lookup that hangs while Wi-Fi associates
        return False
    assert wait(online, clock) is None
    assert clock.t - 1000.0 <= 120.0 + 50.0 and len(clock.slept) <= 2


def test_no_check_or_no_limit_means_no_wait():
    clock, online = Clock(), answers(False)
    assert wait(None, clock) == 0.0
    assert wait(online, clock, wait_s=0.0) == 0.0
    assert clock.slept == [] and online.asked == 0


# -- the command ------------------------------------------------------------------------------------------------------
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


def setup(monkeypatch, online, report):
    clock, ran = Clock(), []

    async def run(gate, sandbox, limit, **kw):
        ran.append(clock.t)
        return report
    monkeypatch.setattr("ninshubur.explorer.cycle.run_cycle", run)
    monkeypatch.setattr("ninshubur.explorer.sandbox.Sandbox.unavailable", lambda self: None)
    monkeypatch.setattr("ninshubur.explorer.cli._online", lambda app: online)
    monkeypatch.setattr("ninshubur.explorer.cli.NETWORK_WAIT_S", 120.0)
    monkeypatch.setattr("ninshubur.explorer.cli._sleep", clock.sleep)
    monkeypatch.setattr("ninshubur.explorer.cli._clock", clock)
    return clock, ran


def events(home):
    return [r for r in read_jsonl(home / "explorer" / "logs" / "explorer.jsonl") if r.get("event") in ("online", "offline")]


def test_a_run_that_starts_offline_waits_and_then_reads(cli, home, monkeypatch):
    cli("explore", "offer", "https://ex.org/a")
    page = cycle.Line(url="https://ex.org/a", code="ok", status=200)
    clock, ran = setup(monkeypatch, answers(False, False, True), cycle.CycleReport(lines=[page]))
    code, out = cli("explore", "run")
    assert code == 0
    assert clock.slept == [10.0, 10.0] and ran == [1020.0]  # the cycle ran once, after the wait
    assert "no network at the start; it came back after 20 s" in out
    assert [(e["event"], e.get("waited_s")) for e in events(home)] == [("online", 20)]
    (b,) = [b for b in heartbeat.read(home, 0, 4_000_000_000) if b["who"] == "explorer"]
    assert b["worked"] is True and b["online"] is None


def test_a_run_still_offline_after_the_wait_ends_as_before(cli, home, monkeypatch):
    cli("explore", "offer", "https://ex.org/a")
    clock, ran = setup(monkeypatch, answers(False), cycle.CycleReport(halted=cycle.OFFLINE))
    code, out = cli("explore", "run")
    assert code == 0 and len(ran) == 1 and sum(clock.slept) == 120.0
    assert "came back" not in out
    (b,) = [b for b in heartbeat.read(home, 0, 4_000_000_000) if b["who"] == "explorer"]
    assert (b["worked"], b["online"], b["why"]) == (False, False, "offline")


def test_a_run_that_starts_online_says_nothing_about_the_network(cli, home, monkeypatch):
    cli("explore", "offer", "https://ex.org/a")
    clock, ran = setup(monkeypatch, answers(True), cycle.CycleReport())
    code, out = cli("explore", "run")
    assert code == 0 and clock.slept == [] and len(ran) == 1
    assert "network" not in out and events(home) == []


def test_a_dry_run_does_not_wait(cli, home, monkeypatch):
    cli("explore", "offer", "https://ex.org/a")
    online = answers(False)
    clock, ran = setup(monkeypatch, online, cycle.CycleReport())
    code, out = cli("explore", "run", "--dry-run")
    assert code == 0 and clock.slept == [] and online.asked == 0 and ran == []
