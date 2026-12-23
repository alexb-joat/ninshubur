# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Orders in the explorer's run: reach asks a running order's search terms with its id, the cycle reads only running orders' rows inside
their pages a day, records go out through ``Writer.order_record``, and a met stop rule sets the order done (explorer/reach/orders.py)."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import os

import yaml

from ninshubur import orders
from ninshubur.explorer import store
from ninshubur.explorer.cycle import OrderRead, run_cycle
from ninshubur.explorer.handoff import Writer
from ninshubur.explorer.reach import orders as reach_orders
from ninshubur.explorer.reach import search
from ninshubur.explorer.reach.run import reach
from tests.conftest import NOW, Seen, needs_linux
from tests.test_explorer_cycle_orders import HOW, Asked, mixed
from tests.test_explorer_ladder import Env, site
from tests.test_explorer_reach import ctx
from tests.test_explorer_reach_search import HN_BODY, NO_ROBOTS, PROFILES

ORDER = {"id": "tides", "title": "Tide tables", "question": "Which tide tables are on the shelves?", "state": "running",
         "fields": {"name": {"type": "str", "required": True}, "page": {"type": "url", "required": True}, "publisher": {"type": "str"}},
         "where": {"sites": ["shelf.example"], "search": ["tide tables", "bad;term"]},
         "how": {"structured": {"types": ["Dataset"], "map": {"name": "name", "page": "url", "publisher": "publisher.name"}}},
         "much": {"pages_per_day": 5, "budget_share": 0.1, "stop": {"records": 2}}}


def make(**over) -> orders.Order:
    d = {**ORDER, **over}
    return orders.parse(yaml.safe_dump(d, sort_keys=False))


def write_order(home, order: orders.Order) -> None:
    p = home / "orders" / f"{order.id}.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(orders.render(order))
    os.utime(p, (NOW - 100, NOW - 100))   # a file written by hand has no audit line: its running time is the file's


def shelf(home, policy, hosts=("shelf.example",)) -> Env:
    return Env(home, policy, {(h, "*"): site({"/": mixed(), "/next": mixed()}) for h in hosts})


def cycle(e: Env, **kw):
    got: list = []
    rep = asyncio.run(run_cycle(e.gate, Asked(), 10, on_records=got.extend, **kw))
    return rep, got


# -- the cycle ---------------------------------------------------------------------------------------------------
def test_the_rows_of_an_order_that_is_not_running_are_skipped_and_stay_queued(home, policy):
    e = shelf(home, policy)
    e.fr.offer("https://shelf.example/", order_id="tides")
    rep, got = cycle(e, orders={}, only_listed_orders=True)
    assert rep.lines == [] and got == []
    assert e.fr.conn.execute("SELECT status FROM explorer_frontier").fetchone()[0] == "queued"
    rep, got = cycle(e, orders={"tides": OrderRead(HOW)}, only_listed_orders=True)
    assert len(rep.lines) == 1 and got and got[0]["order"] == "tides"          # running again: read


def test_a_paused_order_s_row_does_not_hold_up_the_other_urls_of_its_site(home, policy):
    e = shelf(home, policy)
    e.fr.offer("https://shelf.example/", order_id="tides")                    # older, so it would be the site's one URL of the batch
    e.fr.offer("https://shelf.example/next")
    rep, _ = cycle(e, orders={}, only_listed_orders=True)
    assert [x.url for x in rep.lines] == ["https://shelf.example/next"]
    assert e.fr.conn.execute("SELECT status FROM explorer_frontier WHERE order_id='tides'").fetchone()[0] == "queued"


def test_without_the_flag_every_row_is_read_as_it_always_was(home, policy):
    e = shelf(home, policy)
    e.fr.offer("https://shelf.example/", order_id="tides")
    rep, got = cycle(e)
    assert len(rep.lines) == 1 and got and "order" not in got[0]              # an event record: the order id on a row alone changes nothing


def test_an_order_reads_no_more_pages_in_a_day_than_its_pages_left(home, policy):
    e = shelf(home, policy, hosts=("a.example", "b.example", "c.example"))
    for h in ("a", "b", "c"):
        e.fr.offer(f"https://{h}.example/", order_id="tides")
    rep, _ = cycle(e, orders={"tides": OrderRead(HOW)}, only_listed_orders=True, order_pages_left={"tides": 0})
    assert rep.lines == []
    rep, _ = cycle(e, orders={"tides": OrderRead(HOW)}, only_listed_orders=True, order_pages_left={"tides": 2})
    assert len(rep.lines) == 2
    assert e.fr.conn.execute("SELECT COUNT(*) FROM explorer_frontier WHERE fetched_at IS NOT NULL").fetchone()[0] == 2


