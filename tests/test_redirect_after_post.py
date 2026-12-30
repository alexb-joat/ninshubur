# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A POST answered 303 is followed with a GET that carries no body (RFC 9110 15.4.4); it was posted again (30 Dec 2026)."""
from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from ninshubur.adapters.base import FetchPlan
from tests.test_fetch import HOST, SPEC, SRC, make, run

POSTS = replace(SPEC, methods=frozenset({"GET", "POST"}))
PLAN = FetchPlan(url=f"https://{HOST}/search", key="p", method="POST", body=b'{"q":1}', headers=(("Content-Type", "application/json"), ("X-Kept", "1")))


def ask(home, policy, status: int, spec=POSTS):
    got = []

    def page(req: httpx.Request) -> httpx.Response:
        got.append((req.method, req.url.path, req.content, "content-type" in req.headers, req.headers.get("x-kept")))
        if req.url.path == "/search":
            return httpx.Response(status, headers={"Location": "/result"})
        return httpx.Response(200, content=b"{}", headers={"Content-Type": "application/json"})
    f, *_ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404}, (HOST, "/search"): page, (HOST, "/result"): page})
    return run(f.fetch(PLAN, SRC, spec)), got


def test_a_303_is_followed_with_a_get_and_no_body(home, policy):
    r, got = ask(home, policy, 303)
    assert r.status == 200 and got == [("POST", "/search", b'{"q":1}', True, "1"), ("GET", "/result", b"", False, "1")]


def test_a_source_that_may_only_post_does_not_get(home, policy):
    r, got = ask(home, policy, 303, replace(SPEC, methods=frozenset({"POST"})))
    assert r.error == "refused:method_not_allowed" and [g[0] for g in got] == ["POST"]


@pytest.mark.parametrize("status", [307, 308])
def test_a_307_or_308_repeats_the_post(home, policy, status):
    r, got = ask(home, policy, status)
    assert r.status == 200 and [g[:3] for g in got] == [("POST", "/search", b'{"q":1}'), ("POST", "/result", b'{"q":1}')]
