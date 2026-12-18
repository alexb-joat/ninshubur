# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Look-alike hosts under a shared suffix, found by the policy hunt of 9 Dec 2026: every host under ``co.uk`` counted as a
copy of every other one, because the last two labels were taken as the name, so a link to an unrelated UK site was a
high finding that dropped the item and made its source suspect."""
from __future__ import annotations

import pytest

from ninshubur import detectors


@pytest.mark.parametrize("host,allowed", [
    ("bbc.co.uk", ["jobs.co.uk"]),
    ("www.example.com.au", ["acme.com.au"]),
    ("shop.example.org.uk", ["acme.org.uk"]),
    ("alice.github.io", ["bob.github.io"]),
    ("a.university.ac.jp", ["company.co.jp"]),
    ("example.com", ["example.com"]),
    ("sub.example.com", ["example.com"]),
    ("", ["example.com"]),
])
def test_an_unrelated_host_under_a_shared_suffix_is_no_lookalike(host, allowed):
    assert detectors.is_lookalike(host, allowed) is None


@pytest.mark.parametrize("host,allowed,target", [
    ("jobz.co.uk", ["jobs.co.uk"], "jobs.co.uk"),
    ("www.acrne.com.au", ["acme.com.au"], "acme.com.au"),
    ("examp1e.com", ["example.com"], "example.com"),
    ("example.com.evil.example", ["example.com"], "example.com"),
    ("example.com-evil.example", ["example.com"], None),
    ("exarnple.co.uk", ["example.co.uk"], "example.co.uk"),
])
def test_a_near_copy_of_an_allowed_name_still_is(host, allowed, target):
    assert detectors.is_lookalike(host, allowed) == target


def test_a_link_to_an_unrelated_co_uk_site_is_not_a_finding_in_a_text():
    text = "Apply at https://www.bbc.co.uk/careers or https://jobs.co.uk/x"
    assert "lookalike_host" not in [f.code for f in detectors.scan_text(text, allowlisted_hosts=["jobs.co.uk"])]
    got = detectors.scan_text("https://jobz.co.uk/x", allowlisted_hosts=["jobs.co.uk"])
    assert [f.code for f in got] == ["lookalike_host"]
