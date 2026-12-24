# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One label or column that holds two fields (``how.structured.parts``): the time and the place of "Starts: North Hall, 09:40", the two ends of
"Alder - Brook". The table of cells holds right cuts and traps, all invented; a trap that could be read two ways gives two empty cells."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from ninshubur import orders, webwrites
from ninshubur.explorer import extract
from ninshubur.orders import OrderError, parse

BASE = "https://walks.example/list"
FIELDS = {"name": {"type": "str"}, "url": {"type": "url"}, "doors": {"type": "str"}, "hall": {"type": "str"}, "fee": {"type": "money"},
          "seats": {"type": "int"}, "from": {"type": "str"}, "to": {"type": "str"}}
TIME = {"labels": {"doors": ["Starts"], "hall": ["Starts"]}, "parts": {"doors": "time"}}
FEE = {"labels": {"fee": ["Entry"], "hall": ["Entry"]}}
SEATS = {"labels": {"seats": ["Room"], "hall": ["Room"]}}
PATH = {"labels": {"from": ["Path"], "to": ["Path"]}, "parts": {"from": "before", "to": "after"}}


def order(more: dict, fields: dict = FIELDS, recipes: str = "off") -> orders.Order:
    return parse(yaml.safe_dump({
        "id": "walks", "title": "Walks", "question": "Which walks are there?", "fields": fields,
        "where": {"sites": ["walks.example"], "search": [], "sources": []},
        "how": {"structured": {"types": ["Event"], "map": {"name": "name", "url": "url"}, **more}, "recipes": recipes, "person_fields": "off"},
        "much": {"pages_per_day": 5, "budget_share": 0.1}}, sort_keys=False, allow_unicode=True))


def one(facts: str, more: dict) -> dict:
    own = f'<script type="application/ld+json">{json.dumps({"@type": "Event", "name": "Night walk", "url": BASE})}</script>'
    o = order(more)
    [rec] = extract.extract(f"<html><body>{own}<h1>Night walk</h1>{facts}</body></html>".encode(), BASE, "text/html",
                            extract.sent_how(o.how, o.fields))["mapped"]
    return {k: v for k, v in rec.items() if k not in ("name", "url")}


