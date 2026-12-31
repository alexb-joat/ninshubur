# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The strict typed read of an order's mapped values (explorer/reach/orders.py::typed_fields): a page gives text, so an int, float or
bool field is filled only from a string that reads cleanly; anything else is left out, never guessed. The hand-off reader (G57) still
coerces nothing. A number with a unit or a remark has its own tests (test_order_value_numbers.py)."""
from __future__ import annotations

import json

import pytest
import yaml

from ninshubur import orders, schemas
from ninshubur.explorer.handoff import Writer
from ninshubur.explorer.reach import orders as reach_orders
from ninshubur.explorer.reach.orders import one_page_records, read_fields, typed_fields
from tests.conftest import NOW

ORDER = {"id": "seats", "title": "Seats", "question": "How many seats and at what price?", "state": "running",
         "fields": {"name": {"type": "str", "required": True}, "price": {"type": "float"}, "seats": {"type": "int"},
                    "free": {"type": "bool"}, "total": {"type": "float", "required": True}},
         "where": {"sites": ["shelf.example"]},
         "how": {"structured": {"types": ["Event"], "map": {"name": "name", "price": "offers.price", "seats": "capacity",
                                                            "free": "isAccessibleForFree", "total": "offers.total"}}},
         "much": {"pages_per_day": 5, "budget_share": 0.1}}


def make() -> orders.Order:
    return orders.parse(yaml.safe_dump(ORDER, sort_keys=False))


def one(**fields) -> dict:
    return typed_fields(make(), fields)


@pytest.mark.parametrize("text, value", [("49.90", 49.9), ("49", 49.0), ("0", 0.0), ("-3.5", -3.5), ("0.05", 0.05)])
def test_a_float_field_reads_a_plain_decimal(text, value):
    got = one(price=text)["price"]
    assert got == value and type(got) is float


@pytest.mark.parametrize("text", ["", " 49.90", "49.90 ", "49,90", "1,049.90", "91,450", "1,234,567",
                                  "1,649", "52,520", "4,625", "1,250", "-1,250", "0,285", "1,2345", "91,45", "9,1450", "1,23,456", "+49.90", "049.90",
                                  "$49.90", "49.90 EUR", "4.9e1", "5e-05", ".5", "5.", "nan", "inf", "-inf", "0x10", "٤٩", "49.90\n", "free",
                                  "1e999", "1" + "0" * 30, "1000000000000000000000"])
def test_a_float_field_drops_what_is_not_a_plain_decimal(text):
    assert "price" not in one(price=text, name="x")


@pytest.mark.parametrize("text, value", [("12", 12), ("0", 0), ("-7", -7), ("9007199254740992", 2 ** 53),
                                         ("91,450", 91450), ("1,200", 1200), ("1,234,567", 1234567), ("-1,200", -1200), ("1,", 1), ("1,234,", 1234),
                                         ("9,007,199,254,740,992", 2 ** 53)])
def test_an_int_field_reads_whole_digits(text, value):
    got = one(seats=text)["seats"]
    assert got == value and type(got) is int


@pytest.mark.parametrize("text", ["", "12.0", "12.5", "49.90", "+12", "012", " 12", "1e3", "twelve", "9007199254740993",
                                  "-9007199254740993", "9,007,199,254,740,993", "91,45", "9,1450", "1,23,456", "1234,567", "0,123", "012,345", "000,123",
                                  ",123", "1,,234", "1, 234", "1,234.0", "1,234,56", "1.234", "1 234", "1'234", "91,450 miles", "1,٢٣٤",
                                  "1,234\n"])
def test_an_int_field_drops_what_is_not_whole_digits(text):
    assert "seats" not in one(seats=text, name="x")


def test_a_bool_field_reads_true_or_false_in_any_case():   # and a leading yes or no: test_order_value_answers.py
    for text in ("true", "True", "TRUE", "tRuE"):
        assert one(free=text)["free"] is True
    for text in ("false", "False", "FALSE"):
        assert one(free=text)["free"] is False
    for text in ("t", "f", "True.", "https://schema.org/True", "1", "0", "", " true", "true ", "on"):
        assert "free" not in one(free=text, name="x")


def test_a_value_that_is_not_a_string_is_dropped_from_a_typed_field_and_does_not_raise():
    got = one(price=["1.5"], seats=["3"], free=["true"], total=1.5, name="x")
    assert got == {"name": "x"}


def test_fields_of_other_types_and_undeclared_names_are_left_as_they_came():
    got = one(name="Tide 12", other="49.90", price="1.5")
    assert got == {"name": "Tide 12", "other": "49.90", "price": 1.5}


def test_an_order_that_declares_no_typed_field_is_untouched():
    o = orders.parse(yaml.safe_dump({**ORDER, "fields": {"name": {"type": "str", "required": True}}, "how": {"structured": {
        "types": ["Event"], "map": {"name": "name"}}}}, sort_keys=False))
    f = {"name": "x", "price": "1.5"}
    assert typed_fields(o, f) == f


def test_one_text_for_a_list_field_is_a_list_of_that_text_and_nothing_is_split():
    # schema.org writes a property with one value as that value, not as a list: a record whose list field held one text was refused whole
    d = {**ORDER, "fields": {**ORDER["fields"], "tags": {"type": "list_str"}}}
    o = orders.parse(yaml.safe_dump(d, sort_keys=False))
    assert typed_fields(o, {"tags": "red, blue"}) == {"tags": ["red, blue"]}
    assert typed_fields(o, {"tags": ["red", "blue"], "name": "x"}) == {"tags": ["red", "blue"], "name": "x"}


# Every type an order may declare but ``list_str``, each with two values the field would take one at a time.
TWO = {"str": ["Tide talk", "Reef talk"], "int": ["3", "4"], "float": ["1.5", "2.5"], "money": ["5 EUR", "£6"],
       "bool": ["true", "false"], "date": ["2026-05-04", "2026-05-05"],
       "datetime": ["2026-05-04T10:00:00Z", "2026-05-05T10:00:00Z"], "host": ["a.example", "b.example"],
       "url": ["https://shelf.example/a.jpg", "https://shelf.example/b.jpg"], "enum": ["red", "blue"]}


def with_field(kind: str, *, required: bool = False) -> orders.Order:
    spec = {"type": kind, **({"values": TWO["enum"]} if kind == "enum" else {}), **({"required": True} if required else {})}
    return orders.parse(yaml.safe_dump({**ORDER, "fields": {"name": {"type": "str", "required": True}, "one": spec}, "how": {"structured": {
        "types": ["Event"], "map": {"name": "name", "one": "about"}}}}, sort_keys=False))


def test_the_one_value_types_tested_here_are_all_the_types_but_the_list():
    assert set(TWO) == schemas._TYPES - {"list_str"}


@pytest.mark.parametrize("kind", sorted(TWO))
def test_several_values_for_a_one_value_field_are_left_out_and_none_is_picked(kind):
    o = with_field(kind)
    assert typed_fields(o, {"name": "x", "one": TWO[kind]}) == {"name": "x"}
    assert typed_fields(o, {"name": "x", "one": TWO[kind][:1]}) == {"name": "x"}      # what the parser left of a list: it may have held more
    assert "one" in typed_fields(o, {"name": "x", "one": TWO[kind][0]})


# -- through the explorer's hand-off ---------------------------------------------------------------------------------
def hand_off(home, log, fields: dict, o: orders.Order | None = None):
    o = o or make()
    writer = Writer(home, log, now=lambda: NOW)
    live = reach_orders.Running({o.id: o}, {}, {o.id: 5})
    live.on_records(writer)([{"order": "seats", "fields": fields, "site": "shelf.example", "page": "https://shelf.example/e", "stage": "trial",
                              "taint": []}])
    lines = [json.loads(x) for f in (home / "explorer" / "out").glob("*.jsonl") for x in f.read_text().splitlines()] \
        if (home / "explorer" / "out").exists() else []
    return writer, lines


class Log:
    def write(self, _record) -> None:
        pass


def test_a_record_with_typed_strings_is_written_with_typed_values(home):
    writer, [line] = hand_off(home, Log(), {"name": "Tide talk", "price": "49.90", "seats": "120", "free": "false", "total": "49.90"})
    assert writer.written == 1 and writer.refused == 0
    assert line["fields"] == {"name": "Tide talk", "price": 49.9, "seats": 120, "free": False, "total": 49.9}
    assert type(line["fields"]["seats"]) is int and type(line["fields"]["free"]) is bool


def test_a_value_that_does_not_read_is_left_out_and_the_rest_of_the_record_is_written(home):
    writer, [line] = hand_off(home, Log(), {"name": "Tide talk", "price": "free of charge", "seats": "12.5", "free": "maybe", "total": "10"})
    assert writer.written == 1 and writer.refused == 0
    assert line["fields"] == {"name": "Tide talk", "total": 10.0}


def test_a_required_typed_field_that_does_not_read_refuses_the_record_with_its_reason(home):
    writer, lines = hand_off(home, Log(), {"name": "Tide talk", "total": "EUR 10"})
    assert (writer.written, writer.refused, lines) == (0, 1, [])
    assert writer.reasons == {"missing_required_field": 1}


@pytest.mark.parametrize("kind", sorted(TWO))
def test_several_values_keep_the_record_when_the_field_is_optional_and_refuse_it_when_it_is_required(home, kind):
    rec = {"name": "Tide talk", "one": TWO[kind]}
    writer, [line] = hand_off(home, Log(), rec, with_field(kind))
    assert (writer.written, writer.refused, line["fields"]) == (1, 0, {"name": "Tide talk"})
    if kind == "money":   # an order can't require a money field (tests/test_money.py), so there is nothing to refuse
        return
    writer, lines = hand_off(home, Log(), rec, with_field(kind, required=True))
    assert (writer.written, writer.refused, len(lines)) == (0, 1, 1)      # the one line is the optional field's, above
    assert writer.reasons == {"missing_required_field": 1}


def test_the_writer_still_coerces_nothing_so_a_list_for_a_url_is_refused(home):
    writer = Writer(home, Log(), now=lambda: NOW)
    assert writer.order_record(with_field("url"), {"name": "x", "one": TWO["url"]}, site="shelf.example", page="https://shelf.example/e",
                               stage="trial") is False
    assert writer.reasons == {"wrong_field_type": 1}


def test_the_writer_still_coerces_nothing_so_a_string_for_a_float_is_refused(home):
    o = make()
    writer = Writer(home, Log(), now=lambda: NOW)
    assert writer.order_record(o, {"name": "x", "total": "49.90"}, site="shelf.example", page="https://shelf.example/e", stage="trial") is False
    assert writer.reasons == {"wrong_field_type": 1}


def test_a_record_whose_every_value_does_not_read_is_not_written_empty(home):
    # an order with no required field: "1,20" for its one float left the record with no field, and an empty record was
    # written held (every such record of a site with the same id) and counted toward the order's stop rule and yield
    d = {**ORDER, "id": "loose", "fields": {"price": {"type": "float"}, "free": {"type": "bool"}},
         "how": {"structured": {"types": ["Event"], "map": {"price": "offers.price", "free": "isAccessibleForFree"}}}}
    o = orders.parse(yaml.safe_dump(d, sort_keys=False))
    writer = Writer(home, Log(), now=lambda: NOW)
    reach_orders.Running({o.id: o}, {}, {o.id: 5}).on_records(writer)(
        [{"order": "loose", "fields": {"price": "1,20", "free": "perhaps"}, "site": "shelf.example", "page": "https://shelf.example/e",
          "stage": "trial", "taint": []}])
    assert (writer.written, writer.refused, writer.reasons) == (0, 1, {"no_field_read": 1})
    assert not (home / "explorer" / "out").exists() or not any((home / "explorer" / "out").glob("*.jsonl"))


@pytest.mark.parametrize("flag, value", [(True, True), (False, False)])
def test_a_json_ld_boolean_fills_a_bool_field_through_the_mapped_read(flag, value):
    """Review finding 8: the mapped read turned a JSON true into an empty string, so a declared bool field could be filled
    only by a page that wrote the text "true"; schema.org pages write the JSON value."""
    from ninshubur.explorer.extract import mapped
    from ninshubur.parse.htmltree import parse_html
    page = parse_html("<script type='application/ld+json'>" + json.dumps(
        {"@type": "Event", "name": "Tide talk", "isAccessibleForFree": flag, "offers": {"total": 10}}) + "</script>")
    [rec] = mapped(page, "https://shelf.example/e", make().how)
    got = typed_fields(make(), rec)
    assert got["free"] is value and got["total"] == 10.0


# -- dates, enums, sizes, and the same record twice on a page ---------------------------------------------------------------------
def order_with(**fields) -> orders.Order:
    fields = {"name": {"type": "str", "required": True}, **fields}
    return orders.parse(yaml.safe_dump({**ORDER, "fields": fields, "how": {"structured": {
        "types": ["Event"], "map": {n: n for n in fields}}}}, sort_keys=False))


@pytest.mark.parametrize("text, day", [
    ("2024-05-04", "2024-05-04"), ("20240504", "2024-05-04"), ("2024-05-04T23:30:00-05:00", "2024-05-04"),
    ("2024-05-04T00:30+02:00", "2024-05-04"), ("2024-05-04 18:00", "2024-05-04"), ("2024/05/04", "2024-05-04"),
    ("4 May 2024", "2024-05-04"), ("4th May 2024", "2024-05-04"), ("May 4, 2024", "2024-05-04"), ("Sept. 4, 2024", "2024-09-04"),
    ("Saturday, 4 May 2024", "2024-05-04"), ("Thu, 05 Oct 1911 00:00:00 +0100", "1911-10-05"), ("1874-06-01", "1874-06-01")])
def test_a_date_field_is_the_day_the_page_wrote_whatever_its_time_and_offset(text, day):
    assert read_fields(order_with(on={"type": "date"}), {"name": "x", "on": text}) == ({"name": "x", "on": day}, {})


@pytest.mark.parametrize("text", ["04/05/2024", "16.04.1921", "May 2024", "2024-05", "2024-W05", "1893", "c. 1895", "4 May 24", "4 May",
                                  "30 February 2024", "1913-02-29", "Marble 3, 2024", "Opens 4 May 2024", "2024-05-04/2024-05-06",
                                  "last week"])
def test_a_text_that_is_no_full_date_is_left_out_with_its_reason_and_never_guessed(text):
    for kind in ("date", "datetime"):
        got, left = read_fields(order_with(on={"type": kind}), {"name": "x", "on": text})
        assert got == {"name": "x"} and left["on"].startswith("not a full date")


def test_a_datetime_field_keeps_its_time_and_a_day_alone_is_that_day():
    o = order_with(at={"type": "datetime"})
    for text, want in [("2024-05-04T23:30:00-05:00", "2024-05-04T23:30:00-05:00"), ("4 May 2024", "2024-05-04")]:
        assert typed_fields(o, {"name": "x", "at": text})["at"] == want and schemas.parse_when(want) is not None


def test_an_enum_value_is_one_the_order_lists_and_a_schema_org_address_is_read_by_its_name():
    o = order_with(state={"type": "enum", "values": ["UsedCondition", "fixed"]})
    for text in ("UsedCondition", "https://schema.org/UsedCondition", "http://schema.org/UsedCondition"):
        assert typed_fields(o, {"name": "x", "state": text}) == {"name": "x", "state": "UsedCondition"}
    for text in ("https://schema.org/NewCondition", "https://other.example/UsedCondition", "used"):
        assert read_fields(o, {"name": "x", "state": text}) == ({"name": "x"}, {"state": "not one of this field's values"})
    assert typed_fields(o, {"name": "x", "state": "Fixed"}) == {"name": "x", "state": "fixed"}   # a page's capitals are no other value


def test_a_value_over_its_size_is_left_out_whole_when_optional_and_stays_to_be_refused_when_required():
    o = order_with(notes={"type": "str", "max": 20}, tags={"type": "list_str", "max_items": 2})
    got, left = read_fields(o, {"name": "x", "notes": "n" * 21, "tags": ["a", "b", "c"]})
    assert got == {"name": "x"} and left == {"notes": "longer than this field takes (20 characters)",
                                             "tags": "more than this field takes (2 items of 100 characters)"}
    assert read_fields(o, {"name": "x" * 201}) == ({"name": "x" * 201}, {})   # the writer's check refuses the record


def test_one_record_told_twice_on_a_page_is_one_with_the_fields_of_both_unless_they_differ():
    o = order_with(url={"type": "url", "required": True}, price={"type": "float"}, seats={"type": "int"})
    a = {"name": "x", "url": "https://shelf.example/x", "price": 5.0}
    b = {"name": "x", "url": "https://shelf.example/x?utm_source=list", "seats": 3}
    assert one_page_records(o, [a, b], "shelf.example") == [{**a, "seats": 3}]
    other = {**b, "price": 6.0}
    assert one_page_records(o, [a, other], "shelf.example") == [a, other]
    assert one_page_records(o, [{"name": "x"}, {"name": "x", "seats": 3}], "shelf.example") == [{"name": "x"}, {"name": "x", "seats": 3}]
