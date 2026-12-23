# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The Orders tab's files under ``static/``: the section and script are in the page, the script draws text only, a state is told by shape,
colour and word, and the keys the spec names are bound. What the page looks like is checked by rendering it (see TESTING.md), not here."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from ninshubur import orders, web, webstate
from tests.test_web import Page
from tests.test_web_orders import get, put

STATIC = Path(web.__file__).parent / "static"
BAD = ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", ".style.", "h('select'", "setAttribute('style'")


@pytest.fixture
def page(home):
    p = Page(home)
    yield p
    p.close()


def src(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_static_orders_section_script_and_tab_order_are_in_the_page():
    index = src("index.html")
    assert 'id="pg-orders" data-page="orders" data-label="Orders"' in index and '<script src="/static/orders.js" defer></script>' in index
    sections = re.findall(r'<section class="pg" id="pg-([a-z]+)"', index)
    assert sections == ["prompts", "results", "orders", "performance"]          # the board's order: Prompts, Results, Orders, Performance


def test_static_orders_script_is_served_with_its_type(page):
    status, head, body = page.get("/static/orders.js")
    assert status == 200 and head["content-type"].startswith("text/javascript") and b"pg-orders" in body
    assert "unsafe-inline" not in page.get("/")[1]["content-security-policy"]


@pytest.mark.parametrize("name", ["orders.js", "panels.js", "results.js"])
def test_static_scripts_draw_text_only_and_link_nowhere_but_the_page(name):
    text = src(name)
    for bad in BAD:
        assert bad not in text, (name, bad)
    assert all(x.strip().startswith("'#") for x in re.findall(r"href: ([^,}]+)", text)), name   # no link is made from crawled text


def test_static_every_order_state_has_a_shape_a_colour_and_a_word():
    css, js = src("panels.css"), src("orders.js")
    for state in (*orders.STATES, "code"):
        rule = re.search(rf"\.os-{state}\{{([^}}]*)\}}", css)
        shape = re.search(rf"\.os-{state} i\{{([^}}]*)\}}", css)
        assert rule and "color:" in rule.group(1), state           # colour
        assert shape and re.search(r"border|background", shape.group(1)), state      # shape
    assert "h('span', { class: 'os os-' + s }, h('i', { 'aria-hidden': 'true' }), s)" in js    # and the word itself, as text
    shapes = {s: re.search(rf"\.os-{s} i\{{([^}}]*)\}}", css).group(1) for s in orders.STATES}
    assert len(set(shapes.values())) == len(shapes)                                      # no two states share a shape


def test_static_the_keys_the_spec_names_are_bound_and_listed():
    js = src("orders.js")
    for key in ("e.key === 'n'", "e.key === 'Enter'", "e.key === 'p'", "e.key === '?'"):
        assert key in js, key
    assert "Keys on the Orders page" in js
    pause = js[js.index("e.key === 'p'"):]
    assert "moveFlow(" in pause[:400]                      # p opens the pause or resume sheet, which asks first


def test_static_every_write_goes_through_the_ask_sheet_and_none_posts_a_confirm_itself():
    js = src("orders.js")
    assert "confirm: true" not in js.replace("order: toBody(S.form), url, confirm: true", "")     # only Try (a fetch the person asked for) sends it
    for path in ("/api/order/save", "/api/order/apply", "/api/order/pause", "/api/order/undo"):
        assert path in js or "'/api/order/' + verb" in js, path
    assert js.count("X.ask(") >= 4


def test_static_a_try_says_why_a_field_is_left_out_and_does_not_count_it_as_filled():
    js = src("orders.js")
    assert "'left out · ' + f.left_why + (f.required ? ' · required, so the record would be refused' : '')" in js
    assert "x.value !== undefined && !x.left_out).length" in js


def test_static_what_a_page_gives_is_added_to_the_form_and_an_older_try_is_not_shown_as_the_forms_answer():
    js = src("orders.js")
    assert "add.addEventListener('click', () => { if (!as) addPath(type, p); });" in js and "f.map[row.name] = p.path;" in js
    assert "const same = t.sig === readSig(S.form);" in js and "!same ? sinceTry(t) : rows.length" in js
    assert "'not shown: a check flagged the text'" in js
    assert js.index("'The order reads no type of data yet. '") < js.index("'The page tried does not carry '")   # no type picked is not a page without data

def test_static_the_records_panel_says_how_full_each_field_is_before_the_rows():
    js = src("orders.js")
    assert js.index("fillBox(o, d.fill),") < js.index("t.rows.length ? X.orderTable(")
    assert "'left out of ' + plural(l.records, 'record', 'records') + ': ' + l.why" in js and "' not in the table: ' + r.why" in js


def test_static_csv_and_json_are_shown_as_text_to_copy_and_no_script_makes_a_url():
    panels = src("panels.js")
    assert "showOrderFile" in panels and "createObjectURL" not in panels and "download" not in panels.replace("no download", "")
    assert panels.count("navigator.clipboard.writeText") == 1
    for name in ("orders.js", "results.js"):
        assert "X.showOrderFile(" in src(name) and "saveOrderFile" not in src(name)


def test_static_menu_button_closes_on_a_second_press_and_is_a_menu_not_a_select():
    js = src("panels.js")
    assert "btn.addEventListener('click', () => (list ? close(true) : open()))" in js
    assert "pointerdown" in js and "'Escape'" in js and "aria-expanded" in js


def test_static_the_tab_bar_wraps_and_the_two_column_pages_stay_two_columns_at_1000px():
    css = src("panels.css")
    assert re.search(r"\.pages\{display:flex;flex-wrap:wrap;max-width:100%", css)        # six tabs scrolled the page sideways at 390 px
    assert "@media (max-width:900px){.or-lay,.or-od{grid-template-columns:minmax(0,1fr)}}" in css     # the design width is 1000 px


def test_static_field_types_in_the_menu_are_the_ten_of_the_schema():
    from ninshubur.schemas import _TYPES
    assert set(webstate.FIELD_TYPES) == _TYPES and len(webstate.FIELD_TYPES) == 10


def test_static_the_pages_files_are_in_the_package_data():
    pyproject = (Path(web.__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert "static" in pyproject


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed: the scripts were not parsed")
@pytest.mark.parametrize("name", ["orders.js", "panels.js", "results.js"])
def test_static_scripts_parse(name):
    subprocess.run([shutil.which("node"), "--check", str(STATIC / name)], capture_output=True, text=True, timeout=30, check=True)  # noqa: S603


def test_static_order_list_names_the_types_the_picker_and_the_min_pages(page, home):
    put(home)
    s, got = get(page, "/api/orders")
    assert got["types"] == list(webstate.FIELD_TYPES) and got["min_pages"] == 20
    s, got = get(page, "/api/orders?brief=1")
    assert s == 200 and got == {"orders": [{"id": "courses-ml", "title": "Free machine-learning courses", "state": "draft"}]}
    s, got = get(page, "/api/order/results?id=courses-ml")
    assert got["types"]["price"] == "float" and got["table"]["rows"] == []
