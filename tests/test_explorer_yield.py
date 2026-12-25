# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What the explorer's pages bring: a record counts once, however many pages repeat it."""
from __future__ import annotations

import json

import pytest

from ninshubur.db import connect as connect_main
from ninshubur.explorer import yields
from ninshubur.explorer.frontier import Frontier
from ninshubur.explorer.handoff import Writer
from ninshubur.explorer.store import connect
from ninshubur.items import item_uid
from ninshubur.logs import JsonlLog
from tests.conftest import NOW
from tests.test_explorer_cli import cli  # noqa: F401 — a fixture
from tests.test_explorer_frontier import Clock
from tests.test_explorer_ladder import Env, html, site

DAY = 86400


def rec(name: str, page: str, site: str = "conf.example") -> dict:
    return {"type": "event", "name": name, "url": f"https://{site}/", "start": "2027-03-04", "end": "", "place": "", "org": "",
            "site": site, "page": page, "stage": "trial", "taint": []}


def read(f: Frontier, url: str, useful: bool = False, **kw) -> str | None:
    assert f.offer(url).queued
    body = f"<p>{' '.join(url[-1] * k for k in range(1, 40))}</p>".encode()  # unlike the other pages: no near-duplicate stop
    return f.record(url, status=200, body=body, useful=useful, **kw)


@pytest.mark.parametrize("table", [True, False])  # False: a database no run has opened since the table was added
def test_the_report_counts_a_repeated_record_once_and_pages_on_sites_that_never_gave_one(cli, home, policy, table):  # noqa: F811
    clock = Clock(NOW - DAY)
    f = Frontier(connect(home), policy, home, now=clock)
    w = Writer(home, JsonlLog(home / "x.jsonl"), now=clock)
    for i in range(3):  # yesterday: one event on three pages, and a page of a site with nothing
        read(f, f"https://conf.example/p{i}x", useful=True)
        w.write([rec("Tide Conf", f"https://conf.example/p{i}x")])
    read(f, "https://empty.example/a")
    clock.t = NOW       # today: the same event again, and a new one
    read(f, "https://conf.example/again", useful=True)
    w.write([rec("Tide Conf", "https://conf.example/again"), rec("Reef Conf", "https://conf.example/again")])
    f.conn.execute("DROP TABLE explorer_records")
    if table:
        yields.ensure(f.conn, home)
    f.conn.close()
    code, out = cli("explore", "yield", "--days", "2")
    table = [ln.split() for ln in out.splitlines()[1:4]]
    assert code == 0
    assert [r[1:] for r in table] == [["4", "1", "0", "25.0", "25%"], ["1", "1", "0", "100.0", "0%"], ["5", "2", "0", "40.0", "20%"]]


def over_ld(name: str, start: str = "2018-05-01", kind: str = "Event") -> str:
    key = "startDate" if kind == "Event" else "datePosted"
    title = "name" if kind == "Event" else "title"
    return f"<script type='application/ld+json'>{json.dumps({'@type': kind, title: name, key: start})}</script>"


@pytest.mark.parametrize("start,end,want", [
    ("2018-05-01", "", True), ("2026-10-11", "", True), ("2026-10-12", "", False), ("2027-05-01", "", False),
    ("2026-10-08", "2026-10-13", False), ("2026-10-05", "2026-10-08", True),   # one that is running is not over
    ("2027-05-01", "2018-05-02", False),                                       # an end before its start: the later one counts
    ("", "", False), ("next spring", "", False), ("", "2018-05-02", True)])
def test_an_event_is_over_when_its_last_date_is_a_day_or_more_before_it_was_found(start, end, want):
    assert yields.is_over({"type": "event", "start": start, "end": end}, NOW) is want
    assert yields.is_over({"type": "hiring", "start": start, "end": end}, NOW) is False  # its start is the day it was posted


