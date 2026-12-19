# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The dead-daemon guardrail: under systemd the daemon pings the watchdog only after a tick that is not a lost cycle, so
20 lost ticks in a row (or a daemon that hangs and beats nothing) end with systemd killing and restarting it."""
from __future__ import annotations

import asyncio
import socket
import sys
from pathlib import Path

import pytest

from ninshubur import heartbeat, schedule, sdnotify
from tests.test_heartbeat import ONE_TICK, _daemon_env, _tick

ROOT = Path(__file__).parents[1]
needs_unix = pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="no AF_UNIX sockets here")


# -- the notify protocol -----------------------------------------------------------------------------------------------
@needs_unix
def test_a_message_reaches_the_socket_systemd_names(tmp_path, monkeypatch):
    path = tmp_path / "notify"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as srv:
        srv.bind(str(path))
        monkeypatch.setenv("NOTIFY_SOCKET", str(path))
        assert sdnotify.notify("WATCHDOG=1") is True
        assert srv.recv(64) == b"WATCHDOG=1"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="abstract sockets are Linux only")
def test_an_abstract_socket_name_is_reached_too(monkeypatch):
    name = f"ninshubur-test-{id(monkeypatch)}"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as srv:
        srv.bind("\0" + name)
        monkeypatch.setenv("NOTIFY_SOCKET", "@" + name)
        assert sdnotify.notify("WATCHDOG=1") is True
        assert srv.recv(64) == b"WATCHDOG=1"


def test_outside_systemd_nothing_is_sent_and_nothing_fails(monkeypatch, tmp_path):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert sdnotify.notify("WATCHDOG=1") is False
    monkeypatch.setenv("NOTIFY_SOCKET", str(tmp_path / "gone"))  # a socket that is not there: no exception
    assert sdnotify.notify("WATCHDOG=1") is False


# -- which ticks feed the watchdog -------------------------------------------------------------------------------------
@pytest.mark.parametrize("due, worked, why, fed", [
    (True, True, "", True),              # worked
    (False, False, "", True),            # nothing due: not a cycle
    (False, False, "stop_file", True),   # the STOP file: fetching stopped on purpose
    (True, False, "offline", True),      # the machine's network, not the daemon
    (True, False, "crawl_busy", True),   # a manual run holds the crawl; a restart would not free it
    (True, False, "tick_error:operationalerror", False),
    (True, False, "crawl_stalled", False),
    (False, False, "tick_error:configerror", False),  # failed before it knew what was due
    (True, True, "tick_error:runtimeerror", True),    # crawled, then a later step failed: the crawl worked
])
def test_only_a_lost_cycle_keeps_the_watchdog_hungry(due, worked, why, fed):
    assert schedule.feeds_watchdog(due=due, worked=worked, why=why) is fed


def _pings(monkeypatch) -> list[str]:
    sent: list[str] = []
    monkeypatch.setattr(sdnotify, "notify", lambda msg: sent.append(msg) or True)
    return sent


def test_a_tick_that_worked_pings_the_watchdog(home, monkeypatch):
    sent = _pings(monkeypatch)
    _tick(_daemon_env(home))
    assert sent.count("WATCHDOG=1") == 1


def test_an_offline_tick_pings_the_watchdog(home, monkeypatch):
    sent = _pings(monkeypatch)
    env = _daemon_env(home)
    env.scheduler.reachable = lambda host: False
    _tick(env)
    assert sent.count("WATCHDOG=1") == 1


def test_a_failing_tick_does_not_ping_the_watchdog(home, monkeypatch):
    sent = _pings(monkeypatch)
    env = _daemon_env(home)
    stop = asyncio.Event()
    real = heartbeat.beat

    def beat_then_stop(*a, **k):
        real(*a, **k)
        stop.set()

    def boom(**_):  # fails before the tick knows what is due, so it crawls nothing
        raise RuntimeError("x")
    monkeypatch.setattr(env.scheduler, "due", boom)
    monkeypatch.setattr(heartbeat, "beat", beat_then_stop)
    asyncio.run(asyncio.wait_for(env.scheduler.daemon(stop=stop, tick_s=ONE_TICK), 20))
    assert "WATCHDOG=1" not in sent


# -- how long the watchdog waits ---------------------------------------------------------------------------------------
def test_the_wait_is_twenty_ticks():
    assert schedule.WATCHDOG_LOST_TICKS == 20
    assert schedule.watchdog_usec(30.0) == 600_000_000


def test_a_daemon_under_the_unit_s_600_seconds_at_the_default_tick_sends_no_new_wait(home, monkeypatch):
    sent = _pings(monkeypatch)
    monkeypatch.setenv("WATCHDOG_USEC", "600000000")
    assert schedule.watchdog_retune(30.0) is None
    assert not [m for m in sent if m.startswith("WATCHDOG_USEC=")]


def test_another_tick_moves_the_wait_to_twenty_of_its_ticks(monkeypatch):
    sent = _pings(monkeypatch)
    monkeypatch.setenv("WATCHDOG_USEC", "600000000")
    assert schedule.watchdog_retune(10.0) == "WATCHDOG_USEC=200000000"
    assert sent == ["WATCHDOG_USEC=200000000"]


def test_without_a_watchdog_the_wait_is_left_alone(monkeypatch):
    sent = _pings(monkeypatch)
    monkeypatch.delenv("WATCHDOG_USEC", raising=False)
    assert schedule.watchdog_retune(10.0) is None and sent == []


# -- the unit ----------------------------------------------------------------------------------------------------------
def test_the_linux_unit_kills_a_daemon_that_misses_twenty_ticks_and_starts_it_again():
    lines = set((ROOT / "deploy/linux/install.sh").read_text(encoding="utf-8").splitlines())
    assert {"WatchdogSec=600", "NotifyAccess=main", "Restart=on-failure"} <= lines
    assert "Environment=PYTHONFAULTHANDLER=1" in lines  # the kill prints where each thread was stuck, to the journal
