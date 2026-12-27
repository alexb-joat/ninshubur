# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The Orders tab's backend (webstate.py reads, webwrites.py writes): the list, one order, its trace, losses and records, and the
writes new, edit, apply, pause, resume and undo, each preview → confirm → write through ``orders.py``. Real HTTP over 127.0.0.1 to a
test server in a temporary data folder; the orders and pages are invented, on reserved ``.example`` hosts."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest
import yaml

from ninshubur import heartbeat, ordercli, orders, web, webstate
from ninshubur.explorer import frontier, store
from ninshubur.logs import JsonlLog
from tests.conftest import NOW
from tests.test_orders import COURSES
from tests.test_ordertry import Rig
from tests.test_web import Page

DAY = 86400.0


@pytest.fixture
def page(home):
    p = Page(home)
    yield p
    p.close()


def put(home: Path, text: str = COURSES, name: str = "courses-ml") -> Path:
    p = home / "orders" / f"{name}.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def tree(home: Path) -> dict[str, str]:
    return {str(p.relative_to(home)): sha(p) for p in sorted(home.rglob("*")) if p.is_file()}


def form(text: str = COURSES) -> dict:
    d = yaml.safe_load(text)
    d.pop("state", None)
    return d


def get(page, path: str, **kw):
    s, _, body = page.get(path, headers={web.TOKEN_HEADER: page.site.token}, **kw)
    return s, json.loads(body)


def post(page, path: str, payload: dict):
    s, _, body = page.post(path, payload)
    return s, json.loads(body)


def seed_frontier(home: Path, rows: list[tuple]) -> None:
    """(url, host, status, added_at, fetched_at, outcome, order_id) rows in the explorer's frontier table."""
    conn = store.connect(home)
    try:
        frontier.ensure_schema(conn)
        with conn:
            for url, host, status, added, fetched, outcome, oid in rows:
                conn.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status, fetched_at, outcome, order_id) "
                             "VALUES (?,?,?,?,?,?,?,?,?,?)", (url, host, host, "/", 0, added, status, fetched, outcome, oid))
    finally:
        conn.close()


# --- the guard: every route answers only the page itself ------------------------------------------------------------------------
@pytest.mark.parametrize("path", ["/api/orders", "/api/order?id=courses-ml", "/api/order/results?id=courses-ml"])
def test_web_order_reads_need_the_pages_token_and_own_origin(page, home, path):
    put(home)
    assert page.get(path)[0] == 403
    assert page.get(path, headers={web.TOKEN_HEADER: "wrong"})[0] == 403
    assert page.get(path, headers={web.TOKEN_HEADER: page.site.token, "Origin": "http://evil.example"})[0] == 403
    assert page.get(path, headers={web.TOKEN_HEADER: page.site.token}, host="evil.example")[0] == 421
    assert get(page, path)[0] == 200


@pytest.mark.parametrize("path", ["save", "apply", "pause", "resume", "undo", "preview", "try"])
def test_web_order_writes_without_the_token_or_origin_are_refused_and_write_nothing(page, home, path):
    put(home)
    before = tree(home)
    body = {"id": "courses-ml", "order": form(), "confirm": True, "expect": sha(home / "orders" / "courses-ml.yaml"), "url": "https://learn.alder.example/x"}
    assert page.post(f"/api/order/{path}", body, token=None)[0] == 403
    assert page.post(f"/api/order/{path}", body, token="wrong")[0] == 403
    assert page.post(f"/api/order/{path}", body, origin="http://evil.example")[0] == 403
    assert tree(home) == before


# --- the list --------------------------------------------------------------------------------------------------------------------
def test_web_order_list_gives_states_numbers_the_two_bundled_orders_and_the_example(page, home):
    put(home)
    put(home, COURSES.replace("courses-ml", "grants-eu").replace("id: grants-eu", "id: grants-eu\nstate: paused"), "grants-eu")
    (home / "orders" / "broken-one.yaml").write_text("id: broken-one\n")
    s, got = get(page, "/api/orders")
    assert s == 200
    rows = {r["id"]: r for r in got["orders"]}
    assert rows["courses-ml"]["state"] == "draft" and rows["grants-eu"]["state"] == "paused"
    assert rows["courses-ml"]["pages_quota"] == 40 and rows["courses-ml"]["records"] == 0 and rows["courses-ml"]["records_per_100_pages"] is None
    assert got["counts"] == {"draft": 1, "paused": 1}
    assert "broken-one.yaml" in got["refused"]
    assert [b["id"] for b in got["bundled"]] == ["hiring", "events"]
    assert got["explorer"]["pages_cap"] == orders.MAX_PAGES_PER_DAY
    assert got["next_run"] is None                      # no explorer beat is kept in a fresh folder


