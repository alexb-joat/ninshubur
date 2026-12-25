# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The global STOP file: while it exists nothing is fetched, by any entry point, and everything works again after `resume`."""
from __future__ import annotations

import asyncio
import json
import os

import httpx
import pytest

from ninshubur import control
from ninshubur.__main__ import main
from ninshubur.db import one, rows
from ninshubur.explorer import linux_only
from ninshubur.fetch import STOPPED, FetchStopped, StopFileTransport
from ninshubur.logs import read_jsonl
from tests.conftest import DEFAULT_SOURCES, NOW, SAMPLE_ROUTES, SAMPLES, Env, write_config, write_profiles

needs_linux = pytest.mark.skipif(linux_only() is not None, reason="the explorer is Linux only")


@pytest.fixture
def cli(home, capsys, monkeypatch):
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    write_config(home)
    write_profiles(home)

    def call(*args: str) -> tuple[int, str]:
        code = main(list(args))
        out = capsys.readouterr()
        return code, out.out + out.err

    return call


def confs_env(home) -> Env:
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    return Env(home, SAMPLE_ROUTES)


# --- the file itself ---------------------------------------------------------------------------
def test_stop_writes_a_private_note_logs_it_and_keeps_the_first_note(home):
    first = control.stop(home, "first", by="alex", now=100.0)
    assert control.stop(home, "second", now=200.0) == control.read_stop(home) == {**first, "reason": "first"}
    assert os.name == "nt" or os.stat(control.stop_path(home)).st_mode & 0o777 == 0o600  # Windows has no POSIX modes
    assert not [p for p in home.iterdir() if p.name.startswith(".STOP")]
    assert control.resume(home, now=300.0)["reason"] == "first" and control.read_stop(home) is None and control.resume(home) is None
    log = [e for e in read_jsonl(home / "logs" / "policy.jsonl") if e["event"].startswith("fetching_")]
    assert [e["event"] for e in log] == ["fetching_stopped", "fetching_resumed"] and log[0]["reason"] == "first"


def test_any_content_in_the_stop_file_still_stops(home):
    p = control.stop_path(home)
    for raw in (b"", b"\xff\xfe not json", b"[1,2]", json.dumps({"by": "x" * 500, "reason": "y" * 5000}).encode()):
        p.write_bytes(raw)
        note = control.read_stop(home)
        assert note is not None and len(note["by"]) <= 40 and len(note["reason"]) <= 300
        assert control.refuse_if_stopped(home)


# --- the fetcher -------------------------------------------------------------------------------
def test_stop_refuses_a_fetch_before_any_request_and_resume_fetches_again(home):
    env = confs_env(home)
    src = env.cfg.sources["confs"]
    adapter = env.scheduler.adapter(src.adapter)
    plan = adapter.plan(src, {}, NOW)[0]
    control.stop(home, "test", now=NOW)
    f = asyncio.run(env.fetcher.fetch(plan, src, adapter.spec))
    assert f.error == STOPPED and f.status is None and env.seen.calls == []
    control.resume(home, now=NOW)
    f = asyncio.run(env.fetcher.fetch(plan, src, adapter.spec))
    assert f.status == 200 and env.seen.calls


def test_the_transport_refuses_a_request_made_after_the_stop_file_appeared(home):
    async def go():
        sent = []
        inner = httpx.MockTransport(lambda r: (sent.append(r), httpx.Response(200))[1])
        client = httpx.AsyncClient(transport=StopFileTransport(inner, control.stop_path(home)))
        assert (await client.get("https://example.org/")).status_code == 200
        control.stop(home, "mid-run", now=NOW)
        with pytest.raises(FetchStopped):
            await client.get("https://example.org/")
        assert len(sent) == 1
    asyncio.run(go())


# --- run, daemon -------------------------------------------------------------------------------
def test_stop_is_not_a_failure_of_the_source_so_nothing_backs_off(home):
    env = confs_env(home)
    env.run_once()  # registers the source
    control.stop(home, "test", now=NOW)
    before = dict(env.source("confs"))
    assert env.run_once(force=True) == []
    rep = asyncio.run(env.scheduler.run_source("confs", force=True))
    assert rep.stopped and rep.note == "all fetching is stopped" and rep.refused == 0 and rep.errors == 0 and rep.fetched == 0
    after = env.source("confs")
    assert {k: after[k] for k in ("fail_count", "interval_s", "next_due_at", "last_run_at", "health")} == \
        {k: before[k] for k in ("fail_count", "interval_s", "next_due_at", "last_run_at", "health")}
    n = len(env.seen.calls)
    control.resume(home, now=NOW)
    assert env.run_once(force=True)[0].fetched == 1 and len(env.seen.calls) > n


def ticks(env, n: int, between=None) -> None:
    """Run the daemon loop for exactly n ticks in one go; between(i) runs after tick i (the daemon remembers between
    ticks, not between calls)."""
    done = [0]

    async def go():
        stop = asyncio.Event()

        def after() -> None:
            done[0] += 1
            if between:
                between(done[0])
            if done[0] >= n:
                stop.set()
        env.scheduler.after_tick = after
        await env.scheduler.daemon(stop=stop, tick_s=0.01)
    asyncio.run(go())


