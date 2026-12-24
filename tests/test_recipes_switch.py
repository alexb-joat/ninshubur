# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The order switch ``how.recipes: on`` and the cycle: with it on and a current recipe for the URL's order, site and shape, the page
is read with the recipe; with it off or no recipe, exactly as before. A page the recipe matched nothing on ends as ``recipe_no_match``
and each page read with a recipe leaves one log line of counts."""
from __future__ import annotations

import asyncio
import json

import pytest

from ninshubur import orders, recipes
from ninshubur.explorer.cycle import NO_STRUCTURED, RECIPE_NO_MATCH, OrderRead, run_cycle
from ninshubur.explorer.extract import extract
from ninshubur.explorer.sandbox import check_output
from ninshubur.logs import read_jsonl
from tests import test_web_orders as web_orders
from tests.conftest import NOW
from tests.test_explorer_ladder import HTML, Env, InProcess, site
from tests.test_orders import COURSES
from tests.test_recipes import HARLOW, HARLOW_PAGE, ORDER

form, post, put, page = web_orders.form, web_orders.post, web_orders.put, web_orders.page  # page is a fixture


class Asked(InProcess):
    """The in-process sandbox that knows ``how`` and a recipe in it (as ``Sandbox.parse`` does), and remembers what it was asked."""

    def __init__(self):
        super().__init__()
        self.hows: list = []

    def parse(self, body, url, content_type, how=None):
        self.hows.append(how)
        o = extract(body, url, content_type, how)
        return check_output(json.dumps(o).encode(), 2_000_000, mapped=how is not None,
                            recipe=isinstance(how, dict) and "recipe" in how)


def the_order(switch: str = "on") -> orders.Order:
    return orders.parse(ORDER.replace("recipes: on", f"recipes: {switch}"))


def env(home, policy, pages: dict | None = None) -> Env:
    pages = pages or {"/": {"body": HARLOW_PAGE.decode(), "headers": HTML}}
    return Env(home, policy, {("fund.harlow.example", "*"): site(pages)})


def go(e: Env, sandbox, read: OrderRead):
    got: list = []
    rep = asyncio.run(run_cycle(e.gate, sandbox, 10, on_records=got.extend, orders={"grant-calls": read}))
    return rep, got


def imported(home, text: str = HARLOW) -> recipes.Recipe:
    r = recipes.parse(text)
    out = recipes.apply(r, home=home, now=NOW)
    assert out.code == 0, out.refusals
    return r


# -- the order file -----------------------------------------------------------------------------------------------------------
def test_recipes_on_is_a_value_an_order_may_hold_and_it_reads_back():
    o = the_order("on")
    assert o.how["recipes"] == "on"
    text = orders.render(o)
    assert "  recipes: on\n" in text and orders.parse(text, file_id="grant-calls") == o
    assert orders.parse(COURSES).how["recipes"] == "off"


def test_recipes_takes_on_or_off_and_nothing_else():
    for bad in ("maybe", 1, "'yes'"):  # a bare yes is YAML 1.1 for true, as a bare on is
        with pytest.raises(orders.OrderError, match="how.recipes must be on or off"):
            orders.parse(ORDER.replace("recipes: on", f"recipes: {bad}"))


def test_person_fields_on_is_still_refused():
    with pytest.raises(orders.OrderError, match="person_fields"):
        orders.parse(ORDER.replace("person_fields: off", "person_fields: on"))


def test_pause_and_resume_keep_the_switch(home):
    o = the_order("on")
    assert orders.apply(orders.with_state(o, "running"), home=home, now=NOW).code == 0
    assert orders.apply(orders.with_state(orders.load(home, "grant-calls"), "paused"), home=home, now=NOW).code == 0
    assert orders.load(home, "grant-calls").how["recipes"] == "on"


# -- the cycle ----------------------------------------------------------------------------------------------------------------
def test_with_the_switch_on_the_current_recipe_is_attached_and_its_records_are_handed_off(home, policy):
    e = env(home, policy)
    imported(home)
    e.fr.offer("https://fund.harlow.example/", order_id="grant-calls")
    sb = Asked()
    rep, got = go(e, sb, OrderRead.of(the_order("on")))
    [h] = sb.hows
    assert h["recipe"]["id"] == "harlow-open-calls" and h["recipe"]["need"] == ["name", "url"]
    assert [r["fields"]["name"] for r in got] == ["Community Orchard Grant", "Village Hall Roof Grant"]
    assert got[0]["fields"]["url"] == "https://fund.harlow.example/" and got[0]["order"] == "grant-calls"
    assert rep.lines[0].code == "ok" and rep.lines[0].records == 2


def test_with_the_switch_off_the_page_is_read_exactly_as_before(home, policy):
    e = env(home, policy)
    imported(home)
    e.fr.offer("https://fund.harlow.example/", order_id="grant-calls")
    sb = Asked()
    rep, got = go(e, sb, OrderRead.of(the_order("off")))
    own = the_order("off").how  # sent as the order has it, with its date fields named (``extract.sent_how``)
    assert "recipe" not in sb.hows[0] and sb.hows[0] == {**own, "structured": {**own["structured"], "dates": ["deadline"]}}
    # its table is read by the headings alone, so each row has the page's address and not its own
    assert [r["fields"]["name"] for r in got] and {r["fields"]["url"] for r in got} == {"https://fund.harlow.example/"}


def test_with_no_recipe_for_the_shape_the_page_is_read_as_before(home, policy):
    e = env(home, policy, {"/calls": {"body": HARLOW_PAGE.decode(), "headers": HTML}})
    imported(home)  # its shape is /, this page's is /calls
    e.fr.offer("https://fund.harlow.example/calls", order_id="grant-calls")
    sb = Asked()
    rep, got = go(e, sb, OrderRead.of(the_order("on")))
    assert "recipe" not in sb.hows[0] and got == [] and rep.lines[0].code == NO_STRUCTURED


def test_a_page_the_recipe_does_not_match_ends_as_recipe_no_match_with_no_record(home, policy):
    other = "<html><body><h1>Archive</h1><ul><li>Old Call 2019</li></ul></body></html>"
    e = env(home, policy, {"/": {"body": other, "headers": HTML}})
    imported(home)
    e.fr.offer("https://fund.harlow.example/", order_id="grant-calls")
    rep, got = go(e, Asked(), OrderRead.of(the_order("on")))
    assert got == [] and rep.lines[0].code == RECIPE_NO_MATCH == "recipe_no_match"
    row = e.fr.conn.execute("SELECT outcome FROM explorer_frontier WHERE url=?", ("https://fund.harlow.example/",)).fetchone()
    assert row[0] == "recipe_no_match"


def test_each_page_read_with_a_recipe_leaves_one_log_line_of_counts(home, policy):
    e = env(home, policy)
    imported(home)
    e.fr.offer("https://fund.harlow.example/", order_id="grant-calls")
    go(e, Asked(), OrderRead.of(the_order("on")))
    lines = [x for p in sorted(home.rglob("*.jsonl")) for x in read_jsonl(p) if isinstance(x, dict) and x.get("event") == "recipe_read"]
    [line] = lines
    assert {k: line[k] for k in ("order", "recipe", "version", "used", "roots", "records", "kept")} == {
        "order": "grant-calls", "recipe": "harlow-open-calls", "version": 1, "used": True, "roots": 3, "records": 2, "kept": 2}
    assert "Community" not in json.dumps(line)


def test_a_retired_recipe_is_no_longer_attached(home, policy):
    e = env(home, policy)
    imported(home)
    assert recipes.retire("harlow-open-calls", home=home, now=NOW).code == 0
    e.fr.offer("https://fund.harlow.example/", order_id="grant-calls")
    sb = Asked()
    go(e, sb, OrderRead.of(the_order("on")))
    assert "recipe" not in sb.hows[0]


def test_an_order_with_person_fields_on_never_runs_a_recipe(home, policy):
    """person_fields stays off in code: no order file can say on. A how block that says it anyway gets no recipe from the cycle."""
    e = env(home, policy)
    imported(home)
    e.fr.offer("https://fund.harlow.example/", order_id="grant-calls")
    o = the_order("on")
    sneaky = OrderRead({**o.how, "person_fields": "on"}, frozenset({"url"}), required=("name", "url"))
    sb = Asked()
    _, got = go(e, sb, sneaky)
    assert "recipe" not in sb.hows[0] and got == []


def test_a_recipe_too_large_for_the_line_at_run_time_is_left_out_and_logged(home, policy, monkeypatch):
    e = env(home, policy)
    imported(home)
    e.fr.offer("https://fund.harlow.example/", order_id="grant-calls")
    read = OrderRead.of(the_order("on"))  # parsed first: the order's own fit check reads MAX_HEADER too
    from ninshubur.explorer import sandbox as sbm
    monkeypatch.setattr(sbm, "MAX_HEADER", 400)  # the order's how fits, the recipe with it does not

    class Real(Asked):
        def parse(self, body, url, content_type, how=None):
            head = json.dumps({"url": url, "content_type": content_type, "max_bytes": len(body), "how": how}).encode()
            if how is not None and len(head) + 1 > sbm.MAX_HEADER:
                self.hows.append(how)  # asked, then refused as Sandbox.parse refuses it
                raise sbm.SandboxError("how_too_large", "test")
            return super().parse(body, url, content_type, how)
    sb = Real()
    rep, _ = go(e, sb, read)
    assert "recipe" in sb.hows[0] and "recipe" not in sb.hows[1]
    events = [x.get("event") for p in sorted(home.rglob("*.jsonl")) for x in read_jsonl(p) if isinstance(x, dict)]
    assert "recipe_too_large" in events


# -- the page's API ----------------------------------------------------------------------------------------------------------
def test_the_page_refuses_to_save_a_form_that_would_turn_a_files_recipes_off(page, home):
    p = put(home, ORDER, name="grant-calls")
    before = p.read_bytes()
    edit = form(ORDER)
    edit["how"]["recipes"] = "off"   # what the Orders tab's form always sends
    edit["much"]["pages_per_day"] = 20
    s, got = post(page, "/api/order/save", {"order": edit})
    assert s == 409 and "recipes: on" in got["error"] and "order edit" in got["error"]
    s, got = post(page, "/api/order/save", {"order": edit, "confirm": True, "expect": "x"})
    assert s == 409 and p.read_bytes() == before


def test_the_page_refuses_to_apply_such_a_form_too_and_applies_the_file_as_it_stands(page, home):
    p = put(home, ORDER, name="grant-calls")
    edit = form(ORDER)
    edit["how"]["recipes"] = "off"
    s, got = post(page, "/api/order/apply", {"order": edit})
    assert s == 409 and "recipes: on" in got["error"]
    s, got = post(page, "/api/order/apply", {"id": "grant-calls"})        # the file as it stands keeps its switch
    assert s == 200 and "recipes: on" not in got.get("error", "")
    assert orders.load(home, "grant-calls").how["recipes"] == "on" and p.exists()


@pytest.mark.parametrize("route", ["/api/order/save", "/api/order/apply"])
def test_the_page_refuses_a_form_that_would_turn_a_files_recipes_on(page, home, route):
    """The switch changes only with ``ninshubur order edit`` (Alex, 16 Dec): the page's API turns it neither off nor on."""
    off = ORDER.replace("recipes: on", "recipes: off")
    p = put(home, off, name="grant-calls")
    before = p.read_bytes()
    edit = form(off)
    edit["how"]["recipes"] = "on"
    s, got = post(page, route, {"order": edit})
    assert s == 409 and "recipes: off" in got["error"] and "order edit grant-calls how.recipes=on" in got["error"]
    s, got = post(page, route, {"order": edit, "confirm": True, "expect": "x"})
    assert s == 409 and p.read_bytes() == before


def test_the_page_refuses_a_new_order_with_recipes_on(page, home):
    new = form(ORDER)
    s, got = post(page, "/api/order/save", {"order": new, "new": True})
    assert s == 409 and "recipes" in got["error"] and "order edit" in got["error"]
    assert not (home / "orders" / "grant-calls.yaml").exists()
    new["how"]["recipes"] = "off"
    s, got = post(page, "/api/order/save", {"order": new, "new": True})
    assert s == 200, got


def test_a_form_that_keeps_recipes_on_is_saved_with_it(page, home):
    put(home, ORDER, name="grant-calls")
    edit = form(ORDER)
    edit["much"]["pages_per_day"] = 20
    s, pre = post(page, "/api/order/save", {"order": edit})
    assert s == 200
    s, got = post(page, "/api/order/save", {"order": edit, "confirm": True, "expect": pre["before"]})
    assert s == 200 and orders.load(home, "grant-calls").how["recipes"] == "on"
