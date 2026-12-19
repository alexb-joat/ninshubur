# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Guardrails that docs/guardrails.md lists and no other test held: each test here fails if its rule is broken."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from ninshubur.config import ConfigError, load_config
from ninshubur.db import connect, one
from ninshubur.fetch import Fetcher
from tests.conftest import DEFAULT_SOURCES, SAMPLE_ROUTES, Env, grep_home, load_sample, write_config

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "ninshubur"

# --- no proxies -------------------------------------------------------------------------------------------------------


def test_the_fetcher_ignores_proxy_settings_in_the_environment(home, policy, monkeypatch):
    """A proxy set in the environment (HTTPS_PROXY and friends) is never used: every request leaves from this machine,
    under its own address, where a site can see and block it."""
    for var in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
        monkeypatch.setenv(var, "http://127.0.0.1:9")
    f = Fetcher(connect(home), policy, load_config(home, policy=policy), home)  # the real transport; nothing is sent
    assert f._client.trust_env is False
    assert f._client._mounts == {}  # httpx routes through a proxy by mounting a transport for it; there is none


# --- one gate to websites ---------------------------------------------------------------------------------------------

NET_MODULES = {"httpx", "socket", "ssl", "urllib.request", "http.client", "requests", "aiohttp", "urllib3", "ftplib",
               "smtplib", "telnetlib", "websockets"}
# Every module that may import a network library, and why. Only fetch.py and the two modules that build a Fetcher
# (the explorer's gate and its reach adapters, through fetch.Fetcher) ever reach a website.
ALLOWED = {
    "fetch.py": "the gate itself: every request to a website goes through Fetcher.fetch",
    "explorer/gate.py": "wraps the shared Fetcher with the explorer's STOP file; it opens no client of its own",
    "llm.py": "the model endpoints in config.yaml (local by default), never a website",
    "tryit.py": "checks that the configured model endpoints answer, never a website",
    "replay.py": "a MockTransport that reads saved files; nothing leaves the machine",
    "live.py": "a Unix socket on this machine for the live page",
    "webscreen.py": "a Unix socket on this machine for the live page",
    "sdnotify.py": "systemd's notify socket on this machine (a Unix datagram socket only), never a website",
    "explorer/sandbox.py": "a loopback self-test proving the parser sandbox has no network",
    "demo.py": "loopback only: the stand-in model's server, a free-port probe, the page's own address, and a slow wrapper "
               "around replay.py's MockTransport; tests/test_demo.py fails it on any other address",
}
CLIENT_MODULES = {"fetch.py", "llm.py", "tryit.py"}  # the only places an HTTP client is built


def _imports(tree: ast.AST) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            out.add(node.module)
            out |= {f"{node.module}.{a.name}" for a in node.names}
    return out