def test_web_order_example_is_a_valid_order_on_example_hosts():
    order = orders.parse(yaml.safe_dump(webstate.EXAMPLE_ORDER, sort_keys=False), file_id="courses-ml")
    assert order.state == "draft" and all(s.endswith(".example") for s in order.where["sites"])


def test_web_order_list_with_no_orders_is_empty_and_reads_nothing_into_the_folder(page, home):
    before = tree(home)
    s, got = get(page, "/api/orders")
    assert s == 200 and got["orders"] == [] and got["refused"] == {} and got["example"]["id"] == "courses-ml"
    assert tree(home) == before


def test_web_order_next_run_is_the_full_hour_after_the_last_run_began(page, home):
    from ninshubur import heartbeat
    heartbeat.explorer_beat(home, now=NOW - 600, due=True, worked=True)  # 11:50, and it is 12:00: the timer fires on the hour
    s, got = get(page, "/api/orders")
    assert got["next_run"]["at"] == NOW and got["next_run"]["last"] == NOW - 600


# --- one order: trace, losses, records -------------------------------------------------------------------------------------------
def test_web_order_trace_says_why_a_page_gave_less_and_only_for_its_last_read(page, home):
    put(home, COURSES.replace("id: courses-ml", "id: courses-ml\nstate: running"))
    a, b = "https://learn.alder.example/a", "https://learn.alder.example/b"
    seed_frontier(home, [(u, "learn.alder.example", "fetched", NOW - 9000, NOW - 100, "ok", "courses-ml") for u in (a, b)])
    log = JsonlLog(home / "explorer" / "logs" / "explorer.jsonl")
    for url, at, oid in ((a, NOW - 99, "courses-ml"), (b, NOW - 5000, "courses-ml"), (b, NOW - 99, "other-order")):
        log.write({"event": "order_page", "url": url, "order": oid, "refused": {"no usable url, which the order requires": 2},
                   "left_out": {"price: not a plain float": 1}, "at": at})
    whys = sorted(x["why"] for x in get(page, "/api/order?id=courses-ml")[1]["trace"]["steps"])
    # the line of b is from an earlier read than its last, which refused nothing
    assert whys == [[], ["2 records refused: no usable url, which the order requires", "price left out of 1 record: not a plain float"]]


def test_web_order_trace_is_there_on_a_system_without_pread_and_with_something_odd_in_place_of_the_log(page, home, monkeypatch):
    """Windows has no os.pread (GitHub's runners, 23 Dec): the page of an order whose explorer log exists answered 500."""
    put(home, COURSES.replace("id: courses-ml", "id: courses-ml\nstate: running"))
    a = "https://learn.alder.example/a"
    seed_frontier(home, [(a, "learn.alder.example", "fetched", NOW - 9000, NOW - 100, "ok", "courses-ml")])
    path = home / "explorer" / "logs" / "explorer.jsonl"
    JsonlLog(path).write({"event": "order_page", "url": a, "order": "courses-ml", "refused": {}, "left_out": {"price: not a plain float": 1}, "at": NOW - 99})
    monkeypatch.delattr(os, "pread", raising=False)
    status, got = get(page, "/api/order?id=courses-ml")
    assert status == 200 and [x["why"] for x in got["trace"]["steps"]] == [["price left out of 1 record: not a plain float"]]
    path.unlink()
    path.mkdir()  # not a file: no reasons, and still a page
    status, got = get(page, "/api/order?id=courses-ml")
    assert status == 200 and [x["why"] for x in got["trace"]["steps"]] == [[]]


def test_web_order_page_has_trace_losses_with_intervals_and_no_url(page, home):
    put(home, COURSES.replace("id: courses-ml", "id: courses-ml\nstate: running"))
    rows = [(f"https://learn.alder.example/p{i}", "learn.alder.example", "fetched", NOW - 3600, NOW - 3000 + i,
             "ok" if i % 2 else "no_structured_data", "courses-ml") for i in range(30)]
    rows.append(("https://courses.birchwood.example/q", "courses.birchwood.example", "queued", NOW - 10, None, None, "courses-ml"))
    rows.append(("https://elsewhere.example/z", "elsewhere.example", "fetched", NOW - 3600, NOW - 100, "ok", "other-order"))
    seed_frontier(home, rows)
    s, got = get(page, "/api/order?id=courses-ml")
    assert s == 200 and got["order"]["id"] == "courses-ml" and got["hash"] == sha(home / "orders" / "courses-ml.yaml")
    steps = got["trace"]["steps"]
    assert len(steps) == 31 and steps[0]["step"] == "queued" and steps[0]["host"] == "courses.birchwood.example"
    assert {x["host"] for x in steps} == {"learn.alder.example", "courses.birchwood.example"}
    assert any(x["loss"] == "no_structured_data" for x in steps)
    loss = got["losses"]
    assert loss["pages"] == 30 and loss["min_n"] == 20
    (cause,) = loss["causes"]
    assert cause["cause"] == "no_structured_data" and cause["pages"] == 15 and cause["share"] == 0.5 and cause["lo"] < 0.5 < cause["hi"]
    assert "https://" not in json.dumps(got["trace"]) and "/p1" not in json.dumps(got["trace"])
    assert all(x["why"] == [] for x in steps)
    row = got["row"]
    assert row["top_loss"]["cause"] == "no_structured_data" and row["progress"]["records_of"] == 200


