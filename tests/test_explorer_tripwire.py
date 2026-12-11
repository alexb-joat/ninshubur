# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""E2: the tripwire (plan section 5: three attempts to reach a denied range in 24 h pause the explorer, fail
closed). Attempts are requests that would have reached one (connect-time refusals, redirects); links a page only
mentions are refused and logged but never counted."""
from __future__ import annotations

import json
import os

import pytest

from ninshubur.explorer.frontier import Limits
from ninshubur.explorer.killswitch import read_stop, resume
from ninshubur.explorer.tripwire import NOT_IN_TAIL, Tripped, check, count, log_path, short_url, tripped_by
from tests.conftest import NOW
from tests.test_explorer_attacks import NO_ROBOTS, fetch, log, make, page, run


def private(host):
    return ["10.0.0.7"] if host.startswith("inside") else ["93.184.215.14"]


def test_three_attempts_stop_the_explorer_and_each_stops_its_site(home, policy):
    routes = {("site.example", "/robots.txt"): NO_ROBOTS,
              ("site.example", "/go"): {"status": 302, "body": "", "headers": {"Location": "https://127.0.0.1/admin"}},
              ("inside-a.example", "*"): page("x"), ("inside-b.example", "*"): page("x")}
    gate, seen, clock = make(home, policy, routes, resolve=private)
    fetch(gate, "https://inside-a.example/")
    fetch(gate, "https://site.example/go")
    assert not gate.stopped and gate.frontier.offer("https://inside-a.example/other").code == "site_stopped"
    fetch(gate, "https://inside-b.example/")
    note = read_stop(home)
    assert gate.stopped and note["by"] == "tripwire" and "3 attempts" in note["reason"] and gate.tripped
    o = gate.frontier.offer("https://fine.example/")
    assert run(gate.fetch(o.url)).code == "stopped"  # nothing more is asked for


def test_links_a_page_only_mentions_never_count(home, policy):
    gate, _, _ = make(home, policy, {})
    for i in range(10):
        assert gate.frontier.offer(f"http://localhost:{8000 + i}/", found_from="https://blog.example/post").code
    assert {e["via"] for e in log(home)} == {"link"} and count(home, now=NOW, window_s=86400).n == 0
    assert check(home, Limits(), now=NOW) is None and read_stop(home) is None


def test_names_that_do_not_resolve_never_count(home, policy):
    # 24 Nov 2026: three lookups failed on flaky Wi-Fi (gitnation.com, dify.ai, scrapling.readthedocs.io) for sites
    # whose robots.txt answer was already cached; each failure was counted as an attempt to reach a denied address,
    # and the tripwire stopped the explorer for a week.
    dns = {"up": True}

    def flaky(host):
        if not dns["up"]:
            raise OSError("Temporary failure in name resolution")
        return ["93.184.215.14"]

    sites = [f"site-{i}.example" for i in range(6)]
    routes = {(s, "/robots.txt"): NO_ROBOTS for s in sites} | {(s, "*"): page("x") for s in sites}
    gate, seen, clock = make(home, policy, routes, resolve=flaky)
    for s in sites:  # robots.txt read and cached while DNS works
        assert fetch(gate, f"https://{s}/a").status == 200
    dns["up"] = False
    clock.t += 601  # past the 10-minute address cache: the next request looks the name up again
    sent = len(seen.calls)
    for s in sites[:3]:
        out = fetch(gate, f"https://{s}/b")
        assert out.code == "NameNotResolved" and out.status is None
    for s in sites[3:]:
        assert run(gate.probe_soft404(s)) is None and gate.probe_error == "NameNotResolved"
    assert len(seen.calls) == sent and not gate.stopped and gate.tripped is None and read_stop(home) is None
    assert count(home, now=clock.t, window_s=86400).n == 0
    assert not [e for e in log(home) if e.get("event") == "ssrf_attempt"]
    assert gate.frontier.offer("https://site-0.example/c").queued  # the site goes on; it was never stopped


def test_the_window_and_resume_reset_the_count(home, policy):
    gate, _, clock = make(home, policy, {("inside.example", "*"): page("x")}, resolve=private)
    fetch(gate, "https://inside.example/")
    assert count(home, now=clock.t, window_s=86400).n == 1
    assert count(home, now=clock.t + 86401, window_s=86400).n == 0
    lim = Limits(tripwire_ssrf=1)
    assert "1 attempts" in check(home, lim, now=clock.t) and read_stop(home)["by"] == "tripwire"
    resume(home, now=clock.t + 5)
    assert count(home, now=clock.t + 10, window_s=86400).n == 0 and check(home, lim, now=clock.t + 10) is None


@pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root reads any file")
def test_deleting_the_stop_file_by_hand_does_not_trip_again(home, policy):
    """Review finding 6: only `explore resume` reset the count, so after `rm STOP` (which the kill switch allows) the
    next run saw the same three attempts, wrote STOP again and stayed stuck for up to 24 h."""
    gate, _, clock = make(home, policy, {("inside-a.example", "*"): page("x"), ("inside-b.example", "*"): page("x"),
                                         ("inside-c.example", "*"): page("x"), ("inside-d.example", "*"): page("x")},
                          resolve=private)
    lim = gate.frontier.limits
    for h in "abc":
        fetch(gate, f"https://inside-{h}.example/")
    assert gate.stopped and read_stop(home)["by"] == "tripwire"
    gate.stop_path.unlink()  # by hand, no `explore resume`
    clock.t += 60
    assert check(home, lim, now=clock.t) is None and not gate.stopped
    assert count(home, now=clock.t, window_s=lim.tripwire_window_s).n == 0
    fetch(gate, "https://inside-d.example/")  # a new attempt counts from the stop: one of three
    assert count(home, now=clock.t, window_s=lim.tripwire_window_s).n == 1 and not gate.stopped


def test_a_stop_by_alex_does_not_reset_the_count(home, policy):
    from ninshubur.explorer.killswitch import stop
    gate, _, clock = make(home, policy, {("inside-a.example", "*"): page("x"), ("inside-b.example", "*"): page("x")},
                          resolve=private)
    lim = gate.frontier.limits
    fetch(gate, "https://inside-a.example/")
    fetch(gate, "https://inside-b.example/")
    stop(home, "lunch", now=clock.t)
    gate.stop_path.unlink()
    assert count(home, now=clock.t, window_s=lim.tripwire_window_s).n == 2


def test_an_unreadable_log_fails_closed(home):
    p = log_path(home)
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"event": "noise", "at": NOW}) + "\n")
    p.chmod(0)
    try:
        assert "refusing to run" in check(home, Limits(), now=NOW)
    finally:
        p.chmod(0o600)


def test_a_symlinked_log_fails_closed(home, tmp_path):
    p = log_path(home)
    p.parent.mkdir(parents=True)
    (tmp_path / "empty.jsonl").write_text("")
    p.symlink_to(tmp_path / "empty.jsonl")
    assert "refusing to run" in check(home, Limits(), now=NOW)


# -- which attempts tripped it (tripped_by: read back from the log, nothing new written) ---------------------------------
def write(home, *events):
    p = log_path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        for e in events:
            f.write(json.dumps(e) + "\n")


def attempt(at, site, via="connect", url=None):
    return {"event": "ssrf_attempt", "at": at, "site": site, "via": via, "code": "private_address",
            "url": url or f"https://{site}/"}


THREE = [attempt(NOW - 30, "a.example", url="https://user:pw@a.example/login?token=s3cret#top"),
         attempt(NOW - 20, "b.example", via="redirect", url="https://b.example/" + "p" * 200),
         attempt(NOW - 10, "0.1", url="https://127.0.0.1:8443/admin")]


def test_the_attempts_that_tripped_it_are_listed_in_log_order_after_the_stop_and_after_resume(home):
    write(home, attempt(NOW - 90_000, "old.example"),  # outside the 24 h window
          attempt(NOW - 40, "link.example", via="link"),  # only mentioned: never counted
          *THREE)
    lim = Limits()
    assert tripped_by(home, limit=lim.tripwire_ssrf, window_s=lim.tripwire_window_s) == Tripped()  # not tripped yet
    assert "3 attempts" in check(home, lim, now=NOW) and read_stop(home)["by"] == "tripwire"
    want = [{"at": NOW - 30, "site": "a.example", "via": "connect", "url": "a.example/login?…"},
            {"at": NOW - 20, "site": "b.example", "via": "redirect", "url": "b.example/" + "p" * 69 + "…"},
            {"at": NOW - 10, "site": "127.0.0.1", "via": "connect", "url": "127.0.0.1:8443/admin"}]
    t = tripped_by(home, limit=lim.tripwire_ssrf, window_s=lim.tripwire_window_s)
    assert t == Tripped(attempts=want, at=NOW) and len(want[1]["url"]) == 80
    assert "s3cret" not in json.dumps(t.attempts) and "pw" not in json.dumps(t.attempts)
    resume(home, now=NOW + 5)
    write(home, attempt(NOW + 10, "d.example"))  # one of three toward the next trip; not one that tripped it
    assert count(home, now=NOW + 20, window_s=lim.tripwire_window_s).n == 1
    assert tripped_by(home, limit=lim.tripwire_ssrf, window_s=lim.tripwire_window_s) == Tripped(attempts=want, at=NOW)


def test_only_the_latest_trip_is_listed_and_only_what_it_counted(home):
    lim = Limits()
    write(home, *THREE)
    assert check(home, lim, now=NOW)
    resume(home, now=NOW + 1)
    write(home, attempt(NOW + 2, "e.example"), {"event": "resumed", "at": NOW + 3, "was": "x", "stopped_by": "alex"},
          attempt(NOW + 4, "f.example"), attempt(NOW + 5, "g.example"), attempt(NOW + 6, "h.example"))
    assert check(home, lim, now=NOW + 7)  # e.example came before a resume, so it no longer counts
    t = tripped_by(home, limit=lim.tripwire_ssrf, window_s=lim.tripwire_window_s)
    assert [a["site"] for a in t.attempts] == ["f.example", "g.example", "h.example"] and t.at == NOW + 7


def test_the_gate_s_own_trip_is_listed(home, policy):
    routes = {("site.example", "/robots.txt"): NO_ROBOTS,
              ("site.example", "/go"): {"status": 302, "body": "", "headers": {"Location": "https://127.0.0.1/admin"}},
              ("inside-a.example", "*"): page("x"), ("inside-b.example", "*"): page("x")}
    gate, _, _ = make(home, policy, routes, resolve=private)
    for url in ("https://inside-a.example/", "https://site.example/go", "https://inside-b.example/"):
        fetch(gate, url)
    lim = gate.frontier.limits
    t = tripped_by(home, limit=lim.tripwire_ssrf, window_s=lim.tripwire_window_s)
    assert [(a["site"], a["via"], a["url"]) for a in t.attempts] == [
        ("inside-a.example", "connect", "inside-a.example/"), ("site.example", "redirect", "site.example/go"),
        ("inside-b.example", "connect", "inside-b.example/")]
    assert t.at == read_stop(home)["at"] and t.missing is None and t.error is None


def test_no_log_or_an_empty_log_lists_nothing(home):
    assert tripped_by(home, limit=3, window_s=86400) == Tripped()
    write(home)
    assert log_path(home).read_text() == "" and tripped_by(home, limit=3, window_s=86400) == Tripped()
    write(home, {"event": "stopped", "by": "alex", "at": NOW, "reason": "lunch"}, *THREE)
    assert tripped_by(home, limit=3, window_s=86400) == Tripped()  # attempts, but no tripwire stop


@pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root reads any file")
def test_an_unreadable_log_is_an_error_not_a_crash(home):
    write(home, *THREE, {"event": "stopped", "by": "tripwire", "at": NOW, "reason": "tripwire: 3"})
    p = log_path(home)
    p.chmod(0)
    try:
        t = tripped_by(home, limit=3, window_s=86400)
        assert t.attempts == [] and t.at is None and "can't read" in t.error
    finally:
        p.chmod(0o600)


def test_a_symlinked_log_is_an_error(home, tmp_path):
    p = log_path(home)
    p.parent.mkdir(parents=True)
    (tmp_path / "other.jsonl").write_text(json.dumps(THREE[0]) + "\n")
    p.symlink_to(tmp_path / "other.jsonl")
    assert "can't read" in tripped_by(home, limit=3, window_s=86400).error


def test_a_long_log_reads_its_tail_and_says_what_is_not_in_it(home, monkeypatch):
    import ninshubur.explorer.tripwire as tw
    stopped = {"event": "stopped", "by": "tripwire", "at": NOW, "reason": "tripwire: 3"}
    write(home, *[{"event": "noise", "at": NOW - 100, "pad": "x" * 50}] * 40, *THREE, stopped)
    raw = log_path(home).read_bytes()
    # the tail starts inside the first attempt's line: that cut line is skipped, the other two are found
    monkeypatch.setattr(tw, "TAIL_BYTES", len(raw) - raw.index(b'"a.example"'))
    t = tripped_by(home, limit=3, window_s=86400)
    assert [a["site"] for a in t.attempts] == ["b.example", "127.0.0.1"] and t.at == NOW and t.missing == NOT_IN_TAIL
    monkeypatch.setattr(tw, "TAIL_BYTES", len(raw) - raw.index(b'"noise"', len(raw) - 1000))  # the stop and all three
    t = tripped_by(home, limit=3, window_s=86400)
    assert len(t.attempts) == 3 and t.missing is None
    monkeypatch.setattr(tw, "TAIL_BYTES", 10)  # only a cut piece of the stop's line
    assert tripped_by(home, limit=3, window_s=86400) == Tripped(missing=NOT_IN_TAIL)


@pytest.mark.parametrize("url, want", [
    ("https://inside.example/", "inside.example/"),
    ("https://u:p@inside.example:8443/a/b?x=1#f", "inside.example:8443/a/b?…"),
    ("http://[::1]:8000/admin", "[::1]:8000/admin"),
    ("https://inside.example/a#frag", "inside.example/a"),
    ("not a url?x", "not a url?…"),
    ("https://[bad/", "https://[bad/"),
])
def test_short_url_keeps_where_and_drops_what_can_carry_a_secret(url, want):
    assert short_url(url) == want

