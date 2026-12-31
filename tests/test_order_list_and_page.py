# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One thing named differently in a list and on its own page is one row of the order's table, joined by the list's link to that page and
never by a likeness of names alone (``results._records_of_one_thing``). Records are invented and go through the real hand-off and inbox."""
from __future__ import annotations

import pytest

from ninshubur import orders
from ninshubur.config import load_config
from ninshubur.db import connect
from ninshubur.explorer.handoff import Writer, read_inbox
from ninshubur.logs import JsonlLog
from ninshubur.ordersheet import rows_of
from ninshubur.results import order_table, order_words
from ninshubur.webstate import order_table_for
from tests.conftest import NOW, needs_linux, write_config
from tests.test_ordertry import ORDER

pytestmark = needs_linux  # it drives the explorer or reads its hand-off files

SITE = "https://shelf.example"
LIST, OAK = f"{SITE}/benches", f"{SITE}/benches/oak"


@pytest.fixture
def order(home):
    o = orders.parse(ORDER.replace("id: shelf-data\n", "id: shelf-data\nstate: running\n", 1))
    path = home / "orders" / "shelf-data.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(orders.render(o))
    return o


@pytest.fixture
def read(home, policy, order):
    """``read(page, record, ...)`` hands off the records of one page, as the explorer does, and has main read them; ``table()`` is the table."""
    write_config(home)
    conn = connect(home)
    clock = [NOW]

    def page(url, *records, site="shelf.example", taint=()):
        clock[0] += 60
        w = Writer(home, JsonlLog(home / "x.jsonl"), now=lambda: clock[0])
        for r in records:
            assert w.order_record(order, r, site=site, page=url, stage="trial", taint=taint), w.reasons
        read_inbox(conn, policy, load_config(home, policy=policy), home, now=lambda: clock[0])
    page.conn, page.table = conn, lambda: order_table(conn, order, clock[0])["rows"]
    page.names = lambda: sorted(r["fields"]["name"] for r in page.table())
    yield page
    conn.close()


def thing(name, page=OAK, **more):
    return {"name": name, "page": page, **more}


def test_a_thing_its_list_names_differently_is_one_row_with_the_pages_values(read, order):
    read(LIST, thing("Oak bench - reserved", publisher="Harbour Joinery", price=90.0), thing("Pine stool", f"{SITE}/benches/pine"))
    read(OAK, thing("Oak bench", price=80.0))
    assert read.names() == ["Oak bench", "Pine stool"]
    [row] = [r for r in read.table() if r["fields"]["name"] == "Oak bench"]
    assert row["fields"] == {"name": "Oak bench", "page": OAK, "publisher": "Harbour Joinery", "price": 80.0}
    assert order_words(read.conn, order)[0] == 2                              # the count beside the table is the table's
    [look] = [r["look"] for r in rows_of(read.conn, order, NOW) if r["fields"]["name"] == "Oak bench"]
    assert look == f"{OAK} | publisher: {LIST}"                               # who checks the row is told where each value was read


def test_the_web_page_gets_the_joined_row_without_the_crawled_addresses(home, read, order):
    read(LIST, thing("Oak bench - reserved", publisher="Harbour Joinery"))
    read(OAK, thing("Oak bench"))
    [row] = order_table_for(home, order, NOW)["rows"]
    assert row["fields"]["publisher"] == "Harbour Joinery" and "read_on" not in row


def test_the_page_may_be_read_first_and_the_link_may_carry_tracking(read):
    read(OAK, thing("Oak bench"))
    read(LIST, thing("Oak bench - reserved", OAK + "?utm_source=list"))
    assert read.names() == ["Oak bench"]


def test_names_alike_without_the_link_stay_two(read):
    read(LIST, thing("Oak bench - reserved", f"{SITE}/benches/oak-2"))
    read(OAK, thing("Oak bench"))
    assert len(read.names()) == 2


def test_two_things_of_a_list_with_one_link_stay_apart(read):
    read(LIST, thing("Oak bench, small"), thing("Oak bench, large"))
    read(OAK, thing("Oak bench"))
    assert len(read.names()) == 3


def test_a_thing_the_list_shows_beside_the_pages_own_stays(read):
    # the list has both names, so they are two things, though the page was read after it
    read(LIST, thing("Oak bench"), thing("Pine bench"))
    read(OAK, thing("Oak bench"))
    assert read.names() == ["Oak bench", "Pine bench"]


def test_a_page_that_tells_of_two_things_takes_no_list_row(read):
    read(LIST, thing("Oak bench - reserved"))
    read(OAK, thing("Oak bench"), thing("Oak table"))
    assert len(read.names()) == 3


def test_a_page_about_something_else_takes_no_list_row(read):
    # the linked page shows one thing, and that thing's own address is another page
    read(LIST, thing("Oak bench - reserved"))
    read(OAK, thing("Pine stool", f"{SITE}/benches/pine"))
    assert len(read.names()) == 2


@pytest.mark.parametrize("link", [f"{LIST}#oak", f"{SITE}/"])
def test_a_link_into_a_page_or_to_the_front_page_is_no_things_own_page(read, link):
    page = link.split("#")[0]
    read(f"{SITE}/all", thing("Oak bench - reserved", link))
    read(page, thing("Benches", page))
    assert len(read.names()) == 2


def test_a_flagged_page_hides_nothing_its_list_said(read):
    read(LIST, thing("Oak bench - reserved"))
    read(OAK, thing("Oak bench"), taint=["instruction_override"])
    assert read.names() == ["Oak bench - reserved"]


def test_a_link_that_is_not_the_things_own_address_joins_nothing(home, read, order):
    # the order's only link is the maker's: the maker's page is no page of the bench
    o = orders.parse(orders.render(order).replace("page: url", "page: publisher.url"))
    read(LIST, thing("Oak bench"))
    read(OAK, thing("Harbour Joinery"))
    assert len(order_table(read.conn, o, NOW)["rows"]) == 2


def test_another_sites_link_to_the_page_joins_nothing(read):
    read("https://b.example/links", thing("Oak bench - reserved"), site="b.example")
    read(OAK, thing("Oak bench"))
    assert len(read.names()) == 2


@pytest.mark.parametrize("listed", ["Clapper for Oak bench", "Jazz night", "Oak bench cushion", "Oak bench, large", "Oak bench 2", "Oak bench (2024)",
                                    "Oak bench - spare legs", "Reserved for Oak bench", "Open Oak bench", "Oak"])
def test_a_row_that_only_links_to_another_things_page_stays_with_its_own_values(read, listed):
    read(LIST, thing(listed, publisher="Harbour Joinery", price=40.0))
    read(OAK, thing("Oak bench"))
    assert read.names() == sorted(["Oak bench", listed])
    [bench] = [r for r in read.table() if r["fields"]["name"] == "Oak bench"]
    assert bench["fields"]["price"] is None and bench["fields"]["publisher"] is None


@pytest.mark.parametrize("listed", ["Oak bench - reserved", "Oak bench (sold)", "SOLD - Oak bench", "Reserved: Oak bench", "[Sold out] Oak bench",
                                    "Oak bench, sold out", "Oak bench | Available", "OAK BENCH", "Oak  bench.", "Oak bench – verkauft",
                                    "Oak bench (vendu)", "Продано: Oak bench"])
def test_a_name_with_only_a_status_more_is_the_same_thing(read, listed):
    read(LIST, thing(listed, publisher="Harbour Joinery"))
    read(OAK, thing("Oak bench"))
    assert read.names() == ["Oak bench"]
