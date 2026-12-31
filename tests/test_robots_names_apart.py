# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Lines between two ``User-agent`` lines (30 Dec 2026). RFC 9309 2.2.4: other records, such as ``Sitemap``, must not interfere
with the groups, so only ``Allow`` and ``Disallow`` end a list of names. Such a line hid the rules from the names before it."""
from __future__ import annotations

import pytest

from ninshubur.adapters.base import FetchPlan
from ninshubur.fetch import RobotsCache
from tests.test_fetch import HOST, SPEC, SRC, make, run

BETWEEN = ["Sitemap: https://h.example/s.xml", "Crawl-delay: 5", "Host: h.example", "Content-Signal: search=yes", "Noindex: /x", "Clean-param: a /b",
           "no key at all", "# a comment", "", "Sitemap: https://h.example/s.xml\n\nHost: h.example"]


def read(body: str, path: str = "/private/a"):
    return RobotsCache.evaluate(body, 200, f"https://{HOST}{path}")


@pytest.mark.parametrize("us", ["Ninshubur", "*", "NinshuburBot", "Ninshubur/0.3.1"])
@pytest.mark.parametrize("line", BETWEEN)
def test_a_line_that_is_no_rule_does_not_end_the_list_of_names(us, line):
    body = f"User-agent: {us}\n{line}\nUser-agent: other\nDisallow: /private\n"
    assert not read(body)[0] and read(body, "/public")[0]
    assert not read(body.replace("Disallow: ", "Disalow: "))[0]  # beside a slip too


def test_nothing_is_sent_for_a_page_refused_that_way(home, policy):
    f, _, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"body": "User-agent: Ninshubur\nSitemap: https://h.example/\nUser-agent: x\nDisallow: /\n"},
                                        (HOST, "/a"): {"body": "{}"}})
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/a", key="a"), SRC, SPEC)).error == "refused:robots_disallow"
    assert [c[1] for c in seen.calls] == ["/robots.txt"]


@pytest.mark.parametrize("rule", ["Disallow: /x", "Allow: /x", "Disallow:", "Disalow: /x"])
def test_a_rule_ends_the_list(rule):
    """A misspelt one as well: read as no line at all, it would hand us the next crawler's ``Disallow: /``."""
    assert read(f"User-agent: *\n{rule}\nUser-agent: other\nDisallow: /\n")[0]


def test_the_longer_list_never_allows_more():
    assert not read("User-agent: *\nSitemap: https://h.example/s.xml\nUser-agent: other\nAllow: /private/a\nUser-agent: *\nDisallow: /private\n")[0]


def test_a_delay_counts_for_the_names_before_it_only():
    """RFC 9309 has no Crawl-delay; one that stands before the next name was not written for that one."""
    assert read("User-agent: other\nCrawl-delay: 30\nUser-agent: *\nDisallow: /private\n", "/public") == (True, None)
    assert read("User-agent: *\nCrawl-delay: 5\nUser-agent: other\nDisallow: /private\n", "/public") == (True, 5.0)


def test_a_delay_after_the_whole_list_counts_for_every_name():
    for us in ("Ninshubur", "*", "NinshuburBot"):
        for first, last in ((2, 20), (20, 2)):
            body = f"User-agent: {us}\nCrawl-delay: {first}\nSitemap: https://h.example/\nUser-agent: other\nCrawl-delay: {last}\nDisallow: /private\n"
            assert read(body, "/public") == (True, 20.0)
