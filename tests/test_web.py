# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur serve``: the contract with whoever frames the page, and what guards it. Real HTTP over 127.0.0.1 to a test server."""
from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import socket
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from ninshubur import __version__, web
from ninshubur.__main__ import main
from ninshubur.config import ConfigError
from ninshubur.home import ensure_home
from tests.conftest import NOW, SAMPLES, write_config, write_profiles
from tests.test_webstate import snapshot

STATIC = Path(web.__file__).parent / "static"


@pytest.fixture(scope="module")
def populated(tmp_path_factory):
    """A data folder after one replayed run, made once and copied for each test."""
    h = tmp_path_factory.mktemp("populated") / "home"
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("NINSHUBUR_HOME", str(h))
        mp.setattr("ninshubur.__main__.time.time", lambda: NOW)
        ensure_home(h)
        write_config(h)
        write_profiles(h)
        assert main(["run", "--replay", str(SAMPLES)]) == 0
    return h


@pytest.fixture
def data(tmp_path, populated):
    h = tmp_path / "data"
    shutil.copytree(populated, h)
    return h


class Page:
    """A running ``Site`` and a tiny client for it."""

    def __init__(self, home: Path, ancestors=web.DEFAULT_FRAME_ANCESTORS):
        self.site = web.Site(home, 0, ancestors, now=lambda: NOW)
        self.port = self.site.port
        # serve_forever looks every half second whether it was asked to stop, and close() waits for that look; here every 10 ms
        self.thread = threading.Thread(target=self.site.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()

    def call(self, method: str, path: str, *, host: str | None = None, headers: dict | None = None, body: bytes | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.putrequest(method, path, skip_host=True)
            conn.putheader("Host", host if host is not None else f"127.0.0.1:{self.port}")
            for k, v in (headers or {}).items():
                conn.putheader(k, v)
            if body is not None:
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body)
            r = conn.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            conn.close()

    def get(self, path: str, **kw):
        return self.call("GET", path, **kw)

    def post(self, path: str, payload=None, *, origin="auto", token="auto", ctype="application/json", host=None,  # noqa: S107
             raw: bytes | None = None):
        headers = {"Content-Type": ctype}
        if origin == "auto":
            origin = f"http://127.0.0.1:{self.port}"
        if origin is not None:
            headers["Origin"] = origin
        if token == "auto":
            token = self.site.token
        if token is not None:
            headers[web.TOKEN_HEADER] = token
        body = raw if raw is not None else json.dumps(payload or {}).encode()
        return self.call("POST", path, headers=headers, body=body, host=host)

    def close(self) -> None:
        self.site.shutdown()
        self.site.server_close()


@pytest.fixture
def page(data):
    p = Page(data)
    yield p
    p.close()


# --- the contract ------------------------------------------------------------------------------
def test_healthz_says_who_and_which_version(page):
    status, headers, body = page.get("/healthz")
    assert status == 200 and headers["content-type"].startswith("application/json")
    got = json.loads(body)
    assert {k: got[k] for k in ("ok", "name", "version")} == {"ok": True, "name": "ninshubur", "version": __version__}


def test_healthz_keeps_the_old_keys_and_adds_state_since_and_why(page):
    """The contract shared with Lunete: a reader that knows only ``ok``, ``name`` and ``version`` keeps working."""
    got = json.loads(page.get("/healthz")[2])
    assert set(got) == {"ok", "name", "version", "state", "since", "why"}
    assert got["ok"] is True and got["state"] == "ok" and got["since"] is None and got["why"] == []
    old_reader_ok = json.loads(page.get("/healthz")[2]).get("ok")  # what a client that ignores new keys does
    assert old_reader_ok is True


def test_healthz_says_stopped_with_the_reason_and_still_answers_ok(page, data):
    from ninshubur import control
    control.stop(data, "a URL https://example.org/private?q=1 and page text", by="alex", now=NOW - 90)
    got = json.loads(page.get("/healthz")[2])
    assert got["ok"] is True and got["state"] == "stopped" and got["since"] == round(NOW - 90)
    (row,) = got["why"]
    assert set(row) == {"code", "text", "since"} and row["code"] == "stop_file" and row["since"] == round(NOW - 90)
    assert "example.org" not in json.dumps(got) and "page text" not in json.dumps(got)


def test_healthz_degraded_lists_at_most_five_rows(page, data):
    lock = data / "crawl.lock"
    lock.write_text("pid 1\n")
    os.utime(lock, (NOW - 7200, NOW - 7200))
    got = json.loads(page.get("/healthz")[2])
    assert got["ok"] is True and got["state"] == "degraded" and got["since"] == round(NOW - 7200)
    assert [r["code"] for r in got["why"]] == ["lock_expired"] and len(got["why"]) <= 5


def test_healthz_still_answers_ok_when_the_health_check_itself_fails(page, monkeypatch):
    def broken(home, now):
        raise RuntimeError("boom")
    monkeypatch.setattr("ninshubur.health.read", broken)
    got = json.loads(page.get("/healthz")[2])
    assert got["ok"] is True and got["state"] == "degraded" and got["why"][0]["code"] == "health_unreadable"


def test_the_page_is_served_with_a_content_security_policy_with_no_inline_anything(page):
    status, headers, body = page.get("/")
    assert status == 200 and headers["content-type"].startswith("text/html")
    policy = headers["content-security-policy"]
    assert "default-src 'self'" in policy
    assert "unsafe-inline" not in policy and "unsafe-eval" not in policy
    assert "frame-ancestors 'self' http://127.0.0.1:8788 http://localhost:8788" in policy
    assert headers["x-content-type-options"] == "nosniff" and headers["cache-control"] == "no-store"
    text = body.decode()
    assert not re.search(r"<script(?![^>]*\bsrc=)", text), "no inline script"
    assert not re.search(r"\son[a-z]+\s*=", text) and "style=" not in text and "javascript:" not in text
    for path in ("/static/app.js", "/static/writes.js", "/static/app.css", "/api/state", "/healthz"):
        assert page.get(path)[1]["content-security-policy"] == policy, path


def test_the_frame_origins_come_from_the_config_and_only_clean_origins_get_in(data):
    p = Page(data, ("https://lunete.example:9443",))
    try:
        assert "frame-ancestors 'self' https://lunete.example:9443" in p.get("/")[1]["content-security-policy"]
    finally:
        p.close()
    good, problems = web.parse_frame_ancestors("http://127.0.0.1:8788 http://localhost:8788/ https://a.example")
    assert good == ("http://127.0.0.1:8788", "http://localhost:8788", "https://a.example") and problems == []
    for bad in ("*", "http://a.example;script-src", "javascript:alert(1)", "http://a.example/path", "http://[::1]:8788", "http://u:p@a.example",
                "ftp://a.example", "'self'"):
        good, problems = web.parse_frame_ancestors([bad, "http://ok.example"])
        assert good == ("http://ok.example",) and len(problems) == 1, bad
    assert web.parse_frame_ancestors(None) == (web.DEFAULT_FRAME_ANCESTORS, [])
    assert web.parse_frame_ancestors(7)[0] == web.DEFAULT_FRAME_ANCESTORS
    assert "frame-ancestors 'self'" in web.csp(())


def test_a_parent_in_the_frame_list_gets_the_crumb_and_any_other_gets_none(page):
    def meta(query: str) -> str:
        return re.search(r'<meta name="ninshubur-parent" content="([^"]*)"', page.get("/" + query)[2].decode()).group(1)

    assert meta("?parent=http://127.0.0.1:8788/") == "http://127.0.0.1:8788/"
    assert meta("?parent=http://localhost:8788/nodes%23x") == "http://localhost:8788/nodes"
    for bad in ("http://127.0.0.1:8789/", "https://evil.example/", "javascript:alert(1)", "http://user:pw@127.0.0.1:8788/", "//127.0.0.1:8788/", "",
                "data:text/html,x"):
        assert meta("?parent=" + bad) == "", bad
    assert meta("") == ""
    quoted = page.get('/?parent=http://127.0.0.1:8788/%22%3E%3Cscript%3E')[2].decode()
    assert "<script>" not in quoted


def test_theme_in_the_query_overrides_the_system_and_nothing_else_does(page):
    def theme(query: str) -> str:
        return re.search(r'<html lang="en" data-theme="([^"]*)"', page.get("/" + query)[2].decode()).group(1)

    assert theme("?theme=dark") == "dark" and theme("?theme=light") == "light"
    assert theme("") == "" and theme("?theme=%22onload%3Dx") == "" and theme("?theme=blue") == ""


def test_static_files_are_served_with_their_types_and_nothing_else_is(page):
    assert page.get("/static/app.js")[1]["content-type"].startswith("text/javascript")
    assert page.get("/static/app.css")[1]["content-type"].startswith("text/css")
    assert page.get("/favicon.svg")[1]["content-type"] == "image/svg+xml"
    for path in ("/static/../config.yaml", "/static/index.html", "/ninshubur.db", "/api/nothing", "/static/"):
        assert page.get(path)[0] == 404, path



def test_a_registered_get_route_answers_behind_the_host_check_and_others_still_get_404(page, monkeypatch):
    calls = []

    def hello(site, request):
        calls.append(request.headers.get("Host"))
        return 200, {"hello": urlsplit(request.path).query, "token": request.has_token()}

    def stream(site, request):
        if request.begin_stream("application/x-ndjson"):
            request.wfile.write(b'{"n": 1}\n{"n": 2}\n')

    def broken(site, request):
        raise RuntimeError("a message that may quote a page")

    def unreadable(site, request):
        raise ConfigError("config.yaml: bad key")

    for path, fn in (("/api/hello", hello), ("/api/stream", stream), ("/api/broken", broken), ("/api/unreadable", unreadable),
                     ("/healthz", broken)):
        monkeypatch.setitem(web.GET_ROUTES, path, fn)
    status, headers, body = page.get("/api/hello?x=1")
    assert status == 200 and json.loads(body) == {"hello": "x=1", "token": False}
    assert headers["content-security-policy"] == page.site.policy_header and "access-control-allow-origin" not in headers
    assert json.loads(page.get("/api/hello", headers={web.TOKEN_HEADER: page.site.token})[2])["token"] is True
    status, headers, body = page.get("/api/stream")
    assert status == 200 and headers["content-type"] == "application/x-ndjson" and body.splitlines() == [b'{"n": 1}', b'{"n": 2}']
    assert headers["x-content-type-options"] == "nosniff" and "content-length" not in headers
    status, _, body = page.get("/api/broken")
    assert status == 500 and json.loads(body) == {"error": "the request failed", "detail": "RuntimeError"}
    assert page.get("/api/unreadable")[0] == 503
    assert page.get("/healthz")[0] == 200, "a registered route never replaces a fixed path"
    calls.clear()
    assert page.get("/api/hello", host="evil.example")[0] == 421 and calls == [], "the Host check runs before any route"
    assert page.get("/api/not-registered")[0] == 404
    assert page.post("/api/hello", {})[0] == 404, "a GET route is not a write route"


# --- who may talk to it ------------------------------------------------------------------------
def test_a_request_for_another_host_name_gets_nothing(page):
    for host in ("evil.example", f"evil.example:{page.port}", "127.0.0.1", f"127.0.0.2:{page.port}", f"localhost.evil.example:{page.port}", "",
                 f"[::1]:{page.port}"):
        for path in ("/", "/api/state", "/healthz", "/static/app.js"):
            status, _, body = page.get(path, host=host)
            assert status == 421, (host, path)
            assert b"ninshubur" not in body.lower() or b"this page answers only" in body
    assert page.get("/healthz", host=f"localhost:{page.port}")[0] == 200
    assert page.post("/api/x", host="evil.example")[0] == 421


def test_no_answer_carries_a_cors_header_and_a_preflight_is_refused(page):
    for path in ("/", "/api/state", "/healthz", "/static/app.js", "/nothing"):
        headers = page.get(path, headers={"Origin": "https://evil.example"})[1]
        assert not [k for k in headers if k.startswith("access-control-")], path
    status, headers, _ = page.call("OPTIONS", "/api/state", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert status == 405 and not [k for k in headers if k.startswith("access-control-")]
    for method in ("PUT", "DELETE", "PATCH"):
        assert page.call(method, "/api/state")[0] == 405, method


def test_a_post_needs_the_pages_own_origin_and_this_starts_token_and_json(page):
    ok = page.post("/api/nothing")
    assert ok[0] == 404, "every check passed, so it reaches the (absent) route"
    assert page.post("/api/nothing", origin=None)[0] == 403
    assert page.post("/api/nothing", origin="https://evil.example")[0] == 403
    assert page.post("/api/nothing", origin="http://127.0.0.1:8788")[0] == 403, "even Lunete's own origin cannot write: the page writes for itself"
    assert page.post("/api/nothing", origin=f"http://127.0.0.1:{page.port + 1}")[0] == 403
    assert page.post("/api/nothing", token=None)[0] == 403
    assert page.post("/api/nothing", token="wrong")[0] == 403
    assert page.post("/api/nothing", token=page.site.token + "x")[0] == 403
    assert page.post("/api/nothing", ctype="text/plain")[0] == 415
    assert page.post("/api/nothing", ctype="application/x-www-form-urlencoded", raw=b"a=b")[0] == 415
    assert page.post("/api/nothing", raw=b"{not json")[0] == 400
    assert page.post("/api/nothing", raw=b"x" * (web.MAX_POST + 1))[0] == 413
    assert page.post("/api/nothing", raw=b"[1]")[0] == 404, "a body that is not an object reaches no route"


def test_the_token_is_new_at_each_start_and_only_the_page_itself_carries_it(data):
    a, b = Page(data), Page(data)
    try:
        assert a.site.token != b.site.token and len(a.site.token) >= 32
        html = a.get("/")[2].decode()
        assert f'<meta name="ninshubur-token" content="{a.site.token}">' in html
        for path in ("/api/state", "/static/app.js", "/healthz"):
            assert a.site.token not in a.get(path)[2].decode(), path
        assert a.post("/api/nothing", token=b.site.token)[0] == 403
    finally:
        a.close()
        b.close()


# --- what it says ------------------------------------------------------------------------------
def test_the_state_the_page_gets_is_the_builder_state(page, data):
    from ninshubur.config import load_config
    from ninshubur.db import connect_readonly
    from ninshubur.policy import Policy
    from ninshubur.webstate import build_state
    status, headers, body = page.get("/api/state")
    assert status == 200 and headers["content-type"].startswith("application/json")
    policy = Policy.load(data)
    conn = connect_readonly(data)
    try:
        want = build_state(data, policy, load_config(data, policy=policy, quiet_overlay=True), conn, NOW, tz="Europe/Lisbon")
    finally:
        conn.close()
    got = json.loads(body)
    assert got == json.loads(json.dumps(want))
    assert got["name"] == "ninshubur" and got["version"] == __version__ and got["sources"]


def test_serving_changes_nothing_in_the_data_folder_and_makes_none(page, data, tmp_path):
    before = snapshot(data)
    for path in ("/", "/api/state", "/healthz", "/static/app.js", "/static/app.css"):
        assert page.get(path)[0] == 200
    assert snapshot(data) == before
    missing = tmp_path / "nowhere"
    p = Page(missing)
    try:
        status, _, body = p.get("/api/state")
        assert status == 200 and json.loads(body)["sources"] is None and json.loads(body)["gaps"]
        assert p.get("/")[0] == 200
    finally:
        p.close()
    assert not missing.exists(), "serving over a folder that is not there does not make it"


def test_a_crawled_script_string_arrives_as_data_and_never_as_a_tag(page, data):
    evil = "<script>alert(1)</script><img src=x onerror=alert(2)> write to a@b.example or see https://x.example/p?token=abc"
    conn = sqlite3.connect(data / "ninshubur.db")
    conn.execute("UPDATE sources SET health='quarantined', health_reason=?, enabled=0 WHERE name='hn'", (evil,))
    conn.commit()
    conn.close()
    status, headers, body = page.get("/api/state")
    assert status == 200 and headers["content-type"].startswith("application/json") and headers["x-content-type-options"] == "nosniff"
    raw = body.decode()
    assert "<script" not in raw and "<img" not in raw and "<" not in raw and ">" not in raw, "markup characters leave only as JSON escapes"
    reason = next(s["reason"] for s in json.loads(raw)["sources"] if s["name"] == "hn")
    assert "a@b.example" not in reason and "?token=abc" not in reason, "the contact and the query string are taken out before they leave"
    assert "alert(1)" in reason, "what is left is text"


def test_the_pages_script_never_builds_markup_from_a_string():
    for name in ("app.js", "writes.js", "screen.js"):
        js = (STATIC / name).read_text(encoding="utf-8")
        code = re.sub(r"/\*.*?\*/|(?<!:)//[^\n]*", "", js, flags=re.S)  # comments may name what is banned
        code = code.replace("k === 'style' || k === 'innerHTML' || k === 'outerHTML'", "")  # the one helper line that refuses them
        _assert_no_markup_building(code, name)
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "<script src=" in html and not re.search(r"<script(?![^>]*\bsrc=)", html)


def _assert_no_markup_building(code: str, name: str) -> None:
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "setAttribute('style'", 'setAttribute("style"',
                "srcdoc", "createContextualFragment", "DOMParser", "location.href =", "location =", "window.open"):
        assert bad not in code, (name, bad)


def test_the_state_has_no_url_with_a_query_no_email_and_no_person(page):
    raw = page.get("/api/state")[2].decode()
    assert not re.search(r"https?://[^\"\s]*\?", raw)
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", raw)
    state = json.loads(raw)
    assert isinstance(state["totals"]["forgotten"]["person"], int), "people appear only as counts"


def test_a_broken_config_is_said_plainly_and_the_page_still_loads(page, data):
    (data / "config.yaml").write_text("sources: [this is: not valid")
    status, _, body = page.get("/api/state")
    assert status == 503 and "config" in json.loads(body)["error"]
    assert page.get("/")[0] == 200 and page.get("/healthz")[0] == 200


# --- the command -------------------------------------------------------------------------------
def test_serve_settings_read_the_two_config_keys_and_say_what_is_wrong(data):
    assert web.serve_settings(data) == (None, web.DEFAULT_FRAME_ANCESTORS, [])
    from ninshubur.config import load_config
    from ninshubur.policy import Policy
    cfg = load_config(data, policy=Policy.load(data), quiet_overlay=True)
    cfg.data["serve"] = {"port": 8801, "frame_ancestors": ["https://lunete.example:9443"]}
    assert web._serve_keys(cfg) == (8801, ("https://lunete.example:9443",), [])
    cfg.data["serve"] = {"port": 80, "frame_ancestors": "http://a.example;x"}
    port, anc, problems = web._serve_keys(cfg)
    assert port is None and anc == () and len(problems) == 2
    (data / "config.yaml").write_text("sources: [this is: not valid")
    port, anc, problems = web.serve_settings(data)
    assert port is None and anc == web.DEFAULT_FRAME_ANCESTORS and "could not be read" in problems[0]


def test_serve_refuses_a_port_that_is_taken_or_out_of_range_and_says_how_to_pick_another(data, monkeypatch, capsys):
    monkeypatch.setenv("NINSHUBUR_HOME", str(data))
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    try:
        assert main(["serve", "--port", str(busy.getsockname()[1])]) == 2
        err = capsys.readouterr().err
        assert "cannot listen on 127.0.0.1" in err and "--port" in err and "serve.port" in err
    finally:
        busy.close()
    assert main(["serve", "--port", "80"]) == 2 and "1024 to 65535" in capsys.readouterr().err


def test_serve_binds_loopback_only(data):
    p = Page(data)
    try:
        assert p.site.server_address[0] == "127.0.0.1"
    finally:
        p.close()


# --- the writes: a preview writes nothing; a confirm does what the command line does ------------
from ninshubur import control  # noqa: E402
from ninshubur.explorer import linux_only  # noqa: E402
from ninshubur.logs import read_jsonl  # noqa: E402

needs_linux = pytest.mark.skipif(linux_only() is not None, reason="the explorer is Linux only")
KEY = "base_value_usd.cfp_submit"


def act(page: Page, path: str, payload: dict | None = None, **kw) -> tuple[int, dict]:
    status, _, body = page.post(path, payload or {}, **kw)
    return status, json.loads(body)


def state(page: Page) -> dict:
    return json.loads(page.get("/api/state")[2])


def events(home: Path, log: str = "logs/policy.jsonl") -> list[str]:
    return [e.get("event") for e in read_jsonl(home / log)]


@pytest.fixture
def env(data, monkeypatch, capsys):
    monkeypatch.setenv("NINSHUBUR_HOME", str(data))
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)

    def cli(*args: str, home: Path | None = None) -> tuple[int, str]:
        if home is not None:
            monkeypatch.setenv("NINSHUBUR_HOME", str(home))
        try:
            code = main(list(args))
        finally:
            monkeypatch.setenv("NINSHUBUR_HOME", str(data))
        return code, capsys.readouterr().out

    return cli


