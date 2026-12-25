# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
from __future__ import annotations

import asyncio
import os

import pytest

from ninshubur.db import one, rows
from ninshubur.logs import read_jsonl
from ninshubur.schedule import status_summary
from tests.conftest import NOW, SAMPLE_ROUTES, Env, grep_home, hn_router, load_sample, write_config


def routes_with_hn() -> dict:
    r = dict(SAMPLE_ROUTES)
    r[("hn.algolia.com", "/api/v1/search_by_date")] = hn_router(load_sample("hn/freelancer_stories.json"), load_sample("hn/comments.json"))
    return r


def test_run_once_end_to_end(home):
    write_config(home)
    env = Env(home, routes_with_hn())
    reports = env.run_once()
    by = {r.source: r for r in reports}
    assert set(by) == {"confs", "acme-jobs", "hn", "claude-status", "event-sites"}
    # only adapter hosts (and the event hosts from the admitted dataset) were contacted
    assert env.seen.hosts() <= {"raw.githubusercontent.com", "boards-api.greenhouse.io", "hn.algolia.com", "status.claude.com",
                                "pycon.pt", "www.saastock.com", "growthsummit.example"}
    assert by["confs"].stored == 3 and by["acme-jobs"].stored == 3
    assert by["claude-status"].stored == 4
    # HN: stories fetched, then the fresh freelancer thread's comments as a follow-up (identifier-templated)
    hn_paths = [c for c in env.seen.calls if c[0] == "hn.algolia.com"]
    assert len(hn_paths) == 5  # robots + latest threads + freelancer search + the 210-comment thread's TWO pages (deduped across plans)
    assert by["hn"].fetched == 4
    hn = by["hn"]
    assert hn.dropped == 1  # the injection comment never stored
    assert hn.held >= 1 and env.source("hn")["health"] == "suspect"
    assert env.source("confs")["health"] == "ok" and env.source("acme-jobs")["health"] == "ok"
    items = rows(env.conn, "SELECT source, kind, title, tainted, held, taint_codes FROM items ORDER BY source, title")
    hn_items = [i for i in items if i["source"] == "hn"]
    assert not any("Ignore all previous" in i["title"] for i in hn_items)
    assert grep_home(home, "Ignore all previous instructions") == []
    ops = next(i for i in hn_items if "outbound SDR contractor" in i["title"])
    assert ops["tainted"] == 1 and ops["held"] == 1 and "shell_fragment" in ops["taint_codes"]
    q = rows(env.conn, "SELECT * FROM quarantine")
    assert len(q) == 1 and q[0]["action"] == "dropped_item" and "prompt_injection" in q[0]["detector_codes"]
    assert q[0]["excerpt_hash"] and len(q[0]["excerpt_hash"]) == 32
    # snapshots for clean sources only
    snaps = {s["source"] for s in rows(env.conn, "SELECT source FROM snapshots")}
    assert snaps >= {"confs", "acme-jobs", "claude-status"}
    # candidates recorded, never fetched
    cands = rows(env.conn, "SELECT host FROM candidates")
    assert {c["host"] for c in cands} >= {"pycon.pt", "www.saastock.com", "example.org"}
    assert "example.org" not in env.seen.hosts()  # a candidate from HN content, never fetched
    # entities: company from greenhouse
    ents = rows(env.conn, "SELECT type, key, name FROM entities")
    assert ("company", "company:acme.example", "Acme Inc") in {(e["type"], e["key"], e["name"]) for e in ents}
    pol = read_jsonl(home / "logs" / "policy.jsonl")
    assert {p["event"] for p in pol} >= {"quarantine", "health", "tainted_items"}
    summary = status_summary(env.conn, NOW)
    assert summary["by_health"]["suspect"] >= 1 and summary["items_held"] >= 1 and summary["candidates_new"] >= 3


def test_second_run_is_conditional_and_grows_interval(home):
    write_config(home, {"confs": dict(__import__("tests.conftest", fromlist=["DEFAULT_SOURCES"]).DEFAULT_SOURCES["confs"])})
    env = Env(home, SAMPLE_ROUTES)
    r1 = env.run_once()[0]
    assert r1.changed == 1
    interval1 = env.source("confs")["interval_s"]
    assert env.source("confs")["next_due_at"] > NOW
    assert env.run_once() == []  # not due yet
    env.clock.advance(2 * 86400)
    r2 = env.run_once()[0]
    assert r2.unchanged == 1 and r2.changed == 0
    assert env.source("confs")["interval_s"] > interval1
    log = read_jsonl(home / "logs" / "fetch.jsonl")
    assert [rec["status"] for rec in log if rec["url"].endswith("general.json")] == [200, 304]
    assert log[-1]["conditional"] is True


