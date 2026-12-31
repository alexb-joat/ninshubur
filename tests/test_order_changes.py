# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur order changes ID``: per changed field "was X, now Y" with the link and both dates; "not found any more" and "could not
read", never mixed up. Two saved copies of one invented page go through the explorer's cycle, the hand-off and main's inbox. Nothing
reads a page a second time by itself yet (``much.look_again``), so the test puts the URL back in the queue, which stands for that."""
from __future__ import annotations

import json

import pytest

from ninshubur import erase, orders
from ninshubur.__main__ import main
from ninshubur.companies import Resolver
from ninshubur.db import connect
from ninshubur.explorer.cycle import OrderRead
from ninshubur.explorer.handoff import Inbox, Writer
from ninshubur.explorer.reach.orders import Running
from ninshubur.ingest import Ingestor
from ninshubur.logs import JsonlLog
from ninshubur.orderchanges import changes, lines
from tests.conftest import NOW, needs_linux
from tests.test_erase import env  # noqa: F401 (a fixture: invented postings, signals and a suggestion)
from tests.test_explorer_ladder import HTML, Env, InProcess, site

URL = "https://shelf.example/fees"
ORDER = """\
id: fees
state: running
title: Permit fees
question: What does the permit cost?
fields:
  name: {type: str, required: true}
  price: {type: str}
  closes: {type: str}
where:
  sites: [shelf.example]
how:
  structured:
    types: [Dataset]
    map: {name: name, price: size, closes: version}
  recipes: off
  person_fields: off
much:
  pages_per_day: 10
  budget_share: 0.1
"""


def copy(*things: dict, side: str = "Read by 100 people") -> dict:
    """One saved copy of the invented page: its records, and a sidebar, counter and date that are no record's."""
    ld = json.dumps({"@context": "https://schema.org", "@graph": [{"@type": "Dataset", **t} for t in things]})
    return {"body": f"<html><head><title>Fees</title><script type='application/ld+json'>{ld}</script></head>"
                    f"<body><p>{side}</p><aside>Updated {side}</aside></body></html>", "headers": HTML}


FIRST = {"name": "Fishing permit", "size": "40 EUR", "version": "1 March"}
OTHER = {"name": "Boat permit", "size": "90 EUR"}


class Rig:
    def __init__(self, home, policy, pages: dict, order: str = ORDER):
        (home / "orders").mkdir(parents=True, exist_ok=True)
        (home / "orders" / "fees.yaml").write_text(order, encoding="utf-8")
        self.home, self.order = home, orders.load(home, "fees")
        self.pages = pages
        self.env = Env(home, policy, {("shelf.example", "*"): site(pages)})
        self.conn = connect(home)
        self.policy = policy
        self.writer = Writer(home, JsonlLog(home / "explorer" / "log.jsonl"), now=self.env.clock.now)
        self.env.fr.offer(URL, order_id="fees")

    def read(self, url: str = URL, *, ingest: bool = True) -> None:
        """One read of a page, a day after the last."""
        self.env.clock.t += 86400
        self.env.fr.offer(url, order_id="fees")
        with self.env.fr.conn:
            self.env.fr.conn.execute("UPDATE explorer_frontier SET status='queued' WHERE url=?", (url,))
        how = OrderRead(self.order.how, frozenset())
        run = Running(by_id={"fees": self.order})
        import asyncio

        from ninshubur.explorer.cycle import run_cycle
        asyncio.run(run_cycle(self.env.gate, InProcess_(), 10, on_records=run.on_records(self.writer), orders={"fees": how}))
        if ingest:
            from ninshubur.config import load_config
            Inbox(self.conn, self.policy, self.home, ingestor=Ingestor(self.conn, self.policy, load_config(self.home, policy=self.policy),
                                                                       self.home, now=self.env.clock.now),
                  now=self.env.clock.now).read(load_config(self.home, policy=self.policy))

    def report(self) -> str:
        return "\n".join(lines(changes(self.conn, self.order, self.home)))


class InProcess_(InProcess):
    def parse(self, body, url, content_type, how=None):
        from ninshubur.explorer.extract import extract
        from ninshubur.explorer.sandbox import check_output
        return check_output(json.dumps(extract(body, url, content_type, how)).encode(), 2_000_000, mapped=how is not None)


@pytest.fixture
def rig(home, policy):
    pages = {"/fees": copy(FIRST, OTHER)}
    r = Rig(home, policy, pages)
    r.read()
    yield r
    r.conn.close()


