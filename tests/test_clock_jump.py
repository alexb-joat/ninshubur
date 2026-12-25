# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One clock reading far ahead deletes nothing and stops nothing; a computer that really was off goes on after a short wait."""
from __future__ import annotations

from pathlib import Path

import pytest

from ninshubur import clockwatch, control, health, heartbeat, orders
from ninshubur.db import connect, one, rows, uj
from ninshubur.erase import last_sweep
from ninshubur.logs import read_jsonl
from tests.conftest import NOW, Env, write_config
from tests.test_schedule import one_tick, routes_with_hn

DAY = 86400.0
TABLES = ("items", "quarantine", "snapshots", "taint_events", "fetches")


@pytest.fixture
def env(home):
    write_config(home)
    env = Env(home, routes_with_hn())
    env.scheduler.machine = lambda: None  # the real machine's hours up say nothing about an invented clock
    env.run_once()
    one_tick(env)
    env.clock.advance(60)
    for n in range(1, 21):
        heartbeat.day_file(home, NOW - n * DAY).write_text("{}\n")
    return env


def kept(env) -> dict:
    out = {t: one(env.conn, f"SELECT COUNT(*) AS n FROM {t}")["n"] for t in TABLES}  # noqa: S608 — table names of this file
    out["persons"] = one(env.conn, "SELECT COUNT(*) AS n FROM entities WHERE type='person'")["n"]
    out["live"] = one(env.conn, "SELECT COUNT(*) AS n FROM suggestions WHERE status IN ('new','held')")["n"]
    out["health"] = {r["name"]: r["health"] for r in rows(env.conn, "SELECT name, health FROM sources")}
    return out


def old_beats(env) -> int:
    return sum(heartbeat.day_file(env.home, NOW - n * DAY).exists() for n in range(1, 21))


def ticks(env, hours: float, step: float = 600) -> None:
    for _ in range(int(hours * 3600 / step)):
        env.clock.advance(step)
        one_tick(env)


def codes(env) -> list[str]:
    return [r.code for r in health.check(env.home, env.clock.t).why]


@pytest.mark.parametrize("days", [3, 20, 45, 100, 400])
def test_a_jump_ahead_and_back_deletes_and_stops_nothing(env, days):
    before, calls, right = kept(env), len(env.seen.calls), env.clock.t
    assert before["persons"] and before["quarantine"] and before["snapshots"]
    env.clock.t = right + days * DAY
    one_tick(env)
    env.clock.advance(60)
    one_tick(env)
    ahead = kept(env)
    if days > 4:  # right after a gap that long it does nothing at all
        assert ahead == before and len(env.seen.calls) == calls and codes(env)[0] == "clock_jump"
    else:  # as after a weekend off: it fetches, and nothing goes by age
        assert ahead["persons"] == before["persons"] and ahead["health"] == before["health"] and "clock_jump" not in codes(env)
    ticks(env, 0.5)  # it fetches again, and still deletes and stops nothing
    env.clock.t = right + 120
    one_tick(env)
    ticks(env, 1)
    after = kept(env)
    assert after["health"] == before["health"] and old_beats(env) == 20 and "clock_jump" not in codes(env)
    assert all(after[k] >= before[k] for k in (*TABLES, "persons"))


def test_a_jump_of_two_days_stops_no_source_whose_review_ends_tomorrow(env):
    env.clock.t = env.cfg.sources["confs"].review_due_at() - DAY
    ticks(env, 4)
    env.conn.execute("UPDATE entities SET retention_until=? WHERE type='person'", (env.clock.t + DAY,))
    before, right = kept(env), env.clock.t
    assert before["health"]["confs"] == "ok" and before["persons"]
    env.clock.t = right + 2 * DAY
    one_tick(env)
    env.clock.t = right + 60
    one_tick(env)
    after = kept(env)
    assert after["health"] == before["health"] and after["persons"] == before["persons"]
    env.clock.t = right + 2 * DAY  # and when the day has really come, it stops and goes, an hour later
    one_tick(env)
    ticks(env, 1.2)
    assert kept(env)["health"]["confs"] == "review_overdue" and kept(env)["persons"] == 0


