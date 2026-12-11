# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Hostile pages on the Crawler screen: whatever a page holds reaches the viewer as JSON-escaped data, is never fetched or
run, and is cut at the cap. The screen's renderer is held to textContent by the static check at the end."""
from __future__ import annotations

import asyncio
import json
import re
import socket
from pathlib import Path

import pytest
from conftest import SAMPLES, _Clock, grep_home, make_transport, public_resolver, trust, write_config

from ninshubur import live
from ninshubur.__main__ import main
from ninshubur.config import load_config
from ninshubur.look import look, open_db
from ninshubur.policy import Policy

STATIC = Path(live.__file__).parent / "static"
BIDI = "‮⁦⁩‏"
CONTROLS = "\x00\x07\x1b[31m\x08\x7f"
EVIL = "https://evil.example/track.png"
HOSTILE_HTML = (
    "<html><head><title>Jobs</title><script>fetch('" + EVIL + "');document.cookie</script>"
    "<style>body{background:url(" + EVIL + ")}</style></head><body>"
    "<h1>Open roles " + BIDI + "gnp.exe</h1>"
    "<p>Read <a href=\"javascript:alert(1)\">this</a> and <img src=\"x\" onerror=\"alert(2)\"> that.</p>"
    "<p>Escaped &lt;script&gt;alert(3)&lt;/script&gt; text and " + CONTROLS + " controls.</p>"
    "<a href=\"" + EVIL + "\">tracker</a>"
    "<iframe src=\"" + EVIL + "\"></iframe></body></html>"
)
HOSTILE_TEXT = ("<script>alert(1)</script> <img src=x onerror=alert(2)> javascript:alert(3) " + EVIL + " " + BIDI + CONTROLS)
GREENHOUSE = {"acme-jobs": {"adapter": "greenhouse", "params": {"boards": ["acme"]}, "trust": trust(0, "greenhouse_jobs.v1")}}
JOBS = "/v1/boards/acme/jobs"


def raw_is_inert(line: bytes) -> None:
    """One event line as it goes over the wire: plain ASCII, no markup characters, no controls, no bidi, one line."""
    assert line.endswith(b"\n") and line.count(b"\n") == 1
    assert all(32 <= b < 127 for b in line[:-1]), "only printable ASCII on the wire"
    for ch in (b"<", b">", b"&"):
        assert ch not in line, ch


def page_of(body: bytes, ct: str) -> tuple[dict, bytes]:
    got: list[dict] = []
    sid = live.HUB.subscribe(got.append)
    try:
        live.HUB.page(source="s", url="https://jobs.example/list?x=1", body=body, content_type=ct)
    finally:
        live.HUB.unsubscribe(sid)
    (ev,) = got
    return ev, live.encode(ev)


def test_live_hostile_html_reaches_the_viewer_as_text_without_its_active_parts():
    ev, line = page_of(HOSTILE_HTML.encode(), "text/html")
    raw_is_inert(line)
    assert json.loads(line) == ev
    text = ev["text"]
    assert ev["kind"] == "html-text" and ev["truncated"] is False
    assert "document.cookie" not in text and "background:url" not in text, "script and style bodies never enter the tree"
    assert "onerror" not in text and "alert(2)" not in text, "attributes other than a link's target are not shown"
    assert "iframe" not in text
    assert "[link: javascript:alert(1)]" in text, "a link's target is shown as plain text"
    assert "<script>alert(3)</script>" in text, "escaped markup in the page is text, decoded once, never markup"
    assert BIDI in text, "bidi controls are carried as data (the escaping keeps them off the wire)"
    assert ev["url"] == "https://jobs.example/list?x=", "query values never leave in an event"


def test_live_hostile_a_10_mb_body_is_cut_at_the_cap_and_marked():
    big = (HOSTILE_HTML[:-14] + "<p>" + "x" * 100 + "</p>" * 1 + "<p>" + "y" * (10 * 1024 * 1024) + "</p></body></html>").encode()
    assert len(big) > 10 * 1024 * 1024
    ev, line = page_of(big, "text/html")
    raw_is_inert(line)
    assert ev["truncated"] is True and len(ev["text"].encode()) <= live.PAGE_CAP and ev["bytes"] == len(big)
    body = json.dumps({"jobs": [{"title": "z" * (10 * 1024 * 1024)}]}).encode()
    ev, line = page_of(body, "application/json")
    raw_is_inert(line)
    assert ev["kind"] == "json" and ev["truncated"] is True and len(ev["text"].encode()) <= live.PAGE_CAP
    assert len(line) < 7 * live.PAGE_CAP, "an escaped line stays bounded too"


@pytest.mark.skipif(not live.supported(), reason="the live socket needs Unix sockets")
def test_live_hostile_page_over_the_real_socket_is_inert_and_capped(tmp_path):
    big = (HOSTILE_HTML + "<p>" + "y" * (10 * 1024 * 1024) + "</p>").encode()

    async def run() -> bytes:
        sock = live.LiveSocket(tmp_path, hello=lambda: {"step": "hello"})
        assert await sock.start()
        reader, writer = await asyncio.open_unix_connection(str(live.socket_path(tmp_path)))
        try:
            await reader.readline()  # hello
            for _ in range(200):
                if live.HUB.wants_page:
                    break
                await asyncio.sleep(0.01)
            live.HUB.page(source="s", url="https://jobs.example/", body=big, content_type="text/html")
            return await asyncio.wait_for(reader.readline(), 10)
        finally:
            writer.close()
            await sock.close()

    line = asyncio.run(run())
    raw_is_inert(line)
    ev = json.loads(line)
    assert ev["step"] == "page" and ev["truncated"] is True and len(ev["text"].encode()) <= live.PAGE_CAP


