# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur health`` when the daemon has stopped: said after half an hour awake, never for sleep, a start or a folder no daemon ran in."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time

import pytest

from ninshubur import clockwatch, control, health, heartbeat
from ninshubur.__main__ import main
from ninshubur.db import connect

NOW = 1_800_000_000.0
H = 3600.0


class Machine:
    """A made-up computer: which start it is, and how long it has been awake since."""

    def __init__(self, monkeypatch):
        self.now, self.boot, self.awake = NOW, "boot-1", 5 * H
        monkeypatch.setattr(control, "awake_clock", lambda now: (self.boot, self.awake))

    def runs(self, seconds):
        self.now += seconds
        self.awake += seconds

    def sleeps(self, seconds):
        self.now += seconds

    def restarts(self, off):
        self.now += off
        self.boot, self.awake = self.boot + "x", 0.0

    def tick(self, home, tick_s=30.0):
        control.write_heartbeat(home, tick_s, now=self.now)
        heartbeat.beat(home, "daemon", now=self.now, due=False, worked=False, period_s=tick_s, online=True)


@pytest.fixture
def pc(monkeypatch):
    return Machine(monkeypatch)


def ended_by_signal(home):
    """What SIGTERM leaves: the signal's own handler wrote to the file the daemon had opened for it."""
    control.stop_mark(home, os.getpid()).write_text("Current thread\n", encoding="utf-8")


def said(home, now):
    return [r for r in health.check(home, now).why if r.code == "daemon_stopped"]


def test_a_daemon_that_stopped_is_said_with_since_when_and_what_to_type(home, pc):
    pc.tick(home)
    pc.runs(H)
    h = health.check(home, pc.now)
    (r,) = h.why
    assert (h.state, r.code, r.since) == ("degraded", "daemon_stopped", NOW)
    assert "60 minutes" in r.text and "`ninshubur run --daemon`" in r.text
    pc.runs(47 * H)
    assert "48 hours" in said(home, pc.now)[0].text


def test_a_running_a_restarted_and_a_slow_daemon_are_not_said(home, pc):
    pc.tick(home)
    for silent in (30, 600, 1200, health.STOPPED_AWAKE_S):  # the watchdog kills a hung daemon after 600 s, and it starts again
        pc.runs(silent)
        assert said(home, pc.now) == []
        pc.tick(home)
    pc.tick(home, tick_s=3000.0)
    pc.runs(2 * H)
    assert said(home, pc.now) == []
    pc.runs(H)
    assert len(said(home, pc.now)) == 1


def test_a_laptop_that_slept_is_not_said_before_the_first_tick_after_it(home, pc):
    pc.tick(home)
    pc.runs(20)
    pc.sleeps(8 * H)
    assert said(home, pc.now) == []
    pc.runs(health.STOPPED_AWAKE_S)  # but no tick came
    assert len(said(home, pc.now)) == 1


def test_a_laptop_that_was_off_has_the_limit_again_after_its_start(home, pc):
    pc.tick(home)
    pc.restarts(off=3 * 24 * H)
    pc.runs(health.STOPPED_AWAKE_S)
    assert said(home, pc.now) == []
    pc.runs(60)
    assert [r.since for r in said(home, pc.now)] == [NOW]


def test_a_system_that_does_not_name_its_starts_still_gets_the_limit(home, pc):
    pc.boot = ""
    pc.tick(home)
    pc.now, pc.awake = pc.now + 9 * H, 100.0  # off, and just started
    assert said(home, pc.now) == []
    pc.runs(H)
    assert len(said(home, pc.now)) == 1


def test_a_clock_that_moves_is_not_silence_and_hides_none(home, pc):
    pc.tick(home)
    pc.now += 400 * 24 * H
    assert said(home, pc.now) == []
    pc.tick(home)  # its last word is dated a year ahead
    pc.now -= 400 * 24 * H
    assert said(home, pc.now) == []
    pc.runs(H)
    assert [r.since for r in said(home, pc.now)] == [pc.now - H]


def test_a_folder_in_which_no_daemon_ran_is_ok(home, pc):
    assert health.check(home, pc.now).state == "ok"
    connect(home).close()
    heartbeat.explorer_beat(home, now=NOW, due=False, worked=False)
    pc.runs(48 * H)
    assert said(home, pc.now) == []


