# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The per-address rule (G43) must never make the crawler ask a site more often, or sooner, than the rule before it did.

Each test names what ``main`` did as its floor: the same or fewer requests to the failing addresses, gaps no shorter, and a
source that backs off or turns ``broken`` where it did before. Names are made up; the network is the mock transport and time
is the test clock, so nothing depends on how fast the machine is.
"""
from __future__ import annotations

import json

import httpx
import pytest

from ninshubur.logs import read_jsonl
from tests.conftest import Env, load_sample, trust, write_config
from tests.test_gone_address import Rig

HOUR = 3600


class LowJitter:
    """A jitter source that always draws the earliest end of the range: every run comes as early as the jitter allows."""

    @staticmethod
    def uniform(a: float, b: float) -> float:
        return a


def natural(rig: Rig) -> tuple[object, list[str]]:
    """Run the source when its own schedule says it is due (one second after), not forced. Returns (report, addresses asked)."""
    row = rig.row
    if row is not None:
        rig.env.clock.t = max(rig.env.clock.t, float(row["next_due_at"]) + 1)
    rig.runs += 1
    before = len(rig.env.seen.calls)
    rep = rig.env.run_once()
    asked = [c[1].split("/")[3] for c in rig.env.seen.calls[before:] if c[1].startswith("/v1/boards/")]
    return (rep[0] if rep else None), asked


def gap_floor(base: int, mx: int, fail: int) -> float:
    """The shortest gap ``main`` leaves after the run that made ``fail`` failures in a row (the ±10 % jitter at its lowest)."""
    return 0.9 * min(mx, base * 2 ** min(fail, 8))


# -- H1: a follow-up link answering 403 ---------------------------------------------------------------------------------
class ForumRig:
    """An ``hn`` source: its search answers 200 with a listing that changes every run, and every comment page (the follow-up
    links) answers ``comment_status``."""

    def __init__(self, home, comment_status: int = 403):
        self.home, self.comment_status = home, comment_status
        self.stories = json.loads(load_sample("hn/whoishiring_stories.json"))
        self.runs = 0
        self.comment_requests = 0
        write_config(home, {"forum": {"adapter": "hn", "params": {"freelancer_threads": False}, "trust": trust(2, "hn_story.v1")}})
        self.env = Env(home, {("hn.algolia.com", "/robots.txt"): {"status": 404, "body": ""},
                              ("hn.algolia.com", "/api/v1/search_by_date"): self._answer})

    def _answer(self, request: httpx.Request) -> httpx.Response:
        if dict(request.url.params).get("tags", "").startswith("comment"):
            self.comment_requests += 1
            if self.comment_status == 200:
                return httpx.Response(200, content=load_sample("hn/whoishiring_comments.json"), headers={"Content-Type": "application/json"})
            return httpx.Response(self.comment_status, content=b"no", headers={"Content-Type": "text/plain"})
        d = json.loads(json.dumps(self.stories))
        for h in d["hits"]:
            h["points"] = self.runs  # the listing changes on every run, as a live search does
        return httpx.Response(200, content=json.dumps(d).encode(), headers={"Content-Type": "application/json"})

    @property
    def row(self) -> dict:
        return self.env.source("forum")

    def natural(self):
        row = self.row
        if row is not None:
            self.env.clock.t = max(self.env.clock.t, float(row["next_due_at"]) + 1)
        self.runs += 1
        before = self.comment_requests
        rep = self.env.run_once()
        return (rep[0] if rep else None), self.comment_requests - before


@pytest.mark.parametrize("status", [401, 403, 404, 410])
def test_follow_up_links_refused_five_runs_in_a_row_still_break_the_source(home, status):
    """H1. The search answers 200, every comment page answers ``status``. On ``main``: the source backs off on each run
    (4 → 8 → 12 h), is ``broken`` at run 5, and is not asked again. It must be no kinder to the site than that."""
    rig = ForumRig(home, status)
    base = None
    asked, intervals = [], []
    for run in range(1, 9):
        rep, n = rig.natural()
        if rep is None:  # broken: nothing is due any more
            break
        base = base or rig.row["base_interval_s"]
        asked.append(n)
        intervals.append(rig.row["interval_s"])
        assert rig.row["fail_count"] == run, f"run {run}: a refused follow-up link counts against the source"
    row = rig.row
    assert row["health"] == "broken", f"after {len(asked)} runs: health={row['health']} fail={row['fail_count']}"
    assert len(asked) == 5 and sum(asked) <= 5 * max(asked)
    assert intervals == sorted(intervals) and intervals[-1] > base
    assert f"follow-up pages refused: {status} on 5 runs in a row" in row["health_reason"]
    requests_at_break = rig.comment_requests
    rig.natural()
    assert rig.comment_requests == requests_at_break  # a broken source is not asked again (G22)


def test_a_clean_run_ends_the_follow_up_streak_and_a_timeout_does_not(home):
    rig = ForumRig(home, 403)
    for _ in range(3):
        rig.natural()
    assert json.loads(rig.row["state"])["followups"]["n"] == 3
    rig.comment_status = 500  # a run whose only errors are other statuses: neither adds nor ends it
    rig.natural()
    assert json.loads(rig.row["state"])["followups"]["n"] == 3
    rig.comment_status = 200  # comment pages answer, nothing fails: the streak ends
    rep, _ = rig.natural()
    assert rep.errors == 0 and "followups" not in json.loads(rig.row["state"])
    assert rig.row["fail_count"] == 0 and rig.row["interval_s"] == rig.row["base_interval_s"]


def test_a_clear_forgets_the_follow_up_streak(home):
    rig = ForumRig(home, 403)
    for _ in range(5):
        rig.natural()
    assert rig.row["health"] == "broken"
    rig.env.ingestor.clear("forum")
    assert rig.row["health"] == "ok" and "followups" not in json.loads(rig.row["state"])


# -- H2: a timeout or a 5xx on some addresses ---------------------------------------------------------------------------
@pytest.mark.parametrize("bad_first", [True, False])
@pytest.mark.parametrize("how", [502, 500, 504, "down"])
def test_one_address_of_three_failing_softly_still_backs_the_source_off(home, how, bad_first):
    """H2a. One of three addresses answers 502 (or 500, 504, or refuses the connection) on every run, the other two answer
    well. On ``main`` the source backs off 12 → 24 → 48 h and stays at 48 h. The gaps must be no shorter than that."""
    rig = Rig(home, 3)
    rig.mode[rig.names[0 if bad_first else -1]] = how
    base = mx = None
    last = None
    for run in range(1, 6):
        rep, _ = natural(rig)
        row = rig.row
        base, mx = row["base_interval_s"], row["max_interval_s"]
        assert rep.errors == 1 and rep.changed == 2
        assert row["health"] == "ok"
        assert row["fail_count"] == run, f"run {run}: fail={row['fail_count']} interval_h={row['interval_s'] / HOUR:.0f}"
        assert row["interval_s"] == min(mx, base * 2 ** run)
        if last is not None:
            assert row["last_run_at"] - last >= gap_floor(base, mx, run - 1)
        last = row["last_run_at"]
    assert rig.row["interval_s"] == mx


def test_23_of_24_addresses_refusing_the_connection_back_the_source_off_with_the_good_one_first(home):
    """H2b. The good address is first in the config, 23 refuse the connection. ``main`` backs the source off to 48 h by
    run 3; so does this, and it asks no more often."""
    rig = Rig(home, 24)
    for b in rig.names[1:]:
        rig.mode[b] = "down"
    runs, requests = [], 0
    for run in range(1, 5):
        rep, asked = natural(rig)
        row = rig.row
        base, mx = row["base_interval_s"], row["max_interval_s"]
        requests += len(asked)
        runs.append(row["last_run_at"])
        assert rep.changed == 1 and rep.errors >= 1
        assert row["fail_count"] == run and row["interval_s"] == min(mx, base * 2 ** run), f"run {run}"
        if run > 1:
            assert runs[-1] - runs[-2] >= gap_floor(base, mx, run - 1)
    assert rig.row["interval_s"] == rig.row["max_interval_s"]
    assert requests <= 4 * 24  # never more than every address on every run


@pytest.mark.parametrize("how", ["down", 500, 502, 504, 429, 503])
def test_a_good_answer_cancels_no_failure_but_an_addresss_own_refusal(home, how):
    """A good answer from another address used to cancel a timeout, a 5xx and a 429 as well; none of them may be cancelled."""
    rig = Rig(home, 3)
    rig.mode["board02"] = how
    rig.go()
    assert rig.row["fail_count"] == 1, how
    assert rig.row["interval_s"] == 2 * rig.row["base_interval_s"], how


# -- C: a waiting address is never asked before its own wait ends -----------------------------------------------------
def test_addresses_that_wait_are_not_asked_at_the_sources_pace_when_the_good_one_leaves(home):
    """M1. a and b answer 404 and reach a 48 h wait while c is good; then c leaves the config. ``main`` asked a and b again
    after about 50 h and 44 h; the rule before this fix after about 14 h and 11 h. Neither may be asked before 48 h after
    its own last answer, the wait is no failure of the source, and the count of asks before ``broken`` is the same, five."""
    rig = Rig(home, names=["board-a", "board-b", "board-c"])
    rig.mode["board-a"] = rig.mode["board-b"] = 404
    last = {}
    for _ in range(3):
        _, asked = rig.go()
        for b in asked:
            last[b] = rig.env.clock.now()
    rig.start(["board-a", "board-b"])
    asked_at: dict[str, list[float]] = {"board-a": [last["board-a"]], "board-b": [last["board-b"]]}
    for _ in range(14):
        if rig.row["health"] != "ok":
            break
        fail_before = rig.row["fail_count"]
        rep, asked = natural(rig)
        now = rig.env.clock.now()
        for b in asked:
            asked_at[b].append(now)
        if not asked:
            assert rep.errors == 0 and rep.fetched == 0 and rig.row["fail_count"] == fail_before, "a wait is no failure"
            assert rig.row["next_due_at"] >= now
    assert rig.row["health"] == "broken"
    for b, times in asked_at.items():
        assert len(times) == 3, (b, "the third answer, then the fourth and fifth: five in all, as on main")
        gaps = [(y - x) / HOUR for x, y in zip(times, times[1:], strict=False)]
        assert min(gaps) >= 48, (b, gaps)  # each follows a 48 h wait


def test_a_run_that_comes_early_by_jitter_does_not_ask_a_waiting_address(home):
    """C. One address, answering 404: after the second answer it waits 24 h and the source's own interval is 24 h, jittered
    to as little as 21.6 h. A run at 21.6 h asks nothing, is no failure, and the next run is set to when the wait ends."""
    rig = Rig(home, 1)
    rig.env.scheduler.rng = LowJitter()
    rig.mode["board01"] = 404
    natural(rig)
    rig.go(12 * HOUR + 1)  # the first wait (12 h) has ended: the second answer
    row = rig.row
    assert row["fail_count"] == 2 and row["interval_s"] == 4 * row["base_interval_s"]
    answered_at = row["last_run_at"]
    assert row["next_due_at"] - answered_at == pytest.approx(0.9 * row["interval_s"])  # the early draw
    before = len(rig.env.seen.calls)
    rep, asked = natural(rig)
    assert asked == [] and len(rig.env.seen.calls) == before, "the address is still waiting: no request at all"
    assert rep.errors == 0 and rig.row["fail_count"] == 2 and rig.row["health"] == "ok"
    assert rig.row["next_due_at"] == pytest.approx(answered_at + 4 * row["base_interval_s"])
    _, asked = natural(rig)
    assert asked == ["board01"]
    assert rig.row["last_run_at"] - answered_at >= 4 * row["base_interval_s"]


def test_a_source_with_one_address_asks_as_often_as_before_and_no_sooner(home):
    """The one-address floor. On ``main`` the source asks on every run, five runs and it is ``broken``. Here the runs that
    would have come early find the address still waiting, so there may be more runs, but never more requests and never a
    shorter gap between two requests than the source's own interval of the run before."""
    rig = Rig(home, 1)
    rig.mode["board01"] = 404
    requests: list[tuple[float, float]] = []  # (time asked, the source's own gap after it)
    for _ in range(20):
        if rig.row is not None and rig.row["health"] != "ok":
            break
        _, asked = natural(rig)
        if asked:
            requests.append((rig.env.clock.now(), rig.row["next_due_at"] - rig.row["last_run_at"]))
        assert rig.row["fail_count"] <= len(requests)
    assert rig.row["health"] == "broken" and len(requests) == 5 and rig.row["fail_count"] == 5
    for (t0, gap), (t1, _) in zip(requests, requests[1:], strict=False):
        assert t1 - t0 >= gap - 1, "a gap shorter than the one main would have left"


