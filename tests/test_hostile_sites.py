# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What holds against a website that answers badly on purpose (docs/guardrails.md)."""
from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from ninshubur.fetch import FetchPlan

from test_fetch import HOST, SPEC, SRC, make, run

TEXT = {"Content-Type": "text/plain"}
ALLOW = {"body": "User-agent: *\nAllow: /\n", "headers": TEXT}


def _fetch(f, url, spec=SPEC, key="k"):
    return run(f.fetch(FetchPlan(url=url, key=key), SRC, spec))


def test_no_cookie_is_stored_or_sent_within_a_site_or_across_sites(home, policy):
    sent: list[str | None] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers.get("cookie"))
        return httpx.Response(200, content=b"{}", headers=[("Content-Type", "application/json"),
                                                           ("Set-Cookie", "track=visitor-1; Path=/"),
                                                           ("Set-Cookie", "wide=1; Domain=co.uk; Path=/")])

    hosts = ("alpha.co.uk", "beta.co.uk")
    routes = {(h, p): answer for h in hosts for p in ("/robots.txt", "/a", "/b")}
    f, conn, seen, clock = make(home, policy, routes)
    spec = replace(SPEC, hosts=frozenset(hosts))
    for n, url in enumerate(f"https://{h}{p}" for h in hosts for p in ("/a", "/b")):
        _fetch(f, url, spec, key=f"k{n}")
    assert len(sent) >= 4 and set(sent) == {None}
    assert not list(f._client.cookies.jar)


# Redirect addresses no URL reader can take apart, or that the HTTP client cannot build a request from.
BAD_LOCATIONS = ["https://[bad/x", "//[", "https://[::1/x", "http://[", "https://a]b/x", "https://exa\u2100mple.example/",
                 "https://%s/x" % ("a" * 300), "https://api.example:99999999/x", "https://\x85/x", "mailto:x@example.org"]


@pytest.mark.parametrize("location", BAD_LOCATIONS)
def test_a_malformed_redirect_fails_that_page_only(home, policy, location):
    raw = location.encode("utf-8")
    routes = {(HOST, "/robots.txt"): ALLOW,
              (HOST, "/bad"): lambda r: httpx.Response(302, headers=[(b"Location", raw)]),
              (HOST, "/good"): {"body": [{"a": 1}]}}
    f, conn, seen, clock = make(home, policy, routes)
    bad = _fetch(f, f"https://{HOST}/bad", key="bad")
    assert bad.status != 200 and (bad.error or bad.findings)
    assert _fetch(f, f"https://{HOST}/good", key="good").status == 200


@pytest.mark.parametrize("location", BAD_LOCATIONS)
def test_a_malformed_robots_redirect_leaves_the_site_unreachable_and_others_readable(home, policy, location):
    raw = location.encode("utf-8")
    other = "other.example"
    routes = {(HOST, "/robots.txt"): lambda r: httpx.Response(302, headers=[(b"Location", raw)]),
              (HOST, "/x"): {"body": [{"a": 1}]}, (other, "/robots.txt"): ALLOW, (other, "/x"): {"body": [{"a": 1}]}}
    f, conn, seen, clock = make(home, policy, routes)
    spec = replace(SPEC, hosts=frozenset({HOST, other}))
    bad = _fetch(f, f"https://{HOST}/x", spec, key="bad")
    assert bad.status != 200 and (HOST, "/x", "GET", False) not in seen.calls
    assert _fetch(f, f"https://{other}/x", spec, key="good").status == 200
