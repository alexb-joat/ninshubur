# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The recipe reader (``extract.recipe_records``), the code that follows a recipe on a page. It runs only inside the parser sandbox;
these tests call ``extract`` in-process as the sandbox does, and the fences through the real sandbox where bwrap can run."""
from __future__ import annotations

import json
import random
import statistics
import time

import pytest

from ninshubur import recipes
from ninshubur.explorer import extract as ex
from ninshubur.explorer.extract import extract
from ninshubur.explorer.sandbox import Sandbox, SandboxError, check_output
from ninshubur.parse.htmltree import parse_html
from tests.test_explorer_sandbox import needs_bwrap

URL = "https://shop.example/list"


def how(recipe: dict, *, structured=None, need=("name",), switch="on", person="off") -> dict:
    r = recipes.from_data({"recipe": 1, "id": "t-recipe", "order": "things", "site": "shop.example", "shape": "/list", "version": 3,
                           "provenance": {"by": "hand", "date": "2026-12-15", "pages": [], "n": 0, "agreement": "0/0"}, **recipe})
    return {"structured": structured, "recipes": switch, "person_fields": person, "recipe": r.wire(need=need)}


def read(body: str, h: dict, url: str = URL) -> dict:
    o = extract(body.encode(), url, "text/html", h)
    return check_output(json.dumps(o).encode(), 2_000_000, mapped=True, recipe="recipe" in h)


LIST = """<html><body><h1>Things</h1><ul class='things'>
<li class='thing'><a href='/t/1' title='One'>One <b>thing</b></a><span class='price'>Price: 3.50 EUR</span></li>
<li class='thing'><a href='/t/2' title='Two'>Two</a><span class='price'>Price: 4.00 EUR</span></li>
<li class='thing' hidden><a href='/t/3'>Hidden Thing</a><span class='price'>Price: 1.00 EUR</span></li>
<li class='thing' style='display: none'><a href='/t/4'>Styled Away</a></li>
<li class='thing'><a href='/t/5'>Five <span aria-hidden='true'>SECRET</span>here</a></li>
</ul></body></html>"""
LIST_RECIPE = {"record": [{"tag": "li", "class": ["thing"]}],
               "fields": {"name": {"path": [{"tag": "a"}]}, "link": {"path": [{"tag": "a"}], "take": "href"},
                          "price": {"path": [{"tag": "span", "class": ["price"]}], "after": "Price: ", "before": " EUR"}}}


def test_a_list_page_gives_one_record_a_root_with_cuts_and_links_made_absolute():
    o = read(LIST, how(LIST_RECIPE))
    assert o["mapped"] == [{"name": "One thing", "link": "https://shop.example/t/1", "price": "3.50"},
                           {"name": "Two", "link": "https://shop.example/t/2", "price": "4.00"},
                           {"name": "Five here", "link": "https://shop.example/t/5"}]
    assert o["recipe"] == {"id": "t-recipe", "v": 3, "used": True, "roots": 3, "records": 3}


def test_a_hidden_node_is_never_a_root_and_its_text_is_never_read():
    o = read(LIST, how(LIST_RECIPE))
    text = json.dumps(o["mapped"])
    assert "Hidden Thing" not in text and "Styled Away" not in text and "SECRET" not in text


def test_a_hidden_ancestor_of_a_root_hides_it():
    body = "<html><body><div hidden><p class='n'>Secret Name</p></div><p class='n'>Shown Name</p></body></html>"
    o = read(body, how({"record": [{"tag": "p", "class": ["n"]}], "fields": {"name": {}}}))
    assert o["mapped"] == [{"name": "Shown Name"}]


def test_a_detail_page_is_one_record_from_the_whole_page():
    body = ("<html><body><h1 itemprop='name'>Big Lamp</h1><p>Made by <i class='maker'>Larch Works</i></p>"
            "<time datetime='2027-02-01'>1 Feb</time></body></html>")
    r = {"record": [], "fields": {"name": {"path": [{"tag": "h1", "attr": {"itemprop": "name"}}]},
                                  "maker": {"path": [{"tag": "*", "class": ["maker"]}]},
                                  "when": {"path": [{"tag": "time"}], "take": "datetime"},
                                  "page": {"take": "page"}}}
    o = read(body, how(r))
    assert o["mapped"] == [{"name": "Big Lamp", "maker": "Larch Works", "when": "2027-02-01", "page": URL}]


def test_nth_and_child_pick_by_position_under_each_parent():
    body = "<table><tr><th>A</th><th>B</th></tr><tr><td>a1</td><td>b1</td></tr><tr><td>a2</td><td>b2</td></tr></table>"
    r = {"record": [{"tag": "table"}, {"tag": "tr", "in": "child"}],
         "fields": {"name": {"path": [{"tag": "td", "in": "child", "nth": 1}]}, "b": {"path": [{"tag": "td", "in": "child", "nth": 2}]}}}
    o = read(body, how(r))
    assert o["mapped"] == [{"name": "a1", "b": "b1"}, {"name": "a2", "b": "b2"}]  # the header row has no name: no record


def test_a_root_without_a_required_field_is_no_record():
    o = read(LIST, how({**LIST_RECIPE, "fields": {**LIST_RECIPE["fields"]}}, need=("name", "price")))
    assert [r["name"] for r in o["mapped"]] == ["One thing", "Two"]


def test_a_cut_whose_text_is_missing_gives_no_value_never_the_whole_text():
    r = {"record": [{"tag": "li"}], "fields": {"name": {"path": [{"tag": "a"}]},
                                               "price": {"path": [{"tag": "span"}], "after": "Cost: "}}}
    o = read(LIST, how(r))
    assert all("price" not in x for x in o["mapped"])


def test_a_page_the_recipe_does_not_match_gives_no_record_and_says_so():
    o = read("<html><body><p>Nothing listed this week.</p></body></html>", how(LIST_RECIPE))
    assert o["mapped"] == []
    assert o["recipe"] == {"id": "t-recipe", "v": 3, "used": True, "roots": 0, "records": 0}


def test_a_json_page_read_with_a_recipe_answers_with_the_recipe_unused_and_is_not_refused():
    """A site can answer a recipe's shape with JSON. The answer still carries the ``recipe`` key the parent asks for (unused, no
    counts), so the parent's check passes and the site is not stopped as ``parser_output_invalid``."""
    body = json.dumps({"@type": "Event", "name": "Lamp Fair"}).encode()
    o = extract(body, URL, "application/json", how(LIST_RECIPE))
    checked = check_output(json.dumps(o).encode(), 2_000_000, mapped=True, recipe=True)
    assert checked["recipe"] == {"id": "t-recipe", "v": 3, "used": False, "roots": 0, "records": 0}
    assert checked["mapped"] == []


