# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Guardrail G3's reviewed path exception at the command line: `sources add`, `sources test`, `sources`, the checklist's
robots line and the refusal message. The fetcher's own conditions are tested in test_fetch.py; the two trust fields in
test_config.py."""
from __future__ import annotations

import pytest
import yaml

import ninshubur.__main__ as cli_mod
from ninshubur.logs import read_jsonl
from tests.conftest import NOW, make_transport, public_resolver, trust, write_config, write_profiles

HOST = "api.ashbyhq.com"
BOARD = "/posting-api/job-board/acme"
TERMS = "https://api.example/terms-of-use"
STAR = "User-agent: *\nDisallow: /posting-api\n"
NAMED = "User-agent: Ninshubur\nDisallow: /posting-api\n\nUser-agent: *\nDisallow: /posting-api\n"


def _routes(robots: str) -> dict:
    from tests.conftest import load_sample
    return {(HOST, "/robots.txt"): {"body": robots, "headers": {"Content-Type": "text/plain"}},
            (HOST, BOARD): {"body": load_sample("ashby/jobs.json"), "etag": 'W/"a1"'}}


def _app(home, monkeypatch, robots: str):
    write_profiles(home)
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    monkeypatch.setattr("ninshubur.fetch.resolve_host", public_resolver)
    real = cli_mod.App
    monkeypatch.setattr(cli_mod, "App", lambda **kw: real(transport=make_transport(_routes(robots)), **kw))


BASE = ["sources", "add", "ab-jobs", "--adapter", "ashby", "--param", "boards=[acme]", "--tier", "0",
        "--owner", "Example API owner", "--owner-url", "https://api.example/about",
        "--terms-url", TERMS, "--licence", "public API", "--rate-limit", "ETag; <= 4/day", "--reviewed-by", "alex"]
FLAGS = ["--robots-reviewed-path", "/posting-api", "--robots-reviewed-terms-url", TERMS]


def _policy(home):
    return read_jsonl(home / "logs" / "policy.jsonl")


def test_sources_add_refuses_a_disallowed_api_path_and_names_the_two_fields(home, capsys, monkeypatch):
    write_config(home, {})
    _app(home, monkeypatch, STAR)
    assert cli_mod.main(BASE) == 1
    out = capsys.readouterr()
    assert "H2 FAIL" in out.out and "REFUSED" in out.err and "ab-jobs" not in (home / "config.yaml").read_text()
    reason = [e for e in _policy(home) if e["event"] == "refused_fetch"][-1]["reason"]
    assert "disallows /posting-api/job-board/acme" in reason and "read the site's terms" in reason
    assert "robots_reviewed_paths" in reason and "robots_reviewed_terms_url" in reason and "source ab-jobs" in reason


def test_sources_add_with_the_two_flags_admits_it_and_the_checklist_never_reads_as_a_plain_pass(home, capsys, monkeypatch):
    write_config(home, {})
    _app(home, monkeypatch, STAR)
    assert cli_mod.main(BASE + FLAGS) == 0
    out = capsys.readouterr().out
    h2 = [line for line in out.splitlines() if " H2 " in line][0]
    assert "H2 PASS" in h2 and "allowed by a reviewed exception" in h2 and "/posting-api" in h2 and TERMS in h2
    assert "robots allows" not in h2
    assert f"reviewed robots exception recorded for /posting-api (terms: {TERMS})" in out
    saved = yaml.safe_load((home / "config.yaml").read_text())["sources"]["ab-jobs"]["trust"]
    assert saved["robots_reviewed_paths"] == ["/posting-api"] and saved["robots_reviewed_terms_url"] == TERMS
    events = [e for e in _policy(home) if e["event"] == "robots_reviewed_path_exception"]
    assert events and events[0]["prefix"] == "/posting-api" and events[0]["terms_url"] == TERMS and events[0]["source"] == "ab-jobs"


def test_sources_add_where_robots_txt_names_ninshubur_is_refused_even_with_the_flags_and_offers_no_fix(home, capsys, monkeypatch):
    write_config(home, {})
    _app(home, monkeypatch, NAMED)
    assert cli_mod.main(BASE + FLAGS) == 1
    assert "H2 FAIL" in capsys.readouterr().out and "ab-jobs" not in (home / "config.yaml").read_text()
    reasons = [e["reason"] for e in _policy(home) if e["event"] == "refused_fetch"]
    assert reasons and all("robots_reviewed" not in r for r in reasons)  # a site that names us means us
    assert not [e for e in _policy(home) if e["event"] == "robots_reviewed_path_exception"]


@pytest.mark.parametrize("extra, words", [
    (["--robots-reviewed-path", "/posting-api"], "without robots_reviewed_terms_url"),
    (["--robots-reviewed-terms-url", TERMS], "without robots_reviewed_paths"),
    (["--robots-reviewed-path", "/", "--robots-reviewed-terms-url", TERMS], "longer than /"),
    (["--robots-reviewed-path", "/a", "--robots-reviewed-path", "/b", "--robots-reviewed-path", "/c",
      "--robots-reviewed-path", "/d", "--robots-reviewed-terms-url", TERMS], "1 to 3 path prefixes (4 given)"),
    (["--robots-reviewed-path", "/posting-api", "--robots-reviewed-terms-url", "http://api.example/terms"], "valid https URL"),
])
def test_sources_add_refuses_a_bad_pair_before_any_request_and_says_the_fix(home, capsys, monkeypatch, extra, words):
    write_config(home, {})
    _app(home, monkeypatch, STAR)
    assert cli_mod.main(BASE + extra) == 2
    assert words in capsys.readouterr().err and "ab-jobs" not in (home / "config.yaml").read_text()
    assert not (home / "logs" / "policy.jsonl").exists() or not [e for e in _policy(home) if e["event"] == "refused_fetch"]


def _with_exception(home):
    write_config(home, {"ab-jobs": {
        "adapter": "ashby", "params": {"boards": ["acme"], "companies": {"acme": {"name": "Acme Inc", "domain": "acme.example"}}},
        "trust": trust(0, "ashby_jobs.v1", robots_reviewed_paths=["/posting-api"], robots_reviewed_terms_url=TERMS)}})


def test_the_sources_listing_shows_the_exception(home, capsys):
    _with_exception(home)
    assert cli_mod.main(["sources", "list"]) == 0
    line = capsys.readouterr().out.splitlines()[0]
    assert "ab-jobs" in line and f"robots exception for /posting-api (terms: {TERMS})" in line


def test_sources_test_shows_the_exception_and_its_checklist_line(home, capsys, monkeypatch):
    _with_exception(home)
    _app(home, monkeypatch, STAR)
    assert cli_mod.main(["sources", "test", "ab-jobs"]) == 0
    out = capsys.readouterr().out
    assert f"reviewed robots exception recorded for /posting-api (terms: {TERMS})" in out
    assert "H2 PASS" in out and "allowed by a reviewed exception" in out and "robots allows" not in out


def test_sources_test_of_a_source_without_the_fields_reads_a_plain_pass_where_robots_allows(home, capsys, monkeypatch):
    write_config(home, {"ab-jobs": {
        "adapter": "ashby", "params": {"boards": ["acme"], "companies": {"acme": {"name": "Acme Inc", "domain": "acme.example"}}},
        "trust": trust(0, "ashby_jobs.v1")}})
    _app(home, monkeypatch, "User-agent: *\nAllow: /\n")
    assert cli_mod.main(["sources", "test", "ab-jobs"]) == 0
    out = capsys.readouterr().out
    assert "robots allows" in out and "reviewed exception" not in out and "reviewed robots exception" not in out
