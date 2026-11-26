"""``ninshubur serve``: the contract with whoever frames the page, and what guards it. Real HTTP over 127.0.0.1 to a test server."""
from __future__ import annotations

import http.client
import json
import re
import shutil
import socket
import sqlite3
import threading
from pathlib import Path

import pytest

from ninshubur import __version__, web
from ninshubur.__main__ import main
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
        self.thread = threading.Thread(target=self.site.serve_forever, daemon=True)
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
    assert json.loads(body) == {"ok": True, "name": "ninshubur", "version": __version__}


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
    for path in ("/static/app.js", "/static/app.css", "/api/state", "/healthz"):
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
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/|(?<!:)//[^\n]*", "", js, flags=re.S)  # comments may name what is banned
    code = code.replace("k === 'style' || k === 'innerHTML' || k === 'outerHTML'", "")  # the one helper line that refuses them
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "setAttribute('style'", 'setAttribute("style"',
                "srcdoc", "createContextualFragment", "DOMParser", "location.href =", "location =", "window.open"):
        assert bad not in code, bad
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "<script src=" in html and not re.search(r"<script(?![^>]*\bsrc=)", html)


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
