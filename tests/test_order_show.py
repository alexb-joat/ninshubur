# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur order show`` (ninshubur/ordersites.py): what each site gave an order, and in words why it gave no rows. Invented sites; the
explorer's database and log are written here the way its cycle writes them."""
from __future__ import annotations

import json
import re
import shlex

import pytest

from ninshubur import ordercli, orders, ordersites, stopcodes
from ninshubur.__main__ import main
from ninshubur.db import connect
from ninshubur.explorer import frontier, store, tripwire
from tests.conftest import NOW
from tests.test_order_results import put as put_row

ORDER = """\
id: kilns
title: Pottery kilns
question: Which kilns are for sale?
state: running
fields:
  name:  {type: str, required: true}
  price: {type: float, required: true}
where:
  sites: [shop.example, kiln.example]
how:
  structured: {types: [Product], map: {name: name, price: offers.price}}
much:
  pages_per_day: 40
  budget_share: 0.2
"""
NO_PRICE = "no usable price, which the order requires"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(ordercli, "_now", lambda: NOW)


@pytest.fixture
def show(home, capsys):
    (home / "orders").mkdir(parents=True, exist_ok=True)
    (home / "orders" / "kilns.yaml").write_text(ORDER)

    def go(*more: str):
        capsys.readouterr()
        code = main(["order", "show", "kilns", *more])
        cap = capsys.readouterr()
        assert code == 0, cap.err
        return json.loads(cap.out) if "--json" in more else cap.out
    return go


def pages(home, site: str, n: int, *, outcome: str = "ok", status: str = "fetched", stopped: str = "", start: int = 0) -> list[str]:
    conn = store.connect(home)
    urls = [f"https://{site}/p/{i}" for i in range(start, start + n)]
    try:
        frontier.ensure_schema(conn)
        with conn:
            conn.execute("INSERT OR REPLACE INTO explorer_sites(site, first_seen, status, status_reason, stage) VALUES (?,?,?,?,'trial')",
                         (site, NOW, "stopped" if stopped else "open", stopped or None))
            conn.executemany("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status, fetched_at, outcome, order_id) "
                             "VALUES (?,?,?,'/p',0,?,?,?,?,'kilns')",
                             [(u, site, site, NOW, status, None if status == "queued" else NOW, None if status == "queued" else outcome)
                              for u in urls])
    finally:
        conn.close()
    return urls


def log(home, events: list[dict | str]) -> None:
    p = tripwire.log_path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.writelines((e if isinstance(e, str) else json.dumps(e)) + "\n" for e in events)


def refused(url: str, why: str = NO_PRICE, n: int = 1, **left) -> dict:
    return {"event": "order_page", "url": url, "order": "kilns", "refused": {why: n}, "left_out": left.get("left", {}), "at": NOW}


def site_of(got: dict, site: str) -> dict:
    return next(s for s in got["sites"] if s["site"] == site)


def test_a_site_whose_records_lack_a_required_field_says_so_and_names_the_next_step(home, show):
    urls = pages(home, "shop.example", 14)
    log(home, [refused(u) for u in urls[:12]])
    text = show()
    assert "shop.example: 14 pages read, 0 rows, 12 pages with no record; 12 records had no usable price, which the order requires" in text
    assert "ninshubur order try kilns https://shop.example/p/" in text
    assert "ninshubur order edit kilns fields.price.required=false --yes" in text
    s = site_of(show("--json"), "shop.example")
    assert (s["pages_read"], s["rows"], s["pages_without_record"], s["verdict"]) == (14, 0, 12, "no_rows")
    assert s["reasons"][0] == {"code": "refused", "pages": 12, "records": 12, "why": "12 records had no usable price, which the order requires"}


def test_the_named_commands_exist_and_the_edit_works(home, show, capsys):
    log(home, [refused(u) for u in pages(home, "shop.example", 6)])
    said = [shlex.split(c) for c in re.findall(r"`(ninshubur [^`]+)`", show())]
    assert {c[2] for c in said} >= {"try", "edit"}
    edit = next(c for c in said if c[2] == "edit")
    assert main(edit[1:]) == 0
    assert orders.load(home, "kilns").required == ["name"]
    text = show()       # the order was changed since: the old refusals are told as old, and the edit isn't named again
    assert "which the order required when they were read" in text and "required=false" not in text


