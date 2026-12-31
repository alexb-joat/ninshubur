# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""When an event's site is no longer asked (30 Dec 2026). Three subpages that failed in one run, or a byte budget that ran out
three times, dropped an event for good while ``health`` said ``ok``. Only the event's own homepage counts, our own refusals
never do, and a dropped event is named."""
from __future__ import annotations

import re

import pytest

from ninshubur.__main__ import main
from ninshubur.adapters.base import FetchPlan, get_adapter
from ninshubur.db import ledger_add, uj
from ninshubur.logs import read_jsonl
from ninshubur.schedule import status_summary
from tests.conftest import NOW, SAMPLE_ROUTES, Env, write_config, write_profiles

LIST = ("raw.githubusercontent.com", "/tech-conferences/conference-data/main/conferences/2026/general.json")
HTML = {"Content-Type": "text/html"}
TEXT = {"Content-Type": "text/plain"}
WEEK = 8 * 86400
HOSTS = {"pycon.pt", "www.saastock.com", "growthsummit.example"}
HOME = "<html><title>PyCon</title><body><a href='/speakers'>Speakers</a> <a href='/sponsors'>Sponsors</a> <a href='/partners'>Partners</a></body></html>"


def start(home, routes: dict) -> Env:
    """The sample events, held in summer 2027 so that they are still to come after some months of runs."""
    write_config(home)
    write_profiles(home)
    page = routes[LIST]
    routes = routes | {LIST: page | {"body": re.sub(rb"2026-1[12]", b"2027-06", page["body"])}}
    return Env(home, routes)


def pycon(status: int = 404, robots: str = "", body: str = "no") -> dict:
    routes = {k: v for k, v in SAMPLE_ROUTES.items() if k[0] != "pycon.pt"}
    return routes | {("pycon.pt", "/robots.txt"): {"body": robots, "headers": TEXT}, ("pycon.pt", "/2026"): {"body": HOME, "headers": HTML},
                     ("pycon.pt", "*"): {"status": status, "body": body, "headers": HTML}}


def week(env: Env, host: str = "pycon.pt") -> list[str]:
    """One run a week later: the paths asked of ``host``."""
    env.clock.t += WEEK
    env.seen.calls.clear()
    env.run_once()
    return [p for h, p, *_ in env.seen.calls if h == host and p != "/robots.txt"]


def state(env: Env) -> dict:
    return uj(env.source("event-sites")["state"])


def fails(env: Env) -> list[int]:
    return [st["fails"] for st in state(env)["per_event"].values()]


def why(env: Env) -> list[str]:
    """What ``status`` says of the events no longer asked."""
    return [s["dropped"] for s in status_summary(env.conn, env.clock.now())["sources"] if s["dropped"]]


SUBPAGES = ["/sponsors", "/partners", "/speakers"]
NO_SUBPAGES = "User-agent: *\nDisallow: /speakers\nDisallow: /sponsors\nDisallow: /partners\n"


@pytest.mark.parametrize("routes,first", [(pycon(404), ["/2026", "/sponsors", "/partners", "/speakers"]),
                                          (pycon(503), ["/2026", "/sponsors", "/partners", "/speakers"]),
                                          (pycon(200, NO_SUBPAGES), ["/2026"])], ids=["404", "503", "robots"])
def test_an_event_whose_subpages_fail_is_asked_again(home, routes, first):
    env = start(home, routes)
    env.run_once()
    assert [p for h, p, *_ in env.seen.calls if h == "pycon.pt" and p != "/robots.txt"] == first
    assert fails(env) == [0, 0, 0]
    for _ in range(6):
        assert week(env)[0] == "/2026"
    assert env.source("event-sites")["health"] == "ok" and why(env) == []


def test_a_subpage_that_failed_three_times_rests_for_a_month(home):
    """Asked every week for good, dead links would cost the site a request each and make the source ``broken`` (five runs in
    a row with a refused follow-up link)."""
    env = start(home, pycon(404))
    env.run_once()
    subpages = ["/2026", "/sponsors", "/partners", "/speakers"]
    assert [week(env) for _ in range(7)] == [subpages] * 2 + [["/2026"]] * 3 + [subpages] + [["/2026"]]
    assert env.source("event-sites")["health"] == "ok"


def test_a_subpage_that_answers_again_starts_anew():
    a, st = get_adapter("event_sites"), {}
    sub = FetchPlan(url="https://ev0.example/speakers", key="event_sites:ev0:1", derived_from="https://ev0.example/")
    for ok in (False, False, True, False, False):
        a.update_state(st, sub, ok=ok, codes=() if ok else ("http_404",), now=NOW)
    assert not a.resting(st, sub, NOW)
    a.update_state(st, sub, ok=False, codes=("http_404",), now=NOW)
    assert a.resting(st, sub, NOW + 86400) and not a.resting(st, sub, NOW + 31 * 86400)


def test_a_spent_byte_budget_counts_against_no_event(home):
    env = start(home, dict(SAMPLE_ROUTES))
    env.run_once()
    before = fails(env)
    env.fetcher.daily_bytes = 1
    for _ in range(4):
        env.clock.t += WEEK
        ledger_add(env.conn, "bytes", 5, "confs", env.clock.now())
        env.seen.calls.clear()
        [report] = [r for r in env.run_once() if r.source == "event-sites"]
        assert env.seen.calls == [] and report.refused > 0
    assert fails(env) == before == [0, 0, 0]
    env.fetcher.daily_bytes = 200_000_000
    env.conn.execute("UPDATE sources SET next_due_at=0 WHERE name='event-sites'")  # the refused runs made its interval longer
    week(env)
    assert HOSTS <= env.seen.hosts()


@pytest.mark.parametrize("code", ["byte_budget", "no_turn", "circuit_open", "retry_after", "waits_unreadable", "source_health", "review_overdue",
                                  "host_denied"])
def test_our_own_refusals_are_no_failure_of_an_event(code):
    a, st = get_adapter("event_sites"), {}
    for key in ("event_sites:ev0:home", "event_sites:ev0:1"):
        a.update_state(st, FetchPlan(url="https://ev0.example/", key=key), ok=False, codes=(f"refused:{code}",), now=NOW)
    assert st.get("per_event", {}) == {}


def test_an_event_dropped_by_the_old_counting_is_asked_again():
    """What an older version stored: three failures of our own budget, or of subpages in the run the homepage answered in."""
    a, src = get_adapter("event_sites"), type("S", (), {"params": {}})()
    evs = [{"uid": u, "url": f"https://{u}.example/", "title": u, "start": NOW + 90 * 86400} for u in ("a", "b", "c")]
    old = {"a": {"fails": 3, "failed_at": NOW - WEEK, "code": "refused:byte_budget"},
           "b": {"fails": 3, "last": NOW - WEEK, "failed_at": NOW - WEEK, "code": "http_404", "pages": 1},
           "c": {"fails": 3, "last": NOW - 9 * WEEK, "failed_at": NOW - WEEK, "code": "http_404", "pages": 1}}
    assert sorted(p.url for p in a.plan(src, {"events": evs, "per_event": old}, NOW)) == ["https://a.example/", "https://b.example/"]
    failed_again = {"per_event": {u: dict(st) for u, st in old.items()}}
    for u in old:
        a.update_state(failed_again, FetchPlan(url=f"https://{u}.example/", key=f"event_sites:{u}:home"), ok=False, codes=("http_404",), now=NOW)
    assert [st["fails"] for st in failed_again["per_event"].values()] == [1, 1, 4]


def test_a_dropped_event_is_named_by_status_until_it_is_cleared(home, capsys, monkeypatch):
    env = start(home, pycon() | {("pycon.pt", "/2026"): {"status": 404, "body": "gone", "headers": HTML}})
    env.run_once()
    assert week(env) == ["/2026"] and why(env) == []
    assert week(env) == ["/2026"]
    [said] = why(env)
    assert "pycon.pt" in said and "http_404" in said and said.startswith("1 coming event no longer asked")
    assert week(env) == [] and why(env) == [said]  # still dropped, still said
    uid = next(u for u, st in state(env)["per_event"].items() if st["fails"] >= 3)
    log = [r for r in read_jsonl(env.home / "logs" / "policy.jsonl") if r["event"] == "event_dropped"]
    assert [(r["uid"], r["host"], r["code"]) for r in log] == [(uid, "pycon.pt", "http_404")]  # once, not once a run
    env.conn.commit()
    monkeypatch.setattr("time.time", env.clock.now)
    assert main(["status"]) == 0
    assert f"{said}; `ninshubur sources review event-sites`" in capsys.readouterr().out
    assert main(["sources", "review", "event-sites", "--clear-event", uid]) == 0
    assert why(env) == []


def test_an_event_that_is_over_is_not_named(home):
    env = start(home, pycon() | {("pycon.pt", "/2026"): {"status": 404, "body": "gone", "headers": HTML}})
    env.run_once()
    week(env), week(env)
    assert len(why(env)) == 1
    env.clock.t = NOW + 300 * 86400  # past June 2027, and no run since
    assert why(env) == []


def test_a_person_can_still_look_up_a_resting_subpage():
    """``resting`` is read in a source's own run only (``Scheduler._crawl`` with ``addrs``)."""
    a = get_adapter("event_sites")
    sub = FetchPlan(url="https://ev0.example/speakers", key="event_sites:ev0:1", derived_from="https://ev0.example/")
    assert not a.resting({}, sub, NOW) and not a.resting({"per_event": {"ev0": {"fails": 0}}}, sub, NOW)


