# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A sheet of an order's rows for the person who asked for them, and what their answers say.

Whether a row is what somebody wanted, and whether its values are right, only that person and the page can tell. ``order sheet`` draws
rows of an order into a CSV any spreadsheet opens: the page each row was read on (and the page of a field that came from another one),
the fields, and three empty columns. ``order score`` reads the filled sheet: how many rows are what was asked for, how many of those have
nothing wrong or missing, each with its 95% interval (``stats.wilson``), and which columns the errors are in, a wrong value apart from an
empty cell the page has a value for.

The draw is by the seed alone (a hash, as in ``labelsheet``), each site giving its share, so nobody picks the good rows. An answer that
can't be read is named with its row and nothing is counted: no answer is guessed. The sheet leaves out what the table leaves out (records
a detector flagged, rows with a word of the order's ``leave_out`` or failing its ``keep``, whose number is printed) and goes through the exports' formula guard.
Neither command fetches anything or writes to the database."""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

FITS = "is this what you asked for? yes or no"
WRONG = "columns with a wrong or missing value"
NOTE = "note"
FIRST = ("row", "look here")
YES, NO = frozenset({"yes", "y", "true", "1"}), frozenset({"no", "n", "false", "0"})
NOTHING = frozenset({"-", "—", "none", "nothing", "n/a", "ok", "no"})   # what people write in the column of errors when there is none
MAX_FILE = 5_000_000
ROWS = 20


class SheetError(ValueError):
    pass


# -- the sheet -----------------------------------------------------------------------------------------------------------
def rows_of(conn: sqlite3.Connection, order, now: float) -> list[dict]:
    """The order's rows as its table has them (``results.order_table``), each with ``look``: the page it was read on, then each field that
    was read on another page with that page."""
    from .results import order_table
    pages = {}
    for i, attrs in conn.execute("SELECT id, attrs FROM items WHERE source='explorer' AND kind='discovery' AND json_extract(attrs, '$.order')=?", (order.id,)):
        pages[i] = json.loads(attrs or "{}")
    out = []
    for r in order_table(conn, order, now)["rows"]:
        a = pages.get(r["id"], {})
        other = r.get("read_on", {})
        out.append({**r, "look": " | ".join([str(a.get("page") or ""), *(f"{n}: {p}" for n, p in other.items() if n in order.fields)])})
    return out


def draw(rows: list[dict], n: int, seed: int) -> list[dict]:
    """``n`` rows (all when there are no more), each site giving its share, in an order that says nothing."""
    from .labelsheet import _rank, allocate
    by_site: dict[str, list[dict]] = {}
    for r in sorted(rows, key=lambda r: _rank(seed, "order row", str(r["id"]))):
        by_site.setdefault(r["source"], []).append(r)
    share = allocate({s: len(x) for s, x in by_site.items()}, min(n, len(rows)))
    picked = [r for s, x in by_site.items() for r in x[:share.get(s, 0)]]
    return sorted(picked, key=lambda r: _rank(seed, "order row", str(r["id"])))


def render(order, rows: list[dict]) -> str:
    from . import money
    from .export import render_csv_table
    from .orderkeep import UNCLEAR
    names = list(order.fields)
    mark = [UNCLEAR] if order.keep else []    # why a condition could not judge the row; last, so the answers stand where they stood

    def cell(v):   # an amount with its currency, as a person writes it
        return money.text(v) if isinstance(v, dict) else v
    return render_csv_table([*FIRST, *names, FITS, WRONG, NOTE, *mark],
                            [[n, r["look"], *(cell(r["fields"].get(f)) for f in names), None, None, None, *(r[k] for k in mark)]
                             for n, r in enumerate(rows, 1)])


# -- the answers ---------------------------------------------------------------------------------------------------------
@dataclass
class Score:
    rows: int = 0                   # on the sheet
    in_table: int = 0               # of those, the rows the order's table has now, with the same page and values
    answered: int = 0
    fit: int = 0
    clean: int = 0                  # rows that fit, with no column named
    columns: dict[str, dict[str, int]] = field(default_factory=dict)    # of the rows that fit: filled, empty, wrong, missing
    notes: list[tuple[int | str, str]] = field(default_factory=list)    # by the sheet's own row number, as the errors are named
    repeats: int = 0                # lines left out because they give a row's answer again
    not_judged: list[str] = field(default_factory=list)     # the order's fields that are not on the sheet


def _cells(path: Path, order_id: str) -> list[list[str]]:
    try:
        raw = path.read_bytes()[:MAX_FILE + 1]
    except OSError as e:
        raise SheetError(f"cannot read {path}: {e.strerror or e}") from None
    if len(raw) > MAX_FILE:
        raise SheetError(f"{path} is over {MAX_FILE:,} bytes")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise SheetError(f"{path} is not UTF-8 text: save the sheet as CSV UTF-8") from None
    for mark in (",", ";", "\t"):    # a spreadsheet saves with the separator of its country
        try:
            rows = [r for r in csv.reader(io.StringIO(text, newline=""), delimiter=mark) if any(c.strip() for c in r)]
        except csv.Error:
            continue
        if rows and FITS in rows[0] and WRONG in rows[0]:
            return rows
    raise SheetError(f"{path} is not a sheet of order {order_id}: it has no column “{FITS}” and “{WRONG}”")


def _header(r: list[str]) -> list[str]:
    """A header line's names, without the quotes a byte order mark leaves in front and the empty columns a spreadsheet adds."""
    names = [c.strip().strip('"') for c in r]
    while names and not names[-1]:
        names.pop()
    return names