def test_explore_step_fetches_no_order_s_url_running_or_not(home, policy):
    # step hands nothing off and counts no order's pages, so an order's URL read there (even a paused one's) was a page spent
    # outside the order's quota and state (G42): step leaves every order's URL queued for explore run.
    e = shelf(home, policy, hosts=("a.example", "b.example"))
    e.fr.offer("https://a.example/", order_id="tides")
    e.fr.offer("https://b.example/")
    outs = asyncio.run(e.gate.step(10))
    assert [o.url for o in outs] == ["https://b.example/"]
    assert e.fr.conn.execute("SELECT status FROM explorer_frontier WHERE order_id='tides'").fetchone()[0] == "queued"


def test_the_batch_a_cycle_reads_leaves_out_orders_not_running_and_counts_down_pages_left(home, policy):
    from ninshubur.explorer.cycle import order_batch
    e = shelf(home, policy, hosts=("a.example", "b.example", "c.example", "d.example"))
    for h in ("a", "b", "c"):
        e.fr.offer(f"https://{h}.example/", order_id="tides")
    e.fr.offer("https://d.example/", order_id="paused-one")
    left = {"tides": 2}
    got = [r["url"] for r in order_batch(e.fr, 10, {"tides": OrderRead(HOW)}, left)]
    assert got == ["https://a.example/", "https://b.example/"] and left == {"tides": 0}


@needs_linux
def test_explore_run_dry_run_plans_with_the_running_orders_and_their_pages_left(home, capsys, monkeypatch):
    from ninshubur.__main__ import main
    from tests.conftest import write_config, write_profiles
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    write_config(home, admit=False)
    write_profiles(home)
    write_order(home, make())
    write_order(home, make(id="paused-one", state="paused"))
    seen: dict = {}

    def fake(fr, limit, orders, left):
        seen.update(orders=list(orders), left=dict(left))
        return iter(())
    monkeypatch.setattr("ninshubur.explorer.cycle.order_batch", fake)
    monkeypatch.setattr("ninshubur.explorer.sandbox.Sandbox.unavailable", lambda self: None)
    assert main(["explore", "run", "--dry-run"]) == 0
    assert "0 pages planned" in capsys.readouterr().out
    assert seen == {"orders": ["tides"], "left": {"tides": 5}}


def test_pages_left_is_the_quota_less_the_urls_asked_for_today(home, policy):
    conn = store.connect(home)
    e = shelf(home, policy)
    o = make()
    assert reach_orders.pages_left(e.fr.conn, o, NOW) == 5
    for i in range(3):
        e.fr.offer(f"https://shelf.example/p{i}", order_id="tides")
    e.fr.conn.execute("UPDATE explorer_frontier SET status='failed', fetched_at=?", (NOW - 100,))
    assert reach_orders.pages_left(e.fr.conn, o, NOW) == 2                    # a failed request used a page too
    assert reach_orders.pages_left(e.fr.conn, o, NOW + 86400) == 5            # tomorrow
    conn.close()


# -- hand-off ----------------------------------------------------------------------------------------------------
@needs_linux
def test_records_of_an_order_go_out_through_order_record_and_the_others_through_write(home, policy):
    e = shelf(home, policy)
    o = make()
    live = reach_orders.Running({o.id: o}, {o.id: OrderRead.of(o)}, {o.id: 5})
    e.fr.offer("https://shelf.example/", order_id="tides")
    writer = Writer(home, e.fr.log, now=lambda: NOW)
    asyncio.run(run_cycle(e.gate, Asked(), 10, on_records=live.on_records(writer), orders=live.reads, only_listed_orders=True,
                          order_pages_left=live.left))
    assert writer.written == 1 and writer.refused == 0
    [f] = list((home / "explorer" / "out").glob("*.jsonl"))
    [line] = [json.loads(x) for x in f.read_text().splitlines()]
    assert line["v"] == 2 and line["order"] == "tides" and line["fields"] == {"name": "Tide tables", "page": "https://shelf.example/d/tides",
                                                                              "publisher": "Harbour Office"}
    # a plain record still goes out as a version 1 line
    live.on_records(writer)([{"type": "event", "name": "Day", "url": "", "start": "2027-01-01", "end": "", "place": "", "org": "",
                              "site": "shelf.example", "page": "https://shelf.example/", "stage": "trial", "taint": []}])
    assert writer.written == 2
    live.on_records(writer)([{"order": "gone-order", "fields": {"name": "x"}, "site": "s", "page": "p", "stage": "trial", "taint": []}])
    assert writer.reasons == {"unknown_or_not_running_order": 1} and writer.refused == 1