def test_a_computer_that_was_off_for_long_waits_says_so_and_goes_on(env):
    env.clock.advance(400 * DAY)
    one_tick(env)
    h = health.check(env.home, env.clock.t)
    assert h.state == "degraded" and "400 days ahead" in h.why[0].text and "10 minutes" in h.why[0].text
    ticks(env, 1.5)
    assert "clock_jump" not in codes(env)
    ticks(env, 1.4)
    assert kept(env)["persons"]
    ticks(env, 0.4)
    now = kept(env)
    assert now["persons"] == now["quarantine"] == 0 and set(now["health"].values()) == {"review_overdue"}
    assert "clock_jump" not in codes(env)
    assert [e["event"] for e in read_jsonl(env.home / "logs" / "policy.jsonl") if e["event"] in ("clock_wait", "clock_settled")] == \
        ["clock_wait", "clock_settled"]


def test_what_ran_before_another_jump_does_not_vouch_for_it(env):
    env.clock.advance(100 * DAY)
    one_tick(env)
    ticks(env, 2.5)
    env.clock.advance(300 * DAY)
    one_tick(env)
    assert codes(env)[0] == "clock_jump"
    ticks(env, 2.5)
    assert kept(env)["persons"]  # believed so far: 100 days


@pytest.mark.parametrize("off_h", [1, 10, 64, 88])
def test_a_night_or_a_weekend_off_fetches_at_once_and_raises_no_alarm(env, off_h):
    env.conn.execute("UPDATE sources SET next_due_at=0")
    calls = len(env.seen.calls)
    env.clock.advance(off_h * 3600)
    one_tick(env)
    assert len(env.seen.calls) > calls and "clock_jump" not in codes(env)
    swept = last_sweep(env.conn)[0]
    ticks(env, 1.2)
    assert last_sweep(env.conn)[0] > swept


def test_a_new_folder_does_not_wait(home):
    write_config(home)
    env = Env(home, routes_with_hn())
    one_tick(env)
    assert env.seen.calls and last_sweep(env.conn)[0] is not None and "clock_jump" not in codes(env)


def test_a_folder_of_an_older_version_is_guarded_from_its_first_tick(home):
    write_config(home)
    env = Env(home, routes_with_hn())
    env.run_once()
    before = kept(env)
    env.clock.advance(400 * DAY)
    one_tick(env)
    assert kept(env) == before


def test_a_run_by_a_person_sweeps_at_once(env):
    env.clock.advance(400 * DAY)
    env = Env(env.home, routes_with_hn(), clock=env.clock, admit=False)  # `run` is a process of its own, and asks no clock
    assert env.scheduler.retention_sweep()["persons"] and kept(env)["persons"] == 0


def test_a_renewed_review_is_not_lost_to_a_wrong_clock(env):
    from ninshubur.ingest import _day
    src = env.cfg.sources["confs"]
    env.ingestor._stop_for_review("confs", _day(src.reviewed_at_ts() - 100 * DAY), "ok", None)
    reason = env.source("confs")["health_reason"]
    env.conn.execute("DELETE FROM admissions WHERE source='confs'")  # renewed in the config, not tested yet
    env.clock.advance(src.review_due_at() - env.clock.t + 60)
    env.ingestor.known_time = NOW
    env.scheduler.sync_sources()
    assert env.source("confs")["health_reason"] == reason


def test_a_suggestion_does_not_expire_while_the_clock_is_unsure(env, monkeypatch):
    from ninshubur.analyze.suggest import Suggester
    seen = []
    monkeypatch.setattr(Suggester, "expire", lambda self, age_now=None: seen.append(age_now))
    sug = Suggester.__new__(Suggester)
    sug._rekey, sug._retire = {}, set()  # as __init__ leaves them
    sug.conn, sug.policy, sug.now, sug.profiles = env.conn, env.policy, env.clock.now, {}
    sug.refresh_resolver = lambda: None
    monkeypatch.setattr("ninshubur.analyze.suggest.rollup", lambda *a: None)
    sug.build_all(age_now=NOW)
    sug.build_all()
    assert seen == [NOW, None]


