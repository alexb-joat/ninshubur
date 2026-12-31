# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""When two records of a site are one thing and when they are two: a performance on another day is another thing, though its name and its
link are the same; one thing named by several lists, with its link or its name spelled in another way, is one row of the order's table.
Records are invented and go through the explorer's real hand-off and main's inbox."""
from __future__ import annotations

import pytest

from ninshubur import orders, results
from ninshubur.config import load_config
from ninshubur.db import connect
from ninshubur.explorer import handoff
from ninshubur.explorer.handoff import Writer, read_inbox
from ninshubur.explorer.reach import orders as reach_orders
from ninshubur.explorer.reach.orders import Running
from ninshubur.logs import JsonlLog
from ninshubur.orders import records_since
from ninshubur.results import order_table
from tests.conftest import NOW, needs_linux, write_config

pytestmark = needs_linux  # it drives the explorer or reads its hand-off files

HALL = "hall.example"
SITE = f"https://{HALL}"
ALL, MUSIC, OAK = f"{SITE}/whats-on", f"{SITE}/music", f"{SITE}/e/oak-trio"
GIGS = """
id: gigs
title: Gigs
question: Which gigs are coming up, when and where?
state: running
fields:
  name: {type: str, required: true}
  url: {type: url, required: true}
  starts: {type: date}
  closes: {type: date}
  place: {type: str}
where: {sites: [hall.example]}
how:
  structured:
    types: [Event]
    map: {name: name, url: url, starts: startDate, closes: endDate, place: location.name}
  recipes: off
  person_fields: off
much: {pages_per_day: 10, budget_share: 0.1}
"""


class Site:
    """``read(page, record, ...)`` hands off one page's records as the explorer does and has main read them."""

    def __init__(self, home, policy, text=GIGS):
        write_config(home)
        self.home, self.policy, self.order, self.at, self.conn = home, policy, orders.parse(text), NOW, connect(home)
        path = home / "orders" / "gigs.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(orders.render(self.order))

    def read(self, page, *records, site=HALL):
        self.at += 60
        w = Writer(self.home, JsonlLog(self.home / "x.jsonl"), now=lambda: self.at)
        Running({"gigs": self.order}).on_records(w)([{"order": "gigs", "fields": r, "site": site, "page": page, "stage": "trial", "taint": []}
                                                     for r in records])
        assert not w.refused, w.reasons
        read_inbox(self.conn, self.policy, load_config(self.home, policy=self.policy), self.home, now=lambda: self.at)

    def rows(self, *names):
        """The table's rows, each as the values of ``names``, sorted."""
        return sorted((tuple(r["fields"][n] for n in names) for r in order_table(self.conn, self.order, self.at)["rows"]), key=repr)


@pytest.fixture
def hall(home, policy):
    s = Site(home, policy)
    yield s
    s.conn.close()


def gig(name="Oak Trio", url=OAK, **more):
    return {"name": name, "url": url, **more}


# -- two things that must not become one --------------------------------------------------------------------------------------
def test_a_things_days_on_one_page_are_a_row_each(hall):
    hall.read(ALL, *(gig("Yoga", starts=d) for d in ("2027-06-10", "2027-06-17", "2027-06-24")))
    assert hall.rows("name", "starts") == [("Yoga", "2027-06-10"), ("Yoga", "2027-06-17"), ("Yoga", "2027-06-24")]
    assert records_since(hall.home, hall.order, 0) == 3   # the stop rule counts them as the table does


def test_the_days_read_again_or_on_the_things_own_page_stay_one_row_each(hall):
    days = ("2027-06-10", "2027-06-17")
    hall.read(ALL, *(gig(starts=d) for d in days))
    hall.read(OAK, *(gig(starts=d, place="Main hall") for d in days))
    hall.read(ALL, *(gig(starts=d) for d in days))
    assert hall.rows("starts", "place") == [(d, "Main hall") for d in days]


def test_two_times_of_one_day_are_two(home, policy):
    s = Site(home, policy, GIGS.replace("starts: {type: date}", "starts: {type: datetime}"))
    s.read(ALL, gig(starts="2027-06-10T14:00:00+02:00"), gig(starts="2027-06-10T19:30:00+02:00"))
    assert len(s.rows("starts")) == 2
    s.conn.close()


