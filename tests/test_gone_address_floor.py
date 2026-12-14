# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The floor under the per-address rule (guardrail G43): in every case where one address is not simply a dead one among
many, the crawler asks a site no more often, and marks the source ``broken`` no later, than the plain rule did before the
per-address work (``main``: ``fail_count`` of five or more in a run that had any 401, 403, 404 or 410).

Each ceiling below was measured on a copy of ``main`` (the same scenario, the same test clock and the same seeded jitter);
the numbers are in ``MAIN``. Every name is made up. Time is the test clock, moved by hand to each source's own next due time.
"""
from __future__ import annotations

import json

import httpx
import pytest

from tests.conftest import Env, load_sample, trust, write_config
from tests.test_gone_address import HOST, SRC, Rig

MAX_RUNS = 14
# What ``main`` does in each scenario: (requests to the failing address(es), the run on which it marks the source broken).
MAIN = {
    "4x502-then-403": (5, 5),
    "4xdown-then-403": (5, 5),
    "alt-403-502": (5, 5),
    "alt-403-binary": (5, 5),
    "two-addresses-404-and-502": (5, 5),  # each of the two is asked 5 times
    "followups-circuit": (24, 5),         # comment pages asked; the run on which broken
    "followups-budget": (24, 5),
    "followups-500": (29, 5),
}


def natural(env: Env, name: str):
    """A run on the source's own schedule: the clock goes to its next due time (a little past it), no force."""
    row = env.source(name)
    if row is not None:
        env.clock.t = max(env.clock.t, float(row["next_due_at"]) + 1)
    return env.run_once()


def asked_count(rig: Rig, board: str) -> int:
    return sum(1 for c in rig.env.seen.calls if c[1] == f"/v1/boards/{board}/jobs")


def run_until_broken(rig: Rig, scripts: dict[str, list]) -> int | None:
    """Natural runs; each address answers the next entry of its script (the last one repeats). Returns the run on which the
    source went broken, or None after ``MAX_RUNS``."""
    for run in range(MAX_RUNS):
        for board, seq in scripts.items():
            rig.mode[board] = seq[min(run, len(seq) - 1)]
        rig.runs += 1
        natural(rig.env, SRC)
        if rig.row["health"] not in ("ok", "suspect"):
            return run + 1
    return None


MIXED = {
    "4x502-then-403": [502, 502, 502, 502, 403],
    "4xdown-then-403": ["down", "down", "down", "down", 403],
    "alt-403-502": [403, 502, 403, 502, 403, 502, 403, 502, 403],
    "alt-403-binary": [403, "binary"] * 8,
}


@pytest.mark.parametrize("shape", list(MIXED))
def test_one_address_with_mixed_failures_is_stopped_no_later_than_main_does(home, shape):
    """N2 and N4: one address, an error of another kind between its refusals (or a 200 holding a finding). Every one of
    these counts on ``fail_count`` and the last answer is a refusal, so ``main`` ends it at the fifth request."""
    rig = Rig(home, names=["solo"])
    ceiling, ceiling_run = MAIN[shape]
    broken_run = run_until_broken(rig, {"solo": MIXED[shape]})
    assert broken_run is not None and broken_run <= ceiling_run, f"broken on run {broken_run}, main on run {ceiling_run}"
    assert asked_count(rig, "solo") <= ceiling
    assert rig.row["health"] == "broken"


def test_two_addresses_one_404_one_502_are_both_stopped_no_later_than_main_does(home):
    """N2: ``main`` asks both on every run and marks the source broken at the fifth, because each run fails and has a 404.
    The dead one waits by itself, and the sick one still fails the source's run, so the standing refusal counts."""
    rig = Rig(home, names=["dead", "sick"])
    ceiling, ceiling_run = MAIN["two-addresses-404-and-502"]
    broken_run = run_until_broken(rig, {"dead": [404], "sick": [502]})
    assert broken_run is not None and broken_run <= ceiling_run, f"broken on run {broken_run}, main on run {ceiling_run}"
    assert asked_count(rig, "dead") <= ceiling and asked_count(rig, "sick") <= ceiling


class Forum:
    """An ``hn``-like source: the search always answers well, every comment page answers ``comment_status``."""

    def __init__(self, home):
        self.stories = json.loads(load_sample("hn/whoishiring_stories.json"))
        self.runs = 0
        self.comment_requests = 0
        self.comment_status = 403
        write_config(home, {"forum": {"adapter": "hn", "params": {"freelancer_threads": False}, "trust": trust(2, "hn_story.v1")}})
        self.env = Env(home, {("hn.algolia.com", "/robots.txt"): {"status": 404, "body": ""},
                              ("hn.algolia.com", "/api/v1/search_by_date"): self._answer})

    def _answer(self, request):
        if dict(request.url.params).get("tags", "").startswith("comment"):
            self.comment_requests += 1
            return httpx.Response(self.comment_status, content=b"no", headers={"Content-Type": "text/plain"})
        d = json.loads(json.dumps(self.stories))
        for h in d["hits"]:
            h["points"] = self.runs  # a new page each run
        return httpx.Response(200, content=json.dumps(d).encode(), headers={"Content-Type": "application/json"})

    @property
    def row(self):
        return self.env.source("forum")

    def natural(self):
        self.runs += 1
        return natural(self.env, "forum")

    def state(self) -> dict:
        return json.loads(self.row["state"] or "{}")


