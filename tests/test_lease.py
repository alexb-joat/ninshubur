# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The lease table (lease.py): who may crawl a source now, shared by every crawler on one data folder.

The clock is held still and moved by hand, and "the heartbeats excuse this stretch" is a function each test passes, so no test
needs a heartbeat file, except the one that checks the default reads them. Two tests start real processes."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from ninshubur import heartbeat
from ninshubur.lease import (
    CRASH_LIMIT,
    EXPIRES_S,
    LEAD,
    MAX_DEADLINE_S,
    SEND_WITHIN_S,
    Claim,
    Lease,
    LeaseUnavailable,
    SqliteTooOld,
    default_excused,
    lease_path,
    source_row,
)
from ninshubur.pace import FUTURE_MAX_S

ROOT = Path(__file__).resolve().parents[1]
NAME = "source:alpha"
DEADLINE = 20.0


class Clock:
    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def now(self) -> float:
        return self.t


def _fake_claim() -> Claim:
    return Claim(NAME, "0" * 32, 0, False)


def crawler(tmp_path, clock, holder, *, excused=None, alive=None, pid=None) -> Lease:
    """A crawler on ``tmp_path``. By default nothing is excused and every pid is alive."""
    return Lease(lease_path(tmp_path), holder, clock.now, excused=excused or (lambda a, b: False),
                 alive=alive or (lambda p: True), pid=pid)


def row(tmp_path, name=NAME):
    conn = sqlite3.connect(lease_path(tmp_path))
    try:
        conn.row_factory = sqlite3.Row
        r = conn.execute("SELECT * FROM lease WHERE name = ?", (name,)).fetchone()
        return None if r is None else dict(r)
    finally:
        conn.close()


def set_row(tmp_path, name=NAME, **cols):
    conn = sqlite3.connect(lease_path(tmp_path))
    try:
        sets = ", ".join(f"{k} = ?" for k in cols)  # the column names are the test's own
        conn.execute(f"UPDATE lease SET {sets} WHERE name = ?", (*cols.values(), name))  # noqa: S608
        conn.commit()
    finally:
        conn.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_the_file_is_made_like_pace_db(tmp_path):
    clock = Clock()
    assert crawler(tmp_path, clock, "ninshubur@1").claim(source_row("alpha"), DEADLINE) is not None
    assert stat.S_IMODE(lease_path(tmp_path).stat().st_mode) == 0o600
    assert stat.S_IMODE(lease_path(tmp_path).parent.stat().st_mode) == 0o700


def test_names_are_plain():
    assert source_row("alpha") == NAME and LEAD == "lead"


def test_a_free_name_is_claimed_once_and_a_good_claim_is_not_taken(tmp_path):
    clock = Clock()
    a, b = crawler(tmp_path, clock, "ninshubur@1"), crawler(tmp_path, clock, "ninshubur@2")
    ca = a.claim(NAME, DEADLINE)
    assert ca is not None and ca.crashes == 0 and not ca.took_over
    before = row(tmp_path)
    clock.t += EXPIRES_S  # exactly 600 s is not "older than 600 s"
    assert b.claim(NAME, DEADLINE) is None
    assert row(tmp_path) == before, "a refused claim writes nothing"
    assert before["holder"] == "ninshubur@1" and before["token"] == ca.token


def test_a_second_claim_of_one_name_by_its_own_holder_is_refused(tmp_path):
    clock = Clock()
    a = crawler(tmp_path, clock, "ninshubur@1")
    assert a.claim(NAME, DEADLINE) is not None
    assert a.claim(NAME, DEADLINE) is None


def test_two_real_processes_never_hold_one_source(tmp_path):
    """Two Python processes claim, hold for a moment and release one name 60 times each, with the real clock. While a process
    holds it, it owns a marker file made with O_EXCL: a second holder at the same moment could not make it."""
    marker = tmp_path / "marker"
    code = ("import os, sys, time\n"
            "from ninshubur.lease import Lease\n"
            "lease = Lease(sys.argv[1], 'ninshubur@' + sys.argv[3], time.time)\n"
            "won = bad = 0\n"
            "for _ in range(60):\n"
            "    claim = lease.claim('source:alpha', 20.0)\n"
            "    if claim is not None:\n"
            "        try:\n"
            "            fd = os.open(sys.argv[2], os.O_WRONLY | os.O_CREAT | os.O_EXCL)\n"
            "            os.close(fd)\n"
            "        except FileExistsError:\n"
            "            bad += 1\n"
            "        else:\n"
            "            time.sleep(0.002)\n"
            "            os.unlink(sys.argv[2])\n"
            "            won += 1\n"
            "        assert lease.release(claim, 'ok').done\n"
            "    time.sleep(0.001)\n"
            "print(won, bad, flush=True)\n")
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    path = lease_path(tmp_path)
    procs = [subprocess.Popen([sys.executable, "-c", code, str(path), str(marker), str(i)], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, env=env, cwd=ROOT) for i in (1, 2)]
    ended = [p.communicate(timeout=120) for p in procs]
    results = [out.split() for out, _ in ended]
    assert all(p.returncode == 0 for p in procs), [(p.returncode, out, err[-600:]) for p, (out, err) in zip(procs, ended, strict=True)]
    won = sum(int(r[0]) for r in results)
    assert sum(int(r[1]) for r in results) == 0, "two processes held the name at one moment"
    assert won >= 10, "the processes did claim it (otherwise the test proves nothing)"
    assert row(tmp_path)["holder"] is None and row(tmp_path)["crashes"] == 0


