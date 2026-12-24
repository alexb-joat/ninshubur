# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A yes or no said by meaning (``explorer/yesno``), and the words an order names for it (``means_yes``, ``means_no``)."""
from __future__ import annotations

import pytest
import yaml
from yes_no_cells import cells

from ninshubur import orders
from ninshubur.explorer.reach.orders import read_fields


def _order(name: str = "parking", label: str = "", **spec) -> orders.Order:
    d = {"id": "meaning", "title": "Meaning", "question": "Is there parking?", "state": "draft",
         "fields": {"name": {"type": "str", "required": True}, name: {"type": "bool", **spec}},
         "where": {"sites": ["meaning.example"]}, "much": {"pages_per_day": 1, "budget_share": 0.1}}
    if label:
        d["how"] = {"structured": {"types": ["Thing"], "labels": {name: [label]}}}
    return orders.parse(yaml.safe_dump(d, allow_unicode=True))


@pytest.mark.parametrize("name, label, text, answer", list(cells()))
def test_a_cell_says_yes_or_no_by_its_meaning_or_stays_empty(name, label, text, answer):
    assert read_fields(_order(name, label), {name: text})[0].get(name) is answer


OWN = {"means_yes": ["Garage", "Private car park", "Free of charge"], "means_no": ["Street only", "Members only", "Yes, members"]}


@pytest.mark.parametrize("text, answer", [
    ("Garage", True), ("garage.", True), ("Private  Car Park", True), ("Garage, behind the house", True), ("Garage (20 spaces)", True),
    ("Free of charge", True), ("Street only", False), ("Street only - sorry", False), ("Members only", False), ("Yes, members", False),
    ("Garage, but not on Sundays", None), ("Garage, on request", None), ("Garage or street only", None), ("Garages nearby", None),
    ("A garage", None), ("Garage, street only", None), ("Yes", True), ("No", False), ("Available", True),
])
def test_the_words_an_order_names_count_whole_or_before_a_harmless_remark(text, answer):
    assert read_fields(_order(**OWN), {"parking": text})[0].get("parking") is answer


@pytest.mark.parametrize("spec, said", [
    ({"means_yes": ["Garage"], "means_no": ["garage."]}, "in both means_yes and means_no"),
    ({"means_yes": "Garage"}, "must list 1 to 20"),
    ({"means_yes": []}, "must list 1 to 20"),
    ({"means_no": [True]}, "put quotes"),
    ({"means_no": ["..."]}, "put quotes"),
    ({"means_no": ["x" * 61]}, "put quotes"),
])
def test_an_order_with_words_that_can_not_work_is_refused(spec, said):
    with pytest.raises(orders.OrderError, match=said):
        _order(**spec)


def test_the_words_belong_to_bool_fields_only():
    d = _order().to_data()
    d["fields"]["name"]["means_yes"] = ["Garage"]
    with pytest.raises(orders.OrderError, match="type bool only"):
        orders.parse(yaml.safe_dump(d))


def test_the_words_are_kept_in_the_file_and_changed_with_order_edit():
    order = orders.edited(_order(), ["fields.parking.means_yes=Garage, Private car park", "fields.parking.means_no=[Street only]"])
    assert order.fields["parking"]["means_yes"] == ["Garage", "Private car park"]
    assert orders.parse(orders.render(order)).fields == order.fields
    assert "means_yes" not in orders.edited(order, ["fields.parking.means_yes="]).fields["parking"]
    with pytest.raises(orders.OrderError, match="in both"):
        orders.edited(order, ["fields.parking.means_no=Garage"])
