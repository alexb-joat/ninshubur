# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A conference that moves is one record with the new date; another edition, or another city, is another record."""
from __future__ import annotations

from datetime import UTC, datetime

from ninshubur.db import one, rows, uj
from ninshubur.items import item_uid
from tests.conftest import Env, trust, write_config

HOST = "raw.githubusercontent.com"
DAY = 86400


def ts(day: str) -> float:
    return datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp()


def conf(start: str, name="PyFest", city="Porto", url="https://pyfest.example/", **more) -> dict:
    return {"name": name, "url": url, "startDate": start, "city": city, "country": "Portugal", **more}


OTHER = conf("2026-11-20", name="Other Days", city="Oslo", url="https://other.example/")


class Lists:
    """confs.tech as a dict of files; the tests' clock starts on 12 October 2026."""

    def __init__(self, home, **files):
        self.answers = {}
        routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}}
        for name in files:
            topic, year = name.split("_")
            routes[HOST, f"/tech-conferences/conference-data/main/conferences/{year}/{topic}.json"] = self.answers[name] = {}
        topics, years = zip(*(n.split("_") for n in files), strict=True)
        write_config(home, {"confs": {"adapter": "confs_tech", "params": {"years": sorted(set(years), reverse=True),
                                                                          "topics": list(dict.fromkeys(topics))},
                                      "trust": trust(1, "confs_tech.v1", "text/plain|application/json")}})
        self.env = Env(home, routes)
        self.read(**files)

    def read(self, **files):
        for name, body in files.items():
            self.answers[name]["body"] = body
        self.env.run_once()
        self.env.clock.advance(8 * DAY)

    def stored(self, name="PyFest") -> list[tuple]:
        return [(datetime.fromtimestamp(r["at"], UTC).date().isoformat(), uj(r["attrs"]).get("city"), r["gone_at"] is not None)
                for r in rows(self.env.conn, "SELECT d.at, i.attrs, i.gone_at FROM items i JOIN item_dates d ON d.item_id=i.id "
                                             "AND d.kind='event_start' WHERE i.title=? ORDER BY d.at, i.id", (name,))]


def test_a_conference_that_moves_is_one_record_with_the_new_dates(home):
    c = Lists(home, python_2026=[conf("2026-12-10", cfpEndDate="2026-11-20"), OTHER])
    before = one(c.env.conn, "SELECT id, uid, first_seen_at FROM items WHERE title='PyFest'")
    for _ in range(2):  # and it stays one at the next reading
        c.read(python_2026=[conf("2027-01-14", cfpEndDate="2026-12-15"), OTHER])
        assert c.stored() == [("2027-01-14", "Porto", False)]
    after = one(c.env.conn, "SELECT id, uid, first_seen_at FROM items WHERE title='PyFest'")
    assert after == before  # what was decided about it stays with it
    dates = rows(c.env.conn, "SELECT kind, at FROM item_dates WHERE item_id=? ORDER BY kind", (after["id"],))
    assert [(d["kind"], d["at"]) for d in dates] == [("cfp_deadline", ts("2026-12-15")), ("event_start", ts("2027-01-14"))]
    old = one(c.env.conn, "SELECT old FROM item_changes WHERE item_id=? AND field='dates'", (after["id"],))
    assert uj(old["old"])["event_start"][0] == ts("2026-12-10")
    c.read(python_2026=[conf("2026-12-10"), OTHER])  # and back
    assert c.stored() == [("2026-12-10", "Porto", False)]


def test_it_may_stand_in_two_lists_and_move_into_next_years(home):
    old, new = conf("2026-12-10"), conf("2027-01-14")
    c = Lists(home, python_2026=[old, OTHER], general_2026=[old, OTHER], python_2027=[], general_2027=[])
    assert c.stored() == [("2026-12-10", "Porto", False)]
    c.read(python_2026=[OTHER], general_2026=[OTHER], python_2027=[new], general_2027=[new])
    assert c.stored() == [("2027-01-14", "Porto", False)]


