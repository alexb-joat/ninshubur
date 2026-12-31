# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur score``: the table of 1 Dec (234 pages in 12 days, 5 days worked, 84 of 464 requests lost to the page cap,
2,087 URLs waiting) rebuilt from a hand-written data folder. Fake clock, no network, never ``~/.ninshubur``.

The Wilson intervals below were worked out by hand with the formula
``(p + z^2/2n +- z*sqrt(p(1-p)/n + z^2/4n^2)) / (1 + z^2/n)``, z = 1.96, not read back from ``stats.py``."""
from __future__ import annotations

import json
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ninshubur import heartbeat, score, stopcodes, uptime
from ninshubur.__main__ import main
from ninshubur.explorer import frontier, store

DAY = 86400.0
NOW = datetime(2026, 12, 1, 18, 0, tzinfo=UTC).timestamp()   # the day of the measurement
D1 = datetime(2026, 11, 20, tzinfo=UTC).timestamp()          # the first of the 12 days


def at(day: int, hour: float = 10.0) -> float:
    return D1 + day * DAY + hour * 3600


def build(home, *, errors=None, queued=2087, sites=345, records=52):
    """The explorer's folder as the Context table found it. ``errors``: cause -> requests lost of the 464."""
    errors = {"body_too_large": 84, "ConnectTimeout": 10} if errors is None else errors
    conn = store.connect(home)
    with conn:
        for stmt in frontier.SCHEMA:
            conn.execute(stmt)
        # 234 pages over 5 of the 12 days (20 to 24 Nov)
        n = 0
        for day, count in enumerate((47, 47, 47, 47, 46)):
            for i in range(count):
                conn.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status, fetched_at, outcome) "
                             "VALUES (?,?,?,?,?,?,?,?,?)",
                             (f"https://s{n}.example/p", f"s{n % 40}.example", f"s{n}.example", "x", 0, at(0, 1), "fetched",
                              at(day, 8 + i * 0.1), "ok"))
                n += 1
        # 2,087 URLs waiting on 345 sites; the oldest was added on 19 Nov
        for i in range(queued):
            conn.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status) VALUES (?,?,?,?,?,?,?)",
                         (f"https://q{i}.example/p", f"q{i % sites}.example", f"q{i}.example", "x", 0, at(-1, 6) + i, "queued"))
        for j in range(sites):
            conn.execute("INSERT INTO explorer_sites(site, first_seen) VALUES (?, ?)", (f"q{j}.example", at(-1, 6)))
        # 464 requests in the window, the lost ones with their error
        bad = [c for c, k in errors.items() for _ in range(k)]
        for i in range(464):
            conn.execute("INSERT INTO fetches(ts, source, url, status, bytes, duration_ms, error) VALUES (?,?,?,?,?,?,?)",
                         (at(i % 5, 8 + i / 100), "explorer", f"https://r{i}.example/", 200 if i >= len(bad) else None,
                          10_000, 300, bad[i] if i < len(bad) else None))
    conn.close()
    out = home / "explorer" / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "2026-11-22.jsonl").write_text("".join(json.dumps({"v": 1, "id": f"r{i}", "type": "event", "found_at": at(i % 5)}) + "\n"
                                                  for i in range(records)), encoding="utf-8")
    return home


@pytest.fixture
def home(tmp_path):
    return build(tmp_path)


def test_the_context_table_is_reproduced(home):
    s = score.summary(home, NOW, 12)
    assert s["pages"] == 234
    assert s["days_worked"] == 5 and s["days"] == 12
    r = s["requests"]["explorer"]
    assert (r["k"], r["n"]) == (94, 464)
    cap = next(x for x in s["losses"] if x["cause"] == "body_too_large")
    assert (cap["k"], cap["n"]) == (84, 464)
    assert round(cap["share"] * 100) == 18
    # worked by hand: p = 0.18103, interval 14.87% to 21.86%
    assert cap["lo"] == pytest.approx(0.1487, abs=5e-4) and cap["hi"] == pytest.approx(0.2186, abs=5e-4)
    assert s["waiting"]["urls"] == 2087 and s["waiting"]["sites"] == 345