def test_a_write_by_get_does_nothing_and_every_write_route_is_a_post_with_the_checks(page, data):
    for path in ("/api/stop", "/api/resume", "/api/source", "/api/breaker", "/api/settings", "/api/settings/undo"):
        assert page.get(path)[0] == 404, path
        assert page.post(path, {"confirm": True}, token=None)[0] == 403, path
        assert page.post(path, {"confirm": True}, origin="https://evil.example")[0] == 403, path
        assert page.post(path, {"confirm": True}, host="evil.example")[0] == 421, path
    assert not (data / "STOP").exists() and not (data / "settings.yaml").exists()


def test_stop_all_fetching_previews_first_then_stops_every_entry_point_and_resume_undoes_it(page, data, env):
    before = snapshot(data)
    status, out = act(page, "/api/stop", {"reason": "going to lunch"})
    assert status == 200 and out["written"] is False and "STOP file" in " ".join(out["lines"]) and "going to lunch" in " ".join(out["lines"])
    assert snapshot(data) == before, "a preview writes nothing"
    status, out = act(page, "/api/stop", {"reason": "going to lunch", "confirm": True})
    assert status == 200 and out["written"] is True
    note = control.read_stop(data)
    assert note["reason"] == "going to lunch" and note["by"] == "the web page" and note["at"] == NOW
    assert "fetching_stopped" in events(data)
    s = state(page)
    assert s["stop"]["active"] and s["stop"]["reason"] == "going to lunch" and s["crawler"]["state"] == "stopped"
    assert env("run", "--replay", str(SAMPLES))[0] == 2, "the command line refuses while the page's STOP file exists"
    assert env("lookup", "PyCon")[0] == 2
    # stopping again keeps the first note
    status, out = act(page, "/api/stop", {"reason": "other", "confirm": True})
    assert status == 200 and out["written"] is False and out["nothing"] and control.read_stop(data)["reason"] == "going to lunch"
    status, out = act(page, "/api/resume", {})
    assert out["written"] is False and "going to lunch" in " ".join(out["lines"]) and control.read_stop(data) is not None
    status, out = act(page, "/api/resume", {"confirm": True})
    assert status == 200 and out["written"] is True and control.read_stop(data) is None
    assert "fetching_resumed" in events(data) and not state(page)["stop"]["active"]
    assert env("run", "--replay", str(SAMPLES))[0] == 0, "fetching goes on after the resume"
    assert act(page, "/api/resume", {"confirm": True})[1]["nothing"] is True


