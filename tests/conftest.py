# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
from __future__ import annotations

import json
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest


def _linux_only_reason() -> str:
    from ninshubur.explorer import linux_only
    return linux_only() or ""


# For a test outside tests/test_explorer_*.py that drives the explorer (its CLI, its hand-off files): skipped off Linux
# with the reason the explorer's own commands give.
needs_linux = pytest.mark.skipif(bool(_linux_only_reason()), reason=_linux_only_reason() or "the explorer is Linux only")

NOW = datetime(2026, 10, 12, 12, 0, 0, tzinfo=UTC).timestamp()
SAMPLES = Path(__file__).parent / "samples"
MALICIOUS = Path(__file__).parent / "malicious"


def pytest_collection_modifyitems(items):
    """The explorer is Linux only, so tests/test_explorer_*.py run only there; on any other system they are skipped
    with the reason its commands give. tests/test_linux_only.py runs everywhere and tests that refusal."""
    from ninshubur.explorer import linux_only
    why = linux_only()
    if why:
        for item in items:
            if item.path.name.startswith("test_explorer_"):
                item.add_marker(pytest.mark.skip(reason=why))


def pytest_configure(config) -> None:
    """macOS caps a Unix socket path at 104 bytes, and pytest's own temp folder there (/private/var/folders/...) leaves
    no room for <home>/run/live.sock. A short folder under /tmp keeps the live-socket tests' paths under the cap."""
    if sys.platform == "darwin" and not config.option.basetemp:
        config.option.basetemp = tempfile.mkdtemp(prefix="nh", dir="/tmp")  # noqa: S108 - a fresh private folder


@pytest.fixture
def now() -> float:
    return NOW


@pytest.fixture(autouse=True)
def _no_network_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """`explore run` waits up to two minutes for the network when the machine is offline at its start. A test run must
    neither ask the real network nor sleep, so the default is no wait; tests/test_explorer_network_wait.py turns it on."""
    monkeypatch.setattr("ninshubur.explorer.cli.NETWORK_WAIT_S", 0.0)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    monkeypatch.setenv("NINSHUBUR_HOME", str(h))
    from ninshubur.home import ensure_home
    return ensure_home(h)


@pytest.fixture
def policy(home: Path):
    from ninshubur.policy import Policy
    return Policy.load(home)


class Seen:
    """Every request that reached the mock transport: (host, path, method, has_auth)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, bool]] = []
        self.addresses: list[str] = []  # the address each request was sent to (the fetcher pins it)

    def hosts(self) -> set[str]:
        return {c[0] for c in self.calls}


def load_sample(rel: str) -> bytes:
    p = SAMPLES / rel
    if not p.exists():
        p = MALICIOUS / rel
    return p.read_bytes()


def streamed(resp: httpx.Response) -> httpx.Response:
    """The response as the network delivers it: an unread stream of the bytes on the wire. httpx reads (and decodes)
    a body passed as ``content=`` at construction, which would skip the fetcher's own capped, stepped decoding."""
    return httpx.Response(resp.status_code, headers=resp.headers, stream=resp.stream, extensions=resp.extensions)


async def _streamed_async(pending) -> httpx.Response:
    return streamed(await pending)


def make_transport(routes: dict, seen: Seen | None = None) -> httpx.MockTransport:
    """``routes`` maps (host, path) -> response spec dict or callable(request)->httpx.Response.

    A spec dict: {"body": bytes|str|dict, "status": int, "headers": {...}, "etag": str}.
    Any host not in routes answers 599 so tests catch stray fetches.
    """
    seen = seen or Seen()

    def handler(request: httpx.Request):
        resp = route(request)
        if not isinstance(resp, httpx.Response):
            return _streamed_async(resp)
        return streamed(resp)

    def route(request: httpx.Request):
        host = request.extensions.get("sni_hostname") or request.url.host  # the fetcher sends to the checked IP
        seen.addresses.append(request.url.host)
        path = request.url.path
        seen.calls.append((host, path, request.method, "authorization" in request.headers or "x-api-key" in request.headers))
        spec = routes.get((host, path)) or routes.get((host, "*"))
        if spec is None:
            return httpx.Response(599, text="unexpected host in test")
        if callable(spec):
            return spec(request)
        etag = spec.get("etag")
        if etag and request.headers.get("if-none-match") == etag:
            return httpx.Response(304, headers={"ETag": etag})
        body = spec.get("body", b"")
        headers = dict(spec.get("headers", {}))
        if etag:
            headers["ETag"] = etag
        if isinstance(body, dict) or isinstance(body, list):
            body = json.dumps(body).encode()
            headers.setdefault("Content-Type", "application/json")
        elif isinstance(body, str):
            body = body.encode()
        headers.setdefault("Content-Type", "application/json")
        return httpx.Response(spec.get("status", 200), content=body, headers=headers)

    t = httpx.MockTransport(handler)
    t.seen = seen  # type: ignore[attr-defined]
    return t


