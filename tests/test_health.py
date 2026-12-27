# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur health``: ok, degraded or stopped, one test per stand-still rule and the all-clear case (fake clock)."""
from __future__ import annotations

import gc
import json
import os
import sqlite3

import pytest

from ninshubur import control, db, health, heartbeat
from ninshubur.__main__ import main
from ninshubur.db import connect
from ninshubur.explorer import killswitch, store
from ninshubur.explorer.frontier import SCHEMA as FRONTIER_SCHEMA
from ninshubur.explorer.handoff import INBOX_SCHEMA, out_dir
from ninshubur.pace import SharedPace, pace_path
from tests.conftest import DEFAULT_SOURCES, SAMPLES, Env, write_config, write_profiles
from tests.conftest import NOW as SAMPLES_NOW

NOW = 1_800_000_000.0
H = 3600.0


def codes(h):
    return [r.code for r in h.why]


# -- all clear ---------------------------------------------------------------------------------------------------------
def test_an_empty_data_folder_is_ok_with_no_reasons(home):
    h = health.check(home, NOW)
    assert (h.state, h.since, h.why) == ("ok", None, [])
    assert h.as_json() == {"state": "ok", "since": None, "why": []}


def test_a_running_installation_with_nothing_wrong_is_ok(home):
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    env = Env(home, {})
    env.scheduler.sync_sources()
    env.conn.execute("UPDATE sources SET next_due_at=?", (NOW + H,))
    env.conn.commit()
    conn = explorer_conn(home)
    conn.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status, fetched_at) "
                 "VALUES ('https://ex.org/a','ex.org','ex.org','s',0,?,'fetched',?)", (NOW - 5 * H, NOW - H))
    conn.commit()
    conn.close()
    assert health.check(home, NOW).state == "ok"


def test_beats_written_during_a_crawl_do_not_change_what_health_says(home):
    """A crawl that lasts minutes beats each period (`crawl_stalled` among them): health reads beats only for the time
    they excuse, so a run of them says neither more nor less than a quiet folder."""
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    env = Env(home, {})
    env.scheduler.sync_sources()
    env.conn.execute("UPDATE sources SET next_due_at=?", (NOW + H,))
    env.conn.commit()
    before = health.check(home, NOW).as_json()
    for i in range(6):
        heartbeat.beat(home, "daemon", now=NOW - 300 + 30 * i, due=True, worked=i % 2 == 0,
                       why="" if i % 2 == 0 else "crawl_stalled", online=True, period_s=30)
    assert health.check(home, NOW).as_json() == before == {"state": "ok", "since": None, "why": []}


# -- rule 1: a STOP file -----------------------------------------------------------------------------------------------
def test_the_global_stop_file_makes_it_stopped_since_the_time_in_the_note(home):
    control.stop(home, "odd traffic", by="alex", now=NOW - 600)
    h = health.check(home, NOW)
    assert (h.state, h.since, codes(h)) == ("stopped", NOW - 600, ["stop_file"])
    (r,) = h.why
    assert "All fetching is stopped" in r.text and "alex" in r.text and "ninshubur resume" in r.text
    assert r.since == NOW - 600


def test_the_explorers_stop_file_makes_it_stopped_too_and_its_reason_text_stays_out(home):
    """The 24 Nov false tripwire: the explorer's STOP file, while `status` said ok."""
    (home / "explorer").mkdir()
    killswitch.stop(home, "tripwire: 3 attempts to reach 127.0.0.1 at http://evil.example/x", by="tripwire", now=NOW - 7200)
    h = health.check(home, NOW)
    assert (h.state, h.since, codes(h)) == ("stopped", NOW - 7200, ["stop_file"])
    assert "The explorer is stopped" in h.why[0].text and "tripwire" in h.why[0].text
    assert "evil.example" not in json.dumps(h.as_json()) and "http" not in h.why[0].text.replace("https", "")


def test_a_stop_file_with_no_note_is_still_stopped_and_dated_by_the_file(home):
    p = control.stop_path(home)
    p.write_text("whatever")
    os.utime(p, (NOW - 100, NOW - 100))
    h = health.check(home, NOW)
    assert (h.state, h.since) == ("stopped", NOW - 100)


def test_while_stopped_the_consequences_stay_quiet(home):
    """A stopped crawler is overdue by design; the one STOP row says so."""
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    env = Env(home, {})
    env.scheduler.sync_sources()
    env.conn.execute("UPDATE sources SET next_due_at=?", (NOW - 100 * H,))
    env.conn.commit()
    control.stop(home, "x", now=NOW - 50 * H)
    assert codes(health.check(home, NOW)) == ["stop_file"]


# -- rule 2: no explorer page for 3 awake hours with URLs waiting ------------------------------------------------------
def explorer_conn(home):
    conn = store.connect(home)
    for stmt in FRONTIER_SCHEMA:
        conn.execute(stmt)
    return conn


