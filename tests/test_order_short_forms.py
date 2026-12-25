# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Values with a short form or a word beside them: a count of people or places, ``✓`` and ``✗``, a price whose currency stands in the column
head, and short words for a unit. A wrong value is worse than an empty one, so each shape has at least as many cells that must stay empty as
cells that fill. The pages are invented."""
from __future__ import annotations

import pytest
import yaml

from ninshubur import orders
from ninshubur.explorer import extract
from ninshubur.explorer.reach.orders import read_fields


def _order(name: str, kind: str, labels: tuple[str, ...] = (), **spec) -> orders.Order:
    d = {"id": "short", "title": "Short", "question": "What is said?", "state": "draft",
         "fields": {"name": {"type": "str", "required": True}, name: {"type": kind, **spec}},
         "where": {"sites": ["short.example"]}, "much": {"pages_per_day": 1, "budget_share": 0.1}}
    if labels:
        d["how"] = {"structured": {"types": ["Thing"], "labels": {name: list(labels)}}}
    return orders.parse(yaml.safe_dump(d, allow_unicode=True))


def read(name, kind, text, *labels, **spec):
    return read_fields(_order(name, kind, labels, **spec), {name: text})[0].get(name)


# -- a number with the word for what it counts -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("name, label, text", [
    ("group_size", "Max riders", "12 riders"), ("capacity", "Number of riders", "12 riders"), ("max_riders", "", "12 people"),
    ("max_riders", "", "12 persons"), ("max_participants", "", "12 places"), ("max_participants", "", "12 seats"), ("participants", "", "12 people"),
    ("group_size", "", "12 people"), ("max_group_size", "", "12 people"), ("class_size", "", "12 students"), ("group_size", "", "12 riders"),
    ("capacity", "", "12 seats"), ("capacity", "", "12 places"), ("capacity", "", "12 passengers"), ("places", "", "12 seats"), ("seats", "", "12 places"),
    ("limit", "Max. participants", "12 people"), ("max_teilnehmer", "", "12 Personen"), ("max_teilnehmer", "", "12 Plätze"),
    ("max_participants", "", "12 personnes"), ("max_participantes", "", "12 plazas"), ("max_partecipanti", "", "12 posti"),
    ("max_deelnemers", "", "12 plaatsen"), ("max_deltagare", "", "12 platser"), ("max_deltagere", "", "12 pladser"), ("max_deltakere", "", "12 plasser"),
    ("max_uczestnikow", "", "12 miejsc"), ("max_ucesnika", "", "12 mesta"), ("capacity", "Участники", "12 человек")])
def test_a_count_with_a_word_for_people_or_places_is_read(name, label, text):
    assert read(name, "int", text, *filter(None, [label])) == 12


@pytest.mark.parametrize("name, label, text", [
    ("max_riders", "", "12 boats"), ("max_riders", "", "12 horses"), ("group_size", "", "12 groups"), ("group_size", "", "12 boats"),
    ("group_size", "", "12 guides"), ("cabins", "", "12 people"), ("cabins", "", "12 places"), ("guest_rooms", "", "12 people"),
    ("guest_rooms", "Guest rooms", "12 guests"), ("tables", "", "12 seats"), ("riders", "", "12 places"), ("members", "", "12 places"),
    ("female_riders", "", "12 people"), ("max_riders", "", "12 people waiting"), ("max_riders", "", "12 places left"),
    ("participants", "", "10-12 people"), ("max_riders", "", "12 people, 3 boats"), ("max_riders", "", "12 riders (2 per boat)"),
    ("max_riders", "", "12 people per boat"), ("group_size", "", "about 12 people"), ("group_size", "", "min 12 people"), ("max_riders", "", "over 12 people"),
    ("team_size", "", "5 teams"), ("size", "", "12 people"), ("shoe_size", "", "12 people"), ("price", "", "12 people"), ("max_age", "", "12 people"),
    ("riders", "", "12 seats"), ("max_boats", "", "12 people"), ("max_boats", "", "12 places"), ("limit", "Max boats", "12 riders"),
    ("spaces", "", "12 seats"), ("places", "", "12 people")])
def test_a_number_of_something_else_stays_empty(name, label, text):
    assert read(name, "int", text, *filter(None, [label])) is None


# -- ✓ and ✗ for a yes and a no ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name, text, said", [
    ("parking", "✓", True), ("parking", "✔", True), ("parking", "✔\ufe0f", True), ("parking", " ✓ ", True),
    ("dogs_allowed", "✓", True), ("permit_required", "✗", False), ("parking", "✗", False), ("parking", "✘", False),
    ("parking", "✓ Yes", True), ("parking", "✗ No", False), ("parkplatz", "✔ Ja", True), ("parkplatz", "✘ Nein", False)])
def test_a_tick_is_a_yes_and_a_cross_is_a_no(name, text, said):
    assert read(name, "bool", text) is said


@pytest.mark.parametrize("text", [
    "×", "•", "-", "–", "—", "·", "○", "?", "*", "+", "Y", "N", "J", "T", "x", "X", "y", "n", "A", "✓✗", "✓ / ✗", "✓✓", "✓ No", "✗ Yes",
    "✓ on request", "✓ (weekends)",
    "✓ 2", "✓ £5", "2 × 4", "× 2", "• Parking", "• No", "✗ Dogs", "✓ Yes, on request"])
def test_a_mark_with_more_beside_it_a_letter_and_a_dash_stay_empty(text):
    assert read("parking", "bool", text) is None


def test_an_order_can_name_the_letters_itself():
    assert read("parking", "bool", "Y", means_yes=["Y"], means_no=["N"]) is True
    assert read("parking", "bool", "N", means_yes=["Y"], means_no=["N"]) is False


def test_a_tick_fills_no_field_of_another_type():
    assert read("parking", "int", "✓") is None and read("fee", "money", "✓") is None


# -- units in their short forms --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name, label, text, n", [
    ("duration_weeks", "", "9 wks", 9), ("age_years", "", "2 yrs", 2), ("duration_hours", "", "3 hrs", 3),
    ("duration_minutes", "", "45 mins", 45),   # read before
    ("duration_months", "", "6 mths", 6), ("duration_months", "", "6 mth", 6), ("duration_months", "", "6 mos.", 6), ("duration_months", "", "6 mo", 6),
    ("duration_months", "", "6 mnd", 6), ("duration_months", "", "6 mdr.", 6), ("duration_months", "", "6 mån", 6), ("duration_months", "", "6 mies.", 6),
    ("duration_months", "", "6 мес.", 6), ("duration_weeks", "", "9 uker", 9), ("duration_weeks", "", "9 tyg.", 9), ("duration_weeks", "", "9 нед.", 9),
    ("duration_hours", "", "3 tim", 3), ("duration_hours", "", "3 godz.", 3),
    ("course_length", "Weeks", "9 wks", 9), ("course_length", "Length in weeks", "9 wks", 9), ("course_length", "Number of weeks", "9 wks", 9),
    ("course_length", "Weeks", "14 days", 2),
    ("distance_km", "", "10 k", 10), ("distance_km", "", "10K", 10), ("distance", "", "5k", 5), ("length", "Distance", "10 k", 10),
    ("distanz_km", "", "10 k", 10), ("distance_m", "", "10 k", 10000)])
def test_a_short_word_for_a_unit_is_read(name, label, text, n):
    assert read(name, "int", text, *filter(None, [label])) == n


@pytest.mark.parametrize("name, label, text", [
    ("duration", "", "9 wks"), ("sessions", "", "9 wks"), ("sessions", "Sessions", "9 mths"), ("duration_weeks", "", "9 mos"), ("duration_months", "", "9 wks"),
    ("duration_weeks", "", "9 w"), ("duration_months", "", "9 m"), ("age_years", "", "2 y"), ("duration_weeks", "", "9-10 wks"),
    ("duration_weeks", "", "9 wks per year"),
    ("duration_weeks", "", "about 9 wks"), ("course_length", "Weeks", "9 sessions"), ("course_length", "Weeks off", "9 wks"),
    ("course_length", "Two weeks", "9 wks"),
    ("mileage", "", "45 k"), ("mileage", "Mileage", "45k"), ("range_km", "", "45 k"), ("length_km", "", "10 k"), ("visitors", "", "10 k"),
    ("price", "", "10 k"),
    ("distance_driven", "", "45 k"), ("distance_km", "Distance driven", "45 k"), ("distance", "", "120 k"), ("distance", "", "45 k"),
    ("distance_km", "", "45 k"), ("distance", "", "20 k"), ("distance_miles", "", "10 k"),
    ("distance", "Distance (miles)", "10 k"), ("distance_km", "", "10 kr"), ("distance_km", "", "10 k steps"), ("distance_km", "", "5 k / 10 k"),
    ("distance_km", "", "10 k run"), ("route", "Route", "10 k")])
def test_a_short_word_that_may_mean_something_else_stays_empty(name, label, text):
    assert read(name, "int", text, *filter(None, [label])) is None


@pytest.mark.parametrize("text, said", [
    ("8 wks", True), ("6 mos", True), ("6 mths", True), ("0 wks", None), ("up to 8 wks", None), ("8 wks left", None)])
def test_a_warranty_in_short_weeks_is_a_yes(text, said):
    assert read("warranty", "bool", text) is said


def test_a_price_per_short_month_fits_only_a_field_for_a_month():
    assert read("price_per_month", "money", "£30 per mth") == {"amount": "30", "currency": "£"}
    assert read("price_per_hour", "money", "200 SEK/tim") == {"amount": "200", "currency": "SEK"}
    assert read("price", "money", "£30 per mth") is None and read("price_per_week", "money", "£30 per mth") is None


# -- a price whose currency stands in the head of its column -----------------------------------------------------------------------------
def rows(head, cells, field="price", kind="money", label="", other=("Pier", "East"), extra=""):
    """What an order reads of a page's table with the columns Name, ``head`` and ``other``: one value or None for each cell."""
    structured = {"types": ["Product"], "map": {"name": "name", "url": "url"}, **({"labels": {field: [label]}} if label else {})}
    o = orders.parse(yaml.safe_dump({
        "id": "boats", "title": "Boats", "question": "What does it cost?", "state": "running",
        "fields": {"name": {"type": "str", "required": True}, "url": {"type": "url"}, field: {"type": kind}}, "where": {"sites": ["boats.example"]},
        "how": {"recipes": "off", "person_fields": "off", "structured": structured}, "much": {"pages_per_day": 5, "budget_share": 0.1}}))
    names = ["Tern", "Gannet", "Petrel", "Plover"]
    body = "".join(f'<tr><td><a href="/{n}">{n}</a></td><td>{c}</td><td>{other[1]}</td></tr>' for n, c in zip(names, cells, strict=False))
    page = f"<html lang=en><body><h1>Boats</h1><table><tr><th>Name</th><th>{head}</th><th>{other[0]}</th></tr>{body}</table><p>{extra}</p></body></html>"
    found = extract.extract(page.encode(), "https://boats.example/list", "text/html", extract.sent_how(o.how, o.fields))["mapped"]
    assert [r["name"] for r in found] == names[:len(cells)] or not any(field in r for r in found)
    return [read_fields(o, r)[0].get(field) for r in found]


