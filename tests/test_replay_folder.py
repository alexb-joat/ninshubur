# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``run --replay DIR`` reads saved answers: a DIR that isn't there is refused, and the replay leaves the live crawl as it was."""
import asyncio
import shutil
import sqlite3
from pathlib import Path

import pytest
from conftest import make_transport, public_resolver, trust, write_config

from ninshubur.__main__ import App, main, use_replay

SAMPLES = Path(__file__).parent / "samples"
ROOT = SAMPLES.parents[1]


@pytest.fixture
def cli(home, capsys):
    shutil.copy(ROOT / "config.example.yaml", home / "config.yaml")
    shutil.copy(ROOT / "profiles.example.yaml", home / "profiles.yaml")

    def run(*argv):
        code = main(list(argv))
        got = capsys.readouterr()
        return code, got.out, got.err
    return run


def table(home, sql):
    conn = sqlite3.connect(home / "ninshubur.db")
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


@pytest.mark.parametrize("command", [("run",), ("look", "confs")])
@pytest.mark.parametrize("what", ["missing", "a file"])
def test_a_replay_folder_that_is_none_is_refused(cli, home, tmp_path, command, what):
    where = tmp_path / "samples"
    if what == "a file":
        where.write_text("{}", encoding="utf-8")
    code, out, err = cli(*command, "--replay", str(where))
    assert (code, out) == (2, "")
    assert err == f"refused: --replay {where} is not a folder; name the folder that holds the saved answers\n"
    if command[0] == "run":
        assert table(home, "SELECT count(*) FROM fetches") == [(0,)]


def test_a_replay_is_one_run_not_a_daemon(cli, monkeypatch):
    async def daemon(self):
        print("the daemon started")  # it would run until it is killed
    monkeypatch.setattr("ninshubur.schedule.Scheduler.daemon", daemon)
    with pytest.raises(SystemExit) as e:
        cli("run", "--daemon", "--replay", str(SAMPLES))
    assert e.value.code == 2


JOBS = {"acme-jobs": {"adapter": "greenhouse", "params": {"boards": ["acme"]}, "trust": trust(0, "hiring.v1")}}
LIVE_JOB = {"absolute_url": "https://boards.greenhouse.io/acme/jobs/77", "id": 77, "title": "Sales Lead", "location": {"name": "Porto"},
            "updated_at": "2026-10-05T10:00:00-04:00", "first_published": "2026-10-01T09:00:00-04:00"}
SHARED_JOB = {**LIVE_JOB, "absolute_url": "https://boards.greenhouse.io/acme/jobs/1001", "id": 1001, "title": "Growth Lead"}  # the samples have a 1001 too


@pytest.fixture
def crawled(home, cli, monkeypatch):
    """A folder whose job board was read once, as the live crawl leaves it."""
    write_config(home, sources=JOBS)

    async def no_sleep(_s):
        return None
    app = App()
    use_replay(app, make_transport({("boards-api.greenhouse.io", "/robots.txt"): {"status": 404, "body": ""},
                                    ("boards-api.greenhouse.io", "/v1/boards/acme/jobs"): {
                                        "body": {"jobs": [LIVE_JOB, SHARED_JOB]}, "etag": '"live"'}}), public_resolver, pace=True)
    app.fetcher.gate.sleep = no_sleep
    report, = asyncio.run(app.scheduler.run_once())
    asyncio.run(app.fetcher.aclose())
    app.conn.close()
    assert (report.stored, report.errors) == (2, 0), report
    return home


SOURCES, PAGES = "SELECT * FROM sources", "SELECT * FROM fetch_state ORDER BY key"
OPEN = "SELECT uid, title, last_seen_at, gone_at FROM items WHERE title IN ('Sales Lead', 'Growth Lead') ORDER BY uid"


@pytest.mark.parametrize("samples", [SAMPLES, None], ids=["answers", "no answers"])
def test_a_replay_leaves_the_next_live_run_alone(cli, crawled, tmp_path, samples):
    before = [table(crawled, q) for q in (SOURCES, PAGES)]
    code, out, _ = cli("run", "--force", "--replay", str(samples or tmp_path))
    assert code == 0 and "fetched 1" in out
    names = [c[1] for c in table(crawled, "PRAGMA table_info(sources)")]
    was, now = (dict(zip(names, rows[0], strict=True)) for rows in (before[0], table(crawled, SOURCES)))
    assert {k: v for k, v in now.items() if v != was[k] and k != "updated_at"} == {}
    assert table(crawled, PAGES) == before[1]


def test_a_replay_closes_and_renews_no_real_job(cli, crawled):
    before = table(crawled, OPEN)
    assert len(before) == 2 and "stored 2" in cli("run", "--force", "--replay", str(SAMPLES))[1]
    assert table(crawled, OPEN) == before


def test_a_replay_in_a_new_folder_leaves_every_source_due(cli, home):
    write_config(home, sources=JOBS)
    out = cli("run", "--replay", str(SAMPLES))[1]
    assert "stored 3" in out and out.splitlines()[0].endswith("next: not moved by a replay")
    assert table(home, "SELECT next_due_at, last_run_at, fail_count, state FROM sources") == [(0, None, 0, "{}")]
    assert "acme-jobs" in cli("run", "--replay", str(SAMPLES))[1]  # still due
    assert table(home, "SELECT count(*) FROM items") == [(3,)]


def test_a_replay_renews_no_stored_company(cli, crawled):
    """A sample row that links to a stored company or person counts, and leaves its date and retention period alone."""
    stored = "SELECT id, key, name, fetched_at, retention_until, source FROM entities ORDER BY id"
    before = table(crawled, stored)
    links = table(crawled, "SELECT count(*) FROM item_entities")
    assert before and "stored 2" in cli("run", "--force", "--replay", str(SAMPLES))[1]
    assert table(crawled, "SELECT count(*) FROM item_entities") > links  # a sample row did link to one
    assert table(crawled, stored)[:len(before)] == before
