# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The address robots.txt is asked about is the one the server gets (30 Dec 2026). httpx resolves ``.`` and ``..`` before it
sends, the check read the path as it was written: ``/public/../private/a`` passed a ``Disallow: /private`` and the server
was asked for ``/private/a``. What httpx sends as written (``%2e%2e``, ``//``, ``\\``) is also read the way servers resolve
it, and that reading can only refuse."""
from __future__ import annotations

import httpx
import pytest

from ninshubur.adapters.base import FetchPlan
from ninshubur.fetch import RobotsCache, asked_path
from tests.test_fetch import HOST, SPEC, SRC, make, run

RULES = "User-agent: *\nDisallow: /private\n"
TEXT = {"Content-Type": "text/plain"}
# every one of these is /private/a to some server
HIDDEN = [
    "/public/../private/a", "/./private/a", "/public/./../private/a", "/../private/a", "/a/b/../../private/a",
    "/public/%2e%2e/private/a", "/public/%2E%2E/private/a", "/public/.%2e/private/a", "/%2e/private/a",
    "//private/a", "/public/..//private/a", "/public//%2e%2e/private/a", "/public//%2e%2e/%2e%2e/private/a",
    "/public%2F..%2Fprivate/a", "/public%2f%2e%2e%2fprivate/a", "/%2Fprivate/a", "/public/%252e%252e/private/a",
    "/public\\..\\private\\a", "/public/%2e%2e%5Cprivate/a",
]
ORDINARY = [
    "/", "", "/public/a", "/public/a.html", "/v1.2/list.json", "/.well-known/x", "/a..b/c", "/...", "/a/.../b", "/public/",
    "/public/a%20b", "/caf%C3%A9", "/café", "/a%2Fb", "/a//b", "/search?q=a%2Fb&page=2", "/go?u=https://h.example/private/a",
    "/go?u=/../private", "/go?u=%2F..%2Fprivate", "/x?", "/x?a=1.5&b=..", "/jobs/c++%20dev;v=1", "/@name/~me", "/public/..data/a",
    "/not/private/a", "/public/x/../a",
]


def pages(rules: str = RULES) -> dict:
    return {(HOST, "/robots.txt"): {"body": rules, "headers": TEXT}, (HOST, "*"): {"body": {"a": 1}}}


def asked(seen) -> list[str]:
    return [p for _, p, *_ in seen.calls if p != "/robots.txt"]


@pytest.mark.parametrize("path", HIDDEN)
def test_a_hidden_way_to_a_disallowed_path_is_not_asked(home, policy, path):
    f, _, seen, _ = make(home, policy, pages())
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}{path}", key="t:x"), SRC, SPEC))
    assert (r.error, asked(seen)) == ("refused:robots_disallow", [])


@pytest.mark.parametrize("path", HIDDEN)
def test_a_redirect_by_a_hidden_way_to_a_disallowed_path_is_not_followed(home, policy, path):
    routes = pages() | {(HOST, "/start"): lambda req: httpx.Response(302, headers={"Location": f"https://{HOST}{path}"})}
    f, _, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/start", key="t:x"), SRC, SPEC))
    assert (r.error, asked(seen)) == ("refused:robots_disallow", ["/start"])


@pytest.mark.parametrize("path", ORDINARY)
def test_an_ordinary_address_is_still_asked_as_before(home, policy, path):
    f, _, seen, _ = make(home, policy, pages())
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}{path}", key="t:x"), SRC, SPEC))
    assert (r.error, r.status, len(asked(seen))) == (None, 200, 1)


@pytest.mark.parametrize("path", [*ORDINARY, "/public/../b", "/a/%2e%2e/b", "//b", "/a\\b", "/x?y=/../z", "/a/./b/."])
def test_the_checked_path_is_the_one_on_the_request_line(home, policy, path):
    sent = []

    def answer(req: httpx.Request) -> httpx.Response:
        sent.append(req.url.raw_path.decode())
        return httpx.Response(200, json={})
    f, *_ = make(home, policy, {(HOST, "/robots.txt"): {"body": "", "headers": TEXT}, (HOST, "*"): answer})
    url = f"https://{HOST}{path}"
    run(f.fetch(FetchPlan(url=url, key="t:x"), SRC, SPEC))
    assert sent == [asked_path(url)]


@pytest.mark.parametrize("rules,path,ok", [
    ("Disallow: /*?", "/a?", False),  # the lone question mark is sent, so it is checked
    ("Disallow: /*?", "/a", True),
    ("Disallow: /\nAllow: /public/", "/public/../a", False),
    ("Disallow: /\nAllow: /public/", "/public/%2e%2e/a", False),
    ("Disallow: /\nAllow: /public/", "/public/a", True),
    ("Disallow: /\nAllow: /public/", "/x/../public/a", True),  # the server is asked for /public/a
    ("Disallow: /private/$", "/private/x/%2e%2e", False),
])
def test_rules_are_matched_against_what_is_sent(rules, path, ok):
    assert RobotsCache.evaluate(f"User-agent: *\n{rules}\n", 200, f"https://{HOST}{path}")[0] is ok


def test_a_link_that_leaves_its_allowed_path_by_dots_is_not_followed(policy):
    """``path_terms`` is asked about the path that would be requested, not about a word that the dots take away again."""
    def refusal(path: str, text: str = ""):
        return policy.allow_derived_link(f"https://ev.example{path}", base_url="https://ev.example/", adapter="event_sites",
                                         anchor_text=text)
    for path in ("/speakers/../admin", "/speakers/%2e%2e/admin", "/speakers/.%2E/admin"):
        assert refusal(path).code == "derived_path_term"
    assert refusal("/x/../speakers") is None and refusal("/speakers/") is None
