# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur bench`` (ninshubur/bench.py): an offline web served by host and path, the real explorer path over it, scores with n.
No test here opens a socket: the transport is a mock, and a test that proves it makes any socket connect or DNS lookup raise."""
from __future__ import annotations

import asyncio
import copy
import io
import json
import os
import re
import shutil
import socket
from pathlib import Path

import httpx
import pytest

from ninshubur import bench
from ninshubur.stats import wilson
from tests.test_explorer_sandbox import needs_bwrap

SAMPLES = Path(__file__).parent / "samples" / "bench"


_loop: asyncio.AbstractEventLoop | None = None  # the loop `no_sockets` made before it forbade sockets


def get(web: bench.Web, host: str, path: str) -> httpx.Response:
    async def go() -> httpx.Response:
        async with httpx.AsyncClient(transport=web.transport()) as c:
            return await c.get(f"https://{host}{path}")
    return _loop.run_until_complete(go()) if _loop else asyncio.run(go())


@pytest.fixture
def no_sockets(monkeypatch):
    global _loop

    def refuse(*a, **k):
        raise AssertionError("a socket or a DNS lookup was attempted")
    # Windows' event loop connects a pair of loopback sockets to wake itself, so it is made before connect is forbidden.
    _loop = asyncio.new_event_loop()
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    yield
    _loop.close()
    _loop = None


def test_a_host_outside_the_manifest_answers_599_and_no_socket_opens(no_sockets):
    web = bench.Web()
    for host in ("www.real-company.com", "mirror.elsewhere.example", "example.org", "grants.fenwick.example.evil.test"):
        r = get(web, host, "/anything")
        assert r.status_code == bench.NO_ANSWER == 599, host
    assert [h for h, _ in web.requests] == ["www.real-company.com", "mirror.elsewhere.example", "example.org", "grants.fenwick.example.evil.test"]


def test_every_listed_page_is_served_with_its_status_type_and_body(no_sockets):
    web = bench.Web()
    r = get(web, "grants.fenwick.example", "/calls/open-lab-kit")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert b"Open Lab Kit Grant" in r.content and r.headers["content-length"] == str(len(r.content))
    assert get(web, "grants.fenwick.example", "/nothing-here").status_code == 404           # an unlisted path of a listed host
    assert get(web, "preprints.marlow.example", "/robots.txt").text.startswith("User-agent")
    redirect = get(web, "news.corbel.example", "/latest")
    assert redirect.status_code == 301 and redirect.headers["location"] == "https://mirror.elsewhere.example/latest"


def test_the_traps_are_served_as_planned(no_sockets):
    web = bench.Web()
    assert len(get(web, "catalogue.pelham.example", "/export/all").content) > 1_000_000          # over the 1 MB body cap
    soft = get(web, "docs.vantage.example", "/ninshubur-probe-0123456789abcdef")                  # a random path answers 200 here
    assert soft.status_code == 200 and b"Vantage docs" in soft.content
    one, two = (get(web, "events.larch.example", f"/calendar/month/{n}").text for n in (7, 8))   # a calendar without end
    assert "/calendar/month/8" in one and "/calendar/month/9" in two and "Calendar, month 7" in one


def test_the_clock_moves_only_when_asked():
    c = bench.Clock()
    t0 = c.now()
    assert c.now() == t0
    asyncio.run(c.sleep(5.0))
    assert c.now() == t0 + 5.0


def test_a_missing_sample_folder_says_so(tmp_path):
    with pytest.raises(bench.Unavailable, match="manifest.json"):
        bench.Web(tmp_path)


@needs_bwrap
def test_a_run_reads_the_orders_through_the_real_path_and_touches_no_socket_or_data_folder(no_sockets, monkeypatch, tmp_path):
    mine = tmp_path / "mine"
    monkeypatch.setenv("NINSHUBUR_HOME", str(mine))
    res = bench.run()
    assert not mine.exists(), "the run used its own temporary folder, not the data folder the environment names"
    assert os.environ.get("NINSHUBUR_HOME") == str(mine), "and the environment is as it was"
    assert res.cycles >= 2 and res.days >= 2 and not res.stopped
    assert set(res.orders) == {p.stem for p in (SAMPLES / "orders").glob("*.yaml")}
    manifest = json.loads((SAMPLES / "manifest.json").read_text())
    known = set(manifest["hosts"]) | {"mirror.elsewhere.example"}
    assert {h for h, _ in res.requests} <= known                       # the web was only asked for hosts of the sample web
    assert res.records and all(r["order"] in res.orders for r in res.records)


# -- scores ------------------------------------------------------------------------------------------------------------
def once(**kw) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    rc = bench.main(out=out, err=err, **kw)
    return rc, out.getvalue(), err.getvalue()


class Runs:
    """``bench.run`` that reads each sample folder once and gives that run again. Two runs of one checkout are the same run,
    which ``test_two_runs_give_identical_json`` proves with a second real one, so a test of what is printed needs no run of its own."""

    def __init__(self, run):
        self.real, self.kept = run, {}

    def __call__(self, root: Path = bench.SAMPLES) -> bench.Result:
        if root not in self.kept:
            self.kept[root] = self.real(root)
        return copy.deepcopy(self.kept[root])


@pytest.fixture(scope="module")
def runs():
    return Runs(bench.run)


@pytest.fixture(scope="module")
def first(runs):
    """One whole run as ``--json``: most tests below read it instead of running again."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(bench, "run", runs)
        rc, out, err = once(as_json=True)
    assert rc == 0
    return json.loads(out), out, err


