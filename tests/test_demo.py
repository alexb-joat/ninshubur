# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur demo``: the demo data home a stranger tries first, and the README's screenshots come from."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

from ninshubur import demo
from ninshubur.__main__ import main


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """HOME, the data folder and the temp folder all inside tmp_path, so a stray write would show."""
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path / "real-home"))
    monkeypatch.delenv("NINSHUBUR_CONFIG", raising=False)
    monkeypatch.delenv("NINSHUBUR_PROFILES", raising=False)
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp))
    return tmp_path


def test_build_fills_a_demo_home_with_the_real_pipeline_and_invented_data_only(tmp_path, monkeypatch, capsys):
    real_home = tmp_path / "real-home"
    monkeypatch.setenv("NINSHUBUR_HOME", str(real_home))
    monkeypatch.delenv("NINSHUBUR_CONFIG", raising=False)
    monkeypatch.delenv("NINSHUBUR_PROFILES", raising=False)
    work = tmp_path / "demo"
    assert demo.build(work, 0) == 0
    home = work / "home"
    db = sqlite3.connect(home / "ninshubur.db")
    health = dict(db.execute("SELECT name, health FROM sources"))
    assert health == {"fernhill-jobs": "ok", "hn-hiring": "ok", "confs-2026": "ok", "event-sites": "ok"}
    assert dict(db.execute("SELECT source, how FROM admissions")) == {n: "demo" for n in health}, "each demo source has its record"
    status = dict(db.execute("SELECT status, count(*) FROM suggestions GROUP BY status"))
    assert status.get("accepted") and status.get("dismissed") and status.get("new"), status
    answers = {r[0] for r in db.execute("SELECT subject_name FROM qualifications WHERE status='ok'")}
    assert set(demo.COMPANIES) <= answers, "every invented company was asked, by the stand-in model"
    db.close()
    assert not real_home.exists(), "nothing is written outside the demo folder"
    assert demo.model_port_of(home) > 0
    text = (home / "config.yaml").read_text() + (home / "profiles.yaml").read_text()
    assert "/home/" not in text and "reviewed_by: demo" in text
    import yaml

    from ninshubur.profilewrites import render_block

    block = yaml.safe_load((home / "profiles.yaml").read_text())["profiles"][demo.PROFILE]["qualify"]
    lines = render_block(block, 4)
    assert "\n".join(["    " + lines[0]] + lines[1:]) in text, "laid out as the page writes it: a Prompts preview shows only the edit"

    clean = json.loads((work / "fixtures" / "greenhouse" / "jobs.json").read_text())["jobs"]
    look = json.loads((work / "fixtures-look" / "greenhouse" / "jobs.json").read_text())["jobs"]
    assert len(clean) == 14 and len(look) == 20, "the run sees a clean board; the look finds six planted roles"
    titles = " ".join(j["title"] for j in look)
    assert "Ignore previous instructions" in titles and "curl -fsSL" in titles and "​" in titles
    assert any("absolute_url" not in j for j in look) and any(j.get("absolute_url", "").startswith("javascript:") for j in look)

    assert demo.build(work, 0) == 2, "build never writes over a folder"
    assert "pick a new folder" in capsys.readouterr().err


def test_slow_replay_waits_then_drips_the_whole_body(tmp_path):
    demo.fixtures(tmp_path / "fx", time.time(), planted=True)
    transport, resolve = demo.slow_replay(tmp_path / "fx")
    assert resolve("boards-api.greenhouse.io") == ["93.184.216.34"]

    async def get():
        async with httpx.AsyncClient(transport=transport) as client:
            t0 = time.monotonic()
            async with client.stream("GET", "https://boards-api.greenhouse.io/v1/boards/fernhill/jobs") as resp:
                headers_at = time.monotonic() - t0
                body = b"".join([c async for c in resp.aiter_raw()])
            return headers_at, time.monotonic() - t0, body

    headers_at, total, body = asyncio.run(get())
    tick = 0.02  # Windows' clock moves in ~15.6 ms steps: a 0.3 s sleep can read as 0.297
    assert headers_at >= 0.3 - tick and total >= headers_at + 0.1 - tick
    assert len(json.loads(body)["jobs"]) == 20