def test_web_order_losses_under_twenty_pages_have_no_interval(page, home):
    put(home)
    seed_frontier(home, [(f"https://learn.alder.example/p{i}", "learn.alder.example", "fetched", NOW - 100, NOW - 50, "robots", "courses-ml")
                         for i in range(3)])
    s, got = get(page, "/api/order?id=courses-ml")
    (cause,) = got["losses"]["causes"]
    assert cause["pages"] == 3 and cause["share"] == 1.0 and cause["lo"] is None and cause["hi"] is None


def test_web_order_names_a_busy_page_by_its_answer_and_says_it_is_asked_again(page, home):
    """Each busy page was a cause of its own, with the second it may be asked again in its name, and the trace called it fetched."""
    put(home)
    host = "learn.alder.example"
    busy = [(f"https://{host}/b{i}", host, "queued", NOW - 100, NOW - 50 + i, f"busy http_{code} try {i + 1} after {int(NOW) + 86400 + i}", "courses-ml")
            for i, code in enumerate((429, 429, 503))]
    seed_frontier(home, [*busy, (f"https://{host}/f", host, "failed", NOW - 100, NOW - 60, "http_429", "courses-ml"),
                         (f"https://{host}/n", host, "failed", NOW - 100, NOW - 70, "http_404", "courses-ml"),
                         (f"https://{host}/s", host, "dropped", NOW - 100, NOW - 80, "site stopped: no_yield | busy http_429 try 1 after 1800000000",
                          "courses-ml")])
    s, got = get(page, "/api/order?id=courses-ml")
    assert s == 200 and got["losses"]["pages"] == 6
    assert {c["cause"]: (c["pages"], c["class"]) for c in got["losses"]["causes"]} == {
        "http_429": (3, "environment"), "http_503": (1, "environment"), "http_404": (1, "none"), "site stopped: no_yield": (1, "none")}
    steps = [(x["step"], x["result"], x["loss"]) for x in got["trace"]["steps"]]
    assert steps == [("queued", "busy (http 503), asked again on a later day", None)] + [
        ("queued", "busy (http 429), asked again on a later day", None)] * 2 + [("fetched", "", "http_429"), ("fetched", "", "http_404"),
        ("fetched", "", "site stopped: no_yield")]


def test_web_order_unknown_id_is_a_plain_404(page):
    s, got = get(page, "/api/order?id=nope-nothing")
    assert s == 404 and "nope-nothing" in got["error"] or "cannot be opened" in got["error"]


# --- records, and the downloads -----------------------------------------------------------------------------------------------------
def seed_items(home: Path, n: int = 3) -> None:
    from ninshubur.db import connect
    conn = connect(home)
    try:
        with conn:
            for i in range(n):
                fields = {"name": f"Course {i}", "provider": "=HYPERLINK(\"https://evil.example/\",\"x\")" if i == 0 else "Alder Learning",
                          "url": f"https://learn.alder.example/c/{i}?utm=1"}
                attrs = {"found_by": "explorer", "order": "courses-ml", "fields": fields, "site": "learn.alder.example",
                         "page": "https://learn.alder.example/", "stage": "trial"}
                conn.execute("INSERT INTO items(uid, source, kind, title, url, first_seen_at, last_seen_at, attrs, legal_basis, tainted, held) "
                             "VALUES (?, 'explorer', 'discovery', ?, ?, ?, ?, ?, 'public_business_info', 0, 1)",
                             (f"c{i}", fields["name"], fields["url"], NOW - i, NOW - i, json.dumps(attrs)))
    finally:
        conn.close()


