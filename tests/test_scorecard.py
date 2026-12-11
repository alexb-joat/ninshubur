# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Source scorecards: every number checked against a fixture counted by hand, the "not enough decisions yet" rule and the
most-reliable flag. The intervals below were worked out from the Wilson formula by hand, not with stats.py."""
from __future__ import annotations

import itertools
import json

import pytest

from ninshubur import results
from ninshubur.db import connect, connect_readonly, j
from tests.conftest import NOW, write_config

DAY = 86400.0
_FP = itertools.count()


def source(conn, name, tier, reputation, health="ok", reason=None, parse=(0, 0), stats_decisions=(0, 0)):
    conn.execute("""INSERT INTO sources(name, adapter, kind, tier, reputation, interval_s, base_interval_s, max_interval_s, health,
                                        health_reason, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (name, "rss", "news", tier, reputation, 3600, 3600, 86400, health, reason, NOW - 90 * DAY, NOW))
    conn.execute("""INSERT INTO source_stats(source, alpha, beta, prior_alpha, prior_beta, parse_ok, parse_fail, accepted, dismissed)
                    VALUES (?,1,1,1,1,?,?,?,?)""", (name, *parse, *stats_decisions))


def fetch(conn, name, status, age_days, changed=0, error=None):
    conn.execute("INSERT INTO fetches(ts, source, url, status, changed, error) VALUES (?,?,?,?,?,?)",
                 (NOW - age_days * DAY, name, f"https://{name}.example/feed", status, changed, error))


def item(conn, name, uid, age_days) -> int:
    cur = conn.execute("""INSERT INTO items(uid, source, kind, title, first_seen_at, last_seen_at, legal_basis)
                          VALUES (?,?,?,?,?,?,?)""", (uid, name, "hiring", "Engineer", NOW - age_days * DAY, NOW, "public_job_posting"))
    return int(cur.lastrowid)