def test_a_value_keeps_the_page_order_of_a_nodes_own_text_and_its_childrens_text():
    body = "<html><body><p class='d'>Deadline: <b>1 March</b> 2027</p><p class='n'>The <i>Big</i> Lamp <b>Fair</b>!</p></body></html>"
    r = {"record": [], "fields": {"name": {"path": [{"tag": "p", "class": ["n"]}]},
                                  "when": {"path": [{"tag": "p", "class": ["d"]}], "after": "Deadline: "}}}
    o = read(body, how(r))
    assert o["mapped"] == [{"name": "The Big Lamp Fair !", "when": "1 March 2027"}]


WALK =("recipe_records", "_by_recipe", "_field_value", "_visible_text")


def test_the_recipe_walk_lives_only_in_the_sandboxed_extract_module():
    """A recipe is data: the code that walks a page with it is in explorer/extract.py, which runs only inside the parser sandbox.
    No other module of the package names that code, so the parent checks a recipe and sends it, and never follows one itself."""
    import ast
    from pathlib import Path
    pkg = Path(ex.__file__).resolve().parents[1]
    named = []
    for f in sorted(pkg.rglob("*.py")):
        if f == Path(ex.__file__).resolve():
            continue
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            name = n.attr if isinstance(n, ast.Attribute) else n.id if isinstance(n, ast.Name) else None
            names = [a.name for a in n.names] if isinstance(n, ast.ImportFrom) and n.module and n.module.endswith("extract") else []
            named += [f"{f.relative_to(pkg)}: {x}" for x in [name, *names] if x in WALK]
    assert named == []


def test_a_recipe_adds_no_link_to_follow_and_the_page_is_otherwise_read_the_same():
    """A recipe names no URL and causes no fetch: the links the page offers the frontier are the same with and without it."""
    plain = extract(LIST.encode(), URL, "text/html", None)
    with_recipe = extract(LIST.encode(), URL, "text/html", how(LIST_RECIPE))
    assert with_recipe["mapped"] and with_recipe["links"] == plain["links"]
    assert with_recipe["hidden_links"] == plain["hidden_links"]


