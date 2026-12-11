# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Bug hunt on the page: every write route, given fields of the wrong type or size, answers with a 4xx and never a 5xx.

Bodies carry no ``confirm: true``, so a route may preview or refuse but not start a look or a model call. The data folder is a
temporary one."""
from __future__ import annotations

import json
import random
import zlib

import pytest

from ninshubur import results, tryit, web, webscreen, webwrites  # noqa: F401 - importing them fills POST_ROUTES
from tests import hunt_page
from tests.hunt_page import post, quiet, status

hdata, hpage = hunt_page.hdata, hunt_page.hpage  # fixtures

KEYS = ["name", "action", "reason", "source", "id", "order", "specs", "changes", "set", "text", "profile", "decision", "company", "expect",
        "url", "site", "sites", "fields", "ids", "preview", "note", "ticket", "value", "key", "note_id", "when", "limit", "window"]
VALUES = [None, True, False, 0, -1, 2**70, 1.5, float("1e308"), "", " ", "x", "x" * 5000, "a\nb", "\u2028", "\x00", "日本", "../../etc/passwd",
          [], [None], ["x"] * 100, {}, {"a": 1}, {"a": {"b": {"c": []}}}, [[[[]]]], "https://example.test/?a=1", "acme-jobs", "hn"]
ROUTES = sorted(web.POST_ROUTES)


def _bodies(seed: int, n: int) -> list[dict]:
    rnd = random.Random(seed)
    out = [{}]
    for _ in range(n):
        out.append({rnd.choice(KEYS): rnd.choice(VALUES) for _ in range(rnd.randint(1, 5))})
    return out


@pytest.mark.parametrize("path", ROUTES)
def test_hunt_a_write_route_given_wrong_types_never_answers_5xx(hpage, capsys, path):
    bad = []
    for body in _bodies(zlib.crc32(path.encode()) % 1000, 25):
        raw = post(hpage.port, hpage.site.token, json.dumps(body).encode(), path=path)
        st = status(raw)
        if st >= 500:
            bad.append((st, json.dumps(body)[:160], raw.split(b"\r\n\r\n", 1)[1][:120]))
    assert not bad, bad[:3]
    assert "Traceback" not in quiet(capsys)


QUERIES = ["", "?", "?profile=", "?profile=%00", "?window=-1", "?window=99999999999999999999", "?window=%E2%82%82", "?id=" + "a" * 5000,
           "?id=../../x", "?since=nan", "?since=inf", "?since=-1e999", "?since=%E2%82%82", "?a=1&a=2&a=3", "?profile=%ff", "?ticket=%00",
           "?theme=" + "z" * 3000, "?parent=http://[", "?parent=%E6%97%A5%E6%9C%AC"]
GETS = ["/", "/api/state", "/api/score", "/api/orders", "/api/order", "/api/order/results", "/api/results", "/api/qualify", "/api/live",
        "/api/tryit/stream"]


@pytest.mark.parametrize("path", GETS)
def test_hunt_a_read_route_given_odd_queries_never_answers_5xx(hpage, capsys, path):
    bad = []
    for q in QUERIES:
        st, _, body = hpage.get(path + q, headers={web.TOKEN_HEADER: hpage.site.token})
        if st >= 500:
            bad.append((q[:40], st, body[:100]))
    assert not bad, bad[:3]
    assert "Traceback" not in quiet(capsys)
