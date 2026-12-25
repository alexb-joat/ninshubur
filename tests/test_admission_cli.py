# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The writers: `sources test`, `sources test --all` and `sources add` leave admission records; a refusal leaves none."""
from __future__ import annotations

import json
import os

import pytest
import yaml

from ninshubur import admission
from ninshubur.db import connect
from tests.conftest import DEFAULT_SOURCES, NOW, SAMPLE_ROUTES, _Clock, make_transport, public_resolver, write_config


@pytest.fixture
def cli(home, capsys, monkeypatch):
    """The real command line over the sample responses: no network, a clock pinned to the samples' date."""
    from ninshubur.__main__ import App, main
    from ninshubur.fetch import Fetcher
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    write_config(home, admit=False)  # these tests are about the records: none to start with
    clock = _Clock()
    routes = dict(SAMPLE_ROUTES)

    def fetcher(self):
        return Fetcher(self.conn, self.policy, self.cfg, self.home, transport=make_transport(routes), resolve=public_resolver,
                       sleep=clock.sleep, now=self.now)

    monkeypatch.setattr(App, "fetcher", property(fetcher))

    def call(*args: str) -> tuple[int, str]:
        code = main(list(args))
        out = capsys.readouterr()
        return code, out.out + out.err

    call.routes = routes  # a test can change an answer before it calls
    return call


def records(home) -> list[tuple[str, str]]:
    conn = connect(home)
    try:
        return [(r["source"], r["how"]) for r in conn.execute("SELECT source, how FROM admissions ORDER BY rowid")]
    finally:
        conn.close()


def test_a_passing_sources_test_writes_a_record_with_the_checklist_rows(cli, home):
    code, out = cli("sources", "test", "acme-jobs")
    assert code == 0 and out.rstrip().endswith("admitted")
    assert records(home) == [("acme-jobs", "sources test")]
    conn = connect(home)
    rec = admission.latest(conn, "acme-jobs")
    assert [c["criterion"] for c in rec.checks] == [f"H{i}" for i in range(1, 9)] and all(c["ok"] for c in rec.checks)
    assert rec.reviewer == "alex" and rec.version
    conn.close()


def test_a_refused_sources_test_writes_no_record(cli, home):
    cli.routes[("boards-api.greenhouse.io", "/v1/boards/acme/jobs")] = {"status": 500, "body": ""}
    code, out = cli("sources", "test", "acme-jobs")
    assert code == 1 and "REFUSED" in out
    assert records(home) == []


def test_test_all_tests_each_enabled_source_one_line_each_and_exits_1_when_any_is_refused(cli, home):
    sources = {k: DEFAULT_SOURCES[k] for k in ("confs", "acme-jobs", "claude-status")}
    sources["paused"] = {**DEFAULT_SOURCES["acme-jobs"], "enabled": False}
    write_config(home, sources, admit=False)
    code, out = cli("sources", "test", "--all")
    assert code == 0, out
    lines = out.strip().splitlines()
    assert [ln.split()[0] for ln in lines[:-1]] == ["acme-jobs", "claude-status", "confs"]  # config order; the paused one is left alone
    assert all(ln.split()[1] == "admitted" for ln in lines[:-1])
    assert lines[-1] == "3 admitted, 0 refused of 3 enabled source(s)"
    assert sorted(n for n, _ in records(home)) == ["acme-jobs", "claude-status", "confs"]

    cli.routes[("boards-api.greenhouse.io", "/v1/boards/acme/jobs")] = {"status": 500, "body": ""}
    code, out = cli("sources", "test", "--all")
    assert code == 1
    lines = out.strip().splitlines()
    assert lines[0].startswith("acme-jobs") and "REFUSED" in lines[0]
    assert lines[-1].startswith("2 admitted, 1 refused of 3 enabled source(s); refused: acme-jobs")
    assert [n for n, _ in records(home)].count("acme-jobs") == 1  # the failed run added nothing for it


EVENTS = {k: DEFAULT_SOURCES[k] for k in ("confs", "event-sites")}


def test_event_sites_with_no_stored_event_is_refused_and_says_why(cli, home):
    write_config(home, EVENTS, admit=False)
    code, out = cli("sources", "test", "event-sites")
    assert code == 1 and "REFUSED" in out
    assert "event-sites has no stored event with a URL to probe" in out
    assert records(home) == []


def test_event_sites_is_tested_on_one_stored_event_page(cli, home):
    """Its hosts come from the events another source stored, so the probe asks the one event page its next run
    would ask first, through the same extra-hosts gate, and H1-H8 all apply."""
    write_config(home, EVENTS, admit=False)
    assert cli("sources", "test", "confs")[0] == 0
    assert cli("run", "--source", "confs", "--force")[0] == 0  # the confs sample stores the events
    code, out = cli("sources", "test", "event-sites")
    assert "  H3 PASS" in out, out
    assert code == 0 and out.rstrip().endswith("admitted"), out
    assert records(home)[-1] == ("event-sites", "sources test")
    log = [json.loads(x) for x in (home / "logs" / "fetch.jsonl").read_text().splitlines()]
    asked = [e["url"] for e in log if e.get("source") == "event-sites" and not e["url"].endswith("/robots.txt")]
    assert len(asked) == 1 and asked[0].split("/")[2] in ("pycon.pt", "www.saastock.com", "growthsummit.example"), asked


