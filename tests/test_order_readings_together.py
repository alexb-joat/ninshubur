# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Cells where two ways of reading meet: a price with a remark in a value two fields share, an order's own words for no in a page without
closing tags, a day under a label of one small word. All invented."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from ninshubur.explorer import extract
from ninshubur.explorer.reach.orders import read_fields
from ninshubur.orders import Order, OrderError, parse

BASE = "https://walks.example/list"
EUR = {"amount": "119", "currency": "EUR"}
WALK = {"parking": {"type": "bool", "means_yes": ["Garage"], "means_no": ["Street only"]}, "dogs_allowed": {"type": "bool"},
        "doors": {"type": "str"}, "hall": {"type": "str"}}
STARTS = {"labels": {"parking": ["Cars"], "doors": ["Starts"], "hall": ["Starts"]}, "parts": {"doors": "time"}}
READ = {"parking": False, "dogs_allowed": False, "doors": "09:40", "hall": "Fen Hall"}


def order(fields: dict, more: dict) -> Order:
    return parse(yaml.safe_dump({
        "id": "walks", "title": "Walks", "question": "Which walks are there?",
        "fields": {"name": {"type": "str"}, "url": {"type": "url"}, **fields}, "where": {"sites": ["walks.example"], "search": [], "sources": []},
        "how": {"structured": {"types": ["Event"], "map": {"name": "name", "url": "url"}, **more}, "recipes": "off", "person_fields": "off"},
        "much": {"pages_per_day": 5, "budget_share": 0.1}}, sort_keys=False, allow_unicode=True))


def read(o: Order, body: str, lang: str = "en", names: tuple[str, ...] = ("Night walk",)) -> list[dict]:
    """The rows' fields with their types, without name and address, of a page with structured data for these names."""
    data = json.dumps([{"@type": "Event", "name": n, "url": f"{BASE}/{i}" if len(names) > 1 else BASE} for i, n in enumerate(names)])
    page = f'<html lang="{lang}"><body><script type="application/ld+json">{data}</script>{body}</body></html>'
    recs = extract.extract(page.encode(), BASE, "text/html", extract.sent_how(o.how, o.fields))["mapped"]
    return [{k: v for k, v in read_fields(o, r)[0].items() if k not in ("name", "url")} for r in recs]


@pytest.mark.parametrize(("field", "cell", "lang", "want"), [
    ("fee", "Fen Hall, 119 € inkl. MwSt.", "de", {"fee": EUR, "hall": "Fen Hall"}),
    ("fee", "Fen Hall, £12 per night", "en", {"hall": "Fen Hall"}),
    ("fee_per_night", "£12 per night, Fen Hall", "en", {"fee_per_night": {"amount": "12", "currency": "£"}, "hall": "Fen Hall"}),
    ("fee", "from £45, Fen Hall", "en", {"hall": "Fen Hall"}),
    ("fee", "£45–£60, Fen Hall", "en", {}),
    ("length_km", "12,5 km, Fen Hall", "de", {"length_km": 12.5, "hall": "Fen Hall"}),
    ("length_km", "1.250 km, Fen Hall", "de", {"hall": "Fen Hall"}),
    ("length_km", "about 6 km, Fen Hall", "en", {}),
    ("berths", "6 berths, Fen Hall", "en", {"berths": 6, "hall": "Fen Hall"}),
    ("berths", "Fen Hall, 6 dogs", "en", {"hall": "Fen Hall"}),
    ("berths", "2–6 berths, Fen Hall", "en", {}),
    ("berths", "Fen Hall, 0777 123456", "en", {}),
])
def test_a_value_with_a_unit_in_a_label_two_fields_share(field, cell, lang, want):
    kind = {"length_km": "float", "berths": "int"}.get(field, "money")
    o = order({field: {"type": kind}, "hall": {"type": "str"}}, {"labels": {field: ["Entry"], "hall": ["Entry"]}})
    assert read(o, f"<h1>Night walk</h1><dl><dt>Entry</dt><dd>{cell}</dd></dl>", lang) == [want]


@pytest.mark.parametrize("facts", [
    "<table><tr><th>Cars<td>Street only<tr><th>Starts<td>Fen Hall, 09:40<tr><th>Dogs allowed<td>Not permitted</table>",
    "<ul><li>Cars: Street only<li>Starts: Fen Hall, 09:40<li>Dogs allowed: No</ul>",
    "<dl><dt>Cars<dd>Street only<dt>Starts<dd>Fen Hall, 09:40<dt>Dogs allowed<dd>Forbidden</dl>",
])
def test_own_words_for_no_and_a_shared_label_on_a_page_without_closing_tags(facts):
    assert read(order(WALK, STARTS), f"<h1>Night walk</h1>{facts}") == [READ]


def test_two_records_are_filled_from_open_rows_with_a_shared_label_and_own_words():
    rows = ("<table><tr><th>Name<th>Cars<th>Starts<th>Dogs allowed<tr><td>elm  walk<td>Street only<td>Fen Hall, 09:40<td>Not permitted"
            "<tr><td>Oak walk<td>Garage<td>10:15<td>On request</table>")
    assert read(order(WALK, STARTS), rows, names=("Elm walk", "Oak walk")) == [READ, {"parking": True, "doors": "10:15"}]


def test_a_yes_or_no_cannot_share_a_label():
    with pytest.raises(OrderError, match="named for both parking and hall"):
        order(WALK, {"labels": {"parking": ["Site"], "hall": ["Site"]}})


def test_the_page_keeps_an_order_s_own_words_for_yes_and_no():
    """``formFrom`` and ``toBody`` of static/orders.js: the page has no box for these words, so a save must send them back as they were."""
    if (node := shutil.which("node")) is None:
        pytest.skip("node is not installed: the form was not run")
    js = (Path(extract.__file__).parents[1] / "static/orders.js").read_text(encoding="utf-8")
    small = "\n".join(re.findall(r"^  const (?:split|lines|num) = .*$", js, re.M))
    model = js[js.index("  function formFrom("):js.index("  const dirty = ")]
    o = order(WALK, STARTS).to_data()
    code = f"{small}\n{model}\nconsole.log(JSON.stringify(toBody(formFrom({json.dumps(o)})).fields));"
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    assert json.loads(out.stdout) == o["fields"]