def test_stop_refuses_a_reason_that_is_not_one_plain_line(page, data):
    for bad in ("two\nlines", "x" * 301, 5, ["a"], "bell\x07"):
        status, out = act(page, "/api/stop", {"reason": bad, "confirm": True})
        assert status == 422 and out["written"] is False and "error" in out, bad
    assert control.read_stop(data) is None
    status, out = act(page, "/api/stop", {"confirm": True})
    assert status == 200 and control.read_stop(data)["reason"] == "stopped from the page"


def test_pausing_a_source_from_the_page_is_what_sources_disable_does(page, data, env, tmp_path, populated):
    other = tmp_path / "other"
    shutil.copytree(populated, other)
    before = snapshot(data)
    status, out = act(page, "/api/source", {"name": "hn", "action": "pause"})
    assert status == 200 and out["written"] is False and "config.yaml" in " ".join(out["lines"])
    assert snapshot(data) == before
    status, out = act(page, "/api/source", {"name": "hn", "action": "pause", "confirm": True})
    assert status == 200 and out["written"] is True
    assert env("sources", "disable", "hn", home=other)[0] == 0
    assert (data / "config.yaml").read_text() == (other / "config.yaml").read_text()
    rows = []
    for h in (data, other):
        conn = sqlite3.connect(h / "ninshubur.db")
        rows.append(conn.execute("SELECT enabled, health FROM sources WHERE name='hn'").fetchone())
        conn.close()
    assert rows[0] == rows[1] and rows[0][0] == 0
    assert events(data)[-1] == "paused" and events(data) == events(other)
    hn = next(x for x in state(page)["sources"] if x["name"] == "hn")
    assert hn["enabled"] is False and not hn["fetchable"]
    assert act(page, "/api/source", {"name": "hn", "action": "pause"})[1]["nothing"] is True
    status, out = act(page, "/api/source", {"name": "hn", "action": "resume", "confirm": True})
    assert status == 200 and out["written"] is True and next(x for x in state(page)["sources"] if x["name"] == "hn")["enabled"] is True
    assert "enabled" in events(data)


