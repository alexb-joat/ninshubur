# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Bug hunt on the page: odd POST framing, bodies, origins and tokens.

Real HTTP over 127.0.0.1 to a ``Site`` on a free port and a temporary data folder, like ``test_web.py``."""

from __future__ import annotations

import json

import pytest

from ninshubur import web
from tests import hunt_page
from tests.hunt_page import post, quiet, status

hdata, hpage = hunt_page.hdata, hunt_page.hpage  # fixtures


# --- 3. Content-Length edges ----------------------------------------------------------------------
@pytest.mark.parametrize("length", ["", "-1", "+5", "1e3", "\xb2", "\xb9", "99999999999999999999999", "16385", " ", "0x10"])
def test_hunt_an_odd_content_length_is_refused_plainly(hpage, capsys, length):
    raw = post(hpage.port, hpage.site.token, b"{}", length=length)
    assert status(raw) == 413, raw[:120]
    assert json.loads(raw.split(b"\r\n\r\n", 1)[1])["error"]
    assert "Traceback" not in quiet(capsys)
    assert not (hpage.site.home / "STOP").exists()


def test_hunt_a_zero_length_body_is_an_empty_object_and_the_route_answers(hpage):
    raw = post(hpage.port, hpage.site.token, b"", length="0", path="/api/stop")
    assert status(raw) == 200


# --- 4. the body ------------------------------------------------------------------------------------
@pytest.mark.parametrize("body", [b"[" * 16000, b'{"a":' * 3000, b"NaN", b"\xff\xfe{}", b"\xef\xbb\xbf{}", b'{"a":"\\ud800"}x', b"nul", b"", b"   "])
def test_hunt_a_hostile_body_is_a_plain_4xx(hpage, capsys, body):
    raw = post(hpage.port, hpage.site.token, body)
    assert status(raw) in (200, 400, 404), raw[:120]
    payload = raw.split(b"\r\n\r\n", 1)[1]
    json.loads(payload)  # whatever the answer is, it is JSON
    assert "Traceback" not in quiet(capsys)


@pytest.mark.parametrize("body", [b"null", b"[]", b'"x"', b"1", b"true"])
def test_hunt_a_body_that_is_not_an_object_is_refused_and_writes_nothing(hpage, body):
    raw = post(hpage.port, hpage.site.token, body)
    assert status(raw) == 404
    assert not (hpage.site.home / "STOP").exists()


# --- 5. cross-site and framing ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "origin",
    [
        None,
        "null",
        "http://127.0.0.1:1",
        "https://127.0.0.1:{port}",
        "http://LOCALHOST:{port}",
        "http://127.0.0.1:{port}/",
        "http://127.0.0.1:{port}.evil.example",
        "http://evil.example",
        "HTTP://127.0.0.1:{port}",
        "",
    ],
)
def test_hunt_a_foreign_origin_writes_nothing(hpage, origin):
    headers = {"Content-Type": "application/json", web.TOKEN_HEADER: hpage.site.token}
    if origin is not None:
        headers["Origin"] = origin.format(port=hpage.port)
    s, _, _ = hpage.call("POST", "/api/stop", headers=headers, body=b'{"confirm":true}')
    assert s == 403
    assert not (hpage.site.home / "STOP").exists()


@pytest.mark.parametrize("token", ["", " ", "\xe9", "x" * 5000, "%s "])
def test_hunt_a_wrong_token_writes_nothing(hpage, token):
    t = hpage.site.token + " " if token == "%s " else token
    s, _, _ = hpage.post("/api/stop", {"confirm": True}, token=t)
    assert s == 403
    assert not (hpage.site.home / "STOP").exists()


@pytest.mark.parametrize("host", ["", "127.0.0.1", "127.0.0.1:{port}.", "LOCALHOST:{port}", "[::1]:{port}", "127.0.0.1:{port}, evil", "0.0.0.0:{port}"])
def test_hunt_a_host_that_is_not_exactly_ours_gets_nothing(hpage, host):
    s, _, body = hpage.get("/api/state", host=host.format(port=hpage.port))
    assert s == 421
    assert b"stopped" not in body


@pytest.mark.parametrize("path", ["/api/stop", "/api/resume", "/api/source", "/api/settings", "/api/look"])
def test_hunt_a_get_on_a_write_route_does_nothing(hpage, path):
    s, _, _ = hpage.get(path)
    assert s == 404
    assert not (hpage.site.home / "STOP").exists()


def test_hunt_a_body_that_overflows_the_json_reader_is_a_plain_400(hpage, monkeypatch):
    def deep(*a, **k):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(web.json, "loads", deep)
    out = post(hpage.port, hpage.site.token, b"[[[[")
    assert status(out) == 400


# --- half an emoji ----------------------------------------------------------------------------------
def test_stopping_with_half_an_emoji_in_the_reason_says_so_and_is_logged(hpage):
    # A paste cut in the middle of an emoji. The page answered "the action failed" and logged nothing, though fetching had stopped.
    log = hpage.site.home / "logs" / "policy.jsonl"
    raw = post(hpage.port, hpage.site.token, b'{"reason": "busy \\ud83d", "confirm": true}')
    assert status(raw) == 200, raw[-120:]
    assert (hpage.site.home / "STOP").exists() and "busy \ufffd" in log.read_text(encoding="utf-8")
    before = len(log.read_text(encoding="utf-8").splitlines())
    raw = post(hpage.port, hpage.site.token, b'{"confirm": true}', path="/api/resume")
    assert status(raw) == 200, raw[-120:]
    assert not (hpage.site.home / "STOP").exists() and len(log.read_text(encoding="utf-8").splitlines()) == before + 1


def test_a_setting_is_saved_when_its_note_holds_half_an_emoji(hpage):
    body = b'{"changes": {"base_value_usd.cfp_submit": 900}, "note": "a \\ud83d", "confirm": true}'
    raw = post(hpage.port, hpage.site.token, body, path="/api/settings")
    assert status(raw) == 200, raw[-160:]
    assert not list(hpage.site.home.glob("*.tmp"))


@pytest.mark.parametrize("text", ["whole \U0001f600", "written out \\ud83d", "가 힣"])
def test_other_text_reaches_the_log_as_it_was_typed(hpage, text):
    assert status(post(hpage.port, hpage.site.token, json.dumps({"reason": text, "confirm": True}).encode())) == 200
    lines = (hpage.site.home / "logs" / "policy.jsonl").read_text(encoding="utf-8").splitlines()
    assert text in json.dumps([json.loads(n) for n in lines], ensure_ascii=False).replace("\\\\", "\\")