def test_web_order_records_table_shows_a_link_as_host_and_path_only(page, home):
    put(home)
    seed_items(home)
    s, got = get(page, "/api/order/results?id=courses-ml")
    assert s == 200 and got["order"]["state"] == "draft"
    t = got["table"]
    assert t["columns"] == ["name", "provider", "starts", "price", "language", "url"] and t["total"] == 3
    assert t["rows"][0]["fields"]["url"] == "learn.alder.example/c/0" and "utm" not in json.dumps(t)
    assert t["rows"][0]["source"] == "learn.alder.example" and t["rows"][0]["stage"] == "trial"


def test_web_order_downloads_are_the_cli_files_with_the_formula_guard(page, home):
    put(home)
    seed_items(home)
    s, got = get(page, "/api/order/results?id=courses-ml&format=csv")
    assert s == 200 and got["filename"] == "courses-ml.csv"
    assert "'=HYPERLINK" in got["text"] and ",=HYPERLINK" not in got["text"]    # the formula guard of `export`
    s, got = get(page, "/api/order/results?id=courses-ml&format=json")
    assert s == 200 and json.loads(got["text"])["order"] == "courses-ml" and len(json.loads(got["text"])["rows"]) == 3
    assert get(page, "/api/order/results?id=courses-ml&format=xml")[0] == 422
    assert get(page, "/api/order/results?id=zz-none")[0] == 404


# --- writes: preview, confirm, backup, audit, undo --------------------------------------------------------------------------------
def test_web_order_save_without_confirm_writes_nothing_and_with_it_writes_one_file_one_audit_line(page, home):
    before = tree(home)
    new = {"order": form(), "new": True}
    s, got = post(page, "/api/order/save", new)
    assert s == 200 and got["written"] is False and got["before"] == "" and "(a new file)" in got["lines"][0]
    assert tree(home) == before and not (home / "orders").exists()
    s, got = post(page, "/api/order/save", {**new, "confirm": True})
    assert s == 422 and "preview first" in got["error"] and not (home / "orders").exists()      # no hash from a preview: refused
    s, got = post(page, "/api/order/save", {**new, "confirm": True, "expect": got and ""})
    assert s == 200 and got["written"] is True and got["state"] == "draft"
    p = home / "orders" / "courses-ml.yaml"
    assert orders.load(home, "courses-ml").state == "draft" and got["hash"] == sha(p)
    (line,) = orders.read_audit(home)
    assert line["event"] == "apply" and line["note"] == "web: save" and line["id"] == got["change"] and "title" not in line


def test_web_order_a_new_order_cannot_take_an_existing_ones_id(page, home):
    p = put(home)
    s, got = post(page, "/api/order/save", {"order": form(), "new": True, "confirm": True, "expect": ""})
    assert s == 409 and "already exists" in got["error"] and p.read_text() == COURSES


def test_web_order_edit_keeps_the_state_and_keeps_the_old_file_as_the_backup(page, home):
    p = put(home, COURSES.replace("id: courses-ml", "id: courses-ml\nstate: running"))
    old = p.read_bytes()
    edit = form()
    edit["much"]["pages_per_day"] = 50
    s, pre = post(page, "/api/order/save", {"order": edit})
    assert s == 200 and pre["written"] is False and "pages_per_day: 50" in pre["diff"] and "state running" in pre["lines"][0]
    assert p.read_bytes() == old
    s, got = post(page, "/api/order/save", {"order": edit, "confirm": True, "expect": pre["before"]})
    assert s == 200 and orders.load(home, "courses-ml").much["pages_per_day"] == 50 and orders.load(home, "courses-ml").state == "running"
    assert (home / orders.BACKUPS / f"{got['change']}.yaml").read_bytes() == old


def test_web_order_a_file_changed_after_the_preview_is_refused_not_overwritten(page, home):
    p = put(home)
    edit = form()
    edit["much"]["pages_per_day"] = 50
    s, pre = post(page, "/api/order/save", {"order": edit})
    p.write_text(COURSES.replace("pages_per_day: 40", "pages_per_day: 41"))
    mine = p.read_bytes()
    s, got = post(page, "/api/order/save", {"order": edit, "confirm": True, "expect": pre["before"]})
    assert s == 409 and "changed since you previewed" in got["error"] and p.read_bytes() == mine and orders.read_audit(home) == []
    s, got = post(page, "/api/order/save", {"order": edit, "expect": pre["before"]})        # and a stale hash from the page is caught at preview too
    assert s == 409 and "changed since" in got["error"]