def test_old_beat_files_go_on_the_third_day_not_on_one_reading(tmp_path):
    def beat(at):
        heartbeat.beat(tmp_path, "explorer", now=at, due=False, worked=False, period_s=3600)
    for n in range(3):
        beat(NOW + n * DAY)
    for at in (NOW + 400 * DAY, NOW + 401 * DAY):
        beat(at)
        assert heartbeat.day_file(tmp_path, NOW, "explorer").exists()
    beat(NOW + 402 * DAY)
    assert not heartbeat.day_file(tmp_path, NOW, "explorer").exists()


def test_an_order_s_days_are_judged_by_the_time_that_is_believed(monkeypatch, tmp_path):
    class Listed:
        id, state = "x", "running"
    judged = []
    monkeypatch.setattr(orders, "load_running", lambda home: [Listed])
    monkeypatch.setattr(orders, "load_with_sha", lambda home, i: (Listed, "sha"))
    monkeypatch.setattr(orders, "stop_met", lambda o, home, now: judged.append(now))
    orders.finish_met(tmp_path, NOW + 9 * DAY)
    orders.finish_met(tmp_path, NOW + 9 * DAY, age_now=NOW)
    assert judged == [NOW + 9 * DAY, NOW]


def test_the_stored_state_survives_a_restart_and_junk(env):
    env.clock.advance(400 * DAY)
    one_tick(env)
    assert uj(one(env.conn, "SELECT value FROM meta WHERE key='clock'")["value"])["at"] == env.clock.t
    env2 = Env(env.home, routes_with_hn(), clock=env.clock, admit=False)
    env.clock.advance(60)
    one_tick(env2)
    assert kept(env2)["persons"]
    for junk in ("junk", "[1, 2]", "7", "{}", '{"known": null, "at": null}', '{"known": "x", "at": 1}', '{"known": Infinity, "at": NaN}',
                 '{"known": 1, "at": 1, "stretch": null}', '{"known": 1, "at": 1, "other": 1}'):
        env.conn.execute("UPDATE meta SET value=? WHERE key='clock'", (junk,))
        one_tick(env2)
        assert kept(env2)["persons"], junk
        health.check(env.home, env.clock.t)


def live(home: Path, period_d: float, on_s: float, days: int = 364, unset_s: int = 0) -> dict:
    """The clock's rule alone, 30 s ticks: a computer on for ``on_s`` every ``period_d`` days, whose clock reads 1970 for the first
    ``unset_s``. When it could fetch (session numbers) and how far, at most, the time that ages are judged by lay behind (days)."""
    conn = connect(path=home / "clock.db")
    fetched, lag = [], 0.0
    clockwatch.look(conn, NOW, 30)
    for n in range(1, int(days / period_d) + 1):
        t, up = NOW + n * period_d * DAY, (f"start {n}", 60.0)
        for k in range(int(on_s / 30)):
            unset = k * 30 < unset_s
            s, _ = clockwatch.look(conn, 1000 + k * 30 if unset else t + k * 30, 30, (up[0], up[1] + k * 30))
            if not s.hold and not unset and n not in fetched:
                fetched.append(n)
            if not unset:
                lag = max(lag, (t + k * 30 - s.known) / DAY)
    conn.close()
    return {"sessions": int(days / period_d), "fetched": fetched, "lag": lag}


LIVES = [(7, 174), (7, 30), (5, 59), (4.5, 30), (1, 5), (1, 10), (1, 30), (1, 61), (3, 45), (5, 5)]


@pytest.mark.parametrize("period_d, on_min", LIVES)
def test_every_normal_life_of_a_computer_fetches_and_sweeps(tmp_path, period_d, on_min):
    got = live(tmp_path, period_d, on_min * 60)
    assert got["lag"] <= 2 * period_d + 0.1, got  # two sessions, however short
    assert len(got["fetched"]) >= got["sessions"] // (3 if on_min < 10 and period_d > 4 else 1), got