def money(*amounts, currency="£"):
    return [a and {"amount": a, "currency": currency} for a in amounts]


@pytest.mark.parametrize("head, currency", [
    ("Price (£)", "£"), ("Price £", "£"), ("Price in £", "£"), ("Price [£]", "£"), ("Price (in £)", "£"), ("Price (GBP)", "GBP"), ("Price in GBP", "GBP"),
    ("Price (€)", "EUR"), ("Price in EUR", "EUR"), ("Price (EUR)", "EUR"), ("Price (euros)", "EUR"), ("Price in euro", "EUR"), ("PRICE (US$)", "USD"),
    ("Price ($)", "$"), ("Price (kr)", "kr"), ("Price (zł)", "PLN"), ("Price, €", "EUR"), ("Price (£):", "£")])
def test_a_plain_price_takes_the_currency_of_its_column_head(head, currency):
    assert rows(head, ["45", "12.50", "1200"]) == money("45", "12.50", "1200", currency=currency)


def test_the_label_an_order_names_may_have_the_currency_or_not():
    assert rows("Hire fee in EUR", ["45"], label="Hire fee") == rows("Hire fee in EUR", ["45"], label="Hire fee in EUR") == money("45", currency="EUR")


@pytest.mark.parametrize("head, field, currency", [("Cena w zł", "cena", "PLN"), ("Pris i kr", "pris", "kr"), ("Preis in €", "preis", "EUR"),
    ("Цена в ₽", "cena", "RUB")])
