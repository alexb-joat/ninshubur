# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur uptime``: the share of awake-and-online due cycles that worked, n, and the excused hours (fake clock)."""
from __future__ import annotations

import json

import pytest

from ninshubur import heartbeat, uptime
from ninshubur.__main__ import main

T0 = 1_800_000_000.0
H = 3600.0


def put(home, who, at, *, due=True, worked=True, why="", online=None, period=None, **kw):
    heartbeat.beat(home, who, now=at, due=due, worked=worked, why=why, online=online,
                   period_s=period or (H if who == "explorer" else 30.0), **kw)


def hourly(home, hours, **kw):
    for h in hours:
        put(home, "explorer", T0 + h * H, **kw)


def report(home, now, days=1):
    return uptime.read(home, now, days)


def test_every_cycle_worked_is_one_hundred_percent(tmp_path):
    hourly(tmp_path, range(10))
    r = report(tmp_path, T0 + 9.5 * H)
    st = r.streams["explorer"]
    assert (st.worked, st.lost, st.n, st.share) == (10, 0, 10, 1.0)
    assert r.excused_h == 0


def test_a_run_that_was_refused_counts_as_a_lost_cycle_with_its_reason(tmp_path):
    """The 24 Nov to 1 Dec stop: the timer fired every hour and the explorer refused each time."""
    hourly(tmp_path, range(0, 4))
    hourly(tmp_path, range(4, 9), worked=False, why="tripwire")
    r = report(tmp_path, T0 + 8.5 * H)
    st = r.streams["explorer"]
    assert (st.worked, st.lost, st.n) == (4, 5, 9)
    assert st.share == pytest.approx(4 / 9)
    assert r.why_lost == {"tripwire": 5}


def test_a_stand_still_stretch_with_no_beat_at_all_counts_its_missing_cycles_as_lost(tmp_path):
    hourly(tmp_path, range(0, 4))          # 0h, 1h, 2h, 3h worked
    put(tmp_path, "explorer", T0 + 8 * H)  # then nothing for five hours (the timer was dead), then one more
    put(tmp_path, "daemon", T0 + 3 * H + 30, due=False, worked=False)  # the daemon alive: the machine was awake
    put(tmp_path, "daemon", T0 + 8 * H - 30, due=False, worked=False)
    r = report(tmp_path, T0 + 8 * H + 10)
    st = r.streams["explorer"]
    assert (st.worked, st.lost, st.n) == (5, 4, 9)  # the cycles at 4h, 5h, 6h and 7h never happened
    assert r.excused_h == 0


def fetch_line(home, at, **kw):
    """One line of logs/fetch.jsonl as the fetcher writes it (ts in local time with its offset)."""
    from ninshubur.logs import JsonlLog, now_iso
    JsonlLog(home / "logs" / "fetch.jsonl").write({"ts": now_iso(at), "source": "confs", "url": "https://example.invalid/p",
                                                    "status": 200, "bytes": 10, **kw})


def test_old_beats_with_fetch_lines_inside_a_gap_credit_the_crawl_and_print_it_apart(tmp_path):
    # written before the daemon beat during a crawl: 60 s between two beats of a 30 s tick, the crawl inside
    put(tmp_path, "daemon", T0)
    fetch_line(tmp_path, T0 + 12)
    fetch_line(tmp_path, T0 + 41)
    put(tmp_path, "daemon", T0 + 60)
    put(tmp_path, "daemon", T0 + 90)
    r = report(tmp_path, T0 + 95)
    st = r.streams["daemon"]
    assert (st.lost, st.credited, st.n, st.share) == (0, 1, 4, 1.0)
    out = "\n".join(uptime.lines(r))
    assert "credited" in out and "fetch log" in out
    # the same gap with no fetch line in it stays lost
    other = tmp_path / "other"
    put(other, "daemon", T0)
    put(other, "daemon", T0 + 60)
    put(other, "daemon", T0 + 90)
    st = report(other, T0 + 95).streams["daemon"]
    assert (st.lost, st.credited) == (1, 0)


def test_a_look_and_a_stretch_longer_than_ten_minutes_are_never_credited(tmp_path):
    put(tmp_path, "daemon", T0)
    fetch_line(tmp_path, T0 + 10, look=True)    # a look is a person's, not the crawl's
    put(tmp_path, "daemon", T0 + 60)
    put(tmp_path, "daemon", T0 + 90)
    assert report(tmp_path, T0 + 95).streams["daemon"].credited == 0
    long = tmp_path / "long"                    # a daemon that was gone for an hour while a manual run crawled
    put(long, "daemon", T0)
    put(long, "daemon", T0 + 3600)
    for k in range(1, 100):
        fetch_line(long, T0 + 36 * k)
    st = report(long, T0 + 3601).streams["daemon"]
    assert (st.credited, st.lost) == (0, 119)


