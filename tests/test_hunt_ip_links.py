# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Addresses written as links in a text field, found by the policy hunt of 9 Dec 2026: an IPv6 address in brackets and an
IPv4 address in a short, decimal or hex form were not found, where the dotted form was."""
from __future__ import annotations

import pytest

from ninshubur import detectors


def _codes(text: str) -> list[str]:
    return [f.code for f in detectors.scan_text(text)]


@pytest.mark.parametrize("link", [
    "https://[2001:db8::1]/x", "http://[::1]/", "https://[::ffff:127.0.0.1]:443/a?b=c", "http://[fe80::1%25eth0]/",
    "https://127.0.0.1/", "http://10.0.0.1:8080/x",
    "https://127.1/", "http://127.1/", "https://2130706433/", "http://0x7f.1/", "https://0177.0.0.1/admin", "http://0x7f000001",
    "HTTPS://3232235777/x",
])
def test_a_link_to_an_address_is_found_in_every_form(link):
    assert _codes(f"see {link} for details") == ["url_ip_literal"]
    assert _codes(f"({link})") == ["url_ip_literal"]
    assert _codes(f'<a href="{link}">x</a>') == ["url_ip_literal"]


@pytest.mark.parametrize("text", [
    "see https://example.com/ and https://www.example.org/jobs?id=127.1 for details",
    "version 2130706433 and 127.1 and 0x7f.1 with no link", "https://example.com/2130706433", "https://example.com/[::1]",
    "https://1password.com/", "https://3d.example/", "https://a.b/x#[1]", "[https://example.com/]", "see [1] and [2]",
])
def test_a_link_to_a_name_or_a_number_that_is_no_host_is_not_flagged(text):
    assert "url_ip_literal" not in _codes(text)


def test_one_finding_per_link_and_a_second_link_is_counted_on_its_own():
    assert _codes("https://[::1]/ and https://127.1/") == ["url_ip_literal", "url_ip_literal"]
    assert _codes("https://127.0.0.1/") == ["url_ip_literal"]