def test_a_daemon_that_was_ended_with_ctrl_c_is_not_missed(home, pc, monkeypatch, capsys):
    async def ticks_once(self, **_):
        pc.tick(home)
        raise KeyboardInterrupt
    monkeypatch.setattr("ninshubur.schedule.Scheduler.daemon", ticks_once)
    assert main(["run", "--daemon"]) == 0
    pc.runs(48 * H)
    assert said(home, pc.now) == []
    pc.tick(home)  # started again, and died this time
    pc.runs(H)
    assert len(said(home, pc.now)) == 1


def test_ending_one_daemon_leaves_the_word_of_another(home, pc):
    pc.tick(home)
    path = control.heartbeat_path(home)
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "pid": 1}), encoding="utf-8")
    control.end_heartbeat(home)
    assert control.read_heartbeat(home)["ended"] is None


def test_a_heartbeat_of_an_older_version_says_nothing_until_the_daemon_starts_again(home, pc):
    """It may have been ended with Ctrl-C, which left no mark then."""
    path = control.heartbeat_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"at": NOW - 40 * 24 * H, "tick_s": 30.0, "pid": 1}), encoding="utf-8")
    pc.runs(48 * H)
    assert said(home, pc.now) == []
    control.daemon_starts(home, now=pc.now)  # the update's first start, which fails
    pc.runs(H)
    assert len(said(home, pc.now)) == 1


def test_a_full_disk_and_a_stop_file_keep_it_quiet(home, pc, monkeypatch):
    """A daemon on a full disk is there and can't write its heartbeat: `cannot_store` says what is wrong."""
    pc.tick(home)
    pc.runs(H)
    with monkeypatch.context() as m:
        m.setattr(health, "TICK_CRAWL_BYTES", 1 << 62)
        assert [r.code for r in health.check(home, pc.now).why] == ["cannot_store"]
    control.stop(home, "away", by="alex", now=pc.now)
    assert [r.code for r in health.check(home, pc.now).why] == ["stop_file"]


def test_a_dead_daemon_is_not_said_to_go_on_by_itself(home, pc):
    conn = connect(home)
    clockwatch.save(conn, clockwatch.State(NOW - 9 * 24 * H, NOW, hold=300.0, jump=9 * 24 * H, jumped_at=NOW))
    conn.commit()
    conn.close()
    pc.tick(home)
    assert [r.code for r in health.check(home, pc.now).why] == ["clock_jump"]
    pc.runs(H)
    assert [r.code for r in health.check(home, pc.now).why] == ["daemon_stopped"]


def test_a_daemon_that_hangs_is_not_called_gone(home, pc, monkeypatch):
    pc.tick(home)
    pc.runs(H)
    monkeypatch.setattr("ninshubur.live.supported", lambda: True)
    monkeypatch.setattr("ninshubur.live._answers", lambda path: True)
    (r,) = said(home, pc.now)
    assert "hangs" in r.text and "has stopped" not in r.text


