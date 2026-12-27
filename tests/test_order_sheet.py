# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur order sheet`` and ``order score`` (ninshubur/ordersheet.py): a sheet of an order's rows for the person who asked for them, and
what their answers say. Records are invented; the database is a temporary one."""
from __future__ import annotations

import csv
import io
import json

import pytest

from ninshubur import orders, ordersheet
from ninshubur.__main__ import main
from ninshubur.db import connect, connect_readonly
from ninshubur.schemas import unregister_order
from tests.conftest import SAMPLES
from tests.test_explorer_sandbox import needs_bwrap
from tests.test_order_any_topic import LOOM_ROWS, LOOMS, machine, run_to_rows  # noqa: F401 — the fixture
from tests.test_order_results import FORMULA, ORDER, put


@pytest.fixture
def shelf(home):
    conn = connect(home)
    order = orders.parse(ORDER)
    (home / "orders").mkdir(exist_ok=True)
    (home / "orders" / "shelf-data.yaml").write_text(ORDER)
    for i in range(30):
        site = "shelf.example" if i % 3 else "other.example"
        put(conn, "shelf-data", {"name": f"Set {i}", "page": f"https://{site}/d/{i}", **({"price": float(i)} if i % 2 else {})}, site=site)
    conn.close()
    return order


def cells(path) -> list[list[str]]:
    return list(csv.reader(io.StringIO(path.read_text(encoding="utf-8-sig"))))


def answer(path, answers: dict[int, tuple[str, str]], *, delimiter=",", bom=True, extra=False):
    """The sheet as a person's spreadsheet saves it: each row (from 1) with its answers, by the two empty columns."""
    head, *body = cells(path)
    fits, wrong = head.index(ordersheet.FITS), head.index(ordersheet.WRONG)
    for n, (a, b) in answers.items():
        body[n - 1][fits], body[n - 1][wrong] = a, b
    buf = io.StringIO()
    csv.writer(buf, delimiter=delimiter).writerows([[*r, *([""] if extra else [])] for r in [head, *body]])
    path.write_text(("\ufeff" if bom else "") + buf.getvalue(), encoding="utf-8", newline="")  # csv writes CR LF by itself


def test_the_sheet_has_the_page_to_look_at_the_fields_and_three_columns_to_fill(shelf, home, tmp_path, capsys):
    out = tmp_path / "s.csv"
    assert main(["order", "sheet", "shelf-data", "--rows", "10", "--out", str(out)]) == 0
    head, *body = cells(out)
    assert head == ["row", "look here", "name", "page", "publisher", "price", ordersheet.FITS, ordersheet.WRONG, ordersheet.NOTE]
    assert [r[0] for r in body] == [str(n) for n in range(1, 11)] and all(r[1] in ("https://shelf.example/p", "https://other.example/p") for r in body)
    assert all(r[-3:] == ["", "", ""] for r in body)
    said = capsys.readouterr().out
    assert "10 of 30 rows" in said and "Which open datasets does the shelf list?" in said and f"order score shelf-data {out}" in said
    # each site gives its share: 10 of 30 rows are from other.example
    assert sorted({r[1] for r in body}) and sum("other" in r[1] for r in body) in (3, 4)


def test_the_same_seed_draws_the_same_rows_and_another_seed_other_ones(shelf, home, tmp_path):
    a, b, c = (tmp_path / f"{x}.csv" for x in "abc")
    for path, seed in ((a, "1"), (b, "1"), (c, "2")):
        assert main(["order", "sheet", "shelf-data", "--rows", "10", "--seed", seed, "--out", str(path)]) == 0
    assert a.read_text() == b.read_text() != c.read_text()


def test_a_sheet_already_there_is_not_written_over(shelf, home, tmp_path, capsys):
    out = tmp_path / "s.csv"
    out.write_text("someone's answers")
    assert main(["order", "sheet", "shelf-data", "--out", str(out)]) == 2
    assert out.read_text() == "someone's answers" and "is there already" in capsys.readouterr().err