def test_the_stretch_after_the_last_beat_counts_too(tmp_path):
    hourly(tmp_path, range(0, 2))
    r = report(tmp_path, T0 + 5 * H + 600)
    st = r.streams["explorer"]
    assert (st.worked, st.lost) == (2, 3)  # 2h, 3h and 4h never ran; 5h is not yet a missed cycle by half an hour


def test_a_stretch_the_machine_slept_is_excused_not_lost_and_its_hours_are_printed(tmp_path):
    hourly(tmp_path, range(0, 4))
    put(tmp_path, "daemon", T0 + 3 * H + 30, due=False, worked=False)
    put(tmp_path, "daemon", T0 + 8 * H, due=False, worked=False, slept_s=4.5 * H - 30)  # woke at 8h after a 4.5 h suspend
    put(tmp_path, "explorer", T0 + 8 * H + 60)
    r = report(tmp_path, T0 + 8 * H + 120)
    st = r.streams["explorer"]
    assert (st.worked, st.lost, st.n) == (5, 0, 5)
    assert r.excused_h == pytest.approx(4.5, abs=0.01)


def test_a_beat_that_found_the_machine_offline_is_excused_and_not_counted(tmp_path):
    hourly(tmp_path, range(0, 3))
    put(tmp_path, "explorer", T0 + 3 * H, worked=False, why="offline", online=False)
    hourly(tmp_path, range(4, 6))
    st = report(tmp_path, T0 + 5.5 * H).streams["explorer"]
    assert (st.worked, st.lost, st.excused) == (5, 0, 1)
    assert st.share == 1.0


def test_a_beat_with_nothing_due_is_not_a_cycle(tmp_path):
    hourly(tmp_path, range(0, 3), due=False, worked=False)
    st = report(tmp_path, T0 + 2.5 * H).streams["explorer"]
    assert (st.n, st.idle, st.share) == (0, 3, None)


def test_a_machine_that_was_off_is_excused_by_the_new_boot_time(tmp_path):
    put(tmp_path, "daemon", T0, due=False, worked=False, boot=T0 - 9999)
    put(tmp_path, "daemon", T0 + 10 * H, due=False, worked=False, boot=T0 + 10 * H - 60)
    put(tmp_path, "explorer", T0 - 60)
    put(tmp_path, "explorer", T0 + 10 * H + 600)
    r = report(tmp_path, T0 + 10 * H + 700)
    assert r.streams["explorer"].lost == 0
    assert r.excused_h == pytest.approx(10 - 60 / 3600, abs=0.01)


def test_the_daemon_stream_counts_a_dead_daemon_as_lost_ticks(tmp_path):
    for i in range(10):
        put(tmp_path, "daemon", T0 + 30 * i, due=True, worked=True)
    put(tmp_path, "daemon", T0 + 30 * 9 + 300, due=True, worked=True)  # five minutes of nothing: nine ticks never ran
    st = report(tmp_path, T0 + 30 * 9 + 305).streams["daemon"]
    assert (st.worked, st.lost) == (11, 9)


def test_a_short_gap_with_nothing_due_after_it_is_a_pause_not_lost_cycles(tmp_path):
    """15 to 20 Dec: five gaps of 48 to 89 s between daemon beats, each followed by a beat with nothing due, counted as
    8 lost due cycles though every cycle where work waited ran."""
    put(tmp_path, "daemon", T0)
    put(tmp_path, "daemon", T0 + 30, due=False, worked=False)
    put(tmp_path, "daemon", T0 + 114, due=False, worked=False, took_s=53.8, slow="suggest", slow_s=51.2)  # 84 s gap
    put(tmp_path, "daemon", T0 + 144)
    put(tmp_path, "daemon", T0 + 200, due=False, worked=False)  # 56 s gap, from a version that did not time its steps
    put(tmp_path, "daemon", T0 + 230)
    r = report(tmp_path, T0 + 235)
    st = r.streams["daemon"]
    assert (st.worked, st.lost, st.n, st.share, st.paused) == (3, 0, 3, 1.0, 3)
    assert [(p.cycles, round(p.gap_s), p.cause, p.cause_s) for p in r.pauses] == [(2, 84, "suggest", 51.2),
                                                                                (1, 56, "not recorded", None)]
    assert r.why_lost == {}
    out = "\n".join(uptime.lines(r))
    assert "paused    3 ticks in 2 pauses of 56 to 84 s" in out and "slowest step: suggest 1, not recorded 1" in out
    assert r.as_json()["streams"]["daemon"]["paused"] == 3 and len(r.as_json()["pauses"]) == 2