def test_the_command_is_the_installed_service_only_for_its_own_folder(home, pc, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    unit = tmp_path / "cfg" / "systemd" / "user" / "ninshubur.service"
    unit.parent.mkdir(parents=True)
    pc.tick(home)
    pc.runs(H)
    unit.write_text(f"[Service]\nEnvironment=NINSHUBUR_HOME={home}\n", encoding="utf-8")
    assert "`systemctl --user restart ninshubur`" in said(home, pc.now)[0].text
    unit.write_text(f"[Service]\nEnvironment=NINSHUBUR_HOME={home}-other\n", encoding="utf-8")
    assert "`ninshubur run --daemon`" in said(home, pc.now)[0].text


def test_the_real_clock_and_the_real_daemon_leave_what_the_rule_reads(home):
    from tests.conftest import Env, write_config
    write_config(home, {})
    env = Env(home, {})
    env.scheduler.now = time.time

    async def one_tick():
        stop = asyncio.Event()
        task = asyncio.ensure_future(env.scheduler._daemon(stop=stop, tick_s=0.05))
        await asyncio.sleep(0.3)
        stop.set()
        await task
    asyncio.run(one_tick())
    beat = control.read_heartbeat(home)
    boot, awake = control.awake_clock(time.time())
    assert beat["boot_id"] == boot and 0 <= awake - beat["awake_s"] < 60
    assert control.awake_clock(NOW - 10 * 365 * 24 * H) is None
    assert said(home, time.time()) == []


# -- stopped on purpose ------------------------------------------------------------------------------------------------
def test_a_stop_on_purpose_is_quiet_until_the_computer_starts_again(home, pc):
    pc.tick(home)
    ended_by_signal(home)
    pc.runs(48 * H)
    assert said(home, pc.now) == []
    pc.restarts(off=H)
    pc.runs(health.STOPPED_AWAKE_S)
    assert said(home, pc.now) == []  # the service may still be on its way
    pc.runs(60)
    assert [r.since for r in said(home, pc.now)] == [NOW]
    control.daemon_starts(home)
    pc.tick(home)  # and back
    assert said(home, pc.now) == []


def test_a_stop_on_purpose_stays_quiet_where_two_starts_look_the_same(home, pc):
    pc.boot = ""
    pc.tick(home)
    ended_by_signal(home)
    pc.now, pc.awake = pc.now + 48 * H, 2 * H
    assert said(home, pc.now) == []


def test_a_new_daemon_takes_the_mark_away(home, pc):
    """`systemctl restart`, or the unit's own Restart=: the old daemon was stopped by a signal, the new one beats, then dies."""
    pc.tick(home)
    ended_by_signal(home)
    control.daemon_starts(home)
    pc.tick(home)
    assert control.read_heartbeat(home)["ended"] is None
    pc.runs(H)
    assert len(said(home, pc.now)) == 1


def test_the_message_names_the_command_that_ends_it(home, pc, capsys):
    pc.tick(home)
    pc.runs(H)
    assert "`ninshubur health --no-daemon`" in said(home, pc.now)[0].text
    assert main(["health", "--no-daemon"]) == 0
    assert "daemon" in capsys.readouterr().out
    pc.restarts(off=H)
    pc.runs(48 * H)
    assert said(home, pc.now) == []
    pc.tick(home)  # a daemon that runs again is watched again
    pc.runs(H)
    assert len(said(home, pc.now)) == 1


def test_no_daemon_in_a_folder_without_one_writes_nothing(home, capsys):
    assert main(["health", "--no-daemon"]) == 0
    assert not control.heartbeat_path(home).exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows ends a process without telling it")
@pytest.mark.parametrize(("name", "mark"), [("SIGTERM", "signal"), ("SIGHUP", "signal"), ("SIGINT", "person"), ("SIGKILL", None)])
def test_the_real_daemon_leaves_the_mark_of_its_signal(home, name, mark):
    from tests.conftest import write_config
    write_config(home, {})
    sig = getattr(signal, name)
    if name != "SIGKILL" and signal.getsignal(sig) == signal.SIG_IGN:
        pytest.skip(f"{name} is ignored here (nohup, a background job), and the daemon would inherit that")
    proc = subprocess.Popen([sys.executable, "-m", "ninshubur", "run", "--daemon"], env={**os.environ, "NINSHUBUR_HOME": str(home)},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        end = time.time() + 30
        while (control.read_heartbeat(home) or {}).get("pid") != proc.pid and time.time() < end:
            time.sleep(0.05)
        proc.send_signal(sig)
        code = proc.wait(timeout=20)
    finally:
        proc.kill()
        proc.wait()
    assert code == (0 if name == "SIGINT" else -sig)  # systemd sees the same end as before
    assert control.read_heartbeat(home)["ended"] == mark


# -- a start that fails, a stop that is quick, two daemons, the demo ---------------------------------------------------
@pytest.mark.parametrize("ended", ["person", "signal"])
def test_a_start_takes_the_mark_away_before_the_config_is_read(home, pc, ended, capsys):
    """`systemctl restart` after a config edit that doesn't load: SIGTERM marked the old daemon, and the new one never beats."""
    pc.tick(home)
    if ended == "signal":
        ended_by_signal(home)
    else:
        control.end_heartbeat(home)
    pc.runs(48 * H)
    (home / "config.yaml").write_text("sources: [", encoding="utf-8")
    monotonic_now = pc.now
    with pytest.MonkeyPatch.context() as m:
        m.setattr(control.time, "time", lambda: monotonic_now)
        assert main(["run", "--daemon"]) == 3
    assert "refusing to run" in capsys.readouterr().err
    assert said(home, pc.now) == []  # the 30 minutes count from the start
    pc.runs(H)
    with pytest.MonkeyPatch.context() as m:  # systemd tries again and again; that is no sign of life
        m.setattr(control.time, "time", lambda: pc.now)
        assert main(["run", "--daemon"]) == 3
    assert [r.since for r in said(home, pc.now)] == [monotonic_now]


def test_a_single_command_leaves_the_mark(home, pc):
    pc.tick(home)
    ended_by_signal(home)
    (home / "config.yaml").write_text("sources: [", encoding="utf-8")
    assert main(["run"]) == 3
    assert control.read_heartbeat(home)["ended"] == "signal"


def daemon(home):
    proc = subprocess.Popen([sys.executable, "-m", "ninshubur", "run", "--daemon"], env={**os.environ, "NINSHUBUR_HOME": str(home)},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    end = time.time() + 30
    while (control.read_heartbeat(home) or {}).get("pid") != proc.pid and time.time() < end:
        time.sleep(0.02)
    return proc


@pytest.mark.skipif(sys.platform == "win32", reason="Windows ends a process without telling it")
def test_sigterm_does_not_wait_for_a_locked_database(home):
    from tests.conftest import write_config
    write_config(home, {})
    connect(home).close()
    code = ("import sqlite3, sys; from pathlib import Path; from ninshubur import control; h = Path(sys.argv[1])\n"
            "with control.mark_stop_signals(h):\n"
            "    control.write_heartbeat(h, 30)\n"
            "    c = sqlite3.connect(h / 'ninshubur.db', timeout=25)\n"
            "    print('waits', flush=True)\n"
            "    c.execute('BEGIN IMMEDIATE')")
    lock = sqlite3.connect(home / "ninshubur.db", isolation_level=None)
    lock.execute("BEGIN IMMEDIATE")
    with subprocess.Popen([sys.executable, "-c", code, str(home)], stdout=subprocess.PIPE, text=True) as proc:
        try:
            assert proc.stdout.readline() == "waits\n"
            time.sleep(0.5)
            began = time.monotonic()
            proc.send_signal(signal.SIGTERM)
            assert proc.wait(timeout=30) == -signal.SIGTERM
            assert time.monotonic() - began < 5
        finally:
            proc.kill()
            lock.close()
    beat = control.read_heartbeat(home)
    assert (beat["pid"], beat["ended"]) == (proc.pid, "signal")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only Linux names a process's command")
def test_a_frozen_daemon_is_not_called_stopped_when_another_owned_the_socket(home):
    from tests.conftest import write_config
    write_config(home, {})
    first = daemon(home)
    second = daemon(home)
    try:
        first.kill()
        first.wait()
        second.send_signal(signal.SIGSTOP)
        path = control.heartbeat_path(home)
        beat = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**beat, "at": beat["at"] - H, "awake_s": beat["awake_s"] - H}), encoding="utf-8")
        assert "hangs" in said(home, time.time())[0].text
    finally:
        second.kill()
        second.wait()
        first.wait()
    assert "has stopped" in said(home, time.time())[0].text


def test_where_a_process_cannot_be_named_the_sentence_leaves_it_open(home, pc, monkeypatch):
    pc.tick(home)
    pc.runs(H)
    monkeypatch.setattr(health, "_daemon_there", lambda home, beat, now: None)
    assert "has stopped or hangs" in said(home, pc.now)[0].text


def test_the_demos_daemon_is_not_missed(home, pc):
    from tests.conftest import Env, write_config
    write_config(home, {})
    env = Env(home, {})
    env.scheduler.now, env.scheduler.ended = (lambda: pc.now), "person"  # as ``demo.Daemon`` sets it

    async def one_tick():
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(0.2, stop.set)
        await env.scheduler._daemon(stop=stop, tick_s=30.0)
    asyncio.run(asyncio.wait_for(one_tick(), 20))
    pc.runs(48 * H)
    assert control.read_heartbeat(home)["pid"] == os.getpid() and said(home, pc.now) == []