def test_web_order_a_bad_form_is_refused_with_the_loaders_own_line_and_nothing_is_written(page, home):
    bad = form()
    bad["much"]["pages_per_day"] = 100000
    before = tree(home)
    s, got = post(page, "/api/order/save", {"order": bad, "new": True, "confirm": True, "expect": ""})
    assert s == 422 and "much.pages_per_day" in got["error"] and tree(home) == before
    s, got = post(page, "/api/order/save", {"order": {**form(), "state": "running", "colour": "red"}, "new": True})
    assert s == 422 and "colour" in got["error"]
    s, got = post(page, "/api/order/save", {"order": "not a mapping"})
    assert s == 422


def test_web_order_apply_previews_the_exact_writes_then_queues_the_sites_and_undo_puts_the_file_back(page, home):
    p = put(home)
    old = p.read_bytes()
    before = tree(home)
    s, pre = post(page, "/api/order/apply", {"id": "courses-ml"})
    assert s == 200 and pre["written"] is False and tree(home) == before
    assert pre["lines"][0].startswith("writes orders/courses-ml.yaml") and "state running" in pre["lines"][0]
    assert pre["lines"][1] == "registers schema order.courses-ml.v1, 6 fields"
    assert pre["lines"][2].startswith("queues 2 URLs on 2 sites: ") and "new, starts in trial" in pre["lines"][2]
    assert pre["counts"] == {"files": 1, "schemas": 1, "urls": 2, "sites": 2} and pre["cannot"] and pre["forecast_lines"]
    s, got = post(page, "/api/order/apply", {"id": "courses-ml", "confirm": True})
    assert s == 422 and "preview first" in got["error"] and p.read_bytes() == old
    s, got = post(page, "/api/order/apply", {"id": "courses-ml", "confirm": True, "expect": pre["before"], "note": "first order"})
    assert s == 200 and got["written"] is True and got["state"] == "running" and got["queued"]["urls"] == 2 and got["queued"]["sites"] == 2
    assert orders.load(home, "courses-ml").state == "running"
    assert orders.read_audit(home)[-1]["note"] == "web: first order"
    conn = store.connect(home)
    try:
        assert conn.execute("SELECT COUNT(*) FROM explorer_frontier WHERE order_id='courses-ml' AND status='queued'").fetchone()[0] == 2
    finally:
        conn.close()
    s, pre = post(page, "/api/order/undo", {})
    assert s == 200 and pre["written"] is False and pre["change"] == got["change"]
    assert post(page, "/api/order/undo", {"confirm": True})[0] == 422 and p.read_bytes() != old  # which change, it must say
    s, back = post(page, "/api/order/undo", {"change": pre["change"], "confirm": True})
    assert s == 200 and back["written"] is True and back["undoes"] == got["change"]
    assert back["id"] == "courses-ml" and back["before"] == got["hash"] and back["hash"] == sha(p)  # what it undid and what the file holds now
    assert p.read_bytes() == old and sha(p) == hashlib.sha256(old).hexdigest()           # the file is exactly what it was


def test_web_order_apply_takes_the_form_itself_as_the_order_to_start(page, home):
    s, pre = post(page, "/api/order/apply", {"order": form(), "new": True})
    assert s == 200 and pre["before"] == "" and not (home / "orders").exists()
    s, got = post(page, "/api/order/apply", {"order": form(), "new": True, "confirm": True, "expect": ""})
    assert s == 200 and orders.load(home, "courses-ml").state == "running"


def test_web_order_a_stopped_order_is_not_started_from_the_page(page, home):
    p = put(home, COURSES.replace("id: courses-ml", "id: courses-ml\nstate: stopped"))
    before = p.read_bytes()
    s, got = post(page, "/api/order/apply", {"id": "courses-ml", "confirm": True, "expect": sha(p)})
    assert s == 409 and "waits for Alex" in got["error"] and p.read_bytes() == before
    assert post(page, "/api/order/resume", {"id": "courses-ml"})[0] == 409


def test_web_order_pause_and_resume_say_which_states_they_work_on(page, home):
    p = put(home)
    assert "is draft" in post(page, "/api/order/pause", {"id": "courses-ml"})[1]["error"]
    assert "is a draft" in post(page, "/api/order/resume", {"id": "courses-ml"})[1]["error"]
    p = put(home, COURSES.replace("id: courses-ml", "id: courses-ml\nstate: running"))
    old = p.read_bytes()
    s, pre = post(page, "/api/order/pause", {"id": "courses-ml"})
    assert s == 200 and pre["written"] is False and p.read_bytes() == old and "stay queued" in pre["lines"][1]
    s, got = post(page, "/api/order/pause", {"id": "courses-ml", "confirm": True, "expect": pre["before"]})
    assert s == 200 and got["state"] == "paused" and orders.load(home, "courses-ml").state == "paused"
    assert post(page, "/api/order/pause", {"id": "courses-ml"})[0] == 409
    s, pre = post(page, "/api/order/resume", {"id": "courses-ml"})
    s, got = post(page, "/api/order/resume", {"id": "courses-ml", "confirm": True, "expect": pre["before"]})
    assert s == 200 and orders.load(home, "courses-ml").state == "running"
    assert [r.get("note") for r in orders.read_audit(home)] == ["web: pause", "web: resume"]
    s, back = post(page, "/api/order/undo", {"change": got["change"], "confirm": True})
    assert s == 200 and orders.load(home, "courses-ml").state == "paused"