@pytest.fixture
def seen() -> Seen:
    return Seen()


# --- full-environment helpers ------------------------------------------------------------------
def trust(tier: int, schema: str, ct: str = "application/json", **over) -> dict:
    t = {"tier": tier, "owner": "Test Owner", "owner_url": "https://owner.example/about",
         "terms_url": "https://owner.example/terms", "licence": "MIT", "legal_basis": "public_business_info",
         "rate_limit": "1 req/s", "expected_content_type": ct, "schema": schema, "reviewed_by": "alex",
         "reviewed_at": "2026-10-12", "review_every_days": {0: 180, 1: 120, 2: 90, 3: 60}[tier]}
    t.update(over)
    return t


DEFAULT_SOURCES = {
    "confs": {"adapter": "confs_tech", "params": {"year": 2026, "topics": ["general"]},
              "trust": trust(1, "confs_tech.v1", "text/plain|application/json")},
    "acme-jobs": {"adapter": "greenhouse", "params": {"boards": ["acme"], "companies": {"acme": {"name": "Acme Inc", "domain": "acme.example"}}},
                  "trust": trust(0, "greenhouse_jobs.v1")},
    "hn": {"adapter": "hn", "params": {"freelancer_threads": True}, "trust": trust(2, "hn_story.v1")},
    "claude-status": {"adapter": "statuspage", "params": {"host": "status.claude.com", "provider": "anthropic/claude"},
                      "trust": trust(0, "statuspage_summary.v1")},
    "event-sites": {"adapter": "event_sites", "params": {"events_per_day": 20, "pages_per_event": 4},
                    "trust": trust(2, "event_org.v1", "text/html")},
}


def page(name: str, status: int = 200) -> dict:
    root = SAMPLES / "event_sites" if (SAMPLES / "event_sites" / name).exists() else MALICIOUS / "event_sites"
    return {"body": (root / name).read_bytes(), "headers": {"Content-Type": "text/html; charset=utf-8"}, "status": status}


def admit_sources(conn, cfg, how: str = "test fixture") -> None:
    """Give every source in ``cfg`` an admission record that fits it, as if `sources test` had passed. A source that
    already has a current record is left alone. The one place the tests do this."""
    from ninshubur import admission
    for src in cfg.sources.values():
        if admission.current(conn, src) is None:
            admission.write(conn, src, [], how=how, now=NOW)


def write_config(home: Path, sources: dict | None = None, extra: dict | None = None, admit: bool = True) -> Path:
    """Write ``home``/config.yaml. With ``admit`` (the default) every source in it also gets an admission record, so a test
    that is not about admission can fetch; ``admit=False`` leaves them unrecorded."""
    import yaml
    cfg = {"sources": sources if sources is not None else DEFAULT_SOURCES}
    cfg.update(extra or {})
    p = home / "config.yaml"
    p.write_text(yaml.safe_dump(cfg))
    if admit and cfg["sources"]:  # no sources, nothing to admit, and no database made
        from ninshubur.config import ConfigError, load_config
        from ninshubur.db import connect
        from ninshubur.policy import Policy
        try:
            loaded = load_config(home, policy=Policy.load(home), quiet_overlay=True)
        except ConfigError:  # a test of a broken config: nothing to admit, the test expects the error
            return p
        conn = connect(home)
        try:
            admit_sources(conn, loaded)
        finally:
            conn.close()
    return p


def write_profiles(home: Path, profiles: dict | None = None) -> Path:
    import yaml
    profiles = profiles or {"agency-eu": {
        "industries": ["saas", "devtools"], "titles": ["VP Sales", "Head of Growth", "Founder"],
        "geos": {"cities": ["Lisbon", "Berlin", "Dublin"], "countries": ["Portugal", "Germany", "Ireland"]},
        "pains": ["outbound", "lead generation", "appointment setting"],
        "keywords": ["lead generation", "outbound", "appointment setting", "sdr", "b2b"],
        "negative_keywords": ["internship"], "home_base": "Lisbon",
        "target_companies": [{"name": "Acme Inc", "domain": "acme.example", "greenhouse": "acme"}],
        "tools_in_use": [{"kind": "llm_provider", "id": "anthropic/claude"}],
        "topics": ["python", "saas", "growth"]}}
    p = home / "profiles.yaml"
    p.write_text(yaml.safe_dump({"profiles": profiles}))
    return p


