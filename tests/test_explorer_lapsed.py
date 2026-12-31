# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A job past its ``validThrough``, a past event and a cancelled event are not handed off as live records, and a job that is
still open keeps its closing date. On doubt the record is kept: a live one that goes missing is worse than a dead one."""
from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from ninshubur.explorer import looks
from ninshubur.explorer.extract import extract
from ninshubur.explorer.handoff import _item
from tests.test_explorer_ladder import HTML, Env, site

NOW = datetime(2026, 10, 12, 12, 0, tzinfo=UTC).timestamp()


def job(end="", start="2026-06-01", **kw) -> dict:
    return {"type": "hiring", "name": "Reef engineer", "url": "", "start": start, "end": end, "place": "", "org": "", **kw}


def event(start="", end="", **kw) -> dict:
    return {"type": "event", "name": "Tide Conf", "url": "", "start": start, "end": end, "place": "", "org": "", **kw}


@pytest.mark.parametrize("record, why", [
    (job("2026-07-01"), "closed"),
    (job("2026-10-10T17:00:00+02:00"), "closed"),
    (job("2026-10-11"), ""),                       # the 11th is still running somewhere west of Greenwich
    (job("2026-10-12T00:00:00-10:00"), ""),
    (job("2027-01-01"), ""),
    (job(""), ""),                                 # no date: nothing is known
    (job("until filled"), ""),
    (job("1970-01-01"), ""),                       # a placeholder, not a date anyone meant
    (job("2026-08-01", start="2026-09-01"), ""),   # closes before it was posted: one of the two is wrong
    (event("2019-05-01", "2019-05-03"), "over"),
    (event("2026-10-01", "2026-10-30"), ""),       # running now
    (event("2026-10-01", "2026-10-11"), ""),
    (event("2019-05-01"), "over"),
    (event("2026-09-30"), ""),                     # no end given: it may be a season or an exhibition
    (event("2026-08-01"), "over"),
    (event("2027-05-01", "2018-05-02"), ""),       # an end before its start: the later one counts
    (event("", ""), ""),
    (event("next spring"), ""),
    (event("1900-01-01"), ""),
    (event("2027-05-01", status="cancelled"), "cancelled"),
    (event("2019-05-01", status="postponed"), ""),  # the old date is the page's way of naming what moved
])
def test_what_is_no_longer_live(record, why):
    assert looks.lapsed(record, NOW) == why


@pytest.mark.parametrize("status, want", [
    ("https://schema.org/EventCancelled", "cancelled"), ("EventCancelled", "cancelled"),
    ("http://schema.org/EventPostponed", "postponed"), ("https://schema.org/EventScheduled", None), ("", None), (None, None)])
def test_the_parser_says_when_an_event_is_cancelled_or_postponed(status, want):
    ld = {"@type": "Event", "name": "Tide Conf", "startDate": "2027-05-01", "eventStatus": status}
    body = f"<html><head><script type='application/ld+json'>{json.dumps(ld)}</script></head></html>".encode()
    [r] = extract(body, "https://conf.example/", "text/html")["records"]
    assert r.get("status") == want


def test_a_jobs_closing_date_is_kept_on_the_stored_item():
    line = job("2027-01-31", url="https://jobs.example/1", site="jobs.example", page="https://jobs.example/1", stage="trial",
               id="a" * 24, found_at=NOW)
    assert _item(line, (), NOW).attrs["valid_through"] == "2027-01-31"
    assert "valid_through" not in _item({**line, "end": "until filled"}, (), NOW).attrs
    assert "valid_through" not in _item({**line, "end": ""}, (), NOW).attrs


def test_only_the_live_records_of_a_page_are_handed_off(home, policy):
    ld = [{"@type": "JobPosting", "title": "Closed role", "datePosted": "2026-06-01", "validThrough": "2026-07-01"},
          {"@type": "JobPosting", "title": "Open role", "datePosted": "2026-09-01", "validThrough": "2027-07-01"},
          {"@type": "Event", "name": "Past meet", "startDate": "2019-05-01"},
          {"@type": "Event", "name": "Called off", "startDate": "2027-05-01", "eventStatus": "EventCancelled"}]
    body = ("<html><head><title>Board</title>" + "".join(f"<script type='application/ld+json'>{json.dumps(x)}</script>" for x in ld)
            + "</head><body><p>Board</p></body></html>")
    e = Env(home, policy, {("jobs.example", "*"): site({"/": {"body": body, "headers": HTML}})})
    e.clock.t = NOW
    assert e.fr.offer("https://jobs.example/").queued
    got = []
    rep = e.cycle(on_records=got.extend)
    assert [r["name"] for r in got] == ["Open role"]
    assert rep.lines[0].records == 1 and rep.lines[0].lapsed == {"closed": 1, "over": 1, "cancelled": 1}