def explorer_rows(home, *, queued_at=None, fetched_at=None, queued=1):
    conn = explorer_conn(home)
    for i in range(queued):
        conn.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status) "
                     "VALUES (?,?,?,?,0,?,'queued')", (f"https://ex.org/q{i}", "ex.org", "ex.org", "s", queued_at or NOW - 9 * H))
    if fetched_at is not None:
        conn.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status, fetched_at) "
                     "VALUES ('https://ex.org/done','ex.org','ex.org','s',0,?,'fetched',?)", (fetched_at - H, fetched_at))
    conn.commit()
    conn.close()


def spent(home, *rows):
    """The explorer's byte ledger: (hours ago, bytes)."""
    conn = explorer_conn(home)
    conn.executemany("INSERT INTO budget_ledger(ts, kind, amount) VALUES (?, 'bytes', ?)", [(NOW - h * H, n) for h, n in rows])
    conn.commit()
    conn.close()


def test_an_explorer_idle_because_the_day_s_bytes_are_used_up_says_so_and_when_there_is_room(home):
    explorer_rows(home, fetched_at=NOW - 4 * H, queued=7)
    spent(home, (30, 40_000_000), (22, 20_000_000), (4, 31_000_000))  # 51 MB in 24 h; the first 20 MB leave it in 2 h
    heartbeat.beat(home, "explorer", now=NOW - 600, due=True, worked=False, why="byte_budget", online=True, period_s=3600)
    h = health.check(home, NOW)
    assert (h.state, codes(h)) == ("degraded", ["explorer_idle"])
    assert "51 of 50 MB" in h.why[0].text and "in about 2 h" in h.why[0].text


def test_an_idle_explorer_whose_last_run_ended_for_another_reason_does_not_blame_the_bytes(home):
    explorer_rows(home, fetched_at=NOW - 5 * H, queued=7)
    spent(home, (4, 51_000_000))
    heartbeat.beat(home, "explorer", now=NOW - 2 * H, due=True, worked=False, why="byte_budget", online=True, period_s=3600)
    heartbeat.beat(home, "explorer", now=NOW - 600, due=True, worked=False, why="sandbox", online=True, period_s=3600)
    assert "MB" not in health.check(home, NOW).why[0].text


def test_a_byte_halt_with_room_again_does_not_claim_the_budget_is_used_up(home):
    explorer_rows(home, fetched_at=NOW - 4 * H, queued=7)
    spent(home, (25, 49_000_000), (4, 5_000_000))
    heartbeat.beat(home, "explorer", now=NOW - 3000, due=True, worked=False, why="byte_budget", online=True, period_s=3600)
    text = health.check(home, NOW).why[0].text
    assert "used up" not in text and "next run" in text


def test_no_page_for_over_three_hours_with_urls_waiting_is_degraded_since_the_last_page(home):
    explorer_rows(home, fetched_at=NOW - 4 * H, queued=7)
    h = health.check(home, NOW)
    assert (h.state, h.since, codes(h)) == ("degraded", NOW - 4 * H, ["explorer_idle"])
    assert "4 awake hours" in h.why[0].text and "7 URLs" in h.why[0].text


def test_a_page_within_three_hours_is_fine(home):
    explorer_rows(home, fetched_at=NOW - 2.9 * H, queued=7)
    assert health.check(home, NOW).state == "ok"


def test_no_page_and_nothing_waiting_is_fine(home):
    explorer_rows(home, fetched_at=NOW - 30 * H, queued=0)
    assert health.check(home, NOW).state == "ok"


def test_hours_the_machine_slept_do_not_count_toward_the_three(home):
    explorer_rows(home, fetched_at=NOW - 8 * H, queued=3)
    heartbeat.beat(home, "daemon", now=NOW - 30, due=False, worked=False, period_s=30)
    heartbeat.beat(home, "daemon", now=NOW, due=False, worked=False, period_s=30, slept_s=6 * H)  # asleep 6 of the 8 hours
    assert health.check(home, NOW).state == "ok"
    os.remove(heartbeat.day_file(home, NOW))  # the same, with no sleep recorded, is the stall
    assert codes(health.check(home, NOW)) == ["explorer_idle"]


def test_queued_urls_and_no_page_ever_count_from_the_oldest_url(home):
    explorer_rows(home, queued_at=NOW - 5 * H, queued=2)
    h = health.check(home, NOW)
    assert (h.since, codes(h)) == (NOW - 5 * H, ["explorer_idle"])


# -- rule 3: a source overdue by two intervals -------------------------------------------------------------------------
def source_env(home):
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    env = Env(home, {})
    env.scheduler.sync_sources()
    return env


def set_due(env, at, **cols):
    env.conn.execute("UPDATE sources SET next_due_at=?", (at,))
    for k, v in cols.items():
        env.conn.execute(f"UPDATE sources SET {k}=?", (v,))  # noqa: S608 - test-only column names
    env.conn.commit()


def interval(env) -> float:
    return float(env.conn.execute("SELECT interval_s FROM sources").fetchone()[0])