def test_the_interval_of_a_small_loss_by_hand(home):
    s = score.summary(home, NOW, 12)
    timeout = next(x for x in s["losses"] if x["cause"] == "ConnectTimeout")
    assert (timeout["k"], timeout["n"]) == (10, 464)
    assert timeout["lo"] == pytest.approx(0.0117, abs=5e-4) and timeout["hi"] == pytest.approx(0.0392, abs=5e-4)  # by hand


def test_a_share_of_too_few_requests_has_no_interval(tmp_path):
    build(tmp_path)
    conn = store.connect(tmp_path)
    with conn:
        conn.execute("DELETE FROM fetches WHERE ts < ?", (at(4, 0),))
        conn.execute("DELETE FROM fetches WHERE rowid NOT IN (SELECT rowid FROM fetches ORDER BY rowid LIMIT 12)")
    conn.close()
    s = score.summary(tmp_path, NOW, 12)
    r = s["requests"]["explorer"]
    assert r["n"] < score.MIN_N and r["lo"] is None and r["hi"] is None
    assert "no interval" in "\n".join(score.lines(s))


def test_the_command_prints_the_numbers_of_the_table(home, capsys, monkeypatch):
    monkeypatch.setenv("NINSHUBUR_HOME", str(home))
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    assert main(["score", "--days", "12"]) == 0
    out = capsys.readouterr().out
    assert "234 in 12 days" in out
    assert "5 of 12" in out
    assert "84 of 464 (18.1%, 95% interval 14.9% to 21.9%)" in out
    assert "2,087 on 345 sites" in out
    assert "52 written, 22.2 per 100 pages (n=234 pages)" in out
    assert "2026-11-20 to 2026-12-01" in out


def test_the_command_stores_one_row_a_day_and_replaces_it_on_a_second_run(home, monkeypatch):
    monkeypatch.setenv("NINSHUBUR_HOME", str(home))
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    assert main(["score"]) == 0
    assert main(["score"]) == 0
    rows = [json.loads(x) for x in (home / "score" / "daily.jsonl").read_text().splitlines()]
    assert [r["day"] for r in rows] == ["2026-12-01"]
    assert rows[0]["waiting"]["urls"] == 2087
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW + DAY)
    assert main(["score"]) == 0
    rows = [json.loads(x) for x in (home / "score" / "daily.jsonl").read_text().splitlines()]
    assert [r["day"] for r in rows] == ["2026-12-01", "2026-12-02"]


def test_a_past_day_keeps_the_urls_waiting_its_stored_row_had(home):
    score.store_today(home, NOW)
    s = score.summary(home, NOW + DAY, 3)
    assert [r["day"] for r in s["rows"]] == ["2026-11-30", "2026-12-01", "2026-12-02"]
    assert s["rows"][1]["waiting"]["urls"] == 2087 and s["rows"][0]["waiting"] is None


def test_the_stored_row_is_private_and_holds_no_url(home):
    score.store_today(home, NOW)
    text = (home / "score" / "daily.jsonl").read_text()
    assert "example" not in text and "http" not in text
    if os.name == "posix":
        assert stat.S_IMODE((home / "score" / "daily.jsonl").stat().st_mode) == 0o600
        assert stat.S_IMODE((home / "score").stat().st_mode) == 0o700
    assert not list((home / "score").glob("*.tmp"))


def test_two_writers_at_once_leave_one_whole_row_a_day(home):
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: score.store_today(home, NOW + i), range(8)))
    lines = (home / "score" / "daily.jsonl").read_text().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["day"] == "2026-12-01"
    assert not list((home / "score").glob("*.tmp"))


def test_a_replace_the_system_refuses_for_a_moment_is_tried_again(home, monkeypatch):
    """Windows answers PermissionError while another writer or reader has the file open; ``_replace`` waits and tries again."""
    real, calls = os.replace, []

    def flaky(src, dst):
        calls.append(src)
        if len(calls) < 3:
            raise PermissionError(5, "Access is denied")
        real(src, dst)
    monkeypatch.setattr(score, "REPLACE_TRIES", 5)
    monkeypatch.setattr(os, "replace", flaky)
    score.store_today(home, NOW)
    assert len(calls) == 3 and len((home / "score" / "daily.jsonl").read_text().splitlines()) == 1
    assert not list((home / "score").glob("*.tmp"))