# (the order, the cell, what the first field gets, what the second gets); "" is an empty cell
CELLS = [
    # a time and a text
    (TIME, "North Hall, 09:40", "09:40", "North Hall"),
    (TIME, "09:40, North Hall", "09:40", "North Hall"),
    (TIME, "09:40 North Hall", "09:40", "North Hall"),
    (TIME, "North Hall 09:40", "09:40", "North Hall"),
    (TIME, "North Hall at 09:40", "09:40", "North Hall"),
    (TIME, "North Hall (09:40)", "09:40", "North Hall"),
    (TIME, "North Hall - 7 pm", "7 pm", "North Hall"),
    (TIME, "7.30pm, The Old Mill", "7.30pm", "The Old Mill"),
    (TIME, "Kulturhaus, 19 Uhr", "19 Uhr", "Kulturhaus"),
    (TIME, "Salle Verte, 19h30", "19h30", "Salle Verte"),
    (TIME, "Дом культуры, 19:00", "19:00", "Дом культуры"),
    (TIME, "North Hall | 09:40", "09:40", "North Hall"),
    (TIME, "Sun Inn, 18:15", "18:15", "Sun Inn"),
    (TIME, "Stoke-by-Water, 18:15", "18:15", "Stoke-by-Water"),
    (TIME, "Hall 4, 18:15", "18:15", "Hall 4"),
    (TIME, "North Hall, 09:40, upper floor", "09:40", ""),
    (TIME, "09:40", "09:40", ""),
    (TIME, "Fri 12 March, 09:40", "09:40", ""),                # the rest is a day, and hall asks for no day
    (TIME, "Friday, 09:40, North Hall", "09:40", ""),
    (TIME, "£5, 09:40, North Hall", "09:40", ""),
    (TIME, "Doors 09:40", "09:40", ""),
    (TIME, "09:40, daily", "09:40", ""),
    (TIME, "North Hall", "", ""),
    (TIME, "North Hall, 09:40 or 11:00", "", ""),
    (TIME, "North Hall, 09:40 - 11:00", "", ""),
    (TIME, "North Hall, 09:40-11:00", "", ""),
    (TIME, "North Hall, 10 - 11 pm", "", ""),
    (TIME, "North Hall, until 22:00", "", ""),
    (TIME, "North Hall, not 09:40", "", ""),
    (TIME, "North Hall, about 09:40", "", ""),
    (TIME, "North Hall, 25:40", "", ""),
    (TIME, "North Hall, 9.40", "", ""),
    (TIME, "Fri 09:40 North Hall", "", ""),
    (TIME, "09:40 sharp", "", ""),
    (TIME, "North Hall, ratio 3:2", "", ""),
    (TIME, "North Hall, noon", "", ""),
    (TIME, "North Hall, 09:40, call 0777 123456", "", ""),
    (TIME, "12 Elm Street, 09:40", "", ""),
    (TIME, "Ask Jane, 09:40", "", ""),
    (TIME, "Chapter 09:40:12", "", ""),
    # an amount and a text
    (FEE, "£5, North Hall", "£5", "North Hall"),
    (FEE, "North Hall, £5", "£5", "North Hall"),
    (FEE, "North Hall (12.50 €)", "12.50 €", "North Hall"),
    (FEE, "EUR 1,250; Great Barn", "EUR 1,250", "Great Barn"),
    (FEE, "25 euro, Great Barn", "25 euro", "Great Barn"),
    (FEE, "£5 - Great Barn", "£5", "Great Barn"),
    (FEE, "Hall 4, £5", "£5", "Hall 4"),
    (FEE, "£5 per person, Great Barn", "£5 per person", "Great Barn"),   # whether the remark fits is asked of any amount later
    (FEE, "£5", "£5", ""),
    (FEE, "£5, 19:30", "£5", ""),
    (FEE, "Great Barn", "", ""),
    (FEE, "£5 - £8, Great Barn", "", ""),
    (FEE, "5 - £8, Great Barn", "", ""),
    (FEE, "£5, £8 at the door", "", ""),
    (FEE, "5, Great Barn", "", ""),
    (FEE, "Pound Lane, 5 seats", "", ""),
    (FEE, "Eurostar 5, Great Barn", "", ""),
    (FEE, "not £5, Great Barn", "", ""),
    (FEE, "£5, 12 Elm Street", "", ""),
    # a number and a text
    (SEATS, "12 seats, Great Barn", "12 seats", "Great Barn"),
    (SEATS, "Great Barn, 12", "12", "Great Barn"),
    (SEATS, "Great Barn (1,250)", "1,250", "Great Barn"),
    (SEATS, "Great Barn / 80 seats", "80 seats", "Great Barn"),
    (SEATS, "12", "12", ""),
    (SEATS, "Great Barn", "", ""),
    (SEATS, "Hall 4, 12 seats", "", ""),
    (SEATS, "10 - 12, Great Barn", "", ""),
    (SEATS, "2nd floor, Great Barn", "", ""),
    (SEATS, "Great Barn 12", "", ""),
    (SEATS, "Unit 4B, Great Barn", "", ""),
    (SEATS, "£5, Great Barn", "", ""),
    (SEATS, "7 pm, Great Barn", "", ""),
    (SEATS, "12 March, Great Barn", "", ""),
    (SEATS, "80%, Great Barn", "", ""),
    (SEATS, "up to 12, Great Barn", "", ""),
    # two ends
    (PATH, "Alder - Brook", "Alder", "Brook"),
    (PATH, "Alder – Brook", "Alder", "Brook"),
    (PATH, "Alder → Brook", "Alder", "Brook"),
    (PATH, "Alder -> Brook", "Alder", "Brook"),
    (PATH, "Stoke-by-Water - Brook", "Stoke-by-Water", "Brook"),
    (PATH, "Upper Alder — Saint-Brook", "Upper Alder", "Saint-Brook"),
    (PATH, "Берёзовка — Ольховка", "Берёзовка", "Ольховка"),
    (PATH, "alder - brook", "alder", "brook"),
    (PATH, "Alder", "", ""),
    (PATH, "Alder-Brook", "", ""),
    (PATH, "Stoke-by-Water", "", ""),
    (PATH, "Alder - Cove - Brook", "", ""),
    (PATH, "Alder–Cove - Brook", "", ""),
    (PATH, "Alder -Brook", "", ""),
    (PATH, "Alder - ", "", ""),
    (PATH, "Alder ↔ Brook", "", ""),
    (PATH, "Alder to Brook", "", ""),
    (PATH, "Alder - Brook and back", "", ""),
    (PATH, "Alder - Brook via Cove", "", ""),
    (PATH, "Alder - closed", "", ""),
    (PATH, "Alder - 12 km", "", ""),
    (PATH, "Alder, Brook", "", ""),
    (PATH, "Alder - Brook (daily)", "", ""),
    (PATH, "Alder - 0777 123456", "", ""),
    (PATH, "Alder - 12 Elm Street", "", ""),
]


@pytest.mark.parametrize(("how", "cell", "first", "second"), CELLS)
def test_a_shared_cell_gives_each_field_its_part_or_neither(how, cell, first, second):
    [label], names = {x for xs in how["labels"].values() for x in xs}, list(how["labels"])
    want = {n: v for n, v in zip(names, (first, second), strict=True) if v}
    assert one(f"<table><tr><th>{label}</th><td>{cell}</td></tr></table>", how) == want
    assert one(f"<p>{label}: {cell}</p>", how) == want