def test_a_source_overdue_by_more_than_two_intervals_is_degraded_since_it_fell_due(home):
    env = source_env(home)
    late = NOW - 2.5 * interval(env)
    set_due(env, late)
    h = health.check(home, NOW)
    assert (h.state, h.since, codes(h)) == ("degraded", late, ["source_overdue"])
    assert "confs" in h.why[0].text and "two intervals" in h.why[0].text.replace("2 intervals", "two intervals")


def test_a_source_overdue_by_less_is_fine(home):
    env = source_env(home)
    set_due(env, NOW - 1.9 * interval(env))
    assert health.check(home, NOW).state == "ok"


def test_overdue_time_while_the_machine_slept_is_excused(home):
    env = source_env(home)
    set_due(env, NOW - 2.5 * interval(env))
    heartbeat.beat(home, "daemon", now=NOW, due=False, worked=False, period_s=30, slept_s=1.5 * interval(env))
    assert health.check(home, NOW).state == "ok"


def test_a_paused_or_unadmitted_source_is_never_overdue(home):
    env = source_env(home)
    set_due(env, NOW - 100 * interval(env), enabled=0)
    assert health.check(home, NOW).state == "ok"
    set_due(env, NOW - 100 * interval(env), enabled=1)
    env.conn.execute("DELETE FROM admissions")
    env.conn.commit()
    assert health.check(home, NOW).state == "ok"


def test_several_late_sources_make_one_row_naming_the_first(home):
    write_config(home, {"confs": DEFAULT_SOURCES["confs"], "confs2": DEFAULT_SOURCES["confs"]})
    env = Env(home, {})
    env.scheduler.sync_sources()
    set_due(env, NOW - 100 * interval(env))
    h = health.check(home, NOW)
    assert codes(h) == ["source_overdue"] and "and 1 more" in h.why[0].text


# -- rule 4: hand-off files unread -------------------------------------------------------------------------------------
def handoff_file(home, text, mtime):
    d = out_dir(home)
    d.mkdir(parents=True, exist_ok=True)
    p = d / "2026-12-01.jsonl"
    p.write_text(text)
    os.utime(p, (mtime, mtime))
    return p


def test_hand_off_lines_waiting_over_fifteen_minutes_are_degraded_since_the_file_was_written(home):
    handoff_file(home, '{"a":1}\n{"a":2}\n', NOW - 2 * H)
    h = health.check(home, NOW)
    assert (h.state, h.since, codes(h)) == ("degraded", NOW - 2 * H, ["handoff_unread"])
    assert "1 explorer hand-off file" in h.why[0].text


def test_a_file_main_has_read_to_its_end_is_fine(home):
    p = handoff_file(home, '{"a":1}\n', NOW - 2 * H)
    conn = connect(home)
    conn.execute(INBOX_SCHEMA)
    conn.execute("INSERT INTO explorer_inbox(file, offset) VALUES (?, ?)", (p.name, p.stat().st_size))
    conn.commit()
    conn.close()
    assert health.check(home, NOW).state == "ok"


def test_new_lines_after_the_offset_are_unread_again(home):
    p = handoff_file(home, '{"a":1}\n{"a":2}\n', NOW - 2 * H)
    conn = connect(home)
    conn.execute(INBOX_SCHEMA)
    conn.execute("INSERT INTO explorer_inbox(file, offset) VALUES (?, 8)", (p.name,))
    conn.commit()
    conn.close()
    assert codes(health.check(home, NOW)) == ["handoff_unread"]


def test_lines_written_a_moment_ago_and_half_written_lines_are_not_a_backlog(home):
    p = handoff_file(home, '{"a":1}\n', NOW - 60)
    assert health.check(home, NOW).state == "ok"
    p.write_text('{"a":1')  # no line end yet: a write in progress
    os.utime(p, (NOW - 2 * H, NOW - 2 * H))
    assert health.check(home, NOW).state == "ok"


def test_when_main_is_set_not_to_read_the_hand_off_it_is_not_a_backlog(home):
    handoff_file(home, '{"a":1}\n', NOW - 2 * H)
    assert health.check(home, NOW, inbox_enabled=False).state == "ok"


# -- rule 5: a lock held past its lease --------------------------------------------------------------------------------
def lock(home, name, age):
    p = home / name
    p.write_text("pid 1\n")
    os.utime(p, (NOW - age, NOW - age))


def test_a_lock_file_older_than_its_lease_is_degraded_since_it_was_last_touched(home):
    lock(home, "crawl.lock", 2 * H)
    h = health.check(home, NOW)
    assert (h.state, h.since, codes(h)) == ("degraded", NOW - 2 * H, ["lock_expired"])
    assert "crawl.lock" in h.why[0].text and "10-minute lease" in h.why[0].text


def test_a_fresh_lock_is_fine(home):
    lock(home, "crawl.lock", 60)
    assert health.check(home, NOW).state == "ok"


