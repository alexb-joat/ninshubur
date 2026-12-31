# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``much.look_again``: a page that gave records for a running order is read again after that time, after the new pages and inside
every limit; the new reading replaces the old row, and a reading that brings nothing takes nothing away. The site is a mock
transport and the clock is the test's."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import yaml

from ninshubur import orders
from ninshubur.config import load_config
from ninshubur.db import connect
from ninshubur.explorer import store
from ninshubur.explorer.cycle import run_cycle
from ninshubur.explorer.handoff import Inbox, Writer, check_line
from ninshubur.explorer.reach import orders as reach_orders
from ninshubur.explorer.sandbox import SandboxError
from tests.conftest import NOW, needs_linux
from tests.test_explorer_cycle_orders import Asked
from tests.test_explorer_ladder import HTML, Env
from tests.test_order_run import ORDER, write_order

DAY = 86400


def make(look: str = "7d", *, state: str = "running", oid: str = "tides", ppd: int = 24, **over) -> orders.Order:
    much = {"pages_per_day": ppd, "budget_share": 0.1, "look_again": look}
    return orders.parse(yaml.safe_dump({**ORDER, "id": oid, "state": state, "much": much, **over}, sort_keys=False))


def shelf_page(records: dict[str, str | None], links: tuple[str, ...] = ()) -> str:
    """A page with one Dataset a name (its publisher the value), and links."""
    ld = json.dumps({"@context": "https://schema.org", "@graph": [
        {"@type": "Dataset", "name": n, "url": f"/d/{n}", **({"publisher": {"@type": "Organization", "name": p}} if p else {})}
        for n, p in records.items()]})
    data = f"<script type='application/ld+json'>{ld}</script>" if records else ""
    return f"<html><head><title>Shelf</title>{data}</head><body>{''.join(f'<a href={x!r}>x</a>' for x in links)}</body></html>"