def test_the_word_before_the_currency_is_known_in_other_languages(head, field, currency):
    assert rows(head, ["45"], field=field, label=head.split()[0]) == money("45", currency=currency)


def test_a_cell_with_its_own_currency_keeps_it():
    assert rows("Price (£)", ["€45", "45 EUR", "£45", "45"]) == money("45", "45", currency="EUR") + money("45", "45")


def test_pounds_have_a_comma_for_thousands_under_a_head_too():
    assert rows("Price (£)", ["1,250", "45,-"]) == money("1250", "45")


@pytest.mark.parametrize("cell", ["45 per night", "from 45", "45–60", "45 / 60", "free", "-45", "about 45", "45 + 5 deposit", "n/a", "45%", "2 for 45",
    "45k", "POA"])
def test_a_cell_with_more_than_a_number_gets_no_currency(cell):
    assert rows("Price (£)", [cell]) == [None]


@pytest.mark.parametrize("head, cell", [
    ("Price", "45"), ("Price (€)", "1.250"), ("Price (€)", "1,250"), ("Price (£/€)", "45"), ("Price (£ or €)", "45"), ("Price £ (€)", "45"),
    ("Price (£k)", "45"),
    ("Price (£000)", "45"), ("Price in thousands (£)", "45"), ("Price (£ per kg)", "45"), ("Price (from)", "45"), ("Price (ALL)", "45"), ("Price (TOP)", "45"),
    ("Price (all)", "45"), ("Price per kg (£)", "45"), ("Deposit (£)", "45"), ("Price (pounds)", "45"), ("Price (GBP m)", "45"), ("Price (£) 2027", "45")])