def hostile_jobs() -> bytes:
    body = json.loads((SAMPLES / "greenhouse" / "jobs.json").read_text(encoding="utf-8"))
    body["jobs"][0]["title"] = "Engineer " + HOSTILE_TEXT
    body["jobs"][0]["absolute_url"] = "javascript:alert(4)"
    body["meta"] = {"note": HOSTILE_TEXT, "image": EVIL}
    return json.dumps(body).encode()


def test_live_hostile_a_look_carries_the_page_as_data_and_fetches_no_url_from_it(home):
    write_config(home, GREENHOUSE)
    policy = Policy.load(home)
    cfg = load_config(home, policy=policy)
    conn = open_db(home)
    transport = make_transport({("boards-api.greenhouse.io", "/robots.txt"): {"status": 404, "body": ""},
                                ("boards-api.greenhouse.io", JOBS): {"body": hostile_jobs()}})
    got: list[dict] = []
    sid = live.HUB.subscribe(got.append)
    clock = _Clock()
    try:
        code = asyncio.run(look(home, policy, cfg, conn, "acme-jobs", now=clock.now, transport=transport,
                                resolve=public_resolver, sleep=clock.sleep))
    finally:
        live.HUB.unsubscribe(sid)
        conn.close()
    assert code == 0, got[-1]
    assert [c[1] for c in transport.seen.calls] == ["/robots.txt", JOBS], "no URL found in the page was ever asked for"
    assert "evil.example" not in " ".join(transport.seen.addresses)
    page = next(e for e in got if e["step"] == "page")
    assert HOSTILE_TEXT.replace("\x00", "") in json.loads(page["text"])["meta"]["note"].replace("\x00", "")
    for ev in got:
        raw_is_inert(live.encode(ev))
    assert grep_home(home, "onerror=alert(2)") == []


def test_live_hostile_look_stream_on_stdout_is_inert(home, tmp_path, capsys):
    write_config(home, GREENHOUSE)
    root = tmp_path / "replay" / "greenhouse"
    root.mkdir(parents=True)
    (root / "jobs.json").write_bytes(hostile_jobs())
    assert main(["look", "acme-jobs", "--stream", "--replay", str(root.parent)]) == 0
    out = capsys.readouterr().out.encode()
    lines = out.splitlines(keepends=True)
    assert len(lines) > 5
    for line in lines:
        raw_is_inert(line)
    assert any(json.loads(x)["step"] == "page" for x in lines)


def test_live_hostile_a_10_mb_page_from_a_look_is_refused_by_the_size_cap_and_never_shown(home):
    write_config(home, GREENHOUSE)
    policy = Policy.load(home)
    cfg = load_config(home, policy=policy)
    conn = open_db(home)
    big = json.dumps({"jobs": [{"id": 1, "title": "z" * (10 * 1024 * 1024)}]}).encode()
    transport = make_transport({("boards-api.greenhouse.io", "/robots.txt"): {"status": 404, "body": ""},
                                ("boards-api.greenhouse.io", JOBS): {"body": big}})
    got: list[dict] = []
    sid = live.HUB.subscribe(got.append)
    clock = _Clock()
    try:
        code = asyncio.run(look(home, policy, cfg, conn, "acme-jobs", now=clock.now, transport=transport,
                                resolve=public_resolver, sleep=clock.sleep))
    finally:
        live.HUB.unsubscribe(sid)
        conn.close()
    assert code == 1
    assert "page" not in [e["step"] for e in got], "a body over the fetch cap is never shown"
    assert got[-1]["step"] == "done" and got[-1]["verdict"] == "failed"


# --- the renderer: crawled text goes in as text, never as markup -----------------------------------
SINKS = re.compile(r"\.(innerHTML|outerHTML)\s*[+]?=|insertAdjacentHTML|document\.write|\beval\s*\(|new\s+Function\s*\(|"
                   r"\.setAttribute\(\s*['\"](href|src|on\w+)['\"]|\.(href|src)\s*=|createContextualFragment|DOMParser")


#: Lines that set a URL from something other than crawled text, each checked by hand. The breadcrumb's target is the
#: framing parent, which the server accepts only from the configured frame ancestors and the page checks is http(s).
VETTED = {("app.js", "$('crumb-parent').setAttribute('href', PARENT);")}


def test_live_hostile_the_pages_scripts_have_no_markup_or_url_sinks():
    scripts = sorted(STATIC.glob("*.js"))
    assert scripts
    for js in scripts:
        hits = [(js.name, line.strip()) for line in js.read_text(encoding="utf-8").splitlines()
                if not line.lstrip().startswith(("//", "*", "/*")) and SINKS.search(line)]
        assert [h for h in hits if h not in VETTED] == [], hits


@pytest.mark.skipif(not live.supported(), reason="the live socket needs Unix sockets")
def test_live_hostile_the_live_stream_route_relays_lines_without_reading_them(tmp_path):
    """A line that is not one whole JSON object (a fragment, a raw page) is not relayed from the daemon's socket."""
    from ninshubur import webscreen

    class Req:
        def __init__(self):
            self.out = []
            self.wfile = self
            self.connection, self.browser = socket.socketpair()  # the page's end stays open: it is still reading

        def write(self, b):
            self.out.append(b)

        def flush(self):
            pass

    path = tmp_path / "s.sock"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    srv.listen(1)
    import threading

    def serve():
        c, _ = srv.accept()
        c.sendall(b'{"step":"hello"}\n<script>alert(1)</script>\n{"step":"idle"}\n{"step":"x"')
        c.close()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    req = Req()
    webscreen._relay_socket(req, path)
    t.join(5)
    srv.close()
    req.connection.close()
    req.browser.close()
    assert b"".join(req.out) == b'{"step":"hello"}\n{"step":"idle"}\n'
