# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Prices that end in "or nearest offer" and its short forms (``£1,100 ono``, ``$90 OBO``): the amount asked is read, and a sentence
that only begins like one is left out (ninshubur/money.py)."""
from __future__ import annotations

import pytest

from ninshubur import money

READ = [("£1,100 ono", "1100", "£"), ("£250 o.n.o.", "250", "£"), ("£250 o.n.o", "250", "£"), ("$90 OBO", "90", "$"), ("$90 o.b.o.", "90", "$"),
        ("£250 ono.", "250", "£"), ("£250ono", "250", "£"), ("£250, ono", "250", "£"), ("£250 (ono)", "250", "£"), ("£4,995 ovno", "4995", "£"),
        ("£250 or nearest offer", "250", "£"), ("$90 or best offer", "90", "$"), ("£50.00 or Best Offer", "50", "£"), ("£250 or near offer", "250", "£"),
        ("620 EUR ono", "620", "EUR"), ("£1,100 ono GBP", "1100", "GBP"), ("£1,100 GBP ono", "1100", "GBP"), ("$1,250.50 OBO", "1250.50", "$")]

LEFT_OUT = ["£600 or best offer over £500", "or best offer over £500", "best offer over £500", "£600 or best offer over", "offers over £500", "£500 or more",
            "£500 or", "£500 offer", "£500 best offer", "£500 or best offer by Friday", "£500 ono each", "£500 ono pcm", "from £500 ono", "£500 to £600 ono",
            "ono £500",
            "£500 ono ono", "£500 (ono", "£500 ono)", "£500 onoff", "£500 hobo", "620 EURono", "£500 or best offer / swap", "£500 no offers", "£500 VB"]


@pytest.mark.parametrize("text, amount, currency", READ)
def test_a_price_open_to_an_offer_is_the_amount_asked(text, amount, currency):
    assert money.read(text) == ({"amount": amount, "currency": currency}, "")


@pytest.mark.parametrize("text", LEFT_OUT)
def test_a_sentence_about_offers_is_no_price(text):
    assert money.read(text) == (None, money.MORE)


@pytest.mark.parametrize("text, why", [("$1,250 OBO", money.TWO_WAYS), ("€1,250 ono", money.TWO_WAYS), ("£1.250 ono", money.TWO_WAYS),
                                       ("250 ono", money.NO_CURRENCY),
                                       ("£250 ono EUR", money.TWO_CURRENCIES), ("£1,23,45 ono", money.MORE), ("ono", money.NO_AMOUNT)])
def test_an_ending_changes_nothing_about_the_number_and_its_currency(text, why):
    assert money.read(text) == (None, why)
