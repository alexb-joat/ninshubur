# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Recipes (ninshubur/recipes.py, docs/design/recipes/SPEC.md): the format, its refusals, the fit on the sandbox's request line, and
the one validator. The reader itself is tested in ``test_recipes_reader.py``; here a page is read in-process only where a test says so,
through the same entry the sandbox runs."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ninshubur import orders, recipes
from ninshubur.explorer.extract import extract
from ninshubur.explorer.sandbox import MAX_HEADER, check_output

BENCH = Path(__file__).parent / "samples" / "bench"

ORDER = """\
id: grant-calls
title: Open grant calls
question: Which small grants are open?
state: draft
fields:
  name: {type: str, required: true}
  funder: {type: str}
  amount: {type: float}
  deadline: {type: date}
  url: {type: url, required: true}
where:
  sites: [fund.harlow.example]
how:
  structured:
    types: [MonetaryGrant]
    map: {name: name, funder: funder.name, amount: amount.value, deadline: endDate, url: url}
  recipes: on
  person_fields: off
much:
  pages_per_day: 10
  budget_share: 0.5
"""

HARLOW = (BENCH / "recipes" / "harlow-open-calls.yaml").read_text()
HARLOW_PAGE = (BENCH / "fund.harlow.example" / "index.html").read_bytes()
URL = "https://fund.harlow.example/"


def order() -> orders.Order:
    return orders.parse(ORDER)


def data(**change) -> dict:
    d = recipes.parse(HARLOW).to_data()
    d.update(change)
    return d


def refusal(d: dict) -> str:
    with pytest.raises(recipes.RecipeError) as e:
        recipes.from_data(d)
    return str(e.value)


def in_process(body: bytes, url: str, content_type: str, how: dict) -> dict:
    """The reader the sandbox runs, called in this process for a test only, and its answer checked as the parent checks it."""
    return check_output(json.dumps(extract(body, url, content_type, how)).encode(), 2_000_000, mapped=True, recipe="recipe" in how)


# -- the format ----------------------------------------------------------------------------------------------------------------
def test_the_bench_recipes_read_and_say_what_they_are_for():
    r = recipes.parse(HARLOW)
    assert (r.id, r.order, r.site, r.shape, r.version) == ("harlow-open-calls", "grant-calls", "harlow.example", "/", 1)
    assert set(r.fields) == {"name", "funder", "amount", "deadline", "url"}
    assert r.provenance["by"] == "hand"
    q = recipes.parse((BENCH / "recipes" / "quenby-latest.yaml").read_text())
    assert q.fields["published"] == {"path": [{"tag": "p", "class": ["meta"]}], "after": "Published ", "before": " in "}


def test_json_and_yaml_give_the_same_recipe():
    r = recipes.parse(HARLOW)
    assert recipes.parse(json.dumps(r.to_data())) == r


@pytest.mark.parametrize("where,change,word", [
    ("top", lambda d: d.update(script="x"), "unknown key 'script'"),
    ("step", lambda d: d["record"][0].update(xpath="//tr"), "unknown key 'xpath'"),
    ("field", lambda d: d["fields"]["name"].update(value="Free money"), "unknown key 'value'"),
    ("provenance", lambda d: d["provenance"].update(text="the page"), "unknown key 'text'"),
])
def test_an_unknown_key_is_refused_wherever_it_is(where, change, word):
    d = data()
    change(d)
    assert word in refusal(d), where


def test_a_path_over_the_step_cap_is_refused():
    d = data(record=[{"tag": "div"}] * (recipes.MAX_STEPS + 1))
    assert f"at most {recipes.MAX_STEPS} steps" in refusal(d)
    d = data()
    d["fields"]["name"]["path"] = [{"tag": "td"}] * (recipes.MAX_STEPS + 1)
    assert f"at most {recipes.MAX_STEPS} steps" in refusal(d)