def _plain(cell: str) -> str:
    """A cell without what a spreadsheet changes when it saves: spaces, line ends, and how a number is written (12.0 or 12)."""
    from .labelsheet import _unguard
    text = " ".join(_unguard(cell).split())
    try:
        return repr(float(text))
    except ValueError:
        return text


@dataclass(frozen=True)
class _Line:
    at: str                         # the row's number on the sheet
    said: bool | None               # None: no answer
    named: tuple[str, ...]          # the columns it calls wrong or missing, in the sheet's order
    cells: tuple[str, ...]          # the page and the values as drawn, each ``_plain``

    def __str__(self) -> str:
        return f"“{'yes' if self.said else 'no'}{', wrong: ' + ', '.join(self.named) if self.named else ''}”"


def _cells_now(names: list[str], order, table: list[dict]) -> list[tuple[str, ...]]:
    """The table's rows as a sheet drawn now would have them: the page, then the columns ``names``."""
    head, *now = csv.reader(io.StringIO(render(order, table).lstrip("\ufeff"), newline=""))
    at = [head.index(FIRST[1]), *(head.index(n, len(FIRST)) for n in names)]
    return [tuple(_plain(r[i]) for i in at) for r in now]


def _as_drawn(cells: tuple[str, ...], names: list[str], named: list[str], now: list[tuple[str, ...]]) -> tuple[str, ...]:
    """The cells without what the person typed into an empty one of a column they name: such a value is missing, not wrong."""
    if not named or cells in now:
        return cells
    typed = [False, *(n in named for n in names)]
    fits = {t for t in now if all(a == b or (may and not b) for a, b, may in zip(cells, t, typed, strict=False))}
    return fits.pop() if len(fits) == 1 else cells


def _shifted(r: list[str], cells: tuple[str, ...], now: list[tuple[str, ...]]) -> bool:
    """Whether a line shorter than the header lacks a column, so its answers stand under other columns. A spreadsheet may also cut the empty
    cells at a line's end, and the table may have changed since: then no answer stands among the drawn cells, and the line is read."""
    if cells in now:
        return False
    return (any(c.strip().lower().rstrip(".") in YES | NO for c in r[1:len(cells) + 1])
            or any((*t[:j], *t[j + 1:], "") == cells for t in now for j in range(len(t))))


