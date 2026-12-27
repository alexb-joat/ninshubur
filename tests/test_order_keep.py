# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``keep`` of an order: conditions a row has to pass to be in the table (ninshubur/orderkeep.py), from the order file to the table, the list
of left-out rows, the CSV, the sheet, the preview and the page's calls. No row may go without being counted and listed. All values invented."""
from __future__ import annotations

import json

import pytest
import yaml

from ninshubur import orderkeep, orders
from ninshubur.__main__ import main
from ninshubur.db import connect
from tests.conftest import NOW
from tests.test_order_results import put
from tests.test_web_orders import get, page  # noqa: F401 — the fixture

GRANTS = {
    "id": "small-grants", "title": "Small grants", "question": "Which small grants are open?", "state": "draft",
    "fields": {"name": {"type": "str", "required": True}, "country": {"type": "str"}, "tags": {"type": "list_str"},
               "kind": {"type": "enum", "values": ["grant", "loan"]}, "fee": {"type": "money"}, "seats": {"type": "int"},
               "deadline": {"type": "date"}, "open": {"type": "bool"}},
    "where": {"sites": ["grants.example"], "search": [], "sources": []},
    "much": {"pages_per_day": 20, "budget_share": 0.1, "look_again": "7d"},
}


def grants(keep=None) -> orders.Order:
    data = {**GRANTS, **({} if keep is None else {"keep": keep})}
    return orders.parse(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def money(amount: str, currency: str) -> dict:
    return {"amount": amount, "currency": currency}


def answer(keep: dict, cells: dict, today: orderkeep.Today | None = None) -> tuple[str, str]:
    """(answer, why) of the one condition in ``keep`` to a row with ``cells``."""
    order = grants(keep)
    (got,) = orderkeep.answers(order.keep, cells, order.fields, today or orderkeep.Today(NOW))
    return got["answer"], got.get("why", "")


# -- the order file ------------------------------------------------------------------------------------------------------
def test_an_order_takes_conditions_and_is_written_and_read_back_the_same():
    o = grants({"deadline": {"from": "today"}, "fee": {"at_most": ["5000 EUR", "4300 GBP"]}, "country": {"any_of": ["Serbia"]}})
    assert orders.parse(orders.render(o)) == o
    assert orders.with_state(o, "running").keep == orders.copy_of(o, "more-grants").keep == o.keep


@pytest.mark.parametrize("nothing", [None, {}])
def test_an_order_without_conditions_is_the_order_it_was(nothing):
    o = grants(nothing)
    assert o == grants() and "keep" not in o.to_data() and "keep" not in orders.render(o)


@pytest.mark.parametrize("keep, said", [
    ({"colour": {"any_of": ["red"]}}, "colour"),
    ({"open": {"any_of": ["yes"]}}, "open"),
    ({"seats": {"at_leest": 2}}, "at_leest"),
    ({"fee": {"at_most": "5000"}}, "amount with its currency"),
    ({"fee": {"at_most": ["5000 EUR", "6000 EUR"]}}, "twice"),
    ({"seats": {"at_least": "5,000"}}, "not a number"),
    ({"deadline": {"from": "2027-02-30"}}, "not a day"),
    ({"deadline": {"from": "2027-03-31", "until": "2027-01-01"}}, "no row could stay"),
    ({"country": {"any_of": []}}, "empty list"),
    ({"kind": {"any_of": ["gift"]}}, "not a value"),
])
def test_an_odd_condition_is_refused_with_a_plain_line(keep, said):
    with pytest.raises(orders.OrderError) as e:
        grants(keep)
    assert said in str(e.value) and "keep" in str(e.value) and "\n" not in str(e.value)


# -- the answers ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("keep, cells, got", [
    ({"deadline": {"from": "2027-03-31"}}, {"deadline": "2027-03-31"}, ("yes", "")),
    ({"deadline": {"until": "2027-03-31"}}, {"deadline": "2027-04-01"}, ("no", "")),
    ({"deadline": {"from": "today"}}, {"deadline": "2026-10-12"}, ("yes", "")),
    ({"deadline": {"from": "today"}}, {"deadline": "2026-10-01"}, ("no", "")),
    ({"deadline": {"from": "today"}}, {"deadline": None}, ("unclear", "empty")),
    ({"seats": {"at_least": 5}}, {"seats": 5}, ("yes", "")),
    ({"seats": {"at_most": 5}}, {"seats": 6}, ("no", "")),
    ({"fee": {"at_most": "5000 EUR"}}, {"fee": money("5000", "EUR")}, ("yes", "")),
    ({"fee": {"at_most": "5000 EUR"}}, {"fee": money("5001", "EUR")}, ("no", "")),
    ({"fee": {"at_most": "5000 EUR"}}, {"fee": money("9", "CHF")}, ("unclear", "in CHF")),
    ({"fee": {"at_most": "4300 GBP"}}, {"fee": money("100", "£")}, ("unclear", "in £")),
    ({"fee": {"at_most": ["4300 GBP", "4300 £"]}}, {"fee": money("100", "£")}, ("yes", "")),
    ({"country": {"any_of": ["Serbia"]}}, {"country": "Serbia or Bosnia"}, ("yes", "")),
    ({"country": {"any_of": ["Serbia"]}}, {"country": "not Serbia"}, ("unclear", "a “not” beside the word")),
    ({"kind": {"any_of": ["grant"]}}, {"kind": "loan"}, ("no", "")),
])
def test_each_rule_gives_yes_no_or_unclear(keep, cells, got):
    assert answer(keep, cells) == got


