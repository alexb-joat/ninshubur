# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The heartbeat: one small record per daemon tick and per explorer run (awake, online, due, worked, why not)."""
from __future__ import annotations

import json
import os
import stat

import pytest

from ninshubur import heartbeat
from tests.conftest import every_beat

T0 = 1_800_000_000.0  # a fixed epoch second; every test passes its clock in


def test_a_beat_is_one_line_with_the_facts(tmp_path):
    heartbeat.beat(tmp_path, "daemon", now=T0, due=True, worked=False, why="offline", online=False, period_s=30)
    files = list((tmp_path / "logs" / "beats").glob("*.jsonl"))
    assert len(files) == 1
    lines = files[0].read_text().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0]) == {"at": T0, "who": "daemon", "awake": True, "online": False, "due": True,
                                    "worked": False, "why": "offline", "period_s": 30.0, "slept_s": 0.0, "boot": None}


def test_beats_append_and_read_back_in_time_order(tmp_path):
    for i in (2, 0, 1):
        heartbeat.beat(tmp_path, "explorer", now=T0 + i * 3600, due=True, worked=True, period_s=3600)
    got = heartbeat.read(tmp_path, T0 - 1, T0 + 10 * 3600)
    assert [b["at"] for b in got] == [T0, T0 + 3600, T0 + 7200]
    assert heartbeat.read(tmp_path, T0, T0 + 3600) == got[:2]  # the window is inclusive at both ends


def test_each_utc_day_has_its_own_file_and_a_window_reads_across_them(tmp_path):
    day = 86400
    heartbeat.beat(tmp_path, "daemon", now=T0, due=False, worked=False, period_s=30)
    heartbeat.beat(tmp_path, "daemon", now=T0 + day, due=False, worked=False, period_s=30)
    assert len(list((tmp_path / "logs" / "beats").glob("*.jsonl"))) == 2
    assert len(heartbeat.read(tmp_path, T0 - 1, T0 + day + 1)) == 2


def test_files_older_than_the_keep_window_are_removed_when_a_new_day_starts(tmp_path):
    heartbeat.beat(tmp_path, "daemon", now=T0, due=False, worked=False, period_s=30)
    later = T0 + (heartbeat.KEEP_DAYS + 2) * 86400
    days = [later + n * 86400 for n in range(3)]  # not on the first: one reading may be a wrong clock (tests/test_clock_jump.py)
    for at in days:
        heartbeat.beat(tmp_path, "daemon", now=at, due=False, worked=False, period_s=30)
    names = sorted(p.name for p in (tmp_path / "logs" / "beats").glob("*.jsonl"))
    assert names == [heartbeat.day_file(tmp_path, at).name for at in days]


@pytest.mark.skipif(os.name != "posix", reason="file modes are a POSIX notion")
def test_the_file_is_private(tmp_path):
    heartbeat.beat(tmp_path, "daemon", now=T0, due=False, worked=False, period_s=30)
    f = next((tmp_path / "logs" / "beats").glob("*.jsonl"))
    assert stat.S_IMODE(f.stat().st_mode) == 0o600


def test_a_broken_line_or_a_foreign_record_is_skipped_not_fatal(tmp_path):
    heartbeat.beat(tmp_path, "daemon", now=T0, due=True, worked=True, period_s=30)
    with open(heartbeat.day_file(tmp_path, T0), "a", encoding="utf-8") as h:
        h.write("not json\n")
        h.write('{"at": "soon", "who": "daemon", "period_s": 30}\n')
        h.write(f'{{"at": {T0 + 5}, "who": "x", "period_s": 30}}\n')
        h.write("[1,2]\n")
    assert [b["at"] for b in heartbeat.read(tmp_path, T0 - 1, T0 + 1000)] == [T0]


def test_a_beat_that_cannot_be_written_never_raises(tmp_path):
    (tmp_path / "logs").write_text("a file where the folder should be")
    heartbeat.beat(tmp_path, "daemon", now=T0, due=True, worked=True, period_s=30)  # no exception
    assert heartbeat.read(tmp_path, T0 - 1, T0 + 1) == []