@pytest.mark.parametrize("step,word", [
    ({"tag": "td", "nth": 0}, "nth"),
    ({"tag": "td", "nth": recipes.MAX_NTH + 1}, "nth"),
    ({"tag": "td", "nth": True}, "nth"),
    ({"tag": "td", "in": "parent"}, "child or any"),
    ({"tag": "td", "class": ["a", "b", "c", "d", "e"]}, "class"),
    ({"tag": "t d"}, "tag"),
    ({"tag": "a", "attr": {"href": "/x"}}, "attr"),
    ({"tag": "a", "attr": {"itemprop": "a", "name": "b"}}, "one"),
    ({}, "tag"),
])
def test_a_step_outside_the_closed_set_is_refused(step, word):
    d = data()
    d["fields"]["name"]["path"] = [step]
    assert word in refusal(d)


@pytest.mark.parametrize("rule,word", [
    ({"take": "innerHTML"}, "take"),
    ({"take": "page", "path": [{"tag": "td"}]}, "page"),
    ({"take": "page", "after": "x"}, "page"),
    ({"after": "x" * (recipes.MAX_CUT + 1)}, "after"),
    ({"before": ""}, "before"),
])
def test_a_field_rule_outside_the_closed_set_is_refused(rule, word):
    d = data()
    d["fields"]["name"] = rule
    assert word in refusal(d)


@pytest.mark.parametrize("where", ["cut", "attr", "class", "provenance"])
def test_a_recipe_names_no_url(where):
    d = data()
    if where == "cut":
        d["fields"]["name"]["after"] = "https://"
    elif where == "attr":
        d["fields"]["name"]["path"] = [{"tag": "a", "attr": {"title": "see http://evil.example/"}}]
    elif where == "class":
        d["record"] = [{"tag": "tr", "class": ["x://y"]}]
    else:
        d["provenance"]["by"] = "ftp://model"
    assert "names no URL" in refusal(d)


def test_the_format_version_the_id_and_the_version_are_checked():
    assert "recipe" in refusal(data(recipe=2))
    assert "id" in refusal(data(id="Bad Id"))
    assert "version" in refusal(data(version=0))
    assert "shape" in refusal(data(shape="calls"))
    assert "site" in refusal(data(site="Harlow.Example"))


def test_a_name_with_a_trailing_newline_is_refused():
    """``$`` in a pattern also matches before a final newline: every name a recipe or its order carries is matched to its very end,
    so ``harlow-open-calls\\n`` is not an id (and never a file name under recipes/)."""
    assert "id" in refusal(data(id="harlow-open-calls\n"))
    assert "site" in refusal(data(site="harlow.example\n"))
    assert "shape" in refusal(data(shape="/\n"))
    assert "order" in refusal(data(order="grant-calls\n"))
    d = data()
    d["fields"] = {**d["fields"], "name\n": d["fields"]["name"]}
    assert "name" in refusal(d)
    d = data()
    d["provenance"] = {**d["provenance"], "date": "2026-12-15\n"}
    assert "date" in refusal(d)
    with pytest.raises(orders.OrderError, match="id"):
        orders.parse(ORDER.replace("id: grant-calls", 'id: "grant-calls\\n"'))


def test_a_yaml_alias_or_a_repeated_key_or_an_oversized_file_is_refused():
    with pytest.raises(recipes.RecipeError, match="alias"):
        recipes.parse("a: &x 1\nb: *x\n")
    with pytest.raises(recipes.RecipeError, match="twice"):
        recipes.parse(HARLOW + "id: again\n")
    with pytest.raises(recipes.RecipeError, match="bytes"):
        recipes.parse(HARLOW + "#" * recipes.MAX_BYTES)


def test_the_wire_form_carries_no_provenance_site_or_shape():
    w = recipes.parse(HARLOW).wire(need=("name", "url"))
    assert set(w) == {"id", "v", "record", "fields", "need"}
    assert w["need"] == ["name", "url"] and w["v"] == 1
    assert "hand" not in json.dumps(w) and "harlow.example" not in json.dumps(w)


# -- the request line --------------------------------------------------------------------------------------------------------
def test_a_recipe_that_fits_with_its_orders_how_block_has_no_refusal_and_its_size_is_measured():
    r, o = recipes.parse(HARLOW), order()
    assert recipes.fit(r, o) is None
    assert 0 < recipes.line_bytes(r, o) <= MAX_HEADER