def test_a_head_that_leaves_a_doubt_gives_no_currency(head, cell):
    assert not any(rows(head, [cell]))


def test_no_other_column_and_nothing_else_on_the_page_gives_a_currency():
    assert rows("Price", ["45"], other=("Deposit (£)", "10")) == [None]
    assert rows("Price", ["45"], other=("Deposit", "£10"), extra="All prices in £. Price (£)") == [None]


def test_two_columns_that_could_be_the_price_fill_nothing_and_a_plain_head_goes_first():
    assert not any(rows("Price (£)", ["45"], other=("Price (€)", "50")))
    assert not any(rows("Price in GBP", ["45"], other=("Price in EUR", "50")))
    assert rows("Price", ["£45"], other=("Price (EUR)", "50")) == money("45")


def test_only_a_money_field_gets_the_currency():
    assert rows("Price (£)", ["45"], kind="float") == [45.0] and rows("Price (£)", ["45"], kind="str") == ["45"]


def test_a_tick_in_a_table_is_a_yes():
    assert rows("Parking", ["✓", "✗", "–", "Y"], field="parking", kind="bool") == [True, False, None, None]


# -- where a sign or a head leaves a doubt (from the review) -----------------------------------------------------------------------------
@pytest.mark.parametrize("cell", [
    '<span aria-label="No">✓</span>', '<span class="tick off">✓</span>', '<span class="no" title="Not included">✓</span>', '<i class="disabled">✔</i>',
    '<i class="is-inactive">✓</i>', '<i class="text-muted">✓</i>', '<i title="On request">✓</i>', '<i aria-label="Yes">✗</i>', '<button>✗</button>',
    '<i class="unchecked">✓</i>', '<i class="tick-off">✓</i>', '<i class="tick tick--off">✓</i>', '<i title="Not available">✓</i>', '<i title="Included">✗</i>',
    '<a href="#">✗</a>', '<i style="opacity:.2">✓</i>', '✓<img src="/a.png" alt="No">'])
def test_a_sign_whose_element_says_something_else_gives_no_answer(cell):
    assert rows("Parking", [cell], field="parking", kind="bool") == [None]