def test_why_is_a_short_code_never_free_text(tmp_path):
    heartbeat.beat(tmp_path, "explorer", now=T0, due=True, worked=False,
                   why="https://example.org/secret?q=1 and some page text that goes on", period_s=3600)
    (rec,) = heartbeat.read(tmp_path, T0 - 1, T0 + 1)
    assert "://" not in rec["why"] and " " not in rec["why"] and "/" not in rec["why"]
    assert len(rec["why"]) <= heartbeat.WHY_MAX


def test_unknown_who_is_refused(tmp_path):
    with pytest.raises(ValueError):
        heartbeat.beat(tmp_path, "web", now=T0, due=True, worked=True, period_s=30)


def test_sleep_meter_reports_what_the_wall_clock_gained_over_the_monotonic_one():
    wall, mono = [T0], [1000.0]
    m = heartbeat.SleepMeter(wall=lambda: wall[0], mono=lambda: mono[0])
    assert m.lap() == 0.0  # the first lap has nothing to compare with
    wall[0] += 30
    mono[0] += 30
    assert m.lap() == 0.0  # an ordinary tick
    wall[0] += 3 * 3600 + 30  # a suspend of three hours: the monotonic clock did not run
    mono[0] += 30
    assert m.lap() == 3 * 3600
    wall[0] += 30
    mono[0] += 30
    assert m.lap() == 0.0  # and the next tick is ordinary again


def test_sleep_meter_ignores_a_small_clock_step():
    wall, mono = [T0], [0.0]
    m = heartbeat.SleepMeter(wall=lambda: wall[0], mono=lambda: mono[0])
    m.lap()
    wall[0] += 40  # ten seconds of clock correction is not a sleep
    mono[0] += 30
    assert m.lap() == 0.0


def _fake_clocks(monkeypatch, *, boot_clock: bool):
    """The three clocks the meter may read, as one-item lists a test moves by hand."""
    wall, mono, boot = [T0], [1000.0], [5000.0]
    monkeypatch.setattr(heartbeat.time, "time", lambda: wall[0])
    monkeypatch.setattr(heartbeat.time, "monotonic", lambda: mono[0])
    if boot_clock:
        monkeypatch.setattr(heartbeat.time, "CLOCK_BOOTTIME", 7, raising=False)
        monkeypatch.setattr(heartbeat.time, "clock_gettime", lambda clk: boot[0] if clk == 7 else mono[0], raising=False)
    else:
        monkeypatch.delattr(heartbeat.time, "CLOCK_BOOTTIME", raising=False)
    return wall, mono, boot


@pytest.mark.parametrize("slept", [15, 45, 53, 58])
def test_a_suspend_shorter_than_a_minute_is_still_a_suspend(monkeypatch, slept):
    """On 12, 15 and 16 Dec 2026 the laptop slept 45 to 58 s four times; each read as 0 and cost the daemon two cycles."""
    wall, mono, boot = _fake_clocks(monkeypatch, boot_clock=True)
    m = heartbeat.SleepMeter()
    assert m.lap() == 0.0
    for clock in (wall, boot):
        clock[0] += 30 + slept
    mono[0] += 30
    assert m.lap() == slept


def test_a_clock_correction_is_no_suspend_where_the_boot_clock_exists(monkeypatch):
    wall, mono, boot = _fake_clocks(monkeypatch, boot_clock=True)
    m = heartbeat.SleepMeter()
    m.lap()
    wall[0] += 30 + 900  # the wall clock was set forward by a quarter of an hour; the machine never slept
    mono[0] += 30
    boot[0] += 30
    assert m.lap() == 0.0


def test_two_clock_reads_apart_are_no_suspend(monkeypatch):
    wall, mono, boot = _fake_clocks(monkeypatch, boot_clock=True)
    m = heartbeat.SleepMeter()
    m.lap()
    mono[0] += 30
    boot[0] += 30.4
    assert m.lap() == 0.0