@pytest.mark.parametrize("name", ["read_bytes", "open"])
def test_a_read_the_system_refuses_for_a_moment_is_tried_again_and_loses_no_day(home, monkeypatch, name):
    """Windows refuses to open the file while another writer replaces it."""
    path = home / "score" / "daily.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"day": "2026-01-01"}\n', encoding="utf-8")
    left = [2]
    real_bytes, real_open = Path.read_bytes, open

    def refuse(p):
        if Path(p) == path and left[0]:
            left[0] -= 1
            raise PermissionError(13, "Permission denied", str(p))
    if name == "read_bytes":
        monkeypatch.setattr(Path, "read_bytes", lambda self: (refuse(self), real_bytes(self))[1])
    else:  # the second reading of the file, by ``read_jsonl``
        monkeypatch.setattr("builtins.open", lambda p, *a, **k: (refuse(p) if isinstance(p, Path) else None, real_open(p, *a, **k))[1])
    monkeypatch.setattr(score, "REPLACE_TRIES", 5)
    score.store_today(home, NOW)
    assert [json.loads(x)["day"] for x in path.read_text(encoding="utf-8").splitlines()] == ["2026-01-01", "2026-12-01"]


def test_a_read_that_stays_refused_leaves_the_history_as_it_is(home, monkeypatch):
    path = home / "score" / "daily.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"day": "2026-01-01"}\n')

    def refused(self):
        raise PermissionError(13, "Permission denied", str(self))
    with monkeypatch.context() as mp:
        mp.setattr(score, "REPLACE_TRIES", 3)
        mp.setattr(Path, "read_bytes", refused)
        with pytest.raises(PermissionError):
            score.store_today(home, NOW)
    assert path.read_bytes() == b'{"day": "2026-01-01"}\n'


def test_a_replace_that_stays_refused_raises_and_leaves_no_temp_file(home, monkeypatch):
    def refused(src, dst):
        raise PermissionError(5, "Access is denied")
    monkeypatch.setattr(score, "REPLACE_TRIES", 3)
    monkeypatch.setattr(os, "replace", refused)
    with pytest.raises(PermissionError):
        score.store_today(home, NOW)
    assert not list((home / "score").glob("*.tmp"))


# -- the review's cases (2 Dec): each failed before its fix ---------------------------------------------------------------------
def _frontier_rows(home, rows):
    conn = store.connect(home)
    with conn:
        for stmt in frontier.SCHEMA:
            conn.execute(stmt)
        for i, (status, ts) in enumerate(rows):
            conn.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status, fetched_at, outcome) "
                         "VALUES (?,?,?,?,?,?,?,?,?)", (f"https://f{i}.example/", "f.example", "f.example", "x", 0, ts - 60, status, ts, "x"))
    conn.close()


def _fetches(home, rows):
    conn = store.connect(home)
    with conn:
        for stmt in frontier.SCHEMA:
            conn.execute(stmt)
        for i, (ts, error) in enumerate(rows):
            conn.execute("INSERT INTO fetches(ts, source, url, status, bytes, duration_ms, error) VALUES (?,?,?,?,?,?,?)",
                         (ts, "explorer", f"https://e{i}.example/", None if error else 200, 0, 100, error))
    conn.close()


def test_a_failed_fetch_is_not_a_page_and_not_a_day_worked(tmp_path):
    _frontier_rows(tmp_path, [("failed", at(1, 8 + i * 0.1)) for i in range(10)] + [("fetched", at(2, 9))])
    s = score.summary(tmp_path, NOW, 12)
    assert (s["pages"], s["days_worked"]) == (1, 1)


def test_each_refusal_code_is_its_own_cause(tmp_path):
    _fetches(tmp_path, [(at(1, 8), "refused:robots_disallow")] * 3 + [(at(1, 9), "refused:tripwire")] * 2 + [(at(1, 10), "refused")])
    causes = {x["cause"]: x["k"] for x in score.summary(tmp_path, NOW, 12)["losses"]}
    assert causes == {"refused:robots_disallow": 3, "refused:tripwire": 2, "refused": 1}
    assert score._class_of("refused:tripwire") == score._class_of("tripwire")