def test_web_order_undo_is_refused_when_the_file_changed_since(page, home):
    p = put(home, COURSES.replace("id: courses-ml", "id: courses-ml\nstate: running"))
    s, pre = post(page, "/api/order/pause", {"id": "courses-ml"})
    post(page, "/api/order/pause", {"id": "courses-ml", "confirm": True, "expect": pre["before"]})
    p.write_text(p.read_text() + "# by hand\n")
    mine = p.read_bytes()
    s, got = post(page, "/api/order/undo", {"change": 1, "confirm": True})
    assert s == 409 and "changed since" in got["error"] and p.read_bytes() == mine
    assert post(page, "/api/order/undo", {"change": "one"})[0] == 422 and post(page, "/api/order/undo", {"change": 99})[0] == 409


def test_web_order_writes_serialise_on_the_page_lock(page, home):
    from ninshubur import webwrites
    for path in ("save", "apply", "pause", "resume", "undo"):
        assert web.POST_ROUTES[f"/api/order/{path}"].__closure__, path             # wrapped by _locked
    assert webwrites.WRITE_LOCK.locked() is False


# --- the live preview and Try on a page ----------------------------------------------------------------------------------------------
def test_web_order_preview_shows_schema_forecast_and_rungs_and_writes_nothing(page, home):
    before = tree(home)
    s, got = post(page, "/api/order/preview", {"order": form(), "new": True})
    assert s == 200 and got["ok"] is True and got["schema"]["id"] == "order.courses-ml.v1" and got["schema"]["required"] == ["name", "url"]
    assert got["writes"] == "1 file, 1 schema, 2 URLs queued on 2 sites" and got["rungs"] == {}     # no explorer database yet: every site is new
    assert any("pages a day: 10 at first, up to 40" in x for x in got["forecast_lines"]) and got["cannot"]
    assert tree(home) == before
    seed_frontier(home, [("https://alder.example/x", "alder.example", "queued", NOW, None, None, "other-order")])
    conn = store.connect(home)
    with conn:
        conn.execute("INSERT INTO explorer_sites(site, first_seen, stage, status) VALUES ('alder.example', ?, 'admitted', 'open')", (NOW,))
    conn.close()
    before = tree(home)
    got = post(page, "/api/order/preview", {"order": form(), "new": True})[1]
    assert got["rungs"] == {"alder.example": "admitted", "birchwood.example": "candidate"} and tree(home) == before
    bad = form()
    bad["fields"] = {}
    s, got = post(page, "/api/order/preview", {"order": bad})
    assert s == 422 and "fields must list 1 to" in got["error"]


def test_web_order_try_asks_for_confirm_before_it_fetches_and_shows_values_without_storing(page, home, policy):
    rig = Rig(home, policy)
    page.site.order_try_kwargs = dict(transport=rig.transport, resolve=rig.resolve, sleep=rig.clock.sleep, sandbox=rig.sandbox)
    shelf = {"id": "shelf-data", "title": "Open datasets", "question": "Which open datasets does the shelf list?",
             "fields": {"name": {"type": "str", "required": True}, "page": {"type": "url", "required": True}, "publisher": {"type": "str"}},
             "where": {"sites": ["shelf.example"]},
             "how": {"structured": {"types": ["Dataset"], "map": {"name": "name", "page": "url", "publisher": "publisher.name"}}},
             "much": {"pages_per_day": 10, "budget_share": 0.1}}
    url = "https://shelf.example/datasets"
    before = tree(home)
    s, got = post(page, "/api/order/try", {"order": shelf, "new": True, "url": url})
    assert s == 200 and got["written"] is False and "tried" not in got and rig.paths() == set() and tree(home) == before
    s, got = post(page, "/api/order/try", {"order": shelf, "new": True, "url": url, "confirm": True})
    assert s == 200 and got["tried"] is True and got["verdict"] == "read" and got["host"] == "shelf.example"
    assert "url" not in got and "final_url" not in got and "https://" not in json.dumps(got)      # the page's address comes back as its host only
    (rec,) = got["records"][:1]
    values = {f["name"]: f["value"] for f in rec["fields"]}
    assert values["name"] and values["page"] and "?" not in json.dumps(values["page"])
    assert not (home / "orders").exists()
    s, again = post(page, "/api/order/try", {"order": shelf, "new": True, "url": url, "confirm": True})   # one try per host every 10 minutes
    assert s == 200 and again["verdict"] == "refused" and "10 min" in json.dumps(again)
    assert post(page, "/api/order/try", {"order": shelf, "new": True, "url": "x" * 3000, "confirm": True})[0] == 422