@pytest.mark.parametrize("status", [401, 403, 404, 410])
def test_errors_back_off_and_break(home, status):
    """A site that answers 401 or 403 (it said no), or 404 or 410 (gone), five times in a row stops the source until a
    person clears it with `sources review --clear`."""
    from tests.conftest import DEFAULT_SOURCES
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    routes = {("raw.githubusercontent.com", "/robots.txt"): {"status": 404, "body": ""},
              ("raw.githubusercontent.com", "*"): {"status": status, "body": "no"}}
    env = Env(home, routes)
    intervals = []
    asked = 0
    for _ in range(12):
        row = env.source("confs")
        if row and row["health"] == "broken":
            break
        if row:  # the address waits out its own wait before it is asked again, forced or not: go to the day the source is due
            env.clock.t = max(env.clock.t, float(row["next_due_at"]) + 1)
        before = len(env.seen.calls)
        env.run_once(force=True)
        if len(env.seen.calls) > before:
            asked += 1
            intervals.append(env.source("confs")["interval_s"])
    assert asked == 5  # five answers, as before
    assert intervals == sorted(intervals) and intervals[-1] > intervals[0]
    assert env.source("confs")["health"] == "broken"
    assert env.run_once(force=True) == []  # broken sources are not run


def test_removed_source_is_disabled_and_review_overdue_stops_fetching(home):
    from tests.conftest import DEFAULT_SOURCES
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    env = Env(home, SAMPLE_ROUTES)
    env.run_once()
    assert env.source("confs")["health"] == "ok"
    write_config(home, {})
    env2 = Env(home, SAMPLE_ROUTES)
    env2.run_once()
    assert env2.source("confs")["health"] == "disabled"
    stale = dict(DEFAULT_SOURCES["confs"])
    stale["trust"] = {**stale["trust"], "reviewed_at": "2026-01-01"}  # 120 days passed
    write_config(home, {"confs": stale})
    env3 = Env(home, SAMPLE_ROUTES)
    assert env3.run_once(force=True) == []
    assert env3.source("confs")["health"] == "review_overdue"
    assert env3.seen.calls == []


def test_clear_restores_a_quarantined_source(home):
    from tests.conftest import DEFAULT_SOURCES
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    routes = {("raw.githubusercontent.com", "/robots.txt"): {"status": 404, "body": ""},
              ("raw.githubusercontent.com", "*"): {"status": 302, "headers": {"Location": "https://evil.example/"}, "body": ""}}
    env = Env(home, routes)
    r = env.run_once()[0]
    assert env.source("confs")["health"] == "quarantined" and r.ingests[0].codes == ["off_host_redirect"]
    assert env.run_once(force=True) == []
    row = env.ingestor.clear("confs")
    assert row["health"] == "ok" and abs(row["reputation"] - 0.75 * 0.8) < 1e-9
    assert one(env.conn, "SELECT COUNT(*) AS n FROM taint_events")["n"] == 0


def one_tick(env) -> None:
    """One pass of the daemon loop, then stop, also after a tick that ends early (``clockwatch.ClockWait``)."""
    class OnePass(asyncio.Event):
        asked = 0

        def is_set(self) -> bool:
            self.asked += 1
            return self.asked > 1

    async def go():
        stop = OnePass()
        env.scheduler.after_tick = None
        await env.scheduler.daemon(stop=stop, tick_s=0.01)
    asyncio.run(go())


def test_daemon_waits_for_the_network_after_waking(home):
    """Woken from sleep before Wi-Fi was back, the daemon used to fetch at once, fail every due source and back it off."""
    from tests.conftest import DEFAULT_SOURCES
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    env = Env(home, SAMPLE_ROUTES)
    env.scheduler.reachable = lambda host: False
    one_tick(env)
    one_tick(env)
    assert env.seen.calls == []
    row = env.source("confs")
    assert row["fail_count"] == 0 and row["last_run_at"] is None and row["next_due_at"] <= NOW

    def events():
        return [p["event"] for p in read_jsonl(home / "logs" / "policy.jsonl") if p["event"] in ("offline", "online")]
    assert events() == ["offline"]  # said once, not on every tick
    env.scheduler.reachable = lambda host: host == "raw.githubusercontent.com"
    one_tick(env)
    row = env.source("confs")
    assert row["last_run_at"] is not None and row["fail_count"] == 0 and env.seen.calls
    assert events() == ["offline", "online"]


def edit_config(home, sources: dict, mtime_ns: int, extra: dict | None = None) -> None:
    """Rewrite config.yaml as another process would, with a distinct timestamp however fast the test runs."""
    p = write_config(home, sources, extra)
    os.utime(p, ns=(mtime_ns, mtime_ns))