def test_the_table_of_cells_is_half_traps():
    traps = sum(not (first and second) for _, _, first, second in CELLS)
    assert len(CELLS) >= 80 and 2 * traps >= len(CELLS)


def test_a_column_and_blocks_are_cut_too():
    o = order({"labels": TIME["labels"] | PATH["labels"], "parts": TIME["parts"] | PATH["parts"]},
              {k: v for k, v in FIELDS.items() if k not in ("fee", "seats")})
    table = ("<table><tr><th>Name</th><th>Path</th><th>Starts</th></tr><tr><td>Fen walk</td><td>Alder - Brook</td><td>North Hall, 09:40</td></tr>"
             "<tr><td>Hill walk</td><td>Alder - Cove - Brook</td><td>10:15, Old Mill</td></tr></table>")
    cards = "".join(f"<div><h2>{n}</h2><p>Path: {p}</p><p>Starts: {s}</p></div>" for n, p, s in (
        ("Fen walk", "Alder - Brook", "North Hall, 09:40"), ("Hill walk", "Cove → Brook", "10:15, Old Mill")))
    for body, second in ((table, {}), (cards, {"from": "Cove", "to": "Brook"})):
        got = extract.extract(f"<html><body>{body}</body></html>".encode(), BASE, "text/html", extract.sent_how(o.how, o.fields))["mapped"]
        assert [{k: v for k, v in r.items() if k != "url"} for r in got] == [
            {"name": "Fen walk", "from": "Alder", "to": "Brook", "doors": "09:40", "hall": "North Hall"},
            {"name": "Hill walk", **second, "doors": "10:15", "hall": "Old Mill"}]


def test_a_label_of_one_field_is_read_whole_beside_a_shared_one():
    how = {"labels": {"doors": ["Starts"], "hall": ["Starts", "Where to"]}, "parts": {"doors": "time"}}
    assert one("<p>Starts: 09:40</p><p>Where to: North Hall</p>", how) == {"doors": "09:40", "hall": "North Hall"}
    assert one("<p>Starts: North Hall, 09:40</p><p>Where to: North Hall</p>", how) == {"doors": "09:40", "hall": "North Hall"}
    assert one("<p>Starts: North Hall, 09:40</p><p>Where to: Old Mill</p>", how) == {"doors": "09:40"}
    assert one("<p>Starts: North Hall, 09:40</p><p>Starts: North Hall, 11:00</p>", how) == {}


# -- a way with two ends that the order doesn't tell apart ---------------------------------------------------------------------
@pytest.mark.parametrize(("label", "cell", "want"), [
    ("Path", "Alder - Brook", {}), ("Path", "Alder → Brook", {}), ("Path", "Alder - Cove - Brook", {}),
    ("Path", "Alder", {"from": "Alder"}), ("Path", "Alder-Brook", {"from": "Alder-Brook"}),
    ("Origin", "London - Victoria", {"from": "London - Victoria"}), ("From", "London - Victoria", {"from": "London - Victoria"}),
])
def test_both_ends_of_a_way_do_not_fill_one_end(label, cell, want):
    assert one(f"<p>{label}: {cell}</p>", {"labels": {"from": ["Path", "Origin"]}}) == want


def test_another_field_keeps_a_value_with_a_dash():
    assert one("<p>Path: Alder - Brook</p>", {"labels": {"hall": ["Path"]}}) == {"hall": "Alder - Brook"}


# -- a label that is one filler word -------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("label", "facts", "want"), [
    ("At", "<p>At: North Hall</p>", {"hall": "North Hall"}), ("At", "<dl><dt>AT</dt><dd>North Hall</dd></dl>", {"hall": "North Hall"}),
    ("At", "<p>At the gate: North Hall</p>", {}), ("At", "<p>In: North Hall</p>", {}), ("At", "<p>At: 12 Elm Street</p>", {}),
    ("At", "<p>At: Mill House 12</p>", {"hall": "Mill House 12"}), ("To", "<p>To: Mill House 12</p>", {}), ("To", "<p>To: Brook</p>", {"hall": "Brook"}),
    ("At", "<p>At: North Hall</p><p>By: Ferry</p><p>In: May</p>", {"hall": "North Hall"}),
])
def test_a_label_of_one_filler_word_is_matched_whole(label, facts, want):
    assert one(facts, {"labels": {"hall": [label]}}) == want


def test_a_filler_label_counts_only_when_the_order_names_it():
    assert one("<p>To: Brook</p>", {}) == {}
    assert one("<p>To: Brook</p>", {"labels": {"to": ["To"]}}) == {"to": "Brook"}


