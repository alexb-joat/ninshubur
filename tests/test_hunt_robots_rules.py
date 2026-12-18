# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""robots.txt as RFC 9309 reads it: found by the policy hunt of 9 Dec 2026. Before the fix a byte order mark hid the first
line, ``*`` and ``$`` were matched as plain characters, the first matching rule decided instead of the longest, and a
decimal ``Crawl-delay`` was dropped."""
from __future__ import annotations

import time

import pytest

from ninshubur.adapters.base import FetchPlan
from ninshubur.fetch import RobotsCache
from ninshubur.fetch import _robots_match as robots_match
from tests.test_fetch import HOST, SPEC, SRC, make, run


def _ok(body: str, url: str) -> bool:
    return RobotsCache.evaluate(body, 200, url)[0]


def test_a_byte_order_mark_does_not_hide_the_first_line_of_robots_txt():
    """The first line is almost always ``User-agent``: with the mark glued to it the file read as having no rules."""
    for bom in ("﻿", "﻿﻿"):
        assert _ok(f"{bom}User-agent: *\nDisallow: /private\n", "https://h.example/private/x") is False
        assert _ok(f"{bom}User-agent: Ninshubur\nDisallow: /\n", "https://h.example/x") is False


@pytest.mark.parametrize("rule,url,blocked", [
    ("/*/x", "https://h.example/private/x", True),
    ("/*/x", "https://h.example/x", False),
    ("/*?a=", "https://h.example/p?a=1", True),
    ("/*?a=", "https://h.example/p?b=1", False),
    ("/*.pdf$", "https://h.example/a/b.pdf", True),
    ("/*.pdf$", "https://h.example/a/b.pdf?x=1", False),
    ("/*.pdf$", "https://h.example/a/b.pdfx", False),
    ("/fish$", "https://h.example/fish", True),
    ("/fish$", "https://h.example/fish/", False),
    ("/fish*", "https://h.example/fishing", True),
    ("*", "https://h.example/anything", True),
    ("/", "https://h.example/", True),
    ("/a*b*c$", "https://h.example/a1b2c", True),
    ("/a*b*c$", "https://h.example/a1c2b", False),
    ("/a*a$", "https://h.example/a", False),  # the star needs its own "a" after the first one
    ("/%7euser", "https://h.example/~user", True),
    ("/~user", "https://h.example/%7Euser/x", True),
    ("/%c3%bc", "https://h.example/%C3%BC", True),
    ("/ü", "https://h.example/%C3%BC", True),
    ("/private", "https://h.example/PRIVATE", False),  # paths are case-sensitive
])
def test_robots_paths_match_with_star_and_dollar_and_normalised_escapes(rule, url, blocked):
    assert _ok(f"User-agent: *\nDisallow: {rule}\n", url) is (not blocked)


@pytest.mark.parametrize("body,allowed", [
    ("User-agent: *\nAllow: /\nDisallow: /private\n", False),                        # the longer rule wins, wherever it stands
    ("User-agent: *\nDisallow: /private\nAllow: /\n", False),
    ("User-agent: *\nDisallow: /private\nAllow: /private/x\n", True),
    ("User-agent: *\nAllow: /private/x\nDisallow: /private\n", True),
    ("User-agent: *\nAllow: /private/x\nDisallow: /private/x\n", True),               # a tie goes to Allow
    ("User-agent: *\nDisallow: /pr*\nAllow: /private/x\n", True),                      # 10 characters against 4
    ("User-agent: *\nDisallow: /private/*\nAllow: /p\n", False),
    ("User-agent: *\nDisallow:\n", True),                                              # an empty Disallow allows everything
    ("User-agent: *\nDisallow: /private\nUser-agent: Ninshubur\nAllow: /\n", True),    # the token's group replaces the star's
    ("User-agent: ninshubur\nDisallow: /private\nUser-agent: *\nAllow: /\n", False),   # the token is matched in any case
    ("User-agent: a\nUser-agent: Ninshubur\nDisallow: /private\n", False),             # one group, two names
    ("User-agent: a\nDisallow: /private\n\nUser-agent: Ninshubur\nUser-agent: b\nAllow: /\n", True),
    ("User-agent: Ninshubur\nDisallow: /private\n\nUser-agent: Ninshubur\nAllow: /private/x\n", True),  # two groups are combined
    ("User-agent: nin\nDisallow: /\n", False),        # a name that is part of ours names us: a doubt is a refusal
    ("User-agent: ninshubur-extra\nDisallow: /\n", False),  # so does one that holds ours (RobotsCache.named_rules)
    ("USER-AGENT: *\nDISALLOW: /private # not for bots\n", False),
    ("# User-agent: *\nDisallow: /private\n", True),                                   # no group: the rule belongs to nobody
    ("Disallow: /private\n", True),
    ("User-agent: *\r\nDisallow: /private\r\n", False),
    ("User-agent: *\rDisallow: /private\r", False),
    ("User-agent: *\nDisallow: /pri vate\n", True),                                # U+2028 is no line end: one odd rule
    ("User-agent: *\nDisallow: /x # c ommented\nDisallow: /private\n", False),
    ("User-agent: *\nSitemap: https://h.example/s.xml\nDisallow: /private\n", False),  # an unrelated line leaves the group open
])
def test_robots_rules_combine_the_way_the_rfc_says(body, allowed):
    assert _ok(body, "https://h.example/private/x") is allowed


@pytest.mark.parametrize("line,delay", [
    ("Crawl-delay: 5", 5.0), ("Crawl-delay: 1.5", 1.5), ("crawl-delay: 0.5 # polite", 0.5), ("Crawl-delay: 0", 0.0),
    ("Crawl-delay: -3", None), ("Crawl-delay: nan", None), ("Crawl-delay: inf", None), ("Crawl-delay: soon", None),
    ("Crawl-delay:", None), ("Crawl-delay: 1e400", None),
])
def test_a_crawl_delay_is_read_as_a_number_of_seconds_and_nothing_else(line, delay):
    assert RobotsCache.evaluate(f"User-agent: *\n{line}\n", 200, "https://h.example/x") == (True, delay)


def test_a_crawl_delay_of_the_token_wins_and_the_star_fills_in_when_the_token_has_none():
    both = "User-agent: *\nCrawl-delay: 9\nUser-agent: Ninshubur\nCrawl-delay: 2\n"
    assert RobotsCache.evaluate(both, 200, "https://h.example/x")[1] == 2.0
    only_star = "User-agent: *\nCrawl-delay: 9\nUser-agent: Ninshubur\nDisallow: /nope\n"
    assert RobotsCache.evaluate(only_star, 200, "https://h.example/x")[1] == 9.0


def test_a_pattern_of_many_stars_matches_in_linear_time():
    t0 = time.perf_counter()
    assert robots_match("/" + "a*" * 3000 + "b", "/" + "a" * 5000) is False
    assert robots_match("/" + "*" * 5000 + "$", "/" + "a" * 5000) is True
    assert time.perf_counter() - t0 < 2.0


def test_fetch_refuses_a_path_that_a_robots_txt_with_a_mark_and_a_wildcard_disallows(home, policy):
    body = "﻿User-agent: *\nDisallow: /*/secret\n"
    routes = {(HOST, "/robots.txt"): {"body": body.encode(), "headers": {"Content-Type": "text/plain; charset=utf-8"}},
              (HOST, "/a/secret"): {"body": {}}, (HOST, "/a/public"): {"body": {}}}
    f, conn, seen, _ = make(home, policy, routes)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/a/secret", key="k"), SRC, SPEC)).error == "refused:robots_disallow"
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/a/public", key="k2"), SRC, SPEC)).ok
    assert (HOST, "/a/secret", "GET", False) not in seen.calls


def test_a_decimal_crawl_delay_spaces_the_requests(home, policy):
    routes = {(HOST, "/robots.txt"): {"body": "User-agent: *\nCrawl-delay: 2.5\n", "headers": {"Content-Type": "text/plain"}},
              (HOST, "/p"): {"body": {}}}
    f, conn, seen, clock = make(home, policy, routes)
    run(f.fetch(FetchPlan(url=f"https://{HOST}/p", key="k"), SRC, SPEC))
    run(f.fetch(FetchPlan(url=f"https://{HOST}/p", key="k2"), SRC, SPEC))
    assert any(s >= 2.5 for s in clock.sleeps)
