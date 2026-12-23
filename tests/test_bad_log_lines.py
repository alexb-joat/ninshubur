# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One bad byte or one torn line in a JSONL file does not stop a reader or swallow the next record."""
from __future__ import annotations

from ninshubur import heartbeat, logs, settings, uptime, uptime_backfill
from ninshubur.gold import pages
from tests.test_gold_build import app_and_fetcher, build, recs, routes_ok

BAD = b'{"n":0,"x":"\xff\xfe"}\n'


def test_read_jsonl_skips_a_line_that_is_not_utf8(tmp_path):
    p = tmp_path / "a.jsonl"
    p.write_bytes(b'{"n":1}\n' + BAD + b'{"n":2}\n')
    assert logs.read_jsonl(p) == [{"n": 1}, {"n": 2}]
    assert logs.read_jsonl(p, limit=1) == [{"n": 2}]


def test_fetch_times_skips_a_line_that_is_not_utf8(tmp_path):
    p = tmp_path / "logs" / "fetch.jsonl"
    p.parent.mkdir()
    p.write_bytes(b'{"ts":"1970-01-01T00:00:10+0000"}\n' + BAD + b'{"ts":"1970-01-01T00:00:20+0000"}\n')
    assert uptime.fetch_times(tmp_path, 0, 100) == [10, 20]


def test_heartbeat_read_skips_a_line_that_is_not_utf8(tmp_path):
    heartbeat.beat(tmp_path, "daemon", now=10, due=True, worked=True, period_s=60)
    with open(heartbeat.day_file(tmp_path, 10, "daemon"), "ab") as f:
        f.write(BAD)
    heartbeat.beat(tmp_path, "daemon", now=20, due=True, worked=True, period_s=60)
    assert [b["at"] for b in heartbeat.read(tmp_path, 0, 100)] == [10, 20]


def test_backfill_load_skips_a_line_that_is_not_utf8(tmp_path):
    good = b'{"at":%d,"who":"explorer","period_s":3600,"reconstructed":true}\n'
    p = uptime_backfill.path(tmp_path)
    p.parent.mkdir(parents=True)
    p.write_bytes(good % 10 + BAD + good % 20)
    assert [b["at"] for b in uptime_backfill.load(tmp_path)] == [10, 20]


TORN = b'{"n":1}\n{"n":2,"cut'


def test_the_run_log_keeps_the_record_after_a_torn_line(tmp_path):
    p = tmp_path / "a.jsonl"
    p.write_bytes(TORN)
    logs.JsonlLog(p).write({"n": 3, "ts": "t"})
    logs.JsonlLog(p).write({"n": 4, "ts": "t"})
    assert [r["n"] for r in logs.read_jsonl(p)] == [1, 3, 4]
    assert b"\n\n" not in p.read_bytes()


def test_an_audit_line_after_a_torn_one_is_read_back(tmp_path):
    p = tmp_path / settings.AUDIT
    p.parent.mkdir()
    p.write_bytes(TORN)
    settings._append_audit(p, {"id": 3, "event": "apply"})
    assert [r.get("id") for r in settings.read_audit(tmp_path)] == [None, 3]


def test_a_beat_after_a_torn_one_is_read_back(tmp_path):
    p = heartbeat.day_file(tmp_path, 10, "daemon")
    p.parent.mkdir(parents=True)
    p.write_bytes(b'{"at":5,"who":"dae')
    heartbeat.beat(tmp_path, "daemon", now=10, due=True, worked=True, period_s=60)
    assert [b["at"] for b in heartbeat.read(tmp_path, 0, 100)] == [10]


def test_gold_build_adds_its_summary_after_a_bad_and_torn_line(home, tmp_path):
    f, out, _ = app_and_fetcher(home, tmp_path, routes_ok())
    out.mkdir(parents=True, exist_ok=True)
    old = BAD + b'{"at":"cut'
    (out / "build-summary.jsonl").write_bytes(old)
    build(f, recs(), out)
    assert (out / "build-summary.jsonl").read_bytes().startswith(old + b"\n")
    assert "hosts" in logs.read_jsonl(out / "build-summary.jsonl")[-1]


def test_forget_reads_past_a_pairs_line_that_is_not_utf8_and_keeps_its_bytes(tmp_path):
    good = b'{"n": %d, "v": %d}\n'
    one, two = good % (1, pages.PAIRS_VERSION), good % (2, pages.PAIRS_VERSION)
    bad = b'{"v": %d, "x": "\xff\xfe"}\n' % pages.PAIRS_VERSION
    (tmp_path / pages.PAIRS).write_bytes(one + bad + two)
    lines, bad_at = pages._pairs_of(tmp_path)
    assert [x["n"] for x in lines if isinstance(x, dict)] == [1, 2] and bad_at == [2]
    pages._write_lines(tmp_path, lines)
    assert (tmp_path / pages.PAIRS).read_bytes() == one + bad + two