@pytest.mark.parametrize("second", ["2027-06-10T17:30:00Z", "2027-06-10T19:30+02:00", "2027-06-10"])
def test_one_moment_written_in_two_ways_is_one(home, policy, second):
    s = Site(home, policy, GIGS.replace("starts: {type: date}", "starts: {type: datetime}"))
    s.read(ALL, gig(starts="2027-06-10T19:30:00+02:00"), gig(starts=second))
    assert len(s.rows("starts")) == 1
    s.conn.close()


def test_another_closing_day_alone_makes_no_second_thing(hall):
    hall.read(ALL, gig(starts="2027-06-10", closes="2027-06-10"), gig(starts="2027-06-10", closes="2027-06-11"))
    assert len(hall.rows("name")) == 1


def test_a_record_told_once_keeps_its_id_when_its_day_moves(hall):
    hall.read(OAK, gig(starts="2027-06-10"))
    hall.read(OAK, gig(starts="2027-06-12"))
    assert hall.rows("starts") == [("2027-06-12",)]


@pytest.mark.parametrize("first, second", [
    (gig("Oak Trio", OAK), gig("Oak Duo", f"{OAK}/")),                          # one address, another name
    (gig("Lesson", f"{SITE}/c?id=1"), gig("LESSON", f"{SITE}/c?id=2")),         # the query is part of an address
    (gig("Tour", f"{SITE}/"), gig("TOUR", f"https://www.{HALL}/")),             # a front page is no thing's own
    (gig("Room", f"{SITE}/rooms#1"), gig("ROOM", f"{SITE}/rooms#2")),
    (gig("Fair", f"{SITE}/fair/2026"), gig("FAIR", f"{SITE}/fair/2027")),
    (gig("Index", f"{SITE}/e/index"), gig("INDEX", f"{SITE}/e/")),              # only a file name a server gives by itself
])
def test_another_address_or_name_is_another_thing(hall, first, second):
    hall.read(ALL, first)
    hall.read(MUSIC, second)
    assert len(hall.rows("name")) == 2


def test_two_that_one_list_shows_stay_two(hall):
    hall.read(ALL, gig("Oak"), gig("OAK"))
    hall.read(MUSIC, gig("oak"))
    assert len(hall.rows("name")) == 3


def test_another_sites_row_joins_nothing(hall):
    hall.read(ALL, gig("Oak Trio"))
    hall.read("https://tickets.example/x", gig("OAK TRIO"), site="tickets.example")
    assert len(hall.rows("name")) == 2


# -- one thing that must not be two ------------------------------------------------------------------------------------------
def test_a_page_with_one_of_the_days_adds_no_row(hall):
    hall.read(ALL, gig(starts="2027-06-10"), gig(starts="2027-06-17"))
    hall.read(OAK, gig(starts="2027-06-17", place="Loft"))
    assert hall.rows("starts", "place") == [("2027-06-10", None), ("2027-06-17", "Loft")]


def test_a_list_row_of_another_day_is_not_the_pages(hall):
    hall.read(ALL, gig("Pilates", starts="2027-06-10"))
    hall.read(OAK, gig("PILATES", starts="2027-07-08"))
    assert hall.rows("starts") == [("2027-06-10",), ("2027-07-08",)]


def test_a_row_without_a_day_is_none_of_two_days(hall):
    hall.read(ALL, gig("Clay", starts="2027-06-10"), gig("Clay", starts="2027-06-17"))
    hall.read(MUSIC, gig("CLAY", place="Shed"))
    assert ("CLAY", None) in hall.rows("name", "starts") and ("Clay", "2027-06-10") in hall.rows("name", "starts")
    assert not [r for r in hall.rows("name", "place") if r == ("Clay", "Shed")]


@pytest.mark.parametrize("link", [f"{OAK}/", f"https://www.{HALL}/e/oak-trio", f"https://www.{HALL}/e/oak-trio/", f"{OAK}/index.html",
                                  f"{OAK}/index.php", f"{OAK}/?utm_source=list"])
def test_a_link_spelled_in_another_way_is_the_same_page(hall, link):
    hall.read(ALL, gig(url=link, place="Main hall"))
    hall.read(OAK, gig(starts="2027-06-10"))
    assert hall.rows("name", "url", "starts", "place") == [("Oak Trio", OAK, "2027-06-10", "Main hall")]


@pytest.mark.parametrize("name", ["OAK  TRIO", "Oak Trio - sold out", "Oak Trio (cancelled)"])
def test_two_lists_name_one_thing(hall, name):
    hall.read(ALL, gig("Oak Trio", starts="2027-06-10"))
    hall.read(MUSIC, gig(name, place="Main hall"))
    assert hall.rows("starts", "place") == [("2027-06-10", "Main hall")]


