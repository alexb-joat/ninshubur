# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""An accented name typed one way (one character, or a letter and a combining mark) is forgotten where it is stored the
other way."""
import json
import unicodedata

import pytest

from ninshubur import erase
from ninshubur.forget_orders import Person
from ninshubur.gold.pages import slug_re
from tests.test_erase import env  # noqa: F401 (the fixture)

NAME = "Renée Quillón"
NFC, NFD = (unicodedata.normalize(f, NAME) for f in ("NFC", "NFD"))
BOTH = pytest.mark.parametrize(("typed", "stored"), [(NFC, NFD), (NFD, NFC)], ids=["typed-composed", "typed-separate"])


@BOTH
def test_a_name_inside_a_longer_text_of_an_order_row_is_replaced(typed, stored):
    assert Person(typed, [typed]).scrub(f"a talk by {stored}, on Friday") == "a talk by [removed], on Friday"


@BOTH
def test_an_address_form_of_the_name_is_found(typed, stored):
    assert slug_re([typed]).search(f"https://example.org/people/{stored.replace(' ', '-')}")


@pytest.mark.parametrize("typed", [NFC, NFD], ids=["typed-composed", "typed-separate"])
def test_the_name_without_its_accents_is_somebody_else(typed):
    """It is listed for the person to decide, never taken: "Renee Quillon" may be another one."""
    assert not slug_re([typed]).search("https://example.org/people/renee-quillon")
    assert Person(typed, [typed]).scrub("a talk by Renee Quillon") == "a talk by Renee Quillon"


@BOTH
def test_forget_rewrites_the_hand_off_file(env, home, typed, stored):  # noqa: F811
    path = home / "explorer" / "out" / "a.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"id": "x1", "order": "a", "fields": {"note": f"hosted by {stored} this year"}}
    path.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    erase.forget(env.conn, erase.find(env.conn, "person", typed, home=home), 1_800_000_000.0, home=home)
    assert json.loads(path.read_text(encoding="utf-8"))["fields"]["note"] == "hosted by [removed] this year"


@pytest.mark.parametrize("form", ["NFC", "NFD"], ids=["typed-composed", "typed-separate"])
def test_a_name_with_one_more_accent_mark_is_somebody_else(form):
    """Stored as letters and marks, "Tran Ng\u1ed3" begins with the whole of "Tran Ng\u00f4"."""
    typed, other = unicodedata.normalize(form, "Tran Ng\u00f4"), unicodedata.normalize("NFD", "Tran Ng\u1ed3")
    text = f"a talk by {other}, on Friday"
    assert Person(typed, [typed]).scrub(text) == text