# -- the answer as a whole ---------------------------------------------------------------------------------------------
def test_several_rules_at_once_are_listed_and_the_state_is_the_worst(home):
    lock(home, "crawl.lock", 2 * H)
    explorer_rows(home, fetched_at=NOW - 4 * H, queued=2)
    h = health.check(home, NOW)
    assert (h.state, codes(h)) == ("degraded", ["explorer_idle", "lock_expired"])
    assert h.since == NOW - 4 * H  # the earliest of the rows at that level


def test_why_holds_at_most_five_rows_and_each_row_has_code_text_and_since_only(home):
    lock(home, "crawl.lock", 2 * H)
    j = health.check(home, NOW).as_json()
    assert set(j) == {"state", "since", "why"} and len(j["why"]) <= 5
    assert set(j["why"][0]) == {"code", "text", "since"} and isinstance(j["why"][0]["since"], int)


def test_a_name_from_the_config_is_made_plain(home):
    assert health._name("a b/../c\nd") == "a_b_.._c_d"
    assert health._name("x" * 90) == "x" * 40
    assert health._name("") == "?"


def test_a_part_that_cannot_be_read_skips_its_rule_and_does_not_fail(home):
    (home / "ninshubur.db").write_bytes(b"not a database")
    (home / "explorer").mkdir()
    (home / "explorer" / "explorer.db").write_bytes(b"not a database either")
    assert codes(health.check(home, NOW)) == ["database_unreadable"]  # main's own is named; the explorer's is skipped


def test_the_check_writes_nothing(home):
    lock(home, "crawl.lock", 2 * H)
    explorer_rows(home, fetched_at=NOW - 4 * H, queued=2)
    before = sorted((str(p.relative_to(home)), p.stat().st_mtime_ns, p.stat().st_size) for p in home.rglob("*") if p.is_file())
    health.check(home, NOW)
    after = sorted((str(p.relative_to(home)), p.stat().st_mtime_ns, p.stat().st_size) for p in home.rglob("*") if p.is_file())
    assert before == after