@pytest.mark.parametrize("migrated", [False, True])  # False: a database no run has opened since the column was added
def test_events_already_over_when_found_are_counted_apart_from_new_records(cli, home, policy, migrated):  # noqa: F811
    """90 of the 240 events stored by 22 Dec 2026 were over when found (a site's page about its 2018 edition). For records kept
    before the column was there, the date is main's; a record main doesn't have is not judged."""
    f = Frontier(connect(home), policy, home, now=lambda: NOW)
    page = "https://conf.example/all"
    f.offer(page)
    f.record(page, status=200, body=b"x", outcome="ok", useful=True)
    main_db = connect_main(home)
    events = {"past": (NOW - 400 * DAY, None), "running": (NOW - DAY, NOW + DAY), "next": (NOW + 9 * DAY, None), "undated": None, "not-in-main": None}
    for name, when in events.items():
        yields.remember(f.conn, "conf.example", page, [name], NOW)
        if name == "not-in-main":
            continue
        cur = main_db.execute("""INSERT INTO items(uid, source, kind, title, first_seen_at, last_seen_at, legal_basis)
                                 VALUES (?,'explorer','event',?,?,?,'x')""", (item_uid("explorer", name), name, NOW, NOW))
        if when:
            main_db.execute("INSERT INTO item_dates(item_id, kind, at, end_at) VALUES (?,'event_start',?,?)", (cur.lastrowid, *when))
    main_db.commit()
    main_db.close()
    f.conn.execute("ALTER TABLE explorer_records DROP COLUMN over")
    if migrated:
        yields.ensure(f.conn, home)
        yields.ensure(f.conn, home)  # a second open changes nothing
        assert [r[0] for r in f.conn.execute("SELECT id FROM explorer_records WHERE over=1")] == ["past"]
    f.conn.close()
    code, out = cli("explore", "yield", "--days", "1")
    assert code == 0
    assert out.splitlines()[0].split() == ["day", "(UTC)", "pages", "new", "over", "per", "100", "barren"]
    assert out.splitlines()[1].split()[1:] == ["1", "4", "1", "400.0", "0%"]
    assert "over:" in out


def test_events_already_over_are_told_apart_in_the_handoff_files_too(cli, home, policy):  # noqa: F811
    w = Writer(home, JsonlLog(home / "x.jsonl"), now=lambda: NOW)
    w.write([rec("Tide Conf", "https://conf.example/a"), {**rec("Tide Conf 2018", "https://conf.example/a"), "start": "2018-03-04"}])
    f = Frontier(connect(home), policy, home, now=lambda: NOW)
    read(f, "https://conf.example/a", useful=True)
    assert [r[0] for r in f.conn.execute("SELECT over FROM explorer_records ORDER BY over")] == [0, 1]
    f.conn.execute("DROP TABLE explorer_records")
    f.conn.close()
    assert cli("explore", "yield", "--days", "1")[1].splitlines()[1].split()[1:] == ["1", "1", "1", "100.0", "0%"]


def test_the_report_makes_no_database_and_refuses_no_days(cli, home):  # noqa: F811
    assert cli("explore", "yield") == (0, "the explorer has read nothing yet\n")
    assert not (home / "explorer" / "explorer.db").exists()
    assert cli("explore", "yield", "--days", "0")[0] == 2


def conference(n: int, **limits):
    """A site of ``n`` near-identical pages that all show the site's one event."""
    pages = {f"/p{i}x": html("Tide Conf", events=["Tide Conf"]) for i in range(n)}
    return {("conf.example", "*"): site(pages)}, {"trial_pages_per_day": 99, "pages_per_site_day": 99, "pages_per_shape": 99, **limits}


def test_a_site_that_repeats_one_event_hands_it_off_once_and_stops_for_no_yield(home, policy):
    routes, limits = conference(16, no_yield_pages=12)
    e, got = Env(home, policy, routes, **limits), []
    for i in range(16):
        e.fr.offer(f"https://conf.example/p{i}x")
    for _ in range(16):
        e.cycle(on_records=got.extend)
    assert [r["name"] for r in got] == ["Tide Conf"]
    s = e.ladder.site("conf.example")
    # the first page was new, the next 12 were not; their event keeps them out of the near-duplicate window, as before
    assert (s["pages_total"], s["status_reason"]) == (13, "no_yield: nothing new in 12 pages")


def test_a_record_that_could_not_be_written_is_handed_off_again_from_a_later_page(home, policy):
    routes, limits = conference(3)
    e, got, answers = Env(home, policy, routes, **limits), [], [False, None, None]
    for i in range(3):
        e.fr.offer(f"https://conf.example/p{i}x")

    def hand_off(recs):
        got.append(recs[0]["page"])
        return answers.pop(0)
    for _ in range(3):
        e.cycle(on_records=hand_off)
    assert got == ["https://conf.example/p0x", "https://conf.example/p1x"]


def test_records_handed_off_before_the_table_existed_are_known_from_the_files(home, policy):
    w = Writer(home, JsonlLog(home / "x.jsonl"), now=lambda: NOW - DAY)
    for i in range(3):
        w.write([{**rec("Tide Conf", f"https://conf.example/old{i}"), "url": "", "start": "2027-05-01"}])
    routes, limits = conference(1)
    e, got = Env(home, policy, routes, **limits), []
    assert [tuple(r) for r in e.fr.conn.execute("SELECT page, handed FROM explorer_records")] == [("https://conf.example/old0", 1)]
    e.fr.offer("https://conf.example/p0x")
    e.cycle(on_records=got.extend)
    assert got == [] and e.ladder.site("conf.example")["since_useful"] == 1
    yields.ensure(e.fr.conn, home)  # a second open changes nothing
    assert e.fr.conn.execute("SELECT COUNT(*) FROM explorer_records").fetchone()[0] == 1


