# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Phone numbers are hidden in a comment before it is stored; other numbers stay. Every number here is invented."""
from __future__ import annotations

import time

import pytest

from ninshubur.selfoffer import hide_phones

PHONES = [
    "+44 7700 900123", "07700 900123", "(415) 555-0123", "415-555-0123", "415.555.0123", "555-010-0145", "+49 30 00001234", "030/1234567",
    "0171 1234567", "06 12 34 56 78", "+33 6 12 34 56 78", "+7 912 345-67-89", "8 (912) 345-67-89", "+381 60 1234567", "060/123-4567",
    "+48 500 123 456", "500 123 456", "+86 138 1234 5678", "13812345678", "+34 612 34 56 78",
    # longer than the filter's pattern, with a trunk zero, dots, long dashes, a country code in brackets
    "+44 (0) 77 00 - 90 01 - 23", "+1.415.555.0123", "0171–1234–567", "(+44) 7700 900123", "0044 7700 900123", "tel 4155550123",
    "tel:+447700900123", "https://wa.me/447700900123", "call 1415555012",
]
OTHERS = [
    "2026-11-03 2026-11-05", "2009 - 2014", "1200 - 1500 a month", "192.168.100.200", "203.0.113.17:8080", "ISBN 978-3-16-148410-0",
    "order 4471-2280-19", "120000 - 150000", "90 000 - 120 000", "3.11.4 and 3.12.0", "1790000000", "14-16 May 2027", "03/11/2026",
    "case 2024-1187-33", "tag 20261230.114501", "100 000 000 rows", "pages 1234-1257", "RFC 5322 and 6854", "12345678901234567890",
    "build 7.0.0-56-generic",
    "€90000-120000", "12 500 - 15 000 PLN", "$150.000.000", "2019 2020 2021 2022", "ISO 27001 9001 14001", "09.00 - 17.00",
    "version 120.0.6099.109", "Windows 10.0.19045.3803", "1790000000000", "3.14159265358", "job 4012345678", "2026-12-30 09.30",
    "https://boards.example/acme/jobs/4012345678", "boards.example/acme/jobs/4012345678", "news.example/item?id=49922800123",
    "CVE-2026-123456", "40.7128 -74.0060", "zip 94107-1234", "5000000000 events",
    "1 200 000 users", "120000-150000 USD", "req 2026-11-0045", "Series B (2024) 45 000 000 EUR",
]


@pytest.mark.parametrize("number", PHONES)
def test_a_phone_number_is_hidden(number):
    hidden = hide_phones(f"Acme | Welder | Cork | {number}, ask for the yard.")
    assert "[phone]" in hidden and not any(c.isdigit() for c in hidden), hidden


@pytest.mark.parametrize("number", OTHERS)
def test_another_number_survives(number):
    text = f"Acme | Welder | Cork | {number} for that."
    assert hide_phones(text) == text


def test_an_address_and_the_words_around_a_number_survive():
    assert hide_phones("Mail jobs@acme.example or call +44 7700 900123. 3 seats, 2027.") == "Mail jobs@acme.example or call [phone]. 3 seats, 2027."


def test_two_numbers_side_by_side_are_both_hidden():
    hidden = hide_phones("Call 07700 900123 07700 900456 or 07700 900789 / 07700 900111")
    assert not any(c.isdigit() for c in hidden), hidden


@pytest.mark.parametrize("words", ["1", "1 ", "-", "+1 (", "0171/", "a.b/", "http://", "2026-11-03 ", "555-010-0145 ", "1.1.", "wa.me/", "a"])
def test_a_hostile_run_is_read_quickly(words):
    text, took = words * (20000 // len(words)), []
    for _ in range(3):
        start = time.process_time()
        hide_phones(text)
        took.append(time.process_time() - start)
    assert min(took) < 0.3
