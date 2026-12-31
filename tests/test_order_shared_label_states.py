# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A price and a status under one label, yes/no words beside a place, very long cells, two labels that mean the same, and a number with a comma in an
order that is too large to say which fields are numbers."""
from __future__ import annotations

import time

import pytest
from test_order_private_people import WALK, order, read

from ninshubur import orderwords
from ninshubur.explorer.extract import SHOWN_ROOM, sent_how, sent_size
from ninshubur.explorer.parts import cut
from ninshubur.explorer.reach.orders import read_fields
from ninshubur.orders import OrderError

ENUM = {"type": "enum", "values": ["Sold", "Reserved", "Available"]}
TEXT = {"type": "str"}


def one(fields, cell, **structured):
    [rec] = read(order(fields, **structured), f"<h1>Night walk</h1><dl><dt>Offer</dt><dd>{cell}</dd></dl>", WALK)
    return {k: v for k, v in rec.items() if k != "name"}


def offer(status, cell, name="status"):
    return one({"price": {"type": "money"}, name: status}, cell, labels={"price": ["Offer"], name: ["Offer"]})


# --- a price and a status -----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("status", [ENUM, TEXT])
@pytest.mark.parametrize("cell, price, said", [
    ("£450, Sold", True, "Sold"), ("Sold, £450", True, "Sold"), ("£450 (Sold)", True, "Sold"), ("£450 - Reserved", True, "Reserved"),
    ("£450, Available", True, "Available"), ("Sold", False, "Sold"), ("£450", True, None),
    ("£450, sold to Ana Novak", True, None), ("£450, not sold", True, None),
])
def test_a_status_beside_a_price_is_read(status, cell, price, said):
    got = offer(status, cell)
    assert ("price" in got, got.get("status")) == (price, said)


@pytest.mark.parametrize("cell", ["£450, available from Ana Novak", "£450 (Ana available)", "£450, verfügbar bei Petra Vogel", "£450, доступно у Анны",
                                  "£450, Available Ana", "£450, Sold, Ana", "£450, sold, Summer Brown", "available from Ana Novak"])
def test_a_name_beside_a_state_is_never_kept(cell):
    assert "status" not in offer(TEXT, cell)


@pytest.mark.parametrize("state", ["Sold out", "Not available", "verfügbar", "Доступно", "Reserved", "Free"])
def test_the_state_s_own_words_are_kept(state):
    assert offer(TEXT, f"£450, {state}")["status"] == state


def test_an_enum_of_any_name_takes_the_state_and_only_one_of_its_values():
    assert offer(ENUM, "£450, Sold", "offered_as")["offered_as"] == "Sold"
    assert "offered_as" not in offer(ENUM, "£450, Withdrawn", "offered_as")


def test_an_enum_takes_its_value_in_other_letters_when_only_one_fits():
    small = {"type": "enum", "values": ["sold", "available"]}
    assert offer(small, "£450, Sold")["status"] == "sold" and offer(small, "SOLD") == {"status": "sold"}
    assert "status" not in offer({"type": "enum", "values": ["sold", "SOLD"]}, "£450, Sold")


def test_a_place_never_takes_the_state():
    assert "hall" not in offer(TEXT, "£450, Sold", "hall")


@pytest.mark.parametrize("status", [ENUM, TEXT])
def test_the_words_an_order_leaves_out_find_the_sold_rows(status):
    o = order({"price": {"type": "money"}, "status": status}, labels={"price": ["Offer"], "status": ["Offer"]})
    rows = "".join(f"<tr><td>{n} kayak</td><td>{c}</td></tr>" for n, c in (("Elm", "£450, Sold"), ("Oak", "£300, Available"), ("Ash", "Sold")))
    got = read(o, f"<table><tr><th>Name</th><th>Offer</th></tr>{rows}</table>")
    stay, _ = orderwords.split({"status": ["sold"]}, [{"fields": r} for r in got])
    assert [r["fields"]["name"] for r in stay] == ["Oak kayak"]


def test_a_text_that_can_never_say_sold_is_refused_in_leave_out():
    import yaml

    from ninshubur.orders import parse, render
    o = order({"price": {"type": "money"}, "remark": TEXT}, labels={"price": ["Offer"], "remark": ["Offer"]})
    data = yaml.safe_load(render(o))
    assert parse(yaml.safe_dump({**data, "leave_out": {"remark": ["Carrow"]}})).leave_out
    with pytest.raises(OrderError, match="'sold' is never read"):
        parse(yaml.safe_dump({**data, "leave_out": {"remark": ["Carrow", "sold"]}}))


# --- yes/no words are no place ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cell", ["Included, £5", "£5, Not included", "£5, required", "£5, Yes", "£5, Dogs allowed", "£5, Enthalten", "£5, Nicht erlaubt"])
def test_a_yes_or_no_word_beside_a_price_is_no_place(cell):
    assert "room" not in offer(TEXT, cell, "room")


@pytest.mark.parametrize("cell", ["Included - Extra", "Required - Optional", "Allowed - Forbidden", "Yes - No"])
def test_yes_or_no_words_are_no_ends_of_a_way(cell):
    fields = {"start_from": TEXT, "goal": TEXT}
    assert one(fields, cell, labels={"start_from": ["Offer"], "goal": ["Offer"]}, parts={"start_from": "before", "goal": "after"}) == {}


def test_a_required_time_names_no_hall():
    got = one({"doors": TEXT, "hall": TEXT}, "09:40, Required", labels={"doors": ["Offer"], "hall": ["Offer"]}, parts={"doors": "time"})
    assert got == {"doors": "09:40"}


# --- long cells -----------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("value", ["1" * 500, "1 " * 249 + "£", "1," * 250, "£" + "1.1" * 160])
def test_a_long_run_of_digits_costs_no_time(value):
    start = time.perf_counter()
    for part, other in (("amount", "rest"), ("rest", "number"), ("time", "rest"), ("before", "after")):
        assert cut(value, "hall", part, other) == ""
    assert time.perf_counter() - start < 0.02


# --- two labels that mean the same ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("one_way, other", [("Places", "Town"), ("Price", "Cost"), ("Where", "Venue")])
def test_two_labels_with_one_meaning_are_not_shared_in_silence(one_way, other):
    with pytest.raises(OrderError, match="mean the same to the page reader"):
        order({"places": {"type": "int"}, "town": TEXT}, labels={"places": [one_way], "town": [other]})


@pytest.mark.parametrize("one_way, other", [("Seats", "Town"), ("Starts", "start:"), ("Venue", "VENUE")])
def test_other_labels_are_taken(one_way, other):
    assert order({"places": {"type": "int"}, "town": TEXT}, labels={"places": [one_way], "town": [other]})


# --- the comma in a large order -------------------------------------------------------------------------------------------------------
def large(words, **more):
    fields = {"distance_m": {"type": "int"}, "climb_m": {"type": "int"}, **{f"note_{i}": TEXT for i in range(5)}}
    return order(fields, labels={"distance_m": ["Длина"], "climb_m": ["Подъём"], **{f"note_{i}": [f"Заметка {i} " + "д" * words] for i in range(5)}})


@pytest.mark.parametrize("words", range(0, 21, 2))
@pytest.mark.parametrize("cell", ["3,418 м", "3,418", "3,418 m"])
def test_a_comma_before_three_digits_is_never_read_as_thousands_on_a_comma_page(words, cell):
    try:
        o = large(words)
    except OrderError:
        return   # the labels don't fit at all: refused with its reason
    page = f"<h1>Night walk</h1><dl><dt>Длина</dt><dd>{cell}</dd><dt>Подъём</dt><dd>12,5 км</dd></dl>"
    [rec] = read(o, page, WALK, "ru")
    assert "distance_m" not in rec


def test_an_order_whose_number_names_do_not_fit_leaves_such_a_number_empty():
    o = next(o for n in range(21) if "numbers" not in sent_how((o := large(n)).how, o.fields)["structured"])
    assert sent_size(o.how, o.fields) <= SHOWN_ROOM
    assert read_fields(o, {"distance_m": "3,418 m", "climb_m": "3.418 m"})[0] == {}
    assert read_fields(o, {"distance_m": "1,234,567 m", "climb_m": "418 m"})[0] == {"distance_m": 1234567, "climb_m": 418}


def test_a_small_order_still_reads_thousands_with_a_comma():
    assert read_fields(order({"seats": {"type": "int"}}), {"seats": "3,418 seats"})[0] == {"seats": 3418}