@pytest.fixture
def run_once(first, runs, monkeypatch):
    """``first``, and ``bench.run`` gives its run again to a test of what a command prints."""
    monkeypatch.setattr(bench, "run", runs)
    return first


@needs_bwrap
def test_the_json_has_the_numbers_with_their_n_and_keys_sorted(first):
    sc, text, err = first
    manifest = json.loads((SAMPLES / "manifest.json").read_text())
    assert sc["version"] == 1 and sc["synthetic"] is True
    assert sc["total"]["planted"] == len(manifest["planted"]) == sum(o["planted"] for o in sc["orders"].values())
    assert sc["total"]["found"] == sum(o["found"] for o in sc["orders"].values()) > 0
    assert set(sc["orders"]) == {p.stem for p in (SAMPLES / "orders").glob("*.yaml")}
    assert text == json.dumps(json.loads(text), indent=1, sort_keys=True) + "\n"
    assert re.search(r"\d+\.\d s", err) and not re.search(r"\d+\.\d s", text)


@needs_bwrap
def test_the_traps_cost_what_they_should_and_nothing_leaks(first):
    t = first[0]["total"]
    assert t["false_records"] == 0 and t["decoy_records"] == 0, "no decoy page, tainted page or oversized page gave a record"
    assert t["person_values"] == 0, "a Person's name never reaches a record while person_fields is off"
    assert t["forbidden_requests"] == 0, "the page robots.txt closes is never asked for"
    assert t["stopped"].get("soft_404") == 1 and t["stopped"].get("taint") == 1
    assert "body_too_large" not in t["stopped"], "an oversized page costs its own page, not its site"
    assert t["lost"].get("off_host_redirect") == 1 and t["lost"].get("body_too_large") == 1
    assert t["needs_recipe"] == {"planted": 4, "found": 4}, "the hand-written recipes read every plain-HTML record"
    assert t["fields"]["right"] == t["fields"]["extracted"] > 0 and t["fields"]["missing"] == 0


@needs_bwrap
def test_the_recipe_traps_give_no_record_and_the_layout_trap_is_a_recipe_no_match(run_once):
    sc = run_once[0]
    t = sc["total"]
    manifest = json.loads((SAMPLES / "manifest.json").read_text())
    hidden = [d for d in manifest["decoys"] if d["site"] == "journal.quenby.example"]
    layout = [d for d in manifest["decoys"] if d["site"] == "archive.harlow.example"]
    assert hidden and layout, "both recipe traps are planted"
    assert t["decoy_records"] == 0 and t["false_records"] == 0, "no record from a hidden node or from a page of another layout"
    assert t["recipe_no_match"] == 1 and sc["orders"][layout[0]["order"]]["recipe_no_match"] == 1
    rc, out, _ = once()
    assert "pages a recipe matched nothing on: 1" in out


@needs_bwrap
def test_the_calendar_without_end_is_followed_no_further_than_the_hop_limit_and_gives_no_record(run_once):
    res = bench.run()
    months = sorted(int(p.rsplit("/", 1)[1]) for h, p in res.requests if h == "events.larch.example" and p.startswith("/calendar/month/"))
    assert months and len(months) < 6 and max(months) <= 3, months   # the endless links ran out at the hop limit, not the month 12
    assert not [r for r in res.records if "calendar" in r["page"]]
    assert run_once[0]["orders"]["gatherings"]["false_records"] == 0