@pytest.mark.parametrize("cell, said", [
    ('<span aria-label="Yes">✓</span>', True), ('<span title="No">✗</span>', False), ('<span class="tick icon">✓</span>', True),
    ('<b class="col-2 center">✗</b>', False), ('<i title="Included">✓</i>', True), ('<i aria-label="Available">✓</i>', True),
    ('<i aria-label="checkmark">✓</i>', True),
    ('<i title="Not included">✗</i>', False), ('<i title="Not available">✗</i>', False), ('<i class="not-available">✗</i>', False), ('<i class="no-wrap">✓</i>',
    True),
    ('<i class="no-border flex-none">✓</i>', True)])
def test_a_sign_whose_element_says_the_same_or_nothing_is_read(cell, said):
    assert rows("Parking", [cell], field="parking", kind="bool") == [said]


def test_a_doubtful_sign_in_the_cell_itself_or_behind_a_label_is_not_read():
    o = orders.parse(yaml.safe_dump({
        "id": "boats", "title": "Boats", "question": "Is there parking?", "state": "running",
        "fields": {"name": {"type": "str", "required": True}, "url": {"type": "url"}, "parking": {"type": "bool"},
                   "berths": {"type": "int", "required": True}, "engines": {"type": "int"}},
        "where": {"sites": ["boats.example"]}, "how": {"recipes": "off", "person_fields": "off", "structured": {
            "types": ["Product"], "map": {"name": "name", "url": "url"}}}, "much": {"pages_per_day": 5, "budget_share": 0.1}}))

    def said(html):
        page = f"<html lang=en><body><h1>Blue canal barge</h1>{html}<p>Berths: 4</p><p>Engines: 2</p></body></html>"
        found = extract.extract(page.encode(), "https://boats.example/1", "text/html", extract.sent_how(o.how, o.fields))["mapped"]
        return [read_fields(o, r)[0].get("parking") for r in found]
    assert said("<dl><dt>Parking</dt><dd>✓</dd></dl>") == [True] == said("<p>Parking: ✓</p>")
    for html in ('<dl><dt>Parking</dt><dd class="off">✓</dd></dl>', '<p>Parking: <i class="off">✓</i></p>', '<p>Parking: <i title="No">✓</i></p>',
                 '<table><tr><th>Parking</th><td aria-label="no">✓</td></tr></table>'):
        assert said(html) == [None], html


@pytest.mark.parametrize("head", [
    "Salary (K) £", "Amount in thousands (£)", "Price p £", "Budget excl. VAT T €", "Price from (£)", "Umsatz in Mrd. €", "Turnover M €", "Turnover (bn) £",
    "Salary K £", "Price in pence (£)", "Price in lakh (₹)", "Budget (M) €", "Price T €", "Umsatz Mrd €",
    "Omzet mld €", "Milliards €", "Miljoner kr", "Mkr kr", "Tkr kr", "Price in crore (₹)", "Price mn £", "Price MM $", "Price in cents (EUR)",
    "Price centimes €", "Price øre kr", "Hundreds (£)", "Выручка млрд ₽", "Price '000 £", "Price × 1000 (£)", "Prezzo in migliaia €", "Cena w tys. zł",
    "Cena u hiljadama (RSD)", "Precio en miles €", "Price per 100 (£)", "Price dz €"])
def test_a_head_with_any_other_word_gives_no_currency_also_when_the_order_names_it(head):
    assert not any(rows(head, ["45"], label=head))


@pytest.mark.parametrize("head", [
    "Price per night (£)", "Hire fee (£)", "Adult ticket (£)", "Eintritt (£)", "Tarif (£)", "Precio (£)", "Prezzo (£)", "Prijs (£)", "Hyra (£)", "Cijena (£)",
    "Стоимость (£)", "Cena (£)", "Salary (£)", "Amount (£)", "Budget (£)", "Grant (£)", "Turnover (£)", "Value (£)", "Prize (£)", "Wage (£)", "Gehalt (£)",
    "Betrag (£)",
    "Montant (£)", "Importe (£)", "Importo (£)", "Bedrag (£)", "Belopp (£)", "Beløb (£)", "Kwota (£)", "Iznos (£)", "Износ (£)", "Сумма (£)", "Зарплата (£)",
    "Price excl. VAT (£)",
    "Price inc. VAT (£)", "Preis zzgl. MwSt. (£)", "Prix TTC (£)", "Prix HT (£)", "Precio sin IVA (£)", "Prezzo IVA inclusa (£)", "Prijs excl. btw (£)",
    "Pris inkl. moms (£)",
    "Cena bez VAT (£)", "Cena sa PDV (£)", "Цена без НДС (£)", "Price pp (£)", "Weekly rent (£)", "Low season (£)"])
