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
    "explorer/sandbox.py": "a loopback self-test proving the parser sandbox has no network",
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