# -- the order's file ------------------------------------------------------------------------------------------------------------
def test_the_file_keeps_the_parts_and_can_be_edited():
    o = order(TIME)
    assert o.how["structured"]["parts"] == {"doors": "time"} and parse(orders.render(o)) == o
    assert "parts" not in order({}).how["structured"]
    assert extract.sent_how(o.how, o.fields)["structured"]["parts"] == {"doors": "time", "hall": "rest"}
    assert "parts" not in extract.sent_how(order({"labels": {"hall": ["Path"]}}).how, FIELDS)["structured"]
    new = orders.edited(order({}), ['how.structured.labels={from: [Path], to: [Path]}', "how.structured.parts={from: before, to: after}"])
    assert new.how["structured"]["parts"] == PATH["parts"]


def test_the_preview_says_who_gets_what():
    assert orders.who_gets_what(order({"labels": TIME["labels"] | PATH["labels"], "parts": TIME["parts"] | PATH["parts"]})) == [
        "Starts: doors takes the time, hall the rest", "Path: from takes what stands before the dash, to what stands after it"]
    assert orders.who_gets_what(order(FEE)) == ["Entry: fee takes the amount, hall the rest"]
    assert orders.who_gets_what(order({})) == [] and orders.who_gets_what(order({"labels": {"hall": ["Path"]}})) == []


WHO = ("; a label can fill two fields only when one is a text and the other an int, a float or a money, or when how.structured.parts says which text "
       "takes the time, or what stands before and after the dash: ")


@pytest.mark.parametrize(("more", "says"), [
    ({"labels": TIME["labels"]}, "how.structured.labels: 'Starts' is named for both doors and hall" + WHO
     + "{doors: time} or {doors: before, hall: after}"),
    ({"labels": PATH["labels"], "parts": {"from": "before"}}, "how.structured.labels: 'Path' is named for both from and to" + WHO
     + "{from: time} or {from: before, to: after}"),
    ({"labels": PATH["labels"], "parts": {"from": "before", "to": "before"}}, "how.structured.labels: 'Path' is named for both from and to" + WHO
     + "{from: time} or {from: before, to: after}"),
    ({"labels": {"fee": ["Entry"], "seats": ["entry:"]}}, "how.structured.labels: 'entry:' is named for both fee and seats" + WHO
     + "{fee: time} or {fee: before, seats: after}"),
    ({"labels": {n: ["Entry"] for n in ("fee", "seats", "hall")}},
     "how.structured.labels: 'Entry' is named for fee and seats and hall; a label can fill two fields at most"),
    ({"labels": {"name": ["Walk"], "fee": ["Walk"]}},
     "how.structured.labels: 'Walk' is named for both name and fee; name holds the thing's name, and a name is never cut"),
    ({**TIME, "parts": ["time"]}, "how.structured.parts must be a mapping, got list"),
    ({**TIME, "parts": {"gate": "time"}}, "how.structured.parts: 'gate' is not a declared field (fields: name, url, doors, hall, fee, seats, from, to)"),
    ({**TIME, "parts": {"doors": "clock"}}, "how.structured.parts.doors must be one of time, before, after, got 'clock'"),
    ({**FEE, "parts": {"fee": "before"}}, "how.structured.parts: fee is a money, and only a field of type enum or str takes a part named here"),
    ({**TIME, "parts": {"doors": "time", "to": "after"}},
     "how.structured.parts: to shares no label with another field; name the same label for both under how.structured.labels"),
])
def test_an_order_that_does_not_say_who_gets_what_is_refused(more, says):
    with pytest.raises(OrderError) as e:
        order(more)
    assert str(e.value) == says


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_order_page_keeps_the_parts():
    js = (Path(orders.__file__).parent / "static" / "orders.js").read_text(encoding="utf-8")
    run = f"""const split = (s) => String(s).split(',').map((x) => x.trim()).filter(Boolean), lines = (s) => String(s).split('\\n').filter(Boolean),
  num = Number;
{js[js.index("  function formFrom(o)"):js.index("  const dirty = ")]}
const f = formFrom({json.dumps(order(PATH).to_data())}); const same = toBody(f).how.structured;
f.fields = f.fields.filter((r) => r.name !== 'to'); console.log(JSON.stringify([same, toBody(f).how.structured]));"""
    same, less = json.loads(subprocess.run(["node", "-e", run], capture_output=True, text=True, timeout=30, check=True).stdout)
    assert same["parts"] == PATH["parts"] and less["labels"] == {"from": ["Path"]}
    left = webwrites._without_lone_parts({"how": {"structured": less}})["how"]["structured"]   # the server drops the part that is left alone
    assert left["labels"] == {"from": ["Path"]} and "parts" not in left