def test_a_head_of_plain_price_words_gives_it(head):
    assert rows(head, ["45"], label=head) == money("45")


def table(*lines, caption="", before="", after="", third="Pier"):
    body = "".join(f"<tr>{line}</tr>" for line in lines)
    o = _order("price", "money", ("Price",))
    grid = f"<table>{caption}<tr><th>Name</th><th>Price (£)</th><th>{third}</th></tr>{body}</table>"
    page = f"<html lang=en><body><h1>Boats</h1>{before}{grid}{after}</body></html>"
    how = extract.sent_how({**o.how, "structured": {**o.how["structured"], "map": {"name": "name"}}}, o.fields)
    found = extract.extract(page.encode(), "https://boats.example/list", "text/html", how)["mapped"]
    return {r["name"]: (read_fields(o, r)[0].get("price") or {}).get("amount") for r in found}


ONE, TWO = "<td>Tern</td><td>45</td><td>East</td>", "<td>Petrel</td><td>70</td><td>West</td>"


@pytest.mark.parametrize("between", [
    "<th>Name</th><th>Price (€)</th><th>Pier</th>", "<td><b>Name</b></td><td><b>Price (€)</b></td><td><b>Pier</b></td>",
    "<th colspan=3>Ireland, prices in €</th>", "<td></td><td>'000</td><td></td>", "<td>Ireland (€)</td><td></td><td></td>",
    "<td>Ireland, EUR</td><td></td><td></td>", "<td>Name</td><td>Price</td><td>Pier</td>",
    "<th>Boat</th><th>Cost</th><th>Where</th>", "<td>In thousands</td><td></td><td></td>", "<td colspan=3>In thousands</td>",
    "<td>Boat</td><td>in thousands</td><td>Where</td>",
    "<td>USA</td><td>dollars</td><td></td>", "<td colspan=3>USA, US dollars</td>", "<td>Boat</td><td>K</td><td>Where</td>",
    "<td>Boat</td><td>x 1000</td><td>Where</td>",
    "<td>Boat</td><td>in 1,000s</td><td>Where</td>", "<td>Boat</td><td>pence</td><td>Where</td>", "<td colspan=3>Preise in Tsd.</td>",
    "<td colspan=3>Цены в тысячах</td>", "<td colspan=3>w tys. zł</td>", f"<td colspan=3>{'Boats of the north shore. ' * 30}In thousands.</td>"])
def test_below_a_second_head_the_first_ones_currency_is_not_used(between):
    got = table(ONE, between, TWO)
    assert got["Tern"] == "45" and got["Petrel"] is None


@pytest.mark.parametrize("caption", ["Prices in thousands of pounds", "In thousands", "Prices in €", "All amounts in EUR", "Figures in '000", "in Mio. Euro",
    "Belopp i tkr", "Цены в тысячах рублей",
    "Prices in pence", "Prices in US dollars", "Prix en francs", "Prix en milliers", "Precios en miles", "Prezzi in migliaia", "Prijzen in duizenden",
    "Priser i tusen",
    "Priser i tusind", "Ceny w tysiącach", "Cene u hiljadama", "Цене у хиљадама", "Umsatz in Milliarden", "Kwoty w mln", "Budget, MSEK", "Budget in TEUR",
    "Prices (x1000)",
    "Priser i øre", "Preise in Rappen", "Ceny w groszach", "Цены в копейках", "Prices in Swiss francs", "Preise in Kronen", "Prices in TRY", "Prices in lakh",
    "In K", "In cents", "Prix en centimes", "Preise in Franken", "Precios en céntimos", "Цены в центах", "Priser i öre", "Priser i danske kroner",
    "Priser i svenska kronor", "Ceny we frankach", "Prezzi in franchi", "Цене у динарима", "Cene u evrima",
    "Turnover in thousands. " + "The boats lie at the north pier. " * 30, "The boats lie at the north pier. " * 30])
