# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur score`` by day on a machine that is off or asleep for part of it: each day's uptime agrees with the total and
with ``ninshubur uptime``, and time in which the machine was on and Ninshubur failed stays lost. Then a database that cannot
be read, which is said and never stored as a day with nothing in it. Invented history, fake clock, no network."""
from __future__ import annotations

import json
import random
import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from ninshubur import heartbeat, score, uptime
from ninshubur.__main__ import main
from ninshubur.explorer import frontier, store

HOUR, DAY = 3600.0, 86400.0
D0 = datetime(2026, 12, 7, tzinfo=UTC).timestamp()
TICK = 300.0


def t(day: int, hour: float) -> float:
    return D0 + day * DAY + hour * HOUR


def daemon(home, a, b, *, boot, slept=0.0):
    """Daemon beats from ``a`` to before ``b``, all worked; the first says how long the machine was suspended before it."""
    while a < b:
        heartbeat.beat(home, "daemon", now=a, due=True, worked=True, period_s=TICK, boot=boot, slept_s=slept)
        a, slept = a + TICK, 0.0


def explorer(home, a, b):
    while a < b:
        heartbeat.explorer_beat(home, now=a, due=True, worked=True, online=True)
        a += HOUR


def laptop(home, how: str, days: int = 3):
    """On from 08:00 to 18:00, everything works; at night off (a new boot each morning) or suspended (one boot)."""
    for d in range(days):
        daemon(home, t(d, 8), t(d, 18), boot=t(d, 8) - 30 if how == "off" else t(0, 8) - 30,
               slept=14 * HOUR - 30 if how == "suspended" and d else 0.0)
        explorer(home, t(d, 8) + 120, t(d, 18))


def by_day(s: dict, who: str) -> list[tuple | None]:
    return [(u["worked"], u["n"]) if (u := r["uptime"].get(who)) else None for r in s["rows"]]


def agrees(home, now: float, days: int) -> dict:
    """The summary, after checking that its days add up to its total and that the total is what ``ninshubur uptime`` says."""
    s = score.summary(home, now, days)
    for who, whole in s["uptime"].items():
        for k in ("worked", "lost", "n"):
            assert sum(r["uptime"][who][k] for r in s["rows"] if who in r["uptime"]) == whole[k], (who, k)
    assert sum(r["uptime_excused_h"] for r in s["rows"]) == pytest.approx(s["uptime_excused_h"], abs=0.01 * days)
    rep = uptime.compute(heartbeat.read(home, now - days * DAY, now), now, days)
    assert {w: (x.worked, x.lost) for w, x in rep.streams.items()} == {w: (u["worked"], u["lost"]) for w, u in s["uptime"].items()}
    return s


# -- asleep or off: not lost ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("how", ["off", "suspended"])
def test_a_laptop_away_at_night_has_full_days(tmp_path, how):
    laptop(tmp_path, how)
    s = agrees(tmp_path, t(2, 18), 3)
    assert by_day(s, "explorer") == [(10, 10)] * 3
    assert by_day(s, "daemon") == [(120, 120)] * 3
    # counted from the first beat (day 1, 08:00): the evening; then night and evening; then the night (a beat 30 s after the boot)
    assert [r["uptime_excused_h"] for r in s["rows"]] == pytest.approx([6, 14, 8], abs=0.1)


@pytest.mark.parametrize("how", ["off", "suspended"])
def test_one_day_alone_and_its_stored_row_and_the_ranking_have_no_false_loss(tmp_path, how):
    laptop(tmp_path, how)
    now = t(2, 18)
    one = score.summary(tmp_path, now, 1)
    assert (one["uptime"]["explorer"]["worked"], one["uptime"]["explorer"]["n"]) == (10, 10)
    assert score.losses(tmp_path, now, 1)["causes"] == []
    score.store_today(tmp_path, now)
    row = score.stored(tmp_path)[score.day_of(now)]
    assert (row["uptime"]["explorer"]["n"], row["uptime"]["daemon"]["n"], row["uptime"]["daemon"]["lost"]) == (10, 120, 0)


def test_a_past_day_asked_for_alone_reads_the_beat_of_the_next_morning(tmp_path):
    laptop(tmp_path, "off")
    row = score.daily_row(tmp_path, score.day_of(D0), t(2, 18))
    assert (row["uptime"]["explorer"]["worked"], row["uptime"]["explorer"]["n"]) == (10, 10)


def test_a_suspend_across_midnight_costs_neither_day(tmp_path):
    daemon(tmp_path, t(0, 8), t(0, 23), boot=t(0, 7))
    daemon(tmp_path, t(1, 1), t(1, 12), boot=t(0, 7), slept=2 * HOUR - 30)
    explorer(tmp_path, t(0, 8) + 120, t(0, 23))
    explorer(tmp_path, t(1, 1) + 120, t(1, 12))
    s = agrees(tmp_path, t(1, 12), 2)
    assert (by_day(s, "explorer"), by_day(s, "daemon")) == ([(15, 15), (11, 11)], [(180, 180), (132, 132)])


def test_days_the_machine_was_off_whole_have_no_uptime_and_are_excused(tmp_path):
    for d in (0, 4):
        daemon(tmp_path, t(d, 8), t(d, 18), boot=t(d, 8) - 30)
        explorer(tmp_path, t(d, 8) + 120, t(d, 18))
    s = agrees(tmp_path, t(4, 18), 5)
    assert by_day(s, "explorer") == [(10, 10), None, None, None, (10, 10)]
    assert [r["uptime_excused_h"] for r in s["rows"]][1:4] == [24, 24, 24]


# -- on and failing: lost --------------------------------------------------------------------------------------------------------
def test_a_crash_just_before_midnight_is_lost_on_both_days(tmp_path):
    daemon(tmp_path, t(0, 8), t(0, 23) + 51 * 60, boot=t(0, 7))   # last beat 23:50, back at 06:00 with the same boot
    daemon(tmp_path, t(1, 6), t(1, 12), boot=t(0, 7))
    explorer(tmp_path, t(0, 8) + 120, t(0, 23))                   # last run 22:02, back at 06:02
    explorer(tmp_path, t(1, 6) + 120, t(1, 12))
    s = agrees(tmp_path, t(1, 12), 2)
    assert [r["uptime"]["daemon"]["lost"] for r in s["rows"]] == [1, 72]     # 23:55; 00:00 to 05:55
    assert [r["uptime"]["explorer"]["lost"] for r in s["rows"]] == [1, 6]    # 23:02; 00:02 to 05:02


def test_a_beat_that_never_comes_back_is_lost_on_every_day_since(tmp_path):
    daemon(tmp_path, t(0, 8), t(2, 12), boot=t(0, 7))
    explorer(tmp_path, t(0, 8) + 120, t(0, 12))                   # the last run is 11:02 on the first day
    s = agrees(tmp_path, t(2, 12), 3)
    assert [r["uptime"]["explorer"]["lost"] for r in s["rows"]] == [12, 24, 12]
    assert by_day(s, "daemon") == [(192, 192), (288, 288), (144, 144)]


def test_everything_dead_and_never_back_is_lost(tmp_path):
    daemon(tmp_path, t(0, 8), t(0, 23), boot=t(0, 7))
    s = agrees(tmp_path, t(2, 12), 3)
    assert [r["uptime"]["daemon"]["lost"] for r in s["rows"]] == [12, 288, 144]


def test_an_explorer_that_stays_dead_after_the_machine_woke_is_lost_from_then_on(tmp_path):
    laptop(tmp_path, "suspended", days=1)
    daemon(tmp_path, t(1, 8), t(1, 18), boot=t(0, 8) - 30, slept=14 * HOUR - 30)   # no explorer run on the second day
    s = agrees(tmp_path, t(1, 18), 2)
    assert by_day(s, "explorer")[0] == (10, 10)
    assert by_day(s, "explorer")[1] in ((0, 9), (0, 10))


def test_a_daemon_dead_before_the_power_off_is_lost_while_the_explorer_shows_the_machine_was_on(tmp_path):
    daemon(tmp_path, t(0, 8), t(0, 18), boot=t(0, 8) - 30)        # dead after 17:55; the machine is on until 23:10
    explorer(tmp_path, t(0, 8) + 120, t(0, 23) + 180)             # last run 23:02
    daemon(tmp_path, t(1, 8), t(1, 12), boot=t(1, 8) - 30)
    explorer(tmp_path, t(1, 8) + 120, t(1, 12))
    s = agrees(tmp_path, t(1, 12), 2)
    lost = [r["uptime"]["daemon"]["lost"] for r in s["rows"]]
    assert 59 <= lost[0] <= 62 and lost[1] == 0                   # 18:00 to 23:02
    assert [r["uptime"]["explorer"]["lost"] for r in s["rows"]] == [0, 0]


def test_the_days_add_up_whatever_happened(tmp_path):
    rng = random.Random(1225)
    for i in range(12):
        home, a, boot = tmp_path / str(i), t(0, rng.random() * 8), t(0, 0) - 60
        while a < t(4, 0):
            b = a + rng.uniform(0.3, 20) * HOUR
            if rng.random() < 0.8:
                daemon(home, a, b, boot=boot, slept=0.0)
            if rng.random() < 0.8:
                explorer(home, a + 100, b)
            gap = rng.uniform(0.1, 30) * HOUR
            how = rng.choice(["off", "suspended", "crash"])
            a = b + gap
            if how == "off":
                boot = a - 20
            elif how == "suspended":
                heartbeat.beat(home, "daemon", now=a, due=False, worked=False, period_s=TICK, boot=boot, slept_s=gap)
        agrees(home, t(4, 5), 5)


# -- a database that cannot be read ----------------------------------------------------------------------------------------------
@pytest.fixture
def filled(tmp_path, monkeypatch):
    """A home with three URLs waiting and today's good row stored."""
    conn = store.connect(tmp_path)
    with conn:
        for stmt in frontier.SCHEMA:
            conn.execute(stmt)
        for i in range(3):
            conn.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status) VALUES (?,?,?,?,?,?,?)",
                         (f"https://s{i}.example/p", f"s{i}.example", f"s{i}.example", "x", 0, t(0, 1), "queued"))
    conn.close()
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path))
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: t(0, 12))
    assert main(["score", "--days", "1"]) == 0
    return tmp_path