@pytest.mark.parametrize("one, other", [("Jo's Quiz", "Jo’s Quiz"), ("Bach - Mass in B", "Bach – Mass in B"), ('The "Green" Talk', "The “Green” Talk")])
def test_quotes_and_dashes_of_another_shape_are_the_same_name(hall, one, other):
    hall.read(ALL, gig(one))
    hall.read(OAK, gig(other))
    assert hall.rows("name") == [(other,)]


def test_the_things_own_page_wins_over_every_list(hall):
    hall.read(OAK, gig("Oak trio", place="Main hall"))
    hall.read(ALL, gig("OAK TRIO", place="Hall", starts="2027-06-10"))
    hall.read(MUSIC, gig("Oak Trio", place="Bar"))
    assert hall.rows("name", "place", "starts") == [("Oak trio", "Main hall", "2027-06-10")]
    row = order_table(hall.conn, hall.order, hall.at)["rows"][0]
    assert row["read_on"] == {"starts": ALL}


def test_of_two_lists_the_one_read_last_wins(hall):
    hall.read(ALL, gig("Oak Trio", place="Hall"))
    hall.read(MUSIC, gig("OAK TRIO", place="Bar"))
    assert hall.rows("place") == [("Bar",)]
    hall.read(ALL, gig("Oak Trio", place="Loft"))
    assert hall.rows("place") == [("Loft",)]


@pytest.mark.parametrize("when", [("2027-06-10", "2027-06-10T14:00:00+02:00", "2027-06-10T19:30:00+02:00"),
                                  ("2027-06-10T14:00:00+02:00", "2027-06-10", "2027-06-10T19:30:00+02:00"),
                                  ("2027-06-10T14:00:00+02:00", "2027-06-10T19:30:00+02:00", "2027-06-10")])
def test_a_day_without_a_time_is_none_of_two_times(home, policy, when):
    s = Site(home, policy, GIGS.replace("starts: {type: date}", "starts: {type: datetime}"))
    for page, name, starts in zip((ALL, MUSIC, OAK), ("Oak Trio", "OAK TRIO", "oak trio"), when, strict=True):
        s.read(page, gig(name, starts=starts))
    assert len(s.rows("starts")) == 3
    s.conn.close()


def test_a_day_without_a_time_joins_the_only_time_of_that_day(home, policy):
    s = Site(home, policy, GIGS.replace("starts: {type: date}", "starts: {type: datetime}"))
    s.read(ALL, gig("Oak Trio", starts="2027-06-10", place="Main hall"))
    s.read(OAK, gig("OAK TRIO", starts="2027-06-10T19:30:00Z"))
    assert s.rows("starts", "place") == [("2027-06-10 19:30 UTC", "Main hall")]
    s.conn.close()


def test_a_page_that_gains_a_day_later_shows_each_day_once(hall):
    # the first day was read alone, so its record has no start in its id; read again beside another day, it has
    hall.read(ALL, gig(starts="2027-06-10"))
    hall.read(ALL, gig(starts="2027-06-10"), gig(starts="2027-06-17", place="Loft"))
    assert hall.rows("starts", "place") == [("2027-06-10", None), ("2027-06-17", "Loft")]


# -- what an order requires makes a record another one ---------------------------------------------------------------------
def needs(policy, home, *required, **types):
    """A site for an order that requires ``required`` besides name and link."""
    text = GIGS
    for f in required:
        text = text.replace(f"  {f}: {{type: {types.get(f, 'str')}}}", f"  {f}: {{type: {types.get(f, 'str')}, required: true}}")
    return Site(home, policy, text)


@pytest.mark.parametrize(("field", "kind", "one", "other"), [("place", "str", "Bergen", "Oslo"),
                                                             ("closes", "date", "2027-06-20", "2027-07-20")])
def test_two_lists_whose_required_values_differ_are_two_rows(home, policy, field, kind, one, other):
    s = needs(policy, home, field, **{field: kind})
    s.read(ALL, gig(**{field: one}))
    s.read(MUSIC, gig(**{field: other}))
    assert s.rows(field) == [(one,), (other,)]
    s.conn.close()


def test_a_required_value_written_in_another_way_is_still_one_row(home, policy):
    s = needs(policy, home, "place")
    s.read(ALL, gig(place="Main  Hall"))
    s.read(OAK, gig(place="Main hall"))
    assert s.rows("name") == [("Oak Trio",)]
    s.conn.close()