def test_a_run_whose_requests_failed_is_counted_once(tmp_path):
    # hourly beats (a run lost before any request costs 20 pages); the 08:00 run made 10 requests that all timed out, then beat cycle_error; the 09:00 run beat
    # tripwire before any request
    for h in range(6, 12):
        why = {8: "cycle_error", 9: "tripwire"}.get(h, "")
        heartbeat.beat(tmp_path, "explorer", now=at(0, h), due=True, worked=not why, why=why, period_s=3600)
    _fetches(tmp_path, [(at(0, 7.5 + i * 0.01), "ConnectTimeout") for i in range(10)])
    rep = score.losses(tmp_path, at(0, 11.5), 1)
    cost = {e["cause"]: e["cost"] for e in rep["causes"]}
    assert cost == {"ConnectTimeout": 10, "tripwire": 20, "cycle_error": 0}
    line = next(x for x in score.loss_lines(rep) if "cycle_error" in x)
    assert "1 after requests, counted as requests" in line


def test_urls_an_environment_stop_gives_back_are_shown_but_not_costed(tmp_path):
    _stop_site(tmp_path, "slow.example", "ConnectTimeout: 3 timeouts in a row", 1000, at(1))
    _stop_site(tmp_path, "big.example", "body_too_large: a page was bigger than the cap", 5, at(1))
    conn = store.connect(tmp_path)
    with conn:  # a queued URL of a stopped site is in "URLs waiting", not in "dropped"
        conn.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status) VALUES (?,?,?,?,?,?,?)",
                     ("https://big.example/q", "big.example", "big.example", "x", 0, at(0), "queued"))
    conn.close()
    rep = score.losses(tmp_path, NOW, 12)
    by = {e["cause"]: e for e in rep["causes"]}
    assert (by["body_too_large"]["urls_held"], by["body_too_large"]["cost"]) == (5, 5)
    assert (by["ConnectTimeout"]["urls_held"], by["ConnectTimeout"]["cost"], by["ConnectTimeout"]["urls_return"]) == (1000, 0, True)
    assert [e["cause"] for e in rep["causes"]] == ["body_too_large", "ConnectTimeout"]
    assert "1,000 URLs dropped on 1 site (they return" in "\n".join(score.loss_lines(rep))


def test_the_day_after_a_dead_stretch_is_not_100_percent(tmp_path):
    # hourly beats to day 0 19:30, none on day 1, again from day 2 10:30 to 23:30
    for h in range(20):
        heartbeat.beat(tmp_path, "explorer", now=at(0, h + 0.5), due=True, worked=True, period_s=3600)
    for h in range(10, 24):
        heartbeat.beat(tmp_path, "explorer", now=at(2, h + 0.5), due=True, worked=True, period_s=3600)
    s = score.summary(tmp_path, at(2, 23.75), 3)
    up = {r["day"]: (r["uptime"]["explorer"]["worked"], r["uptime"]["explorer"]["n"]) for r in s["rows"]}
    assert list(up.values()) == [(20, 24), (0, 24), (14, 24)]
    assert (s["uptime"]["explorer"]["worked"], s["uptime"]["explorer"]["n"]) == (34, 72)
    assert s["rows"][0]["uptime"]["explorer"]["since"] is None  # 00:30 is within the first period: no partial-day note


def test_a_daemon_pause_across_midnight_is_not_lost_on_the_new_day():
    a = at(1, 0)
    beat = lambda t, due: {"at": t, "who": "daemon", "due": due, "worked": due, "why": "", "period_s": 30.0}  # noqa: E731
    paused = [beat(a - 20, False), beat(a + 64, False), beat(a + 94, True)]  # 84 s with no beat, nothing due after it
    out, _ = score._day_uptime(paused, a, a + 100)
    assert (out["daemon"]["lost"], out["daemon"]["worked"]) == (0, 1)
    waited = [beat(a - 20, False), beat(a + 64, True), beat(a + 94, True)]  # work waited after the gap: its ticks were lost
    lost = uptime.compute(waited, a + 100, 1).streams["daemon"].lost                       # due at a + 10 and a + 40
    assert score._day_uptime(waited, a, a + 100)[0]["daemon"]["lost"] == lost == 2


def test_a_day_the_heartbeats_began_on_says_so(tmp_path):
    for h in range(15, 24):
        heartbeat.beat(tmp_path, "explorer", now=at(0, h + 0.5), due=True, worked=True, period_s=3600)
    s = score.summary(tmp_path, at(0, 23.75), 1)
    assert s["uptime"]["explorer"]["since"] == at(0, 15.5)
    assert "counted from its first beat" in "\n".join(score.lines(s))