def test_a_site_that_yields_goes_first_then_one_never_read_then_one_that_gave_nothing(home, policy):
    clock = Clock()
    f = Frontier(connect(home), policy, home, now=clock)
    read(f, "https://empty.example/a")
    read(f, "https://conf.example/a", useful=True)
    yields.remember(f.conn, "conf.example", "https://conf.example/a", ["k1"], NOW)
    clock.t += DAY
    for u in ("https://empty.example/b", "https://new.example/a", "https://conf.example/b"):  # the best one is added last
        clock.t += 1
        assert f.offer(u).queued
    assert [r["site"] for r in f.next_batch(10)] == ["conf.example", "new.example", "empty.example"]
    # what counts is the last pages: ten read since with nothing new, and the site goes last again
    for c in "cdefghijkl":
        read(f, f"https://conf.example/{c}")
    clock.t += DAY
    assert [r["site"] for r in f.next_batch(10)] == ["new.example", "empty.example", "conf.example"]


def test_a_url_read_for_an_order_is_not_put_behind_the_sites_never_read(home, policy):
    clock = Clock()
    f = Frontier(connect(home), policy, home, now=clock)
    read(f, "https://shop.example/a")
    clock.t += DAY
    assert f.offer("https://shop.example/b", order_id="tides").queued
    clock.t += 1
    assert f.offer("https://new.example/a").queued
    assert [r["site"] for r in f.next_batch(10)] == ["shop.example", "new.example"]


def test_the_links_to_follow_are_new_ones_of_the_site_with_known_good_shapes_first(home, policy):
    menu = [f"/menu-{'abcdefghijklmnopqrstuvwxyzabcd'[i]}{'x' * (i // 26)}" for i in range(30)]
    links = [*(f"https://other{i}.example/" for i in range(5)), *menu, "/events/2027/tide"]
    e = Env(home, policy, {("conf.example", "*"): site({"/": html("Home", links=links)})}, links_per_page=20)
    read(e.fr, "https://conf.example/events/2026/tide", useful=True)
    yields.remember(e.fr.conn, "conf.example", "https://conf.example/events/2026/tide", ["k1"], NOW)
    assert e.fr.offer("https://conf.example" + menu[0]).queued  # already waiting: it takes no place from a new link
    e.clock.t += DAY
    assert e.fr.offer("https://conf.example/").queued
    e.fr.conn.execute("UPDATE explorer_frontier SET added_at=0 WHERE url='https://conf.example/'")
    line = e.cycle(limit=1).lines[0]
    assert (line.url, line.links_offered, line.links_queued) == ("https://conf.example/", 20, 20)
    queued = [r[0] for r in e.fr.conn.execute("SELECT url FROM explorer_frontier WHERE found_from='https://conf.example/' ORDER BY rowid")]
    assert queued == ["https://conf.example/events/2027/tide", *("https://conf.example" + m for m in menu[1:20])]


@pytest.mark.parametrize("limits,events,want", [
    ({}, ["Tide Conf"], ["https://conf.example/next"]),       # a new record: one hop more, on the same site only
    ({}, [], []),                                              # nothing new: the hop limit as before
    ({"yield_hops": 0}, ["Tide Conf"], []),
    ({"max_hops": 1}, ["Tide Conf"], []),                      # a person who lowered max_hops gets no extra hop
])
def test_a_page_at_the_hop_limit_is_followed_only_when_it_brought_a_new_record(home, policy, limits, events, want):
    page = html("Conf", links=["/next", "https://other.example/x"], events=events)
    last = html("Next", links=["/further"], events=["Reef Conf"])
    e = Env(home, policy, {("conf.example", "*"): site({"/p": page, "/next": last})}, trial_pages_per_day=9, **limits)
    assert e.fr.offer("https://conf.example/p", depth=e.fr.limits.max_hops).queued
    e.cycle()
    found = "SELECT url FROM explorer_frontier WHERE found_from IS NOT NULL"
    assert [r[0] for r in e.fr.conn.execute(found)] == want
    e.cycle()  # the page one hop further also brings a new record, and is the end all the same
    assert [r[0] for r in e.fr.conn.execute(found)] == want
    log = home / "explorer" / "logs" / "explorer.jsonl"
    assert not log.exists() or "max_hops" not in log.read_text()  # links past the limit are left out, not logged as refused


