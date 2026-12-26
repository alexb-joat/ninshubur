# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``leave_out`` of an order: words in a field that keep a row out of the table (ninshubur/orderwords.py), from the order file and the page's form
to the table, the sheet, the preview and the way back. Records, pages and sites are invented."""
from __future__ import annotations

import csv
import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from ninshubur import orders, orderwords, results, web
from ninshubur.__main__ import main
from ninshubur.db import connect
from tests.conftest import NOW
from tests.test_explorer_sandbox import needs_bwrap
from tests.test_order_any_topic import LOOM_ROWS, LOOMS, machine, run_to_rows  # noqa: F401 — the fixture
from tests.test_order_results import put
from tests.test_ordertry import ORDER, Rig, _dataset
from tests.test_web_orders import get, page, post  # noqa: F401 — the fixture

VANS = {
    "id": "used-vans", "title": "Used vans", "question": "Which used vans are for sale?", "state": "draft",
    "fields": {"name": {"type": "str", "required": True}, "status": {"type": "str"}, "tags": {"type": "list_str"},
               "kind": {"type": "enum", "values": ["offer", "wanted ad"]}, "price": {"type": "float"}, "seen": {"type": "date"}},
    "where": {"sites": ["vans.example"], "search": [], "sources": []},
    "much": {"pages_per_day": 20, "budget_share": 0.1, "look_again": "7d"},
}


def van(leave_out=None, **changed) -> orders.Order:
    data = {**VANS, **changed, **({} if leave_out is None else {"leave_out": leave_out})}
    return orders.parse(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def hit(word: str, cell) -> bool:
    return bool(orderwords.found(van({"tags": [word]}).leave_out, {"tags": cell}))


# -- the order ------------------------------------------------------------------------------------------------------------
def test_an_order_takes_words_for_its_fields_and_is_written_and_read_back_the_same():
    o = van({"status": ["sold", "on hold"], "name": ["wanted"]})
    assert o.leave_out == {"status": ["sold", "on hold"], "name": ["wanted"]}
    assert orders.parse(orders.render(o)) == o
    assert orders.with_state(o, "running").leave_out == orders.copy_of(o, "more-vans").leave_out == o.leave_out


@pytest.mark.parametrize("nothing", [None, {}, {"status": []}])
def test_an_order_without_words_is_the_order_it_was(nothing):
    o = van(nothing)
    assert o == van() and o.leave_out == {} and "leave_out" not in o.to_data() and "leave_out" not in orders.render(o)


@pytest.mark.parametrize("leave_out, said", [
    (["sold"], "leave_out must be a mapping"),
    ({"colour": ["red"]}, "'colour' is not a field of the order"),
    ({"price": ["free"]}, "price is a float"),
    ({"seen": ["2027"]}, "seen is a date"),
    ({"status": "sold"}, "must be a list"),
    ({"status": [f"word{i}" for i in range(orderwords.MAX_WORDS + 1)]}, f"at most {orderwords.MAX_WORDS}"),
    ({"status": [""]}, "1 to 60 characters"),
    ({"status": ["x" * 61]}, "1 to 60 characters"),
    ({"status": ["so\nld"]}, "1 to 60 characters"),
    ({"status": ["sold\u202e"]}, "1 to 60 characters"),
    ({"status": [False]}, "put quotes around it"),
    ({"status": ["s"]}, "at least two letters or digits"),
    ({"status": [".*"]}, "at least two letters or digits"),
    ({"status": ["sold, reserved"]}, "without a comma"),
    ({"status": ["sold", "SOLD!"]}, "is there twice"),
])
def test_an_odd_word_is_refused_with_a_plain_line(leave_out, said):
    with pytest.raises(orders.OrderError) as e:
        van(leave_out)
    assert said in str(e.value) and "leave_out" in str(e.value) and "\n" not in str(e.value)


# -- the rule -------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("word, cell", [
    ("sold", "Sold"), ("sold", "SOLD - Fjordvan 300"), ("sold", "This one is sold."), ("sold out", "Sold-out"), ("Sold", ["blue", "sold"]),
    ("reserve", "Réservé"), ("réservé", "RESERVE"), ("vendu", "déjà vendu"), ("satildi", "SATILDI"), ("satıldı", "SATILDI"), ("verkauft", "VERKAUFT!"),
    ("продан", "ПРОДАН вчера"), ("πωληθηκε", "Πωλήθηκε"), ("बिक गया", "यह बिक गया है"), ("مباع", "مُباع"), ("已售", "此车已售出"), ("売約済み", "【売約済み】"),
    ("ขายแล้ว", "รถขายแล้วค่ะ"), ("판매완료", "판매완료 (어제)"), ("トラック", "中古トラックです"),
    ("not for sale", "Not for sale"), ("sold", "not reserved, sold"),
    ("sold", "Lot no 12 sold"), ("sold", "sold separately"),
])
def test_a_whole_word_or_phrase_is_found_whatever_its_capitals_and_accents(word, cell):
    assert hit(word, cell)


@pytest.mark.parametrize("word, cell", [
    ("sold", "Unsold"), ("sold", "soldier green"), ("sold", "resold"), ("sold out", "sold on, out now"), ("sold", ["so", "ld"]), ("sold out", ["sold", "out"]),
    ("sold", "not sold"), ("sold", "Not yet sold"), ("sold", "isn't sold"), ("sold", "hasn’t been sold"), ("sold", "un-sold"), ("sold", "never sold"),
    ("verkauft", "noch nicht verkauft"), ("vendu", "pas encore vendu"), ("vendido", "no vendido"), ("venduto", "non ancora venduto"),
    ("продан", "ещё не продан"), ("prodato", "nije prodato"), ("已售", "未已售"), ("售出", "未售出"), ("ขายแล้ว", "ยังไม่ขายแล้ว"),
    ("बिका", "बिकी"), ("トラ", "トランク"), ("s.ld", "sold"), ("sold*", "solder"), ("sold", None), ("sold", ""), ("sold", []),
])
def test_a_part_of_a_word_a_word_after_not_and_an_empty_cell_are_not_found(word, cell):
    assert not hit(word, cell)


def test_a_field_looks_only_for_its_own_words():
    o = van({"status": ["sold"]})
    assert orderwords.found(o.leave_out, {"name": "Sold House Removals van", "status": "available"}) == []
    assert orderwords.found(o.leave_out, {"name": "Van", "status": "sold"}) == [{"field": "status", "word": "sold"}]


def test_a_cell_built_to_be_slow_is_read_at_once():
    import time
    at = time.perf_counter()
    for _ in range(200):
        hit("a a a a a a a a b", "a " * 250)
    assert time.perf_counter() - at < 5


# -- the table ------------------------------------------------------------------------------------------------------------
@pytest.fixture
def lot(home):
    conn = connect(home)
    for n, (name, status) in enumerate([("Alder 200", "for sale"), ("Birch 300", "Sold"), ("Cedar 400", None), ("Dogwood 500", "sold - reserved before"),
                                        ("Elm 600", "RESERVED"), ("Fir 700", "unsold"), ("Wanted: Gorse 800", "open")]):
        put(conn, "used-vans", {"name": name, **({"status": status} if status else {})}, site="vans.example", at=NOW - n)
    put(conn, "used-vans", {"name": "Flagged", "status": "sold"}, tainted=1)
    yield conn
    conn.close()


def save(home, order) -> None:
    (home / "orders").mkdir(exist_ok=True)
    (home / "orders" / f"{order.id}.yaml").write_text(orders.render(order), encoding="utf-8")


def names(rows) -> list[str]:
    return [r["fields"]["name"] for r in rows]


def test_the_table_leaves_the_rows_out_says_by_which_word_and_keeps_them_to_look_at(lot):
    t = results.order_table(lot, van({"status": ["sold", "reserved"], "name": ["wanted"]}), NOW)
    assert names(t["rows"]) == ["Alder 200", "Cedar 400", "Fir 700"] and t["left_out"] == 1
    said = t["left_out_by_words"]
    assert names(said["rows"]) == ["Birch 300", "Dogwood 500", "Elm 600", "Wanted: Gorse 800"]
    assert said["rows"][1]["by"] == [{"field": "status", "word": "sold"}, {"field": "status", "word": "reserved"}]
    assert said["words"] == [{"field": "status", "word": "sold", "rows": 2}, {"field": "status", "word": "reserved", "rows": 2},
                             {"field": "name", "word": "wanted", "rows": 1}]
    text = "\n".join(results.order_lines(t))
    assert "4 rows left out by the order's words: status “sold” 2, status “reserved” 2, name “wanted” 1 (some rows have more than one)" in text
    assert "--left-out" in text and "Birch" not in text


def test_an_order_without_words_has_the_table_it_had(lot):
    t = results.order_table(lot, van(), NOW)
    assert len(t["rows"]) == 7 and set(t) == {"order", "columns", "money", "rows", "left_out", "left_out_sites"}
    assert results.order_lines(t)[-1] == ("7 records of order used-vans; 1 left out because a detector flagged them or the page they were read on "
                                             "(shelf.example: 1)")


def test_changing_the_words_brings_the_rows_back_and_the_records_stay(lot, home, capsys):
    before = lot.execute("SELECT id, attrs FROM items ORDER BY id").fetchall()
    save(home, van())
    assert main(["order", "edit", "used-vans", "leave_out.status=sold, reserved"]) == 0
    capsys.readouterr()
    main(["order", "results", "used-vans", "--json"])
    assert len(json.loads(capsys.readouterr().out)["rows"]) == 4
    assert main(["order", "edit", "used-vans", "leave_out.status="]) == 0
    capsys.readouterr()
    main(["order", "results", "used-vans", "--json"])
    assert len(json.loads(capsys.readouterr().out)["rows"]) == 7
    assert "leave_out" not in (home / "orders" / "used-vans.yaml").read_text()
    assert [tuple(r) for r in lot.execute("SELECT id, attrs FROM items ORDER BY id")] == [tuple(r) for r in before]


def test_the_command_lists_the_rows_that_were_left_out(lot, home, capsys):
    save(home, van({"status": ["sold"]}))
    assert main(["order", "results", "used-vans", "--left-out"]) == 0
    text = capsys.readouterr().out
    assert "Birch 300" in text and "Dogwood 500" in text and "status “sold”" in text and "Alder" not in text
    assert main(["order", "results", "used-vans", "--left-out", "--csv"]) == 0
    head, *body = csv.reader(io.StringIO(capsys.readouterr().out.lstrip("\ufeff")))
    assert head[-1] == "left out by" and [r[0] for r in body] == ["Birch 300", "Dogwood 500"]
    assert main(["order", "results", "used-vans", "--csv"]) == 0
    got = capsys.readouterr()
    assert "Birch" not in got.out and "2 rows left out by the order's words" in got.err


def test_the_sheet_has_no_such_row_and_says_how_many_there_are(lot, home, tmp_path, capsys):
    save(home, van({"status": ["sold"]}))
    assert main(["order", "sheet", "used-vans", "--out", str(tmp_path / "s.csv")]) == 0
    said = capsys.readouterr().out
    assert "5 of 5 rows" in said and "2 rows left out by the order's words: status “sold” 2" in said
    assert "Birch" not in (tmp_path / "s.csv").read_text(encoding="utf-8-sig")


def test_a_sheet_with_every_row_left_out_says_so_and_not_that_there_is_none(home, tmp_path, capsys):
    conn = connect(home)
    put(conn, "used-vans", {"name": "Birch 300", "status": "sold"})
    conn.close()
    save(home, van({"status": ["sold"]}))
    assert main(["order", "sheet", "used-vans", "--out", str(tmp_path / "s.csv")]) == 1
    assert "1 row left out by the order's words" in capsys.readouterr().err


def test_the_preview_says_how_many_stored_rows_the_words_leave_out(lot, home, capsys):
    save(home, van({"status": ["sold", "swapped"]}))
    assert main(["order", "preview", "used-vans"]) == 0
    text = capsys.readouterr().out
    assert "leaves out of the table: 2 of the 7 rows stored now (status “sold” 2, status “swapped” 0)" in text
    main(["order", "preview", "used-vans", "--json"])
    assert json.loads(capsys.readouterr().out)["leave_out"]["rows"] == 2
    save(home, van())
    main(["order", "preview", "used-vans", "--json"])
    assert "leave_out" not in json.loads(capsys.readouterr().out)


# -- the page -------------------------------------------------------------------------------------------------------------
def test_the_page_s_calls_preview_save_and_show_the_words(lot, home, page):  # noqa: F811
    save(home, van())
    form = {k: v for k, v in VANS.items() if k != "state"} | {"leave_out": {"status": ["sold"]}}
    s, shown = post(page, "/api/order/preview", {"order": form})
    assert s == 200 and shown["leave_out"]["line"] == "leaves out of the table: 2 of the 7 rows stored now (status “sold” 2)"
    s, asked = post(page, "/api/order/save", {"order": form})
    assert s == 200 and "leave_out" in asked["diff"]
    s, _ = post(page, "/api/order/save", {"order": form, "confirm": True, "expect": asked["before"]})
    assert s == 200
    for path in ("/api/order?id=used-vans", "/api/order/results?id=used-vans"):
        s, got = get(page, path)
        by = got["table"]["left_out_by_words"]
        assert s == 200 and got["table"]["total"] == 5 and names(by["rows"]) == ["Birch 300", "Dogwood 500"] and by["total"] == 2
        assert by["line"].startswith("2 rows left out by the order's words: status “sold” 2")
    assert get(page, "/api/order?id=used-vans")[1]["order"]["leave_out"] == {"status": ["sold"]}
    s, bad = post(page, "/api/order/preview", {"order": {**form, "leave_out": {"status": ["s"]}}})
    assert s == 422 and "at least two letters" in bad["error"]


def test_a_left_out_row_goes_to_the_page_cleaned_as_every_row_is(home, page):  # noqa: F811
    conn = connect(home)
    put(conn, "used-vans", {"name": "Birch \u202e300", "status": "sold"})
    conn.close()
    save(home, van({"status": ["sold"]}))
    row = get(page, "/api/order/results?id=used-vans")[1]["table"]["left_out_by_words"]["rows"][0]
    assert "\u202e" not in row["fields"]["name"]


# -- from an invented page to the table --------------------------------------------------------------------------------------
@needs_bwrap
def test_pages_read_once_give_a_table_without_the_rows_and_the_rows_again_when_the_words_go(machine):  # noqa: F811
    run_to_rows(machine, LOOMS, LOOM_ROWS)
    col = list(LOOMS["fields"]).index("condition")
    new = {r[0] for r in LOOM_ROWS if r[col] == "NewCondition"}
    assert new and len(new) < len(LOOM_ROWS)
    path = f"/api/order/results?id={LOOMS['id']}"

    def change(body: dict) -> dict:
        shown = machine.post("/api/order/save", {"order": body})
        machine.post("/api/order/save", {"order": body, "confirm": True, "expect": shown["before"]})
        return machine.get(path)["table"]
    table = change({**LOOMS, "leave_out": {"condition": ["newcondition"]}})
    assert set(names(table["rows"])) == {r[0] for r in LOOM_ROWS} - new and set(names(table["left_out_by_words"]["rows"])) == new
    assert set(names(change(LOOMS)["rows"])) == {r[0] for r in LOOM_ROWS}


def test_try_on_a_page_says_that_a_record_would_be_left_out(home, policy):
    o = orders.parse(ORDER)
    named = orders.edited(o, ["leave_out.name=tide"])
    rig = Rig(home, policy, body=_dataset(name="Tide tables"))
    assert "record 1 would be left out of the order's table: name “tide”" in rig.go(o=named).notes


def test_the_command_says_when_an_order_has_no_words(lot, home, capsys):
    save(home, van())
    assert main(["order", "results", "used-vans", "--left-out"]) == 2
    assert "has no leave_out words" in capsys.readouterr().err


# -- a "no" in more places, and what looks like one --------------------------------------------------------------------------
@pytest.mark.parametrize("word, cell", [
    ("reserved", "no longer reserved"), ("reserviert", "nicht mehr reserviert"), ("riservato", "non più riservato"),
    ("sold", "not sold or reserved"), ("reserved", "not sold or reserved"), ("reserved", "Not sold/reserved"), ("reserved", "not yet sold / reserved"),
    ("sold", "neither sold nor reserved"), ("reserved", "neither sold nor reserved"), ("sold", "not on hold or sold"),
    ("reserviert", "nicht verkauft oder reserviert"), ("reservierung", "keine Reservierung"), ("anzahlung", "ohne Anzahlung"),
    ("prescription", "without prescription"), ("sold", "Sold: No"), ("sold", "Sold? no"), ("reserved", "Reserved: no, call us"),
    ("sold", "Sold : no\nPrice: 5"),
    ("verkauft", "Verkauft: nein"), ("sold out", "Sold out: no - 3 left"), ("продано", "Продано: нет"),
    ("myyty", "ei myyty"), ("vandut", "nu vândut"), ("bán", "chưa bán"), ("bán", "không bán"),
])
def test_a_row_that_says_no_in_another_way_stays(word, cell):
    assert not hit(word, cell)


@pytest.mark.parametrize("word, cell", [
    ("sold", "No. 5 sold"), ("sold", "No 5 sold"), ("sold", "No. 5 or 6 sold"), ("sold", "no 5 or sold"), ("sold", "Lot no. 7/sold"),
    ("sold", "no reserve, sold"),
    ("sold", "Sold: no reserve"), ("sold", "Sold: No. 5"), ("sold", "Sold: Nº 5"), ("sold", "Sold: no-reserve auction"), ("sold", "Sold: yes"),
    ("sold", "Sold. No returns"), ("sold", "sold, no longer available"), ("sold", "not new. Sold"), ("sold", "not new, sold"), ("sold", "reserved or sold"),
    ("sold", "not reserved: sold"), ("sold", "Not in the red box by the old gate or sold"), ("reserved", "sold/reserved"), ("sold", "longer sold"),
])
def test_a_no_that_speaks_of_something_else_changes_nothing(word, cell):
    assert hit(word, cell)


@pytest.mark.parametrize("word, stays, goes", [
    # without, no
    ("caution", "sans caution", "sans frais, caution 200"), ("cauzione", "senza cauzione", "senza spese, cauzione 200"),
    ("fianza", "sin fianza", "sin muebles, fianza 200"), ("vendido", "sem vendido", "sem taxas, vendido"), ("borg", "geen borg", "geen huisdieren, borg 200"),
    ("borg", "zonder borg", "zonder meubels, borg 200"), ("depositum", "uten depositum", "uten møbler, depositum 200"),
    ("depositum", "uden depositum", "uden møbler, depositum 200"), ("deposition", "utan deposition", "utan möbler, deposition 200"),
    ("reservation", "ingen reservation", "ingen rabatt, reservation krävs"), ("залог", "без залог", "без мебели, залог 200"),
    ("depozit", "bez depozit", "bez mebli, depozit 200"), ("garantie", "fără garantie", "fără mobilă, garantie 200"),
    ("εγγύηση", "χωρίς εγγύηση", "χωρίς έπιπλα, εγγύηση 200"), ("caution", "aucune caution", "aucune visite, caution 200"),
    ("prenotazione", "nessuna prenotazione", "nessuna spesa, prenotazione fatta"), ("reserva", "ninguna reserva", "ninguna visita, reserva hecha"),
    ("reserva", "nenhuma reserva", "nenhuma visita, reserva feita"), ("deposit", "without any deposit", "any deposit"),
    # no longer
    ("gereserveerd", "niet meer gereserveerd", "meer gereserveerd"), ("reserverad", "ej längre reserverad", "längre reserverad"),
    ("reservert", "ikke lenger reservert", "lenger reservert"), ("reserveret", "ikke længere reserveret", "længere reserveret"),
    ("réservé", "n'est plus réservé", "le plus réservé"), ("vendus", "ils ne sont plus vendus", "les plus vendus"),
    ("reservado", "ya no está reservado", "ya está reservado"), ("rezervisano", "nije više rezervisano", "više rezervisano"),
    # a verb or an adverb between
    ("reservado", "não está reservado", "está reservado"), ("venduto", "non è venduto", "è venduto"), ("vendido", "no ha sido vendido", "ha sido vendido"),
    ("vendido", "não foi vendido", "foi vendido"), ("vandut", "nu este vândut", "este vândut"), ("myyty", "ei vielä myyty", "vielä myyty"),
    ("myyty", "ei ole myyty", "on myyty"), ("sprzedany", "nie jest sprzedany", "jest sprzedany"), ("продан", "не был продан", "был продан"),
    ("venduto", "non è stato venduto", "disponibile e venduto"),
    # neither ... nor
    ("verkauft", "weder verkauft noch reserviert", "verkauft, weder neu noch schön"), ("reserviert", "weder verkauft noch reserviert", "noch reserviert"),
    ("vendu", "ni vendu ni réservé", "vendu, ni repris ni échangé"), ("réservé", "ni vendu ni réservé", "vendu, réservé"),
    ("såld", "varken såld eller reserverad", "såld eller reserverad"), ("reserverad", "varken såld eller reserverad", "såld eller reserverad"),
    ("solgt", "hverken solgt eller reserveret", "solgt eller reserveret"), ("solgt", "verken solgt eller reservert", "solgt eller reservert"),
    ("продан", "ни продан, ни забронирован", "продан, ни разу не бит"),
])
def test_without_no_longer_and_neither_in_the_other_languages(word, stays, goes):
    assert not hit(word, stays) and hit(word, goes)


def test_plus_and_hash_straight_after_a_letter_belong_to_the_word():
    assert not hit("C++ developer", "C developer") and not hit("C developer", "C++ developer") and not hit("C# developer", "C++ developer")
    assert hit("C++ developer", "Senior C++ Developer") and hit("c++", "C++17, Qt") and hit("C#", "C#/.NET")
    assert hit("sold", "+++SOLD+++") and hit("sold", "SOLD+++") and hit("sold", "#sold#") and hit("blue", "blue+white") and hit("sold", "SOLD#12")


def test_a_word_no_value_of_an_enum_has_is_refused():
    with pytest.raises(orders.OrderError, match="leave_out.kind: no value of kind has 'zebra', so it would never leave out a row .values: offer, wanted ad."):
        van({"kind": ["zebra"]})
    assert van({"kind": ["wanted"]}).leave_out == {"kind": ["wanted"]}


def test_the_quick_look_before_the_rule_never_hides_a_word():
    """``found`` looks at a cell's letters first and reads its words only when they could be there: the answer is the rule's."""
    cells = ["Réservé", "isn't sold", "isn’t it sold", "SATILDI", "مُباع", "مـباع", "판매완료 (어제)", "यह बिक गया है", "ＳＯＬＤ",
             "so\u00adld", "ǾRE", "ﬁnal sale",
             "Straße", "STRASSE", "Πωλήθηκε", "ещё", "【売約済み】", "می\u200cشود", "İstanbul", "C++", "sold"]
    words = ["reserve", "sold", "isn't", "satıldı", "مباع", "판매완료", "बिक गया", "ore", "final", "strasse", "πωληθηκε", "еще", "売約済み",
             "می شود", "istanbul", "c++"]
    rule = {(w, c) for w in words for c in cells if orderwords.stands_in(w, c)}
    quick = {(w["word"], c) for c in cells for w in orderwords.found({"f": words}, {"f": c})}
    assert quick == rule and len(rule) >= 16


# -- what other places say -------------------------------------------------------------------------------------------------
def test_the_fill_box_counts_the_rows_the_words_left_out_too(lot, home, capsys):
    save(home, van({"status": ["for sale", "sold", "reserved", "unsold", "open"]},
              how={"structured": {"types": ["Vehicle"], "map": {"status": "offers.availability"}}}))
    assert main(["order", "results", "used-vans"]) == 0
    said = capsys.readouterr().out
    assert "status  6 of 7  nothing at offers.availability on the page" in said and "check the path" not in said
    assert "counted over all 7 stored rows, also the 6 the order's words left out" in said


def test_the_page_s_fill_box_counts_them_too(lot, home, page):  # noqa: F811 — the fixture
    save(home, van({"status": ["for sale", "sold", "reserved", "unsold", "open"]}))
    fill = get(page, "/api/order?id=used-vans")[1]["fill"]
    assert fill["of"] == 7 and fill["left_out_rows"] == 6 and next(f for f in fill["fields"] if f["name"] == "status")["filled"] == 6


def test_a_sheet_drawn_before_the_words_is_not_called_the_whole_table(lot, home, tmp_path, capsys):
    save(home, van())
    out = tmp_path / "s.csv"
    main(["order", "sheet", "used-vans", "--rows", "5", "--out", str(out)])
    head, *body = list(csv.reader(io.StringIO(out.read_text(encoding="utf-8-sig"))))
    for r in body:
        r[head.index("is this what you asked for? yes or no")] = "yes"
    buf = io.StringIO()
    csv.writer(buf).writerows([head, *body])
    out.write_text(buf.getvalue(), encoding="utf-8")
    save(home, van({"status": ["sold"]}))     # 7 rows, 2 go: the table has 5, as many as the sheet
    capsys.readouterr()
    assert main(["order", "score", "used-vans", str(out)]) == 0
    said = capsys.readouterr().out
    assert "5 of 5 rows answered; the order has 5 rows now" in said and "the table's own shares" not in said and "[" in said
    assert "2 rows left out by the order's words: status “sold” 2. A sheet drawn before the words were set may hold such rows" in said
    assert main(["order", "score", "used-vans", str(out), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["left_out_by_words"] == 2


def test_the_list_says_how_many_records_are_in_the_table_and_why(lot, home, page, capsys):  # noqa: F811 — the fixture
    save(home, van({"status": ["sold", "reserved"]}))
    row = next(r for r in get(page, "/api/orders")[1]["orders"] if r["id"] == "used-vans")
    assert row["in_table"] == 4 and row["left_out_by_words"] == 3
    capsys.readouterr()
    assert main(["order", "list"]) == 0
    # the first count is of the hand-off files of the last 14 days, the second of the rows in the database: two counts, each with its name
    assert "records 0 (0 today); 7 stored rows: 4 in the table, 3 left out by the order's words  pages" in capsys.readouterr().out
    save(home, van())
    assert main(["order", "list"]) == 0
    assert "in the table" not in capsys.readouterr().out


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed: the label was not run")
def test_the_page_names_the_stored_rows_as_the_command_does():
    js = (Path(web.__file__).parent / "static" / "orders.js").read_text(encoding="utf-8")
    [label] = [x for x in js.splitlines() if x.startswith("  const shownText =")]
    code = f"const n0 = String;\n{label}\nconsole.log(JSON.stringify([shownText({{ in_table: 4, left_out_by_words: 3 }}), shownText({{}})]));"
    out = subprocess.run([shutil.which("node"), "-e", code], capture_output=True, text=True, timeout=30, check=True)  # noqa: S603
    assert json.loads(out.stdout) == ["7 stored rows: 4 in the table, 3 left out by the order's words", None]
    assert js.count("shownText(r)") >= 2   # the Orders list and the order's page


# -- the page's own script -------------------------------------------------------------------------------------------------
@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed: the form was not run")
def test_the_form_keeps_the_words_of_an_order_and_adds_none(tmp_path):
    """``formFrom`` and ``toBody`` of static/orders.js, cut out and run: what the page sends for an order it opened."""
    js = (Path(web.__file__).parent / "static" / "orders.js").read_text(encoding="utf-8")
    model = js[js.index("  function formFrom(o)"):js.index("  const dirty =")]
    small = "\n".join(x for x in js.splitlines() if x.startswith(("  const split =", "  const lines =", "  const num =")))
    given = [van({"name": ["wanted"], "status": ["sold", "on hold"]}).to_data(), van().to_data()]
    script = tmp_path / "form.js"
    script.write_text(f"{small}\n{model}\nconst got = {json.dumps(given)}.map((o) => toBody(formFrom(o)));\ngot.push(toBody(formFrom(null)));\n"
                      "console.log(JSON.stringify(got));", encoding="utf-8")
    out = subprocess.run([shutil.which("node"), str(script)], capture_output=True, text=True, timeout=30, check=True)  # noqa: S603
    with_words, without, fresh = json.loads(out.stdout)
    assert with_words["leave_out"] == {"name": ["wanted"], "status": ["sold", "on hold"]}
    assert "leave_out" not in without and "leave_out" not in fresh


def test_both_pages_show_the_rows_that_were_left_out():
    static = Path(web.__file__).parent / "static"
    assert all("X.leftOutRows(" in (static / n).read_text(encoding="utf-8") for n in ("orders.js", "results.js"))
    assert "leftOutRows," in (static / "panels.js").read_text(encoding="utf-8").split("window.NinshuburPanels")[1]