@needs_linux
def test_a_changed_value_is_told_as_was_and_now_with_link_and_dates(rig):
    rig.pages["/fees"] = copy({**FIRST, "size": "45 EUR"}, OTHER)
    rig.read()
    out = rig.report()
    assert "Fishing permit" in out and "price: was 40 EUR, now 45 EUR" in out
    assert URL in out and "first seen 2026-10-13, changed on 2026-10-14" in out
    assert "Boat permit" not in out and "closes" not in out and "not found" not in out and "could not read" not in out


@needs_linux
def test_a_moved_sidebar_counter_or_page_date_is_no_change(rig):
    rig.pages["/fees"] = copy(FIRST, OTHER, side="Read by 512 people, 3 March")
    rig.read()
    assert rig.report() == "order fees: no change"


@needs_linux
def test_a_value_that_vanished_is_not_found_any_more(rig):
    rig.pages["/fees"] = copy({k: v for k, v in FIRST.items() if k != "version"}, OTHER)
    rig.read()
    out = rig.report()
    assert "closes: not found any more (was 1 March" in out and "could not read" not in out


@needs_linux
def test_a_record_that_vanished_from_a_page_that_still_gives_others_is_not_found_any_more(rig):
    rig.pages["/fees"] = copy(OTHER)
    rig.read()
    out = rig.report()
    assert "Fishing permit" in out and "not found any more" in out and "could not read" not in out


@needs_linux
@pytest.mark.parametrize("page", [(401, "no"), (403, "no"), (503, "down"),
                                  {"body": "<html><title>Just a moment...</title><body>Checking your browser</body></html>",
                                   "headers": HTML},
                                  copy()])
def test_a_refused_failed_or_empty_read_is_could_not_read_and_never_a_change(rig, page):
    if isinstance(page, tuple):
        page = {"status": page[0], "body": page[1], "headers": HTML}
    rig.pages["/fees"] = page
    rig.read()
    out = rig.report()
    assert f"could not read {URL}" in out
    assert "not found any more" not in out and "was " not in out and "no change" not in out


@needs_linux
def test_a_read_that_main_has_not_taken_in_yet_says_nothing(rig):
    rig.pages["/fees"] = copy({**FIRST, "size": "45 EUR"}, OTHER)
    rig.read(ingest=False)
    assert rig.report() == "order fees: no change"


@needs_linux
def test_two_rows_of_one_page_under_one_name_are_never_told_as_a_change(home, policy):
    r = Rig(home, policy, {"/fees": copy({**FIRST, "size": "20 EUR"}, FIRST)})
    for _ in range(3):
        r.read()
        assert r.report() == "order fees: no change"
    r.pages["/fees"] = copy({**FIRST, "size": "20 EUR"}, {**FIRST, "size": "45 EUR"})
    r.read()
    out = r.report()
    assert "was " not in out and "price: not compared" in out and "Fishing permit" in out
    r.conn.close()


@needs_linux
def test_another_page_that_words_it_otherwise_is_not_told_as_a_change(rig):
    rig.pages["/other"] = copy({**FIRST, "size": "40 EUR with tax"})
    rig.read("https://shelf.example/other")
    out = rig.report()
    assert "was " not in out and "not compared" in out and "https://shelf.example/other" in out


@needs_linux
def test_a_long_value_is_shown_around_the_place_that_differs(home, policy):
    long = "You can apply online. " * 5 + "It costs {} to renew. " + "Keep the receipt. " * 3
    r = Rig(home, policy, {"/fees": copy({**FIRST, "size": long.format("40 EUR")})})
    r.read()
    r.pages["/fees"] = copy({**FIRST, "size": long.format("45 EUR")})
    r.read()
    [line] = [x for x in r.report().splitlines() if "price:" in x]
    assert "40 EUR" in line and "45 EUR" in line and len(line) < 320 and "…" in line
    r.conn.close()


@needs_linux
def test_a_second_read_that_answered_304_says_nothing(rig):
    """How ``much.look_again`` records an unchanged page (branch fix/look-again-1225f): a good read after the last one that gave."""
    with rig.env.fr.conn:
        have = {r[1] for r in rig.env.fr.conn.execute("PRAGMA table_info(explorer_frontier)")}
        for column in ("gave_at REAL", "misses INTEGER NOT NULL DEFAULT 0"):
            if column.split()[0] not in have:
                rig.env.fr.conn.execute(f"ALTER TABLE explorer_frontier ADD COLUMN {column}")
        rig.env.fr.conn.execute("UPDATE explorer_frontier SET gave_at=fetched_at, fetched_at=fetched_at+86400, misses=0")
    assert rig.report() == "order fees: no change"