def test_resuming_a_quarantined_source_says_the_quarantine_stays_until_review_clear(page, data):
    conn = sqlite3.connect(data / "ninshubur.db")
    conn.execute("UPDATE sources SET health='quarantined', health_reason='4 taint events', enabled=0 WHERE name='hn'")
    conn.commit()
    conn.close()
    status, out = act(page, "/api/source", {"name": "hn", "action": "resume"})
    assert status == 200 and "sources review hn --clear" in " ".join(out["lines"]) and out["written"] is False
    act(page, "/api/source", {"name": "hn", "action": "resume", "confirm": True})
    hn = next(x for x in state(page)["sources"] if x["name"] == "hn")
    assert hn["enabled"] is True and hn["health"] == "quarantined" and not hn["fetchable"], "resuming does not lift a quarantine"


def test_a_source_write_refuses_what_it_cannot_do(page, data):
    assert act(page, "/api/source", {"name": "nope", "action": "pause", "confirm": True})[0] == 404
    assert act(page, "/api/source", {"name": "hn", "action": "delete", "confirm": True})[0] == 422
    assert act(page, "/api/source", {"name": 5, "action": "pause"})[0] == 422
    assert act(page, "/api/source", {"name": "../x", "action": "pause", "confirm": True})[0] == 404


@needs_linux
def test_closing_the_breaker_is_what_explore_resume_does(page, data):
    from ninshubur.explorer import killswitch
    assert act(page, "/api/breaker", {})[1]["nothing"] is True
    killswitch.stop(data, "tripwire: 3 attempts to reach denied addresses in 24 h (a.example)", by="tripwire", now=NOW)
    assert state(page)["explorer"]["state"] == "breaker_open"
    status, out = act(page, "/api/breaker", {})
    assert status == 200 and out["written"] is False and "tripwire" in " ".join(out["lines"]) and killswitch.read_stop(data) is not None
    status, out = act(page, "/api/breaker", {"confirm": True})
    assert status == 200 and out["written"] is True and killswitch.read_stop(data) is None
    assert "resumed" in events(data, "explorer/logs/explorer.jsonl") and state(page)["explorer"]["state"] == "on"