def test_only_the_fetch_gate_opens_connections_to_websites():
    offenders, clients = [], []
    for py in sorted(PKG.rglob("*.py")):
        rel = py.relative_to(PKG).as_posix()
        tree = ast.parse(py.read_text(encoding="utf-8"))
        used = sorted(m for m in _imports(tree) if m in NET_MODULES)
        if used and rel not in ALLOWED:
            offenders.append(f"ninshubur/{rel} imports {used}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in ("AsyncClient", "Client") and \
                    isinstance(node.value, ast.Name) and node.value.id == "httpx" and isinstance(getattr(node, "ctx", None), ast.Load):
                clients.append(rel)
    assert not offenders, "a network library outside the allowed modules:\n" + "\n".join(offenders)
    assert "fetch.py" in clients  # the scan sees the one client it should
    stray = sorted(set(clients) - CLIENT_MODULES)
    assert not stray, f"an HTTP client built outside fetch.py and the model clients: {stray}"


# --- person data only to a local model ---------------------------------------------------------------------------------


@pytest.mark.parametrize("rule", ["any", "cloud", "router", "", None])
def test_config_accepts_no_person_data_rule_but_local_only(home, rule):
    write_config(home, {}, extra={"llm": {"person_data": rule}})
    with pytest.raises(ConfigError, match="llm.person_data must be 'local_only'"):
        load_config(home)


# --- load on other people's hosts: limits config.yaml can't cross ----------------------------------------------------

@pytest.mark.parametrize("value", [0, -1, 2_000_000_001, 10**15, "200MB", 1.5, True, None])
def test_the_daily_byte_budget_can_be_neither_switched_off_nor_made_endless(home, value):
    write_config(home, {}, extra={"budgets": {"daily_bytes": value}})
    with pytest.raises(ConfigError, match=r"budgets.daily_bytes must be a whole number from 1 to 2_000_000_000"):
        load_config(home)


@pytest.mark.parametrize("value", [1, 2_000_000_000])
def test_a_daily_byte_budget_inside_the_limits_loads(home, value):
    write_config(home, {}, extra={"budgets": {"daily_bytes": value}})
    assert load_config(home).get("budgets", "daily_bytes") == value


@pytest.mark.parametrize("value", [0.51, 1, 2, -0.1, "0.1", None])
def test_jitter_can_not_bring_a_sources_next_run_to_the_next_tick(home, value):
    write_config(home, {}, extra={"scheduler": {"jitter": value}})
    with pytest.raises(ConfigError, match=r"scheduler.jitter must be a number from 0 to 0.5"):
        load_config(home)


@pytest.mark.parametrize("value", [0, -1, 1.01, 5, "1", None])
def test_the_per_host_rate_in_config_is_refused_above_one_a_second_or_at_zero(home, value):
    write_config(home, {}, extra={"scheduler": {"per_host_rps": value}})
    with pytest.raises(ConfigError, match=r"scheduler.per_host_rps must be a number above 0 and at most 1.0"):
        load_config(home)


@pytest.mark.parametrize(("key", "value"), [("base_interval_s", 0), ("base_interval_s", 1), ("base_interval_s", 299),
                                            ("max_interval_s", 60), ("base_interval_s", -5), ("base_interval_s", "600")])
def test_a_source_can_not_be_asked_again_sooner_than_every_5_minutes(home, key, value):
    write_config(home, {"confs": {**DEFAULT_SOURCES["confs"], key: value}})
    with pytest.raises(ConfigError, match=rf"source 'confs': {key} must be a whole number of seconds, at least 300"):
        load_config(home)


def test_a_sources_max_interval_below_its_base_is_refused(home):
    write_config(home, {"confs": {**DEFAULT_SOURCES["confs"], "base_interval_s": 3600, "max_interval_s": 600}})
    with pytest.raises(ConfigError, match=r"max_interval_s \(600\) is below base_interval_s \(3600\)"):
        load_config(home)


def test_the_shipped_load_defaults_sit_inside_the_limits(home):
    write_config(home)
    cfg = load_config(home)
    assert cfg.get("budgets", "daily_bytes") == 200_000_000 and cfg.get("scheduler", "jitter") == 0.10
    assert cfg.get("scheduler", "per_host_rps") == 1.0


# --- the explorer stays off until a person starts it -----------------------------------------------------------------

def test_a_fresh_home_with_the_shipped_defaults_makes_no_explorer_fetch(home, monkeypatch):
    """A new data folder, no config.yaml or policy.yaml of its own: `check`, `run`, `status` and three daemon ticks
    (which read the explorer's hand-off inbox) open no connection and never reach the explorer's gate. The network is
    blocked: any attempt is recorded (and raises, though a daemon tick swallows errors, hence the record)."""
    import asyncio
    import socket

    from ninshubur.__main__ import App, main
    from ninshubur.explorer import gate
    from ninshubur.explorer.reach import net

    attempts: list[str] = []

    def blocked(what):
        def refuse(*a, **k):
            attempts.append(what)
            raise AssertionError(f"{what} in a fresh home with the shipped defaults")
        return refuse

    real_connect, real_pair = socket.socket.connect, socket.socketpair

    def pair(*a, **k):  # asyncio's self-pipe on Windows is a loopback socket pair made with connect(): not a fetch
        with monkeypatch.context() as m:
            m.setattr(socket.socket, "connect", real_connect)
            return real_pair(*a, **k)

    for name in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, name, blocked(f"socket.{name}"))
    monkeypatch.setattr(socket, "socketpair", pair)
    monkeypatch.setattr(socket, "create_connection", blocked("socket.create_connection"))
    monkeypatch.setattr(socket, "getaddrinfo", blocked("socket.getaddrinfo"))
    monkeypatch.setattr(gate.ExplorerGate, "__init__", blocked("the explorer's gate"))
    monkeypatch.setattr(net, "explorer_fetcher", blocked("the explorer's reach fetcher"))
    assert not (home / "config.yaml").exists() and not (home / "policy.yaml").exists()

    for argv in (["check"], ["run"], ["status"]):
        assert main(argv) == 0, argv

    async def ticks():
        app = App()
        stop = asyncio.Event()
        task = asyncio.create_task(app.scheduler.daemon(stop=stop, tick_s=0.01))
        await asyncio.sleep(0.05)
        stop.set()
        await task
        await app.fetcher.aclose()
        return app

    app = asyncio.run(ticks())
    assert attempts == []
    assert app.cfg.sources == {}
    assert not (home / "explorer" / "explorer.db").exists()
    assert not list((home / "explorer").glob("logs/*")) if (home / "explorer").exists() else True
    fetch_log = home / "logs" / "fetch.jsonl"
    assert not fetch_log.exists() or fetch_log.read_text() == ""


def test_no_installer_but_the_explorers_own_sets_up_its_timer():
    """The explorer's systemd timer comes only from deploy/linux/install-explorer.sh, run by a person; the main
    installers (Linux, macOS, Windows) never mention it."""
    for f in ("deploy/linux/install.sh", "deploy/macos/install.sh", "deploy/windows/install.ps1"):
        assert "explore" not in (ROOT / f).read_text(encoding="utf-8").lower(), f
    assert "ninshubur explore run" in (ROOT / "deploy/linux/install-explorer.sh").read_text(encoding="utf-8")


# --- page text never touches disk -------------------------------------------------------------------------------------

GH = ("raw.githubusercontent.com", "/tech-conferences/conference-data/main/conferences/2026/general.json")


def test_a_clean_pages_undeclared_text_never_reaches_disk(home):
    """A field the schema does not declare is dropped in memory: after a run, no file in the data folder (database,
    WAL, logs, feeds) holds its text, while the declared fields of the same page are stored."""
    marker = "zq-undeclared-organiser-note-4182"
    rows_ = json.loads(load_sample("confs_tech/general.json"))
    for r in rows_:
        r["organiserNote"] = marker
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    route = {**SAMPLE_ROUTES[GH], "body": json.dumps(rows_).encode()}
    env = Env(home, {("raw.githubusercontent.com", "/robots.txt"): {"status": 404, "body": ""}, GH: route})
    env.run_once()
    assert one(env.conn, "SELECT COUNT(*) AS n FROM items WHERE source='confs'")["n"] > 0
    env.conn.commit()
    assert grep_home(home, marker) == []