def test_a_source_with_one_address_that_is_good_is_untouched(home):
    rig = Rig(home, 1)
    for _ in range(4):
        rep, asked = natural(rig)
        assert asked == ["board01"] and rep.errors == 0 and rig.row["fail_count"] == 0


def test_a_run_with_every_address_waiting_writes_no_request_and_names_why(home):
    rig = Rig(home, 2)
    rig.mode["board01"] = rig.mode["board02"] = 404
    rig.go()
    rig.go()
    now = rig.env.clock.now()
    before = len(rig.env.seen.calls)
    rep, asked = rig.go(HOUR)  # one hour later: both wait 12 h or more
    assert asked == [] and len(rig.env.seen.calls) == before
    assert rep.fetched == 0 and rep.errors == 0 and "waiting" in rep.note
    assert rig.row["fail_count"] == 2
    assert rig.row["next_due_at"] >= now + HOUR


def test_the_policy_log_has_no_line_for_a_wait(home):
    rig = Rig(home, 1)
    rig.mode["board01"] = 404
    natural(rig)
    natural(rig)
    assert [r for r in read_jsonl(home / "logs" / "policy.jsonl") if r["event"] == "address_gone"] == []


def test_a_source_broken_by_follow_up_pages_says_why_in_status_the_page_and_health(home, capsys):
    from ninshubur import health
    from ninshubur.__main__ import main
    from ninshubur.config import load_config
    from ninshubur.db import connect_readonly
    from ninshubur.policy import Policy
    from ninshubur.webstate import build_state
    rig = ForumRig(home, 403)
    for _ in range(5):
        rig.natural()
    rig.env.conn.commit()
    line = "follow-up pages refused: 403 on 5 runs in a row"
    assert main(["status"]) == 0
    assert line in capsys.readouterr().out
    cfg = load_config(home, policy=Policy.load(home), quiet_overlay=True)
    page = build_state(home, Policy.load(home), cfg, connect_readonly(home), rig.env.clock.now())
    assert next(r for r in page["sources"] if r["name"] == "forum")["reason"] == line
    h = health.check(home, rig.env.clock.now())
    assert h.state == "degraded" and [r.code for r in h.why] == ["address_gone"] and line in h.why[0].text