def test_two_years_of_a_conference_stay_two(home):
    c = Lists(home, python_2026=[conf("2026-11-10"), OTHER], python_2027=[])
    c.read(python_2027=[conf("2027-03-20")])  # four months later, but the first one still stands
    assert [s[0] for s in c.stored()] == ["2026-11-10", "2027-03-20"]
    c.read(python_2026=[OTHER], python_2027=[conf("2027-03-20")])  # the first one is dropped later: still two
    assert c.stored() == [("2026-11-10", "Porto", True), ("2027-03-20", "Porto", False)]


def test_the_next_edition_in_place_of_the_last_one_is_another_record(home):
    c = Lists(home, python_2026=[conf("2026-10-14", endDate="2026-10-15"), conf("2026-12-10", name="Far", url="https://far.example/"), OTHER])
    c.read()
    c.read()
    c.read(python_2026=[conf("2027-02-10"), conf("2027-12-09", name="Far", url="https://far.example/"), OTHER])
    assert [s[0] for s in c.stored()] == ["2026-10-14", "2027-02-10"]  # it had taken place
    assert [s[0] for s in c.stored("Far")] == ["2026-12-10", "2027-12-09"]  # a year on


def test_one_name_in_two_cities_is_two_records(home):
    porto, oslo = conf("2026-12-10", url="https://porto.example/"), conf("2026-12-10", city="Oslo", url="https://oslo.example/")
    c = Lists(home, python_2026=[porto, oslo])
    c.read(python_2026=[oslo, porto])
    assert [s[1] for s in c.stored()] == ["Porto", "Oslo"]
    c.read(python_2026=[porto, {**oslo, "startDate": "2026-12-17"}])
    assert c.stored() == [("2026-12-10", "Porto", False), ("2026-12-17", "Oslo", False)]


def test_two_new_dates_for_one_old_one_are_not_guessed(home):
    c = Lists(home, python_2026=[conf("2026-12-10"), OTHER])
    c.read(python_2026=[conf("2026-12-12"), conf("2026-12-19"), OTHER])
    assert c.stored() == [("2026-12-10", "Porto", True), ("2026-12-12", "Porto", False), ("2026-12-19", "Porto", False)]


def test_a_list_that_came_back_empty_or_damaged_moves_and_drops_nothing(home):
    c = Lists(home, python_2026=[conf("2026-12-10"), OTHER])
    for body in ([], "<html>", {}, [{**OTHER, "startDate": "someday"}, OTHER]):
        c.read(python_2026=body)
        assert c.stored() == [("2026-12-10", "Porto", False)], body


def test_records_of_an_earlier_version_are_found_again(home):
    c = Lists(home, python_2026=[conf("2026-12-10"), OTHER])
    assert one(c.env.conn, "SELECT uid FROM items WHERE title='PyFest'")["uid"] == item_uid("confs", f"PyFest|{int(ts('2026-12-10'))}")
    c.env.conn.execute("UPDATE items SET attrs=json_remove(attrs, '$.lists')")
    c.read(python_2026=[conf("2027-01-14"), OTHER])
    assert c.stored() == [("2027-01-14", "Porto", False)]


def test_a_city_told_later_makes_no_second_record(home):
    bare = {k: v for k, v in conf("2026-12-10").items() if k != "city"}
    c = Lists(home, python_2026=[bare, OTHER])
    c.read(python_2026=[conf("2026-12-10", url="https://pyfest.example/2026"), OTHER])
    assert c.stored() == [("2026-12-10", "Porto", False)]


def test_a_list_that_repeats_the_old_date_does_not_move_it_back(home):
    old, new = conf("2026-12-10"), conf("2026-12-17", city="Lisbon")
    c = Lists(home, python_2026=[old, OTHER], general_2026=[old, OTHER])
    c.read(python_2026=[new, OTHER])
    for n in range(3):  # other entries come and go, in both lists
        more = conf("2026-12-01", name="More Days", city=f"T{n}", url=f"https://more{n}.example/")
        c.read(general_2026=[old, OTHER, more], **({"python_2026": [new, OTHER, more]} if n else {}))
        assert c.stored() == [("2026-12-17", "Lisbon", False)]
    c.read(general_2026=[conf("2026-12-21", city="Lisbon"), OTHER])  # now it says something new
    assert c.stored() == [("2026-12-21", "Lisbon", False)]