def test_a_field_read_on_another_page_names_that_page(shelf, home, tmp_path):
    conn = connect(home)
    with conn:
        conn.execute("DELETE FROM items")
        conn.execute("""INSERT INTO items(uid, source, kind, title, url, first_seen_at, last_seen_at, attrs, legal_basis, tainted, held)
                        VALUES ('x', 'explorer', 'discovery', 'Tides', '', 1, 1, ?, 'public_business_info', 0, 1)""",
                     (json.dumps({"order": "shelf-data", "site": "shelf.example", "page": "https://shelf.example/list", "stage": "trial",
                                  "fields": {"name": "Tides", "page": "https://shelf.example/t", "price": 2.0}, "read_on": {"price": "https://shelf.example/t"}}),))
        put(conn, "shelf-data", {"name": FORMULA, "page": "https://shelf.example/f"}, tainted=0)
        put(conn, "shelf-data", {"name": "Flagged", "page": "https://shelf.example/g"}, tainted=1)
    conn.close()
    out = tmp_path / "s.csv"
    assert main(["order", "sheet", "shelf-data", "--out", str(out)]) == 0
    rows = {r[2]: r for r in cells(out)[1:]}
    assert rows["Tides"][1] == "https://shelf.example/list | price: https://shelf.example/t"
    assert "Flagged" not in rows and "'" + FORMULA in rows        # through the export's formula guard, a flagged record left out as in the table


def test_the_answers_give_shares_with_their_intervals_and_each_fields_errors(shelf, home, tmp_path, capsys):
    out = tmp_path / "s.csv"
    main(["order", "sheet", "shelf-data", "--rows", "10", "--out", str(out)])
    priced = [n for n, r in enumerate(cells(out)[1:], 1) if r[5]]
    empty = [n for n, r in enumerate(cells(out)[1:], 1) if not r[5]]
    answer(out, {**{n: ("yes", "") for n in range(1, 11)}, priced[0]: ("Yes", "price"), empty[0]: ("y", "Price; publisher"), empty[1]: ("no", "")})
    capsys.readouterr()
    assert main(["order", "score", "shelf-data", str(out)]) == 0
    said = capsys.readouterr().out
    assert "10 of 10 rows answered" in said
    assert "what was asked for        9 of 10   90% [60–98]" in said
    assert "nothing wrong or missing  7 of 9    78% [45–94], of the rows that fit" in said
    assert f"price      wrong in 1 of {len(priced)}; empty in 1 of {len(empty) - 1} though the page gives it" in said
    assert "publisher  empty in 1 of 9 though the page gives it" in said and "name " not in said.split("columns with errors")[1].split("publisher")[0]


@pytest.mark.parametrize("save", [{}, {"delimiter": ";"}, {"delimiter": "\t", "bom": False}, {"extra": True}])
def test_a_sheet_saved_by_another_program_reads_the_same(shelf, home, tmp_path, capsys, save):
    out = tmp_path / "s.csv"
    main(["order", "sheet", "shelf-data", "--rows", "6", "--out", str(out)])
    answer(out, {1: ("yes", ""), 2: ("no", ""), 3: ("1", "name")}, **save)
    capsys.readouterr()
    assert main(["order", "score", "shelf-data", str(out)]) == 0
    said = capsys.readouterr().out
    assert "3 of 6 rows answered" in said and "2 of 3" in said


def test_an_answer_that_cannot_be_read_is_named_with_its_row_and_nothing_is_counted(shelf, home, tmp_path, capsys):
    out = tmp_path / "s.csv"
    main(["order", "sheet", "shelf-data", "--rows", "5", "--out", str(out)])
    answer(out, {1: ("maybe", ""), 2: ("yes", "colour"), 3: ("", "price"), 4: ("yes", "")})
    capsys.readouterr()
    assert main(["order", "score", "shelf-data", str(out)]) == 2
    got = capsys.readouterr()
    assert got.out == ""
    assert "row 1: 'maybe' is not yes or no" in got.err and "row 2: 'colour' is not a column of the sheet (name, page, publisher, price)" in got.err
    assert "row 3: names a wrong column but does not say yes or no" in got.err


@pytest.mark.parametrize("nothing", ["-", "none", "None.", "n/a", "ok", "no"])
def test_a_word_for_nothing_wrong_counts_as_nothing_wrong(shelf, home, tmp_path, capsys, nothing):
    out = tmp_path / "s.csv"
    main(["order", "sheet", "shelf-data", "--rows", "5", "--out", str(out)])
    answer(out, {1: ("yes", nothing)})
    capsys.readouterr()
    assert main(["order", "score", "shelf-data", str(out)]) == 0
    assert "nothing wrong or missing  1 of 1" in capsys.readouterr().out


