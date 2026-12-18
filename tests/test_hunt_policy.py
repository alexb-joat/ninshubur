# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A bug hunt on the policy area (policy.py, fetch.py, pace.py, detectors.py, stopcodes.py): inputs at the edges, and what
must hold for all of them. No network: every request goes to the mock transport. No Hypothesis (it is not a dependency):
the wide input spaces use a seeded random loop, so a failure repeats."""
from __future__ import annotations

import json
import random
import time
from urllib.parse import urlsplit

import pytest

from ninshubur import detectors, stopcodes
from ninshubur.adapters.base import FetchPlan
from ninshubur.fetch import LookLedger, is_public_address
from ninshubur.policy import Policy, PolicyError, check_url, host_of, merge_tightening
from tests.test_fetch import HOST, SPEC, SRC, make, run

WWW = "www." + HOST


def _robots_ok(*hosts: str) -> dict:
    return {(h, "/robots.txt"): {"status": 404, "body": ""} for h in hosts}


# --- hosts and URLs ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("url,code", [
    ("https://example.com\\@evil.example/", "url_userinfo"),
    ("https://example.com:443@evil.example/", "url_userinfo"),
    ("https://example.com./", "url_bad_host"),
    ("https://exam_ple.com/", "url_bad_host"),
    ("https://-a.com/", "url_bad_host"),
    ("https://a.com:8443/", "url_port"),
    ("https://a.com:0/", "url_port"),
    ("https://a.com:99999/", "url_bad_port"),
    ("https://[::1]/", "url_ip_literal"),
    ("https://127.1/", "url_numeric_host"),
    ("https://0x7f.1/", "url_numeric_host"),
    ("https://a.com/\x00", "url_control_chars"),
    ("https://a.com/ b", "url_control_chars"),
    ("https://a.com/ ", "url_control_chars"),
    ("https://ｅxample.com/", "url_bad_host"),
    ("ftp://a.com/", "url_scheme"),
    ("https:///path", "url_no_host"),
    ("http://a.com/", "url_not_https"),
    ("", "url_empty"),
    ("https://a.com/" + "x" * 2100, "url_too_long"),
])
def test_check_url_refuses_the_odd_ones(url, code):
    assert check_url(url) == code


def test_check_url_never_raises_and_a_pass_means_a_plain_https_host():
    """For random mixes of URL pieces: no exception, and a URL that passes names one plain host, with no userinfo."""
    rng = random.Random(1209)
    pieces = ["https://", "http://", "a.com", "EXAMPLE.org", ".", "..", ":", "443", "8443", "@", "\\", "/", "?", "#", "%", "%2e",
              "[", "]", "::1", "1.2.3.4", "xn--a", "*", " ", "\t", "​", "а", "．", "-", "_", "0x7f", "user:pw"]
    passed = 0
    for _ in range(20000):
        url = ("https://a.com" if rng.random() < 0.6 else "") + "".join(rng.choice(pieces) for _ in range(rng.randint(0, 6)))
        code = check_url(url)
        host_of(url)
        if code is not None:
            continue
        passed += 1
        parts = urlsplit(url)
        assert parts.scheme == "https" and parts.username is None and "@" not in parts.netloc
        assert parts.hostname and parts.hostname.isascii() and "." in parts.hostname and parts.port in (None, 443)
        assert not set(parts.hostname) - set("abcdefghijklmnopqrstuvwxyz0123456789.-")
    assert passed > 50  # the loop reaches the passing branch, so the assertions above ran


def test_allow_fetch_only_ever_admits_a_host_of_the_source_or_a_twin_of_a_run_time_host():
    p = Policy.load(None)
    rng = random.Random(7)
    hosts = ["api.example", "www.api.example", "evil.example", "api.example.evil.example", "evilapi.example", "API.EXAMPLE",
             "sub.api.example", "xn--pi-example", "a.api.example", "www.www.api.example"]
    for _ in range(3000):
        spec = rng.sample(hosts, rng.randint(0, 2))
        extra = rng.sample(hosts, rng.randint(0, 2))
        host = rng.choice(hosts)
        got = p.allow_fetch(f"https://{host}/x", spec_hosts=spec, extra_hosts=extra)
        if got is None:
            low = host.lower()
            fixed = {h.lower() for h in spec}
            dyn = {h.lower() for h in extra}
            twin = lambda h: h[4:] if h.startswith("www.") else h  # noqa: E731
            assert low in fixed or low in dyn or any(twin(low) == twin(d) for d in dyn), (host, spec, extra)


def test_denied_hosts_match_whole_labels_in_any_case():
    p = Policy.load(None)
    deny = sorted(p.denied_hosts)[0]
    for host in (deny, deny.upper(), "sub." + deny, "A.B." + deny.title()):
        got = p.allow_fetch(f"https://{host}/x", spec_hosts=[host])
        assert got is not None and got.code in ("host_denied", "url_bad_host"), host
    assert not p.host_denied("not" + deny)
    assert not p.host_denied(deny + ".example")


# --- addresses ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("addr", [
    "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1",
    "255.255.255.255", "240.0.0.1", "198.18.0.1", "192.0.0.9", "192.0.2.1", "198.51.100.7", "203.0.113.9",
    "::1", "::", "fe80::1", "fe80::1%eth0", "fd00::1", "ff02::1", "2001:db8::1", "64:ff9b::7f00:1", "64:ff9b:1::1",
    "2002:7f00:1::", "2001:0:4136:e378:8000:63bf:3fff:fdd2", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::ffff:0:127.0.0.1",
    "::127.0.0.1", "fec0::1", "100::1", "3fff::1", "not an address", "",
])
def test_these_addresses_are_never_public(addr):
    assert is_public_address(addr) is False


@pytest.mark.parametrize("addr", ["8.8.8.8", "1.1.1.1", "93.184.216.34", "2606:4700::1111", "2a00:1450:4001::1", "::ffff:8.8.8.8"])
def test_these_addresses_are_public(addr):
    assert is_public_address(addr) is True


def test_addresses_are_judged_the_same_under_an_older_address_table(monkeypatch):
    """Python 3.11.9 (the macOS CI job of 18 Dec 2026) calls every v4-mapped address private and does not know the
    documentation range 3fff::/20, where 3.11.18 judges a mapped address by its v4 form and knows the range. The older
    answers are put back here, so the check is run against them on any Python."""
    import ipaddress
    real = ipaddress.IPv6Address.is_private.fget

    def older(self):
        if self in ipaddress.ip_network("::ffff:0:0/96"):
            return True
        if self in ipaddress.ip_network("3fff::/20"):
            return False
        return real(self)

    monkeypatch.setattr(ipaddress.IPv6Address, "is_private", property(older))
    assert is_public_address("::ffff:8.8.8.8") is True
    assert [is_public_address(a) for a in ("::ffff:10.0.0.1", "::ffff:127.0.0.1", "::ffff:100.64.0.1", "3fff::1", "3fff:fff::1")] == [False] * 5


# --- redirects ---------------------------------------------------------------------------------------------------
def _redirect(to: str, status: int = 302):
    return {"status": status, "headers": {"Location": to}, "body": ""}


@pytest.mark.parametrize("location", [
    "https://evil.example/x", f"https://{HOST}:8443/x", f"http://{HOST}/x", f"https://sub.{HOST}/x", f"https://{HOST}.evil.example/x",
    "//evil.example/x", "https://127.0.0.1/x", f"https://user@{HOST}/x", "mailto:a@b.example", "javascript:alert(1)",
])
def test_a_redirect_off_the_site_is_never_followed(home, policy, location):
    routes = {**_robots_ok(HOST), (HOST, "/a"): _redirect(location)}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/a", key="k"), SRC, SPEC))
    # a Location httpx cannot build a request from (mailto:, javascript:) ends the fetch as an InvalidURL error, no crash
    assert r.body == b"" and ([x.code for x in r.findings] == ["off_host_redirect"] or r.error == "InvalidURL"), location
    assert seen.hosts() <= {HOST}


def test_a_redirect_with_no_location_or_a_loop_ends_in_a_finding(home, policy):
    routes = {**_robots_ok(HOST), (HOST, "/empty"): {"status": 301, "body": ""}, (HOST, "/loop"): _redirect(f"https://{HOST}/loop")}
    f, conn, seen, _ = make(home, policy, routes)
    for path in ("/empty", "/loop"):
        r = run(f.fetch(FetchPlan(url=f"https://{HOST}{path}", key=path), SRC, SPEC))
        assert [x.code for x in r.findings] == ["off_host_redirect"] and r.body == b""
    assert len([c for c in seen.calls if c[1] == "/loop"]) == 3  # the first request and two hops (fetch.max_hops)


def test_the_www_twin_is_followed_and_asked_for_its_own_robots_txt(home, policy):
    routes = {**_robots_ok(HOST), (HOST, "/a"): _redirect(f"https://{WWW}/b"),
              (WWW, "/robots.txt"): {"body": "User-agent: *\nDisallow: /b\n", "headers": {"Content-Type": "text/plain"}},
              (WWW, "/b"): {"body": {"ok": 1}}}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/a", key="k"), SRC, SPEC))
    assert r.error == "refused:robots_disallow" and (WWW, "/b", "GET", False) not in seen.calls


def test_a_twin_that_resolves_to_a_private_address_is_refused(home, policy):
    routes = {**_robots_ok(HOST, WWW), (HOST, "/a"): _redirect(f"https://{WWW}/b"), (WWW, "/b"): {"body": {"ok": 1}}}
    f, conn, seen, _ = make(home, policy, routes, resolve=lambda h: ["10.0.0.5"] if h == WWW else ["93.184.216.34"])
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/a", key="k"), SRC, SPEC))
    assert [x.code for x in r.findings] == ["off_host_redirect"] and WWW not in seen.hosts()


# --- robots.txt: what holds today ---------------------------------------------------------------------------------
def test_robots_redirect_to_another_site_reads_as_unreachable(home, policy):
    routes = {(HOST, "/robots.txt"): _redirect("https://evil.example/robots.txt"), (HOST, "/x"): {"body": {}}}
    f, conn, seen, _ = make(home, policy, routes)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC)).error == "refused:robots_unreachable"
    assert seen.hosts() == {HOST}


def test_robots_that_redirects_six_times_reads_as_unreachable(home, policy):
    routes = {(HOST, "/x"): {"body": {}}}
    for i in range(7):
        routes[(HOST, "/robots.txt" if i == 0 else f"/r{i}")] = _redirect(f"https://{HOST}/r{i + 1}")
    f, conn, seen, _ = make(home, policy, routes)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC)).error == "refused:robots_unreachable"


# --- user policy ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("user", [
    {"fetch": []}, {"fetch": "x"}, {"fetch": None}, {"fetch": {"max_hops": None}}, {"fetch": {"max_hops": []}},
    {"fetch": {"max_hops": {"a": 1}}}, {"fetch": {"max_hops": True}}, {"fetch": {"max_hops": float("nan")}},
    {"fetch": {"max_hops": float("inf")}}, {"fetch": {"max_hops": float("-inf")}}, {"fetch": {"max_hops": "1e999"}},
    {"fetch": {"max_hops": "nan"}}, {"fetch": {"denied_hosts": 5}}, {"fetch": {"denied_hosts": {"a": 1}}},
    {"fetch": {"denied_hosts": [None, 3, " ", ["x"]]}}, {"fetch": {"derived_links": {"allowed_adapters": [["x"], {"a": 1}]}}},
    {"fetch": {"robots": {"honour": "false"}}}, {"fetch": {"robots": {"honour": 0}}}, {1: 2}, {"admission": {"tiers": {"x": 1}}},
    {"admission": {"tiers": {0: {"review_every_days": 1}, "0": {"review_every_days": 2}}}},
])
def test_an_odd_user_policy_is_a_note_or_a_policy_error_never_a_crash(user):
    shipped = Policy.load(None).data
    try:
        merged, notes = merge_tightening(shipped, user)
    except PolicyError:
        return
    assert merged["fetch"]["robots"]["honour"] is True  # nothing odd switched robots.txt off
    assert merged["fetch"]["max_hops"] <= shipped["fetch"]["max_hops"]


def test_a_user_policy_never_loosens_any_number_whatever_the_value():
    """Random values of every kind for every min/max key: the merged number is never looser than the shipped one."""
    from ninshubur.policy import MERGE_RULES
    shipped = Policy.load(None).data
    rng = random.Random(33)
    values = [0, 1, -1, 2**31, 0.5, 1e-9, -0.0, "3", " 4 ", "1_0", True, None, [], 10**30, "x", float("nan")]
    for path, rule in MERGE_RULES.items():
        if rule not in ("min", "max"):
            continue
        base = shipped
        for k in path:
            base = base[k] if k in base else base[int(k)]
        for _ in range(8):
            user: dict = {}
            cur = user
            for k in path[:-1]:
                cur = cur.setdefault(k, {})
            cur[path[-1]] = rng.choice(values)
            try:
                merged, _ = merge_tightening(shipped, user)
            except PolicyError:
                continue
            got = merged
            for k in path:
                got = got[k] if k in got else got[int(k)]
            assert got <= base if rule == "min" else got >= base, (path, user)


# --- detectors -----------------------------------------------------------------------------------------------------
def _levenshtein(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[-1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def test_edit_distance_is_exact_within_its_limit_and_over_it_beyond():
    rng = random.Random(5)
    for _ in range(4000):
        a = "".join(rng.choice("abc.") for _ in range(rng.randint(0, 9)))
        b = "".join(rng.choice("abc.") for _ in range(rng.randint(0, 9)))
        limit = rng.randint(0, 4)
        want = _levenshtein(a, b)
        got = detectors.edit_distance(a, b, limit)
        assert (got == want) if want <= limit else (got > limit), (a, b, limit, want, got)


@pytest.mark.parametrize("n", [63, 64, 65])
@pytest.mark.parametrize("shape", ["[%s]", '{"a":%s}', '[{"a":%s}]', '{"a":[%s]}'])
def test_load_json_depth_limit_is_exact_for_every_bracket_mix(n, shape):
    inner = "1"
    depth = 0
    while depth < n:  # grow the nesting one level at a time with the shape's own wrapper
        inner = shape % inner
        depth += shape.count("[") + shape.count("{")
    text = inner
    max_depth = 64
    if detectors.depth_of(json.loads(text), limit=10_000) > max_depth:
        with pytest.raises(ValueError, match="nested"):
            detectors.load_json(text)
    else:
        detectors.load_json(text)


def test_load_json_depth_ignores_brackets_and_quotes_inside_strings():
    text = json.dumps({"a": "[" * 500 + '\\"' * 3 + "{" * 500, "b": [1, {"c": "]]]"}]})
    assert detectors.load_json(text)["b"][1]["c"] == "]]]"


@pytest.mark.parametrize("data", [b"", b"\xff\xfe", b"{", b"[" * 100_000, b"nan", b"\x00", "x" * 10, b"1" * 5000])
def test_load_json_fails_only_with_a_value_error(data):
    with pytest.raises(ValueError):
        detectors.load_json(data)


@pytest.mark.parametrize("text", ["powershell " * 20_000, " " * 400_000, "a" * 400_000, "-" * 400_000, "ignore " * 50_000,
                                  "abab" * 100_000, "\n" + " \n" * 200_000, "https://a.b/" * 30_000, "assistant" * 50_000,
                                  "​" * 300_000, "A" * 100_000 + "=" * 100_000])
def test_scan_text_stays_linear_on_hostile_text(text):
    t0 = time.perf_counter()
    detectors.scan_text(text, allowlisted_hosts=["example.org"])
    assert time.perf_counter() - t0 < 5.0


@pytest.mark.parametrize("ct,expected,ok", [
    (None, "a/b", False), ("", "a/b", False), (";", "a/b", False), ("A/B; charset=x", "a/b", True), ("a/b", "", False),
    ("a/b", "|", False), ("a/b", "x/y|a/b", True), ("text/html", "text/*", True), ("application/vnd.api+json", "application/json", True),
    ("application/xml", "application/atom+xml", True), ("application/json", "*/*", False),
])
def test_content_type_matches_odd_inputs(ct, expected, ok):
    assert detectors.content_type_matches(ct, expected) is ok


def test_check_bytes_and_check_transport_take_any_input():
    for body in (b"", b"M", b"MZ", b"\x00" * 3, b"#!/bin/sh", b"\xef\xbb\xbf#!"):
        detectors.check_bytes(body)
    got = detectors.check_transport(request_host="a.example", final_host="B.example", content_type="x/y", expected_content_type="a/b",
                                    size=10, max_bytes=5, decompression_ratio=101.0, utf8_ok=False, tls_ok=False)
    assert {f.code for f in got} == {"cert_error", "off_host_redirect", "content_type_mismatch", "body_too_large",
                                     "decompression_bomb", "invalid_utf8"}
    assert detectors.check_transport(request_host="a.example", final_host="A.EXAMPLE", content_type=None, expected_content_type=None,
                                     size=5, max_bytes=5, decompression_ratio=100.0) == []


# --- the look ledger and the stop table ---------------------------------------------------------------------------
def test_the_look_ledger_skips_a_torn_or_odd_line_and_counts_the_rest(tmp_path):
    from ninshubur.logs import now_iso
    now = 1_800_000_000.0
    ts = now_iso(now - 60)
    lines = [f'{{"ts":"{ts}","source":"s","bytes":10,"look":true}}', '{"look":true,"ts":', "not json", '[1,2,"look":true]',
             f'{{"ts":"{ts}","source":"s","bytes":null,"look":true}}', f'{{"ts":"{ts}","source":"s","bytes":5,"look":true}}',
             '{"ts":"nonsense","source":"s","bytes":99,"look":true}', '{"ts":"' + ts + '","source":"s","bytes":7,"look":true']
    p = tmp_path / "fetch.jsonl"
    p.write_text("\n".join(lines))  # the last line is torn: no newline yet
    led = LookLedger(p)
    assert led.bytes_since(now - 3600, now) == 15
    p.write_text(p.read_text() + "}\n")
    assert led.bytes_since(now - 3600, now) == 22
    p.write_text("")  # replaced by an empty file
    assert led.bytes_since(now - 3600, now) == 0


def test_every_row_of_the_stop_table_is_classed_and_an_unknown_code_is_safety():
    for code, row in stopcodes.TABLE.items():
        assert stopcodes.classify(code) is row and stopcodes.classify(f"{code}: some reason (last: X)") is row
        if row.cls == stopcodes.ENVIRONMENT:
            assert row.backoff_s and all(b >= 0 for b in row.backoff_s) and (row.cap is None or row.cap >= 1)
    for odd in (None, "", " ", "TRIPWIRE: x", "tripwire-x", ":", "тripwire", "unknown"):
        assert stopcodes.classify(odd).cls == stopcodes.SAFETY


def test_note_halt_survives_a_damaged_streak_file(tmp_path):
    from ninshubur.explorer import killswitch
    for junk in ("", "[]", "{", '{"offline": 3}', '{"clock_jump": {"n": "x"}}', '{"clock_jump": []}', "\x00"):
        home = tmp_path / f"h{abs(hash(junk))}"
        (home / "explorer").mkdir(parents=True)
        (home / "explorer" / stopcodes.STREAK).write_text(junk)
        for i in range(3):
            got = stopcodes.note_halt(home, "clock_jump", 1000.0 + i)
            assert (got is None) == (i < 2), (junk, i, got)
        assert killswitch.read_stop(home) is not None
    home = tmp_path / "safety"
    assert stopcodes.note_halt(home, "made_up_code", 1.0) is not None  # no row: safety, so the first one stops
    assert stopcodes.note_halt(home, "offline", 1.0) is None  # no cap: never counted


def test_the_stop_table_codes_of_a_stop_file_note():
    assert stopcodes.stop_code(None) == "stop_file" and stopcodes.stop_code({}) == "stop_file"
    assert stopcodes.stop_code({"by": "the web page"}) == "stop_alex" and stopcodes.stop_code({"by": "cycle"}) == "stopcodes"
    assert stopcodes.stop_code({"by": ["x"]}) == "stop_file"
