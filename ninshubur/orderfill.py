# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""How full each field of an order's rows is, why the empty cells are empty, and what a person can change about it.

An empty cell says nothing by itself: the page may not give the value, may give it in a form the explorer leaves out (``read_fields``
never guesses), or the order may read a path no page has. The first needs nothing, the other two need a change to the order. This counts
the filled cells of the rows and takes the reasons from the explorer's own ``order_page`` log lines (counts, field names and the code's
words, never a page's text), the last read of each page only. The same lines say which records were refused, so are not rows at all.

It reads the log and the explorer's database and writes nothing."""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from .schemas import ORDER_LIMITS

MAX_AT = 4_102_444_800  # 2100-01-01, as for a hand-off line: no log line is from later
MAX_COUNT = 1_000_000   # far more records than one page may give
KEEP_TEXT = "make it a str to keep the text as the page writes it"


def read_events(home: Path, order_id: str) -> tuple[dict[str, dict], str]:
    """(page URL -> the last ``order_page`` line about it for this order: the records refused and the fields left out, with their counts,
    and when; how much of the log that is). From the last 8 MB of the explorer's log: ``whole``, ``part`` when it is longer, ``missing`` or
    ``unreadable``. A damaged line, or a count no page can have, is skipped."""
    from .explorer import tripwire
    if not (home / "explorer").exists():    # ``log_path`` would make the folder, and this only reads
        return {}, "missing"
    path = tripwire.log_path(home)
    raw, start, how = b"", 0, "missing"
    try:  # read here and not by the tripwire's own reader, which needs os.pread: Windows has none, and this page runs there
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as f:
                start = max(0, f.seek(0, 2) - tripwire.TAIL_BYTES)
                f.seek(start)
                raw = f.read(tripwire.TAIL_BYTES)
            how = "part" if start else "whole"
        elif path.exists() or path.is_symlink():
            how = "unreadable"
    except OSError:
        how = "unreadable"
    out: dict[str, dict] = {}
    for e in tripwire._events(raw, start):
        if e.get("event") == "order_page" and e.get("order") == order_id and isinstance(e.get("url"), str) and 0 <= e["at"] < MAX_AT:
            out[e["url"]] = {"at": float(e["at"]), **{k: {str(w): n for w, n in e[k].items() if type(n) is int and 0 < n < MAX_COUNT}
                                                      if isinstance(e.get(k), dict) else {} for k in ("refused", "left_out")}}
    return out, how


def page_events(home: Path, order_id: str) -> dict[str, dict]:
    """``read_events`` without how much of the log it read."""
    return read_events(home, order_id)[0]


def _read_at(home: Path, order_id: str) -> dict[str, float]:
    """Page URL (as the log cuts it) -> when the explorer last read it for this order."""
    from . import forecast
    conn = forecast._open(home)
    try:
        return {str(u)[:300]: float(t) for u, t in forecast._rows(
            conn, "SELECT url, fetched_at FROM explorer_frontier WHERE order_id=? AND (outcome='ok' OR outcome LIKE 'taint_high %') "
            "AND fetched_at IS NOT NULL", (order_id,))}
    finally:
        if conn is not None:
            conn.close()


def what_to_do(spec: dict, why: str) -> str:
    """The change to a field that would keep a value left out for ``why`` (the words of ``reach.orders._why_not``); "" when there is none."""
    kind = spec["type"]
    if "this field holds one" in why:
        return "read the address from another path" if kind in ("url", "host") else "make it a list_str to keep them all"
    if why.startswith(("not a plain ", "not a full date")):
        return KEEP_TEXT
    if why == "not one of this field's values":
        return "add the page's word to its values, or make it a str"
    if why.startswith("longer than") and spec.get("max", ORDER_LIMITS["str_default"]) < ORDER_LIMITS["str_max"]:
        return f"raise its longest text ({ORDER_LIMITS['str_max']} at most)"
    if why.startswith("more than"):
        room = [f"{word} ({ORDER_LIMITS[top]} at most)" for key, top, usual, word in (("max_items", "list_max", "list_default", "its most items"),
                                                                                     ("max", "item_max", "item_default", "its longest text"))
                if spec.get(key, ORDER_LIMITS[usual]) < ORDER_LIMITS[top]]
        return f"raise {' or '.join(room)}" if room else ""
    return ""


