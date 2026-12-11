# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Bug hunt on the page: crawled text on its way to the screen (``clean``, ``_one_line``, ``live``), and the page against ``status --json``."""

from __future__ import annotations

import asyncio
import json
import os
import random
import socket

import pytest

from ninshubur import live
from ninshubur.__main__ import main
from ninshubur.webstate import clean
from ninshubur.webwrites import _one_line
from tests import hunt_page

hdata, hpage = hunt_page.hdata, hunt_page.hpage  # fixtures
needs_unix_sockets = pytest.mark.skipif(not live.supported(), reason="the live socket needs Unix sockets")

ODD = "\x80\x85\x9b  ‮⁦​﻿\ud800\U0010ffff\x1b\x00\x7f\t\n\r"


def _fuzz(seed: int, n: int = 200) -> list[str]:
    rnd = random.Random(seed)
    pool = list(ODD) + list("abc <>&\"'{}[]\\/é日本") + ["\U0001f600", "<script>", "</", "&amp;", "a@b.co", "+1 555 010 9999"]
    return ["".join(rnd.choice(pool) for _ in range(rnd.randint(0, 40))) for _ in range(n)]


# --- 8. one plain line ------------------------------------------------------------------------------
@pytest.mark.parametrize("text", _fuzz(1))
def test_hunt_clean_never_raises_and_leaves_no_control_or_line_break(text):
    out = clean(text, 80)
    assert len(out) <= 80
    for ch in out:
        assert ch >= " " and ch != "\x7f" and not "\x80" <= ch <= "\x9f" and ch not in "  ", repr(ch)


@pytest.mark.parametrize("ch", ["\x85", "\x9b", " ", " ", "\x80"])
def test_hunt_a_reason_with_a_unicode_line_break_or_c1_control_is_not_one_plain_line(ch):
    text, why = _one_line(f"stopped{ch}for now", 100, "the reason")
    assert why, f"{ch!r} got through as part of one plain line"


# --- 9. the hub never breaks a fetch ----------------------------------------------------------------
@pytest.mark.parametrize("seed", range(6))
def test_hunt_page_events_survive_any_bytes_and_stay_one_ascii_line(seed):
    rnd = random.Random(seed)
    hub = live.Hub()
    got: list[dict] = []
    hub.subscribe(got.append)
    bodies = [os.urandom(rnd.randint(0, 3000)) for _ in range(20)]
    bodies += [b"<div>" * 50000, b"<a href='" + b"x" * 100000 + b"'>", b"{" * 5000, b"\xff\xfe<p>\x00</p>", b""]
    for b in bodies:
        hub.page(source="s", url="https://example.test/p?a=1", body=b, content_type=rnd.choice([None, "text/html", "application/json", ""]))
    assert len(got) == len(bodies)
    for ev in got:
        line = live.encode(ev)
        assert line.endswith(b"\n") and line.count(b"\n") == 1 and line.isascii()
        assert not any(c in line for c in (b"<", b">", b"&"))
        json.loads(line)


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "not a url",
        "http://[::1",
        "http://a:99999/x",
        "http://a:0/x",
        "http://user:pw@host/p?k=v&k=w#f",
        "https://h/" + "é" * 3000,
        "ftp://h/\x00",
        "http://[::1]:80/p?x=1",
        "//h/p",
    ],
)
def test_hunt_clean_url_never_raises_and_drops_secrets(url):
    out = live.clean_url(url)
    assert out is None or len(out) <= 2048
    if out:
        assert "pw" not in out and "=v" not in out and "#" not in out


def test_hunt_an_event_with_odd_values_is_still_one_line():
    line = live.encode({"step": "x", "reason": ODD, "n": float("nan"), "o": object(), "b": b"\xff", "s": {1, 2}})
    assert line.count(b"\n") == 1 and line.isascii()


# --- 10. the daemon's socket -------------------------------------------------------------------------
@needs_unix_sockets
def test_hunt_viewers_past_the_cap_leave_no_subscription_and_the_socket_goes_when_it_closes(tmp_path):
    async def go():
        hub = live.Hub()
        sock = live.LiveSocket(tmp_path, hub=hub, max_viewers=2)
        assert await sock.start()
        conns = []
        for _ in range(6):
            conns.append(await asyncio.open_unix_connection(str(sock.path)))
        await asyncio.sleep(0.2)
        assert len(sock.writers) <= 2
        for _r, w in conns:
            w.transport.abort()
        await asyncio.sleep(0.3)
        assert hub.viewers == 0 and not sock.writers
        await sock.close()
        assert not sock.path.exists()

    asyncio.run(go())


@needs_unix_sockets
def test_hunt_a_viewer_that_reads_nothing_is_cut_off_and_the_hub_goes_on(tmp_path):
    async def go():
        hub = live.Hub()
        sock = live.LiveSocket(tmp_path, hub=hub, max_buffer=50_000)
        assert await sock.start()
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(str(sock.path))
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2048)
        await asyncio.sleep(0.1)
        for _ in range(3000):
            hub.emit("page", source="s", reason="x" * 2000)
            if hub.viewers == 0:
                break
            if _ % 50 == 0:
                await asyncio.sleep(0)
        await asyncio.sleep(0.2)
        assert hub.viewers == 0 and sock.dropped == 1
        hub.emit("done")  # a hub with nobody left still answers
        s.close()
        await sock.close()

    asyncio.run(go())


# --- 12. the page and `status --json` ------------------------------------------------------------------
def test_hunt_the_page_state_and_status_json_are_one_state(hdata, hpage, monkeypatch, capsys):
    monkeypatch.setenv("NINSHUBUR_HOME", str(hdata))
    assert main(["status", "--json"]) == 0  # the first command makes the database, as the daemon would
    cli = json.loads(capsys.readouterr().out)
    status_code, _, body = hpage.get("/api/state")
    assert status_code == 200
    page = json.loads(body)

    def shape(x):
        if isinstance(x, dict):
            return {k: shape(v) for k, v in x.items()}
        if isinstance(x, list):
            return [shape(x[0])] if x else []
        return type(x).__name__

    assert shape(page) == shape(cli)
