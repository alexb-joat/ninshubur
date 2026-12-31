# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The order and recipe commands and the Orders tab: the CSV on a console that is not UTF-8, renaming a field, a value that holds
a ``#``, and undoing a recipe change. Records, orders and recipes are invented."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ninshubur import orders, recipes
from ninshubur.__main__ import main
from ninshubur.db import connect
from tests.test_order_results import ORDER, put
from tests.test_recipes_store import PAGE, bump, clock, files, reader, run, setup  # noqa: F401 - fixtures

NAME = "Řeka Łódź 東"


@pytest.mark.parametrize("encoding", ["cp1252", "cp1251"])
def test_the_cli_csv_is_utf_8_whatever_the_console_uses(home, monkeypatch, encoding):
    orders.path_for(home, "shelf-data").parent.mkdir(parents=True, exist_ok=True)
    orders.path_for(home, "shelf-data").write_text(ORDER, encoding="utf-8")
    conn = connect(home)
    put(conn, "shelf-data", {"name": NAME + "\x1b[2J", "page": "https://shelf.example/f"})
    conn.close()
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding=encoding, newline="\n"))
    assert main(["order", "results", "shelf-data", "--csv"]) == 0
    sys.stdout.flush()
    out = raw.getvalue().decode("utf-8")
    assert out.startswith("\ufeff") and NAME + "?[2J" in out  # still through the terminal guard


# A title and a search term are kept as typed (``orders._value``), so a '#' or a quote typed there drops nothing. A '#' that would
# drop text from a value read as YAML is refused (tests/test_order_cli.py).
@pytest.mark.parametrize(("assignment", "title"), [("title=Grants # 2027 round", "Grants # 2027 round"), ("title=#1 grants", "#1 grants"),
                                                   ('title="Grants # 2027 round"', '"Grants # 2027 round"'),
                                                   ("title='A #1 \"best\" list'", "'A #1 \"best\" list'"), ("title=C# jobs", "C# jobs")])
def test_a_hash_that_is_typed_in_a_title_is_kept(assignment, title):
    assert orders.edited(orders.parse(ORDER), [assignment]).title == title


def test_a_hash_that_is_typed_in_a_search_term_is_kept():
    got = orders.edited(orders.parse(ORDER), ["where.search=open day, #stem fair"])
    assert got.where["search"] == ["open day", "#stem fair"]


# -- the Orders tab, its own functions run in node -----------------------------------------------------------------------------------
FORM = {"id": "open-days", "title": "t", "question": "q",
        "fields": {"name": {"type": "str", "required": True}, "date": {"type": "str"}, "place": {"type": "str"}},
        "where": {"sites": ["a.example"]},
        "how": {"structured": {"types": ["Event"], "map": {"date": "startDate", "place": "location.name"},
                               "labels": {"date": ["When"], "place": ["When"]},
                               "parts": {"place": "after", "date": "before"}}},
        "much": {"pages_per_day": 20, "budget_share": 0.1}}

# a page of objects: enough of h(), put() and the form's widgets to type in the field table and read what it shows
DOM = """
const flat = (a) => a.flat(9).filter(Boolean);
const h = (tag, props, ...kids) => ({ tag, props: props || {}, kids: flat(kids), on: {}, value: '', querySelectorAll: () => [],
  addEventListener(t, f) { this.on[t] = f; } });
const put = (box, ...kids) => { box.kids = flat(kids); };
const saveFlow = () => 0, bind = () => h('input'), X = { menu: () => h('button') }, edited = () => {}, kbd = () => null, st = (a, b) => b;
const all = (n, label, out = []) => {
  if (n && n.props) { if (String(n.props['aria-label'] || '').startsWith(label)) out.push(n); n.kids.forEach((k) => all(k, label, out)); }
  return out;
};
const type = (el, text) => { el.value = ''; el.on.input(); for (const c of text) { el.value += c; el.on.input(); } };
"""


