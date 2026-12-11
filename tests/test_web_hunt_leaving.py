# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Bug hunt on the page: clients that leave mid-answer or stall mid-body.

Real HTTP over 127.0.0.1 to a ``Site`` on a free port and a temporary data folder, like ``test_web.py``."""

from __future__ import annotations

import socket
import struct
import time

import pytest

from ninshubur import web
from tests import hunt_page
from tests.hunt_page import Page, quiet, raw

hdata, hpage = hunt_page.hdata, hunt_page.hpage  # fixtures


# --- 1. a client that leaves mid-answer ---------------------------------------------------------
@pytest.mark.parametrize("path", ["/", "/api/state", "/healthz", "/nope", "/static/app.js"])
def test_hunt_a_client_that_resets_the_connection_leaves_no_traceback_and_the_page_goes_on(hpage, capsys, path):
    for _ in range(25):
        raw(hpage.port, f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{hpage.port}\r\n\r\n".encode(), linger_reset=True)
    assert hpage.get("/healthz")[0] == 200
    assert "Traceback" not in quiet(capsys)


@pytest.mark.parametrize("exc", [BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError])
def test_hunt_a_route_whose_client_left_leaves_no_traceback_and_the_page_goes_on(hpage, capsys, monkeypatch, exc):
    def route(site, request):
        raise exc(32, "gone")

    monkeypatch.setitem(web.GET_ROUTES, "/api/hunt", route)
    code, _, _ = _try(hpage, "/api/hunt")
    assert code in (None, 500)
    assert hpage.get("/healthz")[0] == 200
    assert "Traceback" not in quiet(capsys)


def _try(hpage, path):
    try:
        s, h, b = hpage.get(path)
        return s, h, b
    except OSError:
        return None, {}, b""


def test_hunt_a_client_that_leaves_while_the_answer_is_written_leaves_no_traceback(hpage, capsys, monkeypatch):
    big = {"x": "y" * 8_000_000}
    monkeypatch.setitem(web.GET_ROUTES, "/api/hunt", lambda site, request: (200, big))
    for _ in range(3):
        s = socket.create_connection(("127.0.0.1", hpage.port), timeout=5)
        s.sendall(f"GET /api/hunt HTTP/1.1\r\nHost: 127.0.0.1:{hpage.port}\r\n\r\n".encode())
        s.recv(1024)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        s.close()
    assert hpage.get("/healthz")[0] == 200
    assert "Traceback" not in quiet(capsys)


def test_hunt_a_post_that_stalls_in_its_body_leaves_no_traceback(hdata, capsys, monkeypatch):
    monkeypatch.setattr(web._Handler, "timeout", 0.3)
    p = Page(hdata)
    try:
        head = (
            f"POST /api/stop HTTP/1.1\r\nHost: 127.0.0.1:{p.port}\r\nOrigin: http://127.0.0.1:{p.port}\r\n"
            f'{web.TOKEN_HEADER}: {p.site.token}\r\nContent-Type: application/json\r\nContent-Length: 50\r\n\r\n{{"a":'
        )
        raw(p.port, head.encode(), read=False)
        time.sleep(0.8)
        assert p.get("/healthz")[0] == 200
        assert "Traceback" not in quiet(capsys)
    finally:
        p.close()


def test_hunt_an_error_that_is_not_a_client_leaving_is_still_reported(hpage, capsys):
    try:
        raise ValueError("a real fault")
    except ValueError:
        hpage.site.handle_error(None, ("127.0.0.1", 1))
    assert "a real fault" in capsys.readouterr().err