def test_an_old_row_that_cannot_be_read_is_not_a_move(home):
    more = [conf("2026-12-01", name=f"X{i}", url=f"https://x{i}.example/") for i in range(8)]
    c = Lists(home, python_2026=[conf("2026-11-25"), conf("2026-12-02", name="Far"), OTHER, *more])
    c.read(python_2026=[conf("25 Nov or so"), conf("2026-12-20"), conf("2026-12-09", name="Far"), OTHER, *more])
    assert c.stored() == [("2026-11-25", "Porto", False), ("2026-12-20", "Porto", False)]
    assert c.stored("Far") == [("2026-12-09", "Porto", False)]  # another conference may still move
    c.read(python_2026=[{**conf("2026-12-02"), "name": None}, conf("2026-12-16", name="Far"), OTHER, *more])
    assert [s[0] for s in c.stored("Far")] == ["2026-12-09", "2026-12-16"]  # a row without a name could be anyone's


def test_the_only_entry_of_its_list_moves_into_next_years(home):
    c = Lists(home, python_2026=[conf("2026-12-10")], python_2027=[])
    c.read(python_2026=[])
    assert c.stored() == [("2026-12-10", "Porto", False)]  # an empty list alone ends nothing
    c.read(python_2027=[conf("2027-01-14")])
    assert c.stored() == [("2027-01-14", "Porto", False)]


def test_an_edition_eleven_months_later_in_the_same_year_is_another_record(home):
    c = Lists(home, python_2027=[conf("2027-01-12"), OTHER])
    c.read(python_2027=[conf("2027-12-15"), OTHER])
    assert c.stored() == [("2027-01-12", "Porto", True), ("2027-12-15", "Porto", False)]


def test_the_last_list_that_has_the_event_decides(home):
    old, new = conf("2026-12-10", cfpEndDate="2026-11-20"), conf("2026-12-17", city="Lisbon")
    c = Lists(home, python_2026=[old, OTHER], general_2026=[old, OTHER])
    c.read(python_2026=[{**old, "startDate": "2026-12-17"}, OTHER])
    c.read(python_2026=[new, OTHER])
    c.read(python_2026=[OTHER])  # the list that moved it has it no more
    for closes in ("2026-12-01", "2026-12-03"):
        c.read(general_2026=[{**old, "cfpEndDate": closes}, OTHER])
        assert c.stored() == [("2026-12-10", "Porto", False)]
        assert [r["at"] for r in rows(c.env.conn, "SELECT at FROM item_dates WHERE kind='cfp_deadline'")] == [ts(closes)]


def test_a_list_read_before_the_other_one_dropped_the_event_is_read_once_more(home):
    """In one visit "general" is read first, while "python" still has the new date; then "python" drops the event."""
    old, new = conf("2026-12-10", cfpEndDate="2026-11-20"), conf("2026-12-17", cfpEndDate="2026-11-20")
    c = Lists(home, general_2026=[old, OTHER], python_2026=[old, OTHER])
    c.read(python_2026=[new, OTHER])
    c.read(general_2026=[{**old, "cfpEndDate": "2026-12-01"}, OTHER], python_2026=[OTHER])
    asked = one(c.env.conn, "SELECT COUNT(*) AS n FROM fetches")["n"]
    c.read()  # neither file changed
    assert c.stored() == [("2026-12-10", "Porto", False)]
    assert [r["at"] for r in rows(c.env.conn, "SELECT at FROM item_dates WHERE kind='cfp_deadline'")] == [ts("2026-12-01")]
    assert one(c.env.conn, "SELECT COUNT(*) AS n FROM fetches")["n"] == asked + 2  # each list once, as at any visit
    before = rows(c.env.conn, "SELECT key, read_by FROM fetch_state")
    c.read()
    assert all(r["read_by"] for r in before) and c.stored() == [("2026-12-10", "Porto", False)]
