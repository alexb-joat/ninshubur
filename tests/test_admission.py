# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Admission records: what the hash covers, and what a record says."""
from __future__ import annotations

import copy

import pytest

from ninshubur import admission
from ninshubur.config import TRUST_FIELDS, SourceConfig
from ninshubur.db import connect, one
from ninshubur.policy import Check
from tests.conftest import trust

GH = {"adapter": "greenhouse", "params": {"boards": ["acme"]}, "trust": trust(0, "greenhouse_jobs.v1")}


def src(name: str = "acme-jobs", **over) -> SourceConfig:
    d = copy.deepcopy(GH)
    d.update(over)
    return SourceConfig(name=name, adapter=d["adapter"], params=d["params"], trust=d["trust"])


def test_the_same_inputs_give_the_same_hash():
    assert admission.record_hash(src()) == admission.record_hash(src("another-name")) == admission.record_hash(src())
    assert len(admission.record_hash(src())) == 64


@pytest.mark.parametrize("field", TRUST_FIELDS)
def test_changing_any_trust_field_changes_the_hash(field):
    base = src()
    changed = src()
    old = changed.trust[field]
    changed.trust[field] = (old + 1) if isinstance(old, int) else f"{old}-changed"
    assert admission.record_hash(changed) != admission.record_hash(base)


def test_changing_the_adapter_or_the_tier_changes_the_hash():
    assert admission.record_hash(src(adapter="lever")) != admission.record_hash(src())
    other_tier = src()
    other_tier.trust["tier"] = 2
    assert admission.record_hash(other_tier) != admission.record_hash(src())


def test_a_robots_review_changes_the_hash_and_a_missing_one_is_not_a_change():
    with_robots = src()
    with_robots.trust["robots_reviewed_status"] = 403
    assert admission.record_hash(with_robots) != admission.record_hash(src())
    other = src()
    other.trust["robots_reviewed_status"] = 401
    assert admission.record_hash(other) != admission.record_hash(with_robots)


def test_a_reviewed_path_exception_changes_the_hash_and_so_does_each_of_its_fields():
    base = src()
    one = src()
    one.trust.update(robots_reviewed_paths=["/api"], robots_reviewed_terms_url="https://api.example/terms")
    assert admission.record_hash(one) != admission.record_hash(base)
    more = src()
    more.trust.update(robots_reviewed_paths=["/api", "/v2"], robots_reviewed_terms_url="https://api.example/terms")
    other_url = src()
    other_url.trust.update(robots_reviewed_paths=["/api"], robots_reviewed_terms_url="https://api.example/other")
    assert len({admission.record_hash(s) for s in (one, more, other_url)}) == 3


def test_changing_the_board_list_does_not_change_the_hash():
    more = src()
    more.params["boards"] = ["acme", "globex"]
    more.params["companies"] = {"acme": {"name": "Acme Inc"}}
    assert admission.record_hash(more) == admission.record_hash(src())


def test_a_param_that_picks_the_host_changes_the_hash():
    status = SourceConfig("s", "statuspage", {"host": "status.claude.com", "provider": "anthropic"}, trust=trust(0, "statuspage_summary.v1"))
    moved = SourceConfig("s", "statuspage", {"host": "www.githubstatus.com", "provider": "anthropic"}, trust=trust(0, "statuspage_summary.v1"))
    relabelled = SourceConfig("s", "statuspage", {"host": "status.claude.com", "provider": "other"}, trust=trust(0, "statuspage_summary.v1"))
    assert admission.record_hash(moved) != admission.record_hash(status)
    assert admission.record_hash(relabelled) == admission.record_hash(status)


def test_a_feed_url_is_a_host_so_changing_the_feed_list_changes_the_hash():
    feed_trust = trust(2, "feed_entry.v1", "application/rss+xml")
    one = SourceConfig("f", "feed", {"feeds": ["https://blog.example.com/feed.xml"]}, trust=feed_trust)
    other = SourceConfig("f", "feed", {"feeds": ["https://blog.example.org/feed.xml"]}, trust=feed_trust)
    more = SourceConfig("f", "feed", {"feeds": ["https://blog.example.com/feed.xml", "https://news.example.net/atom"]},
                        trust=feed_trust)
    assert len({admission.record_hash(x) for x in (one, other, more)}) == 3


def test_a_record_is_current_until_the_config_stops_matching_it(home):
    conn = connect(home)
    s = src()
    assert admission.current(conn, s) is None
    admission.write(conn, s, [Check("H1", True, "ok"), Check("H8", True, "reviewed")], how="sources test", now=1000.0)
    rec = admission.current(conn, s)
    assert rec is not None and rec.how == "sources test" and rec.reviewer == "alex" and rec.admitted_at == 1000.0
    assert [c["criterion"] for c in rec.checks] == ["H1", "H8"]
    row = one(conn, "SELECT version, adapter FROM admissions WHERE source='acme-jobs'")
    assert row["adapter"] == "greenhouse" and row["version"]
    s.trust["owner"] = "Someone Else"
    assert admission.current(conn, s) is None
    assert admission.latest(conn, "acme-jobs") is not None  # the old record is kept, it just no longer fits


def test_the_newest_record_wins_and_other_sources_do_not_count(home):
    conn = connect(home)
    s = src()
    admission.write(conn, s, [], how="sources test", now=1.0)
    s.trust["owner"] = "Someone Else"
    admission.write(conn, s, [], how="sources add", now=2.0)
    assert admission.current(conn, s).how == "sources add"
    assert admission.current(conn, src("different")) is None


def test_the_refusal_names_the_source_and_the_command():
    assert admission.refusal("acme-jobs") == (
        "source acme-jobs has no current admission record (never tested, or its trust block changed since); "
        "run `ninshubur sources test acme-jobs`")