def test_a_pause_keeps_the_quarantine_and_the_running_daemon_follows_it(home):
    """`sources disable` used to overwrite a quarantine, and a running daemon turned the source back on at its next tick."""
    from tests.conftest import DEFAULT_SOURCES
    confs = dict(DEFAULT_SOURCES["confs"])
    write_config(home, {"confs": confs})
    routes = {("raw.githubusercontent.com", "/robots.txt"): {"status": 404, "body": ""},
              ("raw.githubusercontent.com", "*"): {"status": 302, "headers": {"Location": "https://evil.example/"}, "body": ""}}
    env = Env(home, routes)  # the daemon: config loaded once, at start
    env.run_once()
    assert env.source("confs")["health"] == "quarantined"
    calls = len(env.seen.calls)

    edit_config(home, {"confs": {**confs, "enabled": False}}, 1)  # `ninshubur sources disable confs`
    env.ingestor.set_enabled("confs", False, "disabled by operator")
    one_tick(env)
    row = env.source("confs")
    assert (row["enabled"], row["health"]) == (0, "quarantined")

    edit_config(home, {"confs": confs}, 2)  # `ninshubur sources enable confs`
    env.ingestor.set_enabled("confs", True, "enabled by operator")
    one_tick(env)
    row = env.source("confs")
    assert (row["enabled"], row["health"]) == (1, "quarantined")

    edit_config(home, {}, 3)  # removed from config, then added back
    one_tick(env)
    assert (env.source("confs")["enabled"], env.source("confs")["health"]) == (0, "quarantined")
    edit_config(home, {"confs": confs}, 4)
    one_tick(env)
    assert env.source("confs")["health"] == "quarantined" and len(env.seen.calls) == calls

    pol = read_jsonl(home / "logs" / "policy.jsonl")
    assert [p["reason"] for p in pol if p["event"] in ("paused", "enabled")] == [
        "disabled by operator", "enabled by operator", "removed from config", "re-enabled from config"]
    assert [p["sources"] for p in pol if p["event"] == "config_reloaded"] == [["confs"]] * 4
    assert not [p for p in pol if p["event"] == "health" and p["to"] != "quarantined"]


def test_a_suspect_source_taken_out_of_the_config_and_put_back_is_still_suspect(home):
    from tests.conftest import DEFAULT_SOURCES
    confs = DEFAULT_SOURCES["confs"]
    write_config(home, {"confs": confs})
    env = Env(home, SAMPLE_ROUTES)
    one_tick(env)
    env.ingestor.set_health("confs", "suspect", "high-taint item")
    edit_config(home, {}, 1)
    one_tick(env)
    row = env.source("confs")
    assert (row["enabled"], row["health"], row["health_reason"]) == (0, "suspect", "high-taint item")
    edit_config(home, {"confs": confs}, 2)
    one_tick(env)
    row = env.source("confs")
    assert (row["enabled"], row["health"], row["health_reason"]) == (1, "suspect", "high-taint item")
    env.run_once(force=True)
    assert env.source("confs")["health"] == "suspect"


def test_a_config_that_no_longer_loads_keeps_the_running_sources(home):
    from tests.conftest import DEFAULT_SOURCES
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    env = Env(home, SAMPLE_ROUTES)
    (home / "config.yaml").write_text("sources: [half, written")
    os.utime(home / "config.yaml", ns=(1, 1))
    assert env.scheduler.reload_sources() is False and set(env.scheduler.cfg.sources) == {"confs"}
    assert read_jsonl(home / "logs" / "policy.jsonl")[-1]["event"] == "config_reload_failed"
    edit_config(home, {"confs": DEFAULT_SOURCES["confs"]}, 2, extra={"scheduler": {"tick_s": 60}})
    assert env.scheduler.reload_sources() is True
    last = read_jsonl(home / "logs" / "policy.jsonl")[-1]
    assert last["event"] == "config_reloaded" and last["sources"] == [] and last["restart_needed_for"] == ["scheduler"]


# -- a renewed review (H8) ---------------------------------------------------------------------------------------------
def _reviewed(home, day, admit=True, **over):
    """The conference source with its review dated ``day``, admitted, and an ``Env`` on it (a restart of the daemon)."""
    from tests.conftest import DEFAULT_SOURCES
    src = dict(DEFAULT_SOURCES["confs"], **over)
    src["trust"] = {**src["trust"], "reviewed_at": day}
    write_config(home, {"confs": src}, admit=admit)
    return Env(home, SAMPLE_ROUTES, admit=admit)


def _lapse(home):
    env = _reviewed(home, "2026-01-01")  # 120 days passed
    assert env.run_once(force=True) == [] and env.source("confs")["health"] == "review_overdue"
    return env