@needs_linux
def test_an_open_breaker_shows_the_attempts_that_tripped_it_with_no_query_and_no_email(page, data):
    from ninshubur.explorer.frontier import Limits
    from ninshubur.explorer.tripwire import check, log_path
    p = log_path(data)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        for i, site in enumerate(("a.example", "b.example", "c.example")):
            f.write(json.dumps({"event": "ssrf_attempt", "via": "connect", "site": site, "at": NOW - 30 + i,
                                "url": f"https://{site}/x/someone@mail.example?key=s3cret"}) + "\n")
    assert check(data, Limits(), now=NOW)
    raw = page.get("/api/state")[2].decode()
    assert "s3cret" not in raw and not re.search(r"https?://[^\"\s]*\?", raw) and not re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", raw)
    tripped = json.loads(raw)["explorer"]["tripwire"]["tripped"]
    assert [(a["site"], a["via"], a["url"]) for a in tripped["attempts"]] == [
        (s, "connect", f"{s}/x/[email]?…") for s in ("a.example", "b.example", "c.example")]
    js = (Path(__file__).parents[1] / "ninshubur" / "static" / "app.js").read_text()
    assert "function trippedBy(" in js and "tw.tripped" in js


def test_a_settings_preview_writes_nothing_and_an_apply_is_what_settings_apply_does(page, data, env, tmp_path, populated):
    other = tmp_path / "other"
    shutil.copytree(populated, other)
    before = snapshot(data)
    status, out = act(page, "/api/settings", {"changes": {KEY: "900"}})
    assert status == 200 and out["written"] is False and out["changes"][0]["new"] == 900 and out["changes"][0]["old"] == 800
    assert "Nothing is written yet." in out["lines"]
    assert snapshot(data) == before and not (data / "settings.yaml").exists()
    status, out = act(page, "/api/settings", {"changes": {KEY: "900"}, "note": "more weight", "confirm": True})
    assert status == 200 and out["written"] is True and out["id"] == 1
    assert env("settings", "apply", f"{KEY}=900", "--note", "more weight", "--yes", home=other)[0] == 0
    assert (data / "settings.yaml").read_text() == (other / "settings.yaml").read_text()
    mine, theirs = read_jsonl(data / "logs/settings.jsonl"), read_jsonl(other / "logs/settings.jsonl")
    assert mine == theirs and mine[0]["event"] == "apply" and mine[0]["note"] == "more weight" and mine[0]["keys"][0]["overlay_before"] is None
    s = state(page)
    row = next(x for x in s["settings"]["learnable"] if x["key"] == KEY)
    assert row["value"] == 900 and row["source"] == "overlay" and s["settings"]["undo_id"] == 1