def test_a_page_that_only_repeats_a_known_record_gets_no_extra_hop(home, policy):
    e = Env(home, policy, {("conf.example", "*"): site({"/p": html("Conf", links=["/next"], events=["Tide Conf"])})})
    from ninshubur.explorer.handoff import record_id
    known = {"site": "conf.example", "type": "event", "name": "Tide Conf", "start": "2027-05-01", "url": ""}
    yields.remember(e.fr.conn, "conf.example", "https://conf.example/before", [record_id(known)], NOW)
    e.fr.offer("https://conf.example/p", depth=2)
    line = e.cycle().lines[0]
    assert (line.records, line.links_offered) == (1, 0)


def test_a_site_with_only_past_editions_hands_them_off_but_stops_for_no_yield(home, policy):
    pages = {f"/p{i}x": html("Tide Conf", extra=over_ld(f"Tide Conf {1990 + i}", f"{1990 + i}-05-01")) for i in range(16)}
    e, got = Env(home, policy, {("conf.example", "*"): site(pages)}, trial_pages_per_day=99, pages_per_site_day=99,
                 pages_per_shape=99, no_yield_pages=12), []
    for i in range(16):
        e.fr.offer(f"https://conf.example/p{i}x")
    for _ in range(16):
        e.cycle(on_records=got.extend)
    s = e.ladder.site("conf.example")
    assert (s["pages_total"], s["status_reason"]) == (12, "no_yield: nothing new in 12 pages")
    assert len({r["name"] for r in got}) == len(got) == 11  # main still gets them; the page that stops a site hands nothing on


def test_a_page_with_a_past_event_and_a_job_posted_long_ago_still_counts_the_job_as_new(home, policy):
    old = over_ld("Tide Conf 2018") + over_ld("Reef engineer", "2026-08-01", "JobPosting")
    e = Env(home, policy, {("conf.example", "*"): site({"/p": html("Conf", extra=old)})})
    e.fr.offer("https://conf.example/p")
    e.cycle()
    assert sorted(r[0] for r in e.fr.conn.execute("SELECT over FROM explorer_records")) == [0, 1]
    assert e.ladder.site("conf.example")["since_useful"] == 0


def test_past_events_do_not_move_a_site_its_links_or_its_hop_limit_forward(home, policy):
    page = html("Conf", links=["/menu", "/events/2019/tide"], extra=over_ld("Tide Conf 2018"))
    e = Env(home, policy, {("conf.example", "*"): site({"/events/2018/tide": page})}, trial_pages_per_day=9)
    assert e.fr.offer("https://conf.example/events/2018/tide", depth=e.fr.limits.max_hops).queued
    e.cycle()
    found = "SELECT url FROM explorer_frontier WHERE found_from IS NOT NULL"
    assert [r[0] for r in e.fr.conn.execute(found)] == []  # no hop past the limit
    links = ["https://conf.example/menu", "https://conf.example/events/2019/tide"]
    assert e.fr.choose_links(links, "conf.example", depth=1, n=2) == links  # page order: its shape is not a good one
    e.clock.t += DAY
    for u in ("https://conf.example/b", "https://new.example/a"):
        e.clock.t += 1
        assert e.fr.offer(u).queued
    assert [r["site"] for r in e.fr.next_batch(10)] == ["new.example", "conf.example"]  # read before, and brought nothing new


@pytest.mark.parametrize("before", [False, True])  # True: a table made before it had an index on the site
def test_choosing_links_reads_the_records_of_the_page_s_own_site_only(home, policy, before):
    f = Frontier(connect(home), policy, home, now=Clock(NOW))
    for u in ("https://conf.example/talks/1", "https://reef.example/menu/1"):
        read(f, u, useful=True)
        yields.remember(f.conn, u.split("/")[2], u, [u], NOW)
    if before:
        f.conn.execute("DROP INDEX explorer_records_site")
        f = Frontier(f.conn, policy, home, now=Clock(NOW))
    asked: list[str] = []
    f.conn.set_trace_callback(asked.append)
    links = [f"https://conf.example/{x}" for x in ("menu/2", "talks/2")]
    assert f.choose_links(links, "conf.example", depth=1, n=2) == links[::-1]  # the other site's /menu/ page says nothing here
    f.conn.set_trace_callback(None)
    [sql] = [s for s in asked if "DISTINCT f.shape" in s]
    plan = [r["detail"] for r in f.conn.execute(f"EXPLAIN QUERY PLAN {sql}")]
    assert not [step for step in plan if step.startswith("SCAN")], plan