@pytest.mark.parametrize("gap", ["circuit", "budget", "500"])
def test_a_gap_run_does_not_end_the_follow_up_streak(home, gap):
    """N1: every comment page answers 403, except in run 3: the fetcher refuses the whole run (its circuit is open, or the
    day's bytes are spent), or the comment pages answer 500. ``main`` marks the source broken on run 5."""
    f = Forum(home)
    ceiling, ceiling_run = MAIN[f"followups-{gap}"]
    gate = f.env.fetcher.gate
    broken_run = None
    for run in range(1, MAX_RUNS + 1):
        if run == 3:
            if gap == "circuit":
                gate.state("hn.algolia.com").paused_until = 10**12
            elif gap == "budget":
                saved, f.env.fetcher.daily_bytes = f.env.fetcher.daily_bytes, 1
            else:
                f.comment_status = 500
        f.natural()
        if run == 3:
            gate.state("hn.algolia.com").paused_until = 0
            f.comment_status = 403
            if gap == "budget":
                f.env.fetcher.daily_bytes = saved
        if f.row["health"] not in ("ok", "suspect"):
            broken_run = run
            break
    assert broken_run is not None and broken_run <= ceiling_run, f"broken on run {broken_run}, main on run {ceiling_run}"
    assert f.comment_requests <= ceiling, f"{f.comment_requests} comment requests, main {ceiling}"


def test_a_run_that_asked_nothing_is_not_a_good_run_for_the_follow_up_streak(home):
    """N1 and N5: the streak ends on a good answer with no error, as ``main``'s reset does, and on nothing else."""
    from ninshubur.schedule import FOLLOWUPS, RunReport, note_followups
    state = {FOLLOWUPS: {"n": 3, "status": 403, "since": 1.0, "at": 2.0}}
    for report in (RunReport("x"), RunReport("x", fetched=4, refused=4), RunReport("x", fetched=1, errors=1)):
        note_followups(state, report, 5.0)
        assert state[FOLLOWUPS]["n"] == 3, report
    note_followups(state, RunReport("x", fetched=2, changed=1), 5.0)
    assert FOLLOWUPS not in state


def test_a_state_saved_by_main_at_four_failures_gets_one_more_request(home):
    """N7: a source with one address, ``fail_count`` 4 from 403s under ``main`` (no per-address record yet). The upgrade must
    not start it again at none: one more refusal, and it is ``broken`` as ``main`` would have made it."""
    rig = Rig(home, names=["solo"])
    rig.go()  # creates the source row
    rig.env.conn.execute("UPDATE sources SET fail_count=4, interval_s=base_interval_s*16, state='{}' WHERE name=?", (SRC,))
    rig.mode["solo"] = 403
    _, asked = rig.go(30 * 86400)
    assert asked == ["solo"]
    assert rig.row["health"] == "broken"
    assert "401/403/404/410" in rig.row["health_reason"]


def test_a_state_saved_by_main_at_four_failures_is_not_broken_by_one_good_run(home):
    """The floor needs this run to have a refusal: a run that fails some other way does not make the source broken."""
    rig = Rig(home, names=["solo"])
    rig.go()
    rig.env.conn.execute("UPDATE sources SET fail_count=4, interval_s=base_interval_s*16, state='{}' WHERE name=?", (SRC,))
    rig.mode["solo"] = 502
    rig.go(30 * 86400)
    assert rig.row["health"] == "ok" and rig.row["fail_count"] == 5


def streaks_of(rig: Rig) -> dict:
    return (json.loads(rig.row["state"]).get("addresses") or {}).get("streaks") or {}


def key(board: str) -> str:
    return f"https://{HOST}/v1/boards/{board}/jobs?content=false"


def left_lines(rig: Rig) -> list[dict]:
    return [r for r in rig.policy_log() if r.get("event") == "address_gone" and r.get("change") == "left_config"]