class Shop:
    """One explorer and one main on a data folder, with a site whose pages the test changes: ``pages`` maps a path to its body, or to
    a status. Every page has an ETag of its body, and a matching If-None-Match gets a 304."""

    def __init__(self, home, policy, pages: dict, order: orders.Order | None = None, hosts=("shelf.example",), **limits):
        self.home, self.pages = home, pages
        self.asked: list[tuple[str, bool]] = []   # (path, whether the request was conditional)
        self.e = Env(home, policy, {(h, "*"): self.answer for h in hosts}, **limits)
        self.main, self.cfg = connect(home), load_config(home, policy=policy)
        self.inbox = Inbox(self.main, policy, home, now=self.e.clock.now)
        self.sandbox = Asked()
        if order is not None:
            write_order(home, order)

    def answer(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = self.pages.get(path, 404)
        if path in self.pages:
            self.asked.append((path, "if-none-match" in request.headers))
        if body == "slow":
            raise httpx.ReadTimeout("slow", request=request)
        if isinstance(body, str) and body.startswith("->"):
            return httpx.Response(301, headers={"Location": body[2:]})
        if isinstance(body, int):
            return httpx.Response(body, text="no")
        tag = f'"{abs(hash(body))}"'
        if request.headers.get("if-none-match") == tag:
            return httpx.Response(304, headers={"ETag": tag})
        return httpx.Response(200, headers={**HTML, "ETag": tag}, content=body.encode())

    def offer(self, *paths: str, order: str = "tides") -> None:
        for p in paths:
            assert self.e.fr.offer(f"https://shelf.example{p}", order_id=order).queued

    def run(self, after: float = 3600, limit: int = 20):
        """An explorer run and main's next tick, ``after`` seconds later; returns the paths asked for."""
        self.e.clock.t += after
        self.asked.clear()
        now, conn = self.e.clock.now(), self.e.fr.conn
        live = reach_orders.running(self.home, conn, now)
        w = Writer(self.home, self.e.fr.log, now=self.e.clock.now)
        self.rep = asyncio.run(run_cycle(self.e.gate, self.sandbox, limit, on_records=live.on_records(w),
                                         orders=live.reads, only_listed_orders=True, order_pages_left=live.left))
        self.read = self.inbox.read(self.cfg)
        return [p for p, _ in self.asked]

    def rows(self) -> list[dict]:
        """What main holds: the fields of each row."""
        return [json.loads(r["attrs"])["fields"] for r in self.main.execute("SELECT attrs FROM items ORDER BY id")]

    def items(self) -> dict[str, dict]:
        out = {}
        for r in self.main.execute("SELECT * FROM items ORDER BY id"):
            f = json.loads(r["attrs"])["fields"]
            assert f["name"] not in out, "one record, one row"
            out[f["name"]] = {"publisher": f.get("publisher"), "last_seen_at": r["last_seen_at"], "id": r["id"]}
        return out

    def row(self, path: str) -> dict:
        return dict(self.e.fr.conn.execute("SELECT * FROM explorer_frontier WHERE url=?", (f"https://shelf.example{path}",)).fetchone())


@pytest.fixture
def shop(home, policy):
    made = []

    def build(pages, order=None, **kw):
        made.append(Shop(home, policy, pages, order if order is not None else make(), **kw))
        return made[-1]
    yield build
    for s in made:
        s.main.close()


# -- when ------------------------------------------------------------------------------------------------------------
@needs_linux
def test_a_page_is_due_on_day_7_and_not_on_day_6(shop):
    s = shop({"/list": shelf_page({"north": "Harbour Office"})})
    s.offer("/list")
    assert s.run() == ["/list"]
    assert s.run(6 * DAY) == [] and s.run(DAY - 60) == []
    s.pages["/list"] = shelf_page({"north": "Tide Board", "south": "Tide Board"})
    assert s.run(60) == ["/list"]
    got = s.items()
    assert {n: r["publisher"] for n, r in got.items()} == {"north": "Tide Board", "south": "Tide Board"}
    changed = s.main.execute("SELECT field FROM item_changes WHERE item_id=?", (got["north"]["id"],)).fetchall()
    assert [r[0] for r in changed] == ["fields"]                       # the change is on record
    assert s.run(6 * DAY) == [] and s.run(DAY) == ["/list"]            # and again a week after the second read


@needs_linux
def test_a_page_that_gave_no_record_is_not_read_again(shop):
    s = shop({"/list": shelf_page({"north": None}), "/about": shelf_page({})})
    s.offer("/list", "/about")
    assert sorted(s.run() + s.run()) == ["/about", "/list"]
    assert s.run(30 * DAY) == ["/list"] and s.run() == []


@needs_linux
@pytest.mark.parametrize("state", ["paused", "done", "draft"])
def test_an_order_that_is_not_running_reads_nothing_again(shop, home, state):
    s = shop({"/list": shelf_page({"north": None})})
    s.offer("/list")
    assert s.run() == ["/list"]
    write_order(home, make(state=state))
    assert s.run(30 * DAY) == []


@needs_linux
def test_an_order_whose_stop_rule_is_met_reads_nothing_again(shop, home):
    s = shop({"/list": shelf_page({"north": None})})
    s.offer("/list")
    assert s.run() == ["/list"]
    o = make()
    write_order(home, orders.parse(yaml.safe_dump({**o.to_data(), "much": {**o.to_data()["much"], "stop": {"records": 1}}})))
    s.e.clock.t = NOW + 3600
    assert s.run(8 * DAY) == []


@needs_linux
def test_the_stop_file_and_a_stopped_site_hold_a_page_that_is_due(shop):
    s = shop({"/list": shelf_page({"north": None})})
    s.offer("/list")
    s.run()
    s.e.gate.stop_path.write_text("")
    assert s.run(8 * DAY) == []
    s.e.gate.stop_path.unlink()
    s.e.fr.stop_site("shelf.example", "test")
    assert s.run() == []


@needs_linux
def test_robots_txt_is_asked_again_and_applies_to_a_second_read(shop):
    s = shop({"/list": shelf_page({"north": None}), "/robots.txt": 404})
    s.offer("/list")
    assert s.run() == ["/robots.txt", "/list"]
    s.pages["/robots.txt"] = "User-agent: *\nDisallow: /list\n"
    assert s.run(8 * DAY) == ["/robots.txt"] and len(s.rows()) == 1
    assert s.row("/list")["misses"] == 1


# -- the new reading replaces the row --------------------------------------------------------------------------------
def priced(**over) -> orders.Order:
    """An order that needs a price: the price is part of the record's id, so a new price is a new id."""
    fields = {"name": {"type": "str", "required": True}, "price": {"type": "int", "required": True}}
    how = {"structured": {"types": ["Dataset"], "map": {"name": "name", "price": "publisher.name"}}}
    return make(**{"fields": fields, "how": how, **over})


@needs_linux
@pytest.mark.parametrize("order", [priced(), priced(oid="tides", fields={"name": {"type": "str"}, "price": {"type": "int"}})],
                         ids=["price required", "nothing required"])
def test_a_new_price_gives_one_row_with_the_new_price(shop, home, order):
    s = shop({"/list": shelf_page({"oar": "10", "sail": "20"})}, order)
    s.offer("/list")
    s.run()
    first = s.main.execute("SELECT id, first_seen_at FROM items ORDER BY id LIMIT 1").fetchone()
    for price in ("12", "14", "10"):   # also back to a price it had
        s.pages["/list"] = shelf_page({"oar": price, "sail": "20"})
        s.run(7 * DAY)
        assert s.rows() == [{"name": "oar", "price": int(price)}, {"name": "sail", "price": 20}]
    assert tuple(s.main.execute("SELECT id, first_seen_at FROM items ORDER BY id LIMIT 1").fetchone()) == tuple(first)
    o = orders.load_all(home)[0][0]
    assert orders.different(orders.record_lines(home, "tides"), o) == 2
    from ninshubur.webstate import order_trace
    assert [t["result"] for t in order_trace(home, "tides", s.e.clock.now())["steps"]] == ["2 records"]


@needs_linux
def test_two_things_of_one_name_are_never_merged_into_the_wrong_one(shop):
    s = shop({}, priced())
    s.pages["/list"] = shelf_page({"cup": "3"}).replace("</body>", shelf_page({"cup": "9"}).split("<head>")[1].split("</head>")[0] + "</body>")
    s.offer("/list")
    s.run()
    assert sorted(r["price"] for r in s.rows()) == [3, 9]
    s.pages["/list"] = s.pages["/list"].replace('"3"', '"4"')
    s.run(7 * DAY)
    assert sorted(r["price"] for r in s.rows()) == [3, 4, 9]   # which cup changed can't be told: nothing is overwritten


@needs_linux
def test_a_record_the_page_no_longer_has_stays(shop):
    s = shop({"/list": shelf_page({"north": "A", "south": "A"})})
    s.offer("/list")
    s.run()
    s.pages["/list"] = shelf_page({"north": "B", "east": "B"})
    s.run(7 * DAY)
    assert [(r["name"], r["publisher"]) for r in s.rows()] == [("north", "B"), ("south", "A"), ("east", "B")]


@pytest.mark.parametrize(("was", "now", "same"), [
    ({"name": "Tide Board"}, {"name": "TIDE  BOARD."}, True),
    ({"name": "oar", "url": "https://a.example/o?sid=100"}, {"name": "oar", "url": "https://a.example/o?sid=101"}, True),
    ({"name": "C"}, {"name": "C++"}, False),
    ({"name": "oar", "url": "https://a.example/o?id=1"}, {"name": "oar", "url": "https://a.example/o?id=2"}, False),
], ids=["spelling", "session id", "signs", "another link"])
def test_one_thing_is_what_is_said_and_not_how_it_is_spelled(was, now, same):
    order = make(fields={"name": {"type": "str", "required": True}, "url": {"type": "url"}},
                 how={"structured": {"types": ["Dataset"], "map": {"name": "name", "url": "url"}}})
    assert (orders.thing(order, was) == orders.thing(order, now)) is same


# -- a reading that brings nothing -----------------------------------------------------------------------------------
@needs_linux
@pytest.mark.parametrize("now_says", [404, 410, 403, shelf_page({}), ""], ids=["404", "410", "403", "no records", "empty"])
def test_a_failed_or_empty_reading_wipes_nothing_and_three_end_the_re_reading(shop, now_says):
    s = shop({"/list": shelf_page({"north": "A"})})
    s.offer("/list")
    s.run()
    held = s.items()
    s.pages["/list"] = now_says
    for miss in (1, 2, 3):
        assert s.run(6 * DAY) == [] and s.run(DAY) == ["/list"]
        assert s.items() == held and s.row("/list")["misses"] == miss and s.row("/list")["status"] == "fetched"
    assert s.run(7 * DAY) == [] and s.run(70 * DAY) == []


@needs_linux
@pytest.mark.parametrize("says", [500, 503, 429, "slow"])
def test_a_site_that_is_down_is_asked_less_often_and_read_again_when_it_is_back(shop, says):
    s = shop({"/list": shelf_page({"north": "A"})}, make("1d"))
    s.offer("/list")
    s.run()
    held = s.items()
    s.pages["/list"] = says
    days = [d for d in range(1, 31) if "/list" in s.run(DAY)]
    assert days[:3] == [1, 2, 4] and len(days) <= 8 and s.items() == held and s.row("/list")["misses"] == 0
    s.pages["/list"] = shelf_page({"north": "B"})
    assert any("/list" in s.run(DAY) for _ in range(7))
    assert s.items()["north"]["publisher"] == "B" and s.row("/list")["outcome"] == "ok"


@needs_linux
def test_a_failed_read_waits_for_a_later_day_also_with_an_hourly_look_again(shop):
    s = shop({"/list": shelf_page({"north": "A"})}, make("1h"))
    s.offer("/list")
    s.run()
    s.pages["/list"] = 503
    assert s.run() == ["/list"] and [s.run() for _ in range(3)] == [[], [], []]


@needs_linux
def test_a_reading_with_records_starts_the_count_of_misses_again(shop):
    s = shop({"/list": shelf_page({"north": "A"})})
    s.offer("/list")
    s.run()
    for says in (404, 404, shelf_page({"north": "B"}), 404, 404, 404):
        s.pages["/list"] = says
        assert s.run(7 * DAY) == ["/list"]
    assert s.run(7 * DAY) == []


@needs_linux
def test_a_page_sent_to_the_front_page_is_a_miss_and_ends_after_three(shop):
    s = shop({"/d/oar": shelf_page({"oar": "A"}), "/": shelf_page({"welcome": "Z"})})
    s.offer("/d/oar")
    s.run()
    held = s.items()
    s.pages["/d/oar"] = "->/"
    for miss in (1, 2, 3):
        assert "/d/oar" in s.run(7 * DAY)
        assert s.items() == held and s.row("/d/oar")["misses"] == miss
    assert s.run(7 * DAY) == []


@needs_linux
def test_failed_reads_keep_to_the_sites_pages_a_day(shop):
    pages = {f"/{a}{b}": shelf_page({f"n{a}{b}": "A"}) for a in "abcde" for b in "uvwxyz"}
    s = shop(pages, make("1h", ppd=200))
    s.offer(*pages)
    per_day: dict[int, int] = {}
    for hour in range(24 * 8):
        if hour == 72:
            s.pages.update({p: 503 if i % 2 else "slow" for i, p in enumerate(pages) if i % 3})
        n = len([p for p in s.run() if p in pages])
        day = int(s.e.clock.now() // DAY)
        per_day[day] = per_day.get(day, 0) + n
    assert max(per_day.values()) <= s.e.fr.limits.pages_per_site_day, per_day


@needs_linux
def test_a_bug_on_a_second_read_waits_for_the_next_time_and_not_for_the_next_hour(shop):
    s = shop({"/list": shelf_page({"north": "A"})})
    s.offer("/list")
    s.run()
    s.pages["/list"] = shelf_page({"north": "B"})

    class Broken:
        def parse(self, *a, **kw):
            raise RuntimeError("bug")
    good, s.sandbox = s.sandbox, Broken()
    assert s.run(7 * DAY) == ["/list"] and s.run() == []
    s.sandbox = good
    assert s.run(7 * DAY) == ["/list"] and s.items()["north"]["publisher"] == "B"


# -- unchanged pages -------------------------------------------------------------------------------------------------
@needs_linux
def test_an_unchanged_page_is_asked_for_conditionally_and_only_the_date_of_the_read_moves(shop):
    s = shop({"/list": shelf_page({"north": "A"})})
    s.offer("/list")
    s.run()
    first, read = s.items()["north"], s.row("/list")["fetched_at"]
    s.run(7 * DAY)
    assert s.asked == [("/list", True)] and [x.code for x in s.rep.lines] == ["unchanged"] and len(s.sandbox.hows) == 1
    row = s.row("/list")
    assert s.items()["north"] == first and row["fetched_at"] > read and (row["status"], row["outcome"], row["misses"]) == ("fetched", "ok", 0)
    s.run(7 * DAY)
    assert s.asked == [("/list", True)]


@needs_linux
def test_an_edited_order_reads_an_unchanged_page_in_full(shop, home):
    s = shop({"/list": shelf_page({"north": "A"})})
    s.offer("/list")
    s.run()
    d = make().to_data()
    d["fields"]["day"] = {"type": "date"}
    write_order(home, orders.parse(yaml.safe_dump(d, sort_keys=False)))
    s.run(7 * DAY)
    assert s.asked == [("/list", False)] and [x.code for x in s.rep.lines] == ["ok"]


@needs_linux
def test_a_change_that_was_fetched_but_never_handed_off_is_not_lost_to_a_304(shop):
    s = shop({"/list": shelf_page({"north": "A"})})
    s.offer("/list")
    s.run()
    s.pages["/list"] = shelf_page({"north": "B"})

    class Down:
        def parse(self, *a, **kw):
            raise SandboxError("sandbox_unavailable", "test")
    good, s.sandbox = s.sandbox, Down()
    assert s.run(7 * DAY) == ["/list"] and s.items()["north"]["publisher"] == "A"
    s.sandbox = good
    s.run()
    assert s.asked == [("/list", False)] and s.items()["north"]["publisher"] == "B"


# -- the limits ------------------------------------------------------------------------------------------------------
@needs_linux
def test_new_pages_come_before_second_reads(shop):
    s = shop({p: shelf_page({p[-1]: "A"}) for p in ("/old/a", "/new/x", "/new/y")})
    s.offer("/old/a")
    assert s.run() == ["/old/a"]
    s.offer("/new/x", "/new/y")
    s.e.clock.t += 7 * DAY
    assert [s.run() for _ in range(4)] == [["/new/x"], ["/new/y"], ["/old/a"], []]


@needs_linux
def test_second_reads_are_pages_of_the_order_s_day(shop):
    s = shop({f"/p/{i}": shelf_page({f"n{i}": "A"}) for i in "abc"}, make(ppd=2))
    s.offer("/p/a", "/p/b")
    assert s.run() == ["/p/a"] and s.run() == ["/p/b"] and s.run() == []
    s.offer("/p/c")
    s.e.clock.t = NOW - NOW % DAY + 8 * DAY
    assert [s.run() for _ in range(3)] == [["/p/c"], ["/p/a"], []]


@needs_linux
def test_a_page_read_several_times_in_a_day_counts_each_time(shop, home):
    s = shop({"/list": shelf_page({"north": "A"})}, make("1h", ppd=3))
    s.offer("/list")
    s.e.clock.t = NOW - NOW % DAY + DAY
    assert [s.run() for _ in range(5)] == [["/list"], ["/list"], ["/list"], [], []]
    from ninshubur.forecast import usage
    assert usage(make("1h", ppd=3), home, s.e.clock.now()).pages_today == 3
    s.e.clock.t = NOW - NOW % DAY + 2 * DAY
    assert s.run() == ["/list"]


@needs_linux
def test_second_reads_keep_the_site_s_pages_a_day_and_never_admit_it(shop):
    s = shop({f"/p/{i}": shelf_page({f"n{i}": "A"}) for i in "abcdefg"}, make("1h", ppd=40), trial_clean_fetches=8,
             trial_pages_per_day=5)
    s.offer(*[f"/p/{i}" for i in "abcdefg"])
    s.e.clock.t = NOW - NOW % DAY + DAY
    assert sum(len(s.run(60)) for _ in range(12)) == 5
    for day in range(2, 6):
        s.e.clock.t = NOW - NOW % DAY + day * DAY
        assert sum(len(s.run(3700)) for _ in range(12)) == 5
    assert s.e.stage("shelf.example") == "trial"                     # 7 pages first read, far more reads: no promotion


@needs_linux
def test_second_reads_with_nothing_new_do_not_stop_the_site(shop):
    s = shop({"/list": shelf_page({"north": "A"})}, no_yield_pages=3)
    s.offer("/list")
    s.run()
    for i in range(6):
        s.pages["/list"] = shelf_page({"north": f"P{i}"})
        assert s.run(7 * DAY) == ["/list"]
    assert s.e.stage("shelf.example") == "trial"


# -- from before the upgrade -----------------------------------------------------------------------------------------
@needs_linux
def test_an_old_database_opens_unchanged_and_its_pages_become_due(home, shop, monkeypatch):
    monkeypatch.setattr("time.time", lambda: NOW)
    conn = store.connect(home)
    conn.execute("""CREATE TABLE explorer_frontier (url TEXT PRIMARY KEY, site TEXT NOT NULL, host TEXT NOT NULL, shape TEXT NOT NULL,
        depth INTEGER NOT NULL, found_from TEXT, candidate_id INTEGER, added_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
        fetched_at REAL, outcome TEXT, order_id TEXT)""")
    for path, outcome, oid in (("/list", "ok", "tides"), ("/none", "no_structured_data", "tides"), ("/events", "ok", None)):
        conn.execute("INSERT INTO explorer_frontier VALUES (?,?,?,?,0,NULL,NULL,?,'fetched',?,?,?)",
                     (f"https://shelf.example{path}", "shelf.example", "shelf.example", path, NOW - 9 * DAY, NOW - 9 * DAY, outcome, oid))
    before = [tuple(r) for r in conn.execute("SELECT * FROM explorer_frontier ORDER BY url")]
    conn.close()
    s = shop({p: shelf_page({"north": "A"}) for p in ("/list", "/none", "/events")})
    after = s.e.fr.conn.execute("SELECT * FROM explorer_frontier ORDER BY url").fetchall()
    assert [tuple(r)[:12] for r in after] == before
    s.e.fr.conn.execute("INSERT INTO explorer_sites(site, first_seen, stage, soft404) VALUES ('shelf.example', ?, 'admitted', 0)", (NOW,))
    assert s.run(0) == []                                     # not all at once: each within a week of the upgrade
    assert s.run(7 * DAY) == ["/list"] and s.asked == [("/list", False)] and s.run() == []


@needs_linux
def test_new_pages_do_not_starve_the_pages_long_unread(shop):
    old = [f"/old-{c}" for c in "abcde"]
    new = [f"/new-{c}" for c in "abcdefghijkl"]
    s = shop({p: shelf_page({p[1:]: "A"}) for p in old + new}, pages_per_shape=100)
    s.offer(*old)
    s.e.fr.conn.execute("UPDATE explorer_sites SET stage='admitted', soft404=0")
    for _ in old:
        s.run(60)
    s.e.clock.t += 15 * DAY                                   # the old pages are now unread for twice their 7 days
    s.offer(*new)
    asked = [p[1:4] for _ in range(12) for p in s.run(60)]
    assert asked == ["old", "new", "new", "new"] * 3          # a quarter of the order's pages, and no more


@needs_linux
def test_three_pages_a_day_still_give_one_to_a_page_long_unread(shop):
    old = [f"/old-{c}" for c in "abc"]
    new = [f"/new-{c}" for c in "abcdefghijkl"]
    s = shop({p: shelf_page({p[1:]: "A"}) for p in old + new}, make(ppd=3), pages_per_shape=100)
    s.offer(*old)
    s.e.fr.conn.execute("UPDATE explorer_sites SET stage='admitted', soft404=0")
    for _ in old:
        s.run(60)
    s.e.clock.t += 15 * DAY
    s.offer(*new)
    for _ in range(3):
        asked = [p[1:4] for after in (DAY, 60, 60, 60) for p in s.run(after)]
        assert asked == ["new", "old", "new"]                  # one of the three, and never a fourth


def test_an_upgrade_spreads_the_old_pages_over_a_week(home, shop, monkeypatch):
    conn = store.connect(home)
    conn.execute("""CREATE TABLE explorer_frontier (url TEXT PRIMARY KEY, site TEXT NOT NULL, host TEXT NOT NULL, shape TEXT NOT NULL,
        depth INTEGER NOT NULL, found_from TEXT, candidate_id INTEGER, added_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
        fetched_at REAL, outcome TEXT, order_id TEXT)""")
    for i in range(200):
        conn.execute("INSERT INTO explorer_frontier VALUES (?,?,?,?,0,NULL,NULL,?,'fetched',?,'ok','tides')",
                     (f"https://s{i}.example/list", f"s{i}.example", f"s{i}.example", "/list", NOW - 30 * DAY, NOW - 30 * DAY))
    conn.commit()
    conn.close()
    monkeypatch.setattr("time.time", lambda: NOW)
    s = shop({})
    at = [r[0] for r in s.e.fr.conn.execute("SELECT gave_at FROM explorer_frontier")]
    assert NOW - 7 * DAY < min(at) < NOW - 6 * DAY and NOW - DAY < max(at) <= NOW
    s.e.fr.conn.executemany("INSERT INTO explorer_sites(site, first_seen, stage, soft404) VALUES (?, ?, 'admitted', 0)",
                            [(f"s{i}.example", NOW) for i in range(200)])
    assert s.e.fr.due_again({"tides": 7 * DAY}, 200) == []
    s.e.clock.t = NOW + 3.5 * DAY
    assert 60 < len(s.e.fr.due_again({"tides": 7 * DAY}, 200)) < 140


# -- sent to another page ---------------------------------------------------------------------------------------------
@needs_linux
def test_a_page_now_sent_to_a_listing_is_a_miss_and_ends_after_three(shop):
    s = shop({"/d/oar": shelf_page({"oar": "A"}), "/list": shelf_page({"welcome": "Z"})})
    s.offer("/d/oar")
    s.run()
    held = s.items()
    s.pages["/d/oar"] = "->/list"
    for miss in (1, 2, 3):
        assert "/d/oar" in s.run(7 * DAY)
        assert s.items() == held and s.row("/d/oar")["misses"] == miss
    assert s.run(7 * DAY) == []


@needs_linux
def test_a_page_that_was_redirected_when_it_gave_its_records_is_still_read(shop):
    s = shop({"/d/oar": "->/d/oar-long", "/d/oar-long": shelf_page({"oar": "A"})})
    s.offer("/d/oar")
    s.run()
    s.pages["/d/oar-long"] = shelf_page({"oar": "B"})
    assert "/d/oar-long" in s.run(7 * DAY)
    assert s.items()["oar"]["publisher"] == "B" and s.row("/d/oar")["misses"] == 0


# -- the line---------------------------------------------------------------------------------------------------------
LINE = {"v": 2, "id": "a" * 24, "order": "tides", "fields": {"name": "north", "page": "https://shelf.example/d/north"},
        "site": "shelf.example", "page": "https://shelf.example/list", "stage": "trial", "taint": [], "found_at": NOW}


@pytest.mark.parametrize("change,why", [({}, ""), ({"again": True}, ""), ({"again": False}, "wrong_keys"), ({"again": "x"}, "wrong_keys"),
                                        ({"extra": 1}, "wrong_keys")])
def test_a_line_of_a_second_read_is_checked_like_the_others(change, why):
    got, said = check_line(json.dumps({**LINE, **change}).encode(), {"tides": make()})
    assert said == why and (got is None) == bool(why)