@pytest.mark.skipif(os.name == "nt", reason="os.kill(pid, 0) ends a process on Windows: there only the age bound decides")
def test_a_claim_of_a_dead_process_is_taken_and_counted(tmp_path):
    """A real process that has ended: its pid is gone, so its claim is taken at once, long before 600 s, and counted."""
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait(timeout=60)
    clock = Clock()
    a = Lease(lease_path(tmp_path), "ninshubur@1", clock.now, pid=dead.pid, excused=lambda s, e: False)
    b = Lease(lease_path(tmp_path), "ninshubur@2", clock.now, excused=lambda s, e: False)
    assert a.claim(NAME, DEADLINE) is not None
    clock.t += 5
    cb = b.claim(NAME, DEADLINE)
    assert cb is not None and cb.took_over and cb.crashes == 1
    r = row(tmp_path)
    assert (r["holder"], r["pid"], r["crashes"], r["last_end"]) == ("ninshubur@2", os.getpid(), 1, "expired")


def test_a_holder_whose_process_is_alive_keeps_a_fresh_claim(tmp_path):
    clock = Clock()
    a = crawler(tmp_path, clock, "ninshubur@1", pid=4242)
    assert a.claim(NAME, DEADLINE) is not None
    clock.t += 5
    c = crawler(tmp_path, clock, "ninshubur@3", alive=lambda p: True)
    assert c.claim(NAME, DEADLINE) is None, "a live holder with a fresh claim is left alone"
    b = crawler(tmp_path, clock, "ninshubur@2", alive=lambda p: p != 4242)
    assert b.claim(NAME, DEADLINE) is not None, "the same claim, once its process is gone, is taken at once"
    assert row(tmp_path)["holder"] == "ninshubur@2"


def test_an_expired_claim_is_taken_after_600_seconds_even_if_its_process_lives(tmp_path):
    clock = Clock()
    a, b = crawler(tmp_path, clock, "ninshubur@1"), crawler(tmp_path, clock, "ninshubur@2")
    assert a.claim(NAME, DEADLINE) is not None
    clock.t += EXPIRES_S + 1
    cb = b.claim(NAME, DEADLINE)
    assert cb is not None and cb.took_over and cb.crashes == 1


def test_a_take_over_waits_out_the_request_deadline(tmp_path):
    clock = Clock()
    a, b = crawler(tmp_path, clock, "ninshubur@1"), crawler(tmp_path, clock, "ninshubur@2")
    assert a.claim(NAME, DEADLINE) is not None
    clock.t += EXPIRES_S + 1
    cb = b.claim(NAME, DEADLINE)
    assert cb is not None
    assert row(tmp_path)["quiet_until"] == clock.t + DEADLINE
    assert not b.may_send(cb), "nothing is sent at the moment of the take-over"
    clock.t += DEADLINE - 1
    assert not b.may_send(cb), "nor a second before the deadline has run out"
    clock.t += 1
    assert b.may_send(cb), "at the deadline the taker may send (its claim is 20 s old, inside the 30)"
    clock.t += SEND_WITHIN_S
    assert not b.may_send(cb), "a claim not renewed for more than 30 s sends nothing"
    assert b.renew(cb) and b.may_send(cb)


def test_the_pause_of_a_take_over_outlives_its_taker(tmp_path):
    """B takes and gives up at once; C claims the free row two seconds later and still waits for the deadline B set."""
    clock = Clock()
    a, b, c = (crawler(tmp_path, clock, f"ninshubur@{i}") for i in (1, 2, 3))
    assert a.claim(NAME, DEADLINE) is not None
    clock.t += EXPIRES_S + 1
    taken_at = clock.t
    cb = b.claim(NAME, DEADLINE)
    assert b.release(cb, "skip").done
    clock.t += 2
    cc = c.claim(NAME, DEADLINE)
    assert cc is not None and not cc.took_over
    assert not c.may_send(cc)
    clock.t = taken_at + DEADLINE
    assert c.may_send(cc)


@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan"), -50, -0.001, 0, 0.0, 60.001, 20000, 20000.0, True, "20", None])
def test_a_deadline_that_is_not_a_finite_number_above_0_and_at_most_60_is_refused(tmp_path, bad):
    """``inf`` would silence the source for ever, 20000 (milliseconds by mistake) for hours, -50 would not pause at all (L3)."""
    a = crawler(tmp_path, Clock(), "ninshubur@1")
    with pytest.raises(ValueError) as e:
        a.claim(NAME, bad)
    assert repr(bad) in str(e.value) and "60" in str(e.value) and "above 0" in str(e.value)
    assert not lease_path(tmp_path).exists(), "refused before the file is touched"


@pytest.mark.parametrize("good", [0.001, 1, 20, 20.0, 59.999, 60, 60.0])
def test_a_deadline_inside_the_range_is_accepted(tmp_path, good):
    assert crawler(tmp_path, Clock(), "ninshubur@1").claim(NAME, good) is not None


