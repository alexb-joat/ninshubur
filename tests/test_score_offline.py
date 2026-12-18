# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The score keeps the explorer's requests made while this machine was offline out of the requests and the losses (18 Dec).

A run that finds the machine offline ends right after its first request fails (``explorer/cycle.py``: "nothing was counted
against any site") and its beat says ``online: false``. That one request is still a row in ``fetches``; counted as a lost
request it made the explorer's loss rate read 15.8% over 12 to 18 Dec (64 of 406) when 8.3% was the sites' doing (31 of 373).
"""
from __future__ import annotations

import json
from datetime import UTC, datetime

from ninshubur import heartbeat, score
from ninshubur.__main__ import main
from ninshubur.explorer import frontier, store

NOW = datetime(2026, 12, 18, 18, 0, tzinfo=UTC).timestamp()
T0 = datetime(2026, 12, 18, 8, 0, tzinfo=UTC).timestamp()
HOUR = 3600.0


def _put(home, rows):
    """rows: (seconds after T0, url, status, error) for the explorer's own ``fetches`` table."""
    conn = store.connect(home)
    with conn:
        for stmt in frontier.SCHEMA:
            conn.execute(stmt)
        for at, url, status, error in rows:
            conn.execute("INSERT INTO fetches(ts, source, url, status, bytes, duration_ms, error) VALUES (?,?,?,?,?,?,?)",
                         (T0 + at, "explorer", url, status, 1000 if status else 0, 100, error))
    conn.close()


def _offline_beat(home, at):
    heartbeat.explorer_beat(home, now=T0 + at, due=True, worked=False, why="offline", online=False)


def _day(home):
    """Two pages read, one lookup that failed as the machine went offline, one lookup that failed while it was online."""
    _put(home, [(0, "https://a.example/jobs/1", 200, None), (60, "https://a.example/jobs/2", 200, None),
                (HOUR, "https://b.example/jobs/1", None, "NameNotResolved"),          # the run found the machine offline
                (2 * HOUR, "https://gone.example/jobs/1", None, "NameNotResolved")])  # the site's own name is gone
    _offline_beat(home, HOUR + 0.2)


def test_a_request_that_failed_as_the_machine_went_offline_is_not_a_lost_request(tmp_path):
    _day(tmp_path)
    s = score.summary(tmp_path, NOW, 1)
    assert s["requests"]["explorer"]["n"] == 3 and s["requests"]["explorer"]["k"] == 1
    assert {x["cause"]: x["k"] for x in s["losses"]} == {"NameNotResolved": 1}
    assert s["offline_requests"] == 1
    assert s["rows"][-1]["offline_requests"] == 1       # the daily row carries it too
    rep = score.losses(tmp_path, NOW, 1, s)
    assert [(e["cause"], e["requests_lost"], e["requests"]) for e in rep["causes"] if e["requests_lost"]] == [("NameNotResolved", 1, 3)]
    assert rep["offline_requests"] == 1


def test_only_an_unanswered_request_right_before_an_offline_beat_counts_as_offline(tmp_path):
    _put(tmp_path, [(0, "https://a.example/1", None, "NameNotResolved"),          # the beat came 61 s later: too late
                    (HOUR, "https://b.example/1", 503, None),                     # a status is an answer: the machine was online
                    (HOUR + 1, "https://c.example/1", None, "refused:robots_disallow"),  # the site's rule, not the network
                    (HOUR + 2, "https://d.example/1", None, "ConnectTimeout"),    # no answer, offline beat 8 s later
                    (2 * HOUR + 5, "https://e.example/1", None, "ReadTimeout")])  # the offline beat came before it, not after
    _offline_beat(tmp_path, 61)
    _offline_beat(tmp_path, HOUR + 10)
    _offline_beat(tmp_path, 2 * HOUR)
    s = score.summary(tmp_path, NOW, 1)
    assert s["offline_requests"] == 1
    assert s["requests"]["explorer"]["n"] == 4
    assert {x["cause"]: x["k"] for x in s["losses"]} == {"NameNotResolved": 1, "http_503": 1, "refused:robots_disallow": 1,
                                                        "ReadTimeout": 1}


def test_an_offline_beat_just_after_the_span_still_names_the_request_before_it(tmp_path):
    _put(tmp_path, [(HOUR - 0.1, "https://b.example/1", None, "NameNotResolved")])
    _offline_beat(tmp_path, HOUR + 0.1)
    m = score.measure(tmp_path, T0, T0 + HOUR, NOW, days=1)
    assert m["offline_requests"] == 1 and m["requests"]["explorer"]["n"] == 0
    beats = score.read_beats(tmp_path, T0, NOW)          # the way ``summary`` passes them: read once for every day
    m = score.measure(tmp_path, T0, T0 + HOUR, NOW, days=1, beats=beats)
    assert m["offline_requests"] == 1 and m["requests"]["explorer"]["n"] == 0


def test_the_daemon_stream_and_the_probes_are_counted_as_before(tmp_path):
    _put(tmp_path, [(HOUR, "https://b.example/ninshubur-probe-0123456789abcdef", None, "NameNotResolved")])
    _offline_beat(tmp_path, HOUR + 0.2)
    s = score.summary(tmp_path, NOW, 1)
    assert s["offline_requests"] == 0
    assert s["probes"] == {"n": 1, "not_found": 0, "answered": 0, "other": {"NameNotResolved": 1}}


def test_the_text_and_the_json_say_how_many_requests_were_offline(tmp_path, capsys, monkeypatch):
    _day(tmp_path)
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path))
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    assert main(["score", "--days", "1", "--no-store"]) == 0
    text = capsys.readouterr().out
    assert "offline           1 request made while this machine was offline; not in the requests above" in text
    assert main(["score", "--days", "1", "--losses"]) == 0
    assert "offline: 1 request made while this machine was offline; not in the ranking" in capsys.readouterr().out
    assert main(["score", "--days", "1", "--losses", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["offline_requests"] == 1


def test_a_window_with_no_offline_request_prints_no_offline_line(tmp_path, capsys, monkeypatch):
    _put(tmp_path, [(0, "https://a.example/jobs/1", 200, None)])
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path))
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    assert main(["score", "--days", "1", "--no-store"]) == 0
    assert "offline" not in capsys.readouterr().out


def test_a_run_that_went_offline_on_robots_txt_is_an_offline_request_too(tmp_path):
    """The fetcher writes a robots.txt that did not answer as a refusal, ``refused:robots_unreachable``; the cycle reads it
    as a transport fault and ends offline all the same (found by the review of 18 Dec)."""
    _put(tmp_path, [(HOUR, "https://b.example/jobs/1", None, "refused:robots_unreachable")])
    _offline_beat(tmp_path, HOUR + 0.2)
    s = score.summary(tmp_path, NOW, 1)
    assert s["offline_requests"] == 1 and s["requests"]["explorer"]["n"] == 0 and s["losses"] == []


def test_one_offline_run_takes_one_request_out_the_last_before_its_beat(tmp_path):
    """A cycle ends on the first request that finds the machine offline, so an earlier unanswered request of the same
    minute was asked while the machine was online: that one is the site's."""
    _put(tmp_path, [(HOUR - 30, "https://slow.example/1", None, "ReadTimeout"),
                    (HOUR, "https://b.example/1", None, "NameNotResolved")])
    _offline_beat(tmp_path, HOUR + 0.2)
    s = score.summary(tmp_path, NOW, 1)
    assert s["offline_requests"] == 1
    assert {x["cause"]: x["k"] for x in s["losses"]} == {"ReadTimeout": 1}
