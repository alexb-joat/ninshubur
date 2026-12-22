# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""robots.txt is read the way RFC 9309 says: the longest matching rule wins, ``allow`` wins a tie, ``*`` and a
closing ``$`` are wildcards, every group for the chosen user agent counts, and paths are compared after the RFC's
percent-encoding. The three real files in ``tests/samples/robots/`` were fetched on 13 Dec 2026; the stdlib parser
Ninshubur used before read each of them wrongly, in both directions."""
from __future__ import annotations

from pathlib import Path

import pytest

from ninshubur.fetch import RobotsCache

SAMPLES = Path(__file__).parent / "samples" / "robots"


def allowed(body: str, url: str) -> bool:
    return RobotsCache.evaluate(body, 200, url)[0]


def sample(host: str) -> str:
    return (SAMPLES / f"{host}.txt").read_text(encoding="utf-8")


def test_microsoft_allows_its_search_api_under_a_disallow_all():
    """``Disallow: /`` comes first, then ``Allow: /api/pcsx``: the longer rule wins (RFC 9309 2.2.2)."""
    body = sample("apply.careers.microsoft.com")
    assert allowed(body, "https://apply.careers.microsoft.com/api/pcsx/search?domain=microsoft.com&location=Serbia")
    assert allowed(body, "https://apply.careers.microsoft.com/careers?query=engineer")
    assert allowed(body, "https://apply.careers.microsoft.com/")  # Allow: /$
    assert not allowed(body, "https://apply.careers.microsoft.com/jobs")
    assert not allowed(body, "https://apply.careers.microsoft.com/index.html")  # /$ is the root only


def test_google_careers_page_one_is_allowed_and_paging_is_not():
    """Google disallows ``…/jobs/results/?*&page=``: the ``*`` is a wildcard, not a character."""
    body = sample("www.google.com")
    base = "https://www.google.com/about/careers/applications/jobs/results/"
    assert allowed(body, base + "?location=Serbia")
    assert allowed(body, base + "?q=engineer&location=Serbia")
    assert not allowed(body, base + "?q=engineer&location=Serbia&page=2")
    assert not allowed(body, base + "?page=2")


def test_meta_careers_cursor_and_php_urls_are_disallowed():
    """Meta disallows ``/*cursor=`` and ``/*.php`` for every crawler."""
    body = sample("www.metacareers.com")
    assert allowed(body, "https://www.metacareers.com/jobs")
    assert not allowed(body, "https://www.metacareers.com/jobs?cursor=abc")
    assert not allowed(body, "https://www.metacareers.com/careers/index.php")
    assert not allowed(body, "https://www.metacareers.com/resume/")


def test_the_longest_match_wins_whatever_the_order():
    """RFC 9309 2.2.2: the most specific rule (most octets) is used, not the first one in the file."""
    body = "User-agent: *\nAllow: /example/page/\nDisallow: /example/page/disallowed.gif\n"
    assert allowed(body, "https://h/example/page/")
    assert allowed(body, "https://h/example/page/other.gif")
    assert not allowed(body, "https://h/example/page/disallowed.gif")


def test_allow_wins_a_tie():
    """RFC 9309 2.2.2: when an allow and a disallow rule match equally, allow is used."""
    assert allowed("User-agent: *\nDisallow: /p\nAllow: /p\n", "https://h/p/x")
    assert allowed("User-agent: *\nDisallow: /*.gif\nAllow: /a.gif\n", "https://h/a.gif")  # 6 octets each


def test_dollar_anchors_the_end_and_star_matches_any_run():
    body = "User-agent: *\nDisallow: /*.gif$\nDisallow: /fish*shop\n"
    assert not allowed(body, "https://h/img/a.gif")
    assert allowed(body, "https://h/img/a.gif?size=2")  # the query follows, so .gif is not at the end
    assert not allowed(body, "https://h/fish/and/shop")
    assert not allowed(body, "https://h/fishshop")
    assert allowed(body, "https://h/fis/shop")


def test_every_group_for_the_agent_counts_and_blank_lines_do_not_end_a_group():
    """RFC 9309 2.2.1: groups for the same agent are combined, and blank lines may sit inside a group."""
    two_star = "User-agent: *\nDisallow: /a\n\nUser-agent: *\nDisallow: /b\n"
    assert not allowed(two_star, "https://h/a") and not allowed(two_star, "https://h/b")
    gap = "User-agent: *\n\nDisallow: /private\n"
    assert not allowed(gap, "https://h/private/x")
    named = "User-agent: Ninshubur\nDisallow: /x\n\nUser-agent: *\nDisallow: /\n\nUser-agent: Ninshubur\nDisallow: /y\n"
    assert allowed(named, "https://h/z")  # the groups naming us replace the * group
    assert not allowed(named, "https://h/x") and not allowed(named, "https://h/y")


def test_paths_are_compared_after_rfc_percent_encoding():
    """RFC 9309 2.2.2: non-ASCII is percent-encoded (UTF-8), an encoded unreserved character is decoded, and hex
    digits compare in any case. An encoded slash in the URL is also read decoded, and that reading can only refuse."""
    assert not allowed("User-agent: *\nDisallow: /foo/bar/ツ\n", "https://h/foo/bar/%E3%83%84")
    assert not allowed("User-agent: *\nDisallow: /foo/bar/%e3%83%84\n", "https://h/foo/bar/ツ")
    assert not allowed("User-agent: *\nDisallow: /foo/bar/%62%61%7A\n", "https://h/foo/bar/baz")
    assert not allowed("User-agent: *\nDisallow: /a/b\n", "https://h/a%2Fb")
    assert allowed("User-agent: *\nDisallow: /search?q=a b\n", "https://h/search?q=ab")
    assert not allowed("User-agent: *\nDisallow: /search?q=a b\n", "https://h/search?q=a%20b")


def test_empty_rules_and_rules_before_any_group_change_nothing():
    assert allowed("User-agent: *\nDisallow:\n", "https://h/x")
    assert not allowed("User-agent: *\nAllow:\nDisallow: /\n", "https://h/x")  # an empty Allow matches nothing
    assert allowed("Disallow: /\nUser-agent: *\nAllow: /\n", "https://h/x")


def test_a_fractional_crawl_delay_is_honoured():
    """The stdlib parser dropped any Crawl-delay that was not a whole number; a slower pace is always kept."""
    assert RobotsCache.evaluate("User-agent: *\nCrawl-delay: 2.5\n", 200, "https://h/x") == (True, 2.5)
    assert RobotsCache.evaluate("User-agent: *\nCrawl-delay: 5\n", 200, "https://h/x") == (True, 5.0)
    assert RobotsCache.evaluate("User-agent: *\nCrawl-delay: soon\n", 200, "https://h/x") == (True, None)
    assert RobotsCache.evaluate("User-agent: *\nCrawl-delay: -3\n", 200, "https://h/x") == (True, None)


@pytest.mark.parametrize("body,url,ok", [
    ("User-agent: Ninshubur\nDisallow: /\nUser-agent: *\nAllow: /\n", "https://h/x", False),
    ("User-agent: ninshubur/0.3.1\nDisallow: /x\nUser-agent: *\nAllow: /\n", "https://h/x", False),
    ("User-agent: NinshuburBot\nDisallow: /x\n", "https://h/x", False),
    ("User-agent: NinshuburBot\nAllow: /x\nUser-agent: *\nDisallow: /\n", "https://h/x", False),
])
def test_a_group_naming_us_in_any_form_can_only_refuse_more(body, url, ok):
    """The wider reading of our name (G3) is kept: it can refuse or slow down, never let a URL through."""
    assert allowed(body, url) is ok


def test_a_pathological_pattern_is_matched_quickly():
    import time  # CPU time of this process: other work on the machine does not count, a slow matcher does
    body = "User-agent: *\n" + "".join(f"Disallow: /{'*a' * 40}b{i}\n" for i in range(200))
    t = time.process_time()
    assert allowed(body, "https://h/" + "a" * 2000)
    assert time.process_time() - t < 2.0


@pytest.mark.parametrize("key", ["Useragent", "User_agent", "User agent", "USER-AGENT"])
def test_a_misspelt_user_agent_line_still_starts_a_group(key):
    """Google's parser reads these spellings as User-agent lines; read otherwise, the Allow under them would join the
    ``*`` group above and cancel its Disallow."""
    assert not allowed(f"User-agent: *\nDisallow: /\n{key}: Googlebot\nAllow: /\n", "https://h/x")


def test_a_zero_crawl_delay_for_us_keeps_the_star_groups_delay():
    body = "User-agent: Ninshubur\nCrawl-delay: 0\nDisallow: /p\nUser-agent: *\nCrawl-delay: 10\n"
    assert RobotsCache.evaluate(body, 200, "https://h/x") == (True, 10.0)
    body = "User-agent: Ninshubur\nDisallow: /p\nUser-agent: *\nCrawl-delay: 4\nUser-agent: *\nCrawl-delay: 7\n"
    assert RobotsCache.evaluate(body, 200, "https://h/x") == (True, 7.0)


@pytest.mark.parametrize("name", ["", "hub", "nin"])
def test_only_our_exact_token_picks_a_group_and_part_of_it_can_only_refuse(name):
    assert not allowed(f"User-agent: {name}\nAllow: /\nUser-agent: *\nDisallow: /\n", "https://h/x")


def test_an_encoded_slash_in_a_disallow_rule_also_refuses_the_plain_path():
    assert not allowed("User-agent: *\nDisallow: /a%2Fb\n", "https://h/a/b")
    assert not allowed("User-agent: *\nDisallow: /a%2Fb\n", "https://h/a%2Fb")
    assert allowed("User-agent: *\nDisallow: /a%2Fb\n", "https://h/a/c")


def test_a_large_robots_file_is_read_quickly_for_many_urls():
    # This thread's CPU time with the collector paused: process_time also counted other threads and collections over the
    # whole suite's objects, and failed at 1.06-1.37 s in full runs while the loop itself takes about 0.4 s. A busy machine
    # still slows the CPU itself (1.15 s at a load of 20), so the best of up to five tries counts: slow code fails them all.
    import gc
    import time
    body = "User-agent: *\n" + "".join(f"Disallow: /section-{i}/*/page-{i}.html$\n" for i in range(9000))
    was = gc.isenabled()
    gc.disable()
    try:
        best = float("inf")
        for _ in range(5):
            t = time.thread_time()
            for i in range(50):
                allowed(body, f"https://h/other/{i}?q=%2Fx")
            best = min(best, time.thread_time() - t)
            if best < 1.0:
                break
    finally:
        if was:
            gc.enable()
    assert best < 1.0


# str.splitlines() also ends a line at \v, \f, \x1c-\x1e, \x85, U+2028 and U+2029; robots.txt lines end at LF, CRLF or a
# lone CR only, so the text after one of those characters stays part of its line (a comment stays a comment).
OTHER_BREAKS = ["\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", " ", " "]


@pytest.mark.parametrize("brk", OTHER_BREAKS, ids=[f"U+{ord(c):04X}" for c in OTHER_BREAKS])
def test_a_comment_line_with_another_break_character_adds_no_rule(brk):
    body = f"User-agent: *\nDisallow: /private\n# old note{brk}Allow: /private\n"
    assert not allowed(body, "https://h.example/private/x")


@pytest.mark.parametrize("brk", OTHER_BREAKS, ids=[f"U+{ord(c):04X}" for c in OTHER_BREAKS])
def test_a_comment_line_with_another_break_character_names_nobody(brk):
    body = f"User-agent: *\nAllow: /\n# old note{brk}User-agent: Ninshubur\nDisallow: /\n"
    assert RobotsCache.named_rules(body, "Ninshubur") is None
    assert allowed(body, "https://h.example/private/x")