def test_a_take_over_with_the_largest_deadline_pauses_that_long(tmp_path):
    clock = Clock()
    a, b = crawler(tmp_path, clock, "ninshubur@1"), crawler(tmp_path, clock, "ninshubur@2")
    assert a.claim(NAME, DEADLINE) is not None
    clock.t += EXPIRES_S + 1
    cb = b.claim(NAME, MAX_DEADLINE_S)
    assert row(tmp_path)["quiet_until"] == clock.t + 60
    clock.t += 59
    b.renew(cb)
    assert not b.may_send(cb)
    clock.t += 1
    assert b.may_send(cb)


def test_a_pause_further_ahead_than_the_largest_deadline_counts_as_passed(tmp_path):
    """A clock stepped back, or a value written by mistake, must not silence a source for good (L3)."""
    clock = Clock()
    a = crawler(tmp_path, clock, "ninshubur@1")
    ca = a.claim(NAME, DEADLINE)
    for ahead, sends in ((MAX_DEADLINE_S, False), (MAX_DEADLINE_S + 0.001, True), (86400.0, True), (float("inf"), True)):
        set_row(tmp_path, quiet_until=clock.t + ahead)
        assert a.may_send(ca) is sends, ahead
    set_row(tmp_path, quiet_until=clock.t + 20)
    assert not a.may_send(ca), "an honest pause of 20 s still holds"


def test_the_pause_survives_a_release_and_a_new_claim_inside_it(tmp_path):
    """The old holder's request may still be in flight, so claiming a free row does not reset or shorten ``quiet_until``."""
    clock = Clock()
    a, b, c = (crawler(tmp_path, clock, f"ninshubur@{i}") for i in (1, 2, 3))
    assert a.claim(NAME, DEADLINE) is not None
    clock.t += EXPIRES_S + 1
    cb = b.claim(NAME, DEADLINE)
    until = row(tmp_path)["quiet_until"]
    assert until == clock.t + DEADLINE
    assert b.release(cb, "ok").done
    clock.t += 5
    cc = c.claim(NAME, 1.0)
    assert cc is not None and not cc.took_over
    assert row(tmp_path)["quiet_until"] == until, "neither reset to now nor shortened by the new claim's own deadline"
    assert not c.may_send(cc)
    clock.t = until
    assert c.may_send(cc), "at the end of the pause (the claim is 15 s old)"


def test_the_process_id_is_read_at_each_claim_not_when_the_object_is_made(tmp_path, monkeypatch):
    """A crawler object made in one process and used in another (a fork) must record the process that claims (L4)."""
    clock = Clock()
    a = Lease(lease_path(tmp_path), "ninshubur@1", clock.now, excused=lambda s, e: False, alive=lambda p: True)
    monkeypatch.setattr(os, "getpid", lambda: 777)
    first = a.claim(NAME, DEADLINE)
    assert first is not None and row(tmp_path)["pid"] == 777
    monkeypatch.setattr(os, "getpid", lambda: 888)
    assert a.release(first, "ok").done
    assert a.claim(NAME, DEADLINE) is not None and row(tmp_path)["pid"] == 888


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_a_forked_child_records_its_own_process_id(tmp_path):
    clock = Clock()
    a = Lease(lease_path(tmp_path), "ninshubur@1", clock.now, excused=lambda s, e: False, alive=lambda p: True)
    child = os.fork()
    if child == 0:  # the child: claim and leave without running the parent's test machinery
        code = 1
        try:
            code = 0 if a.claim(NAME, DEADLINE) is not None else 2
        finally:
            os._exit(code)
    _, status = os.waitpid(child, 0)
    assert os.waitstatus_to_exitcode(status) == 0
    assert row(tmp_path)["pid"] == child != os.getpid()


def test_a_pid_given_to_the_object_is_the_one_recorded(tmp_path):
    clock = Clock()
    a = crawler(tmp_path, clock, "ninshubur@1", pid=4242)
    assert a.claim(NAME, DEADLINE) is not None and row(tmp_path)["pid"] == 4242


def test_a_first_claim_may_send_at_once(tmp_path):
    clock = Clock()
    a = crawler(tmp_path, clock, "ninshubur@1")
    assert a.may_send(a.claim(NAME, DEADLINE))


def test_a_suspend_is_not_a_crash(tmp_path):
    """The machine slept for an hour and the claim ran out. When the heartbeats excuse the stretch from the last renewal to
    the take-over, the take-over adds no crash; when they do not, it adds one."""
    clock = Clock()
    seen = []

    def excused(start, end):
        seen.append((start, end))
        return True

    a = crawler(tmp_path, clock, "ninshubur@1")
    b = crawler(tmp_path, clock, "ninshubur@2", excused=excused)
    assert a.claim(NAME, DEADLINE) is not None
    renewed = clock.t
    clock.t += 3600
    cb = b.claim(NAME, DEADLINE)
    assert cb is not None and cb.took_over and cb.crashes == 0
    assert seen == [(renewed, clock.t)]
    assert row(tmp_path)["last_end"] == "expired", "it is still recorded as a take-over"
    clock.t += 3600
    cc = crawler(tmp_path, clock, "ninshubur@3").claim(NAME, DEADLINE)
    assert cc is not None and cc.crashes == 1


