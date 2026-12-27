# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What each site gave an order, and why one gave no rows: the sites part of ``ninshubur order show``.

A site can be read for days and give nothing, because its pages lack a value the order requires or hold nothing the order points at. The
explorer writes that down page by page; this puts it together a site at a time, in words, with what a person can do about it.

The pages read and how each ended are the explorer's own rows about its queue, the reasons for a refused record are the ``order_page``
lines of its log (``orderfill.page_events``, a bounded part of it), and the rows are the stored ones. It only reads, and asks no site."""
from __future__ import annotations

import contextlib
import re
import shlex
import sqlite3
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from . import forecast, orderfill, orders, stopcodes
from .db import connect_readonly
from .explorer import store, traps
from .explorer.frontier import to_https
from .orders import Order
from .webstate import _said, clean, clean_addr

# Fewer pages than this say nothing about a site without rows. If every second page of a site gave a row, five in a row without one would
# still come up once in 32 times (0.5 ** 5); with four it is once in 16. More would leave a person waiting: a new site gets a page a day.
MIN_PAGES = 5
MAX_SHOWN = 20      # sites in the text; --json has them all
MAX_URL = 200       # a longer page address isn't printed inside a command

NOTHING_THERE = {"no_structured_data": "held nothing the order's paths or labels point at",
                 "recipe_no_match": "held no record the order's recipe could find",
                 "taint_high": "gave nothing, as a detector found high-severity content there",
                 "how_too_large": "were read without the order's `how`, which is too large to send along"}
_NO_USABLE = re.compile(r"no usable (.+), which the order requires")


def _n(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _start_urls(order: Order) -> dict[str, list[str]]:
    """Site -> the addresses ``order apply`` would offer the explorer's queue for it, in the queue's own form."""
    out: dict[str, list[str]] = {}
    for s in order.where["sites"]:
        for site in forecast.sites_of(SimpleNamespace(where={"sites": [s]})):
            out.setdefault(site, []).append(traps.canonical(to_https(s if "://" in s else f"https://{s}/")))
    return out


def _frontier(home: Path, order: Order) -> tuple[list[tuple], dict[str, dict], dict[str, tuple], bool]:
    """(the order's pages: url, site, status, outcome, when read), site -> its row, the start pages the queue holds for something else
    (url -> status and that order), and whether the database could be read. One that is not there yet is an empty one."""
    path = home / "explorer" / store.DB_NAME
    if not path.exists():
        return [], {}, {}, True
    try:
        with contextlib.closing(connect_readonly(path=path)) as conn:
            pages = [tuple(r) for r in conn.execute(
                "SELECT url, site, status, outcome, fetched_at FROM explorer_frontier WHERE order_id=? ORDER BY fetched_at DESC, url", (order.id,))]
            starts = _start_urls(order)
            sites = {}
            for site in {*starts, *(p[1] for p in pages)}:
                for r in conn.execute("SELECT * FROM explorer_sites WHERE site=?", (site,)):
                    sites[site] = dict(r)
            taken = {}
            for url in {u for urls in starts.values() for u in urls}:
                for r in conn.execute("SELECT status, order_id FROM explorer_frontier WHERE url=? AND order_id IS NOT ?", (url, order.id)):
                    taken[url] = tuple(r)
    except (OSError, sqlite3.Error):
        return [], {}, {}, False
    return pages, sites, taken, True


def _comes_back(site: dict) -> bool:
    """Whether the explorer reopens a stopped site by itself: the same questions as ``stopcodes.resume_sites`` asks."""
    reason = site.get("status_reason") or ""
    row = stopcodes.classify(reason)
    if row.cls != stopcodes.ENVIRONMENT or not row.backoff_s or site.get("status_at") is None:
        return False
    if row.code == "probe_no_answer" and stopcodes.cause_of(reason) not in stopcodes.ENV_CAUSES:
        return False
    return row.cap is None or int(site.get("resumes") or 0) < row.cap


def _stored(home: Path, order: Order) -> dict[str, dict[str, int]] | None:
    """Site -> its stored rows of the order: ``rows`` in the table, ``by_words`` left out by the order's words, ``flagged`` by a detector, and
    for an order with conditions ``by_keep`` left out by those.
    None when the main database can't be read; {} when there is none yet."""
    from .results import order_rows_by_site
    try:
        with contextlib.closing(connect_readonly(home)) as conn:
            return order_rows_by_site(conn, order)
    except FileNotFoundError:
        return {}
    except (OSError, sqlite3.Error):
        return None


def _refusal(order: Order, why: str, records: int) -> str:
    """One refusal of the log in words. A field the order required then and doesn't now is told as that."""
    m = _NO_USABLE.fullmatch(why)
    names = m[1].split(" or ") if m else []
    if not m or not all(n in order.fields for n in names):
        return clean(f"{_n(records, 'record')} refused: {why}", 200)
    ends = "which the order requires" if set(names) <= set(order.required) else "which the order required when they were read"
    return f"{_n(records, 'record')} had no usable {' or '.join(names)}, {ends}"


def _failed(code: str) -> str:
    return f"HTTP {code[5:]}" if re.fullmatch(r"http_\d{3}", code) else clean(code, 60)


def _reasons(order: Order, read: list[tuple], failed: list[tuple], events: dict[str, dict]) -> list[dict]:
    """The causes on a site's pages, the one on most pages first. ``why`` is the words, ``_url`` the last page it was seen on and
    ``_fields`` the required fields that were missing (both for the next step, not for the reader)."""
    seen: dict[tuple[str, str], list] = defaultdict(lambda: [0, 0, ""])      # (code, detail) -> pages, records, a page

    def add(code: str, detail: str, url: str, records: int = 0) -> None:
        at = seen[(code, detail)]
        at[0], at[1], at[2] = at[0] + 1, at[1] + records, at[2] or url
    for url, _, _, outcome, when in read:
        code = _said(outcome)[0]
        if code != "ok":
            add("page", code, url)
        e = events.get(url[:300])                       # the log cuts an address there
        if e and not e["at"] < when - 1:                # else the page was read again since (the log rounds its times)
            for why, n in e["refused"].items():
                add("refused", why, url, n)
    for url, _, _, outcome, _ in failed:
        add("not_read", _said(outcome)[0], url)
    out = []
    for (code, detail), (n, records, url) in seen.items():
        r = {"code": code, "pages": n}
        if code == "refused":
            m = _NO_USABLE.fullmatch(detail)
            r |= {"records": records, "why": _refusal(order, detail, records), "_fields": [f for f in m[1].split(" or ") if f in order.required] if m else []}
        elif code == "page":
            r["why"] = f"{_n(n, 'page')} {NOTHING_THERE[detail]}" if detail in NOTHING_THERE else f"{_n(n, 'page')} gave nothing ({clean(detail, 60)})"
        else:
            r["why"] = f"{_n(n, 'page')} could not be read ({_failed(detail)})"
        out.append({**r, "_url": url})
    return sorted(out, key=lambda r: (-r["pages"], -r.get("records", 0), r["why"]))


def _edit(order: Order, *assign: str) -> str:
    return f"`ninshubur order edit {order.id} {' '.join(map(shlex.quote, assign))}{' --yes' if order.state == 'running' else ''}`"


def _try(order: Order, url: str) -> str:
    """The try command for a page. An address that is long, or holds what the output would not repeat, is left for the person to fill in."""
    host, _, path = url.partition("://")[2].partition("/")      # apart, because ``clean`` takes a whole link out, and a www address too
    plain = len(url) <= MAX_URL and "`" not in url and "@" not in host and clean_addr(host.removeprefix("www.")) == host.removeprefix("www.") \
        and clean(path, MAX_URL) == path
    return f"`ninshubur order try {order.id} {shlex.quote(url) if plain else 'URL'}`"


def _drop(order: Order, site: str) -> str:
    """How to take a site out of the order; "" when the order doesn't name it or names nothing else."""
    left = [s for s in order.where["sites"] if site not in forecast.sites_of(SimpleNamespace(where={"sites": [s]}))]
    if not left or len(left) == len(order.where["sites"]):
        return ""
    return "leave the site out: " + _edit(order, "where.sites=" + ",".join(left))


def _next(order: Order, site: str, r: dict, pages: list[str]) -> str:
    if r["code"] == "not_read":     # a 4xx to every page is the site's answer; a timeout, a 5xx or a 429 ("later") may pass
        return "" if pages or "(HTTP 4" not in r["why"] or "(HTTP 429" in r["why"] else _drop(order, site)
    # a page whose address can be printed is as good an example as the newest one
    url = next((u for u in [r["_url"], *pages] if "URL`" not in _try(order, u)), r["_url"])
    look = f"see what the order reads there: {_try(order, url)}"
    if fields := r.get("_fields"):
        edit = _edit(order, *(f"fields.{f}.required=false" for f in fields))     # a record that lacks two is refused until both are optional
        return f"{look}, or do without {'the value' if len(fields) == 1 else 'these values'} on pages read from then on: {edit}"
    return look


def _taken(starts: list[str], taken: dict[str, tuple]) -> str:
    """What to say of a site none of whose start pages this order can get, as each is in the queue for something else; "" otherwise. The
    queue holds a page once, for the order that came first, and offering it again changes nothing."""
    if not starts or not all(u in taken for u in starts):
        return ""
    status, other = taken[starts[0]]
    how = {"fetched": "was read", "queued": "is queued"}.get(status, "is known to the explorer")
    return f"its start page {how} for {f'the order {clean(other, 60)}' if other else 'no order'}, and a page counts for one order only"


def _handed(lines: list[dict]) -> dict[str, tuple[int, float]]:
    """Site -> how many different records were handed over from it, and when the last one was."""
    ids: dict[str, set[str]] = defaultdict(set)
    last: dict[str, float] = defaultdict(float)
    for r in lines:
        site, at = r.get("site"), r.get("found_at")
        if isinstance(site, str) and r.get("id") and type(at) in (int, float) and 0 <= at < orderfill.MAX_AT:
            ids[site].add(str(r["id"]))
            last[site] = max(last[site], at)
    return {s: (len(ids[s]), last[s]) for s in ids}


def _site(order: Order, site: str, rows: list[tuple], state: dict, events: dict, stored: dict | None, handed: tuple[int, float],
          taken: str) -> dict:
    read = [r for r in rows if r[4] is not None and r[2] == "fetched"]
    failed = [r for r in rows if r[4] is not None and r[2] == "failed"]
    queued = [r for r in rows if r[2] == "queued"]
    busy = Counter(said for r in queued for said, waits in [_said(r[3])] if waits)
    have = None if stored is None else stored.get(site, {"rows": 0, "by_words": 0, "flagged": 0})
    reasons = _reasons(order, read, failed, events)
    without = {r[0] for r in read if _said(r[3])[0] != "ok"}
    if have is not None and not any(have.values()) and not handed[0]:
        # the log says what a page had refused, not what it gave: only where the site gave nothing at all is a refused page one without a record
        without |= {r[0] for r in read if (e := events.get(r[0][:300])) and e["refused"] and not e["at"] < r[4] - 1}
    named = site in _start_urls(order)
    ours = named or bool(order.where["search"])     # a search finds sites the order doesn't name
    out = {"site": clean_addr(site), "named": named, "pages_read": len(read), "pages_failed": len(failed), "pages_queued": len(queued),
           "pages_busy": sum(busy.values()), "rows": have and have["rows"], "pages_without_record": len(without),
           "records_refused": sum(r.get("records", 0) for r in reasons), "verdict": "no_rows",
           "reasons": [{k: v for k, v in r.items() if k[0] != "_"} for r in reasons], "next": ""}
    if not ours:
        out["label"] = "not named by the order"
    if busy:
        code, n = busy.most_common(1)[0][0], sum(busy.values())
        out["busy"] = (f"the site was busy ({_failed(code)}) for {n} of them, which {'is' if n == 1 else 'are'} asked again on a later day"
                       + ("" if order.state == "running" else " once the order runs"))
    # a stopped order waits for a person: nothing named here would start it, and `order try` refuses it
    acts = ours and order.state != "stopped"
    if state.get("status", "open") != "open":
        row = stopcodes.TABLE.get(stopcodes.code_of(state.get("status_reason")))
        out["stopped"] = clean(row.why.rstrip(".") if row else state.get("status_reason") or state["status"], 200)
        if acts:
            out["next"] = "the explorer tries it again by itself" if rows and _comes_back(state) else _drop(order, site)
    if have is None:
        return {**out, "verdict": "unknown"}
    if have["rows"]:
        return {**out, "verdict": "rows"}
    if have["by_words"]:
        return {**out, "verdict": "left_out_by_words", "said": f"{_n(have['by_words'], 'stored row')} left out by the order's own words",
                "next": f"see them: `ninshubur order results {order.id} --left-out`"}
    if have.get("by_keep"):
        return {**out, "verdict": "left_out_by_keep", "said": f"{_n(have['by_keep'], 'stored row')} left out by the order's own conditions",
                "next": f"see them: `ninshubur order results {order.id} --left-out`"}
    if have["flagged"]:
        return {**out, "verdict": "flagged", "said": f"{_n(have['flagged'], 'record')} {'is' if have['flagged'] == 1 else 'are'} held back "
                                                     f"because a detector flagged {'it' if have['flagged'] == 1 else 'them'}"}
    if n := handed[0]:      # with the day and no "yet": a line stays 14 days, also when its record was not taken in
        day = datetime.fromtimestamp(handed[1]).astimezone().strftime("%Y-%m-%d")
        return {**out, "verdict": "handed_over", "said": f"{_n(n, 'record')} {'was' if n == 1 else 'were'} handed over, the last on {day}, "
                                                         f"and {'is' if n == 1 else 'are'} not in the table"}
    if "stopped" in out:
        return {**out, "verdict": "stopped"}
    if not read and not failed:
        if queued:
            again = f"`ninshubur order resume {order.id}`, as the order is {order.state}" if ours and order.state in ("paused", "done") else ""
            return {**out, "verdict": "busy" if busy else "waiting", "next": again}
        if rows:    # apply offers a page the queue has known once, and is told so
            return {**out, "verdict": "dropped", "said": f"{_n(len(rows), 'page')} {'was' if len(rows) == 1 else 'were'} dropped from the queue"}
        if taken:
            return {**out, "verdict": "taken", "said": taken}
        starts = {"paused": " and starts the order again", "done": " and starts the order again", "draft": " and starts the order"}
        again = f"`ninshubur order apply {order.id} --yes` queues it{starts.get(order.state, '')}, or says why it can't"
        return {**out, "verdict": "not_queued", "next": again if acts else ""}
    if len(read) + len(failed) < MIN_PAGES:
        return {**out, "verdict": "too_early"}
    if reasons and acts:
        out["next"] = _next(order, site, reasons[0], [r[0] for r in read])
    return out


def _lost(home: Path, order: Order) -> list[str]:
    """What the detectors keep out of the order's table, in the lines its other views use; ``[]`` when the database can't be read."""
    from .results import detector_lines, order_table, with_stopped
    try:
        with contextlib.closing(connect_readonly(home)) as conn:
            table = order_table(conn, order, time.time())
    except FileNotFoundError:
        table = {"order": order.id, "left_out": 0}
    except (OSError, sqlite3.Error):
        return []
    return detector_lines(with_stopped(home, table))


def sites(home: Path, order: Order) -> dict:
    """``{"sites", "log", "queue_read"}``: one entry per site the order names or has pages on; ``log`` is how much of the explorer's log the
    reasons come from (``orderfill.read_events``)."""
    pages, states, taken, could = _frontier(home, order)
    if not could:
        return {"sites": [], "log": "", "queue_read": False}
    events, log = orderfill.read_events(home, order.id)
    stored, handed, starts = _stored(home, order), _handed(orders.record_lines(home, order.id)), _start_urls(order)
    by: dict[str, list[tuple]] = {s: [] for s in starts}
    for p in pages:
        by.setdefault(p[1], []).append(p)
    return {"sites": [_site(order, s, rows, states.get(s, {}), events, stored, handed.get(s, (0, 0.0)), _taken(starts.get(s, []), taken))
                      for s, rows in by.items()], "log": log, "queue_read": True, "lost": _lost(home, order)}


def _line(s: dict) -> str:
    rows = "its rows could not be counted" if s["rows"] is None else _n(s["rows"], "row")
    label = f" ({s['label']})" if "label" in s else ""
    head, stop = f"  {s['site']}{label}: ", f"; the explorer stopped this site: {s['stopped']}" if "stopped" in s else ""
    busy = f"; {s['busy']}" if "busy" in s else ""
    if s["verdict"] in ("waiting", "busy"):
        return f"{head}{_n(s['pages_queued'], 'page')} queued, none read yet{busy}"
    if s["verdict"] == "taken":
        return f"{head}{s['said']}"
    if s["verdict"] == "not_queued":
        return f"{head}not queued, so no page of it has been read"
    if s["verdict"] == "too_early":
        n, failed = s["pages_read"], s["pages_failed"]
        return f"{head}{_n(n, 'page')} read so far" + (f" and {failed} that could not be" if failed else "") + ", too early to say" \
            + (f"; {s['pages_queued']} queued, {s['busy']}" if busy else "")
    facts = f"{head}{_n(s['pages_read'], 'page')} read, {rows}"
    if n := s["pages_without_record"]:
        facts += f", {_n(n, 'page')} with no record"
    said = [s["said"]] if "said" in s else []
    if s["reasons"] and s["verdict"] not in ("left_out_by_words", "left_out_by_keep", "flagged"):
        said.append(s["reasons"][0]["why"])
    elif s["verdict"] == "no_rows":
        said.append("nothing in the explorer's log says why")
    if busy:
        said.append(f"{s['pages_queued']} queued, {s['busy']}")
    return "; ".join([facts, *said]) + stop


def lines(got: dict) -> list[str]:
    """The sites part of ``ninshubur order show``."""
    if not got["queue_read"]:
        return ["sites: the explorer's database could not be read, so nothing can be said about them"]
    if not got["sites"]:
        return ["sites: none yet"]
    out = ["sites:"]
    for s in got["sites"][:MAX_SHOWN]:
        out.append(_line(s))
        if s["next"]:
            out.append(f"    Next: {s['next']}")
    if (more := len(got["sites"]) - MAX_SHOWN) > 0:
        out.append(f"  and {_n(more, 'more site')} (--json has them all)")
    if got["log"] == "part":
        out.append("only the end of the explorer's log was read, so the oldest reasons are not counted")
    elif got["log"] == "unreadable":
        out.append("the explorer's log could not be read, so some reasons are missing")
    out += got.get("lost", [])
    return out