def suggestion(conn, item_ids, age_days, decisions=()) -> int:
    """``decisions``: (status, age_days) feedback rows, oldest first."""
    cur = conn.execute("""INSERT INTO suggestions(fingerprint, kind, profile, title, steps, reasons, evidence, confidence, est_value,
                                                  est_cost, expires_at, created_at, updated_at, entity_keys, item_ids)
                          VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (f"fp-{next(_FP)}", "hiring_signal_outreach", "demo",
                        "Demo is hiring", "[]", "[]", "[]", 0.5, 100.0, 10.0, NOW + 30 * DAY, NOW - age_days * DAY, NOW, "[]",
                        j(item_ids)))
    sid = int(cur.lastrowid)
    for status, at in decisions:
        conn.execute("INSERT INTO feedback(suggestion_id, at, status) VALUES (?,?,?)", (sid, NOW - at * DAY, status))
    return sid


@pytest.fixture
def db(home):
    write_config(home, {})
    conn = connect(home)
    # alpha: 10 fetches in the window (7 x 200, 1 x 304, 1 x 500, 1 refused before any answer), one older fetch outside it
    source(conn, "alpha", 1, 0.9, parse=(18, 2), stats_decisions=(99, 0))  # the unwritten source_stats columns must be ignored
    for age in range(1, 8):
        fetch(conn, "alpha", 200, age, changed=1 if age in (2, 4, 6) else 0)
    fetch(conn, "alpha", 304, 8)
    fetch(conn, "alpha", 500, 9)
    fetch(conn, "alpha", None, 10, error="refused:private_address")
    fetch(conn, "alpha", 200, 40, changed=1)
    # beta: 4 fetches (2 x 200, 2 x 503), nothing changed
    source(conn, "beta", 3, 0.5, health="broken", reason="4 failed fetches in a row", parse=(3, 1))
    for status, age in ((200, 1), (200, 2), (503, 3), (503, 4)):
        fetch(conn, "beta", status, age)
    for name, age in (("alpha", 1), ("alpha", 2), ("alpha", 45)):
        conn.execute("INSERT INTO taint_events(ts, source, severity, codes) VALUES (?,?,?,?)", (NOW - age * DAY, name, "medium", "[]"))
    conn.execute("INSERT INTO quarantine(ts, source, detector_codes, severity, action) VALUES (?,?,?,?,?)",
                 (NOW - 3 * DAY, "alpha", "[]", "high", "dropped_item"))
    a0, a1, a2, a3 = item(conn, "alpha", "a0", 40), item(conn, "alpha", "a1", 6), item(conn, "alpha", "a2", 6), item(conn, "alpha", "a3", 6)
    b1, b2 = item(conn, "beta", "b1", 6), item(conn, "beta", "b2", 6)
    suggestion(conn, [a1], 5, [("accepted", 4)])                      # S1 alpha: accepted
    suggestion(conn, [a2, b1], 5, [("accepted", 4), ("done", 3)])     # S2 alpha + beta: done counts as accepted
    suggestion(conn, [a3], 5, [("dismissed", 4)])                     # S3 alpha: dismissed
    suggestion(conn, [b2], 5, [("dismissed", 4), ("accepted", 2)])    # S4 beta: the latest decision counts
    suggestion(conn, [a0], 40, [("accepted", 35)])                    # S5 alpha: created and decided outside the window
    suggestion(conn, [a1], 3)                                         # S6 alpha: not decided
    suggestion(conn, [a3], 2, [("dismissed", 1)])                     # S7 alpha: dismissed
    conn.commit()
    conn.close()
    return home


def _cards(home):
    conn = connect_readonly(home)
    try:
        return results.scorecards(conn, NOW)
    finally:
        conn.close()


def test_scorecard_numbers_match_the_hand_count(db):
    out = _cards(db)
    assert out["window"] == {"days": 30, "from": "2026-09-12", "to": "2026-10-12"}
    a, b = out["sources"]
    assert a["source"] == "alpha" and b["source"] == "beta"
    win = "last 30 days"
    assert a["tier"] == {"value": 1, "n": None, "window": "now"} and a["reputation"]["value"] == 0.9
    assert a["health"] == {"value": "ok", "n": None, "window": "now", "reason": None}
    assert b["health"]["value"] == "broken" and b["health"]["reason"] == "4 failed fetches in a row"
    assert a["fetch_success"] == {"value": 0.8, "k": 8, "n": 10, "window": win, "low": 0.4902, "high": 0.9433}
    assert b["fetch_success"] == {"value": 0.5, "k": 2, "n": 4, "window": win, "low": 0.15, "high": 0.85}
    assert a["parse_success"] == {"value": 0.9, "k": 18, "n": 20, "window": "since the source was added", "low": 0.699, "high": 0.9721}
    assert b["parse_success"] == {"value": 0.75, "k": 3, "n": 4, "window": "since the source was added", "low": 0.3006, "high": 0.9544}
    assert a["taint_events"] == {"value": 2, "n": 2, "window": win} and b["taint_events"]["value"] == 0
    assert a["quarantines"] == {"value": 1, "n": 1, "window": win} and b["quarantines"]["value"] == 0
    assert a["freshness"] == {"value": "2026-10-10", "at": NOW - 2 * DAY, "age_days": 2.0, "n": 3, "window": win}
    assert b["freshness"] == {"value": None, "at": None, "age_days": None, "n": 0, "window": win}
    assert a["yield"] == {"value": {"items": 3, "suggestions": 5, "accepted": 2}, "n": 3, "window": win}
    assert b["yield"] == {"value": {"items": 2, "suggestions": 2, "accepted": 2}, "n": 2, "window": win}
    assert a["corroboration"] == {"value": 0.2, "k": 1, "n": 5, "window": win, "low": 0.0362, "high": 0.6245}
    assert b["corroboration"] == {"value": 0.5, "k": 1, "n": 2, "window": win, "low": 0.0945, "high": 0.9055}


def test_scorecard_agreement_says_not_enough_decisions_at_four(db):
    a, b = _cards(db)["sources"]
    # alpha: S1 and S2 accepted, S3 and S7 dismissed = 4 decisions; S5's decision is outside the window, S6 has none.
    # source_stats.accepted=99 is ignored.
    assert a["agreement"] == {"value": None, "k": 2, "n": 4, "window": "last 30 days", "low": None, "high": None,
                              "note": "not enough decisions yet"}
    assert b["agreement"]["n"] == 2 and b["agreement"]["note"] == "not enough decisions yet"


def test_scorecard_agreement_shows_at_five_decisions(db):
    conn = connect(db)
    a1 = conn.execute("SELECT id FROM items WHERE uid='a1'").fetchone()[0]
    suggestion(conn, [a1], 1, [("accepted", 0.5)])
    conn.commit()
    conn.close()
    a = _cards(db)["sources"][0]
    assert a["agreement"] == {"value": 0.6, "k": 3, "n": 5, "window": "last 30 days", "low": pytest.approx(0.2307, abs=1e-4),
                              "high": pytest.approx(0.8824, abs=1e-4)}
    assert "note" not in a["agreement"]


def test_scorecard_every_column_has_a_method_line(db):
    out = _cards(db)
    keys = [c["key"] for c in out["columns"]]
    assert keys == ["tier", "reputation", "grade", "health", "fetch_success", "parse_success", "taint_events", "quarantines", "freshness",
                    "yield", "agreement", "corroboration"]
    assert all(c["method"].endswith(".") and "\n" not in c["method"] for c in out["columns"])
    for card in out["sources"]:
        assert all({"n", "window"} <= set(card[k]) for k in keys)


def _pair(home, x: tuple[int, int, int, int], y: tuple[int, int, int, int]):
    """Two sources: (good fetches, all fetches, accepted, decisions) each."""
    write_config(home, {})
    conn = connect(home)
    for name, (good, total, acc, dec) in (("x", x), ("y", y)):
        source(conn, name, 2, 0.7)
        for i in range(total):
            fetch(conn, name, 200 if i < good else 500, 1 + i * 0.1)
        iid = item(conn, name, f"{name}-1", 5)
        for i in range(dec):
            suggestion(conn, [iid], 4, [("accepted" if i < acc else "dismissed", 3)])
    conn.commit()
    conn.close()
    return _cards(home)


@pytest.mark.parametrize(("x", "y"), [((9, 10, 5, 6), (8, 10, 4, 6)),        # both overlap
                                      ((40, 40, 5, 6), (20, 40, 4, 6)),      # fetch success apart, agreement overlaps
                                      ((9, 10, 20, 20), (8, 10, 5, 20))])    # agreement apart, fetch success overlaps
def test_scorecard_flag_absent_when_intervals_overlap(home, x, y):
    out = _pair(home, x, y)
    assert out["most_reliable"] is None and not any(c["most_reliable"] for c in out["sources"])
    assert "overlap" in out["most_reliable_why"]


def test_scorecard_flag_present_when_intervals_do_not_overlap(home):
    out = _pair(home, (40, 40, 20, 20), (20, 40, 5, 20))
    x, y = out["sources"]
    assert x["fetch_success"]["low"] > y["fetch_success"]["high"] and x["agreement"]["low"] > y["agreement"]["high"]
    assert out["most_reliable"] == "x" and x["most_reliable"] is True and y["most_reliable"] is False


def test_scorecard_flag_needs_a_runner_up_with_enough_decisions(home):
    out = _pair(home, (40, 40, 20, 20), (20, 40, 1, 4))
    assert out["most_reliable"] is None and "fewer than two sources" in out["most_reliable_why"]


def test_scorecard_reads_only(db):
    before = (db / "ninshubur.db").read_bytes()
    _cards(db)
    assert (db / "ninshubur.db").read_bytes() == before


def test_scorecard_is_in_the_results_answer(db):
    (db / "profiles.yaml").write_text("profiles:\n  demo:\n    keywords: [platform]\n", encoding="utf-8")
    status, out = results.build(db, "demo", NOW)
    assert status == 200 and [c["source"] for c in out["scorecards"]["sources"]] == ["alpha", "beta"]
    json.dumps(out)  # the page gets plain JSON


def test_scorecard_every_method_sentence_is_in_the_usage_guide():
    from pathlib import Path
    usage = (Path(__file__).resolve().parents[1] / "docs" / "USAGE.md").read_text(encoding="utf-8")
    for key, sentence in results.METHODS.items():
        assert sentence in usage, f"docs/USAGE.md lacks the method line for {key}"
    assert results.FLAG_METHOD in usage and results.NOT_ENOUGH in usage


def test_scorecard_grade_is_the_letter_of_the_agreement_interval(db):
    a, b = _cards(db)["sources"]
    # alpha: 2 accepted of 4 decided -> under 5 decisions, F; beta: 2 of 2 -> F
    assert a["grade"] == {"value": "F", "n": 4, "window": "last 30 days"} and b["grade"]["value"] == "F"
    conn = connect(db)
    a_items = [r[0] for r in conn.execute("SELECT id FROM items WHERE source='alpha' AND uid IN ('a1','a2','a3')")]
    for k in range(6):
        suggestion(conn, [a_items[k % 3]], 3, [("accepted", 2)])
    conn.commit()
    conn.close()
    a = _cards(db)["sources"][0]
    assert a["agreement"]["k"] == 8 and a["agreement"]["n"] == 10 and a["agreement"]["low"] == 0.4902
    assert a["grade"] == {"value": "C", "n": 10, "window": "last 30 days"}  # 49.0%: from C's 40%, under B's 60%


def test_scorecard_corroboration_counts_copies_of_one_post_once(home):
    write_config(home, {})
    conn = connect(home)
    source(conn, "board", 1, 0.9)
    source(conn, "mirror", 2, 0.6)
    ids = []
    for uid, name, site in (("p1", "board", "board.example"), ("p1-copy", "mirror", "mirror.example")):
        cur = conn.execute("""INSERT INTO items(uid, source, kind, title, url, source_url, first_seen_at, last_seen_at, legal_basis)
                              VALUES (?,?,?,?,?,?,?,?,?)""", (uid, name, "hiring", "Engineer", "https://jobs.fern.example/42",
                                                            f"https://{site}/feed", NOW - DAY, NOW, "public_job_posting"))
        ids.append(int(cur.lastrowid))
    suggestion(conn, ids, 1)  # two sources, one post: not corroborated
    conn.commit()
    conn.close()
    board, mirror = _cards(home)["sources"]
    assert board["corroboration"]["k"] == 0 and board["corroboration"]["n"] == 1
    assert mirror["corroboration"]["k"] == 0 and mirror["corroboration"]["n"] == 1


def test_scorecard_all_time_window_counts_everything(db):
    conn = connect_readonly(db)
    try:
        out = results.scorecards(conn, NOW, None)
    finally:
        conn.close()
    a = out["sources"][0]
    assert out["window"] == {"days": None, "from": None, "to": "2026-10-12"}
    assert a["fetch_success"]["n"] == 11 and a["fetch_success"]["window"] == "all time" and a["taint_events"]["value"] == 3
