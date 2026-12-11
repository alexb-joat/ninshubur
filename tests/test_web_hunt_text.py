# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Bug hunt on the page: odd paths, header text and the frame list.

Real HTTP over 127.0.0.1 to a ``Site`` on a free port and a temporary data folder, like ``test_web.py``."""

from __future__ import annotations

import pytest

from ninshubur import web
from tests import hunt_page
from tests.hunt_page import Page, raw, status

hdata, hpage = hunt_page.hdata, hunt_page.hpage  # fixtures


# --- 6. paths ------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "path",
    [
        "//evil.example/api/state",
        "/static/../config.yaml",
        "/static/%2e%2e/config.yaml",
        "/static/app.js/",
        "/" + "a" * 60000,
        "/?",
        "/%00",
        "/api/state%00",
        "/é",
    ],
)
def test_hunt_odd_paths_never_5xx_and_never_leave_static(hpage, path):
    out = raw(hpage.port, f"GET {path.encode('utf-8').decode('latin-1')} HTTP/1.1\r\nHost: 127.0.0.1:{hpage.port}\r\n\r\n".encode("latin-1"))
    assert status(out) < 500, out[:150]
    assert b"sources:" not in out.split(b"\r\n\r\n", 1)[1], "a file of the data folder reached the client"


def test_hunt_head_never_has_a_body_on_any_route(hpage):
    for path in ("/", "/healthz", "/api/state", "/static/app.js", "/nope", "/api/score", "/api/orders", "/api/results", "/api/live"):
        out = raw(hpage.port, f"HEAD {path} HTTP/1.1\r\nHost: 127.0.0.1:{hpage.port}\r\n\r\n".encode())
        assert out.split(b"\r\n\r\n", 1)[1] == b"", path


# --- 7. header text and the frame list ----------------------------------------------------------------
@pytest.mark.parametrize("origin", ["http://exämple.test:8788", "http://日本.example:8788", "http://aı.test", "http://².test"])
def test_hunt_a_frame_origin_is_always_one_a_header_can_carry(origin):
    anc, _ = web.parse_frame_ancestors([origin])
    web.csp(anc).encode("latin-1")  # a header value is latin-1; send_header raises on anything else
    for o in anc:
        assert o.isascii()


def test_hunt_a_unicode_frame_origin_in_the_config_does_not_break_every_answer(hdata):
    p = Page(hdata, ancestors=web.parse_frame_ancestors(["http://日本.example:8788"])[0])
    try:
        assert p.get("/healthz")[0] == 200
        assert p.get("/")[0] == 200
    finally:
        p.close()


def test_hunt_the_token_is_never_copied_into_the_parent_link(hdata):
    p = Page(hdata)
    try:
        s, _, body = p.get("/?parent=http://127.0.0.1:8788/%7B%7Btoken%7D%7D%22%3E%3Cb")
        text = body.decode()
        assert text.count(p.site.token) == 1, "the token appears once, where the page keeps it"
        assert "<b" not in text.split('href="')[-1][:80] or "&lt;" in text
    finally:
        p.close()