def test_without_a_boot_clock_the_meter_falls_back_to_the_wall_clock_and_its_minute(monkeypatch):
    wall, mono, _ = _fake_clocks(monkeypatch, boot_clock=False)
    m = heartbeat.SleepMeter()
    m.lap()
    wall[0] += 30 + 53  # may be a clock correction: the wall clock can't tell
    mono[0] += 30
    assert m.lap() == 0.0
    wall[0] += 30 + 4743
    mono[0] += 30
    assert m.lap() == 4743


def test_four_short_suspends_cost_the_daemon_no_cycle():
    """The week to 18 Dec 2026 read 94 of 102 (92.2%) for the daemon; all 8 lost cycles were these four gaps."""
    from ninshubur import uptime
    beats, at = [], T0
    for slept in (53, 53, 58, 45):
        for _ in range(3):
            at += 30
            beats.append({"at": at, "who": "daemon", "awake": True, "online": True, "due": True, "worked": True,
                          "why": "", "period_s": 30.0, "slept_s": 0.0, "boot": T0 - 100})
        at += 30 + slept
        beats.append({**beats[-1], "at": at, "slept_s": float(slept)})
    rep = uptime.compute(beats, at + 1, 7)
    assert (rep.streams["daemon"].worked, rep.streams["daemon"].lost) == (16, 0)


# -- the daemon's tick writes one beat ---------------------------------------------------------------------------------
ONE_TICK = 30.0  # the real period. The stop event ends the tick's sleep at once; a short period would let a crawl slower
#                  than 0.4 of it (4 ms of a 10 ms tick, on a slow runner) write a crawl beat beside the tick's one


def _tick(env) -> None:
    import asyncio

    async def go():
        stop = asyncio.Event()
        env.scheduler.after_tick = stop.set
        await asyncio.wait_for(env.scheduler.daemon(stop=stop, tick_s=ONE_TICK), 20)
    asyncio.run(go())


def _beats(home):
    return sorted(every_beat(home, "daemon") + every_beat(home, "explorer"), key=lambda b: b["at"])


def _daemon_env(home):
    from tests.conftest import DEFAULT_SOURCES, SAMPLE_ROUTES, Env, write_config
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    return Env(home, SAMPLE_ROUTES)


def test_a_tick_that_crawled_a_due_source_beats_worked(home):
    env = _daemon_env(home)
    _tick(env)
    (b,) = _beats(home)
    assert (b["who"], b["awake"], b["online"], b["due"], b["worked"], b["why"]) == ("daemon", True, True, True, True, "")
    _tick(env)  # nothing is due any more: a beat that says so, which uptime does not count
    b = _beats(home)[-1]
    assert (b["due"], b["worked"], b["online"]) == (False, False, None)


def test_a_tick_without_network_beats_due_not_worked_offline(home):
    env = _daemon_env(home)
    env.scheduler.reachable = lambda host: False
    _tick(env)
    (b,) = _beats(home)
    assert (b["due"], b["worked"], b["online"], b["why"]) == (True, False, False, "offline")


def test_a_tick_under_the_stop_file_beats_due_false_with_its_reason(home):
    from ninshubur import control
    env = _daemon_env(home)
    control.stop(home, "test")
    _tick(env)
    (b,) = _beats(home)
    assert (b["due"], b["worked"], b["why"]) == (False, False, "stop_file")


def test_a_tick_that_waits_for_another_crawl_beats_crawl_busy(home):
    from ninshubur import lockfile
    from ninshubur.schedule import CRAWL_LOCK, CrawlBusy
    env = _daemon_env(home)
    with lockfile.held(home / CRAWL_LOCK, CrawlBusy):
        _tick(env)
    (b,) = _beats(home)
    assert (b["due"], b["worked"], b["why"]) == (True, False, "crawl_busy")