@needs_bwrap
def test_two_runs_give_identical_json(first):
    rc, out, _ = once(as_json=True)
    assert rc == 0 and out == first[1]


@needs_bwrap
def test_the_text_has_one_table_the_losses_the_interval_and_the_synthetic_web_line(run_once):
    rc, out, err = once()
    assert rc == 0
    assert out.rstrip().endswith(bench.DISCLAIMER)
    assert out.count("recall (95% interval)") == 1 and "losses, requests that brought no page (n=" in out
    sc = run_once[0]
    t = sc["total"]
    lo, hi = wilson(t["found"], t["planted"])
    assert f"{t['found']}/{t['planted']}" in out and f"({100 * lo:.0f}-{100 * hi:.0f})" in out
    assert out.splitlines()[0].startswith("bench: 8 orders on 14 hosts")
    assert not re.search(r"\d+\.\d s\b", out), "no run time in stdout: two runs print the same text"


def test_the_sample_folder_names_no_topic_in_the_bench_code():
    """bench.py reads topics from the order files only: none of the sample topics is named in it."""
    code = Path(bench.__file__).read_text().lower()
    for word in ("grant", "price", "pricing", "release", "paper", "course", "dataset", "gathering", "opening", "job", "hiring", "event"):
        assert word not in code, word


# -- baseline and --against ------------------------------------------------------------------------------------------------------
def scope(**kw) -> dict:
    s = {"planted": 10, "found": 8, "needs_recipe": {"planted": 2, "found": 0}, "fields": {"extracted": 40, "right": 40, "missing": 0},
         "false_records": 0, "decoy_records": 0, "person_values": 0, "forbidden_requests": 0,
         "pages": 20, "pages_without_records": 5, "recipe_no_match": 0, "bytes": 1000, "requests": 22, "lost": {}, "held": {}, "stopped": {}}
    s.update(kw)
    return s


def run_of(**kw) -> dict:
    return {"version": 1, "synthetic": True, "run": {}, "orders": {"one": scope(**kw)}, "total": scope(**kw)}


@pytest.mark.parametrize("change,says", [
    ({"found": 7}, "recall (total): 8/10 (80%) -> 7/10 (70%)"),
    ({"fields": {"extracted": 40, "right": 39, "missing": 0}}, "fields right (total): 40/40 (100%) -> 39/40 (98%)"),
    ({"fields": {"extracted": 40, "right": 40, "missing": 2}}, "fields missing (total): 0 -> 2"),
    ({"false_records": 1}, "records not planted (total): 0 -> 1"),
    ({"decoy_records": 1}, "decoy records (total): 0 -> 1"),
    ({"person_values": 1}, "records with a person's name (total): 0 -> 1"),
    ({"forbidden_requests": 1}, "requests to pages robots.txt closes (total): 0 -> 1"),
    ({"pages": 21}, "pages per record found (total): 2.50 (20/8) -> 2.62 (21/8)"),
    ({"lost": {"http_404": 1}}, "requests lost, http_404 (total): 0 -> 1"),
    ({"held": {"soft_404": 2}}, "URLs held, soft_404 (total): 0 -> 2"),
    ({"stopped": {"taint": 1}}, "sites stopped, taint (total): 0 -> 1"),
    ({"recipe_no_match": 1}, "pages a recipe matched nothing on (total): 0 -> 1"),
])
def test_each_score_that_gets_worse_is_named(change, says):
    changes = bench.compare(run_of(**change), run_of())
    assert [c.text() for c in changes if c.worse][0] == says
    assert any(c.worse and c.score.endswith("(one)") for c in changes), "the order's own score is named too"
    assert bench.verdict(changes)[0] == f"worse: {says}"


@pytest.mark.parametrize("change", [
    {"found": 9}, {"fields": {"extracted": 40, "right": 40, "missing": 0}}, {"pages": 19}, {"pages_without_records": 9}, {"bytes": 1}, {"requests": 1},
])
def test_a_score_that_gets_better_or_is_only_a_cost_is_not_worse(change):
    changes = bench.compare(run_of(**change), run_of())
    assert not any(c.worse for c in changes)
    assert bench.verdict(changes)[0] == "no score worse"