@pytest.mark.parametrize("cell", ["outside Serbia", "Outside of Serbia", "Serbia excluded", "Serbia is excluded",
                                  "all countries except Serbia", "Europe (excluding Serbia)", "Anywhere but Serbia", "Not in Serbia",
                                  "All except Russia, Belarus and Serbia", "excl. Serbia", "with the exception of Serbia",
                                  "not open to Serbia", "Anywhere other than Serbia", "Serbia is not eligible", "Serbia is ineligible"])
def test_a_text_that_sets_the_word_apart_is_unclear_and_not_a_yes(cell):
    got, why = answer({"country": {"any_of": ["Serbia"]}}, {"country": cell})
    assert got == "unclear" and why


@pytest.mark.parametrize("cell", ["Serbia (outside Belgrade too)", "Serbia, except Vojvodina", "Outside the EU. Serbia welcome",
                                  "Excluding students; Serbia", "Not only Serbia", "Serbia, but remote", "Serbia or outside",
                                  "Bosnia but also Serbia", "outside Serbia or in Serbia", "not only in Serbia", "Not just for Serbia"])
def test_the_word_stays_a_yes_when_the_exclusion_is_about_something_else(cell):
    assert answer({"country": {"any_of": ["Serbia"]}}, {"country": cell}) == ("yes", "")


def test_another_wanted_word_that_is_not_set_apart_is_a_yes():
    assert answer({"country": {"any_of": ["Serbia", "Novi Sad"]}}, {"country": "outside Serbia. Novi Sad office"}) == ("yes", "")


@pytest.mark.parametrize("word, cell", [("grant", "Grants"), ("Serbia", "Serbian residents"), ("Serbia", "Србија"),
                                        ("Serbia", "Srbija"), ("Serbia", "Worldwide"), ("full time", "Fulltime")])
def test_a_word_spelt_another_way_is_a_no_as_the_manual_says(word, cell):
    assert answer({"country": {"any_of": [word]}}, {"country": cell}) == ("no", "")


# -- nothing is lost silently --------------------------------------------------------------------------------------------
@pytest.fixture
def lot(home):
    conn = connect(home)
    for name, country, fee in (("Kept", "Serbia", money("100", "EUR")), ("Cyrillic", "Србија", money("100", "EUR")),
                               ("Dear", "Serbia", money("9000", "EUR")), ("Francs", "Serbia", money("100", "CHF"))):
        put(conn, "small-grants", {"name": name, "country": country, "fee": fee})
    conn.close()
    save(home, grants({"country": {"any_of": ["Serbia"]}, "fee": {"at_most": "5000 EUR"}}))
    return home


