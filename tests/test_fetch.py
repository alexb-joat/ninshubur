# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
from __future__ import annotations

import asyncio
import errno
import gzip
import json
import os
import re
import stat
from pathlib import Path

import httpx
import pytest

from ninshubur.adapters.base import AdapterSpec, FetchPlan
from ninshubur.config import SourceConfig, load_config
from ninshubur.db import connect, rows
from ninshubur.fetch import Fetcher, RobotsCache
from ninshubur.logs import read_jsonl
from ninshubur.policy import Policy
from tests.conftest import NOW, Seen, make_transport, public_resolver, write_config

HOST = "api.example"
SPEC = AdapterSpec(name="t", kind="events", hosts=frozenset({HOST}), schema="confs_tech.v1", schemas=("confs_tech.v1",),
                   expected_content_type="application/json", base_interval_s=60, max_interval_s=600, default_tier=1,
                   legal_basis="public_business_info", questions=("q?",))
LICENSED = AdapterSpec(name="lic", kind="people_company", hosts=frozenset({HOST}), schema="confs_tech.v1",
                       expected_content_type="application/json", base_interval_s=60, max_interval_s=600, default_tier=0,
                       legal_basis="licensed", needs_key_env="LIC_KEY", questions=("q?",))
SRC = SourceConfig(name="t-src", adapter="t", trust={"expected_content_type": "application/json"})


class Clock:
    def __init__(self, t: float = NOW):
        self.t = t
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


def make(home: Path, policy: Policy, routes: dict, seen: Seen | None = None, clock: Clock | None = None, resolve=None):
    clock = clock or Clock()
    conn = connect(home)
    cfg = load_config(home, policy=policy)
    seen = seen or Seen()
    f = Fetcher(conn, policy, cfg, home, transport=make_transport(routes, seen), sleep=clock.sleep, now=clock.now,
                resolve=resolve or public_resolver)
    return f, conn, seen, clock


def run(coro):
    return asyncio.run(coro)


def test_basic_fetch_records_state_and_logs(home, policy):
    routes = {(HOST, "/robots.txt"): {"body": "User-agent: *\nAllow: /\n", "headers": {"Content-Type": "text/plain"}},
              (HOST, "/x.json"): {"body": [{"a": 1}], "etag": '"v1"'}}
    f, conn, seen, clock = make(home, policy, routes)
    plan = FetchPlan(url=f"https://{HOST}/x.json", key="t:x")
    r = run(f.fetch(plan, SRC, SPEC))
    assert r.ok and r.changed and r.status == 200 and r.json() == [{"a": 1}]
    r2 = run(f.fetch(plan, SRC, SPEC))
    assert r2.status == 304 and r2.unchanged and not r2.changed
    st = rows(conn, "SELECT * FROM fetch_state")
    assert len(st) == 1 and st[0]["etag"] == '"v1"' and st[0]["size"] > 0
    assert [c[1] for c in seen.calls] == ["/robots.txt", "/x.json", "/x.json"]
    log = read_jsonl(home / "logs" / "fetch.jsonl")
    assert [rec["status"] for rec in log] == [200, 304] and log[1]["conditional"] is True
    assert "ts" in log[0] and set(log[0]) >= {"source", "url", "status", "bytes", "changed", "duration_ms", "conditional", "boosted", "error"}
    if os.name == "posix":
        assert stat.S_IMODE((home / "logs" / "fetch.jsonl").stat().st_mode) == 0o600
        assert stat.S_IMODE((home / "ninshubur.db").stat().st_mode) == 0o600
    fetches = rows(conn, "SELECT * FROM fetches ORDER BY id")
    assert [x["changed"] for x in fetches] == [1, 0]
    assert rows(conn, "SELECT SUM(amount) AS s FROM budget_ledger WHERE kind='bytes'")[0]["s"] > 0


def test_unchanged_body_without_etag_is_hash_detected(home, policy):
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x.json"): {"body": {"k": "same"}}}
    f, conn, seen, _ = make(home, policy, routes)
    plan = FetchPlan(url=f"https://{HOST}/x.json", key="t:x")
    assert run(f.fetch(plan, SRC, SPEC)).changed is True
    assert run(f.fetch(plan, SRC, SPEC)).changed is False


@pytest.mark.parametrize("url,code", [
    ("https://other.example/x", "host_not_in_spec"),
    ("http://api.example/x", "url_not_https"),
    ("https://www.linkedin.com/x", "host_denied"),
    ("https://user:pw@api.example/x", "url_userinfo"),
])
def test_policy_refusals_never_touch_the_network(home, policy, url, code):
    f, conn, seen, _ = make(home, policy, {(HOST, "*"): {"body": {}}})
    spec = SPEC if "linkedin" not in url else AdapterSpec(**{**SPEC.__dict__, "hosts": frozenset({"www.linkedin.com"})})
    r = run(f.fetch(FetchPlan(url=url, key="k"), SRC, spec))
    assert r.error == f"refused:{code}" and r.status is None
    assert seen.calls == []
    pol = read_jsonl(home / "logs" / "policy.jsonl")
    assert pol[-1]["event"] == "refused_fetch" and pol[-1]["code"] == code


def test_health_and_review_gate(home, policy):
    f, conn, seen, _ = make(home, policy, {(HOST, "*"): {"body": {}}})
    plan = FetchPlan(url=f"https://{HOST}/x", key="k")
    assert run(f.fetch(plan, SRC, SPEC, health="quarantined")).error == "refused:source_health"
    assert run(f.fetch(plan, SRC, SPEC, review_due_at=NOW - 10)).error == "refused:review_overdue"
    assert seen.calls == []


def test_credential_header_only_for_licensed(home, policy):
    f, conn, seen, _ = make(home, policy, {(HOST, "*"): {"body": {}}})
    plan = FetchPlan(url=f"https://{HOST}/x", key="k", headers=(("Authorization", "Bearer x"),))
    assert run(f.fetch(plan, SRC, SPEC)).error == "refused:credential_header"
    assert seen.calls == []
    r = run(f.fetch(plan, SRC, LICENSED))
    assert r.status == 200 and seen.calls[-1][3] is True


def test_off_host_redirect_is_integrity(home, policy):
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/go"): {"status": 302, "headers": {"Location": "https://evil.example/landing"}, "body": ""},
              ("evil.example", "*"): {"body": "should never be reached"}}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/go", key="k"), SRC, SPEC))
    assert [x.code for x in r.findings] == ["off_host_redirect"] and r.findings[0].severity == "integrity"
    assert "evil.example" not in seen.hosts()


def test_same_host_https_redirect_followed_within_hops(home, policy):
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/a"): {"status": 301, "headers": {"Location": "/b"}, "body": ""},
              (HOST, "/b"): {"status": 301, "headers": {"Location": f"https://{HOST}/c"}, "body": ""},
              (HOST, "/c"): {"body": {"done": True}}}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/a", key="k"), SRC, SPEC))
    assert r.ok and r.json() == {"done": True} and r.final_url.endswith("/c")
    routes[(HOST, "/c")] = {"status": 301, "headers": {"Location": "/d"}, "body": ""}
    routes[(HOST, "/d")] = {"body": {}}
    f2, *_ = make(home, policy, routes)
    r = run(f2.fetch(FetchPlan(url=f"https://{HOST}/a", key="k2"), SRC, SPEC))
    assert [x.code for x in r.findings] == ["off_host_redirect"]  # too many hops
    routes[(HOST, "/a")] = {"status": 301, "headers": {"Location": f"http://{HOST}/b"}, "body": ""}
    f3, *_ = make(home, policy, routes)
    r = run(f3.fetch(FetchPlan(url=f"https://{HOST}/a", key="k3"), SRC, SPEC))
    assert [x.code for x in r.findings] == ["off_host_redirect"]  # downgrade to http


def test_size_cap_streams_and_aborts(home, policy):
    big = b'["' + b"x" * 3_000_000 + b'"]'
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/big"): lambda req: httpx.Response(200, content=big, headers={"Content-Type": "application/json"}),
              (HOST, "/declared"): {"body": b"{}", "headers": {"Content-Length": "9000000"}}}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/big", key="k", max_bytes=2_000_000), SRC, SPEC))
    assert [x.code for x in r.findings] == ["body_too_large"] and len(r.body) == 0
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/declared", key="k2"), SRC, SPEC))
    assert [x.code for x in r.findings] == ["body_too_large"]
    assert rows(conn, "SELECT * FROM fetch_state") == []  # nothing marked good


