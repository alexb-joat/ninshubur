# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Slips in a robots.txt (30 Dec 2026): a rule without its colon or misspelt, and a file answered with another 2xx than 200,
were read as "no rules" and the path was fetched. RFC 9309 has no word on either. The file is read twice, as the RFC writes it
and with the slips put right, and a page is asked for only when both readings allow it."""
from __future__ import annotations

import pytest

from ninshubur.adapters.base import FetchPlan
from ninshubur.fetch import ROBOTS_TOKEN, RobotsCache
from tests.conftest import NOW
from tests.test_fetch import HOST, SPEC, SRC, make, run

TEXT = {"Content-Type": "text/plain"}


def ok(body: str, path: str = "/private/a") -> bool:
    return RobotsCache.evaluate(body, 200, f"https://{HOST}{path}")[0]


@pytest.mark.parametrize("line", [
    "Disallow /private", "Disallow\t/private", "disallow   /private  # keep out", "Disallow = /private", "Disallow/private",
    "Disallow /private and all below it", "- Disallow: /private", "Dis-allow /private",
    "Dissallow: /private", "Dissalow: /private", "Disalow: /private", "Diasllow: /private", "Disallaw: /private",
    "Disllow: /private", "Disallows: /private", "Disallowed: /private", "DISALOW /private", "Disalow : /private",
    "Disallow： /private",
])
def test_a_disallow_without_its_colon_or_misspelt_still_refuses(line):
    body = f"User-agent: *\n{line}\n"
    assert not ok(body) and ok(body, "/public")


@pytest.mark.parametrize("line", ["User-agent *", "User agent *", "Useragent *", "User-agnet: *", "User-agents: *", "User–agent: *",
                                  "Usr-agent: *", "User-agent Ninshubur", "User-agent = *"])
def test_a_user_agent_line_with_a_slip_still_starts_its_group(line):
    body = f"{line}\nDisallow: /private\n"
    assert not ok(body) and ok(body, "/public")


def test_a_slip_never_allows_what_the_file_refuses_as_written():
    assert not ok("User-agent: *\nDisallow: /private\nAllow /private\n")
    assert not ok("User-agent: *\nDisallow: /private\nUser-agent Ninshubur\nAllow: /x\n")
    assert not ok("User-agent: *\nDisallow: /a\nUser-agent Googlebot\nDisallow: /private\n")  # written, it is still ours
    assert not ok("User-agent: *\nDisallow: /\nUser-agent Googlebot\nAllow: /\n")  # Googlebot's Allow is not ours


def test_an_allow_without_its_colon_is_read_beside_a_disallow_without_one():
    body = "User-agent *\nDisallow /\nAllow /public\n"
    assert ok(body, "/public") and not ok(body)


@pytest.mark.parametrize("body", [
    "User-agent: *\nDisallow:\n", "User-agent: *\nDisallow\n", "User-agent: *\nSitemap: https://h.example/private\n",
    "User-agent: *\nDisallowAITraining: /\nDisallow: /x\n", "User-agent: *\nContent-Signal: ai-train=no\nHost: h.example\n",
    "User-agent: *\nNoindex: /private\n", "User-agent: *\n# Disallow /private\n", "User-agent: Googlebot\nDisallow /private\n",
    "<html><p>No robots.txt here, all are allowed</p></html>", "Disallow /private\n", "User-agent: *\nDisallow all bad robots\n",
    "User-agent: *\nAllow: /\nUnallow: /private\n",
])
def test_other_lines_refuse_nothing(body):
    assert ok(body)


def test_a_name_with_a_slip_counts_as_naming_us():
    """A reviewed path exception is only for a file that does not name Ninshubur."""
    assert RobotsCache.names_token("User-agent Ninshubur\nDisallow: /x\n", ROBOTS_TOKEN)
    assert not RobotsCache.names_token("User-agent Googlebot\nDisallow: /x\n", ROBOTS_TOKEN)


def fetched(home, policy, status: int, body: str, path: str = "/private/a"):
    f, conn, seen, clock = make(home, policy, {(HOST, "/robots.txt"): {"status": status, "body": body, "headers": TEXT},
                                               (HOST, "*"): {"body": {"a": 1}}})
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}{path}", key="t:x"), SRC, SPEC))
    return r, [p for _, p, *_ in seen.calls]


@pytest.mark.parametrize("status", [201, 202, 203, 226])
def test_the_rules_of_another_2xx_answer_are_followed(home, policy, status):
    r, calls = fetched(home, policy, status, "User-agent: *\nDisallow: /private\n")
    assert (r.error, calls) == ("refused:robots_disallow", ["/robots.txt"])
    r, _ = fetched(home, policy, status, "User-agent: *\nDisallow: /private\n", "/public")
    assert (r.error, r.status) == (None, 200)


@pytest.mark.parametrize("status,body", [
    (202, ""), (202, "<html>checking your browser</html>"),  # accepted, not answered yet: a waiting page
    (206, "User-agent: *\nDisallow: /x\n"),                  # a part of the file, and we asked for all of it
])
def test_an_answer_that_is_not_the_whole_file_leaves_the_host_alone(home, policy, status, body):
    r, calls = fetched(home, policy, status, body)
    assert (r.error, calls) == ("refused:robots_unreachable", ["/robots.txt"])


@pytest.mark.parametrize("status,body", [(204, ""), (203, ""), (203, "Sitemap: https://api.example/map.xml\n"), (200, "")])
def test_an_empty_file_still_allows(home, policy, status, body):
    r, _ = fetched(home, policy, status, body)
    assert (r.error, r.status) == (None, 200)


def test_an_answer_stored_without_its_rules_by_an_older_version_is_read_again(home, policy):
    f, conn, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 203, "body": "User-agent: *\nDisallow: /private\n", "headers": TEXT},
                                           (HOST, "*"): {"body": {"a": 1}}})
    conn.execute("INSERT INTO robots(host, body, fetched_at, status, crawl_delay) VALUES (?,?,?,?,?)", (HOST, "", NOW - 60, 203, None))
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/private/a", key="t:x"), SRC, SPEC))
    assert (r.error, [p for _, p, *_ in seen.calls]) == ("refused:robots_disallow", ["/robots.txt"])


def test_a_large_file_of_slips_is_read_quickly():
    import time
    body = "User-agent *\n" + "".join(f"Disalow /s{i}\nword{i} x{i}\n" for i in range(12000)) + "x" * 100000
    t = time.process_time()
    assert ok(body, "/public") and not ok(body, "/s11999")
    assert time.process_time() - t < 3.0


@pytest.mark.parametrize("name", ["Ninshubur", "NinshuburBot", "Ninshubur/0.3.1", "*"])
@pytest.mark.parametrize("value,delay", [("10", 10.0), ("10s", 10.0), ("1,5", 1.5), ("2 min", 120.0)])
def test_a_delay_with_a_unit_counts_however_the_group_names_us(name, value, delay):
    assert RobotsCache.evaluate(f"User-agent: {name}\nCrawl-delay: {value}\n", 200, f"https://{HOST}/x") == (True, delay)