def test_a_settings_write_refuses_guardrails_bad_values_and_stale_previews(page, data, env):
    guard = state(page)["settings"]["guardrails"][0]["key"]
    for changes in ({guard: "1"}, {KEY: "-5"}, {KEY: "abc"}, {KEY: "999999999"}, {"no.such.key": "1"}, {KEY: "1", "budgets.daily_human_minutes": "x"}):
        status, out = act(page, "/api/settings", {"changes": changes, "confirm": True})
        assert status == 422 and out["written"] is False and out["refusals"], changes
    too_many = {"changes": {str(i): "1" for i in range(web_max() + 1)}}
    for bad in ({}, {"changes": {}}, {"changes": {KEY: True}}, {"changes": {KEY: [1]}}, {"changes": [KEY]}, too_many):
        assert act(page, "/api/settings", {**bad, "confirm": True})[0] == 422, bad
    assert act(page, "/api/settings", {"changes": {KEY: "900"}, "note": "a\nb", "confirm": True})[0] == 422
    assert act(page, "/api/settings", {"changes": {KEY: "900"}, "note": "x" * 201, "confirm": True})[0] == 422
    assert not (data / "settings.yaml").exists() and not (data / "logs/settings.jsonl").exists()
    # a preview that went stale: the value changed (here by the command line) between the preview and the apply
    _, pre = act(page, "/api/settings", {"changes": {KEY: "900"}})
    assert env("settings", "apply", f"{KEY}=777", "--yes")[0] == 0
    status, out = act(page, "/api/settings", {"changes": {KEY: "900"}, "expect": {KEY: pre["changes"][0]["old"]}, "confirm": True})
    assert status == 409 and out["stale"] == [KEY] and out["written"] is False
    assert next(x for x in state(page)["settings"]["learnable"] if x["key"] == KEY)["value"] == 777
    status, out = act(page, "/api/settings", {"changes": {KEY: "777"}, "confirm": True})
    assert status == 200 and out["nothing"] is True