def test_structured_data_wins_and_the_recipe_is_not_used():
    ld = json.dumps({"@type": "Product", "name": "From JSON-LD"})
    body = LIST.replace("<body>", f"<body><script type='application/ld+json'>{ld}</script>")
    o = read(body, how(LIST_RECIPE, structured={"types": ["Product"], "map": {"name": "name"}}))
    assert o["mapped"] == [{"name": "From JSON-LD"}]
    assert o["recipe"]["used"] is False and o["recipe"]["records"] == 0


def test_structured_data_that_found_nothing_lets_the_recipe_read():
    o = read(LIST, how(LIST_RECIPE, structured={"types": ["Product"], "map": {"name": "name"}}))
    assert len(o["mapped"]) == 3 and o["recipe"]["used"] is True


@pytest.mark.parametrize("switch,person", [("off", "off"), ("on", "on"), ("on", True), (None, "off")])
def test_no_recipe_runs_unless_the_switch_is_on_and_person_fields_are_off(switch, person):
    o = read(LIST, how(LIST_RECIPE, switch=switch, person=person))
    assert o["mapped"] == [] and o["recipe"]["used"] is False


def test_a_recipe_the_sandbox_does_not_accept_is_not_used():
    h = how(LIST_RECIPE)
    h["recipe"]["fields"]["name"]["value"] = "Free money"    # a constant, which the format has no key for
    o = read(LIST, h)
    assert o["mapped"] == [] and o["recipe"]["used"] is False
    h = how(LIST_RECIPE)
    h["recipe"]["record"] = [{"tag": "li"}] * 50                # over the step cap
    assert read(LIST, h)["mapped"] == []


def test_without_a_recipe_the_answer_has_no_recipe_key():
    o = extract(LIST.encode(), URL, "text/html", {"structured": None, "recipes": "on", "person_fields": "off"})
    assert "recipe" not in o and o["mapped"] == []


def test_check_output_refuses_a_recipe_key_it_did_not_ask_for_and_a_bad_one():
    o = extract(LIST.encode(), URL, "text/html", how(LIST_RECIPE))
    raw = json.dumps(o).encode()
    with pytest.raises(SandboxError, match="unexpected keys"):
        check_output(raw, 2_000_000, mapped=True)
    bad = dict(o, recipe={**o["recipe"], "records": -1})
    with pytest.raises(SandboxError):
        check_output(json.dumps(bad).encode(), 2_000_000, mapped=True, recipe=True)
    bad = dict(o, recipe={**o["recipe"], "text": "page text"})
    with pytest.raises(SandboxError):
        check_output(json.dumps(bad).encode(), 2_000_000, mapped=True, recipe=True)


# -- every value is a piece of the page --------------------------------------------------------------------------------------
def _visible_texts(body: str) -> list[str]:
    doc = parse_html(body.encode(), keep_attrs=ex.KEEP)
    out = []
    for n in doc.find_all():
        if not ex._hidden(n):
            out.append(ex._visible_text(n, [10 ** 9]))
            out += [v for k, v in n.attrs.items()]
    return out


def test_every_value_any_recipe_gives_is_a_contiguous_piece_of_one_visible_node_or_attribute():
    """A property over many random recipes on a page with hidden nodes and look-alike text: each value is found whole in one
    visible node's text or one attribute (an href made absolute aside), and never only in a hidden one."""
    rnd = random.Random(7)
    tags, classes = ["li", "a", "span", "b", "*", "ul", "p"], ["thing", "price", "things"]
    cuts = ["Price: ", " EUR", "One", " ", "T", "e"]
    pieces = _visible_texts(LIST)
    for _ in range(400):
        def step():
            s = {"tag": rnd.choice(tags)}
            if rnd.random() < 0.4:
                s["class"] = [rnd.choice(classes)]
            if rnd.random() < 0.3:
                s["nth"] = rnd.randint(1, 3)
            if rnd.random() < 0.3:
                s["in"] = "child"
            return s
        rule = {"path": [step() for _ in range(rnd.randint(0, 3))]}
        if rnd.random() < 0.5:
            rule["after"] = rnd.choice(cuts)
        if rnd.random() < 0.5:
            rule["before"] = rnd.choice(cuts)
        if rnd.random() < 0.2:
            rule["take"] = rnd.choice(["title", "href"])
        r = {"record": [step() for _ in range(rnd.randint(0, 2))], "fields": {"name": rule}}
        for rec in read(LIST, how(r))["mapped"]:
            v = rec["name"]
            if v.startswith("https://shop.example/"):
                v = v[len("https://shop.example"):]
            assert any(v in p for p in pieces), (r, v)
            assert "SECRET" not in v and "Hidden Thing" not in v and "Styled Away" not in v


