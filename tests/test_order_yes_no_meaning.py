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
    ("Garage", True), ("garage.", True), ("Private  Car Park", True), ("Garage, behind the house", None), ("Garage (20 spaces)", True),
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


@pytest.mark.parametrize("label, text", [
    ("Interdiction de fumer", "Autorisé"), ("Prohibición de fumar", "Permitido"), ("Divieto di fumo", "Consentito"),
    ("Rookverbod", "Toegestaan"), ("Rökförbud", "Tillåtet"), ("Rygeforbud", "Tilladt"), ("Røykeforbud", "Tillatt"),
    ("Zakaz palenia", "Dozwolone"), ("Zabrana pušenja", "Dozvoljeno"), ("Запрет курения", "Разрешено"), ("Rauchverbot", "Erlaubt"),
    ("Prohibits dogs", "Allowed"), ("Nonsmoking", "Not allowed"),
])
def test_a_label_of_a_ban_in_any_language_gets_no_word_of_meaning(label, text):
    assert read_fields(_order("smoking", label), {"smoking": text})[0].get("smoking") is None


@pytest.mark.parametrize("name, label, text", [
    ("baby_cot", "", "Baby allowed"), ("car_charger", "", "Car allowed"), ("pool_towels", "", "Pool available"),
    ("bike_rental", "", "Bike not allowed"), ("fires", "Camp fire", "Fire not allowed"),
])
def test_a_part_of_the_name_names_another_thing(name, label, text):
    assert read_fields(_order(name, label), {name: text})[0].get(name) is None


@pytest.mark.parametrize("name, label, text", [
    ("parking_allowed", "", "Forbidden, visitors only"), ("parking", "", "Not allowed, residents only"),
    ("parking", "", "Not available, guests only"), ("fee", "Anmeldegebühr", "Inbegriffen"), ("admission", "", "Included"),
    ("tuition", "", "Included"), ("rent", "", "Included"), ("toll", "", "Included"), ("restrictions", "", "Allowed"),
])
def test_a_ban_for_some_and_an_included_fee_say_nothing(name, label, text):
    assert read_fields(_order(name, label), {name: text})[0].get(name) is None


@pytest.mark.parametrize("text", ["Garage, demolished", "Garage, rented out", "Garage, gone", "Garage (neighbour's)", "Garage, from 22:00"])
def test_an_order_s_own_word_stands_before_the_same_few_remarks(text):
    assert read_fields(_order(**OWN), {"parking": text})[0].get("parking") is None


@pytest.mark.parametrize("words", [["On"], "Off"])
def test_an_unquoted_on_or_off_is_refused_with_the_reason(words):
    spec = yaml.safe_load(f"means_yes: {words if isinstance(words, str) else '[' + words[0] + ']'}")
    with pytest.raises(orders.OrderError, match="true or false; put quotes"):
        _order(**spec)


@pytest.mark.parametrize("label, text", [
    ("Levy", "Included"), ("Toeslag", "Included"), ("Gebyrer", "Included"), ("Vetado fumar", "Allowed"), ("Drone moratorium", "Allowed"),
    ("", "Included"), ("", "Allowed"), ("", "Permitted"), ("", "Forbidden"), ("", "Not allowed"), ("", "Not included"), ("", "Required"),
    ("Curfew", "Not allowed"), ("Parking suspension", "None"), ("Fire restrictions", "None"), ("Parkbeschränkung", "Keine"),
    ("", "Not available, on a lead"),
])
def test_a_plain_thing_reads_only_whether_it_is_available_or_none(label, text):
    assert read_fields(_order("smoking", label), {"smoking": text})[0].get("smoking") is None


@pytest.mark.parametrize("name, label, text, answer", [
    ("parking", "", "Available", True), ("parking", "", "Not available", False), ("parking", "", "None", False),
    ("parking", "Parking", "None", False), ("smoking", "Smoking allowed", "Forbidden", False), ("lunch", "Lunch included", "Included", True),
])
def test_a_plain_thing_and_a_label_that_asks(name, label, text, answer):
    assert read_fields(_order(name, label), {name: text})[0].get(name) is answer


def test_an_order_s_own_words_give_a_plain_thing_included():
    order = _order("projector", means_yes=["Included"], means_no=["Not included"])
    assert read_fields(order, {"projector": "Included"})[0]["projector"] is True
    assert read_fields(order, {"projector": "Not included"})[0]["projector"] is False


@pytest.mark.parametrize("name, label, text", [
    ("breakfast", "Supplément", "Aucun"), ("parking", "Parkgebühr", "Keine"), ("parking", "Frais de parking", "Aucun"),
    ("breakfast", "Aufpreis", "Keiner"), ("breakfast", "Meerprijs", "Geen"), ("dogs", "Leinenpflicht", "Keine"),
    ("booking", "Stornierung", "Nicht verfügbar"), ("parking", "Parking fee", "None"), ("parking", "Parking fee", "Not available"),
])
def test_none_of_a_price_or_of_another_thing_does_not_deny_the_field(name, label, text):
    assert read_fields(_order(name, label), {name: text})[0].get(name) is None


@pytest.mark.parametrize("name, label, text", [
    ("parking", "", "None"), ("parking", "Parking", "Not available"), ("parking", "Car parking", "Not available"),
    ("fee", "Gebühr", "Keine"), ("deposit", "Kaution", "None"), ("permit_required", "Permit needed", "None"),
])
def test_none_still_denies_the_field_its_label_names(name, label, text):
    assert read_fields(_order(name, label), {name: text})[0].get(name) is False
