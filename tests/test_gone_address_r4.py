# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Round 4 of the per-address rule (guardrail G43): what the round-3 review found.

* F1: a gone address is not asked and not refused, so it must not make a plain outage of the other addresses look like
  refusals (the floor counted it as one on every later run).
* F2: the measured runs on which a source turns ``broken`` when a dead address sits beside a working one that later fails.
  The per-address rule stops such a source later than the old rule did; these numbers pin that, so a change shows up.

Every name is made up. Time is the test clock, moved by hand to each source's own next due time.
"""
from __future__ import annotations

import json

import httpx
import pytest

from ninshubur.schedule import ADDRESSES
from tests.conftest import Env, trust, write_config

HOST = "boards-api.greenhouse.io"
SRC = "board-source"
DAY = 86400


class Boards:
    """A greenhouse source with the given boards. ``script[board]`` is the list of answers, one per request to that board
    (the last repeats): "ok", "down" (connection refused), "binary" (a 200 holding a finding) or a status number."""

    def __init__(self, home, script: dict[str, list]):
        self.script = {b: list(s) for b, s in script.items()}
        self.asked: dict[str, int] = {b: 0 for b in script}
        self.runs = 0
        write_config(home, {SRC: {"adapter": "greenhouse", "params": {"boards": list(script)}, "trust": trust(0, "greenhouse_jobs.v1")}})
        routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}}
        for b in script:
            routes[(HOST, f"/v1/boards/{b}/jobs")] = self._answer(b)
        self.env = Env(home, routes)

    def _answer(self, board: str):
        def answer(request: httpx.Request) -> httpx.Response:
            seq = self.script[board]
            how = seq[min(self.asked[board], len(seq) - 1)]
            self.asked[board] += 1
            if how == "down":
                raise httpx.ConnectError("[Errno 111] Connection refused")
            if isinstance(how, int):
                return httpx.Response(how, content=b"no", headers={"Content-Type": "text/plain"})
            job = {"id": self.runs, "title": f"Role {self.runs}", "absolute_url": f"https://jobs.example/{board}/{self.runs}",
                   "updated_at": "2026-10-05T10:00:00-04:00", "first_published": "2026-10-01T09:00:00-04:00",
                   "location": {"name": "Remote"}}
            return httpx.Response(200, content=json.dumps({"jobs": [job], "meta": {"total": 1}}).encode(),
                                  headers={"Content-Type": "application/json", "ETag": f'"{board}-{self.runs}"'})
        return answer

    @property
    def row(self) -> dict:
        return self.env.source(SRC)

    @property
    def state(self) -> dict:
        return json.loads(self.row["state"] or "{}")

    def natural(self) -> None:
        """One run on the source's own schedule: the clock goes to its next due time (a little past it), no force."""
        row = self.row
        if row is not None:
            self.env.clock.t = max(self.env.clock.t, float(row["next_due_at"]) + 1)
        self.runs += 1
        self.env.run_once()

    def until_broken(self, limit: int = 30) -> int | None:
        """Natural runs until the source is no longer ok or suspect. Returns the run number, or None after ``limit``."""
        for _ in range(limit):
            self.natural()
            if self.row["health"] not in ("ok", "suspect"):
                return self.runs
        return None


# -- F1 -------------------------------------------------------------------------------------------------------------
def test_a_plain_outage_after_one_gone_address_is_not_called_refusals(home):
    """``dead`` answers 404 until it is gone (5 requests); ``a`` and ``b`` answer well until then, and from then on the
    connection fails, run after run. Nothing asked after the address went was refused, so the floor of the old rule (five
    failed runs that had a refusal) must not fire on the strength of the address that is no longer asked."""
    rig = Boards(home, {"dead": [404], "a": ["ok"], "b": ["ok"]})
    for _ in range(60):  # its waits double (12 h, 24 h, then 48 h), so this takes a few dozen runs of a 6 h source
        rig.natural()
        if any(r["n"] >= 5 for r in (rig.state.get(ADDRESSES) or {}).get("streaks", {}).values()):
            break
    assert rig.row["health"] == "ok" and rig.asked["dead"] == 5, "the dead address is gone before the outage starts"
    rig.script["a"] = rig.script["b"] = ["down"]
    for _ in range(5):
        rig.natural()
    assert rig.asked["dead"] == 5, "a gone address is not asked again"
    assert rig.row["fail_count"] >= 5, "five runs of outage"
    assert "floor" not in rig.state, rig.state.get("floor")
    assert "401/403/404/410" not in (rig.row["health_reason"] or ""), rig.row["health_reason"]


@pytest.mark.parametrize("refused_status", [403, 404])
def test_a_floor_over_mixed_failures_names_what_happened_and_the_latest_status(home, refused_status):
    """One address is refused on every run it is asked, the other fails with a connection error: the floor ends the source,
    and its reason says the runs also had other errors, and which refusal was the latest."""
    rig = Boards(home, {"x": [refused_status], "y": ["down"]})
    assert rig.until_broken() is not None and rig.row["health"] == "broken"
    n = rig.row["fail_count"]
    assert rig.row["health_reason"] == f"{n} failed runs in a row, {n} with errors other than 401/403/404/410 (the latest refusal {refused_status})"
    assert rig.state["floor"]["status"] == refused_status


def test_the_floor_wording_says_all_refusals_only_when_every_run_was_one():
    from ninshubur.schedule import floor_text, note_floor, note_other_run
    state: dict = {}
    for fail in range(1, 6):
        note_other_run(state, fail, False)
    note_floor(state, 403, 5, 1_700_000_000.0)
    assert floor_text(state) == "5 consecutive 401/403/404/410 responses" and "other_failed_runs" not in state
    state = {}
    for fail in range(1, 6):
        note_other_run(state, fail, fail == 2)
    note_floor(state, 410, 5, 1_700_000_000.0)
    assert floor_text(state) == "5 failed runs in a row, 1 with errors other than 401/403/404/410 (the latest refusal 410)"
    note_other_run(state, 0, True)  # a good run ends the streak
    assert "other_failed_runs" not in state


# -- F2: the measured exception --------------------------------------------------------------------------------------
# The old rule (``fail_count`` of five in a run that had a refusal) against this rule, as measured on a copy of each by the
# round-3 review (the same scenario and test clock): (the run on which the source went broken, requests to ``y``).
F2 = {
    "403+ok-then-403": ({"x": [403], "y": ["ok", "ok", 403]}, 7, 7, 5),
    "404+ok-then-down": ({"x": [404], "y": ["ok", "down"]}, 6, None, 5),
}


@pytest.mark.parametrize("shape", list(F2))
def test_a_dead_address_beside_a_working_one_that_later_fails_stops_the_source_later_than_the_old_rule(home, shape):
    script, run_now, y_requests, run_old = F2[shape]
    rig = Boards(home, script)
    run = rig.until_broken()
    assert run == run_now, f"broken on run {run}; measured {run_now} (the old rule: {run_old})"
    assert run - run_old <= 2, "at most two runs later than the old rule"
    if y_requests is not None:
        assert rig.asked["y"] == y_requests