def test_a_body_that_declares_no_length_is_cut_off_at_the_cap(home, policy):
    """httpx sets Content-Length for a body given whole, which the declared-size check refuses before reading; a
    chunked answer declares nothing, so only the streaming cap stops it, a chunk past the limit, not at the end."""
    sent = {"chunks": 0}

    async def endless():
        for _ in range(1000):  # 64 MB if read to the end
            sent["chunks"] += 1
            yield b"x" * 65_536

    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/chunked"): lambda req: httpx.Response(200, content=endless(), headers={"Content-Type": "application/json"})}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/chunked", key="k", max_bytes=1_000_000), SRC, SPEC))
    assert [x.code for x in r.findings] == ["body_too_large"] and len(r.body) == 0
    assert sent["chunks"] <= 17  # 1 MB is 15.3 chunks: it stopped within one chunk of the cap
    assert rows(conn, "SELECT * FROM fetch_state") == []


def test_decompression_bomb_guard(home, policy):
    payload = gzip.compress(b"0" * 20_000_000)  # ~20 KB compressed -> 20 MB
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/bomb"): lambda req: httpx.Response(200, content=payload,
                                                          headers={"Content-Type": "application/json", "Content-Encoding": "gzip"})}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/bomb", key="k", max_bytes=8_000_000), SRC, SPEC))
    assert {x.code for x in r.findings} & {"decompression_bomb", "body_too_large"}
    assert r.findings[0].severity == "integrity"


def test_content_type_mismatch_and_binary(home, policy):
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/html"): {"body": "<html>hi</html>", "headers": {"Content-Type": "text/html"}},
              (HOST, "/bin"): {"body": b"MZ\x90\x00binary", "headers": {"Content-Type": "application/json"}}}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/html", key="k"), SRC, SPEC))
    assert "content_type_mismatch" in [x.code for x in r.findings]
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/bin", key="k2"), SRC, SPEC))
    assert "binary_magic" in [x.code for x in r.findings]


def test_robots_disallow_and_crawl_delay(home, policy):
    routes = {(HOST, "/robots.txt"): {"body": "User-agent: *\nDisallow: /private\nCrawl-delay: 5\n",
                                      "headers": {"Content-Type": "text/plain"}},
              (HOST, "/private/x"): {"body": {}}, (HOST, "/public"): {"body": {}}}
    f, conn, seen, clock = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/private/x", key="k"), SRC, SPEC))
    assert r.error == "refused:robots_disallow" and [c[1] for c in seen.calls] == ["/robots.txt"]
    run(f.fetch(FetchPlan(url=f"https://{HOST}/public", key="k2"), SRC, SPEC))
    run(f.fetch(FetchPlan(url=f"https://{HOST}/public", key="k2"), SRC, SPEC))
    assert [c[1] for c in seen.calls].count("/robots.txt") == 1  # cached
    assert any(s >= 5.0 for s in clock.sleeps)  # crawl-delay honoured between requests
    assert rows(conn, "SELECT crawl_delay FROM robots")[0]["crawl_delay"] == 5.0


def test_robots_403_means_no_robots_allowed():
    assert RobotsCache.evaluate("", 403, "https://h/x") == (False, None)
    assert RobotsCache.evaluate("", 404, "https://h/x") == (True, None)
    assert RobotsCache.evaluate("", 503, "https://h/x") == (False, None)  # unreachable: RFC 9309 2.3.1.4
    assert RobotsCache.evaluate("", None, "https://h/x") == (False, None)  # network error
    allowed, delay = RobotsCache.evaluate("User-agent: Ninshubur\nDisallow: /\nUser-agent: *\nAllow: /", 200,
                                          "https://h/x")
    assert allowed is False


def _src(**trust_over) -> SourceConfig:
    return SourceConfig(name="t-src", adapter="t", trust={"expected_content_type": "application/json", **trust_over})


def test_robots_401_passes_only_with_the_exact_reviewed_status(home, policy):
    routes = {(HOST, "/robots.txt"): {"status": 401, "body": "Unauthorized"}, (HOST, "/x"): {"body": {"jobs": []}}}
    f, conn, seen, clock = make(home, policy, routes)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), _src(), SPEC)).error == "refused:robots_disallow"
    wrong = _src(robots_reviewed_status=403)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), wrong, SPEC)).error == "refused:robots_disallow"
    reviewed = _src(robots_reviewed_status=401)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), reviewed, SPEC)).ok
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k2"), reviewed, SPEC)).ok
    events = [e for e in read_jsonl(home / "logs" / "policy.jsonl") if e["event"] == "robots_reviewed_exception"]
    assert len(events) == 1 and events[0]["host"] == HOST and events[0]["status"] == 401  # logged once, visible


def test_robots_exception_never_covers_a_host_outside_the_adapters_fixed_hosts(home, policy):
    """An adapter whose hosts arrive at run time (event sites) gets no exception: nobody reviewed those hosts."""
    other = "events.example"
    routes = {(other, "/robots.txt"): {"status": 401, "body": ""}, (other, "/x"): {"body": {}}}
    f, conn, seen, clock = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{other}/x", key="k"), _src(robots_reviewed_status=401), SPEC, extra_hosts=[other]))
    assert r.error == "refused:robots_disallow" and "/x" not in [c[1] for c in seen.calls]
    reason = [e for e in read_jsonl(home / "logs" / "policy.jsonl") if e["event"] == "refused_fetch"][-1]["reason"]
    assert "robots_reviewed_status" not in reason  # the fix is not offered where it cannot apply


@pytest.mark.parametrize("robots", [{"status": 503, "body": ""},
                                    {"body": "User-agent: *\nDisallow: /\n", "headers": {"Content-Type": "text/plain"}}])
def test_robots_exception_never_covers_an_unreachable_or_a_real_robots_txt(home, policy, robots):
    routes = {(HOST, "/robots.txt"): robots, (HOST, "/x"): {"body": {}}}
    f, conn, seen, clock = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), _src(robots_reviewed_status=401), SPEC))
    assert r.error in ("refused:robots_unreachable", "refused:robots_disallow") and "/x" not in [c[1] for c in seen.calls]


@pytest.mark.parametrize("value, ok", [(401, True), (403, True), ("401", True), (404, False), (503, False), ("yes", False)])
def test_config_accepts_only_401_or_403_as_a_reviewed_robots_status(home, policy, value, ok):
    from ninshubur.config import ConfigError
    from tests.conftest import trust, write_config
    write_config(home, {"x": {"adapter": "greenhouse", "params": {"boards": ["acme"]},
                              "trust": trust(0, "greenhouse_jobs.v1", robots_reviewed_status=value)}})
    if ok:
        assert load_config(home, policy=policy).sources["x"].robots_reviewed_status == int(value)
    else:
        with pytest.raises(ConfigError, match="robots_reviewed_status"):
            load_config(home, policy=policy)


def test_per_host_pacing(home, policy):
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x"): {"body": {}}}
    f, conn, seen, clock = make(home, policy, routes)
    for i in range(3):
        run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key=f"k{i}"), SRC, SPEC))
    assert len(clock.sleeps) >= 3 and all(s >= 1.0 for s in clock.sleeps)


def test_retry_after_and_circuit_breaker(home, policy):
    calls = {"n": 0}

    def flaky(req):
        calls["n"] += 1
        return httpx.Response(503, headers={"Retry-After": "120", "Content-Type": "application/json"}, content=b"{}")

    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x"): flaky}
    f, conn, seen, clock = make(home, policy, routes)
    plan = FetchPlan(url=f"https://{HOST}/x", key="k")
    run(f.fetch(plan, SRC, SPEC))
    t_before = clock.t
    run(f.fetch(plan, SRC, SPEC))
    assert clock.t - t_before >= 120  # Retry-After honoured
    for _ in range(3):
        run(f.fetch(plan, SRC, SPEC))
    r = run(f.fetch(plan, SRC, SPEC))
    assert r.error == "refused:circuit_open"
    assert calls["n"] == 5


def test_byte_budget_gate(home, policy):
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x"): {"body": {"a": "b" * 1000}}}
    f, conn, seen, _ = make(home, policy, routes)
    f.daily_bytes = 500
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k1"), SRC, SPEC)).ok
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k2"), SRC, SPEC))
    assert r.error == "refused:byte_budget"


def test_unknown_host_in_transport_is_599(home, policy):
    """The mock answers 599 for anything unrouted, so a stray fetch cannot pass silently."""
    f, conn, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404, "body": ""}})
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC))
    assert r.status == 599 and not r.ok


