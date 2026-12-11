# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""``gold build`` asks for a page only through a source a person admitted the normal way (rows G16, G20, G21, G22, G47): no
host, tier or legal basis of its own, no request when no source may ask, and the daemon never plans such a source."""
from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from ninshubur.__main__ import App, main
from ninshubur.adapters.base import all_adapters, get_adapter
from ninshubur.adapters.gold_pages import ADAPTER, HOSTS
from ninshubur.gold import audit as A
from ninshubur.gold import build as B
from ninshubur.ingest import Ingestor
from ninshubur.logs import read_jsonl
from tests.conftest import NOW, make_transport, public_resolver, trust, write_config
from tests.test_gold_build import HTML, OPEN, ROBOTS_OK, app_and_fetcher, build, page_sources, recs, routes_ok

__all__ = ["_close"]


@pytest.fixture(autouse=True)
def _close():
    yield
    while OPEN:
        OPEN.pop().conn.close()


def asked(seen) -> list[str]:
    return [c[1] for c in seen.calls]


def one_arxiv():
    return [r for r in recs() if r.source == "arxiv"][:1]


# ------------------------------------------------------------------------------------------------------ no admitted source

def test_with_no_admitted_source_nothing_is_sent_and_the_sources_add_line_is_shown(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok(), sources={})
    s = build(f, recs(), out)
    assert seen.calls == []
    note = s["hosts"]["arxiv.org"]["note"]
    assert "no admitted source reads pages from arxiv.org" in note
    assert "ninshubur sources add gold-arxiv --adapter page_arxiv --tier 3" in note
    assert "--owner OWNER" in note and "--licence LICENCE" in note          # what a person has to fill in is left blank
    p = B.read_pairs(out / "pairs.jsonl")
    assert all(x["error"].startswith("skipped: no admitted source may ask") and x["sha256"] is None for x in p)
    assert all(h["unadmitted"] for h in s["hosts"].values())


def test_the_command_exits_2_and_prints_the_line_when_no_source_may_ask(home, tmp_path, capsys, monkeypatch):
    write_config(home, sources={})
    sample = tmp_path / "sample.jsonl"
    A.write_sample(sample, recs())
    monkeypatch.setattr(sys, "argv", ["ninshubur"])
    code = main(["gold", "build", "--sample", str(sample), "--out", str(home / "gold")])
    out = capsys.readouterr()
    assert code == 2
    assert "sources add gold-arxiv --adapter page_arxiv" in out.out and "sources add gold-ted --adapter page_ted" in out.out
    assert not (home / "logs" / "fetch.jsonl").exists() or not [
        d for d in read_jsonl(home / "logs" / "fetch.jsonl") if "/abs/" in (d.get("url") or "")]


def test_a_dry_run_names_the_sources_that_could_not_ask(home, tmp_path, capsys):
    # the dry run reads the real clock, so a fixed review date goes overdue (tier 3: 60 days after 2026-10-12, on 11 Dec 2026)
    sources = page_sources(reviewed_at=datetime.now(UTC).date().isoformat())
    del sources["gold-ted"]
    write_config(home, sources=sources)
    sample = tmp_path / "sample.jsonl"
    A.write_sample(sample, recs())
    code = main(["gold", "build", "--sample", str(sample), "--out", str(home / "gold"), "--dry-run"])
    out = capsys.readouterr().out
    assert code == 0 and "ted: would send nothing" in out and "arxiv: would send nothing" not in out


def test_a_source_with_no_current_admission_record_is_not_asked(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok(), admit=False)
    s = build(f, recs(), out)
    assert seen.calls == []
    assert "no current admission record" in s["hosts"]["arxiv.org"]["note"] and "sources test gold-arxiv" in s["hosts"]["arxiv.org"]["note"]


def test_a_source_whose_trust_block_changed_since_its_record_is_not_asked(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    write_config(home, sources=page_sources(licence="another licence"), admit=False)   # edited after the record was written
    OPEN[-1].cfg = __import__("ninshubur.config", fromlist=["load_config"]).load_config(home, policy=OPEN[-1].policy)
    s = build(f, recs(), out)
    assert seen.calls == [] and "no current admission record" in s["hosts"]["arxiv.org"]["note"]


# ------------------------------------------------------------------------------------------------------- review and health

def test_an_overdue_review_sends_nothing(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok(), sources=page_sources(reviewed_at="2026-06-01"))
    s = build(f, recs(), out)
    assert seen.calls == []
    assert "trust review is overdue" in s["hosts"]["arxiv.org"]["note"]
    assert B.read_pairs(out / "pairs.jsonl")[0]["sha256"] is None


@pytest.mark.parametrize("health", ["quarantined", "broken", "review_overdue", "disabled"])
def test_a_source_that_is_not_in_good_health_sends_nothing(home, tmp_path, health):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    app = OPEN[-1]
    ing = Ingestor(app.conn, app.policy, app.cfg, app.home)
    ing.ensure_source(app.cfg.sources["gold-arxiv"], get_adapter("page_arxiv").spec)
    ing.set_health("gold-arxiv", health, "set by the test")
    s = build(f, one_arxiv(), out)
    assert seen.calls == []
    assert health in s["hosts"]["arxiv.org"]["note"] or "paused" in s["hosts"]["arxiv.org"]["note"]


def test_the_fetcher_gate_judges_the_sources_real_health_again(home, tmp_path):
    """Even when the pre-check is bypassed, ``Policy.allow_fetch`` refuses with the source's own health and review date."""
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    app = OPEN[-1]
    ing = Ingestor(app.conn, app.policy, app.cfg, app.home)
    ing.ensure_source(app.cfg.sources["gold-arxiv"], get_adapter("page_arxiv").spec)
    ing.set_health("gold-arxiv", "quarantined", "set by the test")
    real = B.admit.find

    def lenient(app_, source, now=None):    # a pre-check that wrongly says yes, with the health it would pass on
        r = real(app_, source, now)
        return r if isinstance(r, B.admit.PageSource) else B.admit.PageSource(
            app_.cfg.sources[f"gold-{source}"], get_adapter(ADAPTER[source]).spec, "quarantined", None)

    B.admit.find = lenient
    try:
        s = build(f, one_arxiv(), out)
    finally:
        B.admit.find = real
    assert seen.calls == [] and s["hosts"]["arxiv.org"]["refused"] == {"source_health": 1}