def fill_of(home: Path, order, table: dict) -> dict:
    """``fill`` over every stored row of a ``results.order_table``, also those the order's words or conditions left out (``left_out_rows`` says how many,
    when there are any): a path is no worse because the rows it filled are not wanted."""
    words, conditions = (table.get(key, {}).get("rows", []) for key in ("left_out_by_words", "left_out_by_keep"))
    gone = [*words, *conditions]
    how = {"left_out_how": "words and conditions" if words else "conditions"} if conditions else {}   # none: the words alone did it
    return {**fill(home, order, [*table["rows"], *gone]), **({"left_out_rows": len(gone)} if gone else {}), **how}


def fill(home: Path, order, rows: list[dict]) -> dict:
    """``{"of", "fields", "refused"}``: ``of`` rows; for each field how many are ``filled``, its ``path``, what was ``left_out`` and why
    (with ``do``: ``what_to_do``) and, for empty cells with no such reason, what holds for ``others``; and the records ``refused``."""
    if not rows:
        return {"of": 0, "fields": [], "refused": []}
    read = _read_at(home, order.id)
    left: dict[str, Counter[str]] = {}
    refused: Counter[str] = Counter()
    for url, e in page_events(home, order.id).items():
        if url not in read or e["at"] < read[url] - 1:   # the page was read again since and had nothing to say (the log rounds its times)
            continue
        refused.update(e["refused"])
        for key, n in e["left_out"].items():
            name, _, why = key.partition(": ")
            left.setdefault(name, Counter())[why] += n
    how = order.how if isinstance(order.how, dict) else {}
    paths = (how.get("structured") or {}).get("map") or {}
    by_path = how.get("recipes") != "on"   # with recipes on, a field may be read without a path
    out = []
    for name, spec in order.fields.items():
        filled = sum(1 for r in rows if r["fields"].get(name) not in (None, "", []))
        whys = left.get(name, Counter()) if filled < len(rows) else Counter()
        others = ""
        if filled + sum(whys.values()) < len(rows):
            path = paths.get(name)
            if not path and by_path:
                others = "no “read from” path is set for it, and its name was not beside a value on the page"
            elif not filled and not whys and by_path:
                others = f"no page read so far has a value at {path}: try one of its pages and check the path"
            else:   # the page may still show the value to a reader: the order looks only where its path points
                others = f"nothing at {path} on the page" if path else "no value found on the page"
        out.append({"name": name, "type": spec["type"], "required": bool(spec.get("required")), "path": paths.get(name) or "", "filled": filled,
                    "left_out": [{"why": w, "records": n, "do": what_to_do(spec, w)} for w, n in whys.most_common()], "others": others})
    return {"of": len(rows), "fields": out, "refused": [{"why": w, "records": n} for w, n in refused.most_common()]}


def _records(n: int) -> str:
    return f"{n} record" + ("" if n == 1 else "s")


def reasons(field: dict) -> str:
    """A field's reasons as one line of text."""
    said = [f"left out of {_records(x['records'])}: {x['why']}" + (f" ({x['do']})" if x["do"] else "") for x in field["left_out"]]
    if field["others"]:
        said.append(("the others: " if said else "") + field["others"])
    return "; ".join(said)


def lines(got: dict) -> list[str]:
    """What ``ninshubur order results`` prints under its table: one line per field that is not full, then the records that are no rows."""
    if not got["of"]:
        return []
    gaps = [f for f in got["fields"] if f["filled"] < got["of"]]
    out = [""]
    if gaps:
        wide = max(len(f["name"]) for f in gaps)
        num = max(len(str(f["filled"])) for f in gaps)
        out.append("fields with empty cells: how many rows have a value, and why the rest have none")
        out += [f"  {f['name']:<{wide}}  {f['filled']:>{num}} of {got['of']}  {reasons(f)}" for f in gaps]
    else:
        out.append("every field has a value in every row")
    if gone := got.get("left_out_rows"):
        out.append(f"counted over all {got['of']} stored rows, also the {gone} the order's {got.get('left_out_how', 'words')} left out")
    out += [f"{_records(x['records'])} {'is' if x['records'] == 1 else 'are'} not in the table: {x['why']}" for x in got["refused"]]
    return [re.sub(r"[\x00-\x1f\x7f]", " ", x) for x in out]