# -- the command -------------------------------------------------------------------------------------------------------
def test_the_command_prints_the_state_and_exits_0_1_or_2(home, capsys, monkeypatch):
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    assert main(["health"]) == 0
    assert capsys.readouterr().out.strip() == "health: ok"
    lock(home, "crawl.lock", 2 * H)
    assert main(["health"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("health: degraded since ") and "lock_expired:" in out and "(since " in out
    control.stop(home, "test", now=NOW - 5)
    assert main(["health"]) == 2
    assert "health: stopped since" in capsys.readouterr().out


def test_the_json_form_is_the_healthz_trio(home, capsys, monkeypatch):
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    control.stop(home, "test", now=NOW - 5)
    assert main(["health", "--json"]) == 2
    j = json.loads(capsys.readouterr().out)
    assert j["state"] == "stopped" and j["since"] == NOW - 5 and j["why"][0]["code"] == "stop_file"


def test_the_command_works_when_the_config_is_broken(home, capsys, monkeypatch):
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    (home / "config.yaml").write_text("sources: [unclosed")
    assert main(["health"]) == 1  # it answers, and says so: every command that loads this file refuses
    assert "config_unreadable: config.yaml is refused" in capsys.readouterr().out


# -- the database itself ----------------------------------------------------------------------------------------------
def test_a_database_that_cannot_be_read_is_degraded_and_named(home, capsys):
    (home / "ninshubur.db").write_text("not a database at all, sorry", encoding="utf-8")
    h = health.check(home, 1000.0)
    assert codes(h) == ["database_unreadable"] and h.state == "degraded" and h.since == 1000
    assert h.why[0].text.startswith("The database ninshubur.db is damaged. Put a good copy back, or move the file away")
    assert main(["health", "--json"]) == 1 and '"database_unreadable"' in capsys.readouterr().out


def test_health_names_every_damage_that_stops_status(home, capsys, monkeypatch):
    """One page of a used database overwritten at a time: where ``status`` fails, ``health`` never says ok."""
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: SAMPLES_NOW)
    write_config(home)
    write_profiles(home)
    assert main(["run", "--replay", str(SAMPLES)]) == 0
    path = home / "ninshubur.db"
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    size = conn.execute("PRAGMA page_size").fetchone()[0]
    conn.close()
    whole = path.read_bytes()
    assert "database_unreadable" not in codes(health.check(home, NOW))
    failed, missed = 0, []
    for page in range(1, len(whole) // size):
        damaged = whole[:page * size] + b"\xff" * size + whole[(page + 1) * size:]
        for f in home.glob("ninshubur.db*"):
            f.unlink()
        path.write_bytes(damaged)
        capsys.readouterr()
        said = codes(health.check(home, NOW))
        code = main(["status"])
        if code != 0:
            failed += 1
            err = capsys.readouterr().err
            assert code == 3 and err.startswith("refusing to run: cannot read the database ") and "Put a good copy back" in err
            if "database_unreadable" not in said:
                missed.append(page)
    assert failed > 5 and not missed


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="looks up this process's open files in /proc")
@pytest.mark.parametrize("path", ["ninshubur.db", "explorer/explorer.db"])
@pytest.mark.parametrize("page", [0, 1, 2])
def test_a_damaged_database_is_not_left_open(home, capsys, path, page):
    """Windows neither moves nor deletes a file that a program holds open, and moving it away is the advice the page's reader gets."""
    store.connect(home).close()
    db.connect(home).close()
    file = home / path
    data = bytearray(file.read_bytes())
    data[page * 4096:(page + 1) * 4096] = b"\xff" * 4096
    file.write_bytes(data)
    gc.disable()  # what is freed only by a later sweep is still open when the command returns
    try:
        health.check(home, NOW)
        main(["status"])
        main(["explore", "status"])
        links = [os.readlink(f"/proc/self/fd/{fd}") for fd in os.listdir("/proc/self/fd") if os.path.islink(f"/proc/self/fd/{fd}")]
    finally:
        gc.enable()
    assert not [x for x in links if x.startswith(str(home)) and ".db" in x]


def test_a_database_that_is_being_written_is_read_again_before_it_is_called_damaged(home, monkeypatch):
    db.connect(home).close()
    real, calls = health._try_database, []

    def torn_once(folder):
        calls.append(folder)
        if len(calls) == 1:
            raise sqlite3.DatabaseError("database disk image is malformed")
        return real(folder)
    monkeypatch.setattr(health, "_try_database", torn_once)
    assert health.check(home, 1000.0).state == "ok" and len(calls) == 2


def test_an_empty_or_a_missing_database_is_no_reason(home):
    assert health.check(home, 1000.0).state == "ok"
    (home / "ninshubur.db").write_bytes(b"")
    assert health.check(home, 1000.0).state == "ok"


# -- the rules on sources that bring nothing in ------------------------------------------------------------------------
ROBOTS = {("raw.githubusercontent.com", "/robots.txt"): {"status": 404, "body": ""}}


def failing_env(home, answer, days=60):
    """The conference source on a site that gives ``answer`` to everything, with the daemon's runs for ``days`` days."""
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    env = Env(home, {**ROBOTS, ("raw.githubusercontent.com", "*"): answer})
    for _ in range(days * 4):
        env.run_once(admitted_only=True)
        env.clock.advance(6 * H)
    return env


def test_a_source_that_fails_for_a_long_time_is_named_with_what_to_do(home):
    env = failing_env(home, {"status": 500, "body": ""})
    env.run_once()
    h = health.check(home, env.clock.now())
    assert (h.state, codes(h)) == ("degraded", ["source_failing"]) and h.since < env.clock.now() - 50 * 24 * H
    assert "confs" in h.why[0].text and "http_500" in h.why[0].text and "ninshubur look NAME" in h.why[0].text


def test_one_failed_fetch_raises_no_alarm_however_long_ago(home):
    env = failing_env(home, {"status": 500, "body": ""}, days=0)
    env.run_once()
    assert env.source("confs")["fail_count"] == 1
    env.conn.execute("UPDATE sources SET next_due_at=?", (env.clock.now() + 40 * 24 * H,))
    assert health.check(home, env.clock.now() + 30 * 24 * H).state == "ok"


def test_three_failed_runs_within_a_day_raise_no_alarm_and_a_good_answer_ends_the_streak(home):
    env = failing_env(home, {"status": 500, "body": ""}, days=0)
    for _ in range(3):
        env.run_once(force=True)
        env.clock.advance(H)
    assert health.check(home, env.clock.now()).state == "ok"
    assert codes(health.check(home, env.clock.now() + 25 * H)) == ["source_failing"]
    from tests.conftest import SAMPLE_ROUTES
    good = Env(home, SAMPLE_ROUTES, clock=env.clock)
    assert good.run_once(force=True)[0].good
    assert "no_answer" not in json.loads(good.source("confs")["state"])
    assert health.check(home, env.clock.now()).state == "ok"


def test_two_failed_runs_are_enough_when_they_span_a_week(home):
    env = failing_env(home, {"status": 500, "body": ""}, days=0)
    env.run_once(force=True)
    env.run_once(force=True)
    assert health.check(home, env.clock.now() + 6 * 24 * H, inbox_enabled=False).state == "ok"
    env.conn.execute("UPDATE sources SET next_due_at=?", (env.clock.now() + 40 * 24 * H,))
    assert codes(health.check(home, env.clock.now() + 8 * 24 * H)) == ["source_failing"]


def test_a_source_that_still_brings_something_is_not_failing(home):
    """One of its addresses answers 500 for ever: ``fail_count`` grows, and items come in from the others."""
    from ninshubur.schedule import RunReport, note_no_answer
    state = {}
    for n in range(9):
        note_no_answer(state, RunReport("s", good=1, errors=1, last_bad="http_500"), NOW + n)
    assert state == {}


def test_a_review_forgets_the_streak_of_failed_runs(home):
    env = failing_env(home, {"status": 500, "body": ""}, days=20)
    env.ingestor.clear("confs")
    assert "no_answer" not in json.loads(env.source("confs")["state"])


def test_a_quarantined_source_is_named_for_as_long_as_it_is_stopped(home):
    env = failing_env(home, {"status": 302, "headers": {"Location": "https://evil.example/"}, "body": ""}, days=3)
    assert env.source("confs")["health"] == "quarantined"
    h = health.check(home, env.clock.now())
    assert (h.state, codes(h)) == ("degraded", ["source_stopped"]) and h.since < env.clock.now() - 2 * 24 * H
    assert "Quarantined: confs" in h.why[0].text and "sources review NAME" in h.why[0].text


def test_every_source_past_its_review_is_named_since_the_day_it_lapsed(home):
    names = ["confs", "second", "third"]
    write_config(home, {n: DEFAULT_SOURCES["confs"] for n in names})
    env = Env(home, {})
    env.clock.advance(200 * 24 * H)
    assert env.run_once(admitted_only=True) == []
    now = env.clock.now()
    h = health.check(home, now)
    assert codes(h) == ["source_stopped"] and all(n in h.why[0].text for n in names)
    row = env.source("confs")
    assert h.since == row["reviewed_at"] + row["review_every_days"] * 24 * H < now
    assert "reviewed_at" in h.why[0].text and "sources test NAME" in h.why[0].text


def test_a_source_that_is_paused_or_was_never_admitted_raises_no_alarm_when_it_is_stopped(home):
    env = source_env(home)
    for state in ("quarantined", "review_overdue", "broken"):
        set_due(env, NOW + H, health=state, enabled=1)
        assert codes(health.check(home, NOW)) == ["source_stopped"]
        set_due(env, NOW + H, enabled=0)
        assert health.check(home, NOW).state == "ok"
    set_due(env, NOW + H, enabled=1)
    env.conn.execute("DELETE FROM admissions")
    env.conn.commit()
    assert health.check(home, NOW).state == "ok"


def test_a_long_list_of_stopped_sources_is_cut_with_the_command_that_shows_the_rest(home):
    write_config(home, {f"s{n:02}": DEFAULT_SOURCES["confs"] for n in range(25)})
    env = Env(home, {})
    env.scheduler.sync_sources()
    set_due(env, NOW + H, health="quarantined")
    text = health.check(home, NOW).why[0].text
    assert "25 sources" in text and "s19 and 5 more (`ninshubur status`" in text and "s20" not in text


# -- a healthy source is not overdue -----------------------------------------------------------------------------------
def test_a_source_just_admitted_is_overdue_only_when_it_could_have_run_for_two_intervals(home):
    env = source_env(home)
    set_due(env, 0)
    env.conn.execute("UPDATE admissions SET admitted_at=?", (NOW - H,))
    env.conn.commit()
    assert health.check(home, NOW).state == "ok"
    h = health.check(home, NOW + 2.5 * interval(env))
    assert (codes(h), h.since) == (["source_overdue"], NOW - H)


def test_a_source_started_again_is_overdue_only_from_then_on(home):
    env = source_env(home)
    for stop, start in ((lambda: env.ingestor.set_enabled("confs", False, "x"), lambda: env.ingestor.set_enabled("confs", True, "x")),
                        (lambda: env.ingestor.set_health("confs", "quarantined", "x"), lambda: env.ingestor.clear("confs")),
                        (lambda: env.ingestor.review_lapsed("confs"), lambda: env.ingestor.clear("confs"))):
        due = env.clock.now() + H
        set_due(env, due)
        stop()
        env.clock.advance(30 * 24 * H)
        start()
        now = env.clock.now()
        assert env.source("confs")["next_due_at"] == due  # never booked sooner or later for it
        assert health.check(home, now).state == "ok"
        env.scheduler.sync_sources()  # the daemon's tick writes the row every time: that is not a run
        assert codes(health.check(home, now + 2.5 * interval(env))) == ["source_overdue"]


def test_a_page_source_that_no_run_asks_is_never_overdue(home):
    from ninshubur.adapters.base import get_adapter
    env = source_env(home)
    assert get_adapter("page_arxiv").spec.on_demand
    set_due(env, NOW - 100 * interval(env))
    assert codes(health.check(home, NOW)) == ["source_overdue"]
    set_due(env, NOW - 100 * interval(env), adapter="page_arxiv")
    assert health.check(home, NOW).state == "ok"
    set_due(env, NOW - 100 * interval(env), adapter="gone_from_this_version")
    assert codes(health.check(home, NOW)) == ["source_overdue"]


# -- event sites: each address is another site -------------------------------------------------------------------------
DEAD = {"status": 500, "body": ""}
SITES = {"pycon.pt": "/2026", "www.saastock.com": "/", "growthsummit.example": "/"}


def events_env(home, dead, *, over=False):
    """The three sample events' own sites, those in ``dead`` answering 500; with ``over`` the events were held a month ago."""
    from tests.conftest import NOW as START
    from tests.conftest import SAMPLE_ROUTES
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    env = Env(home, SAMPLE_ROUTES)
    env.run_once()
    at = START - 30 * 24 * H if over else START + 200 * 24 * H
    env.conn.execute("UPDATE item_dates SET at=?, end_at=NULL WHERE kind='event_start'", (at,))
    write_config(home, {"event-sites": DEFAULT_SOURCES["event-sites"]})
    return Env(home, {**SAMPLE_ROUTES, **{(h, SITES[h]): DEAD for h in dead}}, clock=env.clock)


def degraded_days(env, home, days) -> list[int]:
    out = []
    for day in range(days):
        for _ in range(4):
            env.run_once(admitted_only=True)
            env.clock.advance(6 * H)
        if health.check(home, env.clock.now()).state != "ok":
            out.append(day)
    return out


def test_one_dead_event_site_raises_no_alarm_while_the_others_answer_or_when_every_event_is_over(home):
    for over in (False, True):
        env = events_env(home, ["www.saastock.com"], over=over)
        assert degraded_days(env, home, 60) == []
        env.conn.execute("UPDATE sources SET state='{}', next_due_at=0")
        env.conn.execute("DELETE FROM fetch_state")
        env.conn.close()


def test_event_sites_that_are_all_dead_are_named_until_their_events_are_over(home):
    env = events_env(home, list(SITES))
    days = degraded_days(env, home, 60)
    assert days and days[0] <= 9 and days[-1] == 59  # still true after three tries each, when nothing is asked any more
    env.conn.execute("UPDATE item_dates SET at=?", (env.clock.now() - 24 * H,))
    assert 19 not in degraded_days(env, home, 20)


def test_event_sites_that_all_die_later_are_named(home):
    good = events_env(home, [])
    assert degraded_days(good, home, 10) == []
    env = Env(home, {(h, "/robots.txt"): {"status": 404, "body": ""} for h in SITES} | {(h, "*"): DEAD for h in SITES}, clock=good.clock)
    assert degraded_days(env, home, 40)[-1:] == [39]


def test_the_dead_event_site_is_named_where_the_source_s_details_are_shown(home, capsys):
    env = events_env(home, ["www.saastock.com"])
    degraded_days(env, home, 20)
    env.conn.close()
    capsys.readouterr()
    assert main(["sources", "review", "event-sites"]) == 0
    out = capsys.readouterr().out
    assert "www.saastock.com" in out and "http_500" in out and "no longer asked" in out and "pycon.pt" not in out


# -- a changed source that waits for its test, and page sources past their review ----------------------------------------
def test_a_source_changed_after_its_test_is_named_at_once_until_it_is_tested(home):
    from ninshubur import admission
    from tests.conftest import trust
    env = source_env(home)
    now = env.clock.now()
    set_due(env, now + H)
    assert health.read(home, now).state == "ok"
    renewed = {**DEFAULT_SOURCES["confs"], "trust": trust(1, "confs_tech.v1", "text/plain|application/json", reviewed_at="2026-10-11")}
    write_config(home, {"confs": renewed}, admit=False)
    h = health.read(home, now)
    assert codes(h) == ["source_stopped"] and "ninshubur sources test NAME" in h.why[0].text and "confs" in h.why[0].text
    env = Env(home, {}, admit=False)
    env.scheduler.sync_sources()
    assert codes(health.read(home, now + 60 * 24 * H)) == ["source_stopped"]  # not "overdue" as well, which names no cure
    admission.write(env.conn, env.cfg.sources["confs"], [], how="test", now=now)
    assert health.read(home, now).state == "ok"


def test_a_lapsed_source_renewed_but_not_tested_stays_named_with_the_missing_step(home):
    from tests.conftest import trust
    env = source_env(home)
    env.clock.advance(200 * 24 * H)
    env.run_once(admitted_only=True)
    now = env.clock.now()
    assert "Past the review date: confs" in health.read(home, now).why[0].text
    renewed = {**DEFAULT_SOURCES["confs"], "trust": trust(1, "confs_tech.v1", "text/plain|application/json", reviewed_at="2027-04-01")}
    write_config(home, {"confs": renewed}, admit=False)
    Env(home, {}, clock=env.clock, admit=False).run_once(admitted_only=True)
    h = health.read(home, now)
    assert codes(h) == ["source_stopped"] and "not tested since: confs" in h.why[0].text and "Past the review" not in h.why[0].text


def test_a_source_that_was_never_tested_is_not_named_by_the_config_either(home):
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]}, admit=False)
    env = Env(home, {}, admit=False)
    env.scheduler.sync_sources()
    assert health.read(home, env.clock.now()).state == "ok"