def leads(to: str) -> dict:
    """pycon.pt with each subpage redirecting to ``to``."""
    return pycon(robots="User-agent: *\nDisallow: /private\n") | {("pycon.pt", "*"): {"status": 302, "headers": {"Location": to}}}


@pytest.mark.parametrize("to", ["/again", "/private/a"], ids=["loop", "to-disallowed"])
def test_a_subpage_that_redirects_nowhere_useful_rests_too(home, to):
    """These end in a ``refused:`` code, yet a request went out: counted as none, they were asked every week."""
    env = start(home, leads(to))
    env.run_once()
    asked = [week(env) for _ in range(7)]
    assert all(set(SUBPAGES) <= set(a) for a in asked[:2]) and asked[2:5] == [["/2026"]] * 3 and set(SUBPAGES) <= set(asked[5])
    assert fails(env) == [0, 0, 0] and why(env) == []


BAD_PAGES = {"pdf": {"body": b"%PDF-1.7", "headers": {"Content-Type": "application/pdf"}},
             "off-site": {"status": 302, "headers": {"Location": "https://elsewhere.example/"}}}


@pytest.mark.parametrize("page", BAD_PAGES.values(), ids=BAD_PAGES)
def test_a_subpage_that_fails_a_safety_check_rests_at_once_and_costs_no_event(home, page):
    env = start(home, pycon() | {("pycon.pt", "*"): page})
    env.run_once()
    assert why(env) == [] and not any(st.get("flagged") for st in state(env)["per_event"].values())
    assert [week(env) for _ in range(4)] == [["/2026"]] * 3 + [["/2026", *SUBPAGES]]


def test_a_homepage_that_fails_a_safety_check_still_drops_its_event(home):
    env = start(home, pycon() | {("pycon.pt", "/2026"): BAD_PAGES["pdf"]})
    env.run_once()
    assert why(env) == ["1 coming event no longer asked: pycon.pt (content_type_mismatch)"] and week(env) == []


def test_every_resting_subpage_of_a_long_list_is_remembered():
    a, st = get_adapter("event_sites"), {}
    subs = [FetchPlan(url=f"https://ev0.example/speakers/{n}", key=f"event_sites:ev0:{n}") for n in range(20)]
    for _ in range(3):
        for sub in subs:
            a.update_state(st, sub, ok=False, codes=("http_404",), now=NOW)
    assert all(a.resting(st, sub, NOW + 86400) for sub in subs)
