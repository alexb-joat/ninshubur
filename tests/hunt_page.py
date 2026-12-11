# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Small raw-socket helpers for the page bug hunt (``test_web_hunt_*.py``)."""

from __future__ import annotations

import socket
import struct
import time

import pytest

from ninshubur import web
from ninshubur.home import ensure_home
from tests.conftest import NOW, write_config, write_profiles
from tests.test_web import Page


def raw(port: int, payload: bytes, *, read: bool = True, linger_reset: bool = False, timeout: float = 5) -> bytes:
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    try:
        s.sendall(payload)
        if linger_reset:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            return b""
        if not read:
            return b""
        s.shutdown(socket.SHUT_WR)
        out = b""
        while chunk := s.recv(65536):
            out += chunk
        return out
    finally:
        s.close()


def status(raw: bytes) -> int:
    return int(raw.split(b" ", 2)[1])


def post(port: int, token: str, body: bytes, *, length: str | None = None, path: str = "/api/stop", extra: str = "", ctype: str = "application/json") -> bytes:
    ln = str(len(body)) if length is None else length
    head = (
        f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
        f"{web.TOKEN_HEADER}: {token}\r\nContent-Type: {ctype}\r\nContent-Length: {ln}\r\n{extra}\r\n"
    )
    return raw(port, head.encode("latin-1") + body)


def quiet(capsys) -> str:
    time.sleep(0.2)
    return capsys.readouterr().err


@pytest.fixture
def hdata(tmp_path):
    """A small data folder (config and profiles, no run): enough for every route to answer."""
    h = tmp_path / "data"
    ensure_home(h)
    write_config(h)
    write_profiles(h)
    return h


@pytest.fixture
def hpage(hdata):
    p = Page(hdata)
    yield p
    p.close()


__all__ = ["NOW", "Page", "hdata", "hpage", "post", "quiet", "raw", "status"]