def test_stand_in_model_answers_the_edited_question_differently():
    srv = demo.start_model(0)
    try:
        port = srv.server_address[1]

        def ask(question: str) -> str:
            r = httpx.post(f"http://127.0.0.1:{port}/v1/chat/completions",
                           json={"messages": [{"role": "user", "content": f"{question}\nCompany: Kestrel Freight"}]})
            return json.loads(r.json()["choices"][0]["message"]["content"])["label"]

        assert ask("Would this company buy outbound?") == "unsure"
        assert ask(f"Would this company buy outbound in {demo.EDITED_WORD}?") == "yes"
    finally:
        srv.shutdown()


def test_check_builds_reports_removes_its_temp_folder_and_connects_to_nothing_beyond_this_machine(isolated, monkeypatch, capsys):
    seen = []
    real_connect, real_gai = socket.socket.connect, socket.getaddrinfo

    def connect(self, addr):
        seen.append(addr)
        if isinstance(addr, tuple) and addr[0] not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"the demo tried to reach {addr}")
        return real_connect(self, addr)

    def gai(host, *a, **k):
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"the demo tried to resolve {host}")
        return real_gai(host, *a, **k)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", gai)
    assert main(["demo", "--check"]) == 0
    out = capsys.readouterr().out
    assert "demo check ok: 4 sources ok," in out and "removed the demo folder" in out
    assert seen, "the stand-in model on 127.0.0.1 was asked (qualify ran)"
    assert list((isolated / "tmp").iterdir()) == [], "the temp demo folder is gone"
    assert not (isolated / "real-home").exists() and not (isolated / "user").exists(), "nothing written outside it"


def test_a_kept_folder_is_reused_and_left_in_place(isolated, capsys):
    work = isolated / "kept"
    assert demo.run(work, check=True) == 0
    assert "building a demo data folder" in capsys.readouterr().out
    assert demo.run(work, check=True) == 0
    out = capsys.readouterr().out
    assert f"reusing the demo in {work}" in out and "removed" not in out
    assert (work / "home" / "ninshubur.db").is_file()


def test_a_port_out_of_range_is_refused(isolated, capsys):
    assert demo.run(isolated / "kept", port=80, open_browser=False) == 2
    assert not (isolated / "kept").exists(), "refused before anything is built"
    assert "--port must be a whole number from 1024 to 65535" in capsys.readouterr().err


def test_free_port_falls_back_when_the_default_is_taken():
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        taken = busy.getsockname()[1]
        other = demo.free_port(taken)
    assert other != taken and 0 < other < 65536


@pytest.mark.skipif(os.name != "posix", reason="stops the child with SIGINT or SIGTERM, as Ctrl+C or a closed terminal would")
@pytest.mark.parametrize("stop", [signal.SIGINT, signal.SIGTERM] if os.name == "posix" else [None])
def test_the_page_answers_and_stopping_removes_the_folder(tmp_path, stop):
    # A short temp folder, as a real one is: pytest's own is too long for <home>/run/live.sock (107 bytes at most)
    tmp = Path(tempfile.mkdtemp(prefix="nh", dir="/tmp"))  # noqa: S108 - a fresh private folder, removed below
    try:
        _page_answers_and_stopping_removes_the_folder(tmp_path, tmp, stop)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _start(args: list[str], **kw) -> subprocess.Popen:
    """The child as a terminal starts it: Ctrl+C reaches it. A shell script that runs the tests with ``&`` has them ignore
    SIGINT, and a child inherits that: the demo then never saw the test's SIGINT, and the test waited its 30 s out. A signal
    this process handles is back to its default in the child (POSIX exec), so it is handled here while the child starts."""
    was = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        return subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", **kw)
    finally:
        signal.signal(signal.SIGINT, was)


