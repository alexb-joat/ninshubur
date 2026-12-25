# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``order apply`` queues the order's sites through the frontier's own door (explorer/reach/orders.py): a site lands as a candidate on the
trial ladder's first rung with the order's id, naming a site admits nothing, and the gate refuses what it refuses for any URL."""
from __future__ import annotations

import json
import sqlite3

import pytest
import yaml

from ninshubur import ordercli, orders
from ninshubur.__main__ import main
from ninshubur.explorer import store
from ninshubur.explorer.frontier import Frontier
from ninshubur.policy import Policy
from tests.conftest import NOW, needs_linux
from tests.test_orders import COURSES


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(ordercli, "_now", lambda: NOW)


@pytest.fixture
def run(capsys):
    def go(*argv: str) -> tuple[int, str, str]:
        code = main(["order", *argv])
        cap = capsys.readouterr()
        return code, cap.out, cap.err
    return go


def put(home, text: str = COURSES):
    p = home / "orders" / "courses-ml.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def explorer(home) -> sqlite3.Connection:
    return store.connect(home)


def test_apply_puts_each_site_in_the_frontier_as_a_candidate_with_the_order_s_id(home, run):
    put(home)
    code, out, _ = run("apply", "courses-ml", "--yes", "--json")
    j = json.loads(out)
    assert code == 0 and j["queued"] == {"urls": 2, "sites": 2, "not_queued": {}}
    conn = explorer(home)
    rows = conn.execute("SELECT url, site, status, order_id, candidate_id, depth FROM explorer_frontier ORDER BY url").fetchall()
    assert [(r["url"], r["site"], r["status"], r["order_id"], r["depth"]) for r in rows] == [
        ("https://courses.birchwood.example/", "birchwood.example", "queued", "courses-ml", 0),
        ("https://learn.alder.example/", "alder.example", "queued", "courses-ml", 0)]
    cands = conn.execute("SELECT url, kind, via, status, order_id, id FROM explorer_candidates ORDER BY url").fetchall()
    assert [(c["kind"], c["via"], c["status"], c["order_id"]) for c in cands] == [("order", "order:courses-ml", "candidate", "courses-ml")] * 2
    assert {r["candidate_id"] for r in rows} == {c["id"] for c in cands}      # the frontier row points at its candidate
    sites = {r["site"]: r for r in conn.execute("SELECT * FROM explorer_sites")}
    assert {s: (r["stage"], r["status"]) for s, r in sites.items()} == {"alder.example": ("candidate", "open"),
                                                                       "birchwood.example": ("candidate", "open")}


def test_naming_a_site_admits_nothing_and_the_first_page_is_still_a_probe_then_one_a_day(home, run):
    put(home)
    run("apply", "courses-ml", "--yes")
    conn = explorer(home)
    fr = Frontier(conn, Policy.load(home), home, now=lambda: NOW)
    assert all(r["stage"] == "candidate" for r in fr.next_batch(10))          # the ladder's first rung: a probe, then one page a day
    assert fr.day_cap("candidate") == 1


def test_the_gate_still_refuses_a_host_it_refuses_and_a_site_it_has_stopped(home, run):
    put(home)
    (home / "policy.yaml").write_text(yaml.safe_dump({"fetch": {"denied_hosts": ["alder.example"]}}))
    conn = explorer(home)
    Frontier(conn, Policy.load(home), home, now=lambda: NOW).stop_site("birchwood.example", "soft_404: a random path answered 200")
    conn.close()
    code, out, _ = run("apply", "courses-ml", "--yes", "--json")
    j = json.loads(out)
    assert code == 0 and j["queued"] == {"urls": 0, "sites": 0, "not_queued": {"host_denied": 1, "site_stopped": 1}}
    conn = explorer(home)
    assert conn.execute("SELECT COUNT(*) FROM explorer_frontier WHERE status='queued'").fetchone()[0] == 0
    stopped = conn.execute("SELECT status FROM explorer_sites WHERE site='birchwood.example'").fetchone()
    assert stopped["status"] == "stopped"                                     # apply did not reopen it
    pre = json.loads(run("preview", "courses-ml", "--json")[1])               # and preview says the same before anything is written
    assert pre["writes"] == "0 files, 1 schema, 0 URLs queued on 0 sites"
    assert sorted(u["code"] for u in pre["urls"]) == ["host_denied", "site_stopped"]


def test_apply_twice_queues_each_url_once(home, run):
    put(home)
    assert run("apply", "courses-ml", "--yes")[0] == 0
    code, out, _ = run("apply", "courses-ml", "--yes", "--json")
    j = json.loads(out)
    assert code == 0 and j["written"] is False and j["queued"] == {"urls": 0, "sites": 0, "not_queued": {"already_known": 2}}
    assert explorer(home).execute("SELECT COUNT(*) FROM explorer_frontier").fetchone()[0] == 2


def test_a_url_that_fails_the_url_check_is_refused_by_the_frontier_with_its_code(home, run):
    put(home, COURSES.replace("sites: [learn.alder.example, courses.birchwood.example]",
                              "sites: [learn.alder.example, 'https://courses.birchwood.example/a/b/c/d/e/f/g/h/i/j/k/l/m/n/o/p/q']"))
    j = json.loads(run("apply", "courses-ml", "--yes", "--json")[1])
    assert j["queued"] == {"urls": 1, "sites": 1, "not_queued": {"trap_depth": 1}}


@needs_linux
def test_a_candidate_found_for_an_order_is_queued_for_that_order_by_explore_queue(home, run, capsys):
    conn = explorer(home)
    store.add_candidates(conn, [store.Candidate(url="https://found.alder.example/x", kind="hn", via="explorer-hn", order_id="courses-ml"),
                                store.Candidate(url="https://plain.birchwood.example/y", kind="hn", via="explorer-hn")], NOW)
    conn.close()
    assert main(["explore", "queue"]) == 0
    capsys.readouterr()
    rows = {r["url"]: r["order_id"] for r in explorer(home).execute("SELECT url, order_id FROM explorer_frontier")}
    assert rows == {"https://found.alder.example/x": "courses-ml", "https://plain.birchwood.example/y": None}


def test_order_commands_open_no_connection_and_look_up_no_name(home, run, monkeypatch):
    """G42: applying an order is a person's instruction to read its sites on the explorer's next run; the command itself fetches nothing."""
    import socket

    def no_network(*a, **k):
        raise AssertionError("an order command tried to reach the network")
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr("ninshubur.explorer.gate.ExplorerGate.fetch", no_network)
    monkeypatch.setattr("ninshubur.explorer.gate.ExplorerGate.probe_soft404", no_network)
    put(home)
    for argv in (["preview", "courses-ml"], ["apply", "courses-ml", "--yes"], ["pause", "courses-ml"], ["resume", "courses-ml"],
                 ["list"], ["log"], ["undo"]):
        assert run(*argv)[0] == 0, argv


def test_an_order_not_applied_by_a_person_is_never_read(home, run):
    """G42: a draft's URLs are not in the frontier, so no timer run can read them, and a paused order's rows are skipped (test_order_run)."""
    put(home)
    assert run("preview", "courses-ml")[0] == 0
    assert not (home / "explorer").exists()
    assert run("apply", "courses-ml", "--yes")[0] == 0
    assert run("pause", "courses-ml")[0] == 0
    conn = explorer(home)
    fr = Frontier(conn, Policy.load(home), home, now=lambda: NOW)
    assert len(fr.next_batch(10)) == 2 and fr.next_batch(10, skip_orders={"courses-ml"}) == []


def test_the_order_kind_is_in_the_candidate_kinds_and_a_reach_candidate_is_still_refused_when_unknown(home):
    conn = explorer(home)
    assert "order" in store.KINDS
    with pytest.raises(ValueError):
        store.add_candidates(conn, [store.Candidate(url="https://a.example/", kind="nothing", via="x")], NOW)


def test_undo_of_apply_puts_the_file_back_and_leaves_the_queued_urls_to_be_skipped(home, run):
    put(home)
    run("apply", "courses-ml", "--yes")
    assert run("undo")[0] == 0
    assert orders.load(home, "courses-ml").state == "draft"
    assert explorer(home).execute("SELECT COUNT(*) FROM explorer_frontier WHERE order_id='courses-ml'").fetchone()[0] == 2


THREE = "where.sites=[learn.alder.example, courses.birchwood.example, new.cedar.example]"


def test_an_edit_that_adds_a_site_to_a_running_order_says_it_is_not_queued_until_apply(home, run):
    put(home, COURSES)
    run("apply", "courses-ml", "--yes")
    before = explorer(home).execute("SELECT COUNT(*) FROM explorer_frontier").fetchone()[0]
    code, out, _ = run("edit", "courses-ml", THREE, "--yes", "--json")
    j = json.loads(out)
    assert code == 0 and j["written"] is True and "https://new.cedar.example/" in j["needs_apply"]
    # rule G42: only apply queues, so the edit itself adds nothing
    assert explorer(home).execute("SELECT COUNT(*) FROM explorer_frontier").fetchone()[0] == before
    code, out, _ = run("edit", "courses-ml", "title=Other", "--yes")
    assert code == 0 and "won't be read until" in out and "ninshubur order apply courses-ml --yes" in out
    assert run("apply", "courses-ml", "--yes")[0] == 0
    code, out, _ = run("edit", "courses-ml", "title=Third", "--yes", "--json")
    assert code == 0 and "needs_apply" not in json.loads(out)


def test_resume_and_undo_say_so_too_and_a_paused_order_stays_quiet(home, run):
    put(home, COURSES)
    run("apply", "courses-ml", "--yes")
    run("pause", "courses-ml")
    assert "needs_apply" not in json.loads(run("edit", "courses-ml", THREE, "--json")[1])
    assert "https://new.cedar.example/" in json.loads(run("resume", "courses-ml", "--json")[1])["needs_apply"]
    run("pause", "courses-ml")
    assert "https://new.cedar.example/" in json.loads(run("undo", "--json")[1])["needs_apply"]


def test_an_edit_is_kept_when_the_queue_cannot_be_read(home, run, monkeypatch):
    put(home, COURSES)
    run("apply", "courses-ml", "--yes")

    def broken(*_a, **_k):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(ordercli.reach_orders, "plan", broken)
    code, out, _ = run("edit", "courses-ml", "title=Other", "--yes")
    assert code == 0 and "ninshubur order apply courses-ml --yes" in out and "disk I/O" not in out
    assert orders.load(home, "courses-ml").title == "Other"


def test_an_unreadable_queue_is_never_reported_as_not_queued(home, run):
    put(home, COURSES)
    run("apply", "courses-ml", "--yes")
    (home / "explorer" / store.DB_NAME).write_bytes(b"not a database at all" * 400)
    j = json.loads(run("edit", "courses-ml", "title=Other", "--yes", "--json")[1])
    assert j["written"] is True and "needs_apply" not in j and j["queue_unchecked"] == "DatabaseError"