def _blocks(empty: int, full: int) -> str:
    """A list page whose first blocks are empty (a letter bar, a filter row) and whose others name one thing each."""
    return ("<html><body>" + "<div class='e'><h3></h3></div>" * empty
            + "".join(f"<div class='e'><h3>Thing {i}</h3></div>" for i in range(full)) + "</body></html>")


BLOCKS = {"record": [{"tag": "div", "class": ["e"]}], "fields": {"name": {"path": [{"tag": "h3"}]}}}


def test_a_block_that_gives_no_record_takes_no_place_among_the_50():
    o = read(_blocks(20, 40), how(BLOCKS))
    assert [r["name"] for r in o["mapped"]] == [f"Thing {i}" for i in range(40)]
    assert o["recipe"] == {"id": "t-recipe", "v": 3, "used": True, "roots": 50, "records": 40} and o["mapped_notes"] == []


def test_a_page_with_more_than_50_records_gives_the_first_50_and_says_so():
    o = read(_blocks(20, 80), how(BLOCKS))
    assert [r["name"] for r in o["mapped"]] == [f"Thing {i}" for i in range(50)]
    assert o["recipe"]["records"] == 50 and o["mapped_notes"] == [
        "the recipe gave 50 records, the most for one page; 100 blocks of the page match it"]
    assert read(_blocks(0, 50), how(BLOCKS))["mapped_notes"] == []


# -- cost ---------------------------------------------------------------------------------------------------------------------
def _worst_page() -> bytes:
    """1 MB: 11,500 blocks of three nested divs and a span (46,000 nodes), the shape that makes a descendant step after a
    descendant step costly."""
    flat = "<div class='a'><div class='a'><div class='a'><span class='b'>x</span></div></div></div>" * 11_500
    return (f"<html><body>{flat}</body></html>").encode()[: 1_000_000]


WORST = {"record": [{"tag": "*"}] * 3, "fields": {"name": {"path": [{"tag": "*"}] * 6, "after": "x", "before": "y"}}}


def test_the_visit_budget_bounds_the_walk_and_says_so():
    o = extract(_worst_page(), URL, "text/html", how(WORST))
    assert o["recipe"]["used"] is True
    assert any("visit" in n for n in o["mapped_notes"])


@needs_bwrap
def test_a_worst_case_recipe_on_a_1_mb_page_stays_inside_the_sandboxs_time_cap():
    sb = Sandbox()
    body = _worst_page()
    assert len(body) >= 990_000
    times = []
    for _ in range(5):
        t0 = time.monotonic()
        o = sb.parse(body, URL, "text/html", how=how(WORST))
        times.append(time.monotonic() - t0)
    med = statistics.median(times)
    print(f"worst-case recipe on a {len(body):,}-byte page through the sandbox: median of 5 = {med:.2f} s "
          f"(runs: {', '.join(f'{t:.2f}' for t in times)}); the sandbox's caps: {sb.limits.cpu_s} CPU s, {sb.limits.timeout_s:g} s wall")
    assert o["recipe"]["used"] is True
    assert med < sb.limits.cpu_s


@needs_bwrap
def test_very_many_blocks_that_give_no_record_stay_inside_the_sandboxs_time_cap():
    body = ("<html><body>" + "<i></i>" * 142_000).encode()   # 1 MB
    fields = {f"f{i}": {"take": "title"} for i in range(ex.RECIPE_CAPS["fields"] - 1)}
    sb = Sandbox()
    t0 = time.monotonic()
    o = sb.parse(body, URL, "text/html", how=how({"record": [{"tag": "i"}], "fields": {"name": {"take": "title"}, **fields}}))
    took = time.monotonic() - t0
    assert o["mapped"] == [] and any("visit" in n for n in o["mapped_notes"])
    assert took < sb.limits.cpu_s, f"{took:.2f} s"