def test_an_orders_page_and_its_preview_forecast_the_same_with_other_orders_running(home):
    """Hunt of 25 Dec, finding 5: the page left the other running orders out and said "less 0 for the other running orders"."""
    put(home, "state: running\n" + COURSES)
    put(home, "state: running\n" + COURSES.replace("id: courses-ml", "id: other-order"), "other-order")
    for k in range(7):
        heartbeat.explorer_beat(home, now=NOW - 86400 * k, due=True, worked=True)
    shown = webstate.order_detail(home, "courses-ml", NOW)[1]
    facts = ordercli._facts(orders.load(home, "courses-ml"), home, NOW)
    assert shown["forecast_lines"] == facts["forecast_lines"] and shown["forecast"] == facts["forecast"]
    assert any("1 other running order counted" in x for x in shown["forecast_lines"])


# --- Apply again: the order runs already, and a site added since is queued ----------------------------------------------------------------
def apply(page, body: dict) -> tuple[dict, int, dict]:
    """Preview, then confirm with the preview's hash: (the preview, the confirm's status, its answer)."""
    s, pre = post(page, "/api/order/apply", body)
    assert s == 200 and pre["written"] is False, pre
    return pre, *post(page, "/api/order/apply", {**body, "confirm": True, "expect": pre["before"]})


def queued(home: Path) -> set[str]:
    conn = store.connect(home)
    try:
        return {r["url"] for r in conn.execute("SELECT url FROM explorer_frontier WHERE order_id='courses-ml' AND status='queued'")}
    finally:
        conn.close()


def running_with_a_site_added(page, home) -> dict:
    """An order applied on the page, then saved with one more site: the form, as the page holds it."""
    put(home)
    assert apply(page, {"id": "courses-ml"})[1] == 200
    more = form()
    more["where"]["sites"].append("new.cedar.example")
    pre = post(page, "/api/order/save", {"order": more})[1]
    assert "a site added here is queued when you press Apply" in pre["lines"][1]
    assert post(page, "/api/order/save", {"order": more, "confirm": True, "expect": pre["before"]})[0] == 200
    return more


@pytest.mark.parametrize("sends", ["id", "form"])
def test_web_order_apply_again_queues_a_site_added_since_and_changes_no_file(page, home, sends):
    more = running_with_a_site_added(page, home)
    p = home / "orders" / "courses-ml.yaml"
    old, log = p.read_bytes(), orders.read_audit(home)
    pre, s, got = apply(page, {"id": "courses-ml"} if sends == "id" else {"order": more})
    assert pre["lines"][0] == "changes no file: orders/courses-ml.yaml already holds this, state running"
    assert pre["lines"][2].startswith("queues 1 URLs on 1 sites: ") and "cedar.example (new, starts in trial, 1)" in pre["lines"][2]
    assert "no audit line" in pre["lines"][3] and pre["counts"]["files"] == 0
    assert s == 200, got
    assert got["written"] is True and got["change"] is None and got["queued"]["urls"] == 1 and got["queued"]["not_queued"] == {"already_known": 2}
    assert "None" not in json.dumps(got["lines"]) and "its file did not change" in got["lines"][0]
    assert "https://new.cedar.example/" in queued(home) and len(queued(home)) == 3
    assert p.read_bytes() == old and orders.read_audit(home) == log


def test_web_order_apply_again_after_the_queue_failed_queues_the_sites(page, home, monkeypatch):
    from ninshubur import ordercli
    put(home)
    with monkeypatch.context() as m:
        m.setattr(ordercli, "_queue", lambda *a: (_ for _ in ()).throw(OSError("invented")))
        _, s, got = apply(page, {"id": "courses-ml"})
        assert s == 200 and "Apply again tries again" in got["warning"]
        _, s, got = apply(page, {"id": "courses-ml"})                # it fails once more: the same advice, and no error of its own
        assert s == 200 and "Apply again tries again" in got["warning"] and got["change"] is None
    _, s, got = apply(page, {"id": "courses-ml"})
    assert s == 200 and got["queued"]["urls"] == 2 and len(queued(home)) == 2