@pytest.mark.parametrize("addr", ["127.0.0.1", "10.0.0.5", "192.168.1.9", "172.16.0.1", "169.254.169.254", "100.64.0.1", "::1", "fd00::1",
                                  "::ffff:10.0.0.5", "0.0.0.0", "10.255.255.254", "::ffff:127.0.0.1", "64:ff9b::7f00:1",
                                  "64:ff9b::a9fe:a9fe", "64:ff9b:1::1", "2002:7f00:1::1", "2001:0:4136:e378:8000:63bf:3fff:fdd2",
                                  "fec0::1", "::7f00:1", "192.0.0.8", "198.18.0.1", "fe80::1%eth0"])
def test_private_addresses_are_never_contacted(home, policy, addr):
    f, conn, seen, _ = make(home, policy, {(HOST, "*"): {"body": {}}}, resolve=lambda h: [addr])
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC))
    assert r.error == "refused:private_address" and seen.calls == []
    assert read_jsonl(home / "logs" / "policy.jsonl")[-1]["code"] == "private_address"


def test_public_address_and_resolver_failure(home, policy):
    f, conn, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x"): {"body": {}}},
                            resolve=lambda h: ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"])
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC)).status == 200
    f2, conn2, seen2, _ = make(home, policy, {(HOST, "/x"): {"body": {}}}, resolve=lambda h: (_ for _ in ()).throw(OSError("dns down")))
    r = run(f2.fetch(FetchPlan(url=f"https://{HOST}/x", key="k2"), SRC, SPEC))
    assert r.error == "NameNotResolved" and seen2.calls == []  # unresolvable fails closed: nothing is sent anywhere
    assert "did not resolve" in r.error_detail


def test_connection_goes_to_the_checked_address_with_the_name_kept_for_tls(home, policy):
    got = {}

    def page(request):
        got.update(addr=request.url.host, sni=request.extensions.get("sni_hostname"), host=request.headers.get("host"))
        return httpx.Response(200, json={})
    f, conn, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x"): page},
                            resolve=lambda h: ["2606:2800:220:1:248:1893:25c8:1946", "93.184.216.34"])
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC)).status == 200
    assert got == {"addr": "93.184.216.34", "sni": HOST, "host": HOST}  # v4 first; certificate checked against HOST
    f6, _, seen6, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x"): page},
                           resolve=lambda h: ["2606:2800:220:1:248:1893:25c8:1946"])
    assert run(f6.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC)).status == 200
    assert got["addr"] == "2606:2800:220:1:248:1893:25c8:1946" and got["sni"] == HOST


V4, V4B, V6 = "93.184.216.34", "93.184.216.35", "2606:2800:220:1:248:1893:25c8:1946"


def refuse_on(*addrs: str, then=lambda request: httpx.Response(200, json={})):
    """A route whose connection is refused on ``addrs`` (the way httpcore reports it) and answered elsewhere."""
    def page(request):
        if request.url.host in addrs:
            try:
                raise OSError(111, "Connection refused")
            except OSError as e:
                raise httpx.ConnectError("All connection attempts failed") from e
        return then(request)
    return page


def test_a_refused_ipv4_falls_back_to_ipv6(home, policy):
    f, _, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x"): refuse_on(V4)},
                         resolve=lambda h: [V6, V4])
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC))
    assert r.status == 200 and seen.addresses[-2:] == [V4, V6]


def test_two_refusals_end_the_request_with_the_real_cause(home, policy):
    """Two tries at most, both at checked addresses: a third answer is never contacted, and the error names the
    socket's reason, not httpx's wrapper."""
    f, _, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404, "body": ""},
                                        (HOST, "/x"): refuse_on(V4, V4B, V6)}, resolve=lambda h: [V6, V4B, V4])
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC))
    assert r.error == "ConnectError" and r.error_detail == "[Errno 111] Connection refused"
    assert [a for p, a in zip([c[1] for c in seen.calls], seen.addresses, strict=True) if p == "/x"] == [V4B, V4]  # IPv4 first, in answer order; V6 untried


def test_an_error_after_the_request_was_sent_is_not_retried_elsewhere(home, policy):
    """Only a failed connect moves on to the next address. A timeout after the request went out could mean the
    server got it, so a second address would send it twice."""
    def slow(request):
        raise httpx.ReadTimeout("timed out", request=request)
    f, _, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x"): slow},
                         resolve=lambda h: [V4, V6])
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC))
    assert r.error == "ReadTimeout" and [c[1] for c in seen.calls].count("/x") == 1


def test_ipv6_fallback_on_real_sockets():
    """The same fallback through httpx's own transport and real loopback sockets: 127.0.0.1 refuses, the bracketed
    IPv6 literal reaches the listener on [::1], and the Host header still names the site. Only the scheme and port
    are rewritten under the pinned transport (TLS on 443 needs root and a certificate)."""
    import socket

    from ninshubur.fetch import PinnedTransport
    try:
        with socket.socket(socket.AF_INET6) as s:
            s.bind(("::1", 0))
    except OSError:
        pytest.skip("no IPv6 loopback on this machine")

    class ToPort(httpx.AsyncBaseTransport):
        def __init__(self, port: int):
            self.port, self.inner = port, httpx.AsyncHTTPTransport(retries=0)

        async def handle_async_request(self, request):
            url = request.url.copy_with(scheme="http", port=self.port)
            return await self.inner.handle_async_request(
                httpx.Request(request.method, url, headers=request.headers, extensions=request.extensions))

    async def go():
        got = []

        async def answer(reader, writer):
            head = (await reader.readuntil(b"\r\n\r\n")).decode()
            got.append((writer.get_extra_info("sockname")[0], head.split("\r\n")))
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(answer, "::1", 0)
        port = server.sockets[0].getsockname()[1]
        with socket.socket() as probe:  # the test needs 127.0.0.1 on that port to refuse
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                pytest.skip("something listens on 127.0.0.1 at the test port")
        async with server:
            t = PinnedTransport(ToPort(port), lambda name: ["127.0.0.1", "::1"])
            resp = await t.handle_async_request(httpx.Request("GET", f"https://{HOST}/x"))
            body = await resp.aread()
            await t.aclose()
        return resp.status_code, body, got

    status, body, got = run(go())
    assert (status, body) == (200, b"ok")
    [(addr, lines)] = got
    assert addr == "::1" and lines[0] == "GET /x HTTP/1.1" and f"Host: {HOST}" in lines


def test_dns_rebinding_cannot_swap_the_address_after_the_check(home, policy):
    """The name answers public, then private. The check and the connection share one answer, so every request goes
    to the public address, and once the answer expires the private one is refused before anything is sent."""
    answers = iter([["93.184.216.34"], ["127.0.0.1"], ["127.0.0.1"]])
    clock = Clock()
    f, conn, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "*"): {"body": {}}},
                            clock=clock, resolve=lambda h: next(answers))
    for i in range(3):
        assert run(f.fetch(FetchPlan(url=f"https://{HOST}/p{i}", key=f"k{i}"), SRC, SPEC)).ok
    assert set(seen.addresses) == {"93.184.216.34"}
    clock.t += 601
    before = len(seen.calls)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/late", key="late"), SRC, SPEC)).error == "refused:private_address"
    assert len(seen.calls) == before


def test_pinned_transport_refuses_what_the_check_would_refuse(home, policy):
    from ninshubur.fetch import AddressRefused, PinnedTransport
    sent = []
    inner = httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(200))
    f, *_ = make(home, policy, {}, resolve=lambda h: ["10.0.0.5"])
    t = PinnedTransport(inner, f._pinned)
    for url in (f"https://{HOST}/", f"http://{HOST}/", f"https://{HOST}:22/"):
        with pytest.raises(AddressRefused):
            run(t.handle_async_request(httpx.Request("GET", url)))
    assert sent == []
    assert read_jsonl(home / "logs" / "policy.jsonl")[-1]["event"] == "address_refused"


# Services on this machine (and the planned `ninshubur serve`): every way of naming them stays refused, so a later
# "allow localhost" change fails here, loudly, before it can let a crawled link reach one of them.
LOCAL_SERVICES = {"ollama": 11434, "trioditis": 8787, "lunete": 8788, "default-https": 443}