def test_too_few_pages_blame_nobody(home, show):
    log(home, [refused(u) for u in pages(home, "shop.example", 2)])
    line = next(x for x in show().splitlines() if "shop.example" in x)
    assert "2 pages read so far, too early to say" in line and "price" not in line
    assert site_of(show("--json"), "shop.example")["verdict"] == "too_early"
    pages(home, "kiln.example", ordersites.MIN_PAGES, outcome="no_structured_data")
    assert site_of(show("--json"), "kiln.example")["verdict"] == "no_rows"


def test_pages_that_hold_nothing_or_could_not_be_read(home, show):
    pages(home, "shop.example", 7, outcome="no_structured_data")
    pages(home, "kiln.example", 6, outcome="http_403", status="failed")
    text = show()
    assert "shop.example: 7 pages read, 0 rows, 7 pages with no record; 7 pages held nothing the order's paths or labels point at" in text
    assert "kiln.example: 0 pages read, 0 rows; 6 pages could not be read (HTTP 403)" in text
    assert "leave the site out: `ninshubur order edit kilns where.sites=shop.example --yes`" in text


def test_a_paused_order_names_resume(home, show, capsys):
    pages(home, "shop.example", 3, status="queued")
    assert main(["order", "pause", "kilns"]) == 0
    capsys.readouterr()
    assert main(["order", "show", "kilns"]) == 0
    assert "`ninshubur order resume kilns`, as the order is paused" in capsys.readouterr().out
    assert main(["order", "resume", "kilns"]) == 0


def test_a_site_with_rows_a_queued_site_and_one_never_queued(home, show):
    text = show()
    assert "shop.example: not queued" in text and "`ninshubur order apply kilns --yes`" in text
    pages(home, "shop.example", 8)
    conn = connect(home)
    put_row(conn, "kilns", {"name": "Ember 40", "price": 900.0}, site="shop.example")
    conn.close()
    pages(home, "kiln.example", 3, status="queued")
    text = show()
    assert "shop.example: 8 pages read, 1 row" in text and "Next" not in text
    assert "kiln.example: 3 pages queued, none read yet" in text
    assert site_of(show("--json"), "shop.example")["verdict"] == "rows"


def test_records_on_their_way_to_the_table_are_not_called_missing(home, show):
    urls = pages(home, "shop.example", 6)
    out = home / "explorer" / "out"
    out.mkdir(parents=True)
    (out / "2026-10-12.jsonl").write_text(json.dumps({"v": 2, "id": "a", "order": "kilns", "site": "shop.example", "page": urls[0], "found_at": NOW}) + "\n")
    assert "1 record was handed over, the last on 2026-10-12, and is not in the table" in show()


def test_flagged_rows_are_named(home, show):
    pages(home, "shop.example", 6)
    conn = connect(home)
    put_row(conn, "kilns", {"name": "Ember", "price": 1.0}, site="shop.example", tainted=1)
    conn.close()
    assert "1 record is held back because a detector flagged it" in show()


def test_a_stopped_site_says_why_and_how_to_drop_it(home, show):
    pages(home, "shop.example", 9, outcome="no_structured_data", stopped="soft_404")
    text = show()
    assert "the explorer stopped this site: a random path answered like a page" in text
    assert "`ninshubur order edit kilns where.sites=kiln.example --yes`" in text and "order try kilns https://shop" not in text


def test_a_hostile_log_and_database_print_plain_lines(home, show):
    urls = pages(home, "shop.example", 6, outcome="x\x1b[2J\u202e")
    log(home, ["{broken", "[" * 5000, '{"event":"order_page","at":1' + "0" * 400 + ',"order":"kilns","url":"https://shop.example/p/0"}',
               refused(urls[0], "\x1b]0;x\x07\u202eevil\nline"), {**refused(urls[1]), "refused": {NO_PRICE: 10**400}},
               {**refused(urls[2]), "refused": {NO_PRICE: -5}}, {**refused(urls[3]), "refused": [1]}])
    for text in (show(), show("--json")["sites"][0]["reasons"][0]["why"]):
        assert not re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u202a-\u202e]", text)


