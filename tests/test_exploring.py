# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The exploration share: a stated share of the ranked list comes from below the cut, the same ones all day, marked
exploring in ``suggest``, the exports and the page's JSON, so decisions do not only reinforce what already ranks first."""
from __future__ import annotations

import csv
import io
import json
import math
from zoneinfo import ZoneInfo

import pytest

from ninshubur.analyze.suggest import TOP, Suggester, exploration_share, explore_cut, todays_list
from ninshubur.config import DEFAULTS, load_config
from ninshubur.db import connect, connect_readonly
from ninshubur.export import gather, render_csv_suggestions, render_html, render_md
from ninshubur.policy import Policy
from tests.conftest import NOW, write_config

DAY = 86400.0


def rows_(n: int) -> list[dict]:
    """n ranked rows, best first, as Suggester.list hydrates them."""
    return [{"id": i + 1, "fingerprint": f"fp-{i + 1}", "roi": float(n - i)} for i in range(n)]


def add(conn, n: int, *, start: int = 0, status: str = "new", kind: str = "cfp_submit") -> None:
    for i in range(start, start + n):
        conn.execute(
            """INSERT INTO suggestions(fingerprint, kind, profile, title, steps, reasons, evidence, confidence, est_value, est_cost,
               expires_at, status, created_at, updated_at) VALUES (?, ?, 'p', ?, '[]', '[]', '[]', 0.5, ?, 10, ?, ?, ?, ?)""",
            (f"fp-{status}-{i}", kind, f"Suggestion {i}", 1000 - i * 10, NOW + 30 * DAY, status, NOW, NOW))
    conn.commit()


def suggester(home, share=None):
    extra = {} if share is None else {"exploration_share": share}
    write_config(home, sources={}, extra=extra)
    policy = Policy.load(home)
    cfg = load_config(home, policy=policy, quiet_overlay=True)
    conn = connect(home)
    return conn, cfg, Suggester(conn, policy, cfg, {}, now=lambda: NOW, home=home)


# --- the cut itself -----------------------------------------------------------------------------------
@pytest.mark.parametrize(("n", "top", "share"), [(30, 20, 0.1), (100, 20, 0.25), (25, 10, 0.5), (40, 7, 0.1), (21, 20, 0.1)])
def test_exploring_share_is_respected_and_taken_from_below_the_cut(n, top, share):
    out = explore_cut(rows_(n), top, share, "2026-11-26")
    k = min(math.floor(top * share + 1e-9), n - top)
    assert len(out) == top
    explorers = [r for r in out if r["exploring"]]
    assert len(explorers) == k <= top * share
    assert [r["id"] for r in out[: top - k]] == list(range(1, top - k + 1))      # the head is the plain ranking
    assert all(r["id"] > top for r in explorers)                                # every explorer was below the cut
    assert [r["roi"] for r in explorers] == sorted((r["roi"] for r in explorers), reverse=True)
    assert out[top - k:] == explorers                                           # and they come last


def test_exploring_needs_a_list_longer_than_the_cut_and_a_share():
    assert not any(r["exploring"] for r in explore_cut(rows_(20), 20, 0.5, "2026-11-26"))
    assert not any(r["exploring"] for r in explore_cut(rows_(50), 20, 0.0, "2026-11-26"))
    assert not any(r["exploring"] for r in explore_cut(rows_(50), 9, 0.1, "2026-11-26"))   # 10% of 9 rounds down to 0
    assert explore_cut([], 20, 0.1, "2026-11-26") == []


def test_exploring_is_the_same_all_day_and_changes_between_days():
    day = "2026-11-26"
    once = [r["id"] for r in explore_cut(rows_(60), 20, 0.1, day) if r["exploring"]]
    again = [r["id"] for r in explore_cut(rows_(60), 20, 0.1, day) if r["exploring"]]
    assert once == again and len(once) == 2
    days = {tuple(r["id"] for r in explore_cut(rows_(60), 20, 0.1, f"2026-11-{d:02d}") if r["exploring"]) for d in range(1, 15)}
    assert len(days) > 1                                                        # other days draw others


def test_exploring_draws_are_kept_when_a_later_suggestion_arrives():
    base = rows_(60)
    before = {r["fingerprint"] for r in explore_cut([dict(r) for r in base], 20, 0.1, "2026-11-26") if r["exploring"]}
    for extra in range(61, 90):
        grown = [dict(r) for r in base] + [{"id": extra, "fingerprint": f"fp-{extra}", "roi": 0.0}]
        after = {r["fingerprint"] for r in explore_cut(grown, 20, 0.1, "2026-11-26") if r["exploring"]}
        assert after == before or (f"fp-{extra}" in after and len(after & before) == 1)