def web_max() -> int:
    from ninshubur import webwrites
    return webwrites.MAX_CHANGES


def test_undo_previews_the_rows_it_puts_back_then_does_what_settings_undo_does(page, data, env, tmp_path, populated):
    other = tmp_path / "other"
    shutil.copytree(populated, other)
    assert act(page, "/api/settings/undo", {})[0] == 409, "nothing to undo yet"
    act(page, "/api/settings", {"changes": {KEY: "900"}, "confirm": True})
    env("settings", "apply", f"{KEY}=900", "--yes", home=other)
    before = snapshot(data)
    status, out = act(page, "/api/settings/undo", {})
    assert status == 200 and out["written"] is False and out["id"] == 1 and "would be 800" in " ".join(out["lines"])
    assert snapshot(data) == before
    status, out = act(page, "/api/settings/undo", {"id": 1, "confirm": True})
    assert status == 200 and out["written"] is True and out["id"] == 2
    assert env("settings", "undo", home=other)[0] == 0
    assert read_jsonl(data / "logs/settings.jsonl") == read_jsonl(other / "logs/settings.jsonl")
    assert not (data / "settings.yaml").exists() and not (other / "settings.yaml").exists()
    s = state(page)
    assert next(x for x in s["settings"]["learnable"] if x["key"] == KEY)["source"] == "default" and s["settings"]["undo_id"] is None
    status, out = act(page, "/api/settings/undo", {"id": 1, "confirm": True})
    assert status == 409 and "already undone" in out["error"]
    assert act(page, "/api/settings/undo", {"id": "1"})[0] == 422 and act(page, "/api/settings/undo", {"id": 99})[0] == 409


def test_a_second_settings_writer_at_the_same_moment_is_told_to_wait(page, data):
    (data / "settings.lock").write_text("pid 1\n")
    status, out = act(page, "/api/settings", {"changes": {KEY: "900"}, "confirm": True})
    assert status == 409 and "another settings command is running" in out["error"] and not (data / "settings.yaml").exists()
    assert f"it holds {data / 'settings.lock'}" in out["error"]
    (data / "settings.lock").unlink()
    assert act(page, "/api/settings", {"changes": {KEY: "900"}, "confirm": True})[0] == 200