@pytest.mark.parametrize("name,port", sorted(LOCAL_SERVICES.items()))
def test_local_services_are_never_contacted(home, policy, name, port):
    hosts = frozenset({"localhost", "127.0.0.1", "::1", "[::1]", "loopback.example"})
    spec = AdapterSpec(name="t", kind="events", hosts=hosts, schema="confs_tech.v1", schemas=("confs_tech.v1",),
                       expected_content_type="application/json", base_interval_s=60, max_interval_s=600, default_tier=1,
                       legal_basis="public_business_info", questions=("q?",))
    f, conn, seen, _ = make(home, policy, {}, resolve=lambda h: ["127.0.0.1"])
    for url in (f"https://localhost:{port}/", f"http://localhost:{port}/", f"https://127.0.0.1:{port}/",
                f"http://127.0.0.1:{port}/", f"https://[::1]:{port}/", f"https://loopback.example:{port}/"):
        r = run(f.fetch(FetchPlan(url=url, key="k"), SRC, spec))
        assert (r.error or "").startswith("refused:"), (name, url, r.error)
    assert seen.calls == []


def test_is_public_address():
    from ninshubur.fetch import is_public_address
    assert is_public_address("93.184.216.34") and is_public_address("2606:2800:220:1:248:1893:25c8:1946")
    assert not is_public_address("10.1.2.3") and not is_public_address("fe80::1") and not is_public_address("not-an-ip")


def test_www_twin_redirect_is_followed_but_other_subdomains_are_not(home, policy):
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}, ("www." + HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/a"): {"status": 308, "headers": {"Location": f"https://www.{HOST}/a"}, "body": ""},
              ("www." + HOST, "/a"): {"body": {"twin": True}},
              (HOST, "/b"): {"status": 301, "headers": {"Location": f"https://cdn.{HOST}/b"}, "body": ""},
              ("cdn." + HOST, "*"): {"body": {"never": True}}}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/a", key="k"), SRC, SPEC))
    assert r.ok and r.json() == {"twin": True} and r.final_url == f"https://www.{HOST}/a"
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/b", key="k2"), SRC, SPEC))
    assert [x.code for x in r.findings] == ["off_host_redirect"] and "cdn." + HOST not in seen.hosts()


def test_network_errors_log_their_underlying_reason(home, policy):
    def unreachable(req):
        try:
            raise OSError(101, "Network is unreachable")
        except OSError as e:
            raise httpx.ConnectError("All connection attempts failed") from e

    f, conn, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x"): unreachable})
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC))
    assert r.error == "ConnectError" and r.error_detail == "[Errno 101] Network is unreachable"
    assert read_jsonl(home / "logs" / "fetch.jsonl")[-1]["detail"] == "[Errno 101] Network is unreachable"


def test_a_real_connect_error_names_the_socket_reason():
    """httpcore's pool re-raises a failed connect ``from None``, which hides the socket error from ``__cause__``
    but leaves it in ``__context__``. A hand-built chain (above) can't show that; a refused loopback port can."""
    import socket

    from ninshubur.fetch import root_cause
    with socket.socket() as s:  # a port nothing listens on: bind, note it, close
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    async def go():
        t = httpx.AsyncHTTPTransport(retries=0)
        try:
            await t.handle_async_request(httpx.Request("GET", f"http://127.0.0.1:{port}/"))
        except httpx.ConnectError as e:
            return root_cause(e)
        finally:
            await t.aclose()
    detail = run(go())
    # the socket's own words: "[Errno 111] ..." on Linux, 61 on macOS, "[Errno 10061] ..." or "[WinError 1225] ..." on Windows
    assert re.match(r"\[(Errno|WinError) \d+\] ", detail) and "All connection attempts failed" not in detail
    if os.name == "posix":
        assert detail.startswith(f"[Errno {errno.ECONNREFUSED}] ")


def test_reachable_needs_an_address_and_a_route(monkeypatch):
    from ninshubur import fetch
    monkeypatch.setattr(fetch, "resolve_host", lambda h: [])
    assert fetch.reachable("example.org") is False  # no DNS answer: offline
    monkeypatch.setattr(fetch, "resolve_host", lambda h: ["127.0.0.1"])
    assert fetch.reachable("example.org") is True  # loopback always has a route, and a UDP connect sends nothing


def test_unreadable_robots_disallows_for_ten_minutes_not_a_day(home, policy):
    """A robots.txt lost to a network error used to be remembered for a day as "no robots.txt: everything allowed"."""
    state = {"robots": "down"}

    def robots(req):
        if state["robots"] == "down":
            raise httpx.ConnectError("[Errno -3] Temporary failure in name resolution")
        return httpx.Response(200, text="User-agent: *\nDisallow: /private\n", headers={"Content-Type": "text/plain"})

    f, conn, seen, clock = make(home, policy, {(HOST, "/robots.txt"): robots, (HOST, "/x"): {"body": {}}})
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC))
    assert r.error == "refused:robots_unreachable" and [c[1] for c in seen.calls] == ["/robots.txt"]
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC)).error == "refused:robots_unreachable"
    assert [c[1] for c in seen.calls] == ["/robots.txt"]  # not asked again within ten minutes
    state["robots"] = "up"
    clock.t += 601
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC)).ok
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/private/y", key="k2"), SRC, SPEC)).error == "refused:robots_disallow"


def test_failed_lookup_is_not_remembered_as_a_public_address(home, policy):
    answers = iter([[], ["10.0.0.5"]])  # DNS down, then back with a private address
    f, conn, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x"): {"body": {}}},
                            resolve=lambda h: next(answers))
    run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC))
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC))
    assert r.error == "refused:private_address"


def test_slow_drip_and_silent_servers_hit_the_total_deadline(home, policy):
    """One byte every 50 ms never trips a per-read timeout; the total deadline stops it, and the host's breaker counts it."""
    async def drip():
        while True:
            yield b"x"
            await asyncio.sleep(0.05)

    async def silent(request):
        await asyncio.sleep(30)
        return httpx.Response(200, json={})
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/drip"): lambda r: httpx.Response(200, content=drip(), headers={"Content-Type": "application/json"}),
              (HOST, "/silent"): silent}
    f, conn, seen, _ = make(home, policy, routes)
    f.deadline_s = 0.3
    import time as _t
    t0 = _t.monotonic()
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/drip", key="d"), SRC, SPEC))
    r2 = run(f.fetch(FetchPlan(url=f"https://{HOST}/silent", key="s"), SRC, SPEC))
    assert r.error == "DeadlineExceeded" and r2.error == "DeadlineExceeded" and _t.monotonic() - t0 < 3
    assert "0.3 s" in r.error_detail and len(f.gate.state(HOST).errors) == 2


def test_request_deadline_comes_from_policy_and_only_tightens(home, policy):
    from ninshubur.policy import merge_tightening
    f, *_ = make(home, policy, {})
    assert f.deadline_s == 20.0
    shipped = {"fetch": {"request_deadline_s": 20}}
    assert merge_tightening(shipped, {"fetch": {"request_deadline_s": 10}})[0]["fetch"]["request_deadline_s"] == 10
    merged, notes = merge_tightening(shipped, {"fetch": {"request_deadline_s": 600}})
    assert merged["fetch"]["request_deadline_s"] == 20 and "would loosen" in notes[0]


def test_sources_sharing_a_fetcher_take_turns_on_a_host(home, policy):
    """Four sources fetching one host at once: one request in flight at a time, each start a full gap after the last."""
    flight = {"now": 0, "max": 0}
    clock = Clock()
    starts: list[float] = []

    async def page(request):
        starts.append(clock.t)
        flight["now"] += 1
        flight["max"] = max(flight["max"], flight["now"])
        await asyncio.sleep(0.01)
        flight["now"] -= 1
        return httpx.Response(200, json={})
    f, conn, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "*"): page}, clock=clock)
    run(f.fetch(FetchPlan(url=f"https://{HOST}/warm", key="w"), SRC, SPEC))  # robots.txt cached first

    async def four():
        return await asyncio.gather(*(f.fetch(FetchPlan(url=f"https://{HOST}/p{i}", key=f"k{i}"), SRC, SPEC) for i in range(4)))
    assert all(r.ok for r in run(four()))
    gaps = [b - a for a, b in zip(starts, starts[1:], strict=False)]
    assert flight["max"] == 1 and min(gaps) >= f.gate.min_gap - 1e-9


def test_gzip_is_decoded_in_bounded_steps():
    """A 1000x gzip chunk never decodes in one piece: no step is larger than DECODE_STEP."""
    from ninshubur.fetch import DECODE_STEP, BoundedDecoder
    payload = gzip.compress(b"0" * 20_000_000)
    d = BoundedDecoder("gzip")
    sizes = [len(x) for x in d.steps(payload)]
    assert max(sizes) <= DECODE_STEP and sum(sizes) == 20_000_000
    assert b"".join(BoundedDecoder("identity").steps(b"abc")) == b"abc" and list(BoundedDecoder(None).steps(b"")) == []


