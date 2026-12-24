# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Prices with commas: what a person would say each text is, or empty (``money.POUNDS``)."""
from __future__ import annotations

import pytest

from ninshubur import money

# Pounds: a comma before exactly three digits marks thousands.
POUNDS = [("£13,650", "13650", "£"), ("£7,995", "7995", "£"), ("£11,495", "11495", "£"), ("£1,250", "1250", "£"), ("£120,900", "120900", "£"),
          ("£ 2,000", "2000", "£"), ("2,500 GBP", "2500", "GBP"), ("GBP 2,500", "2500", "GBP"), ("£1,250 GBP", "1250", "GBP"), ("£999,000", "999000", "£")]

# Read today already, and to stay so.
ALREADY = [("£1,400.00", "1400", "£"), ("£1,250,000", "1250000", "£"), ("$2,500.50", "2500.50", "$"), ("₹1,50,000", "150000", "INR"),
           ("1.250,00 €", "1250", "EUR"), ("49,90 €", "49.90", "EUR"), ("€0,285", "0.285", "EUR"), ("$1,23", "1.23", "$"), ("$1,2345", "1.2345", "$"),
           ("£1,23", "1.23", "£"), ("£0,250", "0.25", "£"), ("1,250.500 KWD", "1250.50", "KWD"),
           ("1 250 kr", "1250", "kr"), ("£620", "620", "£")]

# Empty today, and to stay so.
EMPTY = ["1,234", "13,650", "1,234 KWD", "BHD 1,234", "1,234 OMR", "TND 1,234", "1,234 JOD", "IQD 1,234", "1,234 LYD", "£1,23,45", "£1,2345,678",
         "£01,234", "£1,234 each", "£1,234/month", "£2,500 to £20,000", "$2,500 to $20,000", "from £1,500", "£1,250 pcm", "£1,234 €", "1.250 €"]

# One text, two true meanings on real pages (24 Dec 2026): petrol at 1,649 € a litre in Berlin and $ 2,752 a gallon in Ecuador, and a flat or
# a van at the same text. The text alone can't say which, so they stay empty. A point before three digits is no comma, in pounds either.
BOTH = ["1,649 €", "€2,000", "$ 2,752", "USD 2,722", "$10,000", "£1.250", "1,250 EGP", "£1,250 EGP"]


@pytest.mark.parametrize("text, amount, currency", POUNDS + ALREADY)
def test_a_price_with_one_meaning_is_read(text, amount, currency):
    assert money.read(text) == ({"amount": amount, "currency": currency}, "")


@pytest.mark.parametrize("text", EMPTY + BOTH)
def test_a_price_with_no_single_meaning_is_left_out(text):
    assert money.read(text)[0] is None