def test_the_settings_a_page_writes_are_the_only_files_it_touches(page, data):
    before = set(snapshot(data))
    act(page, "/api/settings", {"changes": {KEY: "900"}, "confirm": True})
    act(page, "/api/stop", {"reason": "x", "confirm": True})
    act(page, "/api/resume", {"confirm": True})
    new = set(snapshot(data)) - before
    assert new == {"settings.yaml", "logs/settings.jsonl"}, new


def test_s5_draws_each_proposal_as_text_with_a_preview_button_that_feeds_the_existing_preview():
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    writes = (STATIC / "writes.js").read_text(encoding="utf-8")
    assert "'Your decisions suggest'" in app and "function suggestion(x)" in app and "function learning(d)" in app
    assert "h('span', { class: 'sugwhy' }, p.why)" in app          # the why line goes in as a text node, never as markup
    assert "window.NinshuburWrites.proposeButton(x)" in app
    # the button is a real <button> (keyboard reachable), it puts the value in the same edits the typed boxes use and asks the
    # same preview; a second press takes it back out and the button says which state it is in
    fn = writes[writes.index("function proposeButton(x)"):writes.index("function syncOne(b)")]
    assert "h('button', { class: 'btn sm', type: 'button'" in fn and "edit(x.key, on ? fmt(x.value) : value, fmt(x.value))" in fn
    assert "function edit(key, v, cur)" in writes and "edit(x.key, v, cur);" in writes
    assert "schedule();" in fn and "'aria-pressed'" in fn
    assert "/api/settings" not in fn                               # it never writes by itself: only the bar's Apply does
    assert "'aria-live': 'polite'" in writes


def test_the_page_never_sets_a_browser_user_agent(page, data):
    status, out = act(page, "/api/settings", {"changes": {"user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}, "confirm": True})
    assert status == 422 and "a guardrail key" in out["error"] and "must start with `Ninshubur/`" in out["error"]
    assert not (data / "settings.yaml").exists()


def test_an_enabled_source_that_is_not_admitted_keeps_its_pause_button():
    # Not admitted means not fetchable, but the source is still switched on, and pausing it is the way to say "keep it off".
    writes = (STATIC / "writes.js").read_text(encoding="utf-8")
    assert "if ((r.fetchable || r.admitted === false) && !r.hand_off_only) return [act('pause', 'Pause…')];" in writes


def test_a_long_line_under_an_end_stop_is_moved_back_inside_the_map():
    # "7 ok · 0 paused · 1 not admitted" under S1 (x=90 of 1200) lost its first character at the map's left edge.
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "svg.querySelectorAll('text.s').forEach(keepInside)" in app
    assert "if (!b.width) return;" in app  # a map drawn while hidden measures 0 wide: leave it where it is


@pytest.mark.parametrize("method", ["POST", "PUT"])
def test_a_refused_write_still_takes_the_body_so_that_the_answer_arrives(page, method):
    """A connection closed on an unread body is reset, and Windows then drops the answer: the reader saw a network error."""
    with socket.create_connection(("127.0.0.1", page.port), timeout=10) as s:
        s.sendall(f"{method} /api/stop HTTP/1.1\r\nHost: 127.0.0.1:{page.port}\r\nContent-Length: 4\r\n\r\n".encode())
        got = b""
        while b"\r\n\r\n" not in got:
            got += s.recv(65536)
        time.sleep(0.2)
        s.sendall(b"{}")
        time.sleep(0.1)
        s.sendall(b"  ")  # a reset connection refuses this one
        while more := s.recv(65536):
            got += more
    assert b" 403 " in got.splitlines()[0] or b" 405 " in got.splitlines()[0]


# --- a file the page cannot read is never written over -------------------------------------------------------------------
@pytest.mark.parametrize("damage", [b"# Andr\xe9\n", b"a: [1, 2\n", b"- a\n"], ids=["cp1252", "broken YAML", "a list"])
@pytest.mark.parametrize("name", ["config.yaml", "settings.yaml", "profiles.yaml", "boards.yaml"])
def test_no_write_of_the_page_replaces_a_file_it_cannot_read(page, data, name, damage):
    (data / name).write_bytes(damage)
    for path, body in (("/api/source", {"name": "hn", "action": "pause"}),
                       ("/api/settings", {"changes": {"base_value_usd.cfp_submit": 900}}), ("/api/settings/undo", {})):
        status, _, raw = page.post(path, {**body, "confirm": True})
        assert status < 600 and b"Traceback" not in raw
        assert (data / name).read_bytes() == damage, (path, raw[:300])
        assert status != 200 or (path, name) not in {("/api/source", "config.yaml"), ("/api/settings", "settings.yaml")}


def test_the_page_starts_without_asking_for_this_computers_name(tmp_path, monkeypatch):
    """Python's web server looks the name up before it listens, which can take half a minute on macOS."""
    def getfqdn(*_):
        raise AssertionError("asked for the name")
    monkeypatch.setattr(socket, "getfqdn", getfqdn)
    site = web.Site(tmp_path, 0)
    assert site.port and site.server_name == "127.0.0.1"
    site.server_close()