def test_bomb_stops_within_one_step_of_the_cap(home, policy):
    payload = gzip.compress(b"0" * 50_000_000)  # about 50 KB on the wire
    held = {}

    def bomb(request):
        return httpx.Response(200, content=payload, headers={"Content-Type": "application/json", "Content-Encoding": "gzip"})
    f, conn, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/bomb"): bomb})
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/bomb", key="k", max_bytes=1_000_000), SRC, SPEC))
    held["codes"] = {x.code for x in r.findings}
    assert held["codes"] & {"decompression_bomb", "body_too_large"} and r.body == b""


def wire(raw: bytes, encoding: str) -> httpx.Response:
    """Bytes exactly as sent, with a Content-Encoding httpx must not decode on the test's side."""
    return httpx.Response(200, headers={"Content-Type": "application/json", "Content-Encoding": encoding},
                          stream=httpx.ByteStream(raw))


@pytest.mark.parametrize("enc", ["br", "zstd", "deflate", "gzip, gzip", "compress"])
def test_encodings_never_asked_for_are_refused_unread(home, policy, enc):
    f, conn, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404, "body": ""},
                                           (HOST, "/x"): lambda r: wire(b'{"a": 1}', enc)})
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC))
    assert [x.code for x in r.findings] == ["unsupported_encoding"] and not r.ok


def test_gzip_body_round_trips_and_corrupt_gzip_is_a_finding(home, policy):
    good = gzip.compress(b'{"a": 1}')
    f, conn, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404, "body": ""},
                                           (HOST, "/g"): lambda r: wire(good, "gzip"),
                                           (HOST, "/bad"): lambda r: wire(b"\x1f\x8b\x08garbage" * 4, "gzip")})
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/g", key="g"), SRC, SPEC)).body == b'{"a": 1}'
    assert "bad_encoding" in {x.code for x in run(f.fetch(FetchPlan(url=f"https://{HOST}/bad", key="b"), SRC, SPEC)).findings}


def test_wrong_content_type_is_refused_before_the_body_is_read(home, policy):
    """An executable (or a 2 GB video) announced in the headers is never downloaded: the type is checked first."""
    pulled = {"bytes": 0}

    async def endless():
        while True:
            pulled["bytes"] += 65536
            yield b"MZ" + b"\0" * 65534

    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/x"): lambda r: httpx.Response(200, headers={"Content-Type": "application/octet-stream"}, content=endless())}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC))
    assert [x.code for x in r.findings] == ["content_type_mismatch"] and r.body == b"" and pulled["bytes"] == 0


WWW = "www." + HOST


def test_robots_redirect_to_the_www_twin_is_followed_and_its_rules_apply(home, policy):
    routes = {(HOST, "/robots.txt"): {"status": 301, "headers": {"Location": f"https://{WWW}/robots.txt"}, "body": ""},
              (WWW, "/robots.txt"): {"body": "User-agent: *\nDisallow: /private\n", "headers": {"Content-Type": "text/plain"}},
              (HOST, "*"): {"body": {}}}
    f, conn, seen, _ = make(home, policy, routes)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/ok", key="a"), SRC, SPEC)).ok
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/private/x", key="b"), SRC, SPEC)).error == "refused:robots_disallow"


@pytest.mark.parametrize("hops,target", [(1, "https://elsewhere.example/robots.txt"), (6, None)])
def test_robots_redirect_off_site_or_past_five_hops_closes_the_host(home, policy, hops, target):
    routes = {(HOST, "*"): {"body": {}}}
    for i in range(hops):
        nxt = target if (target and i == hops - 1) else f"https://{HOST}/robots{i + 1}.txt"
        routes[(HOST, "/robots.txt" if i == 0 else f"/robots{i}.txt")] = {"status": 302, "headers": {"Location": nxt}, "body": ""}
    if target is None:
        routes[(HOST, f"/robots{hops}.txt")] = {"body": "", "headers": {"Content-Type": "text/plain"}}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC))
    assert r.error == "refused:robots_unreachable" and "elsewhere.example" not in seen.hosts()
    assert [c[1] for c in seen.calls if c[1] == "/x"] == []
    assert any(e["event"] == "robots_redirect_refused" for e in read_jsonl(home / "logs" / "policy.jsonl"))


def test_robots_five_hops_are_still_followed(home, policy):
    routes = {(HOST, "*"): {"body": {}}}
    for i in range(5):
        routes[(HOST, "/robots.txt" if i == 0 else f"/robots{i}.txt")] = {
            "status": 307, "headers": {"Location": f"https://{HOST}/robots{i + 1}.txt"}, "body": ""}
    routes[(HOST, "/robots5.txt")] = {"body": "User-agent: *\nDisallow: /no\n", "headers": {"Content-Type": "text/plain"}}
    f, conn, seen, _ = make(home, policy, routes)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/yes", key="a"), SRC, SPEC)).ok
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/no", key="b"), SRC, SPEC)).error == "refused:robots_disallow"


def test_oversized_robots_is_parsed_up_to_500_kib_not_ignored(home, policy):
    """Over the cap used to mean "no rules" (allow everything). Now the first 500 KiB are parsed, to the last full line."""
    pad = "# padding line\n" * 40_000  # about 600 KB
    body = "User-agent: *\nDisallow: /early\n" + pad + "Disallow: /late\n"
    routes = {(HOST, "/robots.txt"): {"body": body, "headers": {"Content-Type": "text/plain"}}, (HOST, "*"): {"body": {}}}
    f, conn, seen, _ = make(home, policy, routes)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/early", key="a"), SRC, SPEC)).error == "refused:robots_disallow"
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/late", key="b"), SRC, SPEC)).ok  # past the limit: not read
    stored = conn.execute("SELECT body FROM robots WHERE host=?", (HOST,)).fetchone()["body"]
    assert len(stored.encode()) <= 512_000 and stored.endswith("\n")


@pytest.mark.parametrize("body,blocked", [
    ("User-agent: *\rDisallow: /early\r" + "# padding line\r" * 40_000, "refused:robots_disallow"),  # CR-only lines
    ("User-agent: * Disallow: /early " + "#" * 600_000, "refused:robots_unreachable"),  # no line break at all
], ids=["cr-only-lines", "no-line-break"])
def test_oversized_robots_without_a_newline_never_reads_as_no_rules(home, policy, body, blocked):
    """Cutting at the last "\\n" left nothing here, and an empty robots.txt allows everything."""
    routes = {(HOST, "/robots.txt"): {"body": body, "headers": {"Content-Type": "text/plain"}}, (HOST, "*"): {"body": {}}}
    f, conn, seen, _ = make(home, policy, routes)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/early", key="a"), SRC, SPEC)).error == blocked


def test_robots_bomb_closes_the_host(home, policy):
    payload = gzip.compress(b"#" * 60_000_000)

    async def on_the_wire():  # as a network delivers it: a few KB at a time
        for i in range(0, len(payload), 4096):
            yield payload[i:i + 4096]
    routes = {(HOST, "/robots.txt"): lambda r: httpx.Response(200, headers={"Content-Type": "text/plain", "Content-Encoding": "gzip"},
                                                              content=on_the_wire()),
              (HOST, "*"): {"body": {}}}
    f, conn, seen, _ = make(home, policy, routes)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC)).error == "refused:robots_unreachable"


def test_redirect_to_the_www_twin_obeys_the_twins_robots(home, policy):
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (WWW, "/robots.txt"): {"body": "User-agent: *\nDisallow: /a\n", "headers": {"Content-Type": "text/plain"}},
              (HOST, "/a"): {"status": 308, "headers": {"Location": f"https://{WWW}/a"}, "body": ""},
              (WWW, "/a"): {"body": {"twin": True}}}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/a", key="k"), SRC, SPEC))
    assert r.error == "refused:robots_disallow" and (WWW, "/a", "GET", False) not in seen.calls


def test_a_redirect_on_the_same_host_obeys_robots_for_its_target(home, policy):
    """Only the first URL used to be checked, so an allowed path could redirect into a disallowed one."""
    routes = {(HOST, "/robots.txt"): {"body": "User-agent: *\nDisallow: /private\n", "headers": {"Content-Type": "text/plain"}},
              (HOST, "/open"): {"status": 302, "headers": {"Location": "/private/x"}, "body": ""},
              (HOST, "/private/x"): {"body": {"secret": True}}}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/open", key="k"), SRC, SPEC))
    assert r.error == "refused:robots_disallow" and "/private/x" not in [c[1] for c in seen.calls]
    assert any(e["event"] == "refused_fetch" and e["url"].endswith("/private/x")
               for e in read_jsonl(home / "logs" / "policy.jsonl"))