def test_a_file_that_is_not_this_orders_sheet_is_refused(shelf, home, tmp_path, capsys):
    out = tmp_path / "s.csv"
    out.write_text("a,b\n1,2\n")
    assert main(["order", "score", "shelf-data", str(out)]) == 2
    assert "is not a sheet of order shelf-data" in capsys.readouterr().err
    assert main(["order", "score", "shelf-data", str(tmp_path / "none.csv")]) == 2
    main(["order", "sheet", "shelf-data", "--rows", "5", "--out", str(tmp_path / "t.csv")])
    capsys.readouterr()
    assert main(["order", "score", "shelf-data", str(tmp_path / "t.csv")]) == 0
    assert "no row is answered yet" in capsys.readouterr().out


def test_when_every_row_was_answered_the_shares_are_the_tables_own(shelf, home, tmp_path, capsys):
    out = tmp_path / "s.csv"
    main(["order", "sheet", "shelf-data", "--rows", "500", "--out", str(out)])
    assert len(cells(out)) == 31
    answer(out, {n: ("yes", "") for n in range(1, 31)})
    capsys.readouterr()
    main(["order", "score", "shelf-data", str(out)])
    said = capsys.readouterr().out
    assert "30 of 30 rows answered; the order has 30 rows now" in said
    assert "30 of 30  100%\n" in said and "[" not in said and "the table's own shares" in said


def test_without_out_the_sheet_goes_beside_the_other_files_for_people(shelf, home):
    assert main(["order", "sheet", "shelf-data"]) == 0
    assert len(cells(home / "feeds" / "order-sheet-shelf-data-seed1.csv")) == 1 + ordersheet.ROWS


def test_an_order_without_rows_has_no_sheet(home, capsys):
    (home / "orders").mkdir(exist_ok=True)
    (home / "orders" / "shelf-data.yaml").write_text(ORDER)
    assert main(["order", "sheet", "shelf-data"]) == 1
    assert "no row yet" in capsys.readouterr().err


@needs_bwrap
def test_a_sheet_of_a_run_order_leads_to_the_pages_its_values_came_from(machine, request, tmp_path, capsys):  # noqa: F811 — the fixture
    request.addfinalizer(lambda: unregister_order(LOOMS["id"]))
    run_to_rows(machine, LOOMS, LOOM_ROWS)
    out = tmp_path / "looms.csv"
    assert main(["order", "sheet", LOOMS["id"], "--rows", "20", "--out", str(out)]) == 0
    head, *body = cells(out)
    look = {r[head.index("name")]: r[1] for r in body}
    assert look["Pike rigid heddle 24\""] == "https://looms.carrow.example/small" and look["Dobby loom, oak"] == "https://yard.tolland.example/"
    conn = connect_readonly(machine.home)
    try:
        assert len(body) == len(ordersheet.rows_of(conn, orders.load(machine.home, LOOMS["id"]), 0.0)) == 20
    finally:
        conn.close()