def _damage(db):
    raw = bytearray(db.read_bytes())
    raw[:100] = bytes(100)
    db.write_bytes(raw)


def _empty(db):
    db.write_bytes(b"")


def _old_columns(db):
    conn = sqlite3.connect(db)
    conn.execute("ALTER TABLE explorer_frontier RENAME COLUMN added_at TO added")
    conn.close()


@pytest.mark.parametrize("spoil", [_damage, _empty, _old_columns])
@pytest.mark.parametrize("args", [[], ["--json"], ["--losses"], ["--losses", "--json"], ["--no-store"]])
def test_an_unreadable_explorer_database_is_said_and_keeps_the_good_row(filled, capsys, spoil, args):
    before = score.store_path(filled).read_bytes()
    assert json.loads(before)["waiting"]["urls"] == 3
    capsys.readouterr()
    spoil(filled / "explorer" / "explorer.db")
    assert main(["score", "--days", "1", *args]) == 1
    out = capsys.readouterr()
    assert out.out == "" and "the explorer's database could not be read" in out.err and len(out.err.splitlines()) == 1
    assert score.store_path(filled).read_bytes() == before


def test_a_database_locked_for_too_long_is_not_an_empty_one(filled, monkeypatch, capsys):
    before = score.store_path(filled).read_bytes()

    def locked(home=None, path=None):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(score, "connect_readonly", locked)
    assert main(["score"]) == 1
    assert "could not be read (database is locked)" in capsys.readouterr().err
    assert score.store_path(filled).read_bytes() == before


def test_an_unreadable_main_database_is_named(filled, capsys):
    (filled / "ninshubur.db").write_bytes(b"not a database, only text" * 100)
    assert main(["score"]) == 1
    assert "the main database could not be read" in capsys.readouterr().err


def test_a_database_without_the_tables_yet_is_still_zeros(tmp_path):
    (tmp_path / "explorer").mkdir()
    conn = sqlite3.connect(tmp_path / "explorer" / "explorer.db")
    conn.execute("CREATE TABLE other(x)")
    conn.close()
    assert score.store_today(tmp_path, t(0, 12))["waiting"]["urls"] == 0


def test_the_page_says_the_database_could_not_be_read(filled, monkeypatch):
    monkeypatch.setattr("ninshubur.tryit._guard_get", lambda request: None)
    site, request = SimpleNamespace(home=filled, now=lambda: t(0, 12)), SimpleNamespace(path="/api/score?days=7")
    assert score.route(site, request)[0] == 200
    _damage(filled / "explorer" / "explorer.db")
    code, body = score.route(site, request)
    assert code == 503 and "the explorer's database could not be read" in body["error"]