def _once(found: list[_Line], bad: list[str]) -> tuple[list[_Line], int]:
    """One line for each row, and how many lines were left out for saying the same again. A line without an answer gives way to one with
    an answer. Lines of one number that hold different rows (two draws in one file) or different answers go to ``bad``."""
    by_row: dict[str, list[_Line]] = {}
    for x in found:
        by_row.setdefault(x.at, []).append(x)
    out, repeats = [], 0
    for at, same in by_row.items():
        answers = list(dict.fromkeys(x for x in same if x.said is not None))
        if len({x.cells for x in same}) > 1:
            bad.append(f"row {at}: is there with different pages or values; if the file joins two draws, score each draw's file by itself, "
                       "and if a value was changed by hand, put back the one that was drawn")
        elif len(answers) > 1:
            bad.append(f"row {at}: has {'two' if len(answers) == 2 else len(answers)} answers, {' and '.join(map(str, answers))}; "
                       "settle on one and write it in each of the row's lines")
        else:
            out.append((answers or same)[0])
            repeats += max(0, sum(x.said is not None for x in same) - 1)
    return out, repeats


def read(path: Path, order, table: list[dict]) -> Score:
    """The filled sheet as counts, beside the order's rows now (``rows_of``). Raises ``SheetError`` with a line for each answer that can't be
    read, and for a row with two answers."""
    from .labelsheet import _unguard, row_number
    head, *body = _cells(path, order.id)
    fits, wrong = head.index(FITS), head.index(WRONG)
    end = min(fits, wrong)    # the order's fields stop here; one of them may be called "note", so the sheet's own is looked for after it
    note = head.index(NOTE, end) if NOTE in head[end:] else None
    names = head[len(FIRST):end]
    if tuple(head[:len(FIRST)]) != FIRST or not names or not set(names) <= set(order.fields):
        raise SheetError(f"{path} is not a sheet of order {order.id}: its columns are not the order's fields ({', '.join(order.fields)})")
    out, bad = Score(columns={n: {"filled": 0, "empty": 0, "wrong": 0, "missing": 0} for n in names},
                     not_judged=[n for n in order.fields if n not in names]), []
    now, found = _cells_now(names, order, table), []
    for k, r in enumerate(body, 1):
        r = [r[0].lstrip("\ufeff"), *r[1:]]    # files joined end to end: the second one's byte order mark, and its header
        if any(FITS in c for c in r):
            if _header(r) == _header(head):
                continue
            raise SheetError(f"line {k} of the file is a second header with other columns or another separator; score each copy by itself")
        short, r = len(r) < len(head), r + [""] * (len(head) - len(r))
        n = row_number(r[0])
        at = f"{k} of the file" if n is None else str(n)    # no number there: its place, so it is never taken for another row
        if short and _shifted(r, tuple(_plain(c) for c in r[1:end]), now):
            bad.append(f"row {at}: has fewer cells than the header, and its answer is not where the header has it; if the file joins copies with "
                       "different columns, score each copy by itself")
            continue
        said = r[fits].strip().lower().rstrip(".")
        named = [x.strip().lower() for x in re.split(r"[,;|\n]", _unguard(r[wrong])) if x.strip()]
        if len(named) == 1 and named[0].rstrip(".") in NOTHING and named[0] not in names:
            named = []
        if note is not None and r[note].strip():
            said_so = (at if n is None else n, " ".join(_unguard(r[note]).split())[:200])
            if said_so not in out.notes:
                out.notes.append(said_so)
        if unknown := [x for x in named if x not in names]:
            bad.append(f"row {at}: {', '.join(repr(x) for x in unknown)} is not a column of the sheet ({', '.join(names)})")
        if not said and named:
            bad.append(f"row {at}: names a wrong column but does not say yes or no")
        if said and said not in YES | NO:
            bad.append(f"row {at}: {said!r} is not yes or no")
        cells = _as_drawn(tuple(_plain(c) for c in r[1:end]), names, named, now)
        found.append(_Line(at, said in YES if said in YES | NO else None, tuple(x for x in names if x in named), cells))
    rows, out.repeats = _once(found, bad)
    if bad:
        raise SheetError("\n".join(bad))
    out.rows, out.in_table = len(rows), (Counter(now) & Counter(x.cells for x in rows)).total()
    out.answered = sum(x.said is not None for x in rows)
    for x in rows:
        if not x.said:
            continue
        out.fit += 1
        out.clean += not x.named
        for n, cell in zip(names, x.cells[1:], strict=False):
            c = out.columns[n]
            c["filled" if cell else "empty"] += 1
            if n in x.named:
                c["wrong" if cell else "missing"] += 1
    return out