def test_a_url_that_shell_would_read_is_quoted_and_a_contact_in_it_is_not_repeated(home, show):
    pages(home, "shop.example", 6, outcome="no_structured_data")
    conn = store.connect(home)
    with conn:
        conn.execute("UPDATE explorer_frontier SET url='https://www.shop.example/p?a=1&b=$(id)', fetched_at=? WHERE url LIKE '%/p/0'", (NOW + 5,))
    assert "order try kilns 'https://www.shop.example/p?a=1&b=$(id)'" in show()
    with conn:
        conn.execute("UPDATE explorer_frontier SET url='https://shop.example/p?m=ann@post.example' WHERE url LIKE '%$(id)'")
    conn.close()
    text = show()
    assert "ann@post" not in text and "order try kilns https://shop.example/p/" in text


def test_no_log_a_folder_for_a_log_and_a_very_large_log(home, show, monkeypatch):
    urls = pages(home, "shop.example", 6)
    text = show()
    assert "nothing in the explorer's log says why" in text and show("--json")["log"] == "missing"
    log(home, [refused(urls[0]), *[{"event": "filler", "at": NOW, "x": "y" * 90}] * 50, refused(urls[1])])
    monkeypatch.setattr(tripwire, "TAIL_BYTES", 2000)
    text, got = show(), show("--json")
    assert got["log"] == "part" and "only the end of the explorer's log was read" in text
    assert site_of(got, "shop.example")["reasons"][0]["records"] == 1
    tripwire.log_path(home).unlink()
    tripwire.log_path(home).mkdir()
    assert show("--json")["log"] == "unreadable"


def test_show_writes_nothing_and_an_unknown_order_is_refused(home, show, capsys):
    before = {str(p) for p in home.rglob("*")}
    show()
    assert {str(p) for p in home.rglob("*")} == before
    assert main(["order", "show", "nothere"]) == 2
    (home / "explorer").mkdir(exist_ok=True)
    (home / "explorer" / store.DB_NAME).write_bytes(b"not a database" * 100)
    text = show()
    assert "could not be read" in text and "not queued" not in text


# -- what the review found ---------------------------------------------------------------------------------------------------
def write_order(home, name: str = "kilns", state: str = "running") -> None:
    text = ORDER.replace("id: kilns", f"id: {name}").replace("state: running", f"state: {state}")
    (home / "orders" / f"{name}.yaml").write_text(text)


def test_a_listing_that_gave_rows_is_no_page_without_a_record(home, show):
    log(home, [refused(u) for u in pages(home, "shop.example", 6)])
    conn = connect(home)
    put_row(conn, "kilns", {"name": "Ember", "price": 1.0}, site="shop.example")
    conn.close()
    assert "shop.example: 6 pages read, 1 row; 6 records had no usable price" in show()
    s = site_of(show("--json"), "shop.example")
    assert (s["pages_without_record"], s["records_refused"]) == (0, 6)


@pytest.mark.parametrize("status, said", [("fetched", "was read for the order ovens"), ("queued", "is queued for the order ovens")])
def test_a_page_another_order_has_is_its_own_case(home, show, status, said):
    pages(home, "kiln.example", 1, status=status)
    conn = store.connect(home)
    with conn:
        conn.execute("UPDATE explorer_frontier SET url='https://kiln.example/', order_id='ovens'")
    conn.close()
    text, s = show(), site_of(show("--json"), "kiln.example")
    line = next(x for x in text.splitlines() if "kiln.example:" in x)
    assert said in line and "a page counts for one order only" in line and "not queued" not in line
    assert (s["verdict"], s["next"]) == ("taken", "")


@pytest.mark.parametrize("reason, back", [("probe_no_answer: 3 probes (last: http_403)", False),
                                          ("probe_no_answer: 3 probes (last: ConnectTimeout)", True)])
