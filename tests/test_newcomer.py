# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What a newcomer meets on day one: no network, the demo's warning line, the page's address in a pipe."""
from __future__ import annotations

import os
import select
import sqlite3
import subprocess
import sys
import time

import httpx
import pytest

from ninshubur import demo, health
from tests.test_admission_cli import cli, records  # noqa: F401 - fixtures and helpers


def _unreachable(request):
    raise httpx.ConnectError("[Errno -3] Temporary failure in name resolution", request=request)


def _network_wording(out: str) -> None:
    assert "could not be reached" in out, out
    for word in ("robots", "login", "CAPTCHA", "paywall"):
        assert word not in out, out


def test_sources_test_without_a_network_says_the_site_could_not_be_reached(cli, home):  # noqa: F811
    for key in list(cli.routes):
        cli.routes[key] = _unreachable
    cli.routes[("boards-api.greenhouse.io", "/robots.txt")] = _unreachable
    code, out = cli("sources", "test", "acme-jobs")
    assert code == 1 and records(home) == []
    _network_wording(out)


def test_a_page_that_cannot_be_reached_after_robots_says_the_same(cli, home):  # noqa: F811
    for key in list(cli.routes):
        if key[1] != "/robots.txt":
            cli.routes[key] = _unreachable
    code, out = cli("sources", "test", "acme-jobs")
    assert code == 1 and records(home) == []
    assert "could not be reached" in out and "robots allows" in out, out  # robots.txt was read, so H2 still says so
    assert "CAPTCHA" not in out and "login" not in out, out


def test_a_robots_txt_that_answers_503_is_still_named_and_refused(cli, home):  # noqa: F811
    cli.routes[("boards-api.greenhouse.io", "/robots.txt")] = {"status": 503, "body": ""}
    code, out = cli("sources", "test", "acme-jobs")
    assert code == 1 and records(home) == []
    assert "robots.txt disallows the planned path" in out and "could not be reached" not in out, out


def test_the_demos_planted_warning_says_so_and_names_something_that_works_there(tmp_path, monkeypatch):
    monkeypatch.setenv("NINSHUBUR_HOME", str(tmp_path / "real-home"))
    monkeypatch.delenv("NINSHUBUR_CONFIG", raising=False)
    monkeypatch.delenv("NINSHUBUR_PROFILES", raising=False)
    assert demo.build(tmp_path / "demo", 0) == 0
    home = tmp_path / "demo" / "home"
    db = sqlite3.connect(home / "ninshubur.db")
    db.execute("UPDATE sources SET health='suspect', health_reason='high-taint item' WHERE name='fernhill-jobs'")
    db.commit()
    db.close()
    said = " ".join(r.text for r in health.read(home, time.time()).why if r.code == "source_suspect")
    assert "planted" in said and "Look now on fernhill-jobs" in said and "sources review" not in said, said


@pytest.mark.skipif(sys.platform == "win32", reason="Windows can't wait on a pipe with select")
def test_the_page_address_is_printed_at_once_into_a_pipe(tmp_path):
    env = {**os.environ, "NINSHUBUR_HOME": str(tmp_path / "nh"), "HOME": str(tmp_path)}
    env.pop("PYTHONUNBUFFERED", None)
    port = str(demo.free_port(8897))
    p = subprocess.Popen([sys.executable, "-m", "ninshubur", "serve", "--port", port], stdout=subprocess.PIPE, env=env)
    try:
        got, end = b"", time.time() + 20
        while b"Ninshubur page:" not in got and time.time() < end:
            if select.select([p.stdout], [], [], 0.5)[0]:
                chunk = os.read(p.stdout.fileno(), 4096)
                if not chunk:
                    break
                got += chunk
        assert f"http://127.0.0.1:{port}/".encode() in got, got
    finally:
        p.terminate()
        p.wait(timeout=10)