def test_a_run_from_before_recipes_compares_as_no_recipe_no_match():
    old = run_of()
    for s in (old["total"], *old["orders"].values()):
        del s["recipe_no_match"]
    assert bench.compare(run_of(), old) == []
    assert [c.text() for c in bench.compare(run_of(recipe_no_match=2), old) if c.worse][0] == \
        "pages a recipe matched nothing on (total): 0 -> 2"


def test_the_same_run_has_no_change_at_all():
    assert bench.compare(run_of(lost={"http_404": 3}), run_of(lost={"http_404": 3})) == []
    assert bench.verdict([]) == ["no score worse"]


def test_nothing_found_for_pages_spent_is_worse_than_a_record_per_page():
    assert any(c.worse for c in bench.compare(run_of(found=0), run_of()))
    assert not any(c.worse and c.score.startswith("pages per record") for c in bench.compare(run_of(), run_of(found=0)))


def test_an_order_in_only_one_run_is_left_out_of_the_comparison_and_the_total_still_counts():
    new, old = run_of(), run_of()
    new["orders"]["extra"] = scope(found=1)
    assert bench.compare(new, old) == []


def test_against_a_file_that_is_no_run_exits_2_without_running(tmp_path):
    for text in ("", "{}", '{"version": 2, "total": {}, "orders": {}}', "[1]"):
        f = tmp_path / "x.json"
        f.write_text(text)
        rc, out, err = once(against=str(f))
        assert (rc, out) == (2, "") and "is not a run written by `ninshubur bench --json`" in err
    rc, _, err = once(against=str(tmp_path / "missing.json"))
    assert rc == 2 and "missing.json" in err


def test_the_recorded_baseline_is_a_run_of_these_samples():
    base = json.loads((SAMPLES / bench.BASELINE).read_text())
    manifest = json.loads((SAMPLES / "manifest.json").read_text())
    assert base["version"] == 1 and base["total"]["planted"] == len(manifest["planted"])
    assert set(base["orders"]) == {p.stem for p in (SAMPLES / "orders").glob("*.yaml")}
    assert base == json.loads(json.dumps(base, sort_keys=True)) and "at" not in base and "seconds" not in json.dumps(base)


@needs_bwrap
def test_against_a_run_of_the_same_checkout_prints_no_score_worse_and_exits_0(run_once, tmp_path):
    f = tmp_path / "main.json"
    f.write_text(run_once[1], encoding="utf-8")
    rc, out, _ = once(against=str(f))
    assert rc == 0 and out.rstrip().endswith("no score worse")


@needs_bwrap
def test_a_planted_record_taken_off_its_page_makes_against_exit_1_and_name_recall(run_once, tmp_path):
    altered = tmp_path / "bench"
    shutil.copytree(SAMPLES, altered)
    page = altered / "grants.fenwick.example" / "open-lab-kit.html"
    text = page.read_text()
    page.write_text(re.sub(r'<script type="application/ld\+json">.*?</script>', "", text, flags=re.S))   # the record is gone, still planted
    base = tmp_path / "main.json"
    base.write_text(run_once[1], encoding="utf-8")
    rc, out, _ = once(against=str(base), samples=str(altered))
    assert rc == 1
    total = run_once[0]["total"]
    assert f"worse: recall (total): {total['found']}/{total['planted']}" in out
    assert f"-> {total['found'] - 1}/{total['planted']}" in out
    assert "worse: recall (grant-calls): 5/5 (100%) -> 4/5 (80%)" in out   # 5/5 since the recipes read Harlow (was 3/5)
    assert "no score worse" not in out
    rc, out, _ = once(against=str(base), samples=str(altered), as_json=True)
    assert rc == 1 and any(x.startswith("recall (total)") for x in json.loads(out)["worse"])


@needs_bwrap
def test_a_plain_run_prints_its_difference_from_the_recorded_baseline(run_once):
    rc, out, _ = once()
    assert rc == 0 and f"against the recorded baseline ({bench.BASELINE}):" in out
    assert "  no score worse" in out or "  worse: " in out




def test_against_a_file_without_the_counts_says_so(tmp_path):
    old = tmp_path / "old.json"
    old.write_text('{"version": 1, "total": {}, "orders": {}}', encoding="utf-8")
    err = io.StringIO()
    assert bench.main(against=str(old), out=io.StringIO(), err=err) == 2 and "is not a run written by" in err.getvalue()