def test_a_caption_leaves_the_currency_out(caption):
    assert table(ONE, TWO, caption=f"<caption>{caption}</caption>") == {"Tern": None, "Petrel": None}


@pytest.mark.parametrize("caption", [
    "Boats for hire", "Price list 2027", "Table 3: hire prices", "Unsere Boote", "Precios para niños", "Tarifs pour la saison", "European boats",
    "Цены на лодки", "Central pier", "Boats in France",
    "Bateaux français", "Frankfurt", "Øresund", "Örebro", "Kopenhagen", "Центр города", "Копенгаген"])
def test_a_caption_that_says_nothing_about_the_amounts_stops_nothing(caption):
    assert table(ONE, TWO, caption=f"<caption>{caption}</caption>") == {"Tern": "45", "Petrel": "70"}


@pytest.mark.parametrize("said, both", [("In thousands", None), ("Prices in dollars", None), ("Boats for hire", 1)])
def test_a_figcaption_and_the_caption_of_an_outer_table_are_read_like_a_caption(said, both):
    want = {"Tern": both and "45", "Petrel": both and "70"}
    assert table(ONE, TWO, before="<figure>", after=f"<figcaption>{said}</figcaption></figure>") == want
    assert table(ONE, TWO, before=f"<figure><figcaption><p>{said}</p></figcaption><div>", after="</div></figure>") == want
    assert table(ONE, TWO, before=f"<table><caption>{said}</caption><tr><td>", after="</td></tr></table>") == want


@pytest.mark.parametrize("between", [
    "<td colspan=3>Sailing boats</td>", "<th colspan=3>Ireland</th>", "<td></td><td></td><td></td>", "<td colspan=3></td>",
    "<td>Gull</td><td>on request</td><td>Pier</td>",
    "<td>Gull</td><td>60</td><td>Pier</td>", "<td>Gull</td><td>on request</td><td>£3</td>", "<td>Gull</td><td>1,000</td><td>M</td>",
    "<td>Gull</td><td>£1,000</td><td>K</td>"])
def test_a_section_row_that_says_nothing_about_the_amounts_stops_nothing(between):
    got = table(ONE, between, TWO)
    assert got["Tern"] == "45" and got["Petrel"] == "70"


@pytest.mark.parametrize("cell", ["→", "", "<a href='/t'>→</a>", "more"])
def test_an_empty_head_over_a_column_stops_nothing(cell):
    assert table(ONE.replace("East", cell), TWO.replace("West", cell), third="") == {"Tern": "45", "Petrel": "70"}


def test_a_name_in_a_head_cell_changes_nothing():
    assert table(ONE, TWO.replace("<td>Petrel</td>", "<th>Petrel</th>")) == {"Tern": "45", "Petrel": "70"}


def test_a_price_with_a_note_behind_it_gets_no_currency():
    assert table("<td>Tern</td><td>45 <sup>100</sup></td><td>East</td>", TWO) == {"Tern": None, "Petrel": "70"}


@pytest.mark.parametrize("name, kind, labels, text, value", [
    ("duration", "int", ("Nights", "Days"), "3 nights", 3), ("nights", "int", ("Nights", "Days"), "3 nights", 3),
    ("lessons", "int", ("Lessons", "Weeks"), "9 lessons", 9), ("length", "int", ("Length", "Metres"), "40 ft", 40),
    ("age", "int", ("Age", "Months"), "2 years", 2),
    ("tyg_bredd", "int", (), "140 cm", 140)])
def test_what_was_read_before_a_label_could_be_a_unit_is_read_as_before(name, kind, labels, text, value):
    assert read(name, kind, text, *labels) == value


def test_two_labels_with_two_units_say_none():
    assert read("duration", "int", "9 wks", "Days", "Weeks") is None and read("duration", "int", "9 wks", "Duration", "Weeks") == 9


@pytest.mark.parametrize("name, label, text", [
    ("tables", "Capacity", "40 seats"), ("rooms", "Capacity", "40 people"), ("boats", "Max riders", "12 riders")])
def test_a_label_does_not_turn_a_count_of_things_into_one_of_people(name, label, text):
    assert read(name, "int", text, label) is None
