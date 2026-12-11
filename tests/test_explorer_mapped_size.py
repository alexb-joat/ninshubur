# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The size cap on mapped records (G58): one hand-off line each, counted in UTF-8 bytes; and the whole list can never make
the parent refuse a page's links and events."""
from __future__ import annotations

import json

from ninshubur.explorer import extract as ex
from ninshubur.explorer import handoff, store
from ninshubur.explorer.caps import RECORD_CAPS
from ninshubur.explorer.extract import MAPPED_RECORD_BYTES, extract, fit_mapped
from ninshubur.explorer.sandbox import SandboxLimits, check_output, limits_from

BASE = "https://shelf.example/"
CAP = MAPPED_RECORD_BYTES


def size(rec: dict) -> int:
    return len(json.dumps(rec, ensure_ascii=False).encode("utf-8"))


def rec_of(n_bytes: int, char: str = "x") -> dict:
    """A record whose JSON is exactly ``n_bytes`` bytes, made of ``char`` in fields of at most 400 characters (the parent takes no
    value over 500); an ascii letter makes up an odd byte."""
    width = len(char.encode("utf-8"))
    for k in range(1, 200):
        empty = {f"f{i}": "" for i in range(k)}
        pad = n_bytes - size(empty)
        if pad < 0:
            break
        chars, extra = divmod(pad, width)
        if chars + extra <= 400 * k:
            fields = [char * min(400, max(0, chars - 400 * i)) for i in range(k)]
            fields[-1] += "x" * extra
            r = dict(zip(empty, fields, strict=True))
            assert size(r) == n_bytes and all(len(v) <= 400 + 1 for v in r.values())
            return r
    raise AssertionError(n_bytes)


EMPTY = {"v": 1, "links": [], "records": []}


# -- the numbers --------------------------------------------------------------------------------------------------
def test_the_numbers_come_from_the_hand_off_and_the_worst_line_fits():
    assert ex.HANDOFF_MAX_LINE == handoff.MAX_LINE
    assert ex.ANSWER_FLOOR == SandboxLimits().max_output == 2_000_000
    assert ex.MAPPED_CAPS["name"] == 40 and handoff.CAPS["id"] == 24 and handoff.CAPS["site"] == 253
    assert RECORD_CAPS["url"] == 2048 and store.MAX_ORDER_ID == 40
    worst = {"v": handoff.ORDER_VERSION, "id": "i" * handoff.CAPS["id"], "order": "o" * store.MAX_ORDER_ID,
             "fields": rec_of(CAP), "site": "s" * handoff.CAPS["site"], "page": "p" * RECORD_CAPS["url"], "stage": "admitted",
             "taint": ["t" * 25] * 15, "found_at": 1700000000.123456}
    raw = json.dumps(worst, ensure_ascii=False).encode()
    assert len(raw) <= handoff.MAX_LINE
    assert handoff.MAX_LINE - len(raw) < 100      # and the envelope is not wastefully large


def test_the_floor_is_the_least_the_parent_ever_allows_the_answer():
    class Lim:
        parser_memory_mb, parser_cpu_s, parser_timeout_s, max_body_bytes = 1024, 10, 20.0, 1_000
    assert limits_from(Lim).max_output == ex.ANSWER_FLOOR


# -- one line each ------------------------------------------------------------------------------------------------
def test_a_record_one_byte_under_the_cap_is_kept_and_one_byte_over_is_dropped_with_a_note():
    keep, notes = fit_mapped([rec_of(CAP - 1)], EMPTY)
    assert keep == [rec_of(CAP - 1)] and notes == []
    keep, notes = fit_mapped([rec_of(CAP)], EMPTY)
    assert keep == [rec_of(CAP)] and notes == []
    keep, notes = fit_mapped([rec_of(CAP + 1)], EMPTY)
    assert keep == [] and len(notes) == 1 and "1 mapped record(s) dropped" in notes[0] and str(CAP) in notes[0]


def test_a_record_is_dropped_whole_never_cut_and_the_others_stay_in_order():
    a, b, c = rec_of(100), rec_of(CAP + 50), rec_of(200)
    keep, notes = fit_mapped([a, b, c], EMPTY)
    assert keep == [a, c] and notes and "1 mapped" in notes[0]