def test_a_page_source_past_its_review_is_named_and_a_clock_set_back_does_not_reopen_it(home):
    from tests.conftest import trust
    page = {"adapter": "page_arxiv", "params": {"probe_url": "https://arxiv.org/abs/2601.00001"},
            "trust": trust(3, "gold_page.v1", "text/html")}
    write_config(home, {"papers": page})
    env = Env(home, {})
    env.scheduler.sync_sources()
    assert health.read(home, env.clock.now()).state == "ok"
    env.clock.advance(100 * 24 * H)
    h = health.read(home, env.clock.now())  # no run has looked at it
    assert codes(h) == ["source_stopped"] and "Past the review date: papers" in h.why[0].text
    assert env.run_once(admitted_only=True) == [] and env.source("papers")["health"] == "review_overdue"
    env.clock.advance(-90 * 24 * H)
    env.scheduler.sync_sources()
    assert env.source("papers")["health"] == "review_overdue"


def test_a_start_dated_in_the_future_does_not_hide_an_overdue_source(home):
    env = source_env(home)
    set_due(env, NOW - 30 * 24 * H, state=json.dumps({"resumed_at": NOW + 60 * 24 * H}))
    assert codes(health.check(home, NOW)) == ["source_overdue"]


def test_a_pause_ends_the_streak_of_failed_runs(home):
    env = failing_env(home, {"status": 500, "body": ""}, days=0)
    for _ in range(3):
        env.run_once(force=True)
    env.ingestor.set_enabled("confs", False, "x")
    env.clock.advance(10 * 24 * H)
    env.ingestor.set_enabled("confs", True, "x")
    assert health.check(home, env.clock.now()).state == "ok"