def test_a_recipe_that_does_not_fit_the_line_is_refused_with_the_measured_sizes():
    d = data()
    for i in range(20):  # 20 long fields' worth of steps: far over what one line holds
        d["fields"][f"f{i}"] = {"path": [{"tag": "div", "class": ["c" * 30, "d" * 30, "e" * 30, "f" * 30], "nth": 50}] * 6}
    big = recipes.from_data(d)
    why = recipes.fit(big, order())
    assert why is not None
    n = recipes.line_bytes(big, order())
    assert f"{n:,} bytes" in why and f"{MAX_HEADER:,}" in why


# -- the validator -----------------------------------------------------------------------------------------------------------
def test_the_validator_passes_the_bench_recipe_on_its_page():
    v = recipes.validate(recipes.parse(HARLOW), order(), [recipes.PageIn(URL, HARLOW_PAGE, "text/html")], read=in_process)
    assert v.ok, v.refusals
    [p] = v.pages
    assert [r["name"] for r in p.records] == ["Community Orchard Grant", "Village Hall Roof Grant"]
    assert p.records[0] == {"name": "Community Orchard Grant", "funder": "Harlow Fund", "amount": "5000", "deadline": "2027-05-20",
                            "url": URL}
    assert v.agreement == (1, 1) and len(p.sha256) == 64


def test_the_validator_refuses_a_value_that_is_not_a_piece_of_the_page():
    def lying(body, url, content_type, how):
        o = in_process(body, url, content_type, how)
        o["mapped"][0]["name"] = "Free Money For Everyone"
        return o
    v = recipes.validate(recipes.parse(HARLOW), order(), [recipes.PageIn(URL, HARLOW_PAGE, "text/html")], read=lying)
    assert not v.ok
    assert any("not a piece of the page" in x and "name" in x for x in v.refusals)


def test_the_validator_refuses_values_the_orders_line_check_refuses():
    d = data()
    d["fields"]["amount"] = {"path": [{"tag": "td", "in": "child", "nth": 2}]}   # the funder's name read as an amount
    d["fields"]["deadline"] = {"path": [{"tag": "td", "in": "child", "nth": 1}]}  # a call's name read as a date
    v = recipes.validate(recipes.from_data(d), order(), [recipes.PageIn(URL, HARLOW_PAGE, "text/html")], read=in_process)
    assert not v.ok
    assert any("amount" in x for x in v.refusals)


def test_the_validator_refuses_a_field_the_order_does_not_declare_and_a_required_field_without_a_source():
    d = data()
    d["fields"]["colour"] = {"path": [{"tag": "td"}]}
    v = recipes.validate(recipes.from_data(d), order(), [], read=in_process)
    assert not v.ok and any("colour" in x and "not a declared field" in x for x in v.refusals)
    d = data()
    del d["fields"]["url"]
    o = orders.parse(ORDER.replace("    map: {name: name, funder: funder.name, amount: amount.value, deadline: endDate, url: url}",
                                   "    map: {name: name}"))
    v = recipes.validate(recipes.from_data(d), o, [], read=in_process)
    assert not v.ok and any("url" in x and "required" in x for x in v.refusals)


def test_the_validator_refuses_a_recipe_for_another_order():
    v = recipes.validate(recipes.from_data(data(order="papers")), order(), [], read=in_process)
    assert not v.ok and any("papers" in x for x in v.refusals)


def test_agreement_counts_the_pages_where_every_mapped_field_had_a_value():
    other = b"<html><body><table><tr><td>Only A Name</td></tr></table></body></html>"
    pages = [recipes.PageIn(URL, HARLOW_PAGE, "text/html"), recipes.PageIn(URL, other, "text/html")]
    v = recipes.validate(recipes.parse(HARLOW), order(), pages, read=in_process)
    assert v.agreement == (1, 2) and not v.ok
    assert any("2 of 2" in x or "1 of 2" in x for x in v.refusals)


def test_the_validator_makes_no_network_call_and_reads_nothing_but_what_it_is_given(monkeypatch):
    import socket

    def refuse(*a, **k):
        raise AssertionError("a socket was opened")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    v = recipes.validate(recipes.parse(HARLOW), order(), [recipes.PageIn(URL, HARLOW_PAGE, "text/html")], read=in_process)
    assert v.ok