# -- the stop rule -----------------------------------------------------------------------------------------------
def test_a_met_stop_rule_sets_the_order_done_and_the_next_cycle_leaves_it_out(home):
    o = make()
    write_order(home, o)
    assert [x.id for x in orders.running_unmet(home, NOW)] == ["tides"]
    out = home / "explorer" / "out"
    out.mkdir(parents=True)
    (out / "2026-10-12.jsonl").write_text("".join(json.dumps({"v": 2, "order": "tides", "found_at": NOW + i}) + "\n" for i in (1, 2)))
    log = type("Log", (), {"events": [], "write": lambda self, r: self.events.append(r)})()
    said = reach_orders.settle(home, NOW + 60, log)
    assert said == ["order tides reached its stop rule (records: 2 of 2)"]
    assert log.events == [{"event": "order_done", "order": "tides", "why": "records: 2 of 2", "written": True}]
    assert orders.load(home, "tides").state == "done"
    assert orders.running_unmet(home, NOW + 60) == [] and reach_orders.settle(home, NOW + 60, log) == []


def test_a_record_handed_off_again_counts_once_toward_the_stop_rule(home):
    from ninshubur import webstate
    o = make()
    write_order(home, o)
    out = home / "explorer" / "out"
    out.mkdir(parents=True)

    def hand_off(day: int, *ids: str) -> None:
        (out / f"2026-10-{day}.jsonl").write_text("".join(
            json.dumps({"v": 2, "id": i, "order": "tides", "found_at": NOW + 60 * day}) + "\n" for i in ids))
    hand_off(12, "aa", "aa", "aa")                                             # on three pages of the site
    hand_off(13, "aa")                                                        # and read again the next day
    assert orders.stop_met(o, home, NOW + 3600) is None and [x.id for x in orders.running_unmet(home, NOW + 3600)] == ["tides"]
    assert webstate._order_progress(o, home, NOW + 3600) == {"since": NOW - 100, "records": 1, "records_of": 2}
    hand_off(14, "aa", "bb")
    assert orders.stop_met(o, home, NOW + 3600) == "records: 2 of 2"
    assert webstate._order_progress(o, home, NOW + 3600)["records"] == 2
    row = webstate._order_row(o, home, NOW + 3600)                             # the Orders list's "Records, total · today" says the same
    assert (row["records"], row["records_today"]) == (2, 2)


