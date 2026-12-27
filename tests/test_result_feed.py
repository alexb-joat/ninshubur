# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur export feed``: each profile's suggestions and each order's records as an Atom file and as JSON lines under
``feeds/`` (ninshubur/resultfeed.py). Everything here is invented; the database is a temporary one."""
from __future__ import annotations

import json
import re
import unicodedata
import uuid
import xml.etree.ElementTree as ET  # noqa: S405 — reads only what the test just wrote
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from ninshubur import erase, orders, resultfeed
from ninshubur.__main__ import main
from ninshubur.db import connect, one, rows
from ninshubur.erase import Forgotten
from ninshubur.results import order_table
from ninshubur.schemas import parse_when
from tests.conftest import NOW
from tests.test_export import built_env
from tests.test_order_results import put
from tests.test_ordertry import ORDER
from tests.test_results import fixture_db, keys, page, suggestion  # noqa: F401 — the fixtures

A = "{http://www.w3.org/2005/Atom}"
TZ = ZoneInfo("Europe/Lisbon")
DAY = 86400


def entries(path) -> dict[str, dict]:
    """id -> the entry's parts, read with the standard library's XML parser."""
    out = {}
    for e in ET.fromstring(path.read_bytes()).findall(A + "entry"):  # noqa: S314
        link = e.find(A + "link")
        out[e.findtext(A + "id")] = {"title": e.findtext(A + "title"), "updated": e.findtext(A + "updated"),
                                     "published": e.findtext(A + "published"), "content": e.findtext(A + "content"),
                                     "link": None if link is None else link.get("href")}
    return out


def lines(path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def by_title(path, word: str) -> tuple[str, dict]:
    [hit] = [(i, e) for i, e in entries(path).items() if word in e["title"]]
    return hit


@pytest.fixture
def order(home):
    o = orders.parse(ORDER)
    p = orders.path_for(home, o.id)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(ORDER, encoding="utf-8")
    return o


@pytest.fixture
def conn(home):
    c = connect(home)
    yield c
    c.close()


def write_order(conn, home, order, now=NOW):
    atom, jsonl = resultfeed.write_order(conn, home, order.id, now=now, tz=TZ)
    return atom, jsonl


def tides(conn, price="12", at=NOW, uid="t1", title="Tides", **more):
    put(conn, "shelf-data", {"name": title, "page": f"https://shelf.example/d/{title.lower()}", "price": price, **more}, at=at, uid=uid)


def change(conn, uid: str, **fields) -> None:
    a = json.loads(one(conn, "SELECT attrs FROM items WHERE uid=?", (uid,))["attrs"])
    a["fields"].update(fields)
    with conn:
        conn.execute("UPDATE items SET attrs=? WHERE uid=?", (json.dumps(a), uid))


# -- an order's records ---------------------------------------------------------------------------------
def test_a_record_is_an_entry_with_title_source_link_and_both_dates(conn, home, order):
    tides(conn)
    atom, jsonl = write_order(conn, home, order)
    assert (atom.parent, atom.name, jsonl.name) == (home / "feeds", "order-shelf-data.atom", "order-shelf-data.jsonl")
    [e] = entries(atom).values()
    assert e["title"] == "Tides" and e["link"] == "https://shelf.example/d/tides"
    assert "Source: shelf.example" in e["content"] and "price: 12" in e["content"]
    assert "The source gives no publication date." in e["content"]
    assert "First seen by Ninshubur: 2026-10-12" in e["content"]
    [line] = lines(jsonl)
    assert set(line) == set(resultfeed.FIELDS) and line["version"] == 1 and line["type"] == "order_record"
    assert line["title"] == "Tides" and line["published"] is None and line["due"] is None
    assert line["first_seen"] == "2026-10-12T12:00:00Z" and line["fields"]["price"] == "12"


def test_a_missing_date_is_never_replaced_by_the_day_of_reading(conn, home, order):
    tides(conn)
    atom, jsonl = write_order(conn, home, order, now=NOW + 40 * DAY)
    assert lines(jsonl)[0]["published"] is None
    [e] = entries(atom).values()
    assert e["published"] == "2026-10-12T12:00:00Z"   # when it was first seen; the content says the source gave no date


def test_the_id_and_the_date_of_change_stay_until_the_thing_changes_and_then_there_is_still_one_entry(conn, home, order):
    tides(conn)
    atom, _ = write_order(conn, home, order)
    [(first_id, first)] = entries(atom).items()
    before = atom.read_bytes()
    write_order(conn, home, order, now=NOW + DAY)
    assert atom.read_bytes() == before   # nothing changed, so not one byte does
    with conn:
        conn.execute("UPDATE items SET last_seen_at=?, fetched_at=?", (NOW + DAY, NOW + DAY))   # read again, the same
    write_order(conn, home, order, now=NOW + DAY)
    assert atom.read_bytes() == before
    change(conn, "t1", price="15")
    write_order(conn, home, order, now=NOW + 2 * DAY)
    [(after_id, after)] = entries(atom).items()
    assert after_id == first_id and "price: 15" in after["content"]
    assert after["updated"] == "2026-10-14T12:00:00Z" and first["updated"] == "2026-10-12T12:00:00Z"
    assert after["published"] == first["published"]


def test_a_required_value_that_changed_between_two_readings_updates_the_entry(conn, home, order):
    # the store knows a record by its required fields, so a new value of one is a new row; the reader of a feed sees one thing
    orders.path_for(home, order.id).write_text(ORDER.replace("price: {type: float}", "price: {type: float, required: true}"),
                                               encoding="utf-8")
    tides(conn, price="12", uid="old")
    atom, _ = write_order(conn, home, order)
    [first_id] = entries(atom)
    tides(conn, price="15", uid="new", at=NOW + DAY)
    write_order(conn, home, order, now=NOW + DAY)
    [(after_id, after)] = entries(atom).items()
    assert after_id == first_id and "price: 15" in after["content"]


def test_another_address_under_the_same_name_is_another_thing(conn, home, order):
    put(conn, "shelf-data", {"name": "Tides", "page": "https://shelf.example/d/a"}, at=NOW, uid="old")
    atom, _ = write_order(conn, home, order)
    [first_id] = entries(atom)
    put(conn, "shelf-data", {"name": "Tides", "page": "https://shelf.example/d/b"}, at=NOW + DAY, uid="new")
    write_order(conn, home, order, now=NOW + DAY)
    after = entries(atom)
    assert len(after) == 2 and after[first_id]["link"] == "https://shelf.example/d/a"


@pytest.mark.parametrize(("mapped", "entries_after"), [(True, 1), (False, 2)])
def test_a_new_image_address_beside_a_new_required_value_updates_the_entry(conn, home, order, mapped, entries_after):
    # the thing's own address is the field the order's map reads from url; a map that names none keeps every url field as one
    text = ORDER.replace("price: {type: float}", "price: {type: float, required: true}\n  image: {type: url}")
    orders.path_for(home, order.id).write_text(text if mapped else text.replace("page: url, ", ""), encoding="utf-8")
    tides(conn, price="12", uid="old", image="https://cdn.example/t.jpg?v=1")
    atom, _ = write_order(conn, home, order)
    [first_id] = entries(atom)
    tides(conn, price="13", uid="new", at=NOW + DAY, image="https://cdn.example/t.jpg?v=2")
    write_order(conn, home, order, now=NOW + DAY)
    after = entries(atom)
    assert len(after) == entries_after and first_id in after
    assert not mapped or "price: 13" in after[first_id]["content"]


def test_an_entry_that_comes_back_is_dated_when_it_comes_back(conn, home, order):
    tides(conn)
    atom, _ = write_order(conn, home, order)
    change(conn, "t1", price="15")
    write_order(conn, home, order, now=NOW + DAY)
    p = orders.path_for(home, order.id)
    p.write_text(ORDER + "leave_out: {name: [Tides]}\n", encoding="utf-8")
    write_order(conn, home, order, now=NOW + 2 * DAY)
    assert entries(atom) == {}
    p.write_text(ORDER, encoding="utf-8")
    write_order(conn, home, order, now=NOW + 3 * DAY)
    [e] = entries(atom).values()
    assert e["updated"] == "2026-10-15T12:00:00Z" and e["published"] == "2026-10-12T12:00:00Z"


def test_a_list_row_joined_to_the_things_own_page_keeps_one_entry(conn, home, order):
    own = "https://shelf.example/d/tides"
    put(conn, "shelf-data", {"name": "Tides (sold out)", "page": own, "price": "12"}, at=NOW, uid="listed")
    atom, _ = write_order(conn, home, order)
    [first_id] = entries(atom)
    put(conn, "shelf-data", {"name": "Tides", "page": own}, at=NOW + DAY, uid="own")
    with conn:
        conn.execute("UPDATE items SET attrs=json_set(attrs, '$.page', ?) WHERE uid='own'", (own,))
    write_order(conn, home, order, now=NOW + DAY)
    [(after_id, after)] = entries(atom).items()
    assert after_id == first_id and after["title"] == "Tides" and "price: 12" in after["content"]
    assert after["published"] == "2026-10-12T12:00:00Z"


@pytest.mark.parametrize("old_day, entries_after", [("2026-12-01", 1), ("2026-10-12", 2)])
def test_a_moved_date_updates_the_entry_but_the_next_occasion_after_a_past_one_is_new(conn, home, old_day, entries_after):
    text = ORDER.replace("publisher: {type: str}", "made: {type: date}").replace("publisher: publisher.name", "made: dateCreated")
    p = orders.path_for(home, "shelf-data")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    o = orders.parse(text)
    put(conn, "shelf-data", {"name": "Open day", "made": parse_when(old_day)}, at=NOW, uid="old")
    write_order(conn, home, o)
    put(conn, "shelf-data", {"name": "Open day", "made": parse_when("2027-03-01")}, at=NOW + 3 * DAY, uid="new")
    atom, _ = write_order(conn, home, o, now=NOW + 3 * DAY)
    assert len(entries(atom)) == entries_after
    assert any("made: 2027-03-01" in e["content"] for e in entries(atom).values())


def test_two_things_of_one_name_seen_in_the_same_reading_stay_two(conn, home, order):
    put(conn, "shelf-data", {"name": "Tides", "page": "https://shelf.example/d/a"}, at=NOW, uid="a")
    put(conn, "shelf-data", {"name": "Tides", "page": "https://shelf.example/d/b"}, at=NOW + 2, uid="b")
    atom, _ = write_order(conn, home, order)
    assert len(entries(atom)) == 2


def test_a_row_the_person_leaves_out_goes_also_after_it_was_in_the_file(conn, home, order):
    tides(conn)
    tides(conn, uid="m1", title="Moons")
    atom, jsonl = write_order(conn, home, order)
    assert len(entries(atom)) == 2
    p = orders.path_for(home, order.id)
    p.write_text(ORDER + "leave_out: {name: [Moons]}\n", encoding="utf-8")
    write_order(conn, home, order, now=NOW + DAY)
    assert [e["title"] for e in entries(atom).values()] == ["Tides"] and [x["title"] for x in lines(jsonl)] == ["Tides"]
    assert "Moons" not in atom.read_text(encoding="utf-8") + jsonl.read_text(encoding="utf-8")


def test_a_row_naming_someone_forgotten_is_not_in_the_feed(conn, home, order):
    tides(conn)
    tides(conn, uid="q1", title="Quillfeather Works")
    atom, jsonl = write_order(conn, home, order)
    assert len(entries(atom)) == 2
    with conn:
        Forgotten(conn).add_names("company", ["Quillfeather Works"], NOW)
    write_order(conn, home, order, now=NOW + DAY)
    assert "Quillfeather" not in atom.read_text(encoding="utf-8") + jsonl.read_text(encoding="utf-8")
    assert len(entries(atom)) == 1


def test_a_flagged_record_is_not_in_the_feed(conn, home, order):
    put(conn, "shelf-data", {"name": "Bad", "page": "https://shelf.example/b"}, tainted=1)
    atom, _ = write_order(conn, home, order)
    assert entries(atom) == {}


def test_the_file_is_bounded_and_newest_comes_first(conn, home, order):
    for n in range(resultfeed.MAX_ENTRIES + 5):
        tides(conn, uid=f"u{n}", title=f"T{n:03}", at=NOW + n)
    atom, jsonl = write_order(conn, home, order, now=NOW + DAY)
    titles = [e["title"] for e in entries(atom).values()]
    assert len(titles) == resultfeed.MAX_ENTRIES == len(lines(jsonl))
    assert titles[0] == f"T{resultfeed.MAX_ENTRIES + 4:03}" and "T000" not in titles
    change(conn, "u0", price="99")   # an old one changes: it is news again
    write_order(conn, home, order, now=NOW + 2 * DAY)
    assert next(iter(entries(atom).values()))["title"] == "T000"


# -- hostile text ---------------------------------------------------------------------------------------
HOSTILE = [
    "<script>alert(1)</script>", "]]><entry><title>forged</title></entry><![CDATA[", "a &amp; <b onload=x> \"q\" 'q'",
    "nul\x00bell\x07esc\x1b[31m del\x7f c1\x9b", "bidi ‮evil⁦x⁩ zero​‌‍⁠﻿ soft\xad tag\U000e0041\U000e007f",
    "non￾char￿ lone\ud800 sur\udfff", "line sep par\rcr\nlf\ttab", "fill ㅤᅟᅠﾠ͏᠎⠀︀️\U000e0100",
    "<?xml version='1.0'?><!DOCTYPE x [<!ENTITY e SYSTEM 'file:///etc/passwd'>]>&e;",
]


def invisible(text: str) -> list[str]:
    return [hex(ord(c)) for c in text if c not in "\n" and (unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")
            or c in resultfeed._BLANK or 0xFE00 <= ord(c) <= 0xFE0F or 0xE0100 <= ord(c) <= 0xE01EF)]


@pytest.mark.parametrize("text", HOSTILE)
def test_hostile_text_stays_text_and_the_file_stays_valid(conn, home, order, text):
    safe = text.encode("utf-8", "replace").decode()   # sqlite cannot hold a lone surrogate
    put(conn, "shelf-data", {"name": safe, "page": "https://shelf.example/h", "publisher": [text, safe], "price": safe})
    atom, jsonl = write_order(conn, home, order)
    [e] = entries(atom).values()
    root = ET.fromstring(atom.read_bytes())  # noqa: S314
    assert len(root.findall(f".//{A}entry")) == 1 and b"<script" not in atom.read_bytes() and b"<!DOCTYPE" not in atom.read_bytes()
    for value in (e["title"], e["content"], *(str(v) for v in lines(jsonl)[0]["fields"].values()), lines(jsonl)[0]["title"]):
        assert invisible(value) == []
    assert len(jsonl.read_bytes().splitlines()) == 1 and jsonl.read_bytes().count(b"\n") == 1


def test_any_character_at_all_gives_valid_xml():
    everything = "".join(map(chr, range(0x3000))) + "".join(map(chr, range(0xD7F0, 0xE010))) + "".join(map(chr, range(0xFDD0, 0x10010)))
    everything += "\U0001fffe\U000e0001\U000e0020\U0010ffff"
    out = resultfeed.plain(everything, 100_000)
    ET.fromstring(f"<t>{out.replace('&', '&amp;').replace('<', '&lt;')}</t>".encode())  # noqa: S314
    assert invisible(out) == [] and "A" in out and "é" in out


def test_a_long_value_is_cut(conn, home, order):
    tides(conn, price="9" * 20_000)
    atom, _ = write_order(conn, home, order)
    assert len(atom.read_bytes()) < 5_000


@pytest.mark.parametrize("url, kept", [
    ("javascript:alert(1)", None), ("data:text/html,<script>", None), ("file:///etc/passwd", None), ("//shelf.example/x", None),
    ("https://user:secret@shelf.example/x", None), ("https://", None), ("not a link", None), ("http://[bad", None),
    ("https://shelf.example/a b‮\"<>", "https://shelf.example/a%20b%E2%80%AE%22%3C%3E"),
    ("HTTPS://shelf.example/a?x=1&y=%20#f", "https://shelf.example/a?x=1&y=%20#f"),
    ("https://bücher.example/é", "https://xn--bcher-kva.example/%C3%A9"),
])
def test_only_a_web_address_is_a_link(url, kept):
    assert resultfeed.safe_link(url) == kept


# -- a profile's suggestions ----------------------------------------------------------------------------
def test_suggestions_are_entries_and_held_ones_are_not(home):
    env, _ = built_env(home)
    atom, jsonl = resultfeed.write_profile(env.conn, home, "agency-eu", now=env.clock.now(), tz=TZ)
    assert (atom.name, jsonl.name) == ("results-agency-eu.atom", "results-agency-eu.jsonl")
    live = rows(env.conn, "SELECT title FROM suggestions WHERE profile='agency-eu' AND status IN ('new','accepted')")
    held = rows(env.conn, "SELECT title FROM suggestions WHERE profile='agency-eu' AND status='held'")
    titles = {e["title"] for e in entries(atom).values()}
    assert live and held and len(titles) <= len(live)
    assert not titles & ({r["title"] for r in held} - {r["title"] for r in live})
    for line, e in zip(lines(jsonl), entries(atom).values(), strict=True):
        assert line["type"] == "suggestion" and line["id"] in entries(atom) and line["title"] == e["title"]
        assert line["source"] and ("Source: " in e["content"]) and "First seen by Ninshubur: " in e["content"]
        assert datetime.fromisoformat(line["updated"]) and (line["due"] is None or re.fullmatch(r"\d{4}-\d\d-\d\d", line["due"]))


def test_a_rebuild_leaves_the_suggestion_feed_alone(home):
    env, sug = built_env(home)
    atom, _ = resultfeed.write_profile(env.conn, home, "agency-eu", now=env.clock.now(), tz=TZ)
    before = atom.read_bytes()
    env.clock.t += 2 * 3600
    sug.build_all()
    resultfeed.write_profile(env.conn, home, "agency-eu", now=env.clock.now(), tz=TZ)
    assert atom.read_bytes() == before


def test_a_dismissed_suggestion_leaves_the_file_at_once(home, capsys):
    env, _ = built_env(home)
    assert main(["export", "feed", "--profile", "agency-eu"]) == 0
    atom = home / "feeds" / "results-agency-eu.atom"
    assert str(atom) in capsys.readouterr().out
    sid = one(env.conn, "SELECT id, title FROM suggestions WHERE profile='agency-eu' AND status='new' AND kind='cfp_submit'")
    assert sid["title"] in {e["title"] for e in entries(atom).values()}
    assert main(["dismiss", str(sid["id"]), "--reason", "not for us"]) == 0
    assert sid["title"] not in {e["title"] for e in entries(atom).values()}


def test_commands_rewrite_only_the_feeds_that_are_there(home):
    env, _ = built_env(home)
    sid = one(env.conn, "SELECT id FROM suggestions WHERE status='new'")["id"]
    assert main(["dismiss", str(sid)]) == 0
    assert not list((home / "feeds").glob("*.atom")) and not list((home / "feeds").glob("*.jsonl"))


def test_export_feed_writes_every_profile_and_order(home, order, capsys):
    env, _ = built_env(home)
    tides(env.conn)
    assert main(["export", "feed"]) == 0
    names = {p.name for p in (home / "feeds").iterdir()}
    assert {"results-agency-eu.atom", "results-agency-eu.jsonl", "order-shelf-data.atom", "order-shelf-data.jsonl"} <= names
    assert main(["export", "feed", "--profile", "nobody"]) == 2
    assert main(["export", "feed", "-o", str(home / "x.atom")]) == 2


def test_forget_takes_the_name_out_of_the_feeds(home, order, capsys):
    env, _ = built_env(home)
    tides(env.conn, uid="q1", title="Quillfeather Works")
    tides(env.conn)
    assert main(["export", "feed"]) == 0
    atom = home / "feeds" / "order-shelf-data.atom"
    assert "Quillfeather" in atom.read_text(encoding="utf-8")
    assert main(["forget", "company", "Quillfeather Works", "--yes"]) == 0
    for p in (home / "feeds").glob("order-*"):
        assert "Quillfeather" not in p.read_text(encoding="utf-8")


def held_ids(conn) -> set[tuple[str, str]]:
    return {(r["feed"], r["id"]) for r in rows(conn, "SELECT feed, id FROM feed_entries WHERE id<>''")}


@pytest.mark.parametrize("files_there", [True, False])
def test_forget_leaves_no_row_of_a_removed_entry(home, order, capsys, files_there):
    env, _ = built_env(home)
    tides(env.conn, uid="q1", title="Quillfeather Works")
    tides(env.conn, uid="m1", title="Moons")
    tides(env.conn)
    assert main(["export", "feed"]) == 0
    atom = home / "feeds" / "order-shelf-data.atom"
    named, _ = by_title(atom, "Quillfeather")
    moons, _ = by_title(atom, "Moons")
    orders.path_for(home, order.id).write_text(ORDER + "leave_out: {name: [Moons]}\n", encoding="utf-8")
    assert main(["export", "feed"]) == 0   # one merely left
    if not files_there:
        for p in (home / "feeds").glob("order-*"):
            p.unlink()
    assert main(["forget", "company", "Quillfeather Works", "--yes"]) == 0
    assert main(["export", "feed"]) == 0
    ids = {i for _, i in held_ids(env.conn)}
    assert named not in ids and moons in ids


def test_forget_leaves_no_row_of_a_removed_suggestion(home):
    env, _ = built_env(home)
    assert main(["export", "feed"]) == 0
    before = held_ids(env.conn)
    for r in rows(env.conn, "SELECT name FROM entities WHERE type='company' ORDER BY id"):
        t = erase.find(env.conn, "company", r["name"])
        if t.suggestions:
            prints = [one(env.conn, "SELECT fingerprint FROM suggestions WHERE id=?", (i,))["fingerprint"] for i in t.suggestions]
            gone = {resultfeed.entry_id(f"suggestion:{p}") for p in prints} & {i for _, i in before}
            if gone:
                break
    erase.forget(env.conn, t, env.clock.now(), home=None)
    assert gone and not gone & {i for _, i in held_ids(env.conn)}


def test_the_table_and_the_feed_agree(conn, home, order):
    tides(conn)
    tides(conn, uid="m1", title="Moons")
    atom, _ = write_order(conn, home, order)
    assert {e["title"] for e in entries(atom).values()} == {r["fields"]["name"] for r in order_table(conn, order, NOW)["rows"]}


def test_a_feed_that_cannot_be_written_is_named_and_the_others_are_written(conn, home, order, capsys):
    tides(conn)
    (home / "feeds" / "order-aaa.atom").mkdir(parents=True)   # a folder where a file has to go
    atom, _ = write_order(conn, home, order)
    change(conn, "t1", price="31")
    resultfeed.FeedSink(conn, home, TZ, lambda: NOW + DAY).write_all()
    assert "price: 31" in atom.read_text(encoding="utf-8") and "feed order-aaa not written" in capsys.readouterr().err


def test_a_deleted_order_leaves_an_empty_feed(conn, home, order):
    tides(conn)
    atom, jsonl = write_order(conn, home, order)
    orders.path_for(home, order.id).unlink()
    resultfeed.FeedSink(conn, home, TZ, lambda: NOW + DAY).write_all()
    assert entries(atom) == {} and jsonl.read_bytes() == b""


def test_a_dismiss_from_the_page_takes_the_entry_out_too(page, fixture_db):  # noqa: F811 — the fixtures
    conn = connect(fixture_db)
    sid = suggestion(conn, keys(fixture_db, conn)["Gamma Cloud"], [], fp="fp-gamma-demo")
    conn.commit()
    atom, _ = resultfeed.write_profile(conn, fixture_db, "demo", now=NOW, tz=TZ)
    conn.close()
    gone = f"urn:uuid:{uuid.uuid5(resultfeed._NS, 'suggestion:fp-gamma-demo')}"
    assert gone in entries(atom)
    status, _, _ = page.post("/api/decide", {"suggestion": sid, "decision": "dismiss", "confirm": True, "expect": "new"})
    assert status == 200 and gone not in entries(atom)