def test_a_cached_redirect_from_an_older_version_is_asked_again_soon(home, policy):
    clock = Clock()
    f, conn, seen, _ = make(home, policy, {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "*"): {"body": {}}}, clock=clock)
    f.robots.store(HOST, "", 301, None)  # what the old code stored for a redirecting robots.txt (read as "no rules")
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC)).error == "refused:robots_unreachable"
    clock.t += 601
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC)).ok


@pytest.mark.parametrize("location", ["mailto:team@example.org", "tel:+15550100", "javascript:void(0)"])
def test_a_location_httpx_cannot_build_a_request_from_ends_the_fetch_not_the_run(home, policy, location):
    """Found 20 Nov: httpx raises InvalidURL, which is no HTTPError, for a Location like ``mailto:...``. It went
    through the fetcher uncaught, so one such header ended the whole run, and the explorer, which leaves an
    unrecorded URL queued, would have met it again on every run."""
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/go"): {"status": 302, "headers": {"Location": location}, "body": ""}}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/go", key="k"), SRC, SPEC))
    assert r.error == "InvalidURL" and not r.ok and r.body == b""
    assert [c[1] for c in seen.calls] == ["/robots.txt", "/go"]


def test_such_a_location_on_robots_txt_leaves_it_unreadable(home, policy):
    routes = {(HOST, "/robots.txt"): {"status": 301, "headers": {"Location": "mailto:team@example.org"}, "body": ""},
              (HOST, "/go"): {"body": {"never": True}}}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/go", key="k"), SRC, SPEC))
    assert r.error == "refused:robots_unreachable" and [c[1] for c in seen.calls] == ["/robots.txt"]


def test_robots_rules_for_ninshubur_apply_whatever_the_user_agent_adds(home, policy):
    write_config(home, sources={}, extra={"user_agent": "Ninshubur/9.9 (+https://example.org/my-team; contact: ops@example.org)"})
    sent = []

    def robots(request):
        sent.append(request.headers["user-agent"])
        return httpx.Response(200, text="User-agent: Ninshubur\nDisallow: /\n\nUser-agent: *\nAllow: /\n",
                              headers={"Content-Type": "text/plain"})
    routes = {(HOST, "/robots.txt"): robots, (HOST, "/x.json"): {"body": {"a": 1}}}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x.json", key="k"), SRC, SPEC))
    assert r.error == "refused:robots_disallow" and [c[1] for c in seen.calls] == ["/robots.txt"]
    assert sent == ["Ninshubur/9.9 (+https://example.org/my-team; contact: ops@example.org)"]
    run(f.aclose())


def readme_robots_block() -> str:
    """The robots.txt example in the README's "For site owners" section, as a site owner would paste it."""
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    section = readme.split("## For site owners", 1)[1].split("\n## ", 1)[0]
    blocks = re.findall(r"```\n(.*?)```", section, flags=re.S)
    assert len(blocks) == 1, "the section shows one robots.txt example"
    return blocks[0]


def test_the_readme_robots_block_shuts_ninshubur_out_within_a_day(home, policy):
    """The README tells a site owner to paste a block into robots.txt. The real robots code refuses every path under
    it, for the shipped User-Agent and for one an operator changed, and a newly added block applies at most a day
    after the last read of robots.txt."""
    block = readme_robots_block()
    assert block == "User-agent: Ninshubur\nDisallow: /\n"
    for path in ("/", "/x.json", "/events/2026?page=2"):
        assert RobotsCache.evaluate(block, 200, f"https://{HOST}{path}") == (False, None)

    write_config(home, sources={}, extra={"user_agent": "Ninshubur/9.9 (+https://example.org/my-team)"})
    state = {"body": ""}  # no rules yet
    routes = {(HOST, "/robots.txt"): lambda req: httpx.Response(200, text=state["body"], headers={"Content-Type": "text/plain"}),
              (HOST, "/x.json"): {"body": {"a": 1}}}
    f, conn, seen, clock = make(home, policy, routes)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x.json", key="k"), SRC, SPEC)).ok
    state["body"] = block  # the site owner adds the block
    clock.t += 86_400 + 1
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x.json", key="k2"), SRC, SPEC))
    assert r.error == "refused:robots_disallow"
    assert [c[1] for c in seen.calls] == ["/robots.txt", "/x.json", "/robots.txt"]  # read again, then nothing
    run(f.aclose())


# -- guardrail G3's reviewed path exception: one test per condition of the design, each failing that condition alone -----

TERMS = "https://api.example/terms-of-use"
STAR_NO_API = "User-agent: *\nDisallow: /api\nDisallow: /apiary\nDisallow: /other\n"
TEXT = {"Content-Type": "text/plain"}


def _psrc(*paths, name="t-src", **over) -> SourceConfig:
    """A source whose trust block records a reviewed path exception (the loader's checks are in test_config.py)."""
    return SourceConfig(name=name, adapter="t", trust={"expected_content_type": "application/json",
                        "robots_reviewed_paths": list(paths), "robots_reviewed_terms_url": TERMS, **over})


def _path_routes(robots=STAR_NO_API, extra=None):
    routes = {(HOST, "/robots.txt"): {"body": robots, "headers": TEXT}, (HOST, "/api/query"): {"body": {"jobs": []}},
              (HOST, "/api"): {"body": {"jobs": []}}, (HOST, "/apiary/x"): {"body": {}}, (HOST, "/other"): {"body": {}}}
    routes.update(extra or {})
    return routes


def _path_events(home):
    return [e for e in read_jsonl(home / "logs" / "policy.jsonl") if e["event"] == "robots_reviewed_path_exception"]


def _get(f, path, src, spec=SPEC, key="k", **kw):
    return run(f.fetch(FetchPlan(url=f"https://{HOST}{path}", key=key), src, spec, **kw))


def test_a_reviewed_path_is_requested_and_every_use_is_logged(home, policy):
    f, conn, seen, clock = make(home, policy, _path_routes())
    src = _psrc("/api")
    assert _get(f, "/api/query", src, key="a").ok and _get(f, "/api/query", src, key="b").ok and _get(f, "/api", src, key="c").ok
    assert [c[1] for c in seen.calls].count("/api/query") == 2
    events = _path_events(home)
    assert len(events) == 3  # one line per request the exception let through
    assert all(e["source"] == "t-src" and e["host"] == HOST and e["prefix"] == "/api" and e["terms_url"] == TERMS for e in events)
    assert _get(f, "/api/query", _src(), key="d").error == "refused:robots_disallow"  # a source without the fields: as before
    assert len(_path_events(home)) == 3


def test_the_live_robots_step_names_the_exception_that_let_a_request_through(home, policy):
    from ninshubur.live import HUB
    f, conn, seen, clock = make(home, policy, _path_routes())
    got: list[dict] = []
    sid = HUB.subscribe(got.append)
    try:
        assert _get(f, "/api/query", _psrc("/api"), key="a").ok
        assert _get(f, "/api/query", _src(), key="b").error == "refused:robots_disallow"
    finally:
        HUB.unsubscribe(sid)
    let_through, refused = [e for e in got if e["step"] == "robots"]
    assert let_through["verdict"] == "allowed"  # the verdict word stays; the reason says why it is not a plain one
    assert "reviewed exception for /api" in let_through["reason"] and TERMS in let_through["reason"]
    assert "disallows /api/query" in let_through["reason"]
    assert refused["verdict"] == "refused" and "reviewed exception" not in refused["reason"].split(";")[0]


def test_the_exception_covers_whole_path_segments_only(home, policy):
    f, conn, seen, clock = make(home, policy, _path_routes())
    src = _psrc("/api")
    assert _get(f, "/apiary/x", src).error == "refused:robots_disallow"  # /api is not a prefix of the segment /apiary
    assert _get(f, "/other", src).error == "refused:robots_disallow"  # another path the same robots.txt disallows
    assert "/apiary/x" not in [c[1] for c in seen.calls] and "/other" not in [c[1] for c in seen.calls]
    assert _path_events(home) == []


@pytest.mark.parametrize("path", ["/api/../other", "/api/./query", "/api//query", "/api/%2e%2e/other", "/api%2Fquery",
                                  "/api/%5cx", "/api/a;b"])