# --- the share as a setting ---------------------------------------------------------------------------
def test_exploring_share_defaults_to_ten_percent_and_is_read_like_a_learnable_key(home):
    from ninshubur import learn
    from ninshubur.settings import REGISTRY
    assert DEFAULTS["exploration_share"] == 0.1 and REGISTRY["exploration_share"].maximum == 0.5
    assert "exploration_share" not in {s.key for s in learn.candidates()}          # never itself proposed
    _, cfg, _ = suggester(home)
    assert exploration_share(cfg) == (0.1, None)


@pytest.mark.parametrize("bad", ["lots", 0.9, -0.1, True])
def test_an_unusable_exploring_share_turns_exploring_off_and_says_why(home, bad):
    conn, cfg, sug = suggester(home, share=bad)
    add(conn, 40)
    share, why = exploration_share(cfg)
    assert share == 0.0 and why and "nothing is marked exploring" in why
    assert not any(s["exploring"] for s in sug.list())
    conn.close()


# --- marked in suggest ---------------------------------------------------------------------------------
def test_suggest_lists_mark_exploring_only_on_the_new_list(home):
    conn, _, sug = suggester(home)
    add(conn, 40)
    add(conn, 30, status="held")
    new = sug.list()
    assert len(new) == TOP and sum(s["exploring"] for s in new) == 2
    assert all(s["fingerprint"] in {f"fp-new-{i}" for i in range(20, 40)} for s in new if s["exploring"])
    assert not any(s["exploring"] for s in sug.list(status=("held",)))           # the review queue is not explored
    assert not any(s.get("exploring") for s in sug.plan(10_000))                 # nor the time plan
    assert sug.exploring_ids() == {s["id"] for s in new if s["exploring"]}
    conn.close()


@pytest.fixture
def cli(home, capsys, monkeypatch):
    from ninshubur.__main__ import main
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)

    def call(*args: str) -> tuple[int, str, str]:
        code = main(list(args))
        out = capsys.readouterr()
        return code, out.out, out.err
    return call


def test_suggest_command_marks_exploring_in_text_and_json(home, cli):
    conn, _, _ = suggester(home)
    add(conn, 40)
    conn.close()
    code, out, _ = cli("suggest")
    assert code == 0 and out.count("exploring)") == 2
    code, out, _ = cli("suggest", "--json")
    items = json.loads(out)
    assert code == 0 and len(items) == TOP and sum(1 for s in items if s["exploring"]) == 2
    assert all(s["exploring"] is False for s in items[:18])


def test_suggest_command_warns_when_the_exploring_share_is_unusable(home, cli):
    conn, _, _ = suggester(home, share="lots")
    add(conn, 40)
    conn.close()
    code, out, err = cli("suggest")
    assert code == 0 and "exploring)" not in out and "warning: exploration_share needs a number" in err


# --- marked in the exports and the page ------------------------------------------------------------------
def test_exports_mark_the_exploring_suggestions(home):
    conn, _, sug = suggester(home)
    add(conn, 40)
    picked = sug.exploring_ids()
    d = gather(conn, sug, profile=None, statuses=("new", "accepted", "held"), since=None, now=NOW, tz=ZoneInfo("UTC"))
    assert len(d["suggestions"]) == 40 and {s["id"] for s in d["suggestions"] if s["exploring"]} == picked and len(picked) == 2
    md, html = render_md(d), render_html(d)
    assert md.count("exploring") == 2 and html.count(">exploring<") == 2
    recs = list(csv.DictReader(io.StringIO(render_csv_suggestions(d).lstrip("﻿"))))
    assert {int(r["id"]) for r in recs if r["exploring"] == "yes"} == picked
    assert all(r["exploring"] == "" for r in recs if int(r["id"]) not in picked)
    conn.close()


def test_the_page_state_counts_exploring_places_and_matches_suggest(home):
    from ninshubur.webstate import build_state
    conn, cfg, sug = suggester(home)
    add(conn, 40)
    conn.close()
    ro = connect_readonly(home)
    try:
        state = build_state(home, Policy.load(home), cfg, ro, NOW)
        listed = todays_list(ro, cfg, NOW)
    finally:
        ro.close()
    ex = state["totals"]["exploring"]
    assert ex == {"share": 0.1, "top": TOP, "listed": TOP, "count": 2, "problem": None}
    assert sum(s["exploring"] for s in listed) == 2
    assert "Suggestion" not in json.dumps(state)                                 # counts only, never a title