def test_the_advice_for_event_sites_that_were_given_up_ends_the_alarm_once_one_is_well(home):
    """A site is no longer asked after three failures, so ``run`` alone asks nothing: its event is cleared first."""
    import re

    from tests.conftest import SAMPLE_ROUTES
    env = events_env(home, list(SITES))
    degraded_days(env, home, 20)
    well = Env(home, SAMPLE_ROUTES, clock=env.clock)
    text = health.check(home, env.clock.now()).why[0].text
    assert "`ninshubur sources review event-sites`" in text and "`ninshubur look NAME`" not in text
    advised = re.search(r"`ninshubur (sources review event-sites --clear-event) UID`", text)[1].split()
    uid = next(iter(json.loads(env.source("event-sites")["state"])["per_event"]))
    assert main([*advised, uid]) == 0
    assert "`ninshubur run --source event-sites`" in text and well.run_once(only="event-sites")[0].good
    assert health.check(home, env.clock.now()).state == "ok"


def test_coming_event_sites_that_are_all_dead_are_named_though_a_past_one_was_read(home):
    env = events_env(home, ["www.saastock.com", "growthsummit.example"])
    env.conn.execute("UPDATE item_dates SET at=? WHERE item_id=(SELECT id FROM items WHERE url LIKE '%pycon.pt%')",
                     (env.clock.now() - 24 * H,))
    days = degraded_days(env, home, 60)
    assert days and 29 <= days[0] <= 40 and days[-1] == 59  # the past one counts for 30 days, then to the next run


