# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Where the path list, the row sheet and the ``money`` field type meet: a price with its currency is offered as ``money``, and a sheet shows
an amount as a person writes it."""
from __future__ import annotations

import csv
import io

from ninshubur import ordertry
from ninshubur.__main__ import main
from ninshubur.schemas import unregister_order
from tests.test_explorer_sandbox import needs_bwrap
from tests.test_order_any_topic import CARROW, LOOMS, YARD, machine  # noqa: F401 — the fixture
from tests.test_order_paths import paths_of
from tests.test_ordertry import InProcess


def test_a_price_whose_every_value_has_a_currency_is_offered_as_money():
    price = paths_of("small.html", CARROW, ("Product",))["Product"]["offers.price"]
    assert (price.type, price.values[:2]) == ("money", ["310.00 GBP", "95 GBP"])      # the currency the page's markup names beside it


def test_a_price_without_any_currency_stays_a_float_and_a_number_that_is_no_price_is_never_money():
    page = """<script type="application/ld+json">[{"@type": "Product", "name": "A", "price": "5", "width": {"value": "40"}},
      {"@type": "Product", "name": "B", "price": "7.50", "width": {"value": "41"}}]</script>"""
    found = {p.path: p.type for p in ordertry.read_paths(InProcess(), page.encode(), "text/html", "https://a.example/", ("Product",))["Product"]}
    assert found == {"name": "str", "price": "float", "width.value": "int"}


@needs_bwrap
def test_a_sheet_shows_a_price_as_a_person_writes_it(machine, request, tmp_path, capsys):  # noqa: F811 — the fixture
    request.addfinalizer(lambda: unregister_order(LOOMS["id"]))
    machine.start({**LOOMS, "fields": {**LOOMS["fields"], "price": {"type": "money"}}, "where": {**LOOMS["where"], "sites": [YARD]}})
    machine.hour()
    out = tmp_path / "s.csv"
    assert main(["order", "sheet", LOOMS["id"], "--out", str(out)]) == 0
    head, *body = csv.reader(io.StringIO(out.read_text(encoding="utf-8-sig")))
    prices = {r[head.index("name")]: r[head.index("price")] for r in body}
    assert prices["Band loom"] == "75 EUR" and prices["Upright loom"] == "399.99 EUR" and not any("{" in v for v in prices.values())