def test_a_pause_the_tick_does_not_explain_says_the_wait_overran(tmp_path):
    put(tmp_path, "daemon", T0, due=False, worked=False)
    put(tmp_path, "daemon", T0 + 80, due=False, worked=False, took_s=1.2, slow="reload", slow_s=0.9)
    (p,) = report(tmp_path, T0 + 85).pauses
    assert p.cause == "between ticks"


def test_a_gap_before_due_work_or_longer_than_the_watchdog_stays_lost(tmp_path):
    from ninshubur import schedule
    assert uptime.PAUSE_MAX_S == schedule.WATCHDOG_LOST_TICKS * 30  # longer, and systemd would have restarted it
    put(tmp_path, "daemon", T0, due=False, worked=False)
    put(tmp_path, "daemon", T0 + 84)  # something waited after the gap: its ticks were lost
    r = report(tmp_path, T0 + 90)
    assert (r.streams["daemon"].lost, r.streams["daemon"].paused, r.pauses) == (2, 0, [])
    assert r.why_lost == {"no_beat": 2}
    long = tmp_path / "long"
    put(long, "daemon", T0, due=False, worked=False)
    put(long, "daemon", T0 + 700, due=False, worked=False)
    assert report(long, T0 + 705).streams["daemon"].lost == 22
    stopped = tmp_path / "stopped"  # a beat after the gap that did not look (the STOP file): nothing says nothing waited
    put(stopped, "daemon", T0, due=False, worked=False)
    put(stopped, "daemon", T0 + 84, due=False, worked=False, why="stop_file")
    assert report(stopped, T0 + 90).streams["daemon"].lost == 2


def test_only_the_beats_inside_the_window_count(tmp_path):
    hourly(tmp_path, range(0, 100))
    r = uptime.read(tmp_path, T0 + 99.5 * H, 1)
    assert r.streams["explorer"].n == 24 and r.since == T0 + 76 * H


def test_no_beat_yet_says_so_and_nothing_else(tmp_path):
    r = report(tmp_path, T0)
    assert r.since is None and r.streams == {}
    (line,) = uptime.lines(r)
    assert "no heartbeat yet" in line


def test_the_printed_report_names_the_share_n_and_excused_hours(tmp_path):
    hourly(tmp_path, range(0, 3))
    hourly(tmp_path, range(3, 5), worked=False, why="stop_file")
    out = uptime.lines(report(tmp_path, T0 + 4.5 * H))
    text = "\n".join(out)
    assert "explorer" in text and " 60.0%" in text and "worked 3 of 5 due cycles (n=5, lost 2)" in text
    assert "excused" in text and "0.0 h" in text and "stop_file 2" in text
    assert "daemon    no heartbeat in this window" in text


def test_the_json_form_carries_the_same_numbers(tmp_path):
    hourly(tmp_path, range(0, 4))
    j = report(tmp_path, T0 + 3.5 * H).as_json()
    assert j["streams"]["explorer"] == {"share": 1.0, "n": 4, "worked": 4, "lost": 0, "credited": 0, "idle": 0,
                                       "excused": 0, "paused": 0}
    assert j["excused_hours"] == 0 and j["days"] == 1


def test_with_no_reconstruction_the_output_is_the_real_report_alone(tmp_path):
    """The backfill adds a part only when it was run: otherwise neither the lines nor the JSON mention it."""
    hourly(tmp_path, range(0, 4))
    rep = report(tmp_path, T0 + 3.5 * H)
    assert rep.reconstructed is None
    assert "reconstructed" not in json.dumps(rep.as_json()) and "RECONSTRUCTED" not in "\n".join(uptime.lines(rep))
    assert list(rep.as_json()) == ["days", "since", "until", "excused_hours", "streams", "why_lost", "pauses"]


def test_the_command_prints_the_report_and_refuses_a_bad_day_count(home, capsys, monkeypatch):
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: T0 + 3.5 * H)
    hourly(home, range(0, 4))
    assert main(["uptime", "--days", "2"]) == 0
    out = capsys.readouterr().out
    assert "uptime, last 2 days" in out and "100.0%" in out and "n=4" in out
    assert main(["uptime", "--days", "2", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["streams"]["explorer"]["n"] == 4
    with pytest.raises(SystemExit):
        main(["uptime", "--days", "0"])
    assert "days" in capsys.readouterr().err


def test_the_command_runs_with_a_broken_config(home, capsys, monkeypatch):
    """Like stop and resume, it must work when the config is what is broken."""
    (home / "config.yaml").write_text("sources: [unclosed")
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: T0)
    assert main(["uptime"]) == 0
    assert "no heartbeat yet" in capsys.readouterr().out