def test_a_path_that_only_looks_like_a_reviewed_prefix_is_refused(home, policy, path):
    routes = _path_routes()
    f, conn, seen, clock = make(home, policy, routes)
    robots = "User-agent: *\nDisallow: /\n"  # the whole host: every odd path below is disallowed, so only the prefix rule can save it
    f.robots.store(HOST, robots, 200, None)
    assert _get(f, path, _psrc("/api")).error == "refused:robots_disallow"
    assert _path_events(home) == [] and [c[1] for c in seen.calls] == []


def test_condition_2_a_host_outside_the_adapters_fixed_hosts_gets_no_exception(home, policy):
    other = "events.example"
    routes = {(other, "/robots.txt"): {"body": "User-agent: *\nDisallow: /api\n", "headers": TEXT}, (other, "/api/q"): {"body": {}}}
    f, conn, seen, clock = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{other}/api/q", key="k"), _psrc("/api"), SPEC, extra_hosts=[other]))
    assert r.error == "refused:robots_disallow" and "/api/q" not in [c[1] for c in seen.calls]
    reason = [e for e in read_jsonl(home / "logs" / "policy.jsonl") if e["event"] == "refused_fetch"][-1]["reason"]
    assert "robots_reviewed" not in reason  # the fix is not offered where it cannot apply
    assert _path_events(home) == []


@pytest.mark.parametrize("change", [{"dynamic_hosts": True}, {"name": "explorer-board-x"}])
def test_condition_2_a_run_time_host_adapter_or_an_explorer_reach_gets_no_exception(home, policy, change):
    spec = AdapterSpec(**{**SPEC.__dict__, **change})
    f, conn, seen, clock = make(home, policy, _path_routes())
    assert _get(f, "/api/query", _psrc("/api"), spec).error == "refused:robots_disallow"
    assert "/api/query" not in [c[1] for c in seen.calls] and _path_events(home) == []
    assert _get(f, "/api/query", _psrc("/api")).ok  # the same source on a fixed-host adapter is let through


def test_condition_4_a_group_that_names_ninshubur_and_disallows_the_path_stands(home, policy):
    robots = "User-agent: Ninshubur\nDisallow: /api\n\nUser-agent: *\nDisallow: /api\n"
    f, conn, seen, clock = make(home, policy, _path_routes(robots=robots))
    r = _get(f, "/api/query", _psrc("/api"))
    assert r.error == "refused:robots_disallow" and "/api/query" not in [c[1] for c in seen.calls]
    reason = [e for e in read_jsonl(home / "logs" / "policy.jsonl") if e["event"] == "refused_fetch"][-1]["reason"]
    assert "robots_reviewed" not in reason  # never suggested to a host that names us
    assert _path_events(home) == []


NAMES_US = {
    "a shared group": "User-agent: ninshubur\nUser-agent: *\nDisallow: /api\n",
    "a shared group, other case, with a version": "User-agent: *\nUser-agent: NINSHUBUR/1.0\nDisallow: /api\n",
    "the User-Agent we send, version included": "User-agent: Ninshubur/0.3.1\nDisallow: /api\n\n" + STAR_NO_API,
    "a longer name that holds ours": "User-agent: NinshuburBot\nDisallow: /api\n\n" + STAR_NO_API,
    "a pattern": "User-agent: ninshubur*\nDisallow: /api\n\n" + STAR_NO_API,
    "a second * group that lists us": STAR_NO_API + "\nUser-agent: *\nUser-agent: Ninshubur\nDisallow: /api\n",
    "a group that names us and allows the path": "User-agent: Ninshubur/0.3.1\nDisallow: /private\n\n" + STAR_NO_API,
}


@pytest.mark.parametrize("robots", NAMES_US.values(), ids=NAMES_US.keys())
def test_condition_4_every_way_of_naming_us_stands(home, policy, robots):
    """One robots.txt per test and per data folder: a second body in the same folder would be answered from the first
    one's cached copy and never read."""
    f, conn, seen, clock = make(home, policy, _path_routes(robots=robots))
    r = _get(f, "/api/query", _psrc("/api"))
    assert r.error == "refused:robots_disallow" and "/api/query" not in [c[1] for c in seen.calls]
    reason = [e for e in read_jsonl(home / "logs" / "policy.jsonl") if e["event"] == "refused_fetch"][-1]["reason"]
    assert "robots_reviewed" not in reason  # never suggested to a host that names us
    assert _path_events(home) == []


def test_a_link_found_on_a_page_never_gets_the_path_exception(home, policy):
    f, conn, seen, clock = make(home, policy, _path_routes())
    src = _psrc("/api")
    link = FetchPlan(url=f"https://{HOST}/api/query", key="link", derived_from=f"https://{HOST}/api")
    r = run(f.fetch(link, src, SPEC))
    assert r.error == "refused:robots_disallow" and "/api/query" not in [c[1] for c in seen.calls]
    reason = [e for e in read_jsonl(home / "logs" / "policy.jsonl") if e["event"] == "refused_fetch"][-1]["reason"]
    assert "robots_reviewed" not in reason and _path_events(home) == []
    assert _get(f, "/api/query", src).ok and len(_path_events(home)) == 1  # the adapter's own request: as before


def test_a_group_naming_us_with_a_version_or_after_a_second_star_group_is_obeyed():
    """Without any exception recorded: the standard parser reads past these groups, so the rules a site wrote for us
    were dropped and the * group decided."""
    url = f"https://{HOST}/x"
    assert RobotsCache.evaluate("User-agent: Ninshubur/0.3.1\nDisallow: /\n\nUser-agent: *\nAllow: /\n", 200, url) == (False, None)
    late = "User-agent: *\nAllow: /\n\nUser-agent: *\nUser-agent: Ninshubur\nDisallow: /x\nCrawl-delay: 9\n"
    assert RobotsCache.evaluate(late, 200, url) == (False, 9.0)
    assert RobotsCache.evaluate(late, 200, f"https://{HOST}/y") == (True, 9.0)
    assert RobotsCache.evaluate("User-agent: Ninshubur\nDisallow: /x\n\nUser-agent: *\nDisallow:\n", 200, url) == (False, None)


def test_a_wider_reading_of_our_name_only_ever_refuses_more():
    """A group for some other crawler whose name holds ours can forbid us a path, and never opens one the * group closes."""
    other = "User-agent: NinshuburBot\nAllow: /\nCrawl-delay: 7\n\nUser-agent: *\nDisallow: /api\nCrawl-delay: 2\n"
    assert RobotsCache.evaluate(other, 200, f"https://{HOST}/api/query") == (False, 7.0)
    assert RobotsCache.evaluate(other, 200, f"https://{HOST}/open") == (True, 7.0)
    assert RobotsCache.evaluate("User-agent: Googlebot\nDisallow: /\n\nUser-agent: *\nDisallow:\n", 200, f"https://{HOST}/x") == (True, None)


def test_the_names_token_check_fails_closed_on_a_body_it_cannot_read():
    assert RobotsCache.names_token("User-agent: Ninshubur\nDisallow: /\n", "Ninshubur") is True
    assert RobotsCache.names_token("User-agent: *\nDisallow: /api\n", "Ninshubur") is False
    assert RobotsCache.names_token("User-agent: Googlebot\nDisallow: /\n\nUser-agent: *\nDisallow: /api\n", "Ninshubur") is False
    assert RobotsCache.names_token("\ufeffUser agent : Ninshubur/0.3.1 # ours\nDisallow: /\n", "Ninshubur") is True
    assert RobotsCache.names_token(None, "Ninshubur") is True  # type: ignore[arg-type]


@pytest.mark.parametrize("robots", [{"status": 401, "body": "no"}, {"status": 403, "body": "no"}, {"status": 503, "body": ""},
                                    {"status": 204, "body": ""}])
def test_condition_4_robots_txt_that_did_not_answer_200_gives_no_exception(home, policy, robots):
    f, conn, seen, clock = make(home, policy, _path_routes(extra={(HOST, "/robots.txt"): robots}))
    r = _get(f, "/api/query", _psrc("/api"))
    assert r.error in ("refused:robots_disallow", "refused:robots_unreachable") or r.ok  # 204 is "no rules" (unchanged)
    if robots["status"] != 204:
        assert not r.ok and "/api/query" not in [c[1] for c in seen.calls]
    assert _path_events(home) == []  # the exception is never what let it through