def save(home, order) -> None:
    (home / "orders").mkdir(exist_ok=True)
    (home / "orders" / f"{order.id}.yaml").write_text(orders.render(order), encoding="utf-8")


def run(capsys, *words: str) -> tuple[str, str]:
    capsys.readouterr()
    assert main(["order", *words]) == 0
    got = capsys.readouterr()
    return got.out, got.err


def test_the_table_says_how_many_rows_left_by_which_condition_and_how_to_list_them(lot, capsys):
    out, _ = run(capsys, "results", "small-grants")
    assert "Cyrillic" not in out and "Dear" not in out and "in CHF" in out
    assert "2 rows left out by the order's conditions: “country any of Serbia” 1, “fee at most 5000 EUR” 1" in out
    assert "`ninshubur order results small-grants --left-out` lists them" in out


def test_every_row_that_left_is_listed_with_its_condition(lot, capsys):
    out, _ = run(capsys, "results", "small-grants", "--left-out")
    assert "Србија" in out and "Dear" in out and "Kept" not in out
    assert "country any of Serbia" in out and "fee at most 5000 EUR" in out
    csv, said = run(capsys, "results", "small-grants", "--left-out", "--csv")
    assert "Cyrillic" in csv and "Dear" in csv and "Kept" not in csv and said == ""


def test_the_csv_the_json_and_the_preview_count_them_too(lot, capsys):
    csv, said = run(capsys, "results", "small-grants", "--csv")
    assert "Cyrillic" not in csv and "2 rows left out" in said and "--left-out" in said
    gone = json.loads(run(capsys, "results", "small-grants", "--json")[0])["left_out_by_keep"]
    assert sorted(r["fields"]["name"] for r in gone["rows"]) == ["Cyrillic", "Dear"]
    assert [c["rows"] for c in gone["conditions"]] == [1, 1]
    assert "2 of the 4 rows stored now" in run(capsys, "preview", "small-grants")[0]


def test_the_sheet_says_how_many_rows_it_does_not_have(lot, tmp_path, capsys):
    out, err = run(capsys, "sheet", "small-grants", "--out", str(tmp_path / "s.csv"))
    assert "2 rows left out by the order's conditions" in out + err


def test_the_page_gets_the_count_and_the_rows(lot, page):  # noqa: F811
    s, body = get(page, "/api/order/results?id=small-grants")
    gone = body["table"]["left_out_by_keep"] if "table" in body else body["left_out_by_keep"]
    assert s == 200 and gone["total"] == 2 and len(gone["rows"]) == 2 and "2 rows left out" in gone["line"]


def test_the_command_adds_and_removes_a_condition_and_the_rows_come_back(lot, capsys):
    run(capsys, "edit", "small-grants", "keep.country.any_of=")
    run(capsys, "edit", "small-grants", "keep.fee.at_most=[5000 EUR, 100 CHF]")
    out, _ = run(capsys, "results", "small-grants")
    assert "Cyrillic" in out and "Francs" in out and "1 row left out" in out
    run(capsys, "edit", "small-grants", "keep.fee.at_most=")
    out, _ = run(capsys, "results", "small-grants")
    assert "Dear" in out and "left out" not in out


def test_an_amount_with_a_thousands_comma_is_refused_and_a_list_needs_brackets_on_the_command_line(lot, capsys):
    with pytest.raises(orders.OrderError):
        orders.parse(yaml.safe_dump(GRANTS) + "keep:\n  fee: {at_most: 5,000 EUR}\n")
    assert main(["order", "edit", "small-grants", "keep.fee.at_most=5000 EUR,4300 GBP"]) != 0
    assert main(["order", "edit", "small-grants", "keep.fee.at_most=[5000 EUR, 4300 GBP]"]) == 0