def test_records_older_than_the_hand_off_keeps_are_pruned_not_zero(home):
    s = score.summary(home, at(0) + 20 * DAY, 30)
    old = [r for r in s["rows"] if r["day"] < score.day_of(score.records_from(at(0) + 20 * DAY))]
    assert old and all(r["records"] is None for r in old)
    assert "pruned" in "\n".join(score.table(s))


def test_days_beyond_the_heartbeats_kept_are_refused(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path))
    with pytest.raises(SystemExit):
        main(["score", "--days", "36"])
    assert "1 to 35" in capsys.readouterr().err


def test_an_empty_home_scores_zeros_with_their_n(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path))
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    assert main(["score", "--days", "3"]) == 0
    out = capsys.readouterr().out
    assert "0 in 3 days" in out and "n=0" in out
    assert not (tmp_path / "ninshubur.db").exists() and not (tmp_path / "explorer").exists()


def test_uptime_comes_from_the_heartbeats(tmp_path):
    for h in range(10):
        heartbeat.beat(tmp_path, "explorer", now=at(0, 6 + h), due=True, worked=h < 6, why="" if h < 6 else "tripwire", period_s=3600)
    s = score.summary(tmp_path, at(0, 16), 1)
    assert s["uptime"]["explorer"]["n"] == 10 and s["uptime"]["explorer"]["worked"] == 6
    assert s["cycles_lost"] == {"tripwire": 4}


def test_the_publication_delay_is_a_median_with_its_n(tmp_path):
    from ninshubur import db
    conn = db.connect(home=tmp_path)
    with conn:
        for i, delay in enumerate((3600.0, 7200.0, 10800.0)):
            conn.execute("INSERT INTO items(uid, source, kind, title, published_at, first_seen_at, last_seen_at, legal_basis) "
                         "VALUES (?,?,?,?,?,?,?,?)", (f"v{i}", "explorer", "event", "t", at(1) - delay, at(1), at(1), "x"))
        conn.execute("INSERT INTO items(uid, source, kind, title, published_at, first_seen_at, last_seen_at, legal_basis) "
                     "VALUES ('later','explorer','event','t',?,?,?, 'x')", (at(2) + 5000, at(2), at(2)))
    conn.close()
    d = score.summary(tmp_path, NOW, 12)["publication_to_stored"]
    assert (d["n"], d["left_out"], d["median_s"]) == (3, 1, 7200.0)


def test_the_stop_names_are_the_table_s(home):
    assert score._class_of("body_too_large")[0] == "safety"
    assert score._class_of("ConnectTimeout")[0] == "environment"
    assert score._class_of("not_a_code") == ("none", "")
    assert stopcodes.TABLE["body_too_large"].where == "explorer/ladder"


# -- score --losses ----------------------------------------------------------------------------------------------------------
def _stop_site(home, site, reason, dropped, at_ts):
    conn = store.connect(home)
    with conn:
        for stmt in frontier.SCHEMA:
            conn.execute(stmt)
        conn.execute("INSERT INTO explorer_sites(site, first_seen, status, status_reason, status_at) VALUES (?,?,?,?,?)",
                     (site, at(0), "stopped", reason, at_ts))
        for i in range(dropped):
            conn.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status) VALUES (?,?,?,?,?,?,?)",
                         (f"https://{site}/d{i}", site, site, "x", 0, at(0), "dropped"))
    conn.close()


def test_the_losses_are_ranked_by_what_they_cost_in_pages(home):
    # 84 requests to the page cap + 40 URLs dropped with a stopped site = 124; 10 timeouts + 3 probe stops of 20 pages = 70;
    # a tripwire that lost 5 runs = 100; the order is the arithmetic, not the share
    _stop_site(home, "capped.example", "body_too_large: a page was bigger than the cap", 40, at(2))
    now = at(7, 9.5)
    for i in range(28):  # hourly from 06:00 on day 6: five tripwire refusals, three probe stops, then work, no gap between
        why = "tripwire" if i < 5 else "probe_no_answer" if i < 8 else ""
        heartbeat.beat(home, "explorer", now=at(6, 6 + i), due=True, worked=not why, why=why, period_s=3600)
    rep = score.losses(home, now, 8)
    assert [(e["cause"], e["cost"]) for e in rep["causes"]] == [
        ("body_too_large", 124), ("tripwire", 100), ("probe_no_answer", 60), ("ConnectTimeout", 10)]
    top = rep["causes"][0]
    assert (top["requests_lost"], top["requests"], top["urls_held"], top["sites_held"]) == (84, 464, 40, 1)
    assert top["lo"] == pytest.approx(0.1487, abs=5e-4) and top["hi"] == pytest.approx(0.2186, abs=5e-4)
    assert top["class"] == "safety" and top["where"] == "explorer/ladder"
    assert [e["class"] for e in rep["causes"]] == ["safety", "safety", "environment", "environment"]
    assert "pages lost" in rep["cost"]


