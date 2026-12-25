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
    assert main(["health"]) == 0
    assert "health: ok" in capsys.readouterr().out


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