def test_a_suspend_in_the_beats_is_not_a_crash_by_default(tmp_path):
    """The default reads ``heartbeat.excused`` from the data folder: a beat with ``slept_s`` after the last renewal excuses
    the stretch, and the same take-over without that beat counts."""
    clock = Clock()
    a = Lease(lease_path(tmp_path), "ninshubur@1", clock.now, alive=lambda p: True)
    b = Lease(lease_path(tmp_path), "ninshubur@2", clock.now, alive=lambda p: True)
    assert a.claim(NAME, DEADLINE) is not None
    assert a.claim("source:beta", DEADLINE) is not None
    start = clock.t
    clock.t += 3600
    heartbeat.beat(tmp_path, "daemon", now=start + 20, due=False, worked=False, period_s=30.0)
    heartbeat.beat(tmp_path, "daemon", now=clock.t - 1, due=False, worked=False, period_s=30.0, slept_s=3590.0)
    cb = b.claim(NAME, DEADLINE)
    assert cb is not None and cb.took_over and cb.crashes == 0, "10 s awake, the rest suspended"
    # the other row was not renewed for two hours, of which the beats excuse 3590 s: that is a crash
    clock.t += 3600
    cb2 = b.claim("source:beta", DEADLINE)
    assert cb2 is not None and cb2.crashes == 1


def test_a_stretch_with_no_excuse_is_counted_however_short(tmp_path):
    clock = Clock()
    a = Lease(lease_path(tmp_path), "ninshubur@1", clock.now, pid=4242, alive=lambda p: True)
    b = Lease(lease_path(tmp_path), "ninshubur@2", clock.now, alive=lambda p: p != 4242)
    assert a.claim(NAME, DEADLINE) is not None
    clock.t += 3
    cb = b.claim(NAME, DEADLINE)
    assert cb is not None and cb.crashes == 1


T0 = 1_000_000.0  # the renewal of the claim whose take-over the excuse tests judge


def verdict(tmp_path, beats, taken_at, renewed=T0):
    """Write ``beats`` (daemon or explorer, as dicts of ``heartbeat.beat`` arguments) and ask the default excuse about the
    stretch from ``renewed`` to ``taken_at``."""
    for b in beats:
        heartbeat.beat(tmp_path, b.pop("who", "daemon"), due=False, worked=False, period_s=b.pop("period_s", 30.0), **b)
    return default_excused(tmp_path)(renewed, taken_at)


def slept(at, seconds):
    """A beat written at ``at``, the moment the machine woke, after ``seconds`` of suspend."""
    return {"now": at, "slept_s": float(seconds)}


def test_a_suspend_is_excused_when_each_side_of_it_is_inside_one_renewal_period(tmp_path):
    """Renewed, 45 s awake, an hour asleep, 25 s awake, taken. Each side is under 60 s: the two are not added (L1)."""
    wake = T0 + 45 + 3600
    assert verdict(tmp_path, [slept(wake, 3600)], wake + 25) is True


def test_the_two_sides_of_a_suspend_have_one_bound_each_at_60_seconds(tmp_path):
    wake = T0 + 60 + 3600
    assert verdict(tmp_path, [slept(wake, 3600)], wake + 60) is True, "60 s on both sides is a holder that renewed in time"
    assert default_excused(tmp_path)(T0, wake + 61) is False, "61 s awake after waking: the holder should have renewed"
    assert default_excused(tmp_path)(T0 - 1, wake + 60) is False, "61 s awake before the sleep"
    assert default_excused(tmp_path)(T0 - 1, wake + 61) is False


def test_a_long_silence_after_waking_is_a_crash(tmp_path):
    """The machine woke and the holder, which renews every 60 s, said nothing for ten minutes."""
    wake = T0 + 10 + 3600
    assert verdict(tmp_path, [slept(wake, 3600)], wake + 600) is False


def test_a_suspend_that_ended_before_the_renewal_excuses_nothing(tmp_path):
    wake = T0 - 100
    assert verdict(tmp_path, [slept(wake, 3600)], T0 + 700) is False


def test_two_suspends_need_every_awake_stretch_between_them_inside_one_period(tmp_path):
    first, second = T0 + 10 + 600, T0 + 10 + 600 + 50 + 600
    beats = [slept(first, 600), slept(second, 600)]
    assert verdict(tmp_path, beats, second + 5) is True
    other = tmp_path / "other"
    assert verdict(other, [slept(first, 600), slept(second + 100, 600)], second + 105) is False, "150 s awake between"


def test_offline_excuses_nothing(tmp_path):
    """An explorer beat that says offline, 900 s after the renewal, is not a reason for a holder that died at +10 (L2)."""
    beats = [{"who": "explorer", "now": T0 + 900, "online": False, "period_s": 3600.0}]
    assert verdict(tmp_path, beats, T0 + 905) is False
    beats = [{"who": "daemon", "now": T0 + 900, "online": False, "awake": False}]
    assert default_excused(tmp_path)(T0, T0 + 905) is False


def test_offline_does_not_stretch_a_suspend_either(tmp_path):
    """A beat that is offline AND carries a sleep: only the sleep counts, so a long silence after waking still counts."""
    wake = T0 + 10 + 3600
    beats = [{"who": "explorer", "now": wake, "online": False, "slept_s": 3600.0, "period_s": 3600.0}]
    assert verdict(tmp_path, beats, wake + 900) is False