def test_a_required_second_link_spelled_in_another_way_is_still_one_row(home, policy):
    text = GIGS.replace("  place: {type: str}", "  place: {type: str}\n  tickets: {type: url, required: true}")
    s = Site(home, policy, text.replace("place: location.name}", "place: location.name, tickets: offers.url}"))
    s.read(ALL, gig(tickets=f"{SITE}/buy/oak"))
    s.read(MUSIC, gig(tickets=f"https://www.{HALL}/buy/oak/"))
    assert s.rows("name") == [("Oak Trio",)]
    s.conn.close()


# -- links whose difference is in what a page's address usually drops ---------------------------------------------------------
@pytest.mark.parametrize(("one", "other"), [("/#/e/1", "/#/e/2"), ("/app#!/show/1", "/app#!/show/2"),
                                            ("/show?sid=101", "/show?sid=102")])
def test_two_links_that_differ_by_a_route_or_a_numbered_sid_are_two_rows(hall, one, other):
    hall.read(ALL, gig(url=SITE + one), gig(url=SITE + other))
    hall.read(MUSIC, gig(url=SITE + other))
    assert hall.rows("url") == [(SITE + one,), (SITE + other,)]
    assert records_since(hall.home, hall.order, 0) == 2


@pytest.mark.parametrize(("one", "other"), [("/#/e/1", "/#!/e/1/"), ("/e/oak-trio", "/e/oak-trio#tickets"),
                                            ("/e/oak-trio", "/e/oak-trio#/"),
                                            ("/e/oak-trio", "/e/oak-trio?sid=9f2c4a7b1e8d4c6a9b0f3e5d7a1c2b4e"),
                                            ("/show?sid=101", "/show/?utm_source=a&sid=101")])
def test_one_link_spelled_with_an_anchor_or_a_session_is_still_one_row(hall, one, other):
    hall.read(ALL, gig(url=SITE + one))
    hall.read(MUSIC, gig(url=SITE + other))
    assert len(hall.rows("name")) == 1


# -- a ``sid`` that is a short number: the visit's on one site, the thing's on another ----------------------------------------
def test_one_thing_read_five_times_under_a_new_number_each_time_is_one_record(hall):
    for n in (5123881, 99210043, 77120934, 3318842, 1834567890):
        hall.read(ALL, gig(url=f"{OAK}?sid={n}"))
    assert hall.rows("url") == [(f"{OAK}?sid=1834567890",)] and records_since(hall.home, hall.order, 0) == 1


def test_one_number_on_every_link_of_a_page_is_the_visits(hall):
    for n in (83641275, 99120007):
        hall.read(ALL, gig(url=f"{OAK}?sid={n}"), gig("Ash Band", f"{SITE}/e/ash?sid={n}"))
    assert len(hall.rows("name")) == 2 and records_since(hall.home, hall.order, 0) == 2


def test_two_names_each_read_alone_stay_two_when_only_the_link_is_required(home, policy):
    s = Site(home, policy, GIGS.replace("name: {type: str, required: true}", "name: {type: str}"))
    s.read(ALL, gig(url=f"{SITE}/show?sid=101"))
    s.read(MUSIC, gig("Ash Band", f"{SITE}/show?sid=102"))
    assert s.rows("name") == [("Ash Band",), ("Oak Trio",)]
    s.conn.close()


def test_two_of_one_name_each_alone_under_a_short_number_stay_two(hall):
    hall.read(ALL, gig(url=f"{SITE}/shop?sid=4"))
    hall.read(MUSIC, gig(url=f"{SITE}/shop?sid=9"))
    assert len(hall.rows("name")) == 2


def test_two_numbers_on_one_page_name_two_things_and_one_read_alone_adds_no_row(hall):
    one, other = f"{SITE}/show?sid=4100231", f"{SITE}/show?sid=4100977"
    hall.read(ALL, gig(url=one), gig(url=other))
    hall.read(MUSIC, gig(url=other))
    assert hall.rows("url") == [(one,), (other,)]
    assert records_since(hall.home, hall.order, 0) == 3  # the page that shows one number cannot say what it is


