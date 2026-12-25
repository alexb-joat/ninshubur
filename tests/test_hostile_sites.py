# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What holds against a website that answers badly on purpose (docs/guardrails.md)."""
from __future__ import annotations

import time
from dataclasses import replace

import httpx
import pytest

from ninshubur import detectors
from ninshubur.export import _cell
from ninshubur.fetch import FetchPlan
from ninshubur.parse.htmltree import parse_html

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


# Redirect addresses no URL reader can take apart, or that the HTTP client cannot build a request from.
BAD_LOCATIONS = ["https://[bad/x", "//[", "https://[::1/x", "http://[", "https://a]b/x", "https://exa\u2100mple.example/",
                 "https://%s/x" % ("a" * 300), "https://api.example:99999999/x", "https://\x85/x", "mailto:x@example.org"]


@pytest.mark.parametrize("location", BAD_LOCATIONS)
def test_a_malformed_redirect_fails_that_page_only(home, policy, location):
    raw = location.encode("utf-8")
    routes = {(HOST, "/robots.txt"): ALLOW,
              (HOST, "/bad"): lambda r: httpx.Response(302, headers=[(b"Location", raw)]),
              (HOST, "/good"): {"body": [{"a": 1}]}}
    f, conn, seen, clock = make(home, policy, routes)
    bad = _fetch(f, f"https://{HOST}/bad", key="bad")
    assert bad.status != 200 and (bad.error or bad.findings)
    assert _fetch(f, f"https://{HOST}/good", key="good").status == 200


@pytest.mark.parametrize("location", BAD_LOCATIONS)
def test_a_malformed_robots_redirect_leaves_the_site_unreachable_and_others_readable(home, policy, location):
    raw = location.encode("utf-8")
    other = "other.example"
    routes = {(HOST, "/robots.txt"): lambda r: httpx.Response(302, headers=[(b"Location", raw)]),
              (HOST, "/x"): {"body": [{"a": 1}]}, (other, "/robots.txt"): ALLOW, (other, "/x"): {"body": [{"a": 1}]}}
    f, conn, seen, clock = make(home, policy, routes)
    spec = replace(SPEC, hosts=frozenset({HOST, other}))
    bad = _fetch(f, f"https://{HOST}/x", spec, key="bad")
    assert bad.status != 200 and (HOST, "/x", "GET", False) not in seen.calls
    assert _fetch(f, f"https://{other}/x", spec, key="good").status == 200


@pytest.mark.parametrize("header", [b"ETag", b"Last-Modified"])
@pytest.mark.parametrize("value", [b'"v\xc3\xa9"', b'"' + b"a" * 60_000 + b'"', b'"a\x7fb"'])
def test_a_validator_that_cannot_be_sent_back_is_neither_stored_nor_sent(home, policy, header, value):
    sent: list[httpx.Headers] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers)
        return httpx.Response(200, content=b"[]", headers=[(b"Content-Type", b"application/json"), (header, value)])

    f, conn, seen, clock = make(home, policy, {(HOST, "/robots.txt"): ALLOW, (HOST, "/x"): answer})
    assert _fetch(f, f"https://{HOST}/x").status == 200
    assert tuple(conn.execute("SELECT etag, last_modified FROM fetch_state WHERE key='k'").fetchone()) == (None, None)
    assert _fetch(f, f"https://{HOST}/x").status == 200
    # a row written by an earlier version
    conn.execute("UPDATE fetch_state SET etag=?, last_modified=? WHERE key='k'", ("v\u00e9", "a" * 60_000))
    assert _fetch(f, f"https://{HOST}/x").status == 200
    assert all("if-none-match" not in h and "if-modified-since" not in h for h in sent)


@pytest.mark.parametrize("sign", ["\uff1d", "\uff0b", "\uff0d", "\uff20"])
@pytest.mark.parametrize("lead", ["", "  ", "\u3000"])
def test_a_full_width_formula_sign_is_written_as_text(sign, lead):
    value = f"{lead}{sign}SUM(A1)"
    assert _cell(value) == "'" + value


@pytest.mark.parametrize("head", ["powershell", "pwsh", "powershell.exe", "cmd /c", "start-process"])
def test_the_shell_command_check_reads_a_long_run_of_blanks_quickly(head):
    text = head + " " * 40_000
    start = time.perf_counter()
    detectors._SHELL.search(text)
    assert time.perf_counter() - start < 1.0


@pytest.mark.parametrize("piece", ["x<br>", "x<!---->", "x</i>"])
def test_very_many_pieces_of_text_are_parsed_quickly(piece):
    page = piece * (400_000 // len(piece))
    start = time.perf_counter()
    doc = parse_html(page)
    assert time.perf_counter() - start < 4.0
    assert len(doc.text()) > 0


def test_nested_links_over_many_empty_elements_are_listed_quickly():
    doc = parse_html("<a href=/a>" * 190 + "<b></b>" * 60_000 + "<i>tail</i>")
    start = time.perf_counter()
    links = doc.links()
    assert time.perf_counter() - start < 1.5
    assert len(links) == 190 and {(href, text) for href, text, _ in links} == {("/a", "tail")}