@pytest.mark.parametrize("unset_s", [30, 120, 600])
def test_a_clock_that_is_unset_at_every_start_moves_the_believed_time_never_back(tmp_path, unset_s):
    got = live(tmp_path, 1, 30 * 60, unset_s=unset_s)
    assert got["lag"] <= 2.1, got


def test_a_computer_whose_clock_is_unset_at_every_start_still_sweeps(env):
    env.conn.execute("UPDATE entities SET retention_until=? WHERE type='person'", (NOW + 20 * DAY,))
    for day in range(1, 26):
        env.clock.t = 1000.0
        one_tick(env)
        env.clock.t = NOW + day * DAY
        one_tick(env)
        ticks(env, 0.5, step=300)
        assert "clock_was_ahead" not in codes(env)
    assert kept(env)["persons"] == 0


def test_two_jumps_while_the_machine_runs_are_not_two_sessions(env):
    before, start = kept(env), env.clock.t
    env.scheduler.machine = lambda: ("one start", up)
    up = 5000.0
    for days in (400, 401):
        env.clock.t = start + days * DAY
        one_tick(env)
        for _ in range(10):
            env.clock.advance(30)
            up += 30
            one_tick(env)
    after = kept(env)
    assert after["persons"] == before["persons"] and after["health"] == before["health"]


def test_what_the_rule_costs_a_clock_that_is_wrong_on_two_days_is_believed(env):
    env.clock.t = start = env.clock.t + 400 * DAY
    one_tick(env)
    ticks(env, 0.5, step=60)
    assert kept(env)["persons"]  # one session, however wrong, deletes nothing
    env.clock.t = start + DAY
    one_tick(env)
    assert kept(env)["persons"]
    ticks(env, 0.1, step=60)
    assert kept(env)["persons"] == 0


@pytest.mark.parametrize("period, on_min, sessions, due", [(1, 5, 2, 2), (7, 30, 2, 2), (5, 5, 3, 2), (5, 5, 3, 3), (5, 5, 3, 4)])
def test_short_sessions_delete_what_is_due(env, period, on_min, sessions, due):
    """Due just after a session: deleted in the second one after it (5 minutes every 5 days: in the third at the latest, for the 10 minutes' wait)."""
    start = env.clock.t
    n = gone = 0
    env.conn.execute("UPDATE entities SET retention_until=? WHERE type='person'", (start + due * period * DAY + 3600,))
    while not gone and n < 20:
        n += 1
        env.clock.t = start + n * period * DAY
        one_tick(env)
        ticks(env, on_min / 60, step=30)
        gone = kept(env)["persons"] == 0
    assert due < n <= due + sessions, n


def test_status_shows_when_the_sweep_ran_not_the_time_it_went_by(env):
    env.clock.advance(3 * DAY)
    one_tick(env)
    assert last_sweep(env.conn)[0] == env.clock.t


def test_health_names_the_clock_and_the_deletion_after_a_wrong_time_was_believed(env):
    right, before = env.clock.t, kept(env)
    env.clock.t = right + 400 * DAY
    one_tick(env)
    ticks(env, 3.2)
    now = kept(env)
    assert now["persons"] == 0
    env.clock.t = right + 4 * 3600
    one_tick(env)
    assert "clock_was_ahead" not in codes(env)  # not on one reading
    ticks(env, 5)
    row = next(r for r in health.check(env.home, env.clock.t).why if r.code == "clock_was_ahead")
    assert "400 days" in row.text and f"{before['persons']} person records" in row.text
    assert f"{before['snapshots'] - now['snapshots']} saved pages" in row.text and f"{len(before['health'])} sources" in row.text
    env.clock.advance(15 * DAY)
    assert "clock_was_ahead" not in codes(env)


def test_a_short_session_computer_comes_back_from_a_wrong_time_it_believed(env):
    start = env.clock.t
    for n in (400, 401):
        env.clock.t = start + n * DAY
        one_tick(env)
        ticks(env, 0.1, step=60)
    state = clockwatch.load(env.conn)
    assert state.known > start + 399 * DAY
    for n in range(1, 61):
        env.clock.t = start + n * DAY
        one_tick(env)
        ticks(env, 0.5, step=300)
        if n == 2:
            assert clockwatch.load(env.conn).known < start + 3 * DAY
    env.conn.execute("UPDATE entities SET retention_until=? WHERE type='person'", (start + 200 * DAY,))
    env.clock.t = start + 300 * DAY
    one_tick(env)
    assert env.ingestor.age_now() < start + 61 * DAY