@pytest.mark.parametrize("first", (4100231, 410023100, 1834567890))
def test_a_weekly_thing_under_a_long_number_per_day_is_a_row_each_and_one_day_read_again_is_one(hall, first):
    days = ("2027-03-01", "2027-03-08", "2027-03-15", "2027-03-22")
    for n, day in enumerate(days):    # each day on its own page, alone, so nothing shows that the number is the thing's
        hall.read(f"{SITE}/event?sid={first + n}", gig("Quiz Night", f"{SITE}/event?sid={first + n}", starts=day))
    assert hall.rows("starts") == [(d,) for d in days] and records_since(hall.home, hall.order, 0) == 4
    hall.read(MUSIC, gig("Quiz Night", f"{SITE}/event?sid=99120007", starts=days[0]))    # the same day, under a visit's number
    assert hall.rows("starts") == [(d,) for d in days] and records_since(hall.home, hall.order, 0) == 4


# -- what the manual says about days, records an older version kept, and going back to one -------------------------------------
JUNE = ("2027-06-10", "2027-06-17")


def stored(hall):
    """Main's explorer records as they stand: id, attrs, last read."""
    return [tuple(r) for r in hall.conn.execute("SELECT id, attrs, last_seen_at FROM items WHERE source='explorer' ORDER BY id")]


def test_a_day_that_moves_on_a_page_with_several_is_added_and_the_old_one_stays(hall):
    hall.read(ALL, *(gig(starts=d) for d in JUNE))
    hall.read(ALL, gig(starts=JUNE[0]), gig(starts="2027-06-24"))
    assert hall.rows("starts") == [(JUNE[0],), (JUNE[1],), ("2027-06-24",)]
    assert records_since(hall.home, hall.order, 0) == 3


def test_two_pages_with_another_day_each_make_one_record(hall):
    hall.read(ALL, gig(starts=JUNE[0]))
    hall.read(MUSIC, gig(starts=JUNE[1]))
    assert hall.rows("starts") == [(JUNE[1],)]


def test_the_record_an_older_version_kept_for_several_days_is_folded_into_its_day(hall, monkeypatch):
    with monkeypatch.context() as old:   # before each day was a record of its own, the last day of a page replaced the others
        old.setattr(reach_orders, "starts_apart", lambda order, records, *_: [""] * len(records))
        hall.read(ALL, *(gig(starts=d) for d in JUNE))
    assert hall.rows("starts") == [(JUNE[1],)]
    hall.read(ALL, *(gig(starts=d) for d in JUNE))
    assert len(stored(hall)) == 3 and hall.rows("starts") == [(d,) for d in JUNE]
    assert records_since(hall.home, hall.order, 0) == 3   # one more than the rows, while the old hand-off line is kept


@pytest.mark.parametrize(("path", "kept"), [("/#/e/1", 2), ("/show?sid=101", 2), ("/show?sid=83641275", 1)])
def test_a_record_kept_under_a_link_without_its_route_or_sid_shows_once_after_the_next_read(hall, monkeypatch, path, kept):
    with monkeypatch.context() as old:   # the id an older version gave: the link without them
        old.setattr(handoff, "_same_link", lambda value, *_: handoff.canonical(value))
        hall.read(ALL, gig(url=SITE + path))
    hall.read(ALL, gig(url=SITE + path))
    assert len(stored(hall)) == kept and hall.rows("url") == [(SITE + path,)]


def test_the_join_changes_nothing_stored_so_taking_it_away_shows_every_record_again(hall, monkeypatch):
    hall.read(ALL, gig())
    hall.read(MUSIC, gig(url=OAK + "/", place="Main hall"))
    before = stored(hall)
    assert hall.rows("name") == [("Oak Trio",)] and stored(hall) == before
    monkeypatch.setattr(results, "_one_row_a_thing", lambda conn, order, mine: mine)
    assert hall.rows("name") == [("Oak Trio",)] * 2 and stored(hall) == before


def test_an_older_version_reads_on_beside_the_days_already_kept(hall, monkeypatch):
    hall.read(ALL, *(gig(starts=d) for d in JUNE))
    monkeypatch.setattr(reach_orders, "starts_apart", lambda order, records, *_: [""] * len(records))
    monkeypatch.setattr(results, "_one_row_a_thing", lambda conn, order, mine: mine)
    hall.read(ALL, *(gig(starts=d) for d in JUNE))
    assert hall.rows("starts") == [(JUNE[0],), (JUNE[1],), (JUNE[1],)]   # both days stay, and the last one is there twice


def test_branches_on_one_careers_page_stay_apart_when_the_order_requires_the_town(home, policy):
    s = needs(policy, home, "place")
    s.read(ALL, gig("Line cook", f"{SITE}/careers", place="Oslo"))
    s.read(MUSIC, gig("Line cook", f"{SITE}/careers/", place="Bergen"))
    assert s.rows("place") == [("Bergen",), ("Oslo",)]
    s.conn.close()
