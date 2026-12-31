# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur look SOURCE``: one fetch now, every step shown, nothing stored but one fetch-log line."""
from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import time

import pytest
from conftest import SAMPLES, _Clock, grep_home, make_transport, public_resolver, trust, write_config

from ninshubur import fetch as fetch_mod
from ninshubur import live
from ninshubur.__main__ import main
from ninshubur.adapters.base import get_adapter
from ninshubur.config import load_config
from ninshubur.db import connect
from ninshubur.fetch import Fetcher, LookLedger
from ninshubur.ingest import Ingestor
from ninshubur.look import LOOK_EVERY_S, look, open_db, preflight
from ninshubur.policy import Policy

GREENHOUSE = {"acme-jobs": {"adapter": "greenhouse", "params": {"boards": ["acme"]}, "trust": trust(0, "greenhouse_jobs.v1")}}
MARKER = "zq-look-marker-5b1e-never-on-disk"
JOBS = "/v1/boards/acme/jobs"


def snapshot(home) -> dict[str, tuple[int, str]]:
    return {p.relative_to(home).as_posix(): (p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in sorted(home.rglob("*")) if p.is_file()}


def marked_replay(tmp_path):
    root = tmp_path / "replay"
    (root / "greenhouse").mkdir(parents=True)
    body = json.loads((SAMPLES / "greenhouse" / "jobs.json").read_text())
    body["meta"] = {"note": MARKER}
    (root / "greenhouse" / "jobs.json").write_text(json.dumps(body))
    return root


def stream_lines(out: str) -> list[dict]:
    return [json.loads(x) for x in out.splitlines() if x.startswith("{")]


@pytest.fixture
def ran(home, capsys):
    """A data folder after one ordinary run: a database with fetch_state, the ledger and the logs."""
    write_config(home, GREENHOUSE)
    assert main(["run", "--force", "--replay", str(SAMPLES)]) == 0
    capsys.readouterr()
    return home


def test_look_changes_nothing_but_one_fetch_log_line(ran, tmp_path, capsys):
    before = snapshot(ran)
    log_before = (ran / "logs" / "fetch.jsonl").read_bytes()
    assert main(["look", "acme-jobs", "--stream", "--replay", str(marked_replay(tmp_path))]) == 0
    events = stream_lines(capsys.readouterr().out)
    after = snapshot(ran)
    changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
    # Besides its fetch-log line, a look books its request start in the shared clock (pace.py) and takes the site's turn
    # (one empty lock file), as every fetch does.
    turns = {k for k in changed if k.startswith("explorer/turns/")}
    assert len(turns) == 1 and changed - turns == {"logs/fetch.jsonl", "explorer/pace.db"}, changed
    with sqlite3.connect(ran / "explorer" / "pace.db") as db:
        assert {h for (h,) in db.execute("SELECT host FROM pace")} == {"boards-api.greenhouse.io"}
    log_after = (ran / "logs" / "fetch.jsonl").read_bytes()
    assert log_after.startswith(log_before)
    added = log_after[len(log_before):].decode().splitlines()
    assert len(added) == 1
    line = json.loads(added[0])
    assert line["look"] is True and line["source"] == "acme-jobs" and line["status"] == 200 and line["conditional"] is False
    steps = [e["step"] for e in events]
    assert steps[:6] == ["robots", "request", "response", "transport_check", "byte_check", "page"]
    assert steps[-2:] == ["suggestion", "done"] and events[-1]["verdict"] == "ok"
    page = next(e for e in events if e["step"] == "page")
    assert MARKER in page["text"]  # the viewer saw the page text ...
    assert grep_home(ran, MARKER) == []  # ... and it is in no file: not the database, not a log
    assert all(e.get("look") for e in events if e["step"] in ("item", "suggestion", "done"))


def test_look_a_second_look_within_ten_minutes_is_refused_as_a_step(ran, capsys):
    assert main(["look", "acme-jobs", "--stream", "--replay", str(SAMPLES)]) == 0
    capsys.readouterr()
    assert main(["look", "acme-jobs", "--stream", "--replay", str(SAMPLES)]) == 2
    events = stream_lines(capsys.readouterr().out)
    assert [e["step"] for e in events] == ["request", "done"]
    assert events[0]["verdict"] == "refused" and events[0]["code"] == "rate_limit"
    assert "one look per source per 10 min" in events[0]["reason"]


def test_look_plain_output_names_each_step(ran, capsys):
    assert main(["look", "acme-jobs", "--replay", str(SAMPLES)]) == 0
    out = capsys.readouterr().out
    for step in ("robots", "request", "response", "transport_check", "byte_check", "parse", "item", "suggestion", "done"):
        assert any(line.startswith(step) for line in out.splitlines()), step
    assert '"jobs"' not in out  # the page text is for the screen, not the terminal


def run_look(home, routes, name="acme-jobs", clock=None):
    """``look`` in this process with a mock transport; returns (exit code, events, requests seen)."""
    clock = clock or _Clock()
    policy = Policy.load(home)
    cfg = load_config(home, policy=policy)
    conn = open_db(home)
    transport = make_transport(routes)
    got: list[dict] = []
    sid = live.HUB.subscribe(got.append)
    try:
        code = asyncio.run(look(home, policy, cfg, conn, name, now=clock.now, transport=transport, resolve=public_resolver,
                                sleep=clock.sleep))
    finally:
        live.HUB.unsubscribe(sid)
        conn.close()
    return code, got, transport.seen


def routes(robots: str | None = None, status_robots: int = 404, **jobs):
    return {("boards-api.greenhouse.io", "/robots.txt"): {"status": status_robots if robots is None else 200,
                                                         "body": robots or "", "headers": {"Content-Type": "text/plain"}},
            ("boards-api.greenhouse.io", JOBS): {"body": (SAMPLES / "greenhouse" / "jobs.json").read_bytes(), **jobs}}


def test_look_robots_refusal_is_shown_as_a_step(home):
    write_config(home, GREENHOUSE)
    code, got, seen = run_look(home, routes(robots="User-agent: *\nDisallow: /v1/\n"))
    assert code == 2
    robots = next(e for e in got if e["step"] == "robots")
    assert robots["verdict"] == "refused" and "disallows /v1/boards/acme/jobs" in robots["reason"]
    assert got[-1]["step"] == "done" and got[-1]["verdict"] == "refused"
    assert [c[1] for c in seen.calls] == ["/robots.txt"]  # the page itself was never asked for
    # the database holds only the source's admission record (a look needs one): the robots answer was not stored
    conn = sqlite3.connect(home / "ninshubur.db")
    assert conn.execute("SELECT COUNT(*) FROM robots").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM fetch_state").fetchone()[0] == 0
    conn.close()
    lines = (home / "logs" / "fetch.jsonl").read_text().splitlines()  # a refused look counts once, like any look
    assert len(lines) == 1 and json.loads(lines[0])["look"] is True and json.loads(lines[0])["error"] == "refused:robots_disallow"


def test_look_quarantined_paused_and_unknown_sources_are_refused(home):
    write_config(home, {**GREENHOUSE, "paused-jobs": {**GREENHOUSE["acme-jobs"], "enabled": False}})
    policy = Policy.load(home)
    cfg = load_config(home, policy=policy)
    conn = connect(home)
    ing = Ingestor(conn, policy, cfg, home)
    ing.ensure_source(cfg.sources["acme-jobs"], get_adapter("greenhouse").spec)
    ing.set_health("acme-jobs", "quarantined", "transport integrity failure")
    conn.close()
    for name, code_ in (("acme-jobs", "quarantined"), ("paused-jobs", "paused"), ("nope", "not_admitted")):
        code, got, seen = run_look(home, routes(), name=name)
        assert code == 2, name
        assert got[0]["step"] == "request" and got[0]["verdict"] == "refused" and got[0]["code"] == code_, got
        assert seen.calls == []  # refused before any request, robots.txt included


def test_look_sends_no_conditional_request(ran):
    conn = connect(ran)
    assert conn.execute("SELECT COUNT(*) FROM fetch_state WHERE etag IS NOT NULL").fetchone()[0] == 0
    conn.execute("UPDATE fetch_state SET etag='\"g1\"'")
    conn.close()
    code, got, seen = run_look(ran, routes(etag='"g1"'))  # the mock answers 304 to If-None-Match "g1"
    assert code == 0
    assert next(e for e in got if e["step"] == "response")["status"] == 200
    assert next(e for e in got if e["step"] == "request")["conditional"] is False


def test_look_counts_in_the_days_byte_budget(ran):
    policy = Policy.load(ran)
    cfg = load_config(ran, policy=policy)
    conn = connect(ran)
    daemon = Fetcher(conn, policy, cfg, ran)  # the daemon's fetcher, already running: it reads the look from the log
    before = daemon.bytes_today()
    assert before > 0
    code, got, _ = run_look(ran, routes(), clock=_Clock(time.time()))
    assert code == 0
    size = next(e for e in got if e["step"] == "response")["bytes"]
    assert daemon.bytes_today() == before + size
    asyncio.run(daemon.aclose())
    conn.close()


def test_look_preflight_says_when_the_next_look_is_allowed(ran):
    t = time.time()
    code, _, _ = run_look(ran, routes(), clock=_Clock(t))
    assert code == 0
    policy = Policy.load(ran)
    cfg = load_config(ran, policy=policy)
    conn = open_db(ran)
    pf = preflight(ran, cfg, conn, "acme-jobs", t + 60)
    assert pf.code == "rate_limit" and pf.host == "boards-api.greenhouse.io" and pf.next_allowed == pytest.approx(int(t) + LOOK_EVERY_S, abs=1)
    assert preflight(ran, cfg, conn, "acme-jobs", t + LOOK_EVERY_S + 1).refusal is None
    conn.close()


def test_look_refuses_while_stopped(ran):
    (ran / "STOP").write_text("stopped by test\n")
    code, got, seen = run_look(ran, routes())
    assert code == 2 and got[0]["code"] == "stopped" and seen.calls == []


def _full_read(path, now: float) -> list[tuple[float, str, int]]:
    """What the ledger held when it read the whole log: every look line in the last KEEP_S."""
    out = []
    for line in path.read_bytes().splitlines():
        rec = json.loads(line)
        at = fetch_mod._log_time(rec.get("ts"))
        if rec.get("look") is True and at is not None and at > now - LookLedger.KEEP_S:
            out.append((at, rec["source"], rec["bytes"]))
    return out


def test_look_ledger_reads_only_the_end_of_a_long_fetch_log(tmp_path, monkeypatch):
    now = time.time()
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t))  # noqa: E731
    log = tmp_path / "fetch.jsonl"
    old = "".join(json.dumps({"ts": iso(now - 30 * 86400 + i), "source": f"old-{i % 7}", "bytes": 900, "look": i % 5 == 0,
                              "url": "https://old.example/" + "x" * 120}, separators=(",", ":")) + "\n" for i in range(40_000))
    recent = "".join(json.dumps({"ts": iso(now - 3 * 86400 + i * 3600), "source": f"src-{i % 3}", "bytes": 100 + i,
                                 "look": i % 2 == 0}, separators=(",", ":")) + "\n" for i in range(72))
    log.write_text(old + recent)
    size = log.stat().st_size
    assert size > 6_000_000
    read = []
    real_open = open

    class Counting:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.f.close()

        def seek(self, n):
            return self.f.seek(n)

        def read(self, n=-1):
            data = self.f.read(n)
            read.append(len(data))
            return data

    monkeypatch.setattr(fetch_mod, "open", lambda *a, **k: Counting(real_open(*a, **k)), raising=False)
    ledger = LookLedger(log)
    assert ledger.bytes_since(now - 86400, now) == sum(b for at, _, b in _full_read(log, now) if at >= now - 86400)
    assert ledger.entries == _full_read(log, now) and len(ledger.entries) > 20
    assert ledger.last("src-0", now) == max(at for at, s_, _ in _full_read(log, now) if s_ == "src-0")
    assert ledger.last("old-0", now) is None  # a look a month ago is outside the window
    assert sum(read) < len(recent) + 2 * LookLedger.CHUNK  # the month-old region was never read
    read.clear()
    with real_open(log, "a") as f:  # later reads take only what was appended
        f.write(json.dumps({"ts": iso(now), "source": "src-9", "bytes": 7, "look": True}, separators=(",", ":")) + "\n")
    assert ledger.last("src-9", now + 1) == int(now) and sum(read) < 200


def test_look_a_redirect_robots_refuses_is_logged_as_a_look(home):
    write_config(home, GREENHOUSE)
    r = routes(robots="User-agent: *\nDisallow: /v1/moved\n")
    r[("boards-api.greenhouse.io", JOBS)] = {"status": 301, "headers": {"Location": "/v1/moved"}}
    code, got, seen = run_look(home, r)
    assert code == 2 and got[-1]["step"] == "done" and got[-1]["verdict"] == "refused"
    assert "/v1/moved" not in [c[1] for c in seen.calls]  # the target was never asked for
    refused = [json.loads(x) for x in (home / "logs" / "policy.jsonl").read_text().splitlines() if '"refused_fetch"' in x]
    assert len(refused) == 1 and refused[0]["code"] == "robots_disallow" and refused[0]["look"] is True
    lines = [json.loads(x) for x in (home / "logs" / "fetch.jsonl").read_text().splitlines()]
    assert len(lines) == 1 and lines[0]["look"] is True and lines[0]["error"] == "refused:robots_disallow"