def test_sources_test_needs_a_name_or_all(cli):
    code, out = cli("sources", "test")
    assert code == 2 and "--all" in out


def test_sources_test_refuses_a_name_with_all_instead_of_testing_everything(cli, home):
    """`sources test confs --all` used to ignore the name and fetch every enabled source."""
    code, out = cli("sources", "test", "confs", "--all")
    assert code == 2 and "not both" in out and "ninshubur sources test confs" in out
    assert records(home) == [] and not (home / "logs" / "fetch.jsonl").exists()  # nothing asked, nothing recorded


ADD = ["sources", "add", "status-gh", "--adapter", "statuspage", "--param", "host=www.githubstatus.com", "--tier", "0",
       "--owner", "GitHub", "--owner-url", "https://www.githubstatus.com", "--terms-url", "https://docs.github.com/terms",
       "--licence", "public status page", "--rate-limit", "1 req/10 min", "--reviewed-by", "alex"]


def test_sources_add_leaves_a_record_that_fits_the_config_it_wrote(cli, home):
    from ninshubur.config import load_config
    cli.routes[("www.githubstatus.com", "/robots.txt")] = {"status": 404, "body": ""}
    cli.routes[("www.githubstatus.com", "/api/v2/summary.json")] = cli.routes[("status.claude.com", "/api/v2/summary.json")]
    code, out = cli(*ADD)
    assert code == 0 and "admitted: status-gh written to" in out, out
    assert records(home) == [("status-gh", "sources add")]
    conn = connect(home)
    src = load_config(home).sources["status-gh"]
    assert admission.current(conn, src) is not None  # the hash of the config as loaded back equals the one recorded
    conn.close()


def _answer_status_gh(cli):
    cli.routes[("www.githubstatus.com", "/robots.txt")] = {"status": 404, "body": ""}
    cli.routes[("www.githubstatus.com", "/api/v2/summary.json")] = cli.routes[("status.claude.com", "/api/v2/summary.json")]


def test_sources_add_refuses_a_name_that_exists_unless_replace(cli, home):
    _answer_status_gh(cli)
    assert cli(*ADD)[0] == 0
    before = (home / "config.yaml").read_text(encoding="utf-8")
    code, out = cli(*ADD)
    assert code == 2 and "already exists" in out and "--replace" in out
    assert (home / "config.yaml").read_text(encoding="utf-8") == before  # nothing changed
    assert len(list(home.glob("config.yaml.bak-*"))) == 1  # the first add's own copy; the refused call made none
    assert [r for r in records(home) if r[0] == "status-gh"] == [("status-gh", "sources add")]  # no second record either


def test_sources_add_replace_copies_config_first_and_says_where(cli, home):
    _answer_status_gh(cli)
    cli(*ADD)
    before = (home / "config.yaml").read_text(encoding="utf-8")
    first = set(home.glob("config.yaml.bak-*"))
    code, out = cli(*ADD, "--replace", "--owner", "GitHub Inc")
    assert code == 0 and "admitted: status-gh written to" in out, out
    backups = list(set(home.glob("config.yaml.bak-*")) - first)  # even inside one second, the earlier copy is kept
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == before
    assert backups[0].name in out and "comments" in out and "not kept" in out
    assert "GitHub Inc" in (home / "config.yaml").read_text(encoding="utf-8")
    if os.name == "posix":  # Windows has no owner-only mode bits to read back
        assert oct(backups[0].stat().st_mode & 0o777) == "0o600"


def test_a_first_sources_add_with_no_config_makes_no_backup(cli, home):
    _answer_status_gh(cli)
    (home / "config.yaml").unlink()
    code, out = cli(*ADD)
    assert code == 0, out
    assert list(home.glob("config.yaml.bak-*")) == [] and "saved as" not in out


def test_a_renewed_review_is_named_until_sources_test_passes_and_then_the_stop_is_over(cli, home):
    def config(day):
        src = DEFAULT_SOURCES["acme-jobs"]
        write_config(home, {"acme-jobs": {**src, "trust": {**src["trust"], "reviewed_at": day}}}, admit=False)

    config("2026-01-01")
    conn = connect(home)
    conn.execute("INSERT INTO admissions(source, record_hash, adapter, reviewer, admitted_at, checks_json, how, version) "
                 "VALUES ('acme-jobs', 'of an older trust block', 'greenhouse', 'alex', 1, '[]', 'sources test', '0')")
    conn.commit()
    conn.close()
    cli("run")
    code, out = cli("health")
    assert code == 1 and "Past the review date: acme-jobs" in out
    config("2026-10-12")
    code, out = cli("health")
    assert code == 1 and "not tested since: acme-jobs" in out
    assert cli("sources", "test", "acme-jobs")[0] == 0
    code, out = cli("health")
    assert code == 0, out
    assert "health ok" in cli("sources", "review", "acme-jobs")[1]


def test_sources_add_replace_leaves_a_paused_source_paused(cli, home):
    _answer_status_gh(cli)
    cli(*ADD)
    assert cli("sources", "disable", "status-gh")[0] == 0
    assert cli(*ADD, "--replace")[0] == 0
    assert yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))["sources"]["status-gh"]["enabled"] is False