@pytest.mark.parametrize("way", ["a later date", "clear"])
def test_a_source_whose_date_is_current_but_not_later_than_the_lapsed_one_gets_advice_that_works(home, way):
    """Renewed under an older version whose log line is gone, or stopped by a clock that ran ahead."""
    from tests.conftest import trust
    env = source_env(home)  # reviewed 2026-10-12
    env.conn.execute("UPDATE sources SET health='review_overdue', health_reason='trust review overdue (H8)'")
    env.clock.advance(3 * 24 * H)
    env.scheduler.sync_sources()
    text = health.read(home, env.clock.now()).why[0].text
    assert "confs (2026-10-12)" in text and "Past the review date" not in text
    assert "later than the one shown" in text and "`ninshubur sources review NAME --clear`" in text
    if way == "clear":
        assert main(["sources", "review", "confs", "--clear"]) == 0
    else:
        later = {**DEFAULT_SOURCES["confs"], "trust": trust(1, "confs_tech.v1", "text/plain|application/json", reviewed_at="2026-10-13")}
        write_config(home, {"confs": later})
    env = Env(home, {}, clock=env.clock)
    env.scheduler.sync_sources()
    assert env.source("confs")["health"] in ("ok", "suspect")
    assert "source_stopped" not in codes(health.read(home, env.clock.now()))  # the command has the real clock, the test its own


def stored_wait(home, host, until):
    SharedPace(pace_path(home), lambda: NOW).hold(host, until)


@pytest.mark.parametrize("name", ["ex.org", "www.ex.org"])
def test_a_queue_whose_only_site_asked_for_more_time_is_no_idle_explorer(home, name):
    explorer_rows(home, fetched_at=NOW - 24 * H, queued=2)
    stored_wait(home, name, NOW + 18 * H)
    assert health.check(home, NOW).state == "ok"
    conn = explorer_conn(home)  # one URL that could be read is enough for the alarm, and only such URLs are counted
    conn.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status) "
                 "VALUES ('https://free.example/','free.example','free.example','s',0,?,'queued')", (NOW - 5 * H,))
    conn.commit()
    conn.close()
    h = health.check(home, NOW)
    assert codes(h) == ["explorer_idle"] and "1 URL waits" in h.why[0].text