@pytest.mark.parametrize("name", ["note", "row", "look"])
def test_a_field_named_like_a_column_of_the_sheet_keeps_the_persons_answers_apart(home, tmp_path, capsys, name):
    """An order may have a field called ``note``: the page's text under it is not the person's comment, which is in the sheet's last column."""
    text = ORDER.replace("publisher: {type: str}", f"{name}: {{type: str}}").replace("publisher: publisher.name", f"{name}: keywords")
    (home / "orders").mkdir(exist_ok=True)
    (home / "orders" / "shelf-data.yaml").write_text(text)
    conn = connect(home)
    for i in range(3):
        put(conn, "shelf-data", {"name": f"Set {i}", name: f"page text {i}"})
    conn.close()
    out = tmp_path / "s.csv"
    main(["order", "sheet", "shelf-data", "--out", str(out)])
    head, *body = cells(out)
    fits, wrong = head.index(ordersheet.FITS), head.index(ordersheet.WRONG)
    body[0][fits], body[0][wrong], body[0][-1] = "yes", name, "the person's words"
    body[1][fits] = "yes"
    buf = io.StringIO()
    csv.writer(buf).writerows([head, *body])
    out.write_text(buf.getvalue(), encoding="utf-8-sig", newline="")
    capsys.readouterr()
    assert main(["order", "score", "shelf-data", str(out), "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["notes"] == [[1, "the person's words"]]
    assert got["columns"][name] == {"filled": 2, "empty": 0, "wrong": 1, "missing": 0}


def score(out, rows, capsys) -> tuple[int, str]:
    """What ``order score`` says of ``rows`` (the header first) saved as ``out``."""
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    out.write_text(buf.getvalue(), encoding="utf-8-sig", newline="")
    capsys.readouterr()
    code = main(["order", "score", "shelf-data", str(out)])
    got = capsys.readouterr()
    assert not (code and got.out)
    return code, got.out + got.err


def drawn(out, answers, *more) -> tuple[list[str], list[list[str]]]:
    """A sheet drawn as ``out`` (``more``: the command's options) and answered."""
    out.unlink(missing_ok=True)
    main(["order", "sheet", "shelf-data", "--out", str(out), *more])
    answer(out, answers)
    head, *body = cells(out)
    return head, body


def test_a_row_pasted_again_with_the_same_answer_counts_once(shelf, home, tmp_path, capsys):
    head, body = drawn(tmp_path / "s.csv", {1: ("yes", ""), 2: ("no", ""), 3: ("no", ""), 4: ("no", "")}, "--rows", "4")
    again = ["1.0", *body[0][1:]]
    again[head.index(ordersheet.FITS)], again[head.index(ordersheet.WRONG)] = "Y", "none"     # the same answer in other words
    code, said = score(tmp_path / "s.csv", [head, *body, body[0], again], capsys)
    assert code == 0 and "4 of 4 rows answered" in said and "1 of 4 " in said
    assert "2 lines repeat a row and its answer, so they were not counted again" in said


def test_two_halves_of_one_sheet_joined_are_scored_as_one(shelf, home, tmp_path, capsys):
    head, mine = drawn(tmp_path / "s.csv", {1: ("yes", ""), 2: ("no", "")}, "--rows", "4")
    _, yours = drawn(tmp_path / "s.csv", {3: ("yes", "price"), 4: ("no", "")}, "--rows", "4")
    mine[2][-1] = "my note on a row I left open"
    for joined in ([*mine, *yours], [*yours, *mine]):
        code, said = score(tmp_path / "s.csv", [head, *joined], capsys)
        assert code == 0 and "4 of 4 rows answered" in said and "2 of 4 " in said and "1 of 2 " in said
        assert "not counted again" not in said and "note, row 3: my note on a row I left open" in said


def test_two_answers_to_one_row_that_differ_are_refused_with_both(shelf, home, tmp_path, capsys):
    head, mine = drawn(tmp_path / "s.csv", {1: ("yes", ""), 2: ("no", ""), 3: ("yes", "")}, "--rows", "3")
    _, yours = drawn(tmp_path / "s.csv", {1: ("no", ""), 2: ("no", ""), 3: ("yes", "price, name")}, "--rows", "3")
    code, said = score(tmp_path / "s.csv", [head, *mine, *yours], capsys)
    assert code == 2 and "row 1: has two answers, “yes” and “no”" in said and "row 3: has two answers, “yes” and “yes, wrong: name, price”" in said
    assert "row 2" not in said and "keep one" not in said and "delete" not in said and "remove" not in said


def test_two_draws_joined_in_one_file_are_refused_also_when_their_answers_agree(shelf, home, tmp_path, capsys):
    head, one = drawn(tmp_path / "s.csv", {1: ("yes", ""), 2: ("yes", "")}, "--rows", "2")
    _, two = drawn(tmp_path / "s.csv", {1: ("yes", "")}, "--rows", "2", "--seed", "2")
    code, said = score(tmp_path / "s.csv", [head, *one, *two], capsys)
    assert code == 2 and "row 1: is there with different pages or values" in said and "score each draw's file by itself" in said
    assert "row 2: is there with different pages or values" in said     # an open line of another draw is no copy either


@pytest.mark.parametrize("lost", ["publisher", "row"])
@pytest.mark.parametrize("wrong", ["no", ""])
def test_a_line_from_a_copy_that_lost_a_column_is_refused_instead_of_read_shifted(shelf, home, tmp_path, capsys, lost, wrong):
    head, body = drawn(tmp_path / "s.csv", {n: ("yes", wrong) for n in range(1, 5)}, "--rows", "4")
    at = head.index(lost)
    code, said = score(tmp_path / "s.csv", [head, *body[:2], *([*r[:at], *r[at + 1:]] for r in body[2:])], capsys)
    where = "row 3" if lost == "publisher" else "row 3 of the file"
    assert code == 2 and f"{where}: has fewer cells than the header" in said and "copies with different columns" in said and "row 1" not in said


def test_an_open_line_that_lost_a_column_does_not_become_a_no(shelf, home, tmp_path, capsys):
    head, body = drawn(tmp_path / "s.csv", {}, "--rows", "9")
    row = next(r for r in body if r[head.index("price")])
    row[head.index(ordersheet.WRONG)] = "no"
    del row[head.index("publisher")]
    code, said = score(tmp_path / "s.csv", [head, *body], capsys)
    assert code == 2 and f"row {row[0]}: has fewer cells than the header" in said


@pytest.mark.parametrize("replaced", [0, 30])
def test_a_line_whose_empty_last_cells_a_spreadsheet_cut_is_read(shelf, home, tmp_path, capsys, replaced):
    head, body = drawn(tmp_path / "s.csv", {1: ("yes", ""), 2: ("no", ""), 3: ("yes", "price")}, "--rows", "5")
    for r in body:
        while not r[-1]:
            r.pop()
    replace_rows(home, replaced)      # also when the table has changed since the sheet was drawn
    code, said = score(tmp_path / "s.csv", [head, *body], capsys)
    assert code == 0 and "3 of 5 rows answered" in said and "2 of 3 " in said and "1 of 2 " in said


@pytest.mark.parametrize("mark", ["", "\ufeff"])
def test_copies_joined_file_after_file_are_read_past_the_second_header(shelf, home, tmp_path, capsys, mark):
    head, mine = drawn(tmp_path / "s.csv", {1: ("yes", ""), 2: ("no", "")}, "--rows", "4")
    _, yours = drawn(tmp_path / "s.csv", {3: ("yes", ""), 4: ("no", "")}, "--rows", "4")
    code, said = score(tmp_path / "s.csv", [head, *mine, [mark + head[0], *head[1:], ""], *yours], capsys)
    assert code == 0 and "4 of 4 rows answered" in said and "2 of 4 " in said
    code, said = score(tmp_path / "s.csv", [head, *mine, [mark + yours[0][0], *yours[0][1:]], *yours[1:]], capsys)     # its header taken out
    assert code == 0 and "4 of 4 rows answered" in said
    for other in ([mark + head[0], *head[1:3], *head[4:]], [mark + ";".join(head)]):      # another column set, another separator
        code, said = score(tmp_path / "s.csv", [head, *mine, other, *yours], capsys)
        assert code == 2 and "line 5 of the file is a second header with other columns" in said and "is not yes or no" not in said


def test_a_table_that_grew_since_the_draw_is_not_spoken_for(shelf, home, tmp_path, capsys):
    head, body = drawn(tmp_path / "s.csv", {n: ("yes", "") for n in range(1, 31)}, "--rows", "30")
    conn = connect(home)
    for i in range(300):
        put(conn, "shelf-data", {"name": f"Bad {i}", "page": f"https://shelf.example/b/{i}"})
    conn.close()
    code, said = score(tmp_path / "s.csv", [head, *body], capsys)
    assert code == 0 and "the order has 330 rows now" in said
    assert "if you had checked every row the sheet was drawn from" in said and "left open" not in said and "all the order's rows" not in said


def test_a_column_the_order_gained_is_named_as_not_judged(shelf, home, tmp_path, capsys):
    head, body = drawn(tmp_path / "s.csv", {n: ("yes", "") for n in range(1, 31)}, "--rows", "30")
    text = ORDER.replace("  price:", "  pieces: {type: int}\n  price:")
    assert text != ORDER
    (home / "orders" / "shelf-data.yaml").write_text(text)
    code, said = score(tmp_path / "s.csv", [head, *body], capsys)
    assert code == 0 and "the table's own shares" not in said and "not on the sheet, so nobody judged it: pieces" in said
    assert main(["order", "score", "shelf-data", str(tmp_path / "s.csv"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["not_judged"] == ["pieces"]


def test_a_note_and_an_error_have_the_sheets_own_row_number(shelf, home, tmp_path, capsys):
    head, body = drawn(tmp_path / "s.csv", {1: ("yes", "")}, "--rows", "5")
    body[0][-1], body[0][0] = "look at this one", "1.0"
    code, said = score(tmp_path / "s.csv", [head, *reversed(body)], capsys)
    assert code == 0 and "note, row 1: look at this one" in said
    body[0][head.index(ordersheet.FITS)] = "maybe"
    code, said = score(tmp_path / "s.csv", [head, *reversed(body)], capsys)
    assert code == 2 and "row 1: 'maybe'" in said


def test_a_sheet_whose_row_numbers_were_written_over_is_still_read(shelf, home, tmp_path, capsys):
    head, body = drawn(tmp_path / "s.csv", {1: ("yes", ""), 2: ("no", "")}, "--rows", "3")
    code, said = score(tmp_path / "s.csv", [head, *(["done", *r[1:]] for r in body)], capsys)
    assert code == 0 and "2 of 3 rows answered" in said


def test_a_value_typed_into_an_empty_cell_still_counts_as_missing(shelf, home, tmp_path, capsys):
    head, body = drawn(tmp_path / "s.csv", {n: ("yes", "") for n in range(1, 31)}, "--rows", "30")
    price, wrong = head.index("price"), head.index(ordersheet.WRONG)
    row = next(r for r in body if not r[price])
    before = list(row)
    row[price], row[wrong] = "12", "price"
    code, said = score(tmp_path / "s.csv", [head, *body], capsys)
    assert code == 0 and "price  empty in 1 of 15 though the page gives it" in said and "the table's own shares" in said
    before[head.index(ordersheet.FITS)] = ""      # and it is still the same row as in another copy
    code, said = score(tmp_path / "s.csv", [head, *body, before], capsys)
    assert code == 0 and "30 of 30 rows answered" in said


def test_a_sheet_drawn_and_filled_before_these_checks_reads_as_it_did(shelf, home, capsys):
    """``order-sheet-shelf-data.csv`` was written by the code before them (2658aa6), from the rows of ``shelf``."""
    assert main(["order", "score", "shelf-data", str(SAMPLES / "filled_sheets" / "order-sheet-shelf-data.csv")]) == 0
    said = capsys.readouterr().out
    assert "9 of 10 rows answered; the order has 30 rows now" in said and "8 of 9 " in said and "7 of 8 " in said
    assert "price  wrong in 1 of" in said and "note, row 10: seen twice" in said and "not in the table now" not in said


def replace_rows(home, n: int, was: str = "Set", now: str = "Tray") -> None:
    conn = connect(home)
    with conn:
        for i, attrs in conn.execute("SELECT id, attrs FROM items ORDER BY id LIMIT ?", (n,)).fetchall():
            conn.execute("UPDATE items SET attrs=? WHERE id=?", (attrs.replace(was, now), i))
    conn.close()


@pytest.mark.parametrize("replaced", [30, 1])
def test_a_sheet_of_rows_the_table_no_longer_has_does_not_speak_for_the_table(shelf, home, tmp_path, capsys, replaced):
    out = tmp_path / "s.csv"
    main(["order", "sheet", "shelf-data", "--rows", "30", "--out", str(out)])
    answer(out, {n: ("yes", "") for n in range(1, 31)})
    replace_rows(home, replaced)
    capsys.readouterr()
    assert main(["order", "score", "shelf-data", str(out)]) == 0
    said = capsys.readouterr().out
    assert "30 of 30  100% [" in said and "the table's own shares" not in said and "all the order's rows" not in said
    assert f"{replaced} of the sheet's 30 rows" in said and "not in the table now" in said


def test_a_spreadsheets_way_of_writing_a_number_does_not_make_a_row_another_one(shelf, home, tmp_path, capsys):
    out = tmp_path / "s.csv"
    main(["order", "sheet", "shelf-data", "--rows", "30", "--out", str(out)])
    head, *body = cells(out)
    for r in body:
        r[head.index(ordersheet.FITS)] = "yes"
        r[5] = f"{float(r[5]):.2f}" if r[5] else ""
    buf = io.StringIO()
    csv.writer(buf).writerows([head, *reversed(body)])
    out.write_text(buf.getvalue(), encoding="utf-8-sig", newline="")
    capsys.readouterr()
    assert main(["order", "score", "shelf-data", str(out)]) == 0
    assert "the table's own shares" in capsys.readouterr().out


def test_a_note_is_named_by_its_row_of_the_sheet_after_the_sheet_was_sorted(shelf, home, tmp_path, capsys):
    out = tmp_path / "s.csv"
    assert main(["order", "sheet", "shelf-data", "--rows", "3", "--out", str(out)]) == 0
    head, *body = cells(out)
    for r in body:
        r[-3], r[-1] = "yes", f"written in row {r[0]}"
    body = [body[2], body[0], body[1], ["", *body[0][1:-1], "its number was deleted"]]
    buf = io.StringIO()
    csv.writer(buf).writerows([head, *body])
    out.write_text(buf.getvalue(), encoding="utf-8")
    capsys.readouterr()
    assert main(["order", "score", "shelf-data", str(out)]) == 0
    notes = [x.strip() for x in capsys.readouterr().out.splitlines() if "note, row" in x]
    assert notes == [*(f"note, row {n}: written in row {n}" for n in (3, 1, 2)), "note, row 4 of the file: its number was deleted"]
