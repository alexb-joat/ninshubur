# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A ``money`` field: an amount and its currency, read from a page's text only when both have one reading, and kept together from the
page to the CSV (ninshubur/money.py). ``float`` stays as strict as it was (tests/test_order_typed.py)."""
from __future__ import annotations

import json

import pytest
import yaml

from ninshubur import money, orders, results, schemas
from ninshubur.explorer import extract, handoff
from ninshubur.explorer.handoff import Writer, check_line
from ninshubur.explorer.reach import orders as reach_orders
from ninshubur.explorer.reach.orders import one_page_records, read_fields
from ninshubur.parse.htmltree import parse_html
from tests.conftest import NOW, needs_linux


def m(amount: str, currency: str) -> dict:
    return {"amount": amount, "currency": currency}


ORDER = {"id": "stalls", "title": "Market stalls", "question": "What does a pitch cost?", "state": "running",
         "fields": {"name": {"type": "str", "required": True}, "fee": {"type": "money"}, "deposit": {"type": "float"}},
         "where": {"sites": ["stalls.example"]},
         "how": {"structured": {"types": ["Offer"], "map": {"name": "name", "fee": "price", "deposit": "deposit"}}},
         "much": {"pages_per_day": 5, "budget_share": 0.1}}


def make(**fields) -> orders.Order:
    return orders.parse(yaml.safe_dump({**ORDER, "fields": {**ORDER["fields"], **fields}}, sort_keys=False))


# -- which texts are read ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, amount, currency", [
    ("£1,400.00", "1400", "£"), ("£1,250", "1250", "£"), ("620 EUR", "620", "EUR"), ("EUR 620", "620", "EUR"), ("€620", "620", "EUR"), ("620€", "620", "EUR"),
    ("€ 1.250,00", "1250", "EUR"), ("1.250,00 €", "1250", "EUR"), ("1 250,50 EUR", "1250.50", "EUR"), ("1\u00a0250 zł", "1250", "PLN"),
    ("1\u202f250,5 €", "1250.50", "EUR"), ("CHF 1'250.00", "1250", "CHF"), ("CHF 1’250", "1250", "CHF"), ("49.90 EUR", "49.90", "EUR"),
    ("49.9 EUR", "49.90", "EUR"), ("49,9 €", "49.90", "EUR"), ("1,250,000 USD", "1250000", "USD"), ("1.250.000 COP", "1250000", "COP"),
    ("₹1,25,000", "125000", "INR"), ("₹12,34,567.50", "1234567.50", "INR"), ("0 EUR", "0", "EUR"), ("€0.00", "0", "EUR"),
    ("$0.0025", "0.0025", "$"), ("0.250 EUR", "0.25", "EUR"), ("€0,005", "0.005", "EUR"), ("1250.500 KWD", "1250.50", "KWD"),
    ("1,250.500 KWD", "1250.50", "KWD"), ("US$ 12.00", "12", "USD"), ("US $12.00", "12", "USD"), ("R$ 12,00", "12", "BRL"), ("300 DEM", "300", "DEM"),
    ("12.50 kr", "12.50", "kr"), ("kr. 12,50", "12.50", "kr"), ("¥1400", "1400", "¥"), ("  25 EUR ", "25", "EUR")])
def test_one_amount_with_one_currency_is_read(text, amount, currency):
    assert money.read(text) == (m(amount, currency), "")
    assert money.problem(m(amount, currency)) == ""


@pytest.mark.parametrize("text", ["1.250 EUR", "1,250 EUR", "$450,000", "12.500 €", "1.250 €"])
def test_a_number_that_reads_as_thousands_and_as_decimals_is_left_out(text):
    assert money.read(text) == (None, money.TWO_WAYS)


@pytest.mark.parametrize("text", ["1400.00", "1,400.00", "620", "0"])
def test_a_number_without_a_currency_is_left_out(text):
    assert money.read(text) == (None, money.NO_CURRENCY)


@pytest.mark.parametrize("text", ["£20 EUR", "EUR 20 USD", "€ 20 £", "$20 EUR", "kr 20 USD", "£ 20 $"])
def test_two_currencies_are_left_out(text):
    assert money.read(text) == (None, money.TWO_CURRENCIES)


@pytest.mark.parametrize("text", ["from £5", "£5–£10", "£5 - £10", "5-10 EUR", "£5 / €6", "£5 each", "£5/kg", "about 140 EUR", "£5 incl. VAT", "-£5", "£-5",
                                  "+5 EUR", "5 eur", "20 euro", "20 dollars", "5 XYZ", "5 XXX", "25,- €", "1,4,0 EUR", "19 99 EUR", "01 EUR", "1,,5 EUR",
                                  "1.25,00 EUR", "1,400.00.00 EUR", "1.400,00,00 EUR", "£1,400.00 £1,500.00", "٤٩ EUR", "1e3 EUR", "£ 1 400 00", "€.50",
                                  "1" + "0" * 15 + " EUR", "0.0000001 EUR", "12:50 EUR"])
def test_any_other_text_with_a_number_is_left_out(text):
    assert money.read(text) == (None, money.MORE)


@pytest.mark.parametrize("text", ["", " ", "free", "£", "EUR", "price on request"])
def test_a_text_without_an_amount_is_left_out(text):
    assert money.read(text) == (None, money.NO_AMOUNT)


@pytest.mark.parametrize("value", [None, 5, 5.0, True, ["5 EUR"], {"amount": "5"}])
def test_only_a_text_is_read(value):
    assert money.read(value)[0] is None


def test_a_sign_several_currencies_share_is_stored_as_the_sign_and_never_as_a_country_s_code():
    # £ is the sign of Egypt's, Gibraltar's and four more currencies too, $ of 29, kr of four (Unicode CLDR)
    assert set(money.SHARED) == {"$", "£", "¥", "₩", "₱", "kr", "Rs"}
    for sign, codes in money.SHARED.items():
        assert money.read(f"{sign} 25")[0] == m("25", sign)
        assert len(codes) > 1 and codes <= money.CODES
        for code in codes:   # with a code of its own beside it, the page has said which one it is
            assert money.read(f"{sign}25 {code}")[0] == m("25", code)
    assert not set(money.SIGNS) & set(money.SHARED) and set(money.SIGNS.values()) <= money.CODES


def test_no_reason_holds_a_word_of_the_page():
    # the reasons go to the explorer's log, which never holds a page's text
    for text in ("from £5 zebra", "1.250 EUR", "77", "7 EUR USD", "zebra"):
        assert money.read(text)[1] in {money.NO_AMOUNT, money.MORE, money.TWO_WAYS, money.NO_CURRENCY, money.TWO_CURRENCIES}


# -- the hand-off line ---------------------------------------------------------------------------------------------------------
BAD = [None, "1400 EUR", 1400, 1400.0, True, [], ["1400", "EUR"], {}, {"amount": "1400"}, {"currency": "EUR"}, {**m("1400", "EUR"), "text": "x"},
       m(1400, "EUR"), m(1400.0, "EUR"), m("1400", None), m("1,400", "EUR"), m("1400.00", "EUR"), m("49.9", "EUR"), m("49.900", "EUR"), m("", "EUR"),
       m("01", "EUR"), m("-5", "EUR"), m("+5", "EUR"), m(" 5", "EUR"), m("5\n", "EUR"), m("5.", "EUR"), m(".5", "EUR"), m("1e3", "EUR"), m("nan", "EUR"),
       m("٤٩", "EUR"), m("1" + "0" * 15, "EUR"), m("0.1234567", "EUR"), m("5", "eur"), m("5", "€"), m("5", "XXX"), m("5", "ZZZ"), m("5", ""),
       m("5", "EUR "), m("5", "<b>"), m("5", ["EUR"]), m(["5"], "EUR")]


def line(fields: dict) -> bytes:
    return json.dumps({"v": 2, "id": "x", "order": "stalls", "fields": fields, "site": "stalls.example", "page": "https://stalls.example/", "stage": "trial",
                       "taint": [], "found_at": NOW}, ensure_ascii=False).encode()


@pytest.mark.parametrize("value", BAD)
def test_main_refuses_a_line_whose_money_value_is_malformed(value):
    r, why = check_line(line({"name": "x", "fee": value}), {"stalls": make()})
    assert (r, why) == (None, "wrong_field_type")


def test_main_takes_a_well_formed_one_as_it_is_and_the_schema_keeps_it():
    for value in (m("1400", "£"), m("49.90", "EUR"), m("0", "kr")):
        r, why = check_line(line({"name": "x", "fee": value}), {"stalls": make()})
        assert why == "" and r["fields"]["fee"] == value
        proj = schemas.project(r["fields"], schemas.order_schema(make().fields), NOW)
        assert proj.rows[0]["fee"] == value
    assert "fee" not in schemas.project({"name": "x", "fee": "1400 EUR"}, schemas.order_schema(make().fields), NOW).rows[0]


def test_the_worst_money_value_takes_exactly_what_the_size_sum_counts():
    biggest = m("9" * 15 + ".999999", "₩")   # a sign of three bytes takes what a code of three letters does
    assert money.problem(biggest) == ""
    assert len(json.dumps(biggest, ensure_ascii=False).encode()) == orders._value_bytes({"type": "money"})
    assert len(json.dumps(m("9" * 15 + ".999999", "KWD"), ensure_ascii=False).encode()) == orders._value_bytes({"type": "money"})
    with_fee, without = (orders.line_bound(f)[0] for f in (make().fields, {k: v for k, v in make().fields.items() if k != "fee"}))
    assert with_fee - without == len('"fee": ') + orders._value_bytes({"type": "money"}) + len(", ")


# -- the explorer's reading ----------------------------------------------------------------------------------------------------
def test_the_explorer_reads_a_money_field_and_says_why_it_left_one_out():
    assert read_fields(make(), {"name": "x", "fee": "£1,400.00"}) == ({"name": "x", "fee": m("1400", "£")}, {})
    assert read_fields(make(), {"name": "x", "fee": "1.250 EUR"}) == ({"name": "x"}, {"fee": money.TWO_WAYS})
    assert read_fields(make(), {"name": "x", "fee": ["5 EUR", "6 EUR"]}) == ({"name": "x"}, {"fee": "the page gives several values and this field holds one"})


def test_a_float_field_still_takes_no_price_with_a_currency_and_says_which_type_would():
    fields, why = read_fields(make(), {"name": "x", "deposit": "£1,400.00"})
    assert fields == {"name": "x"} and why == {"deposit": "not a plain float; a field of type money reads an amount with its currency"}
    assert read_fields(make(), {"name": "x", "deposit": "soon"})[1] == {"deposit": "not a plain float"}


def test_a_page_that_writes_the_same_price_with_the_sign_and_with_the_code_gives_one_record_with_the_code():
    o = make()
    coded, signed = {"name": "x", "fee": m("1400", "GBP")}, {"name": "x", "fee": m("1400", "£"), "deposit": 5.0}
    for pair in ([coded, signed], [signed, coded]):
        assert one_page_records(o, pair, "stalls.example") == [{"name": "x", "fee": m("1400", "GBP"), "deposit": 5.0}]
    for other in (m("1400", "$"), m("1401", "£"), m("1400", "EUR")):   # another currency or another amount: nothing says which is right
        assert len(one_page_records(o, [coded, {"name": "x", "fee": other}], "stalls.example")) == 2


def mapped(html: str, path: str, *, types=("Offer",), declared: str = "money") -> list:
    o = make(fee={"type": declared})
    how = extract.sent_how({**o.how, "structured": {"types": list(types), "map": {"fee": path}}}, o.fields)
    return [r.get("fee") for r in extract.mapped(parse_html(html), "https://stalls.example/", how)]


def ld(obj) -> str:
    return f'<html><script type="application/ld+json">{json.dumps(obj)}</script></html>'


def test_a_bare_number_takes_the_currency_the_page_s_markup_names_beside_it():
    offer = {"@type": "Offer", "price": 1400.0, "priceCurrency": "GBP"}
    assert mapped(ld(offer), "price") == ["1400.0 GBP"]
    assert mapped(ld(offer), "price", declared="float") == ["1400.0"]                      # a float field gets what it always got
    assert mapped(ld({"@type": "Product", "offers": offer}), "offers.price", types=["Product"]) == ["1400.0 GBP"]
    # schema.org's MonetaryAmount names it one step out, and in any letter case
    pay = {"@type": "JobPosting", "baseSalary": {"@type": "MonetaryAmount", "currency": "usd", "value": {"@type": "QuantitativeValue", "value": 50000}}}
    assert mapped(ld(pay), "baseSalary.value.value", types=["JobPosting"]) == ["50000 USD"]
    # of a list of offers, the currency is the one of the offer the price is from
    two = {"@type": "Product", "offers": [{"priceCurrency": "EUR"}, {"price": "12", "priceCurrency": "USD"}, {"price": "9", "priceCurrency": "SEK"}]}
    assert mapped(ld(two), "offers.price", types=["Product"]) == ["12 USD"]
    # a number in JSON has one reading, its point is the decimal mark; the same digits as a text do not
    assert [money.read(*mapped(ld({"@type": "Offer", "price": p, "priceCurrency": "EUR"}), "price")) for p in (1.659, "1.659", 1250, 12.5)] == [
        (m("1.659", "EUR"), ""), (None, money.TWO_WAYS), (m("1250", "EUR"), ""), (m("12.50", "EUR"), "")]
    md = ('<div itemscope itemtype="https://schema.org/Offer"><meta itemprop="priceCurrency" content="NOK">'
          '<b itemprop="price">1 400,00</b></div>')
    assert mapped(md, "price") == ["1 400,00 NOK"]


def test_a_price_with_a_sign_and_the_markup_s_currency_must_agree():
    for price, currency, value in (("£1,400.00", "GBP", m("1400", "GBP")), ("1400 EUR", "EUR", m("1400", "EUR")), ("$25", "CAD", m("25", "CAD"))):
        [text] = mapped(ld({"@type": "Offer", "price": price, "priceCurrency": currency}), "price")
        assert money.read(text) == (value, "")
    for price, currency, why in (("£1,400.00", "EUR", money.TWO_CURRENCIES), ("1400", ["EUR", "USD"], money.TWO_CURRENCIES), ("from 5", "EUR", money.MORE),
                                 ("5", "Cowrie shells", money.MORE), ("5", "", money.NO_CURRENCY), ("5", {"x": 1}, money.NO_CURRENCY)):
        [text] = mapped(ld({"@type": "Offer", "price": price, "priceCurrency": currency}), "price")
        assert money.read(text) == (None, why)


def test_the_request_line_is_measured_with_the_names_of_the_money_fields_the_parser_is_sent():
    from ninshubur import recipes
    from ninshubur.explorer.cycle import OrderRead
    o = make()
    assert o.how["structured"] == ORDER["how"]["structured"]                                # the file's own block: the names are never written to it
    assert OrderRead.of(o).how["structured"] == {**ORDER["how"]["structured"], "money": ["fee"], "numbers": ["deposit"]}
    assert OrderRead.of(make(fee={"type": "float"})).how["structured"] == {**o.how["structured"], "numbers": ["fee", "deposit"]}
    recipe = type("Recipe", (), {"wire": lambda self, need: {"id": "r", "need": need}})()
    assert recipes.how_with(recipe, o) == {**OrderRead.of(o).how, "recipe": {"id": "r", "need": ["name"]}}


def test_a_long_text_in_a_money_field_never_costs_the_page_its_answer():
    [text] = mapped(ld({"@type": "Offer", "price": "5" * 900, "priceCurrency": "EUR"}), "price")
    assert len(text) <= extract.MAPPED_CAPS["value"] and money.read(text)[0] is None


@needs_linux
def test_a_record_with_money_goes_from_the_explorer_s_writer_through_main_s_check(home):
    o = make()
    log = type("Log", (), {"events": [], "write": lambda self, r: self.events.append(r)})()
    writer = Writer(home, log, now=lambda: NOW)
    row = {"order": o.id, "site": "stalls.example", "page": "https://stalls.example/", "stage": "trial", "taint": []}
    reach_orders.Running({o.id: o}, {}, {o.id: 5}).on_records(writer)([{**row, "fields": {"name": "Corner", "fee": "€ 1.250,00"}},
                                                                       {**row, "fields": {"name": "Middle", "fee": "from £5"}}])
    assert [r["fields"] for r in orders.record_lines(home, o.id)] == [{"name": "Corner", "fee": m("1250", "EUR")}, {"name": "Middle"}]
    [note] = log.events
    assert note["left_out"] == {f"fee: {money.MORE}": 1} and "£" not in json.dumps(note, ensure_ascii=False)


# -- what a person reads -------------------------------------------------------------------------------------------------------
def table(*fees, order=None) -> dict:
    o = order or make()
    fixed = {"source": "stalls.example", "stage": "trial", "grade": "F3", "found_at": "2026-10-12 10:00"}
    return {"order": o.id, "columns": list(o.fields), "money": results.money_columns(o), "left_out": 0,
            "rows": [{"id": i, "fields": {"name": f"s{i}", "fee": v}, **fixed} for i, v in enumerate(fees)]}


def test_the_csv_has_the_amount_as_a_plain_number_and_the_currency_in_a_column_of_its_own():
    text = results.order_csv(table(m("1400", "£"), m("49.90", "EUR"), None))
    assert text.removeprefix("\ufeff").splitlines() == [
        'name,fee,fee_currency,deposit,source,stage,grade,found_at',
        '"s0","1400","£","","stalls.example","trial","F3","2026-10-12 10:00"', '"s1","49.90","EUR","","stalls.example","trial","F3","2026-10-12 10:00"',
        '"s2","","","","stalls.example","trial","F3","2026-10-12 10:00"']


def test_the_currency_column_never_takes_the_name_of_a_field():
    o = make(fee_currency={"type": "str"}, source={"type": "money"})
    head = results.order_csv(table(m("1", "EUR"), order=o)).removeprefix("\ufeff").splitlines()[0]
    assert head == 'name,fee,fee_currency_,deposit,fee_currency,field_source,source_currency,source,stage,grade,found_at'


def test_the_terminal_table_shows_the_amount_and_its_currency_in_one_cell():
    lines = results.order_lines(table(m("1400", "£"), m("49.90", "EUR"), None))
    assert [x.split()[:3] for x in lines[1:4]] == [["s0", "1400", "£"], ["s1", "49.90", "EUR"], ["s2", "-", "-"]]


def test_a_value_stored_before_its_field_changed_type_is_still_shown():
    # float to money: the old bare number stays a number without a currency; money to float: the amount stays with its currency
    assert '"s0","49.9",""' in results.order_csv(table(49.9))
    assert results.order_lines(table(49.9))[1].split()[:2] == ["s0", "49.9"]
    plain = make(fee={"type": "float"})
    assert '"s0","1400 £",""' in results.order_csv(table(m("1400", "£"), order=plain))


def test_an_amount_kept_from_another_page_must_still_be_money():
    assert handoff._still_fits(m("5", "EUR"), {"type": "money"}) and not handoff._still_fits(49.9, {"type": "money"})
    assert not handoff._still_fits(m("5", "EUR"), {"type": "float"})


def test_an_order_that_makes_a_money_field_required_is_refused_in_one_line():
    with pytest.raises(orders.OrderError) as refused:
        make(fee={"type": "money", "required": True})
    assert str(refused.value) == ("field fee: a money field can't be required, because one price written two ways would make two rows; "
                                  "leave required off")
    assert make(fee={"type": "money", "required": False}).required == ["name"]