@pytest.mark.parametrize("unset, believed", [(1000.0, False), (NOW + 5 * DAY, False), (1000.0, True)])
def test_a_clock_that_starts_at_the_same_date_every_time_pulls_nothing_back(tmp_path, unset, believed):
    conn = connect(path=tmp_path / "clock.db")
    clockwatch.look(conn, NOW, 30)
    s = clockwatch.load(conn)
    s.known = NOW + (400 if believed else 20) * DAY
    clockwatch.save(conn, s)
    for n in range(21, 41):
        for k in range(40):  # 10 minutes at the old date, 10 at the right one
            t = (unset if k < 20 else NOW + n * DAY) + k * 30
            s, _ = clockwatch.look(conn, t, 30, (f"start {n}", 60.0 + k * 30))
            if not believed:
                assert s.known >= NOW + 20 * DAY
        if n > 23:
            assert abs(NOW + n * DAY - s.known) < 2.1 * DAY
    conn.close()


def test_health_says_nothing_of_deletions_when_a_clock_is_only_set_back(env):
    env.conn.execute("UPDATE entities SET retention_until=? WHERE type='person'", (env.clock.t + 11 * DAY,))
    for _ in range(12):
        env.clock.advance(DAY)
        one_tick(env)
        ticks(env, 1.2)
    assert kept(env)["persons"] == 0
    stop = control.stop_path(env.home)
    stop.write_text("")  # or the pacing would wait the invented clock forward again
    env.clock.advance(-10 * DAY)
    one_tick(env)
    ticks(env, 1)
    stop.unlink()
    assert "clock_was_ahead" not in codes(env)


def test_health_says_nothing_when_a_wrong_time_cost_nothing(env):
    right = env.clock.t
    env.clock.t = right + 6 * DAY
    one_tick(env)
    ticks(env, 3.2)
    before = kept(env)
    env.clock.t = right + 4 * 3600
    one_tick(env)
    ticks(env, 1)
    assert before["persons"] and "clock_was_ahead" not in codes(env)


def test_health_says_nothing_of_a_wrong_clock_after_a_long_time_off(env):
    env.clock.advance(400 * DAY)
    one_tick(env)
    ticks(env, 4)
    env.clock.advance(-600)
    one_tick(env)
    ticks(env, 1)
    assert "clock_was_ahead" not in codes(env)


def test_a_weekly_computer_fetches_and_sweeps_for_twelve_weeks(env):
    env.conn.execute("UPDATE entities SET retention_until=? WHERE type='person'", (NOW + 8 * DAY,))
    calls = len(env.seen.calls)
    start = env.clock.t
    for week in range(1, 5):
        env.clock.t = start + week * 7 * DAY
        one_tick(env)
        ticks(env, 2.9)
    assert len(env.seen.calls) > calls and kept(env)["persons"] == 0
    assert env.clock.t - last_sweep(env.conn)[0] < 15 * DAY


def test_a_second_jump_during_a_wait_deletes_nothing_by_its_own_reading(env):
    env.clock.advance(2 * 3600)
    one_tick(env)
    ticks(env, 59.5 / 60, step=30)
    right = env.clock.t
    env.conn.execute("UPDATE entities SET retention_until=? WHERE type='person'", (right + DAY,))
    before = kept(env)
    env.clock.t = right + 3.9 * DAY
    for _ in range(20):
        one_tick(env)
        env.clock.advance(30)
    after = kept(env)
    assert after["persons"] == before["persons"] and after["health"] == before["health"]


def test_health_does_not_say_the_daemon_last_ran_long_ago(env):
    for _ in range(3):
        env.clock.advance(7 * DAY)
        one_tick(env)
        row = next(r for r in health.check(env.home, env.clock.t).why if r.code == "clock_jump")
        assert "7 days" in row.text
        ticks(env, 5 / 60, step=60)
