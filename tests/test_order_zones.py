# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A ``date`` of an order is the day its page wrote, a ``datetime`` the page's own time with its zone. Records are invented; they go
the way of a real hand-off line, from the inbox to the table, the CSV and the sheet."""
from __future__ import annotations

import csv
import io
import json

import pytest

from ninshubur import orders
from ninshubur.db import connect
from ninshubur.results import order_csv, order_table
from ninshubur.schemas import parse_when, project
from tests.conftest import NOW
from tests.test_order_results import ORDER, put

DATED = ORDER.replace("publisher: {type: str}", "starts: {type: datetime}\n  deadline: {type: date}").replace(
    "publisher: publisher.name", "starts: startDate, deadline: validThrough")


@pytest.fixture
def order():
    return orders.parse(DATED)


@pytest.fixture
def conn(home):
    c = connect(home)
    yield c
    c.close()


def stored(order, name: str, starts, deadline=None):
    """What main stores for a line whose fields the page gave as they stand here."""
    from ninshubur.explorer.handoff import _order_item
    from ninshubur.schemas import get_schema, register_order
    page = f"https://shelf.example/{name}"
    given = {k: v for k, v in {"name": name, "page": page, "starts": starts, "deadline": deadline}.items() if v is not None}
    [row] = project(given, get_schema(register_order(order.id, order.fields)), NOW).rows
    return _order_item({"id": name, "fields": given, "site": "shelf.example", "page": page, "stage": "trial"}, order, row, ())


def keep(conn, item) -> None:
    with conn:
        conn.execute("""INSERT OR REPLACE INTO items(uid, source, kind, title, url, first_seen_at, last_seen_at, attrs, legal_basis, held)
                        VALUES (?, 'explorer', 'discovery', ?, ?, ?, ?, ?, 'public_business_info', 1)""",
                     (item.uid, item.title, item.url, NOW, NOW, json.dumps(item.attrs)))


@pytest.mark.parametrize("given, shown", [
    ("2027-06-10T00:30:00+02:00", "2027-06-10 00:30 +02:00"),   # east of UTC: the UTC day is the day before
    ("2027-06-10T19:30+09:00", "2027-06-10 19:30 +09:00"),
    ("2027-07-01T23:59:00-05:00", "2027-07-01 23:59 -05:00"),   # west of UTC: the UTC day is the day after
    ("2027-03-14T01:30:00-05:00", "2027-03-14 01:30 -05:00"),   # New York, the hour before and after its summer time starts
    ("2027-03-14T03:30:00-04:00", "2027-03-14 03:30 -04:00"),
    ("2027-06-10T19:30:00Z", "2027-06-10 19:30 UTC"),
    ("2027-06-10T19:30:00+05:45", "2027-06-10 19:30 +05:45"),
    ("Thu, 10 Jun 2027 19:30:00 +0200", "2027-06-10 19:30 +02:00"),
    ("2027-06-10T19:30:00", "2027-06-10 19:30"),                # the page names no zone, so none is made up
    ("2027-06-10T00:00:00+02:00", "2027-06-10"),                # midnight stands for the day, as before
    ("2027-06-10", "2027-06-10"),
    ("1874-06-01T12:00:00+01:00", "1874-06-01 12:00 +01:00")])
def test_a_datetime_is_the_pages_own_time_with_its_zone(conn, order, given, shown):
    keep(conn, stored(order, "Tides", given))
    t = order_table(conn, order, NOW)
    assert t["rows"][0]["fields"]["starts"] == shown
    rows = list(csv.DictReader(io.StringIO(order_csv(t).lstrip("\ufeff"))))
    assert rows[0]["starts"] == shown


@pytest.mark.parametrize("given, day", [("2027-07-01T23:59:00-05:00", "2027-07-01"), ("2027-06-10T00:30:00+02:00", "2027-06-10"),
                                        ("2027-07-01", "2027-07-01"), ("July 1, 2027", "2027-07-01")])
def test_a_date_is_the_day_the_page_wrote(conn, order, given, day):
    keep(conn, stored(order, "Tides", None, given))
    assert order_table(conn, order, NOW)["rows"][0]["fields"]["deadline"] == day


def test_a_row_stored_before_its_zone_was_kept_says_utc(conn, order):
    put(conn, "shelf-data", {"name": "Old", "page": "https://shelf.example/o", "starts": parse_when("2027-06-10T00:30:00+02:00"),
                             "deadline": parse_when("2027-07-01")})
    assert {k: v for k, v in order_table(conn, order, NOW)["rows"][0]["fields"].items() if k in ("starts", "deadline")} == {
        "starts": "2027-06-09 22:30 UTC", "deadline": "2027-07-01"}


def test_one_moment_written_in_two_zones_is_still_one_record(conn):
    # a required datetime tells records apart: two sites that give the same moment confirm each other, whatever zone they write
    o = orders.parse(DATED.replace("starts: {type: datetime}", "starts: {type: datetime, required: true}"))
    a, b = stored(o, "Tides", "2027-06-10T19:30:00+02:00"), stored(o, "Tides", "2027-06-10T17:30:00Z")
    b.uid, b.attrs["site"] = "other", "other.example"
    keep(conn, a)
    keep(conn, b)
    rows = order_table(conn, o, NOW)["rows"]
    assert len(rows) == 2 and {r["grade"][-1] for r in rows} == {"1"}, rows


def test_a_start_kept_from_another_page_keeps_its_zone(conn, order):
    from ninshubur.explorer.handoff import _keep_from_other_pages
    keep(conn, stored(order, "Tides", "2027-06-10T00:30:00+02:00"))
    later = stored(order, "Tides", None)
    later.attrs["page"] = "https://shelf.example/list"
    _keep_from_other_pages(conn, later, order)
    keep(conn, later)
    [row] = order_table(conn, order, NOW)["rows"]
    assert row["fields"]["starts"] == "2027-06-10 00:30 +02:00"


@pytest.mark.parametrize("text, zone", [("2027-06-10T19:30+02:00", 7200), ("2027-06-10T19:30Z", 0), ("2027-06-10T19:30", None),
                                        ("2027-06-10", None), ("June 10, 2027", None), ("soon", None), (1812000000, None), (None, None)])
def test_the_zone_a_text_names(text, zone):
    from ninshubur.schemas import written_zone
    assert written_zone(text) == zone


@pytest.mark.parametrize("zones", [None, "x", ["starts"], {"starts": "x"}, {"starts": 1e300}, {"starts": True}, {"starts": 999999}])
def test_a_damaged_zone_is_shown_as_utc_and_breaks_nothing(conn, order, zones):
    item = stored(order, "Tides", "2027-06-10T00:30:00+02:00")
    item.attrs["zones"] = zones
    keep(conn, item)
    assert order_table(conn, order, NOW)["rows"][0]["fields"]["starts"] == "2027-06-09 22:30 UTC"