def page(script: str):
    if (node := shutil.which("node")) is None:
        pytest.skip("node is not installed: the form was not run")
    js = (Path(orders.__file__).parent / "static" / "orders.js").read_text(encoding="utf-8")
    start = js.index("  function fieldsTable(types)")
    table = js[start:js.index("\n  }\n", start) + 4]
    preview = js[js.index("  function drawPreview()"):js.index("  /* ---- Try on a page ---- */")]
    code = (DOM + "const split = (s) => String(s).split(',').map((x) => x.trim()).filter(Boolean), "
            "lines = (s) => String(s).split('\\n').filter(Boolean), num = Number;\n"
            + js[js.index("  function formFrom(o)"):js.index("  const dirty = ")] + table + preview
            + f"const S = {{ form: formFrom({json.dumps(FORM)}), isNew: true }}, dirty = () => true;\n"
            + "const box = fieldsTable([]); const names = () => all(box, 'Field ').filter((e) => e.tag === 'input'), "
            "reads = () => all(box, 'Read ').map((e) => e.value), body = () => toBody(S.form);\n" + script)
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr[-600:]
    return json.loads(out.stdout)


def test_typing_a_name_that_passes_through_another_field_s_name_takes_nothing_from_it():
    how = page("type(names()[2], 'date_end'); console.log(JSON.stringify(body().how.structured));")
    assert how["map"] == {"date": "startDate", "date_end": "location.name"}
    assert how["labels"] == {"date": ["When"], "date_end": ["When"]}
    assert how["parts"] == {"date_end": "after", "date": "before"}


def test_a_new_field_named_like_a_renamed_one_starts_empty():
    got = page("""type(names()[1], 'start');
all(box, 'Read ');
const add = flat(box.kids).at(-1).kids[0]; add.on.click(); type(names()[3], 'date');
console.log(JSON.stringify([body().how.structured.map, reads()]));""")
    assert got == [{"start": "startDate", "place": "location.name"}, ["", "startDate", "location.name", ""]]


def test_two_fields_of_one_name_cannot_be_saved():
    got = page("""type(names()[2], 'date');
const els = { preview: h('div') }; S.preview = { ok: true, body: { ok: true } };
drawPreview();
const texts = (n) => typeof n === 'string' ? n : (n.kids || []).map(texts).join(' ');
const buttons = els.preview.kids.at(-1).kids.filter((e) => e.tag === 'button');
console.log(JSON.stringify([texts(els.preview), buttons.slice(1).map((b) => b.props.disabled), reads()]));""")
    assert "two fields are called date" in got[0] and got[1] == [True, True]
    assert got[2] == ["", "startDate", "location.name"]  # each row still shows its own


# -- recipe undo ---------------------------------------------------------------------------------------------------------------------
def test_undoing_a_change_that_is_not_the_last_names_the_later_one(setup, run):  # noqa: F811
    home, f = setup
    assert run("import", str(f), *PAGE, "--yes")[0] == 0
    bump(f, 2)
    assert run("import", str(f), *PAGE, "--yes")[0] == 0
    before = files(home)
    code, out, _ = run("undo", "1", "--yes")
    assert code == 2 and "#1 is no longer the last one" in out and "#2" in out and "by hand" not in out
    assert files(home) == before


@pytest.mark.parametrize("yes", [(), ("--yes",)])
def test_undo_does_not_put_back_a_second_recipe_for_one_order_site_and_shape(setup, run, tmp_path, yes):  # noqa: F811
    home, f = setup
    assert run("import", str(f), *PAGE, "--yes")[0] == 0
    assert run("retire", "harlow-open-calls", "--yes")[0] == 0
    g = tmp_path / "second.yaml"
    g.write_text(f.read_text().replace("harlow-open-calls", "harlow-second"))
    assert run("import", str(g), *PAGE, "--yes")[0] == 0
    before = files(home)
    code, out, _ = run("undo", "2", *yes)
    assert code == 2 and "harlow-second already reads" in out
    assert files(home) == before


def test_following_the_advice_after_that_refusal_brings_the_first_recipe_back(setup, run, tmp_path):  # noqa: F811
    home, f = setup
    assert run("import", str(f), *PAGE, "--yes")[0] == 0
    assert run("retire", "harlow-open-calls", "--yes")[0] == 0
    g = tmp_path / "second.yaml"
    g.write_text(f.read_text().replace("harlow-open-calls", "harlow-second"))
    assert run("import", str(g), *PAGE, "--yes")[0] == 0
    code, out, _ = run("undo", "2", "--yes")
    assert code == 2 and "`ninshubur recipe undo 2`" in out
    assert run("retire", "harlow-second", "--yes")[0] == 0  # what the line says, then the command it names
    assert run("undo", "2", "--yes")[0] == 0
    assert recipes.current(home, "grant-calls", "harlow.example", "/").id == "harlow-open-calls"
