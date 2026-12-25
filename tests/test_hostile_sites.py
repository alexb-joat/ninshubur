# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What holds against a website that answers badly on purpose (docs/guardrails.md)."""
from __future__ import annotations

from dataclasses import replace

import httpx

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
