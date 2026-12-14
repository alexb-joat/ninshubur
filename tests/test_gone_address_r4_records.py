# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Round 4 of the per-address rule (guardrail G43), F4: a source whose addresses change on every run (an event site) must not
keep a record for each address it ever planned. Every name is made up; time is a number moved by hand."""
from __future__ import annotations

import pytest

from ninshubur.adapters.base import FetchPlan
from ninshubur.schedule import ADDRESSES, Addresses

DAY = 86400


def _plans(*urls: str) -> list[FetchPlan]:
    return [FetchPlan(url=u, key=u) for u in urls]


def test_an_event_site_whose_addresses_change_every_run_keeps_a_bounded_record(home):
    """60 runs, a new address each run (and one that answers 404 on its first run, so there is a record to keep), the
    params never change. The record holds the addresses of the last 30 days of runs, not every one ever planned."""
    state: dict = {}
    base, mx = 6 * 3600, 2 * DAY
    sizes = []
    now = 1_700_000_000.0
    for run in range(60):
        now += DAY
        addrs = Addresses(state, base=base, mx=mx, now=now, policy_log=_Null(), source="event-site", params={"k": 1})
        queue = addrs.plan(_plans(f"https://events.example/day/{run}"))
        for plan in queue:
            addrs.answer(plan, 404)
        addrs.finish()
        sizes.append(len((state.get(ADDRESSES) or {}).get("streaks", {})))
    assert max(sizes) <= 31, sizes


class _Null:
    def write(self, line: dict) -> None:
        pass


def _run(state: dict, now: float, urls: list[str], status: dict[str, int] | None = None, params: dict | None = None):
    addrs = Addresses(state, base=6 * 3600, mx=2 * DAY, now=now, policy_log=_Null(), source="event-site", params=params or {"k": 1})
    for plan in addrs.plan(_plans(*urls)):
        addrs.answer(plan, (status or {}).get(plan.url, 200))
    addrs.finish()
    return addrs


def test_the_record_count_after_60_runs_is_the_last_31_days_of_addresses():
    state: dict = {}
    now = 1_700_000_000.0
    for run in range(60):
        now += DAY
        _run(state, now, [f"https://events.example/day/{run}"], {f"https://events.example/day/{run}": 404})
    assert len(state[ADDRESSES]["streaks"]) == 31  # today's and the 30 days before it


def test_a_waiting_record_a_gone_record_and_a_planned_one_are_kept_however_old():
    state: dict = {}
    now = 1_700_000_000.0
    gone, other = "https://events.example/gone", "https://events.example/other"
    for _ in range(5):  # gone: five refusals (three days apart: the longest wait here is two)
        now += 3 * DAY
        _run(state, now, [gone, other], {gone: 404, other: 500})
    now += DAY
    _run(state, now, [other], {other: 404})  # an address that refuses once is kept while it waits
    for _ in range(3):
        now += 40 * DAY  # nothing planned that has a record, for months
        _run(state, now, ["https://events.example/new"])
    streaks = state[ADDRESSES]["streaks"]
    assert gone in streaks and streaks[gone]["n"] == 5
    assert other not in streaks, "one refusal, long past its wait, not planned for 30 days: forgotten"
    now += DAY
    _run(state, now, [gone, other])  # planned again: the gone one is still gone, not asked
    assert state[ADDRESSES]["streaks"][gone]["n"] == 5


def test_a_record_of_an_address_that_is_planned_every_run_is_kept_even_when_its_answers_are_not_refusals():
    state: dict = {}
    now = 1_700_000_000.0
    url = "https://events.example/steady"
    _run(state, now, [url], {url: 404})
    for _ in range(45):
        now += DAY
        _run(state, now, [url], {url: 500})  # asked and failing another way: no refusal, no end of the streak
    assert state[ADDRESSES]["streaks"][url]["n"] == 1


def test_a_param_edit_writes_left_config_only_for_a_gone_address_that_is_not_planned_any_more():
    class Log:
        def __init__(self):
            self.lines: list[dict] = []

        def write(self, line: dict) -> None:
            self.lines.append(line)

    state: dict = {}
    now = 1_700_000_000.0
    gone, once = "https://events.example/gone", "https://events.example/once"
    for i in range(5):
        now += 3 * DAY
        _run(state, now, [gone, once], {gone: 404, once: 404 if i == 0 else 200})
    log = Log()
    addrs = Addresses(state, base=6 * 3600, mx=2 * DAY, now=now + DAY, policy_log=log, source="event-site", params={"k": 2})
    addrs.plan(_plans("https://events.example/new"))
    addrs.finish()
    addrs.flush()
    assert [(x["change"], x["address"]) for x in log.lines] == [("left_config", gone)]


@pytest.mark.parametrize("seen", [None, "x", [1], -5, True, float("inf")])
def test_a_record_whose_seen_stamp_is_not_a_time_is_read_by_its_own_time_and_never_raises(home, seen):
    """``seen`` is new in round 4 and no reader checked it: a record not in the shape the crawler writes must never raise
    (``read_records``). A bad ``seen`` falls back to the record's own time, so an old record still goes after 30 days."""
    state: dict = {}
    now = 1_700_000_000.0
    _run(state, now, ["https://events.example/a"], {"https://events.example/a": 404})
    state[ADDRESSES]["streaks"]["https://events.example/a"]["seen"] = seen
    _run(state, now + 3 * DAY, ["https://events.example/b"])  # within 30 days: kept
    assert "https://events.example/a" in state[ADDRESSES]["streaks"]
    state[ADDRESSES]["streaks"]["https://events.example/a"]["seen"] = seen
    _run(state, now + 40 * DAY, ["https://events.example/b"])  # past 30 days by its own time: gone
    assert "https://events.example/a" not in (state.get(ADDRESSES) or {}).get("streaks", {})