SAMPLE_ROUTES = {
    ("raw.githubusercontent.com", "/robots.txt"): {"status": 404, "body": ""},
    ("raw.githubusercontent.com", "/tech-conferences/conference-data/main/conferences/2026/general.json"):
        {"body": load_sample("confs_tech/general.json"), "headers": {"Content-Type": "text/plain; charset=utf-8"}, "etag": '"c1"'},
    ("boards-api.greenhouse.io", "/robots.txt"): {"status": 404, "body": ""},
    ("boards-api.greenhouse.io", "/v1/boards/acme/jobs"): {"body": load_sample("greenhouse/jobs.json"), "etag": '"g1"'},
    ("hn.algolia.com", "/robots.txt"): {"status": 404, "body": ""},
    ("status.claude.com", "/robots.txt"): {"status": 404, "body": ""},
    ("status.claude.com", "/api/v2/summary.json"): {"body": load_sample("statuspage/summary.json")},
    # event sites from the confs_tech sample: PyCon PT (upcoming), SaaStock (upcoming), growthsummit (online)
    ("pycon.pt", "/robots.txt"): {"status": 404, "body": ""},
    ("pycon.pt", "/2026"): page("home.html"),
    ("pycon.pt", "/speakers/"): page("cards_linkedin.html"),
    ("pycon.pt", "/sponsors"): page("microdata.html"),
    ("pycon.pt", "/agenda"): page("wordpress_plugin.html"),
    ("www.saastock.com", "/robots.txt"): {"status": 404, "body": ""},
    ("www.saastock.com", "/"): page("jsonld.html"),
    ("growthsummit.example", "/robots.txt"): {"status": 404, "body": ""},
    ("growthsummit.example", "/"): page("script_heavy.html"),
}


def hn_router(stories: bytes, comments: bytes):
    def route(request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        body = comments if q.get("tags", "").startswith("comment") else stories
        if body is comments and q.get("page", "0") != "0":
            body = b'{"hits": []}'  # the sample's comments are all on the first page
        return httpx.Response(200, content=body, headers={"Content-Type": "application/json"})
    return route


def public_resolver(host: str) -> list[str]:
    """Tests never touch DNS: every host "resolves" to a public address."""
    return ["93.184.216.34"]


class Env:
    def __init__(self, home: Path, routes: dict, clock=None, admit: bool = True):
        import random

        from ninshubur.config import load_config
        from ninshubur.db import connect
        from ninshubur.fetch import Fetcher
        from ninshubur.ingest import Ingestor
        from ninshubur.policy import Policy
        from ninshubur.schedule import Scheduler

        self.home = home
        self.clock = clock or _Clock()
        self.seen = Seen()
        self.policy = Policy.load(home)
        self.cfg = load_config(home, policy=self.policy)
        self.conn = connect(home)
        if admit:
            admit_sources(self.conn, self.cfg)
        self.fetcher = Fetcher(self.conn, self.policy, self.cfg, home, transport=make_transport(routes, self.seen),
                               sleep=self.clock.sleep, now=self.clock.now, resolve=public_resolver)
        self.ingestor = Ingestor(self.conn, self.policy, self.cfg, home, now=self.clock.now)
        self.scheduler = Scheduler(self.conn, self.policy, self.cfg, home, self.fetcher, self.ingestor,
                                   now=self.clock.now, rng=random.Random(1))

    def run_once(self, **kw):
        import asyncio
        return asyncio.run(self.scheduler.run_once(**kw))

    def source(self, name: str) -> dict:
        return self.ingestor.source(name)


class _Clock:
    def __init__(self, t: float = NOW):
        self.t = t
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s

    def advance(self, s: float) -> None:
        self.t += s


def grep_home(home: Path, needle: str) -> list[str]:
    """Every file under home (db, wal, logs, feeds) that contains the needle."""
    hits = []
    for p in home.rglob("*"):
        if p.is_file():
            try:
                if needle.encode("utf-8") in p.read_bytes():
                    hits.append(p.relative_to(home).as_posix())
            except OSError:
                pass
    return hits