def test_a_changed_boot_time_excuses_whatever_the_delay_after_it(tmp_path):
    """The last beat 20 s after the renewal, the machine off, the take-over 90 s after boot, or two hours after it: excused."""
    boot0, boot1 = T0 - 50_000, T0 + 4000
    beats = [{"now": T0 + 20, "boot": boot0}, {"now": boot1 + 90, "boot": boot1}]
    assert verdict(tmp_path, beats, boot1 + 90) is True
    assert default_excused(tmp_path)(T0, boot1 + 7200) is True, "no bound on the taker's delay after boot"


def test_an_unchanged_boot_time_excuses_nothing(tmp_path):
    beats = [{"now": T0 + 20, "boot": T0 - 50_000}, {"now": T0 + 4000, "boot": T0 - 50_000 + 30}]
    assert verdict(tmp_path, beats, T0 + 4090) is False


def test_a_boot_that_changed_before_the_renewal_excuses_nothing(tmp_path):
    beats = [{"now": T0 - 300, "boot": T0 - 50_000}, {"now": T0 - 100, "boot": T0 - 200}, {"now": T0 + 20, "boot": T0 - 200}]
    assert verdict(tmp_path, beats, T0 + 700) is False


def test_a_boot_change_alone_is_for_the_daemons_beats_and_a_stretch_no_beat_explains_is_not_excused(tmp_path):
    assert default_excused(tmp_path)(T0, T0 + 700) is False, "no beats at all"
    assert verdict(tmp_path, [{"now": T0 + 10}, {"now": T0 + 600}], T0 + 700) is False, "beats that say nothing happened"


def test_beats_that_cannot_be_read_excuse_nothing(tmp_path, monkeypatch):
    wake = T0 + 10 + 3600
    assert verdict(tmp_path, [slept(wake, 3600)], wake + 5) is True
    excuse = default_excused(tmp_path)
    for error in (OSError("disk"), ValueError("bad"), KeyError("at"), TypeError("none")):
        def broken(*a, _e=error, **k):
            raise _e
        monkeypatch.setattr(heartbeat, "read", broken)
        assert excuse(T0, wake + 5) is False
    monkeypatch.undo()
    folder = heartbeat.beat_dir(tmp_path, "daemon")
    for p in folder.glob("*.jsonl"):
        p.write_text('{"at": 1_000_100, "who": "daemon", "period_s": 30, "slept_s": "x"}\nnot json\n', encoding="utf-8")
    assert excuse(T0, wake + 5) is False


def test_three_crashes_in_a_row_leave_the_count_at_3_and_ok_puts_it_at_0(tmp_path):
    clock = Clock()
    a = crawler(tmp_path, clock, "ninshubur@1")
    counts = []
    for _ in range(CRASH_LIMIT):
        c = a.claim(NAME, DEADLINE)
        assert c is not None and c.crashes == len(counts)
        counts.append(a.release(c, "crash").crashes)
        clock.t += 1
    assert counts == [1, 2, 3] and CRASH_LIMIT == 3
    assert a.crashes(NAME) == 3
    # time alone changes nothing, not a day, not a year; neither does a skip or a stop
    clock.t += 366 * 86400
    c = a.claim(NAME, DEADLINE)
    assert c.crashes == 3
    assert a.release(c, "skip").crashes == 3
    c = a.claim(NAME, DEADLINE)
    assert a.release(c, "stopped").crashes == 3
    assert a.renew(a.claim(NAME, DEADLINE)) and a.crashes(NAME) == 3
    # crashes by take-over count with the same weight
    c = crawler(tmp_path, clock, "ninshubur@2").claim(NAME, DEADLINE)
    assert c is None, "a's last claim is fresh"
    clock.t += EXPIRES_S + 1
    c = crawler(tmp_path, clock, "ninshubur@2").claim(NAME, DEADLINE)
    assert c is not None and c.crashes == 4
    assert crawler(tmp_path, clock, "ninshubur@2").release(c, "ok") == (True, 0)
    assert a.crashes(NAME) == 0


def test_an_ok_release_is_the_only_one_that_zeroes_the_count_and_clear_is_the_other_way(tmp_path):
    clock = Clock()
    a = crawler(tmp_path, clock, "ninshubur@1")
    for _ in range(2):
        a.release(a.claim(NAME, DEADLINE), "crash")
    c = a.claim(NAME, DEADLINE)
    assert c.crashes == 2
    a.clear(NAME)
    assert a.crashes(NAME) == 0
    assert a.renew(c), "clearing the count leaves the claim alone"
    assert a.release(c, "crash").crashes == 1
    a.clear("source:never-claimed")  # no row, no error
    assert a.crashes("source:never-claimed") == 0


def test_a_holder_whose_claim_was_taken_renew_says_gone_release_changes_nothing_and_it_may_not_send(tmp_path):
    clock = Clock()
    a, b = crawler(tmp_path, clock, "ninshubur@1"), crawler(tmp_path, clock, "ninshubur@2")
    ca = a.claim(NAME, DEADLINE)
    clock.t += EXPIRES_S + 1
    cb = b.claim(NAME, DEADLINE)
    assert cb is not None
    before = row(tmp_path)
    assert a.renew(ca) is False
    assert a.release(ca, "ok") == (False, None) and a.release(ca, "crash").done is False
    assert not a.may_send(ca)
    assert row(tmp_path) == before, "nothing the old holder did changed the row"
    clock.t += DEADLINE
    assert b.may_send(cb) and b.renew(cb)