def _share(k: int, n: int, whole: bool) -> str:
    from .stats import wilson
    if not n:
        return "none"
    lo, hi = wilson(k, n)
    return f"{f'{k} of {n}':<9} {100 * k / n:.0f}%" + ("" if whole else f" [{100 * lo:.0f}–{100 * hi:.0f}]")


def lines(s: Score, order, now_rows: int, left_out: str = "") -> list[str]:
    """What ``order score`` prints. With every row of the order answered the shares are the table's own, so no interval is given.
    ``left_out`` says which rows the order's words and conditions took out of the table: the sheet may hold them, so then the shares are not
    its own."""
    out = [f"{s.answered} of {s.rows} rows answered; the order has {now_rows} rows now"]
    if not s.answered:
        return [*out, "no row is answered yet: write yes or no under “" + FITS + "”"]
    whole = s.answered == s.rows == now_rows == s.in_table and not s.not_judged and not left_out
    gone = s.rows - s.in_table
    if s.repeats:
        out.append(f"{s.repeats} {'line repeats' if s.repeats == 1 else 'lines repeat'} a row and its answer, so "
                   f"{'it was' if s.repeats == 1 else 'they were'} not counted again")
    if left_out:
        what = "words or conditions" if order.keep else "words"
        out.append(f"{left_out}. A sheet drawn before the {what} were set may hold such rows; `ninshubur order sheet {order.id}` draws a new one")
    out += [f"  what was asked for        {_share(s.fit, s.answered, whole)}",
            f"  nothing wrong or missing  {_share(s.clean, s.fit, whole)}, of the rows that fit"]
    if gone:
        out.append(f"{gone} of the sheet's {s.rows} rows {'is' if gone == 1 else 'are'} not in the table now as the sheet has "
                   f"{'it' if gone == 1 else 'them'}: read again since, or a value was written another way when the sheet was saved")
    if s.not_judged:
        out.append(f"not on the sheet, so nobody judged {'it' if len(s.not_judged) == 1 else 'them'}: {', '.join(s.not_judged)}")
    out.append("every row was answered, so these are the table's own shares" if whole else
               "in brackets: where the share would most likely lie (95% confidence) if you had checked every row the sheet was drawn from" +
               (", unless the rows left open differ from the others" if s.answered < s.rows else ""))
    errors = {n: c for n, c in s.columns.items() if c["wrong"] or c["missing"]}
    if errors:
        wide = max(map(len, errors))
        out.append("columns with errors, in the rows that fit")
        for n, c in sorted(errors.items(), key=lambda x: -(x[1]["wrong"] + x[1]["missing"])):
            said = [f"wrong in {c['wrong']} of {c['filled']}"] if c["wrong"] else []
            said += [f"empty in {c['missing']} of {c['empty']} though the page gives it"] if c["missing"] else []
            out.append(f"  {n:<{wide}}  {'; '.join(said)}")
    out += [f"  note, row {k}: {t}" for k, t in s.notes]
    return [re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", x) for x in out]


# -- the commands --------------------------------------------------------------------------------------------------------
def _order_and_rows(args, app):
    """The order, its rows, and what its ``leave_out`` words and its conditions keep out of the table: how many rows by each, and in words."""
    from .db import connect_readonly
    from .orders import load
    from .results import order_keep, order_words
    order = load(app.home, args.id)
    try:
        conn = connect_readonly(app.home)
    except (FileNotFoundError, sqlite3.Error):
        return order, [], {}, ""
    try:
        now = app.now()
        said = {"left_out_by_words": order_words(conn, order)[1] if order.leave_out else {},
                "left_out_by_keep": order_keep(conn, order, now)[1] if order.keep else {}}
        said = {key: x for key, x in said.items() if x.get("rows")}
        return order, rows_of(conn, order, now), {key: len(x["rows"]) for key, x in said.items()}, "; ".join(x["line"] for x in said.values())
    finally:
        conn.close()


def _detector_notes(app, order) -> list[str]:
    """What the detectors keep out of the table the sheet is drawn from (``results.detector_lines``)."""
    from .db import connect_readonly
    from .results import detector_lines, order_table, with_stopped
    table = {"order": order.id, "left_out": 0}
    try:
        conn = connect_readonly(app.home)
    except (FileNotFoundError, sqlite3.Error):
        pass
    else:
        try:
            table = order_table(conn, order, app.now())
        finally:
            conn.close()
    return detector_lines(with_stopped(app.home, table))


def cmd_sheet(args, app) -> int:
    """0 the sheet is written, 1 the order has no row yet, 2 it can't be written."""
    from .logs import write_private
    from .orders import OrderError
    try:
        order, rows, _, left_out = _order_and_rows(args, app)
    except OrderError as e:
        print(f"order sheet: {e}", file=sys.stderr)
        return 2
    flags = _detector_notes(app, order)
    if not rows:
        print(f"order sheet: order {order.id} has no row {'left: ' + left_out if left_out else 'yet'}", *flags, sep="\n", file=sys.stderr)
        return 1
    out = Path(args.out) if args.out else app.home / "feeds" / f"order-sheet-{order.id}-seed{args.seed}.csv"   # `forget` lists the files under feeds/
    if out.exists():
        print(f"order sheet: {out} is there already and may hold answers; name another file with --out, or another --seed", file=sys.stderr)
        return 2
    picked = draw(rows, max(1, args.rows), args.seed)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        write_private(out, render(order, picked))
    except OSError as e:
        print(f"order sheet: cannot write {out}: {e.strerror or e}", file=sys.stderr)
        return 2
    print("\n".join([f"{out}: {len(picked)} of {len(rows)} rows of order {order.id}, drawn by seed {args.seed}",
                     *([f"{left_out}; `ninshubur order results {order.id} --left-out` lists them"] if left_out else []), *flags,
                     "", "A note to send with it:",
                     f"  You asked: {order.question}",
                     "  Each row was read on the page under “look here”. Open it and compare.",
                     f"  Under “{FITS}”, write yes or no.",
                     f"  Under “{WRONG}”, name the columns that are wrong, or empty though the page gives the value.",
                     "  Leave a row empty if you can't tell. Save it as CSV and send it back.",
                     "", f"Then: ninshubur order score {order.id} {out}"]))
    return 0


def cmd_score(args, app) -> int:
    """0 the answers are read, 2 they can't be."""
    from dataclasses import asdict

    from .orders import OrderError
    try:
        order, rows, gone, left_out = _order_and_rows(args, app)
        got = read(Path(args.sheet), order, rows)
    except (OrderError, SheetError) as e:
        print("\n".join(f"order score: {x}" for x in str(e).split("\n")), file=sys.stderr)
        return 2
    print(json.dumps({"order": order.id, "rows_now": len(rows), **gone, **asdict(got)}, ensure_ascii=True) if args.json else
          "\n".join(lines(got, order, len(rows), left_out)))
    return 0


def add_verbs(osub) -> None:
    """``order sheet`` and ``order score`` beside the other order verbs. Neither opens the database for writing."""
    s = osub.add_parser("sheet", help="a CSV of some of the order's rows for a person to check against their pages",
                        description="Draws rows of the order into a CSV with the page each was read on and three empty columns: is it what was asked "
                                    "for, which columns are wrong or missing, a note. Prints a note to send with it.")
    s.add_argument("id", help="an order id (`ninshubur order list`)")
    s.add_argument("--rows", type=int, default=ROWS, help=f"how many rows, each site giving its share (default {ROWS})")
    s.add_argument("--seed", type=int, default=1, help="the same seed draws the same rows (default 1)")
    s.add_argument("--out", help="the file to write (default: feeds/order-sheet-ID-seedN.csv in the data folder); a file already there is never written over")
    s.set_defaults(fn=cmd_sheet, main_db=False)
    r = osub.add_parser("score", help="what the answers in a filled sheet say: rows that fit, values that are right, with 95%% intervals")
    r.add_argument("id", help="an order id")
    r.add_argument("sheet", help="the filled sheet (CSV, UTF-8)")
    r.add_argument("--json", action="store_true", help="the counts as one JSON document")
    r.set_defaults(fn=cmd_score, main_db=False)
