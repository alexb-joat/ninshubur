# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The Orders form holds an enum's choices in one box. ``formFrom`` and ``toBody`` of static/orders.js, cut out and run: what
the box shows and what the page sends back must be the choices the file holds, commas, quotes, line breaks and spaces included."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ninshubur import orders

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed: the form was not run")

HARD = ["Washington, DC", "Austin, TX", " led", "trailing ", '"Best" offer', 'a "b", c', "two\nlines", "12\" pipe", "plain", "back\\slash"]


def page(code: str):
    js = (Path(orders.__file__).parent / "static" / "orders.js").read_text(encoding="utf-8")
    small = "\n".join(x for x in js.splitlines() if x.startswith(("  const split =", "  const lines =", "  const num =")))
    model = js[js.index("  function formFrom(o)"):js.index("  const dirty =")]
    out = subprocess.run([shutil.which("node"), "-e", f"{small}\n{model}\n{code}"],  # noqa: S603
                         capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    return json.loads(out.stdout)


def order(values):
    return orders.parse(json.dumps({"id": "halls", "title": "Halls", "question": "Which halls can be hired?",
                                    "fields": {"name": {"type": "str", "required": True}, "url": {"type": "url", "required": True},
                                               "area": {"type": "enum", "values": values}},
                                    "where": {"sites": ["https://halls.example"]}, "much": {"pages_per_day": 20, "budget_share": 0.1}}))


def test_a_save_that_changes_only_the_title_keeps_every_choice():
    old = order(HARD)
    body = page(f"const f = formFrom({json.dumps(old.to_data())}); f.title = 'Halls to hire'; console.log(JSON.stringify(toBody(f)));")
    assert body["fields"]["area"]["values"] == HARD
    assert orders.parse(orders.render(orders.parse(json.dumps({**body, "state": old.state})))).fields["area"]["values"] == HARD


def test_the_box_quotes_only_the_choices_a_plain_list_would_change():
    old = json.dumps(order(["Washington, DC", '12" pipe', "plain"]).to_data())
    shown = page(f"console.log(JSON.stringify(formFrom({old}).fields[2].values));")
    assert shown == '"Washington, DC", 12" pipe, plain'


def test_what_is_typed_is_what_is_sent():
    typed = {'a, b ,c,': ["a", "b", "c"], '"Washington, DC", "Austin, TX"': ["Washington, DC", "Austin, TX"],
             ' " led" , x': [" led", "x"], '"Best" offer, "open': ['"Best" offer', '"open'], '12" pipe, "a\\q"': ['12" pipe', '"a\\q"']}
    got = page(f"const out = {json.dumps(list(typed))}.map((t) => {{ const f = formFrom(null); f.fields = [{{ name: 'area', type: 'enum', "
               "values: t, leave: '' }]; return toBody(f).fields.area.values; }); console.log(JSON.stringify(out));")
    assert got == list(typed.values())