def test_a_released_claim_is_gone_for_its_holder_too(tmp_path):
    clock = Clock()
    a = crawler(tmp_path, clock, "ninshubur@1")
    c = a.claim(NAME, DEADLINE)
    assert a.release(c, "ok").done
    assert a.renew(c) is False and not a.may_send(c)
    assert a.release(c, "ok").done is False


def test_a_renewed_at_more_than_an_hour_ahead_counts_as_expired(tmp_path):
    clock = Clock()
    a = crawler(tmp_path, clock, "ninshubur@1")
    b = crawler(tmp_path, clock, "ninshubur@2", excused=lambda s, e: True)
    assert a.claim(NAME, DEADLINE) is not None
    set_row(tmp_path, renewed_at=clock.t + FUTURE_MAX_S)
    assert b.claim(NAME, DEADLINE) is None, "an hour ahead exactly is still a (strange) fresh claim"
    set_row(tmp_path, renewed_at=clock.t + FUTURE_MAX_S + 1)
    cb = b.claim(NAME, DEADLINE)
    assert cb is not None and cb.took_over
    assert cb.crashes == 1, "a stretch that starts in the future is never excused"


def test_a_negative_age_is_not_fresh_and_the_ages_at_the_edges(tmp_path):
    clock = Clock()
    a = crawler(tmp_path, clock, "ninshubur@1")
    ca = a.claim(NAME, DEADLINE)
    now = clock.t
    for renewed, ok in ((now, True), (now - SEND_WITHIN_S, True), (now - SEND_WITHIN_S - 0.001, False),
                        (now + 0.001, False), (now + 5, False), (now + 4000, False)):
        set_row(tmp_path, renewed_at=renewed)
        assert a.may_send(ca) is ok, renewed - now
    set_row(tmp_path, renewed_at=now, quiet_until=now + 0.5)
    assert not a.may_send(ca), "the take-over pause has not passed"
    set_row(tmp_path, quiet_until=now)
    assert a.may_send(ca)


def test_two_takers_of_one_expired_row_exactly_one_wins(tmp_path):
    """C has read the expired row and is about to swap it when B takes it: C's swap finds the row changed and gives way."""
    clock = Clock()
    a, b = crawler(tmp_path, clock, "ninshubur@1"), crawler(tmp_path, clock, "ninshubur@2")
    assert a.claim(NAME, DEADLINE) is not None
    clock.t += EXPIRES_S + 1
    won = []

    def b_takes_first(start, end):
        won.append(b.claim(NAME, DEADLINE))  # runs between C's read and C's swap
        return False

    c = crawler(tmp_path, clock, "ninshubur@3", excused=b_takes_first)
    assert c.claim(NAME, DEADLINE) is None
    assert len(won) == 1 and won[0] is not None and won[0].took_over
    r = row(tmp_path)
    assert r["holder"] == "ninshubur@2" and r["token"] == won[0].token and r["crashes"] == 1


def test_a_taker_that_reads_a_row_renewed_in_between_loses(tmp_path):
    """The holder renews after the taker read the row: the swap's ``renewed_at`` no longer matches, so nothing is taken."""
    clock = Clock()
    a = crawler(tmp_path, clock, "ninshubur@1")
    ca = a.claim(NAME, DEADLINE)
    clock.t += EXPIRES_S + 1
    renewals = []

    def a_renews_first(start, end):
        clock.t += 1
        renewals.append(a.renew(ca))
        return False

    b = crawler(tmp_path, clock, "ninshubur@2", excused=a_renews_first)
    assert b.claim(NAME, DEADLINE) is None
    assert renewals == [True]
    assert row(tmp_path)["holder"] == "ninshubur@1" and row(tmp_path)["crashes"] == 0


def test_real_processes_taking_over_never_win_one_seen_token_twice(tmp_path):
    """Four Python processes claim one name 150 times each, with the expiry set to 0 so that every claim is a take-over of
    the last one, with no release. Each logs the token it minted and the token each of its take-overs replaced. What must
    never happen: two take-overs replacing one token, a take-over replacing a token nobody minted, or a row that does not
    end holding the one token nobody replaced. Who wins is not asserted.

    The four never pause, which no fleet does, so one of them can wait for the file longer than ``BUSY_S`` (seen on Windows:
    "database is locked" after 2 s). That answer is right and has its own test; here each waits up to a minute instead, so
    the run is about the tokens."""
    code = ("import json, sys, time\n"
            "from ninshubur import lease as L\n"
            "L.EXPIRES_S = 0.0\n"
            "L.BUSY_S = 60.0\n"
            "real, seen = L._one, []\n"
            "def one(conn, sql, args):\n"
            "    out = real(conn, sql, args)\n"
            "    if sql == L._TAKE and out is not None:\n"
            "        seen.append(args['seen_tok'])\n"
            "    return out\n"
            "L._one = one\n"
            "lease = L.Lease(sys.argv[1], 'ninshubur@' + sys.argv[2], time.time, alive=lambda p: True, excused=lambda a, b: True)\n"
            "minted, took = [], 0\n"
            "for _ in range(150):\n"
            "    claim = lease.claim('source:alpha', 20.0)\n"
            "    if claim is not None:\n"
            "        minted.append(claim.token)\n"
            "        took += claim.took_over\n"
            "print(json.dumps({'minted': minted, 'seen': seen, 'took': took}), flush=True)\n")
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    path = lease_path(tmp_path)
    procs = [subprocess.Popen([sys.executable, "-c", code, str(path), str(i)], stdout=subprocess.PIPE, text=True, env=env, cwd=ROOT)
             for i in (1, 2, 3, 4)]
    outs = [p.communicate(timeout=300)[0] for p in procs]
    assert all(p.returncode == 0 for p in procs), outs
    results = [json.loads(o) for o in outs]
    minted = [t for r in results for t in r["minted"]]
    seen = [t for r in results for t in r["seen"]]
    assert len(seen) == len(set(seen)), "a token was taken from twice"
    assert len(minted) == len(set(minted))
    assert set(seen) <= set(minted), "a take-over replaced a token nobody minted"
    assert sum(r["took"] for r in results) == len(seen), "every take-over a process saw is one it was told it won"
    assert len(seen) >= 20, "take-overs did happen (otherwise the test proves nothing)"
    assert set(minted) - set(seen) == {row(tmp_path)["token"]}, "one token is left, and it is the row's"
    assert row(tmp_path)["crashes"] == 0