# -- the two mutations that once passed every test ------------------------------------------------------------------
@pytest.mark.parametrize("other", [500, 502, 429, 503, 400, 418])
def test_an_answer_that_is_neither_good_nor_a_refusal_does_not_end_a_streak(home, other):
    """Mutation "any other status ends a streak": 404 three times, then ``other`` three times (no 200, no 304), then 404
    twice more. The streak never ended, so the fifth 404 makes the address gone."""
    rig = Rig(home, 2)
    rig.mode["board01"] = 404
    for _ in range(3):
        rig.go()
    rig.mode["board01"] = other
    for _ in range(3):
        assert "board01" in rig.go()[1]
    streak = json.loads(rig.row["state"])["addresses"]["streaks"]
    assert next(iter(streak.values()))["n"] == 3
    rig.mode["board01"] = 404
    rig.go()
    assert "board01" in rig.go()[1]  # the fifth 404
    assert "board01" not in rig.go()[1]  # gone


def test_a_content_finding_on_one_address_backs_the_source_off_though_another_answered_well(home):
    """Mutation "content findings cancelled too": a 200 that holds a binary file is a finding, not an address's own
    refusal, so the source backs off as it did before the per-address rule."""
    rig = Rig(home, 3)
    rig.mode["board02"] = "binary"
    report, _ = rig.go()
    assert report.errors == 1 and report.changed == 2
    assert rig.row["fail_count"] == 1 and rig.row["interval_s"] == 2 * rig.row["base_interval_s"]
    rig.go()
    assert rig.row["fail_count"] == 2