def test_a_stopped_site_comes_back_by_itself_only_when_the_explorer_does_that(home, show, reason, back):
    pages(home, "shop.example", 6, stopped=reason)
    conn = store.connect(home)
    with conn:
        conn.execute("UPDATE explorer_sites SET status_at=?", (NOW,))
    conn.close()
    text = show()
    assert ("tries it again by itself" in text, "leave the site out" in text) == (back, not back)
    conn = store.connect(home)
    with conn:
        conn.execute("UPDATE explorer_sites SET resumes=99")
    conn.close()
    assert "tries it again by itself" not in show() or stopcodes.TABLE["probe_no_answer"].cap is None


def test_the_edit_covers_every_missing_field(home, show):
    log(home, [refused(u, "no usable name or price, which the order requires") for u in pages(home, "shop.example", 6)])
    edit = next(shlex.split(c) for c in re.findall(r"`(ninshubur order edit [^`]+)`", show()))
    assert main(edit[1:]) == 0 and orders.load(home, "kilns").required == []


def test_a_busy_site_does_not_look_untouched(home, show):
    pages(home, "shop.example", 6, status="queued")
    conn = store.connect(home)
    fr = frontier.Frontier(conn, ordercli._policy(home), home, now=lambda: NOW)
    urls = [r[0] for r in conn.execute("SELECT url FROM explorer_frontier").fetchall()]
    for u in urls:
        fr.record(u, status=503, outcome="http_503")
    assert "shop.example: 6 pages queued, none read yet; the site was busy (HTTP 503) for 6 of them, which are asked again on a later day" in show()
    assert site_of(show("--json"), "shop.example")["pages_busy"] == 6
    conn.close()


def test_a_site_too_busy_to_the_end_is_not_called_one_to_drop(home, show):
    pages(home, "shop.example", 5, status="queued")
    conn, t = store.connect(home), [NOW]
    fr = frontier.Frontier(conn, ordercli._policy(home), home, now=lambda: t[0])
    for _ in range(fr.limits.probe_tries):
        for (u,) in conn.execute("SELECT url FROM explorer_frontier").fetchall():
            fr.record(u, status=429, outcome="http_429")
        t[0] += 2 * 86400
    assert {tuple(r) for r in conn.execute("SELECT status, outcome FROM explorer_frontier")} == {("failed", "http_429")}
    conn.close()
    text = show()
    assert "5 pages could not be read (HTTP 429)" in text and "leave the site out" not in text


def test_next_steps_fit_the_orders_state(home, show, capsys):
    log(home, [refused(u) for u in pages(home, "shop.example", 6)])

    def said(state: str) -> str:
        write_order(home, state=state)
        capsys.readouterr()
        assert main(["order", "show", "kilns"]) == 0
        return capsys.readouterr().out
    assert "Next" not in said("stopped")
    for state, words in (("paused", "queues it and starts the order again"), ("done", "queues it and starts the order again"),
                         ("draft", "queues it and starts the order,")):
        assert f"`ninshubur order apply kilns --yes` {words}" in said(state)


def test_a_site_the_order_does_not_name_says_so(home, show):
    log(home, [refused(u) for u in pages(home, "clay.example", 6)])
    text = show()
    assert "clay.example (not named by the order): 6 pages read" in text and "order try" not in text
    assert site_of(show("--json"), "clay.example")["named"] is False


def test_records_handed_over_long_ago_do_not_hide_the_reasons(home, show):
    urls = pages(home, "shop.example", 6)
    log(home, [refused(u) for u in urls])
    out = home / "explorer" / "out"
    out.mkdir(parents=True)
    (out / "2026-09-29.jsonl").write_text(json.dumps({"v": 2, "id": "a", "order": "kilns", "site": "shop.example", "page": urls[0],
                                                      "found_at": NOW - 13 * 86400}) + "\n")
    text = show()
    assert "1 record was handed over, the last on 2026-09-29, and is not in the table; 6 records had no usable price" in text and "yet" not in text


def test_a_page_dropped_from_the_queue_is_not_offered_again(home, show):
    pages(home, "shop.example", 2, status="dropped")
    text = show()
    assert "shop.example: 0 pages read, 0 rows; 2 pages were dropped from the queue" in text
    assert site_of(show("--json"), "shop.example")["next"] == ""