def test_a_tick_beats_how_long_it_took_and_its_slowest_step(home, monkeypatch):
    env, real, now = _daemon_env(home), heartbeat.StepClock, [0.0]
    # Only the sweep moves this clock: on a slow runner the crawl itself once took longer than a real 0.3 s sweep.
    monkeypatch.setattr(heartbeat, "StepClock", lambda: real(lambda: now[0]))
    monkeypatch.setattr(env.scheduler, "retention_sweep", lambda: now.__setitem__(0, now[0] + 0.3))
    _tick(env)
    (b,) = _beats(home)
    assert (b["slow"], b["slow_s"], b["took_s"]) == ("sweep", 0.3, 0.3)


def test_the_step_clock_names_the_slowest_step():
    t = iter([0.0, 1.0, 5.0, 5.5, 6.0])
    clock = heartbeat.StepClock(lambda: next(t))
    for name in ("reload", "crawl", "sweep"):
        clock.mark(name)
    assert (clock.slow, clock.slow_s, clock.took()) == ("crawl", 4.0, 6.0)


def test_a_failing_tick_beats_the_error_type_and_the_daemon_goes_on(home, monkeypatch):
    import asyncio
    env = _daemon_env(home)
    stop = asyncio.Event()
    real = heartbeat.beat

    def beat_then_stop(*a, **k):  # the failed tick never reaches after_tick, so the beat ends the loop
        real(*a, **k)
        stop.set()

    def boom():
        raise RuntimeError("page text that must not reach the beat")
    monkeypatch.setattr(env.scheduler, "read_explorer_inbox", boom)
    monkeypatch.setattr(heartbeat, "beat", beat_then_stop)
    asyncio.run(asyncio.wait_for(env.scheduler.daemon(stop=stop, tick_s=ONE_TICK), 20))
    (b,) = _beats(home)
    assert b["why"] == "tick_error:runtimeerror" and "page text" not in json.dumps(b)


# -- excused time: what the beats show as not the process's fault ------------------------------------------------------
def _b(at, who="daemon", **kw):
    base = {"at": at, "who": who, "awake": True, "online": True, "due": False, "worked": False, "why": "", "period_s": 30.0,
            "slept_s": 0.0, "boot": None}
    return base | kw


def test_a_suspend_excuses_the_stretch_before_the_beat_that_reports_it():
    ex = heartbeat.excused([_b(T0), _b(T0 + 4 * 3600, slept_s=4 * 3600 - 30)], T0 + 5 * 3600)
    assert ex == [(T0 + 30, T0 + 4 * 3600)]
    assert heartbeat.awake_s(ex, T0, T0 + 5 * 3600) == 3600 + 30


def test_an_offline_beat_excuses_one_period_and_a_run_of_them_merges():
    beats = [_b(T0 + 30 * i, online=False) for i in range(1, 4)]
    assert heartbeat.excused(beats, T0 + 1000) == [(T0, T0 + 90)]


def test_a_new_boot_between_two_daemon_beats_excuses_the_time_the_machine_was_off():
    beats = [_b(T0, boot=T0 - 5000), _b(T0 + 30, boot=T0 - 5000), _b(T0 + 8 * 3600, boot=T0 + 8 * 3600 - 120)]
    assert heartbeat.excused(beats, T0 + 9 * 3600) == [(T0 + 30, T0 + 8 * 3600 - 120)]


def test_a_daemon_that_died_before_the_power_off_is_excused_only_from_the_explorers_last_run():
    H = 3600.0
    runs = [_b(T0 + h * H, who="explorer", period_s=H) for h in (-1, 0.1, 1.1, 2.1)]
    beats = [_b(T0, boot=T0 - 5000), *runs, _b(T0 + 12 * H, boot=T0 + 11 * H)]
    assert heartbeat.excused(beats, T0 + 13 * H) == [(T0 + 2.1 * H, T0 + 11 * H)]


def test_a_restart_between_two_explorer_runs_stays_excused():
    H = 3600.0
    beats = [_b(T0 - 600, who="explorer", period_s=H), _b(T0, boot=T0 - 5000), _b(T0 + 1200, boot=T0 + 1170),
             _b(T0 - 600 + H, who="explorer", period_s=H)]
    assert heartbeat.excused(beats, T0 + 2 * H) == [(T0, T0 + 1170)]