def test_an_order_stays_running_until_main_has_read_its_records_and_reads_no_page_meanwhile(home):
    # main takes no record of an order that is done (G57): "done" written before its tick lost the records that met the rule
    from ninshubur.db import connect
    from ninshubur.explorer.handoff import INBOX_SCHEMA
    write_order(home, make())
    conn = connect(home)
    out = home / "explorer" / "out"
    out.mkdir(parents=True)
    mine = "".join(json.dumps({"v": 2, "order": "tides", "found_at": NOW + i}) + "\n" for i in (1, 2))
    (out / "2026-10-12.jsonl").write_text(mine + json.dumps({"v": 2, "order": "other-order", "found_at": NOW}) + "\n" + '{"v": 2, "order": "tid')
    log = type("Log", (), {"events": [], "write": lambda self, r: self.events.append(r)})()
    assert reach_orders.settle(home, NOW + 60, log) == [] and orders.load(home, "tides").state == "running"   # main has read no file yet
    assert orders.running_unmet(home, NOW + 60) == []
    with conn:
        conn.execute(INBOX_SCHEMA)
        conn.execute("INSERT INTO explorer_inbox(file, offset) VALUES ('2026-10-12.jsonl', ?)", (len(mine) // 2,))
    assert reach_orders.settle(home, NOW + 60, log) == []                                                    # one of the two is still unread
    with conn:
        conn.execute("UPDATE explorer_inbox SET offset=?", (len(mine),))
    assert len(reach_orders.settle(home, NOW + 60, log)) == 1 and orders.load(home, "tides").state == "done"  # another order's line and a torn tail
    conn.close()


def test_when_the_file_cannot_be_written_the_order_is_still_left_out_and_the_log_says_so(home, monkeypatch):
    write_order(home, make())
    out = home / "explorer" / "out"
    out.mkdir(parents=True)
    (out / "2026-10-12.jsonl").write_text("".join(json.dumps({"v": 2, "order": "tides", "found_at": NOW + i}) + "\n" for i in (1, 2)))

    def read_only(*a, **k):
        raise PermissionError(30, "Read-only file system")
    monkeypatch.setattr(orders, "apply", read_only)
    log = type("Log", (), {"events": [], "write": lambda self, r: self.events.append(r)})()
    said = reach_orders.settle(home, NOW + 60, log)
    assert said == ["order tides reached its stop rule (records: 2 of 2); the file is set done by the next `ninshubur order` command"]
    assert log.events[0]["written"] is False
    assert orders.load(home, "tides").state == "running"                       # the file is untouched ...
    assert orders.running_unmet(home, NOW + 60) == []                         # ... and no cycle reads pages for it


def test_running_gives_the_cycle_the_how_block_the_links_and_the_pages_left(home, policy):
    write_order(home, make())
    write_order(home, make(id="paused-one", state="paused"))
    e = shelf(home, policy)
    live = reach_orders.running(home, e.fr.conn, NOW)
    assert list(live.by_id) == ["tides"] and live.left == {"tides": 5}
    assert live.reads["tides"].how == make().how and live.reads["tides"].links == frozenset({"page"})


# -- reach -------------------------------------------------------------------------------------------------------
def test_a_running_order_s_search_terms_are_asked_with_its_id_inside_the_same_cap():
    all_ = search.plan_queries(PROFILES, "hn", cap=10, order_terms_by_id=[("tides", ["tide tables", "bad;term", "Tide Tables"])])
    mine = [q for q in all_ if q.order_id]
    assert [(q.term, q.profile, q.order_id) for q in mine] == [("tide tables", "order:tides", "tides")]   # one request for the two spellings
    assert len(search.plan_queries(PROFILES, "hn", cap=2, order_terms_by_id=[("tides", ["tide tables"])])) == 2   # the cap is for all together


def test_a_term_a_profile_already_asks_is_one_request_credited_to_the_profile():
    got = search.plan_queries(PROFILES, "hn", cap=10, order_terms_by_id=[("o-one", ["AI"])])
    assert [q for q in got if q.order_id] == []


def test_candidates_from_an_order_s_term_carry_its_id(home):
    seen = Seen()
    c = dataclasses.replace(ctx(home, routes={("hn.algolia.com", "/robots.txt"): NO_ROBOTS, ("hn.algolia.com", "/api/v1/search"): {"body": HN_BODY}},
                                profiles={}, seen=seen, max_queries=4), orders=(make(),))
    reach(c, only="hn")
    conn = store.connect(home)
    rows = {r["profile"]: r["order_id"] for r in conn.execute("SELECT profile, order_id FROM explorer_candidates")}
    assert rows == {"order:tides": "tides"}
    assert any("tide%20tables" in str(r[0]) for r in conn.execute("SELECT query FROM explorer_candidates"))


def test_dry_run_plans_the_order_s_terms_and_sends_nothing(home):
    seen = Seen()
    c = dataclasses.replace(ctx(home, dry_run=True, routes={}, profiles={}, seen=seen, max_queries=4), orders=(make(),))
    rep = reach(c, only="hn")
    assert len(rep.planned) == 1 and "tide%20tables" in rep.planned[0][1] and "[order:tides]" in rep.planned[0][1]
    assert seen.calls == [] and not (home / "explorer").exists()


# -- `explore run` -----------------------------------------------------------------------------------------------
@needs_linux
def test_explore_run_gives_the_cycle_the_running_orders_and_their_pages_left(home, capsys, monkeypatch):
    from ninshubur.__main__ import main
    from ninshubur.explorer import cycle
    from tests.conftest import write_config, write_profiles
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    write_config(home, admit=False)
    write_profiles(home)
    write_order(home, make())
    write_order(home, make(id="paused-one", state="paused"))
    seen: dict = {}

    async def fake(gate, sandbox, limit, **kw):
        seen.update(kw)
        return cycle.CycleReport()
    monkeypatch.setattr("ninshubur.explorer.cycle.run_cycle", fake)
    monkeypatch.setattr("ninshubur.explorer.sandbox.Sandbox.unavailable", lambda self: None)
    assert main(["explore", "run"]) == 0
    capsys.readouterr()
    assert list(seen["orders"]) == ["tides"] and seen["only_listed_orders"] is True and seen["order_pages_left"] == {"tides": 5}
