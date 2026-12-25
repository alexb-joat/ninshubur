# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The name an order reads when a site writes its own ending after it, on pages about things no rehearsal has."""
from __future__ import annotations

import json

import pytest

from ninshubur.explorer import extract

BASE = "https://boats.example/list"
FIELDS = {"name": {"type": "str"}, "url": {"type": "url"}, "hull": {"type": "str"}, "price": {"type": "money"}, "built": {"type": "date"}}
HOW = {"recipes": "off", "person_fields": "off", "structured": {"types": ["Product"], "map": {"name": "name", "url": "url", "price": "offers.price"}}}


def read(body: str, *, fields=FIELDS, how=HOW, base=BASE) -> list[dict]:
    return extract.extract(f"<html><body>{body}</body></html>".encode(), base, "text/html", extract.sent_how(how, fields))["mapped"]


def ld(name: str, **more) -> str:
    return f'<script type="application/ld+json">{json.dumps({"@type": "Product", "name": name, **more})}</script>'


# -- the name ----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["Skiff | Used", "Skiff - The Boat Yard", "Skiff – The Boat Yard", "Skiff &#124; Used"])
def test_an_ending_the_site_puts_after_the_name_is_left_out_and_the_page_is_still_the_record_s_own(name):
    assert read(f"{ld(name)}<h1>Skiff</h1>") == [{"name": "Skiff", "url": BASE}]


@pytest.mark.parametrize(("name", "heading"), [("Skiff-built punt", "Skiff"), ("Skiffs", "Skiff"), ("Skiff, blue", "Skiff"), ("Punt | Used", "Skiff")])
def test_a_longer_name_that_is_not_the_heading_and_an_ending_stays_whole(name, heading):
    assert read(f'{ld(name, url=BASE)}<h1>{heading}</h1>')[0]["name"] == name


def test_an_ending_that_tells_two_things_of_one_page_apart_stays():
    got = read(f'{ld("Skiff - 3 m")}{ld("Skiff - 4 m")}<h1>Skiff</h1>')
    assert got == [{"name": "Skiff - 3 m"}, {"name": "Skiff - 4 m"}]