def test_a_boot_time_that_moves_by_jitter_excuses_nothing_and_an_unknown_one_excuses_nothing():
    jitter = [_b(T0, boot=T0 - 5000), _b(T0 + 30, boot=T0 - 5000 + 20)]
    assert heartbeat.excused(jitter, T0 + 100) == []
    assert heartbeat.excused([_b(T0, boot=None), _b(T0 + 8 * 3600, boot=T0)], T0 + 9 * 3600) == []


def test_excused_stretches_never_reach_past_now():
    assert heartbeat.excused([_b(T0 + 100, online=False, period_s=500.0)], T0 + 200) == [(T0 - 400, T0 + 100)]
    assert heartbeat.excused([_b(T0, slept_s=100.0)], T0 - 10) == [(T0 - 100, T0 - 10)]


def test_boot_time_is_now_minus_the_seconds_up(tmp_path):
    f = tmp_path / "uptime"
    f.write_text("5000.25 18000.5\n")
    assert heartbeat.boot_time(T0, uptime_file=str(f)) == T0 - 5000.25
    assert heartbeat.boot_time(T0, uptime_file=str(tmp_path / "none")) is None
    f.write_text("garbage")
    assert heartbeat.boot_time(T0, uptime_file=str(f)) is None


def test_the_explorer_beats_in_its_own_folder_even_when_the_main_one_is_read_only(tmp_path):
    # its systemd unit may write only explorer/ (deploy/linux/install-explorer.sh); stand in for that with a file
    # where the daemon's beat folder would be
    (tmp_path / "logs").write_text("not writable from inside the explorer's unit")
    heartbeat.explorer_beat(tmp_path, now=T0, due=True, worked=True)
    assert heartbeat.day_file(tmp_path, T0, "explorer").is_relative_to(tmp_path / "explorer")
    assert [(b["who"], b["worked"]) for b in heartbeat.read(tmp_path, T0 - 1, T0 + 1)] == [("explorer", True)]


def test_each_process_is_read_only_from_its_own_folder(tmp_path):
    # the explorer reads untrusted pages, so a daemon beat in its folder is not believed (nor the other way round)
    for who, other in (("explorer", "daemon"), ("daemon", "explorer")):
        path = heartbeat.day_file(tmp_path, T0, who)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'{{"at": {T0}, "who": "{other}", "period_s": 30}}\n')
    assert heartbeat.read(tmp_path, T0 - 1, T0 + 1) == []
    heartbeat.beat(tmp_path, "daemon", now=T0 + 1, due=True, worked=True, period_s=30)
    heartbeat.explorer_beat(tmp_path, now=T0 + 2, due=True, worked=False)
    assert [b["who"] for b in heartbeat.read(tmp_path, T0 - 1, T0 + 3)] == ["daemon", "explorer"]


# -- a crawl that outlasts a tick beats during the crawl, tied to progress ---------------------------------------------
TICK = 30.0  # the daemon's own period, on a clock that only moves when the loop would sleep (see ``_StandInClock``)


class _StandInClock:
    """The loop's sleeps move this clock instead of waiting, so a slow machine can't make a beat late. On the real clock
    these tests failed on a Windows runner that stalled for over 0.1 s: four beats of a working crawl counted as lost."""

    def __init__(self, monkeypatch):
        import asyncio
        import time
        self.t, self.wall = 1000.0, time.time()
        clock = self

        class Loop(asyncio.SelectorEventLoop):
            def __init__(self):
                super().__init__()
                real = self._selector.select

                def select(timeout=None):
                    if timeout and timeout > 0:
                        clock.t += timeout
                    return real(0)
                self._selector.select = select

            def time(self):
                return clock.t

        async def inline(f, /, *args, **kw):  # no threads: this clock would run past a thread's work
            return f(*args, **kw)

        self.loop = Loop
        monkeypatch.setattr(time, "monotonic", lambda: self.t)
        monkeypatch.setattr(time, "time", self.now)
        if hasattr(time, "CLOCK_BOOTTIME"):  # the sleep meter's clock: this stand-in machine is never suspended
            monkeypatch.setattr(time, "clock_gettime", lambda _clock: self.t)
        monkeypatch.setattr(asyncio, "to_thread", inline)

    def now(self):
        return self.wall + self.t - 1000.0

    def run(self, coro):
        import asyncio
        loop = self.loop()
        try:
            asyncio.set_event_loop(loop)
            return loop.run_until_complete(coro)
        finally:
            asyncio.set_event_loop(None)
            loop.close()