def test_the_fetcher_gate_judges_the_sources_real_review_date_again(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok(), sources=page_sources(reviewed_at="2026-06-01"))
    real = B.admit.find
    B.admit.find = lambda app_, source, now=None: B.admit.PageSource(
        app_.cfg.sources[f"gold-{source}"], get_adapter(ADAPTER[source]).spec, "ok", app_.cfg.sources[f"gold-{source}"].review_due_at())
    try:
        s = build(f, one_arxiv(), out)
    finally:
        B.admit.find = real
    assert seen.calls == [] and s["hosts"]["arxiv.org"]["refused"] == {"review_overdue": 1}


def test_an_admitted_and_healthy_source_fetches_and_is_named_in_the_log(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    s = build(f, recs(), out)
    assert s["hosts"]["arxiv.org"]["loaded"] == 2 and s["hosts"]["ted.europa.eu"]["loaded"] == 1
    assert not any(h["unadmitted"] for h in s["hosts"].values())
    names = {d["source"] for d in read_jsonl(home / "logs" / "fetch.jsonl") if "/abs/" in (d.get("url") or "") or "/notice/" in (d.get("url") or "")}
    assert names == {"gold-arxiv", "gold-ted"}


def test_a_source_in_suspect_health_is_still_fetchable_as_for_every_other_source(home, tmp_path):
    f, out, seen = app_and_fetcher(home, tmp_path, routes_ok())
    app = OPEN[-1]
    ing = Ingestor(app.conn, app.policy, app.cfg, app.home)
    ing.ensure_source(app.cfg.sources["gold-arxiv"], get_adapter("page_arxiv").spec)
    ing.set_health("gold-arxiv", "suspect", "set by the test")
    s = build(f, one_arxiv(), out)
    assert s["hosts"]["arxiv.org"]["loaded"] == 1


# ------------------------------------------------------------------------------------------------ the normal way to admit

def test_a_page_source_passes_the_checklist_through_sources_test_and_then_gold_build_asks(home, tmp_path, capsys, monkeypatch):
    """The admission itself: `sources test` reads the probe page once and writes the record; nothing else makes one."""
    from ninshubur.fetch import Fetcher
    clock = SimpleNamespace(t=NOW)

    async def sleep(s):
        clock.t += s
    routes = {("arxiv.org", "/robots.txt"): ROBOTS_OK, ("arxiv.org", "/probe"): {"body": "<html><title>p</title></html>", **HTML}}
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)

    def fetcher(self):
        return Fetcher(self.conn, self.policy, self.cfg, self.home, transport=make_transport(routes), resolve=public_resolver,
                       sleep=sleep, now=lambda: clock.t)
    monkeypatch.setattr(App, "fetcher", property(fetcher))
    only = {"gold-arxiv": page_sources()["gold-arxiv"]}
    write_config(home, sources=only, admit=False)
    code = main(["sources", "test", "gold-arxiv"])
    out = capsys.readouterr()
    assert code == 0 and "admitted" in out.out + out.err and "H4 PASS" in out.out + out.err
    f, gold_out, seen = app_and_fetcher(home, tmp_path, routes_ok(), sources=only, admit=False)
    s = build(f, one_arxiv(), gold_out)
    assert s["hosts"]["arxiv.org"]["loaded"] == 1