@pytest.mark.parametrize("planned", [[], ["board03"]])
def test_a_run_that_plans_fewer_addresses_forgets_no_streak(home, monkeypatch, planned):
    """N5: ``event_sites`` plans nothing once its daily budget is spent, and a part of its list on another day. A gone address
    and a standing streak stay as they are; no ``left_config`` line is written; a run that asked nothing does not end the
    follow-up streak."""
    from ninshubur.schedule import FOLLOWUPS
    rig = Rig(home, 3)
    rig.mode["board01"] = 404
    for _ in range(5):
        rig.go()
    rig.mode["board02"] = 404
    for _ in range(2):
        rig.go()
    before = streaks_of(rig)
    assert before[key("board01")]["n"] == 5 and before[key("board02")]["n"] == 2
    state = json.loads(rig.row["state"])
    state[FOLLOWUPS] = {"n": 3, "status": 403, "since": 1.0, "at": 2.0}
    rig.env.conn.execute("UPDATE sources SET state=? WHERE name=?", (json.dumps(state), SRC))
    adapter = rig.env.scheduler.adapter("greenhouse")
    real = type(adapter).plan
    monkeypatch.setattr(type(adapter), "plan", lambda self, src, st, now: [p for p in real(self, src, st, now) if any(b in p.url for b in planned)])
    rig.go()
    assert streaks_of(rig) == before
    if not planned:  # a run that asked nothing is no good run; one whose planned address answered well is (``main``'s reset rule)
        assert json.loads(rig.row["state"])[FOLLOWUPS]["n"] == 3
    assert left_lines(rig) == []
    monkeypatch.undo()
    rig.go()  # the full list is back: board01 is still gone, board02 goes on
    assert streaks_of(rig)[key("board01")]["n"] == 5 and key("board02") in streaks_of(rig)


def test_an_address_that_really_left_the_config_is_still_forgotten(home):
    """N5 must not break the cleanup: removing an address from the source's params drops its record, and a gone one says so."""
    rig = Rig(home, 3)
    rig.mode["board01"] = 404
    for _ in range(5):
        rig.go()
    rig.start(["board02", "board03"])
    rig.go()
    assert key("board01") not in streaks_of(rig)
    assert len(left_lines(rig)) == 1


def test_a_source_made_broken_by_the_floor_says_why_in_status_health_and_the_page_and_a_review_clears_it(home, capsys):
    """E: when the floor and not the per-address rules marks the source, the reason is ``main``'s own line, and every place
    that shows a broken source shows it; ``sources review --clear`` forgets the mark with the rest."""
    from ninshubur import health
    from ninshubur.__main__ import main
    from ninshubur.config import load_config
    from ninshubur.db import connect_readonly
    from ninshubur.policy import Policy
    from ninshubur.webstate import build_state
    rig = Rig(home, names=["solo"])
    assert run_until_broken(rig, {"solo": MIXED["4x502-then-403"]}) == 5
    line = "5 failed runs in a row, 4 with errors other than 401/403/404/410 (the latest refusal 403)"
    assert rig.row["health_reason"] == line
    assert json.loads(rig.row["state"])["floor"]["status"] == 403
    assert main(["status"]) == 0
    assert line in capsys.readouterr().out
    now = rig.env.clock.now()
    result = health.check(rig.home, now)
    assert result.state == "degraded" and line in json.dumps([r.__dict__ if hasattr(r, "__dict__") else str(r) for r in result.why])
    cfg = load_config(rig.home, policy=Policy.load(rig.home), quiet_overlay=True)
    page = build_state(rig.home, Policy.load(rig.home), cfg, connect_readonly(rig.home), now)
    assert next(r for r in page["sources"] if r["name"] == SRC)["reason"] == line
    rig.env.ingestor.clear(SRC)
    assert "floor" not in json.loads(rig.row["state"]) and rig.row["health"] == "ok"


def test_a_200_with_a_content_finding_does_not_end_an_address_streak(home):
    """N4: under rule A only a clean 200 or 304 ends a streak. A 200 that holds a finding is a failure of the source's run
    and leaves the address's streak where it is, so alternating it with a 403 still adds up to five refusals."""
    rig = Rig(home, names=["solo"])
    rig.mode["solo"] = 403
    rig.go()
    rig.mode["solo"] = "binary"
    rig.go()
    assert streaks_of(rig)[key("solo")]["n"] == 1  # not ended, not added to
    rig.mode["solo"] = 403
    rig.go()
    assert streaks_of(rig)[key("solo")]["n"] == 2
    rig.mode["solo"] = "ok"  # a clean 200 does end it
    rig.go()
    assert streaks_of(rig) == {}


def test_a_changed_config_still_cleans_up_a_record_that_is_not_planned_and_an_old_record_has_no_config_mark(home):
    """N5: ``planned`` and the params' mark decide; a record saved before the mark existed counts as a changed config once."""
    rig = Rig(home, 3)
    rig.mode["board01"] = 404
    rig.go()
    record = json.loads(rig.row["state"])["addresses"]
    assert record["config"] and key("board01") in record["streaks"]
    del record["config"]
    state = json.loads(rig.row["state"])
    state["addresses"] = record
    rig.env.conn.execute("UPDATE sources SET state=? WHERE name=?", (json.dumps(state), SRC))
    rig.start(["board02", "board03"])
    rig.go()
    assert key("board01") not in streaks_of(rig)