@pytest.mark.parametrize(("reclaims", "wins"), [(0, True), (1, True), (2, False)])
def test_a_row_freed_between_the_statements_gets_the_claim_statement_again(tmp_path, monkeypatch, reclaims, wins):
    """The taker's claim statement finds the name held; before it reads the row the holder releases it. It looks again, up to
    three times in all. If the row is claimed anew after each read, the third look ends with no claim and nothing written."""
    from ninshubur import lease as lease_module
    clock = Clock()
    owner = crawler(tmp_path, clock, "ninshubur@1")
    taker = crawler(tmp_path, clock, "ninshubur@2")
    state = {"claim": owner.claim(NAME, DEADLINE), "reads": 0}
    real = lease_module._one

    def one(conn, sql, args):
        if sql.startswith("SELECT holder"):
            assert owner.release(state["claim"], "ok").done  # freed just before the taker reads it
        out = real(conn, sql, args)
        if sql.startswith("SELECT holder"):
            state["reads"] += 1
            if state["reads"] <= reclaims:
                state["claim"] = owner.claim(NAME, DEADLINE)  # and held again before its next claim statement
        return out

    monkeypatch.setattr(lease_module, "_one", one)
    got = taker.claim(NAME, DEADLINE)
    monkeypatch.undo()
    assert state["reads"] == reclaims + 1
    if wins:
        assert got is not None and not got.took_over and got.crashes == 0
        assert row(tmp_path)["holder"] == "ninshubur@2" and row(tmp_path)["token"] == got.token
    else:
        assert got is None and row(tmp_path)["holder"] != "ninshubur@2"
    assert row(tmp_path)["crashes"] == 0


def test_a_write_lock_held_longer_than_the_busy_limit_raises_and_changes_nothing(tmp_path, monkeypatch):
    from ninshubur import lease as lease_module
    monkeypatch.setattr(lease_module, "BUSY_S", 0.2)
    clock = Clock()
    a, b = crawler(tmp_path, clock, "ninshubur@1"), crawler(tmp_path, clock, "ninshubur@2")
    ca = a.claim(NAME, DEADLINE)
    clock.t += EXPIRES_S + 1
    before = row(tmp_path)
    blocker = sqlite3.connect(lease_path(tmp_path), isolation_level=None)
    try:
        blocker.execute("BEGIN IMMEDIATE")  # another connection holds the write lock and does not let go
        with pytest.raises(LeaseUnavailable):
            b.claim(NAME, DEADLINE)
        with pytest.raises(LeaseUnavailable):
            b.claim("source:beta", DEADLINE)
        with pytest.raises(LeaseUnavailable):
            a.renew(ca)
        with pytest.raises(LeaseUnavailable):
            a.release(ca, "ok")
        with pytest.raises(LeaseUnavailable):
            a.clear(NAME)
        assert row(tmp_path) == before and row(tmp_path, "source:beta") is None
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    cb = b.claim(NAME, DEADLINE)
    assert cb is not None and cb.took_over, "the lock let go: the same claim works"


def test_a_replacement_for_the_excuse_that_fails_counts_the_crash(tmp_path):
    clock = Clock()

    def broken(start, end):
        raise RuntimeError("no beats")

    a = crawler(tmp_path, clock, "ninshubur@1")
    b = crawler(tmp_path, clock, "ninshubur@2", excused=broken)
    assert a.claim(NAME, DEADLINE) is not None
    clock.t += EXPIRES_S + 1
    assert b.claim(NAME, DEADLINE).crashes == 1


def test_the_lead_is_a_row_like_any_other(tmp_path):
    clock = Clock()
    a, b = crawler(tmp_path, clock, "ninshubur@1"), crawler(tmp_path, clock, "ninshubur@2")
    ca = a.claim(LEAD, 30.0)
    assert ca is not None and b.claim(LEAD, 30.0) is None
    assert a.release(ca, "ok").done
    assert b.claim(LEAD, 30.0) is not None