def test_a_page_source_without_a_probe_page_cannot_be_admitted(home, capsys, monkeypatch):
    bad = {"gold-arxiv": {"adapter": "page_arxiv", "params": {}, "trust": trust(3, "gold_page.v1", "text/html")}}
    write_config(home, sources=bad, admit=False)
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    code = main(["sources", "test", "gold-arxiv"])
    out = capsys.readouterr()
    assert code != 0 and "probe_url" in out.err


# --------------------------------------------------------------------------------------------- adapters and the schedule

def test_the_four_page_hosts_are_registered_adapters_at_the_least_trusted_tier_and_on_demand():
    adapters = all_adapters()
    for source, host in HOSTS.items():
        spec = adapters[ADAPTER[source]].spec
        assert spec.hosts == frozenset({host}) and spec.default_tier == 3 and spec.on_demand and spec.person_data is False


def test_no_adapter_spec_tier_or_legal_basis_is_written_in_the_gold_package_and_a_host_only_in_the_page_url_shapes():
    """What it checks: no gold file builds an ``AdapterSpec`` or ``SourceConfig`` or names a legal basis or a tier; and a page
    host (as a string literal, with the regex's escaped dots read as dots) appears only in the address shapes of build.py's
    ``PAGE_URL`` (the fixed shape of each source's page addresses, which the page adapter does not decide) and in audit.py's
    one sample line. It does not say that no host is "asserted" in any wider sense."""
    import ast
    from pathlib import Path

    import ninshubur.gold as gold_pkg
    for p in Path(gold_pkg.__file__).parent.glob("*.py"):
        text = p.read_text(encoding="utf-8")
        assert "AdapterSpec(" not in text and "SourceConfig(" not in text, p.name
        assert "legal_basis" not in text and "default_tier" not in text and "public_business_info" not in text, p.name
        tree = ast.parse(text)
        allowed: set[int] = set()
        for node in ast.walk(tree):
            if p.name == "build.py" and isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "PAGE_URL" for t in node.targets):
                allowed |= {id(n) for n in ast.walk(node)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in allowed and p.name != "audit.py":
                for host in HOSTS.values():
                    assert host not in node.value.replace("\\.", "."), (p.name, node.lineno, host)
    shapes = ast.parse((Path(gold_pkg.__file__).parent / "build.py").read_text(encoding="utf-8"))
    in_shapes = {n.value.replace("\\.", ".") for n in ast.walk(shapes) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert all(any(host in s for s in in_shapes) for host in HOSTS.values())       # the shapes do carry the four hosts


def test_the_daemon_never_schedules_a_page_source(home, tmp_path):
    write_config(home, sources=page_sources())
    seen_calls = []
    app = App(transport=make_transport({}, type("S", (), {"calls": seen_calls, "addresses": []})()))
    OPEN.append(app)
    app.scheduler.sync_sources()
    names = {r["name"] for r in app.conn.execute("SELECT name FROM sources")}
    assert set(page_sources()) <= names                                   # they are on the page like any source ...
    assert app.scheduler.due(force=True) == [] and app.scheduler.due(force=True, admitted_only=True) == []   # ... but never due
    reports = asyncio.run(app.scheduler.run_once(force=True, admitted_only=True))
    assert reports == [] and seen_calls == []


def test_run_only_a_page_source_asks_for_nothing(home):
    write_config(home, sources=page_sources())
    calls: list = []
    app = App(transport=make_transport({}, type("S", (), {"calls": calls, "addresses": []})()))
    OPEN.append(app)
    reports = asyncio.run(app.scheduler.run_once(force=True, only="gold-arxiv"))
    assert calls == [] and "not fetchable" in reports[0].note and "gold build" in reports[0].note


def test_the_network_check_does_not_ping_the_page_hosts(home):
    write_config(home, sources=page_sources())
    app = App()
    OPEN.append(app)
    pinged: list = []
    app.scheduler.reachable = lambda host: pinged.append(host) or True
    assert asyncio.run(app.scheduler.network_ready()) is True and pinged == []