def test_equal_costs_keep_one_order(home):
    for _ in range(2):
        rep = score.losses(home, NOW, 12)
        assert [e["cause"] for e in rep["causes"]] == ["body_too_large", "ConnectTimeout"]


def test_the_command_prints_the_ranking_and_says_what_cost_means(home, capsys, monkeypatch):
    monkeypatch.setenv("NINSHUBUR_HOME", str(home))
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    assert main(["score", "--losses", "--days", "12"]) == 0
    out = capsys.readouterr().out
    assert "ranked by cost" in out and "cost = pages lost" in out
    assert out.index("body_too_large") < out.index("ConnectTimeout")
    assert "84 of 464 (18.1%, 95% 14.9% to 21.9%)" in out
    assert not (home / "score").exists()  # the ranking reads only


def test_the_json_ranking_parses_and_keeps_the_numbers(home, capsys, monkeypatch):
    monkeypatch.setenv("NINSHUBUR_HOME", str(home))
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    assert main(["score", "--losses", "--json", "--days", "12"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert [e["cause"] for e in rep["causes"]] == ["body_too_large", "ConnectTimeout"]
    assert rep["causes"][0]["requests_lost"] == 84 and rep["causes"][0]["requests"] == 464
    assert rep["days"] == 12 and rep["min_n"] == score.MIN_N and "pages lost" in rep["cost"]


def test_a_window_with_no_loss_says_so_with_its_n(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path))
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    assert main(["score", "--losses"]) == 0
    assert "nothing lost in this window (n=0 explorer requests, 0 daemon requests)" in capsys.readouterr().out


def test_a_cycle_loss_with_no_beat_is_named_no_heartbeat_and_is_not_a_stop_code(tmp_path):
    for h in (0, 1, 2, 9):  # four beats an hour apart, then nothing for six hours, then one more
        heartbeat.beat(tmp_path, "explorer", now=at(0, 6 + h), due=True, worked=True, period_s=3600)
    rep = score.losses(tmp_path, at(0, 16), 1)
    e = next(x for x in rep["causes"] if x["cause"] == "no_heartbeat")
    assert e["cycles_lost"] == 6 and e["class"] == "none" and "no_heartbeat" not in stopcodes.TABLE


# -- the Performance tab's route and files -------------------------------------------------------------------------------------
@pytest.fixture
def page(home):
    from tests.test_web import Page
    p = Page(home)
    p.site.now = lambda: NOW
    yield p
    p.close()


def _get(page, path, **kw):
    from ninshubur import web
    return page.get(path, headers={web.TOKEN_HEADER: page.site.token}, **kw)


def test_the_route_serves_the_daily_rows_and_the_ranking(page):
    status, _, body = _get(page, "/api/score?days=14")
    out = json.loads(body)
    assert status == 200 and out["days"] == 14 and out["choices"] == [7, 14, 30]
    assert [r["day"] for r in out["summary"]["rows"]][-1] == "2026-12-01" and len(out["summary"]["rows"]) == 14
    assert out["summary"]["pages"] == 234 and out["summary"]["waiting"]["urls"] == 2087
    assert [e["cause"] for e in out["losses"]["causes"]] == ["body_too_large", "ConnectTimeout"]
    assert "http" not in body.decode()  # counts and codes only: no URL reaches the page


def test_the_route_reads_and_stores_nothing(page, home):
    _get(page, "/api/score?days=7")
    assert not (home / "score").exists()


def test_the_route_refuses_a_bad_window_and_keeps_the_page_checks(page):
    from ninshubur import web
    assert _get(page, "/api/score?days=9")[0] == 422
    assert _get(page, "/api/score?days=x")[0] == 422
    assert page.get("/api/score?days=7")[0] == 403
    assert page.get("/api/score?days=7", headers={web.TOKEN_HEADER: "wrong"})[0] == 403
    assert page.get("/api/score?days=7", headers={web.TOKEN_HEADER: page.site.token, "Origin": "http://evil.example"})[0] == 403
    assert page.get("/api/score?days=7", headers={web.TOKEN_HEADER: page.site.token}, host="evil.example")[0] == 421


def test_the_tab_script_is_served_and_draws_text_only():
    import re
    from pathlib import Path

    from ninshubur import web
    static = Path(web.__file__).parent / "static"
    src = (static / "score.js").read_text(encoding="utf-8")
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", ".style.", "h('select'"):
        assert bad not in src, bad
    assert all(x.strip().startswith("'#") for x in re.findall(r"href: ([^,}]+)", src))
    index = (static / "index.html").read_text(encoding="utf-8")
    assert 'id="pg-performance" data-page="performance"' in index and '/static/score.js' in index


def test_the_tab_script_file_is_served(page):
    status, head, body = page.get("/static/score.js")
    assert status == 200 and head["content-type"].startswith("text/javascript") and b"pg-performance" in body


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs file rights that bind this user")
def test_a_score_history_that_cannot_be_opened_is_not_replaced_by_one_row(home, capsys, monkeypatch):
    monkeypatch.setenv("NINSHUBUR_HOME", str(home))
    path = score.store_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"day": "2026-01-01"}\n', encoding="utf-8")
    path.chmod(0)
    try:
        code = main(["score"])
    finally:
        path.chmod(0o600)
    out = capsys.readouterr()
    assert path.read_text(encoding="utf-8") == '{"day": "2026-01-01"}\n'
    assert code == 1 and f"today's row was not stored: cannot use {path}: Permission denied" in out.err and "Traceback" not in out.err


ROWS = '{"day": "2026-01-01"}\n{"day": "2026-01-02"}\n'


@pytest.mark.parametrize("data", [ROWS.encode("utf-16"), ROWS.encode("utf-16-le"), ROWS.encode("utf-8-sig"), b"no rows at all\n",
                                  ROWS.encode() + b'{"day": "2026-01-03", "note": "Andr\xe9"}\n'],
                         ids=["UTF-16", "UTF-16 without a mark", "UTF-8 with a mark", "no rows", "one line in cp1252"])
def test_a_score_history_in_another_encoding_is_not_replaced(home, capsys, monkeypatch, data):
    monkeypatch.setenv("NINSHUBUR_HOME", str(home))
    path = score.store_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    code = main(["score"])
    err = capsys.readouterr().err
    assert path.read_bytes() == data
    assert code == 1 and f"today's row was not stored: cannot use {path}: " in err and "Save the file again as UTF-8" in err
    assert err.count("\n") == 1


def test_urls_of_a_site_that_refused_its_probes_are_not_said_to_return(tmp_path):
    """``probe_no_answer`` is an environment code, but ``resume_sites`` reopens a site only when its last probe met a transport fault."""
    _stop_site(tmp_path, "wall.example", "probe_no_answer: 3 probes without an answer (last: robots_disallow)", 40, at(1))
    rep = score.losses(tmp_path, NOW, 12)
    by = {e["cause"]: e for e in rep["causes"]}["probe_no_answer"]
    assert (by["urls_held"], by["cost"], by["urls_return"]) == (40, 40, False)
    assert "they return" not in "\n".join(score.loss_lines(rep))
    _stop_site(tmp_path, "slow.example", "probe_no_answer: 3 probes without an answer (last: ConnectTimeout)", 5, at(1))
    rep = score.losses(tmp_path, NOW, 12)
    by = {e["cause"]: e for e in rep["causes"]}["probe_no_answer"]
    assert (by["urls_held"], by["sites_held"], by["urls_back"], by["cost"], by["urls_return"]) == (45, 2, 5, 40, False)
    assert "45 URLs dropped on 2 sites (5 of them return when their site reopens; those are not in the cost)" in "\n".join(score.loss_lines(rep))


def test_one_day_is_a_day_and_items_without_a_usable_time_are_not_called_none(tmp_path):
    s = score.summary(tmp_path, NOW, 1)
    assert " in 1 day (" in "\n".join(score.lines(s))
    s["publication_to_stored"] = {**s["publication_to_stored"], "n": 0, "left_out": 4}
    assert "not recorded: no explorer item with a usable publication time (n=0, 4 left out)" in "\n".join(score.lines(s))