def test_a_take_over_or_a_crash_release_of_the_lead_never_adds_to_its_count(tmp_path):
    """Nothing stops ``lead`` at 3 (SPEC section 3), so the module never counts a crash on it, whatever the caller does (L5)."""
    clock = Clock()
    for round_ in range(5):
        a, b = crawler(tmp_path, clock, "ninshubur@1"), crawler(tmp_path, clock, "ninshubur@2")
        ca = a.claim(LEAD, 30.0)
        assert ca is not None and ca.crashes == 0, round_
        clock.t += EXPIRES_S + 1
        cb = b.claim(LEAD, 30.0)
        assert cb is not None and cb.took_over and cb.crashes == 0, "an unexcused take-over of the lead"
        assert row(tmp_path, LEAD)["last_end"] == "expired"
        released = b.release(cb, "crash")
        assert released.done and released.crashes == 0
        assert row(tmp_path, LEAD)["last_end"] == "crash"
        clock.t += 1
    assert crawler(tmp_path, clock, "ninshubur@1").crashes(LEAD) == 0
    # a source row, one line away, still counts both ways
    s = crawler(tmp_path, clock, "ninshubur@1")
    assert s.release(s.claim(NAME, DEADLINE), "crash").crashes == 1


def test_the_lead_is_taken_without_asking_the_beats_about_it(tmp_path):
    clock = Clock()
    asked = []
    a = crawler(tmp_path, clock, "ninshubur@1")
    b = crawler(tmp_path, clock, "ninshubur@2", excused=lambda s, e: asked.append((s, e)) or False)
    assert a.claim(LEAD, 30.0) is not None
    clock.t += EXPIRES_S + 1
    assert b.claim(LEAD, 30.0) is not None and asked == []


def test_a_release_with_another_end_is_refused(tmp_path):
    clock = Clock()
    a = crawler(tmp_path, clock, "ninshubur@1")
    c = a.claim(NAME, DEADLINE)
    for bad in ("expired", "", "OK", "crashed"):
        with pytest.raises(ValueError):
            a.release(c, bad)
    assert row(tmp_path)["holder"] == "ninshubur@1"


def test_an_unwritable_file_raises_the_named_error_and_claims_nothing(tmp_path):
    clock = Clock()
    lease_path(tmp_path).mkdir(parents=True)  # a folder where the file should be: SQLite can't open it
    a = crawler(tmp_path, clock, "ninshubur@1")
    claim = None
    with pytest.raises(LeaseUnavailable):
        claim = a.claim(NAME, DEADLINE)
    assert claim is None
    with pytest.raises(LeaseUnavailable):
        a.renew(_fake_claim())
    with pytest.raises(LeaseUnavailable):
        a.may_send(_fake_claim())
    with pytest.raises(LeaseUnavailable):
        a.release(_fake_claim(), "ok")
    with pytest.raises(LeaseUnavailable):
        a.clear(NAME)


def test_a_folder_that_is_a_file_raises_the_named_error(tmp_path):
    (tmp_path / "explorer").write_text("not a folder")
    with pytest.raises(LeaseUnavailable):
        crawler(tmp_path, Clock(), "ninshubur@1").claim(NAME, DEADLINE)


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="needs a user who can be refused a write")
def test_a_read_only_file_claims_nothing(tmp_path):
    clock = Clock()
    a = crawler(tmp_path, clock, "ninshubur@1")
    ca = a.claim(NAME, DEADLINE)
    assert ca is not None and a.release(ca, "ok").done
    lease_path(tmp_path).chmod(0o400)
    before = row(tmp_path)
    b = crawler(tmp_path, clock, "ninshubur@2")
    with pytest.raises(LeaseUnavailable):
        b.claim(NAME, DEADLINE)
    with pytest.raises(LeaseUnavailable):
        b.claim("source:beta", DEADLINE)
    with pytest.raises(LeaseUnavailable):
        a.renew(ca)
    assert row(tmp_path) == before and row(tmp_path, "source:beta") is None


def test_a_file_that_is_not_a_database_raises_the_named_error(tmp_path):
    path = lease_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"this is not a database file, it is just text " * 50)
    with pytest.raises(LeaseUnavailable):
        crawler(tmp_path, Clock(), "ninshubur@1").claim(NAME, DEADLINE)


def test_an_old_sqlite_version_is_refused_with_both_versions_in_the_message(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 34, 1))
    monkeypatch.setattr(sqlite3, "sqlite_version", "3.34.1")
    a = crawler(tmp_path, Clock(), "ninshubur@1")
    with pytest.raises(SqliteTooOld) as e:
        a.claim(NAME, DEADLINE)
    assert "3.34.1" in str(e.value) and "3.35.0" in str(e.value)
    assert isinstance(e.value, LeaseUnavailable)
    assert not lease_path(tmp_path).exists(), "nothing is made on a library that cannot run the statements"
    with pytest.raises(SqliteTooOld):
        a.may_send(_fake_claim())


def test_the_version_that_is_needed_is_accepted(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 35, 0))
    assert crawler(tmp_path, Clock(), "ninshubur@1").claim(NAME, DEADLINE) is not None


def test_the_module_starts_no_process_and_names_no_home_folder():
    text = (ROOT / "ninshubur" / "lease.py").read_text(encoding="utf-8")
    assert "subprocess" not in text and "pickle" not in text and "eval(" not in text
    assert "/home/" not in text