def _crawls(env, monkeypatch, crawls):
    """Replace the crawl with fakes: each ``(seconds, every)`` lasts ``seconds`` and finishes a request (a ``fetches``
    row, which is what a finished request leaves) every ``every`` seconds (None: it finishes none). Runs one tick each."""
    import asyncio
    clock = _StandInClock(monkeypatch)
    todo = list(crawls)
    env.scheduler.now = clock.now  # the beats and uptime.read share the stand-in clock

    async def run_once(**_):
        seconds, every = todo.pop(0)
        end = clock.t + seconds
        while clock.t < end:
            if every:
                env.conn.execute("INSERT INTO fetches(ts, source, url, status) VALUES (?,?,?,?)",
                                 (clock.now(), "confs", "https://example.invalid/p", 200))
            await asyncio.sleep(every or 0.5)

    async def go():
        stop = asyncio.Event()
        ticks = []
        env.scheduler.run_once = run_once
        env.scheduler.after_tick = lambda: (ticks.append(1), len(ticks) == len(crawls) and stop.set())
        await asyncio.wait_for(env.scheduler.daemon(stop=stop, tick_s=TICK), TICK * 40)
    clock.run(go())


def _uptime_of(home):
    import time

    from ninshubur import uptime
    return uptime.read(home, time.time(), 1)


def test_a_crawl_of_a_hundred_seconds_with_requests_finishing_is_never_lost(home, monkeypatch):
    env = _daemon_env(home)
    _crawls(env, monkeypatch, [(100, 1)] * 2)
    r = _uptime_of(home).streams["daemon"]
    assert r.lost == 0 and r.worked >= 2


def test_a_crawl_with_no_progress_for_five_periods_loses_those_periods_with_their_own_why(home, monkeypatch):
    env = _daemon_env(home)
    _crawls(env, monkeypatch, [(0.0, None), (TICK * 5.9, None)])  # beats 0.4 (not judged), then 1.4 to 5.4: half a period to either side
    rep = _uptime_of(home)
    assert rep.why_lost.get("crawl_stalled") == 5
    assert rep.streams["daemon"].lost == 5


def test_a_crawl_counts_its_first_beat_from_the_previous_beat_not_from_its_own_start():
    """The tick's sleep is one period; what the tick does before the crawl comes on top. Counted from the crawl's start,
    3 s of that (a slow DNS answer) put the first beat 45 s after the previous one, and uptime called a working cycle lost."""
    from ninshubur.schedule import FIRST_CRAWL_BEAT, first_crawl_beat_wait
    assert FIRST_CRAWL_BEAT == 0.4
    assert first_crawl_beat_wait(30, None) == 12     # the daemon's first tick: no beat before it
    assert first_crawl_beat_wait(30, 30) == 12       # the crawl began right after the sleep
    assert first_crawl_beat_wait(30, 33) == 9        # 3 s of work before the crawl come off the wait
    assert first_crawl_beat_wait(30, 42) == 0        # and from 12 s on the first beat is at once
    assert first_crawl_beat_wait(30, 300) == 0
    assert first_crawl_beat_wait(30, 5) == 12        # never longer than the share of a tick
    for since in (30, 31.5, 36, 41.9):               # so the two beats are 1.4 periods apart, under the 1.5 that is lost
        assert since + first_crawl_beat_wait(30, since) == pytest.approx(42)