def test_text_is_counted_in_utf8_bytes_not_characters():
    two = rec_of(CAP, "é")             # CAP bytes, about half as many characters: kept
    over = rec_of(CAP + 1, "x")        # only ascii: one over
    wide = rec_of(CAP + 1, "é")                  # fewer characters than the cap, more bytes than it
    assert sum(map(len, wide.values())) < CAP < size(wide)
    keep, notes = fit_mapped([two], EMPTY)
    assert keep == [two] and not notes
    keep, notes = fit_mapped([wide, over], EMPTY)
    assert keep == [] and "2 mapped" in notes[0]
    four = rec_of(CAP + 1, "😀")
    assert fit_mapped([four], EMPTY)[0] == []


def test_the_size_is_counted_as_the_hand_off_writes_it_not_escaped():
    r = rec_of(CAP, "é")
    assert len(json.dumps(r).encode()) > CAP        # escaped, it would be six bytes a character
    assert fit_mapped([r], EMPTY)[0] == [r]


# -- the whole answer ---------------------------------------------------------------------------------------------
def test_mapped_records_that_do_not_fit_the_answer_are_dropped_and_nothing_else_is():
    big = {"v": 1, "links": ["https://a.example/" + "é" * 1500] * 100, "records": [{"name": "E"}]}
    used = len(json.dumps(big).encode())
    assert 100_000 < used < ex.ANSWER_FLOOR
    room = ex.ANSWER_FLOOR - ex.ANSWER_RESERVE - used
    each = len(json.dumps(rec_of(1000)).encode()) + 2
    recs = [rec_of(1000, "x")] * (room // each + 5)
    keep, notes = fit_mapped(recs, big)
    assert len(keep) == room // each and notes and "no room" in notes[0]
    assert len(json.dumps({**big, "mapped": keep}).encode()) < ex.ANSWER_FLOOR


def test_a_page_built_to_overflow_the_answer_still_gives_its_links_and_events(tmp_path):
    """173 links of 1,900 non-ascii characters each (six bytes a character once written) fill all but about 20 KB of the answer;
    50 mapped records of about 700 bytes each (each one fits a hand-off line) would not fit in what is left."""
    links = "".join(f"<a href='/p{i}/{'é' * 1900}'>l</a>" for i in range(173))
    events = [{"@type": "Event", "name": f"E{i}", "startDate": "2027-01-01"} for i in range(3)]
    sets = [{"@type": "Dataset", "name": "D" * 100 + str(i), "description": "d" * 300, "keywords": ["k" * 50] * 3} for i in range(60)]
    ld = "".join(f"<script type='application/ld+json'>{json.dumps(o)}</script>" for o in [*events, *sets])
    body = f"<html><head><title>T</title>{ld}</head><body>{links}</body></html>".encode()
    how = {"structured": {"types": ["Dataset"], "map": {"name": "name", "description": "description", "keywords": "keywords"}}}
    plain = extract(body, BASE, "text/html")
    asked = extract(body, BASE, "text/html", how)
    assert len(plain["links"]) == 173 and len(plain["records"]) == 3
    base = len(json.dumps(plain).encode())
    assert ex.ANSWER_FLOOR - 40_000 < base < ex.ANSWER_FLOOR - 10_000       # the page nearly fills the answer on its own
    got = check_output(json.dumps(asked).encode(), ex.ANSWER_FLOOR, mapped=True)   # and the parent takes the answer whole
    assert got["links"] == plain["links"] and got["records"] == plain["records"]
    assert 0 < len(got["mapped"]) < 50 and "no room" in got["mapped_notes"][0]


def test_the_notes_are_counts_and_the_answer_without_a_how_has_no_notes():
    body = b"<html><head><title>T</title></head><body></body></html>"
    assert "mapped_notes" not in extract(body, BASE, "text/html")
    assert extract(body, BASE, "text/html", {"structured": {"types": ["X"], "map": {"a": "b"}}})["mapped_notes"] == []
