# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One clock reading far ahead deletes nothing and stops nothing; a computer that really was off goes on after a short wait."""
from __future__ import annotations

import pytest

from ninshubur import health, heartbeat, orders
from ninshubur.db import one, rows, uj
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
    if days > 4:
        assert ahead == before and len(env.seen.calls) == calls and codes(env)[0] == "clock_jump"
    else:  # as after a weekend off: it fetches, and nothing goes by age
        assert ahead["persons"] == before["persons"] and ahead["health"] == before["health"] and "clock_jump" not in codes(env)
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
    assert h.state == "degraded" and "400 days ahead" in h.why[0].text and "3 hours" in h.why[0].text
    ticks(env, 1.5)
    env.clock.advance(10 * 3600)  # the lid closed for a night: nothing lost, nothing counted
    one_tick(env)
    ticks(env, 1.4)
    assert kept(env)["persons"] and codes(env)[0] == "clock_jump"
    ticks(env, 0.4)
    now = kept(env)
    assert now["persons"] == now["quarantine"] == 0 and set(now["health"].values()) == {"review_overdue"}
    assert "clock_jump" not in codes(env)
    assert [e["event"] for e in read_jsonl(env.home / "logs" / "policy.jsonl") if e["event"] in ("clock_wait", "clock_settled")] == \
        ["clock_wait", "clock_settled"]


def test_another_jump_starts_the_wait_again(env):
    env.clock.advance(100 * DAY)
    one_tick(env)
    ticks(env, 2.5)
    env.clock.advance(300 * DAY)
    one_tick(env)
    ticks(env, 2.5)
    assert kept(env)["persons"] and codes(env)[0] == "clock_jump"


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
    assert env.scheduler.retention_sweep()["persons"] and kept(env)["persons"] == 0


def test_a_renewed_review_is_not_lost_to_a_wrong_clock(env):
    from ninshubur.ingest import _day
    src = env.cfg.sources["confs"]
    env.ingestor._stop_for_review("confs", _day(src.reviewed_at_ts() - 100 * DAY), "ok", None)
    reason = env.source("confs")["health_reason"]
    env.conn.execute("DELETE FROM admissions WHERE source='confs'")  # renewed in the config, not tested yet
    env.clock.advance(src.review_due_at() - env.clock.t + 60)
    env.ingestor.clock_held = True
    env.scheduler.sync_sources()
    assert env.source("confs")["health_reason"] == reason


def test_a_suggestion_does_not_expire_while_the_clock_is_unsure(env, monkeypatch):
    from ninshubur.analyze.suggest import Suggester
    seen = []
    monkeypatch.setattr(Suggester, "expire", lambda self, by_date=True: seen.append(by_date))
    sug = Suggester.__new__(Suggester)
    sug.conn, sug.policy, sug.now, sug.profiles = env.conn, env.policy, env.clock.now, {}
    sug.refresh_resolver = lambda: None
    monkeypatch.setattr("ninshubur.analyze.suggest.rollup", lambda *a: None)
    sug.build_all(expire_by_date=False)
    sug.build_all()
    assert seen == [False, True]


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


def test_an_order_does_not_end_by_its_days_while_the_clock_is_unsure(monkeypatch, tmp_path):
    class Order:
        much = {"stop": {"days": 2}}
    monkeypatch.setattr(orders, "running_since", lambda home, o: NOW)
    assert orders.stop_met(Order, tmp_path, NOW + 9 * DAY) and orders.stop_met(Order, tmp_path, NOW + 9 * DAY, days=False) is None


def test_the_stored_state_survives_a_restart_and_junk(env):
    env.clock.advance(400 * DAY)
    one_tick(env)
    assert uj(one(env.conn, "SELECT value FROM meta WHERE key='clock'")["value"])["since"] == env.clock.t
    env2 = Env(env.home, routes_with_hn(), clock=env.clock, admit=False)
    env.clock.advance(60)
    one_tick(env2)
    assert kept(env2)["persons"]
    env.conn.execute("UPDATE meta SET value='junk' WHERE key='clock'")
    one_tick(env2)
    assert kept(env2)["persons"]