@needs_linux
@pytest.mark.parametrize("before, after, told", [
    ("2027-06-10T00:00:00+02:00", "2027-06-12T00:00:00+02:00", "was 2027-06-10, now 2027-06-12"),
    ("2027-06-10T00:30:00+02:00", "2027-06-10T00:30:00-05:00", "was 2027-06-10 00:30 +02:00, now 2027-06-10 00:30 -05:00"),
    ("2027-06-10T09:00:00", "2027-06-12T09:00:00", "was 2027-06-10 09:00, now 2027-06-12 09:00"),
])
def test_a_time_is_told_in_the_zone_the_page_wrote_it_in(home, policy, before, after, told):
    r = Rig(home, policy, {"/fees": copy({**FIRST, "version": before})},
            ORDER.replace("closes: {type: str}", "closes: {type: datetime}"))
    r.read()
    r.pages["/fees"] = copy({**FIRST, "version": after})
    r.read()
    assert f"closes: {told} (first seen" in r.report()
    r.conn.close()


@needs_linux
def test_a_time_written_in_another_zone_is_no_change_and_the_next_one_tells_the_latest_way(home, policy):
    r = Rig(home, policy, {"/fees": copy({**FIRST, "version": "2027-06-10T00:00:00+02:00"})},
            ORDER.replace("closes: {type: str}", "closes: {type: datetime}"))
    r.read()
    r.pages["/fees"] = copy({**FIRST, "version": "2027-06-09T22:00:00Z"})
    r.read()
    assert r.report() == "order fees: no change"
    r.pages["/fees"] = copy({**FIRST, "version": "2027-06-12T00:00:00Z"})
    r.read()
    assert "closes: was 2027-06-09 22:00 UTC, now 2027-06-12 (first seen" in r.report()
    r.conn.close()


def test_an_order_without_a_record_says_so_and_not_no_change(home, policy):
    r = Rig(home, policy, {"/fees": copy()})
    r.read()
    assert r.report() == "order fees: no records yet"
    r.conn.close()


@needs_linux
def test_a_row_the_orders_words_leave_out_is_counted_and_not_told(rig):
    rig.pages["/fees"] = copy({**FIRST, "size": "45 EUR"}, OTHER)
    rig.read()
    rig.order = orders.parse(ORDER.replace("where:\n", "leave_out:\n  name: [fishing]\nwhere:\n"))
    out = rig.report()
    assert "45 EUR" not in out and "1 left out by the order's words" in out


@needs_linux
def test_forgetting_a_record_removes_its_old_values_too(rig):
    """SAFETY: what ``forget`` deletes goes with its history."""
    rig.pages["/fees"] = copy({**FIRST, "size": "45 EUR"}, OTHER)
    rig.read()
    [item] = [r["id"] for r in rig.conn.execute("SELECT id FROM items WHERE title='Fishing permit'")]
    assert rig.conn.execute("SELECT COUNT(*) FROM item_changes WHERE item_id=?", (item,)).fetchone()[0]
    target = erase.Target(etype="company", query="x", item_ids=[item], sources=["explorer"], keys=["x"])
    erase._apply(rig.conn, target, rig.env.clock.now())     # forget() looks the name up again first, and "x" names nothing
    assert rig.conn.execute("SELECT COUNT(*) FROM item_changes WHERE item_id=?", (item,)).fetchone()[0] == 0
    assert "40 EUR" not in "\n".join(str(tuple(r)) for r in rig.conn.execute("SELECT * FROM items")) and "40 EUR" not in rig.report()


@needs_linux
def test_the_command_prints_the_report_and_json(rig, capsys):
    rig.pages["/fees"] = copy({**FIRST, "size": "45 EUR"}, OTHER)
    rig.read()
    assert main(["order", "changes", "fees"]) == 0
    assert "price: was 40 EUR, now 45 EUR" in capsys.readouterr().out
    assert main(["order", "changes", "fees", "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    [c] = got["changes"]
    assert (c["field"], c["was"], c["now"], c["link"]) == ("price", "40 EUR", "45 EUR", URL)


def test_forget_company_as_typed_removes_the_old_values_of_what_it_removes(env, home):  # noqa: F811 (the fixture above)
    """SAFETY: the real ``find`` and ``forget``, on postings that have history."""
    ids = [r["id"] for r in env.conn.execute("SELECT id FROM items WHERE kind='hiring'")]
    with env.conn:
        env.conn.executemany("INSERT INTO item_changes(item_id, at, field, old, new) VALUES (?, 1, 'title', 'Acme old words', 'new')",
                             [(i,) for i in ids])
    t = erase.find(env.conn, "company", "Acme", Resolver.load(env.cfg, env.profiles, home))
    assert t.item_ids
    erase.forget(env.conn, t, NOW)
    left = {r["item_id"] for r in env.conn.execute("SELECT item_id FROM item_changes WHERE old='Acme old words'")}
    assert not left & set(t.item_ids) and len(left) == len(ids) - len(t.item_ids)