def test_the_daemon_fetches_nothing_and_does_not_probe_the_network_while_stopped(home):
    env = confs_env(home)
    probed = []
    env.scheduler.reachable = lambda host: probed.append(host) or True
    control.stop(home, "test", now=NOW)

    def events():
        return [e["event"] for e in read_jsonl(home / "logs" / "policy.jsonl") if e["event"].startswith("daemon_fetching")]

    seen = {}

    def at_tick(i: int) -> None:  # no asserts here: the daemon swallows a tick's exceptions
        if i == 2:  # two ticks went by while stopped
            seen.update(calls=list(env.seen.calls), probed=list(probed), events=events(), alive=control.read_heartbeat(home)["at"])
            control.resume(home, now=NOW)

    ticks(env, 3, at_tick)
    assert seen["calls"] == [] and seen["probed"] == [], "no request, and no reachability probe either"
    assert seen["events"] == ["daemon_fetching_stopped"], "said once, not on every tick"
    assert seen["alive"] == NOW, "the daemon still says it is alive"  # read while stopped: the crawl after it moves the clock
    assert env.seen.calls and probed, "the tick after the resume fetches again"
    assert events() == ["daemon_fetching_stopped", "daemon_fetching_resumed"]


# --- command line ------------------------------------------------------------------------------
def test_stop_and_resume_commands_round_trip_and_work_with_a_broken_config(home, cli):
    (home / "config.yaml").write_text("sources: [this is: not valid")
    code, out = cli("stop", "going to lunch")
    assert code == 0 and "stopped: going to lunch" in out
    assert control.read_stop(home)["reason"] == "going to lunch"
    code, out = cli("stop", "again")
    assert code == 0 and "already stopped" in out and control.read_stop(home)["reason"] == "going to lunch"
    code, out = cli("resume", "--dry-run")
    assert code == 0 and "would start it again" in out and control.read_stop(home) is not None
    code, out = cli("resume")
    assert code == 0 and "resumed; fetching was stopped by alex: going to lunch" in out and control.read_stop(home) is None
    assert cli("resume")[1].startswith("fetching isn't stopped")


@pytest.mark.parametrize("argv", [
    ("run", "--replay", str(SAMPLES)), ("run", "--daemon"), ("lookup", "PyCon"), ("lookup", "PyCon", "--dry-run"),
    ("sources", "test", "confs"), ("sources", "add", "x", "--adapter", "statuspage", "--param", "host=status.example.org",
                                  "--tier", "0", "--owner", "o", "--owner-url", "https://o.example", "--terms-url",
                                  "https://o.example/t", "--licence", "l", "--rate-limit", "1/s", "--reviewed-by", "test"),
])
def test_every_command_that_fetches_refuses_while_stopped_and_makes_no_record(home, cli, argv):
    cli("check")
    control.stop(home, "test stop", now=NOW)
    code, out = cli(*argv)
    assert code == 2 and "all fetching is stopped" in out and "test stop" in out and "ninshubur resume" in out
    from ninshubur.db import connect
    conn = connect(home)
    assert rows(conn, "SELECT * FROM fetches") == [] and one(conn, "SELECT COUNT(*) AS n FROM budget_ledger")["n"] == 0
    conn.close()


def test_run_works_again_after_resume(home, cli):
    control.stop(home, "test", now=NOW)
    assert cli("run", "--replay", str(SAMPLES))[0] == 2
    cli("resume")
    code, out = cli("run", "--replay", str(SAMPLES))
    assert code == 0 and "suggestions:" in out


# --- the explorer ------------------------------------------------------------------------------
@needs_linux
def test_the_explorer_refuses_every_request_while_all_fetching_is_stopped(home, cli):
    from ninshubur.config import load_config
    from ninshubur.explorer import store
    from ninshubur.explorer.gate import ExplorerGate
    from ninshubur.policy import Policy
    from tests.conftest import Seen, make_transport, public_resolver
    seen = Seen()
    policy = Policy.load(home)
    conn = store.connect(home)
    gate = ExplorerGate(conn, policy, load_config(home, policy=policy), home, transport=make_transport(
        {("pages.example", "/robots.txt"): {"status": 404, "body": ""},
         ("pages.example", "/"): {"body": "<html>hi</html>", "headers": {"Content-Type": "text/html"}}}, seen),
        resolve=public_resolver, now=lambda: NOW)
    assert gate.stopped is False
    control.stop(home, "all of it", now=NOW)
    assert gate.stopped is True
    out = asyncio.run(gate.fetch("https://pages.example/"))
    assert out.code == "stopped" and seen.calls == []
    # and the explorer's own commands say which switch is on
    for argv in (("explore", "run"), ("explore", "step")):
        code, text = cli(*argv)
        assert code == 2 and "all fetching is stopped" in text and "ninshubur resume" in text, argv
    assert "all fetching is stopped" in cli("explore", "status")[1]
    control.resume(home, now=NOW)
    assert gate.stopped is False
    asyncio.run(gate.aclose())
    conn.close()
