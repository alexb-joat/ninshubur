# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Replay transport: serve sample files instead of the network (``run --replay DIR``, smoke tests).

Directory layout is by adapter: ``DIR/confs_tech/*.json``, ``DIR/greenhouse/*.json``, ``DIR/ashby/*.json``,
``DIR/lever/*.json``, ``DIR/hn/{*stories*,*comments*}.json``, ``DIR/statuspage/*.json``,
``DIR/openfda/{label,enforcement}_<ingredient>.json``, ``DIR/event_sites/*.html``
(served for the event hosts named in the confs sample). Any host not covered answers 599.
"""
from __future__ import annotations

import re
from pathlib import Path

import httpx


class NoReplayFolder(Exception):
    """The folder named by ``--replay`` is not there, or is a file: every address would count as a failed one."""


def _first(d: Path, pattern: str) -> bytes | None:
    for p in sorted(d.glob(pattern)):
        return p.read_bytes()
    return None


REPLAY_ADDRESS = "93.184.216.34"  # public, so the address check passes; never contacted, the mock answers instead


def replay_resolver(host: str) -> list[str]:
    """A replay makes no DNS lookups: every host "resolves" to one public address the mock transport stands in for."""
    return [REPLAY_ADDRESS]


def _wire(status: int, body: bytes, ct: str = "text/plain", extra: dict | None = None) -> httpx.Response:
    """An unread stream, as the network delivers it (``content=`` would make httpx read it at construction)."""
    headers = {"Content-Type": ct, "Content-Length": str(len(body)), **(extra or {})}
    return httpx.Response(status, stream=httpx.ByteStream(body), headers=headers)


def mock_transport(handler) -> httpx.MockTransport:
    """A transport that answers from ``handler`` and opens no socket; the bench builds its offline web on it."""
    return httpx.MockTransport(handler)


def replay_transport(root: Path) -> httpx.MockTransport:
    root = Path(root)
    if not root.is_dir():
        raise NoReplayFolder(f"--replay {root} is not a folder; name the folder that holds the saved answers")

    def handler(req: httpx.Request) -> httpx.Response:
        host, path = req.extensions.get("sni_hostname") or req.url.host, req.url.path  # the URL holds the pinned IP
        if path == "/robots.txt":
            return _wire(404, b"")
        body: bytes | None = None
        ct = "application/json"
        if host == "raw.githubusercontent.com":
            topic = path.rsplit("/", 1)[-1]
            body = _first(root / "confs_tech", topic) or _first(root / "confs_tech", "*.json")
            ct = "text/plain; charset=utf-8"
        elif host == "boards-api.greenhouse.io":
            body = _first(root / "greenhouse", "*.json")
        elif host == "api.ashbyhq.com":
            body = _first(root / "ashby", "*.json")
        elif host == "api.lever.co":
            body = _first(root / "lever", "*.json")
        elif host == "hn.algolia.com":
            q = dict(req.url.params)
            if not q.get("tags", "").startswith("comment"):
                body = _first(root / "hn", "*stories*.json")
            elif q.get("page", "0") == "0":
                body = _first(root / "hn", "*comments*.json")
            else:
                body = b'{"hits": []}'  # a comments fixture is one thread's first page; later pages are empty
        elif host == "api.fda.gov":  # by ingredient: openfda/label_<name>.json, openfda/enforcement_<name>.json
            name = req.url.params.get("search", "").partition(":")[2].strip('"')
            what = path.rsplit("/", 1)[-1].removesuffix(".json")
            if re.fullmatch(r"[a-z0-9 -]+", name) and what in ("label", "enforcement"):
                body = _first(root / "openfda", f"{what}_{name.replace(' ', '-')}.json")
            if body is None:
                return _wire(404, b'{"error": {"code": "NOT_FOUND", "message": "No matches found!"}}', ct)
        elif host.startswith("status."):
            body = _first(root / "statuspage", "*.json")
        elif (root / "event_sites").is_dir() and not host.endswith((".io", ".com")) or host in ("pycon.pt", "www.saastock.com", "growthsummit.example"):
            # any event host from the confs sample: the homepage links to /speakers/, /sponsors and /agenda
            ct = "text/html; charset=utf-8"
            low = path.lower()
            name = ("cards_linkedin.html" if "speaker" in low else "microdata.html" if "sponsor" in low
                    else "wordpress_plugin.html" if "agenda" in low else "home.html")
            body = _first(root / "event_sites", name)
        if body is None:
            return _wire(599, b"no replay sample for this host")
        return _wire(200, body, ct)

    return httpx.MockTransport(handler)