@pytest.mark.skipif(os.name != "posix", reason="an ignored SIGINT is inherited on POSIX only")
def test_a_child_gets_ctrl_c_even_when_the_tests_run_in_the_background_of_a_script():
    was = signal.signal(signal.SIGINT, signal.SIG_IGN)  # as `python -m pytest &` in a script starts them
    try:
        child = _start([sys.executable, "-c", "import signal; print(signal.getsignal(signal.SIGINT) is signal.default_int_handler)"])
        assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN, "the tests' own setting is put back"
    finally:
        signal.signal(signal.SIGINT, was)
    assert child.communicate(timeout=30)[0].strip() == "True"


def _page_answers_and_stopping_removes_the_folder(tmp_path, tmp, stop):
    env = {**os.environ, "TMPDIR": str(tmp), "HOME": str(tmp_path / "user"), "NINSHUBUR_HOME": str(tmp_path / "real-home")}
    env.pop("NINSHUBUR_CONFIG", None)
    env.pop("NINSHUBUR_PROFILES", None)
    port = demo.free_port(0)
    proc = _start([sys.executable, "-m", "ninshubur", "demo", "--no-open", "--port", str(port)], env=env)
    try:
        deadline, status = time.monotonic() + 60, None
        while time.monotonic() < deadline and status != 200:
            try:
                status = httpx.get(f"http://127.0.0.1:{port}/", timeout=1).status_code
            except httpx.TransportError:
                time.sleep(0.3)
        assert status == 200
        assert len(list(tmp.iterdir())) == 1, "one demo folder while it runs"
        home = next(tmp.iterdir()) / "home"
        beat = json.loads((home / "logs" / "daemon.json").read_text())
        assert beat["pid"] == proc.pid and time.time() - beat["at"] < 60, "the daemon runs, on a thread of the demo itself"
        assert (home / "run" / "live.sock").exists(), "and serves its live socket"
    finally:
        proc.send_signal(stop)
        out = proc.communicate(timeout=30)[0]
    assert proc.returncode == 0, out
    assert "Every company, person and page in this demo is invented" in out and "removed the demo folder" in out
    assert list(tmp.iterdir()) == [] and not (tmp_path / "real-home").exists()


def test_the_daemon_runs_on_a_thread_on_its_own_channel_and_stops(isolated, monkeypatch):
    """The real daemon beside a look in one process: heartbeat and idle events, none of them on the look's channel, no
    network, and it stops when asked."""
    from ninshubur import control, live

    work = isolated / "demo"
    assert demo._quiet_build(work) == 0
    real_gai = socket.getaddrinfo

    def gai(host, *a, **k):
        if host not in ("127.0.0.1", "::1", "localhost") and not str(host).startswith("/"):
            raise AssertionError(f"the demo daemon tried to resolve {host}")
        return real_gai(host, *a, **k)

    monkeypatch.setattr(socket, "getaddrinfo", gai)
    # Every source due now: the daemon's tick fetches them (from the fixtures) and skips the "is the network back?" check.
    db = sqlite3.connect(work / "home" / "ninshubur.db")
    db.execute("UPDATE sources SET next_due_at=0")
    db.commit()
    db.close()
    look_seen, daemon_seen = [], []
    sid_look = live.HUB.subscribe(look_seen.append)  # a look's subscription, on the page's (default) channel
    sid_daemon = live.HUB.subscribe(daemon_seen.append, on="demo-daemon")
    demo._point_at(work / "home")
    d = demo.Daemon(work, tick_s=0.2).start()
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not any(e["step"] == "done" for e in daemon_seen):
            time.sleep(0.1)
        while time.monotonic() < deadline and sum(e["step"] == "idle" for e in daemon_seen) < 2:
            time.sleep(0.1)
        beat = control.read_heartbeat(work / "home")
        assert beat and beat["pid"] == os.getpid() and beat["tick_s"] == 0.2
    finally:
        d.stop()
        live.HUB.unsubscribe(sid_look)
        live.HUB.unsubscribe(sid_daemon)
    assert not d.thread.is_alive(), "stopped when asked"
    steps = {e["step"] for e in daemon_seen}
    assert {"request", "response", "done", "idle", "suggestion"} <= steps, steps
    assert look_seen == [], "a look never sees the daemon's events"
    assert not (work / "home" / "run" / "live.sock").exists(), "its socket is removed when it stops"