def test_a_source_whose_review_is_renewed_fetches_again_with_its_reputation(home):
    _reviewed(home, "2026-10-12").run_once()
    env = _lapse(home)
    before = env.source("confs")["reputation"]
    assert _reviewed(home, "2026-01-02").run_once(force=True) == []  # a new date that is overdue too renews nothing
    env = _reviewed(home, "2026-10-12")
    assert [r.source for r in env.run_once(force=True)] == ["confs"] and env.seen.calls
    row = env.source("confs")
    assert row["health"] == "ok" and row["reputation"] >= before


def test_a_suspect_source_comes_back_suspect_when_its_review_is_renewed(home):
    env = _reviewed(home, "2026-10-12")
    env.run_once()
    env.ingestor.set_health("confs", "suspect", "high-taint item")
    _lapse(home)
    env = _reviewed(home, "2026-10-12")
    env.scheduler.sync_sources()
    assert (env.source("confs")["health"], env.source("confs")["health_reason"]) == ("suspect", "high-taint item")


def test_a_renewed_review_ends_no_other_stop(home):
    env = _reviewed(home, "2026-10-12")
    env.run_once()
    for health in ("quarantined", "broken"):
        env.ingestor.set_health("confs", health, "a reason")
        _reviewed(home, "2026-01-01").run_once(force=True)
        env = _reviewed(home, "2026-10-12")
        assert env.run_once(force=True) == []
        assert (env.source("confs")["health"], env.source("confs")["health_reason"]) == (health, "a reason")


def test_a_clock_set_back_does_not_start_a_source_whose_review_lapsed(home):
    """The date in the config is the one that lapsed: only a later one is a renewal, whatever the clock says."""
    env = _reviewed(home, "2026-10-12")
    env.run_once()
    env.clock.advance(400 * 86400)
    assert env.run_once(force=True) == [] and env.source("confs")["health"] == "review_overdue"
    asked = len(env.seen.calls)
    env.clock.advance(-390 * 86400)
    for _ in range(2):
        assert env.run_once(force=True) == []
    assert env.source("confs")["health"] == "review_overdue" and len(env.seen.calls) == asked


def test_a_later_date_that_lapsed_too_is_no_renewal_when_the_clock_goes_back(home):
    _lapse(home)  # 2026-01-01
    env = _reviewed(home, "2026-01-02")
    assert env.run_once(force=True) == []
    env.clock.advance(-250 * 86400)
    assert env.run_once(force=True) == [] and not env.seen.calls
    assert _reviewed(home, "2026-10-12").run_once(force=True)


def test_a_renewed_review_starts_the_source_only_once_it_is_tested(home):
    from ninshubur import admission
    env = _lapse(home)
    env.conn.execute("UPDATE admissions SET record_hash='of the old trust block'")
    env = _reviewed(home, "2026-10-12", admit=False)
    assert env.run_once(force=True) == [] and env.source("confs")["health"] == "review_overdue"
    admission.write(env.conn, env.cfg.sources["confs"], [], how="test", now=env.clock.now())
    assert env.run_once(force=True) and env.source("confs")["health"] == "ok"


def _stopped_by_an_older_version(home, was, stopped_at, *, log=True):
    """That version wrote only "trust review overdue (H8)"; what the source was before stands in logs/policy.jsonl."""
    from ninshubur.logs import now_iso
    env = _reviewed(home, "2026-05-01")
    env.scheduler.sync_sources()
    env.conn.execute("UPDATE sources SET health='review_overdue', health_reason='trust review overdue (H8)'")
    if log:
        env.ingestor.policy_log.write({"ts": now_iso(stopped_at), "event": "health", "source": "confs", "from": was,
                                       "to": "review_overdue", "reason": "trust review overdue (H8)"})
    return env


@pytest.mark.parametrize(("was", "log", "health"), [("ok", True, "ok"), ("suspect", True, "suspect"), ("ok", False, "suspect")])
def test_a_source_stopped_by_an_older_version_comes_back_as_it_was_and_suspect_when_nothing_says(home, was, log, health):
    _stopped_by_an_older_version(home, was, NOW, log=log)
    env = _reviewed(home, "2026-10-12")
    env.scheduler.sync_sources()
    assert env.source("confs")["health"] == health


def test_a_source_stopped_by_an_older_version_needs_a_new_date_too(home):
    day = 86400
    env = _stopped_by_an_older_version(home, "ok", NOW)
    env.clock.advance(-150 * day)  # back to a day on which the review had not lapsed
    assert env.run_once(force=True) == [] and not env.seen.calls
    env = _stopped_by_an_older_version(home, "ok", NOW - 150 * day)  # stopped before this date could lapse: renewed since
    env.clock.advance(-100 * day)
    env.scheduler.sync_sources()
    assert env.source("confs")["health"] == "ok"