def test_web_order_apply_again_admits_no_site_and_reopens_none(page, home):
    """A second Apply goes through the same door as the first: a new site is a candidate for the trial ladder, one the explorer stopped stays
    stopped, and nothing a person decides (sources, config, policy) is written."""
    running_with_a_site_added(page, home)
    conn = store.connect(home)
    with conn:
        conn.execute("INSERT OR REPLACE INTO explorer_sites(site, first_seen, stage, status) VALUES ('cedar.example', ?, 'trial', 'stopped')", (NOW,))
        conn.execute("UPDATE explorer_frontier SET status='dropped' WHERE site='alder.example'")
    sites = [tuple(r) for r in conn.execute("SELECT site, stage, status FROM explorer_sites ORDER BY site")]
    conn.close()
    human = {k: v for k, v in tree(home).items() if k.endswith((".yaml", ".env"))}
    pre, s, got = apply(page, {"id": "courses-ml"})
    assert s == 200 and got["queued"] == {"urls": 0, "sites": 0, "not_queued": {"already_known": 2, "site_stopped": 1}}
    assert pre["lines"][2] == "queues no new URL: 2 are already known, 1 is refused (site_stopped)"
    conn = store.connect(home)
    assert [tuple(r) for r in conn.execute("SELECT site, stage, status FROM explorer_sites ORDER BY site")] == sites
    assert conn.execute("SELECT COUNT(*) FROM explorer_sites WHERE stage='admitted'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM explorer_frontier WHERE site='alder.example' AND status='queued'").fetchone()[0] == 0
    conn.close()
    assert {k: v for k, v in tree(home).items() if k.endswith((".yaml", ".env"))} == human

# --- what Apply says when it queues nothing ----------------------------------------------------------------------------------------------
def test_web_order_apply_says_that_its_sites_are_known_not_that_it_names_none(page, home):
    put(home)
    apply(page, {"id": "courses-ml"})
    s, pre = post(page, "/api/order/apply", {"id": "courses-ml"})
    assert s == 200 and pre["lines"][2] == "queues no new URL: 2 are already known"


@pytest.mark.parametrize("search, says", [(["free course"], "its search terms are asked by the explorer's reach step"), ([], "and no search term")])
def test_web_order_apply_says_that_the_order_names_no_site_only_when_it_names_none(page, home, search, says):
    bare = form()
    bare["where"] = {"sites": [], "search": search, "sources": []}
    s, pre = post(page, "/api/order/apply", {"order": bare, "new": True})
    assert s == 200 and pre["lines"][2].startswith("queues no URL (the order names no site") and says in pre["lines"][2]



def test_web_order_apply_again_is_refused_when_the_file_changed_after_its_preview(page, home):
    running_with_a_site_added(page, home)
    p = home / "orders" / "courses-ml.yaml"
    pre = post(page, "/api/order/apply", {"id": "courses-ml"})[1]
    p.write_text(p.read_text().replace("state: running", "state: paused"))
    mine = p.read_bytes()
    s, got = post(page, "/api/order/apply", {"id": "courses-ml", "confirm": True, "expect": pre["before"]})
    assert s == 409 and "changed since" in got["error"] and p.read_bytes() == mine and "https://new.cedar.example/" not in queued(home)
    s, got = post(page, "/api/order/apply", {"id": "courses-ml", "confirm": True})
    assert s == 422 and "preview first" in got["error"] and "https://new.cedar.example/" not in queued(home)


def test_web_order_undo_after_apply_again_undoes_the_last_change_of_the_file(page, home):
    """Apply again writes no file, so it leaves nothing to undo: Undo names the save before it."""
    running_with_a_site_added(page, home)
    last = orders.read_audit(home)[-1]
    assert last["note"] == "web: save" and apply(page, {"id": "courses-ml"})[1] == 200
    assert post(page, "/api/order/undo", {})[1]["change"] == last["id"]


def test_web_order_apply_queues_the_same_from_the_page_as_from_the_command_line(page, home, tmp_path, monkeypatch, capsys):
    from ninshubur.__main__ import main
    running_with_a_site_added(page, home)
    assert main(["order", "preview", "courses-ml"]) == 0 and "1 URL queued on 1 site" in capsys.readouterr().out
    apply(page, {"id": "courses-ml"})
    by_page = queued(home)
    assert main(["order", "apply", "courses-ml", "--yes"]) == 0
    assert "queued 0 URLs" in capsys.readouterr().out and queued(home) == by_page