def test_condition_4_a_star_group_that_allows_the_path_needs_no_exception_and_logs_none(home, policy):
    f, conn, seen, clock = make(home, policy, _path_routes(robots="User-agent: *\nDisallow: /other\n"))
    assert _get(f, "/api/query", _psrc("/api")).ok and _path_events(home) == []


def test_condition_5_an_overdue_review_or_a_bad_health_stops_the_request_before_robots_is_asked(home, policy):
    f, conn, seen, clock = make(home, policy, _path_routes())
    src = _psrc("/api")
    assert _get(f, "/api/query", src, review_due_at=NOW - 10).error == "refused:review_overdue"
    assert _get(f, "/api/query", src, health="quarantined").error == "refused:source_health"
    assert _get(f, "/api/query", src, health="broken").error == "refused:source_health"
    assert seen.calls == [] and _path_events(home) == []
    assert _get(f, "/api/query", src, health="ok", review_due_at=NOW + 86400).ok


def test_condition_6_a_redirect_target_outside_the_reviewed_prefix_is_refused_before_it_is_requested(home, policy):
    routes = _path_routes(extra={(HOST, "/api/go"): {"status": 302, "headers": {"Location": "/other"}, "body": ""}})
    f, conn, seen, clock = make(home, policy, routes)
    r = _get(f, "/api/go", _psrc("/api"))
    assert r.error == "refused:robots_disallow" and "/other" not in [c[1] for c in seen.calls]
    assert any(e["event"] == "refused_fetch" and e["url"].endswith("/other") for e in read_jsonl(home / "logs" / "policy.jsonl"))
    assert [e["prefix"] for e in _path_events(home)] == ["/api"]  # only the first, reviewed URL was an exception


def test_condition_6_a_redirect_inside_the_reviewed_prefix_is_followed_and_logged_again(home, policy):
    routes = _path_routes(extra={(HOST, "/api/go"): {"status": 302, "headers": {"Location": "/api/query"}, "body": ""}})
    f, conn, seen, clock = make(home, policy, routes)
    assert _get(f, "/api/go", _psrc("/api")).ok
    assert [c[1] for c in seen.calls if c[1] != "/robots.txt"] == ["/api/go", "/api/query"] and len(_path_events(home)) == 2


def test_condition_6_a_redirect_to_the_www_twin_gets_no_exception_there(home, policy):
    routes = _path_routes(extra={(HOST, "/api/go"): {"status": 302, "headers": {"Location": f"https://www.{HOST}/api/query"}, "body": ""},
                             ("www." + HOST, "/robots.txt"): {"body": STAR_NO_API, "headers": TEXT},
                             ("www." + HOST, "/api/query"): {"body": {"jobs": []}}})
    f, conn, seen, clock = make(home, policy, routes)
    r = _get(f, "/api/go", _psrc("/api"))
    assert r.error == "refused:robots_disallow" and ("www." + HOST, "/api/query", "GET", False) not in seen.calls


def test_the_crawl_delay_still_applies_to_a_request_the_exception_lets_through(home, policy):
    f, conn, seen, clock = make(home, policy, _path_routes(robots=STAR_NO_API + "Crawl-delay: 7\n"))
    src = _psrc("/api")
    assert _get(f, "/api/query", src, key="a").ok and _get(f, "/api/query", src, key="b").ok
    assert any(s >= 7.0 for s in clock.sleeps) and rows(conn, "SELECT crawl_delay FROM robots")[0]["crawl_delay"] == 7.0


def test_the_refusal_says_what_a_person_may_do_on_a_star_group_and_nothing_where_it_cannot_apply(home, policy):
    f, conn, seen, clock = make(home, policy, _path_routes())
    r = _get(f, "/other", _src())
    assert r.error == "refused:robots_disallow"
    reason = [e for e in read_jsonl(home / "logs" / "policy.jsonl") if e["event"] == "refused_fetch"][-1]["reason"]
    assert reason.startswith(f"robots.txt on {HOST} disallows /other; ")
    assert "read the site's terms" in reason and "robots_reviewed_paths" in reason and "robots_reviewed_terms_url" in reason
    assert "source t-src" in reason


def test_the_denied_list_names_no_range_inside_a_private_one():
    """10/8, 172.16/12 and 192.168/16 are refused as private addresses already. An entry inside one of them adds no
    protection and puts one machine's own network into public code (one was there from 14 to 18 Dec)."""
    import ipaddress

    from ninshubur.fetch import DENIED_NETWORKS
    private = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
    assert [str(n) for n in DENIED_NETWORKS if n.version == 4 and any(n.subnet_of(p) for p in private)] == []


def _ledger(conn) -> int:
    return int(conn.execute("SELECT COALESCE(SUM(amount), 0) FROM budget_ledger WHERE kind='bytes'").fetchone()[0])


def test_the_byte_budget_counts_what_came_over_the_network(home, policy):
    """A gzip page is charged at its packed size: the cap is on downloads, and pages arrive about a fifth of their size."""
    text = json.dumps({"a": [f"row {i}" for i in range(5000)]}).encode()
    packed = gzip.compress(text)
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/x"): lambda r: httpx.Response(200, content=packed, headers={"Content-Type": "application/json",
                                                                                  "Content-Encoding": "gzip"})}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k1"), SRC, SPEC))
    assert r.ok and r.body == text and r.wire == len(packed)
    assert _ledger(conn) == len(packed) < len(text) / 3
    assert conn.execute("SELECT bytes FROM fetches").fetchone()[0] == len(packed)
    assert conn.execute("SELECT size FROM fetch_state").fetchone()[0] == len(text)


def test_a_body_given_up_half_way_is_charged_too(home, policy):
    """An answer over the page cap is thrown away, but its bytes were downloaded: they were charged as 0."""
    body = json.dumps({"a": "b" * 300_000}).encode()

    async def pieces():
        for i in range(0, len(body), 10_000):
            yield body[i:i + 10_000]

    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/x"): lambda r: httpx.Response(200, content=pieces(), headers={"Content-Type": "application/json"})}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k1", max_bytes=50_000), SRC, SPEC))
    assert [x.code for x in r.findings] == ["body_too_large"] and r.body == b""
    assert 50_000 <= _ledger(conn) <= 70_000


def test_a_body_whose_connection_breaks_is_charged_for_what_came(home, policy):
    async def pieces():
        yield b'{"a": "' + b"b" * 20_000
        raise httpx.ReadError("the connection broke")

    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/x"): lambda r: httpx.Response(200, content=pieces(), headers={"Content-Type": "application/json"})}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k1"), SRC, SPEC))
    assert r.error == "ReadError" and _ledger(conn) == 20_007


# -- every request leaves a line ------------------------------------------------------------------
def _requests(home):
    return [(x["kind"], x["url"], x["status"]) for x in read_jsonl(home / "logs" / "requests.jsonl")]


def test_robots_reads_and_followed_redirects_are_logged(home, policy):
    """``fetch.jsonl`` has one line per page fetched; what else was asked for on the way is in ``requests.jsonl``."""
    routes = {(HOST, "/robots.txt"): {"status": 301, "headers": {"Location": "/rules.txt"}, "body": ""},
              (HOST, "/rules.txt"): {"body": "User-agent: *\nAllow: /\n", "headers": {"Content-Type": "text/plain"}},
              (HOST, "/a"): {"status": 301, "headers": {"Location": "/b"}, "body": ""},
              (HOST, "/b"): {"body": {"done": True}}}
    f, conn, seen, _ = make(home, policy, routes)
    plan = FetchPlan(url=f"https://{HOST}/a", key="k")
    assert run(f.fetch(plan, SRC, SPEC)).ok
    base = f"https://{HOST}"
    assert _requests(home) == [("robots", f"{base}/robots.txt", 301), ("robots", f"{base}/rules.txt", 200),
                               ("redirect", f"{base}/a", 301)]
    pages = read_jsonl(home / "logs" / "fetch.jsonl")
    assert [(x["url"], x["status"]) for x in pages] == [(f"{base}/a", 200)]
    assert len(seen.calls) == len(pages) + len(_requests(home))  # one line for each request


def test_a_robots_read_that_gets_no_answer_is_logged_too(home, policy):
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    routes = {(HOST, "/robots.txt"): refuse}
    f, *_ = make(home, policy, routes)
    run(f.fetch(FetchPlan(url=f"https://{HOST}/a", key="k"), SRC, SPEC))
    [line] = read_jsonl(home / "logs" / "requests.jsonl")
    assert line["status"] is None and line["error"] == "ConnectError" and line["source"] == "t-src"
