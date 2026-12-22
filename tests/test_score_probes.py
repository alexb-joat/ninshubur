# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The score counts the explorer's soft-404 probes on their own line, not as requests and not as lost pages (7 Dec).

A probe is a request for ``/ninshubur-probe-<16 hex>`` that the explorer makes once per site (``explorer/gate.py``). A 404 on
it is the answer the explorer hoped for; counting it as a lost page put ``http_404`` fourth in the loss ranking.
"""
from __future__ import annotations

import json
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path

from ninshubur import heartbeat, score
from ninshubur.__main__ import main
from ninshubur.explorer import frontier, store

NOW = datetime(2026, 12, 7, 18, 0, tzinfo=UTC).timestamp()
T0 = datetime(2026, 12, 7, 8, 0, tzinfo=UTC).timestamp()
PROBE_PATH = "/ninshubur-probe-"   # what explorer/gate.py builds; test_the_marker_is_the_one_the_gate_builds holds score.py to it


def _probe(host: str) -> str:
    return f"https://{host}{PROBE_PATH}{secrets.token_hex(8)}"


def _put(home, rows):
    """rows: (url, status, error) for the explorer's own ``fetches`` table, one minute apart."""
    conn = store.connect(home)
    with conn:
        for stmt in frontier.SCHEMA:
            conn.execute(stmt)
        for i, (url, status, error) in enumerate(rows):
            conn.execute("INSERT INTO fetches(ts, source, url, status, bytes, duration_ms, error) VALUES (?,?,?,?,?,?,?)",
                         (T0 + i * 60, "explorer", url, status, 1000, 100, error))
    conn.close()


def _day(home):
    rows = [(_probe("a.example"), 404, None), (_probe("b.example"), 404, None), (_probe("c.example"), 404, None),
            (_probe("d.example"), 200, None), (_probe("e.example"), 429, None),
            ("https://a.example/jobs/1", 200, None), ("https://a.example/jobs/2", 404, None), ("https://a.example/jobs/3", 200, None)]
    _put(home, rows)


def test_probes_are_not_requests_and_not_lost_pages(tmp_path):
    _day(tmp_path)
    s = score.summary(tmp_path, NOW, 1)
    assert s["requests"]["explorer"]["n"] == 3          # the three page requests; the five probes are not requests
    assert s["requests"]["explorer"]["k"] == 1          # the page that answered 404
    assert {x["cause"]: x["k"] for x in s["losses"]} == {"http_404": 1}
    assert s["bytes"] == 3000
    assert s["probes"] == {"n": 5, "not_found": 3, "answered": 1, "other": {"http_429": 1}}
    assert s["rows"][-1]["probes"] == s["probes"]       # the daily row carries them too
    rep = score.losses(tmp_path, NOW, 1, s)
    assert [(e["cause"], e["cost"]) for e in rep["causes"]] == [("http_404", 1)]
    assert rep["probes"] == s["probes"]


def test_a_probe_answered_404_with_a_page_too_large_to_read_is_a_404(tmp_path):
    """The explorer judges a probe by its status alone (`note_soft404`): 32 of 92 live probes on 22 Dec were 404s with a page
    over the probe's 64 kB, and the score listed them as `body_too_large` among the causes."""
    _put(tmp_path, [(_probe("a.example"), 404, "body_too_large"), (_probe("b.example"), 404, None),
                    (_probe("c.example"), None, "body_too_large"), (_probe("d.example"), 200, "body_too_large")])
    p = score.summary(tmp_path, NOW, 1)["probes"]
    assert (p["n"], p["not_found"]) == (4, 2)
    assert p["answered"] == 1                            # a 200 stops the site, however large its page
    assert p["other"] == {"body_too_large": 1}


def test_the_text_and_the_json_give_the_probes_their_own_line(tmp_path, capsys, monkeypatch):
    _day(tmp_path)
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path))
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    assert main(["score", "--days", "1", "--losses"]) == 0
    text = capsys.readouterr().out
    assert "probes" in text and "5 soft-404 probes" in text and "3 answered 404" in text and "1 answered 2xx or 3xx" in text
    assert "http_429 1" in text
    assert "cost no pages" in text
    assert main(["score", "--days", "1", "--losses", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["probes"]["n"] == 5


def test_a_run_that_made_only_a_probe_is_still_a_run_lost_before_any_request(tmp_path):
    for at, why in ((T0 - 3600, ""), (T0, "tripwire")):
        heartbeat.beat(tmp_path, "explorer", now=at, due=True, worked=not why, why=why, period_s=3600)
    _put(tmp_path, [(_probe("a.example"), 404, None)])   # the 08:00 run asked one probe, then the tripwire stopped it
    s = score.summary(tmp_path, T0 + 600, 1)
    assert s["requests"]["explorer"]["n"] == 0
    assert s["cycles_lost_before_a_request"] == {"tripwire": 1}   # the probe is no page request, so the run read nothing


def test_the_marker_is_the_one_the_gate_builds():
    gate = (Path(score.__file__).parent / "explorer" / "gate.py").read_text(encoding="utf-8")
    m = re.search(r'url = f"https://\{host\}(/[^{"]*)\{', gate)
    assert m, "the probe URL is no longer built the way score.py expects: read explorer/gate.py and update score.PROBE_PATH"
    assert m.group(1) == PROBE_PATH == score.PROBE_PATH
