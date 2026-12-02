"""``ninshubur score``: how the crawler performed, as numbers with their n, read from its own data folder.

Nothing here is a judgement: every count says of how many, and every share of requests or cycles carries its Wilson 95%
interval (``stats.wilson``), or says that n is too small for one (under ``MIN_N``).

Where the numbers come from, all read-only:

* **pages**: rows of the explorer's ``explorer_frontier`` with a ``fetched_at`` in the window; **days worked**: UTC days
  with at least one page; **URLs waiting**: rows still ``queued``, as of now (a point in time, so a past day has one only
  when ``ninshubur score`` stored a row that day);
* **requests and losses**: rows of ``fetches`` (the explorer's own database and the main one). A request is lost when it
  has an ``error`` (a refusal or detector code, or an exception class) or an HTTP status of 400 or more; the cause is
  that code, named by ``stopcodes`` where the table has it;
* **bytes** against the explorer's ``daily_bytes`` budget, **pages** against the timer's ceiling (``PAGES_PER_RUN`` a
  run, one run an hour);
* **uptime**: ``uptime.py``, from the heartbeats;
* **records per 100 pages**: lines in ``explorer/out/*.jsonl`` written in the window, over pages in the window;
* **publication to stored**: for items of the source ``explorer`` that carry a publication time, the median of
  ``first_seen_at - published_at`` (items whose publication time is later than they were first seen are left out and
  counted); with none, the line says so.

``ninshubur score`` stores today's row in ``<data home>/score/daily.jsonl`` (one row a day; running it again replaces that
day's row, so it is idempotent). ``losses`` ranks what went wrong by its cost; ``docs/score.md`` says what each number means.
"""
from __future__ import annotations

import json
import os
import sqlite3
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path

from . import heartbeat, stopcodes, uptime
from .db import connect_readonly
from .explorer.store import DB_NAME as EXPLORER_DB
from .logs import read_jsonl, write_private
from .stats import wilson

MIN_N = 20             # under this many requests or cycles a share gets no interval: Wilson is defined, but says too little
PAGES_PER_RUN = 10     # `explore run --limit` default; the timer fires hourly (heartbeat.EXPLORER_PERIOD_S)
DEFAULT_DAILY_BYTES = 50_000_000
DAY = 86400.0
STORE = "score/daily.jsonl"
KEEP_ROWS = 400
COST_UNIT = ("pages lost: requests that brought no page, plus explorer runs lost times the pages a run reads "
             f"({PAGES_PER_RUN}, an upper bound), plus URLs dropped when a site was stopped for that cause")

_ERRORED = "(error IS NOT NULL AND error != '') OR COALESCE(status, 0) >= 400"


# -- window --------------------------------------------------------------------------------------------------------------
def day_of(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d")


def day_start(ts: float) -> float:
    return float(int(ts // DAY) * DAY)


def window_days(now: float, days: int) -> list[str]:
    """The ``days`` UTC calendar days ending with today."""
    first = day_start(now) - (days - 1) * DAY
    return [day_of(first + i * DAY) for i in range(days)]


# -- readers ---------------------------------------------------------------------------------------------------------------
def _open(path: Path) -> sqlite3.Connection | None:
    try:
        return connect_readonly(path=path)
    except (FileNotFoundError, sqlite3.Error, OSError):
        return None


def _all(conn: sqlite3.Connection | None, sql: str, params: tuple = ()) -> list[tuple]:
    if conn is None:
        return []
    try:
        return [tuple(r) for r in conn.execute(sql, params)]
    except sqlite3.Error:
        return []


def _interval(k: int, n: int) -> dict:
    out: dict = {"n": n, "k": k, "share": None, "lo": None, "hi": None}
    if n > 0:
        out["share"] = k / n
        if n >= MIN_N:
            out["lo"], out["hi"] = wilson(k, n)
    return out


def _cause(error: str | None, status: int | None) -> str:
    code = stopcodes.code_of((error or "").split(",")[0]) if error else ""
    return code or (f"http_{status}" if status else "unknown")


def _class_of(code: str) -> tuple[str, str]:
    row = stopcodes.TABLE.get(code)
    if row:
        return row.cls, row.where
    return (stopcodes.ENVIRONMENT, "") if code in stopcodes.ENV_CAUSES else ("none", "")


def _fetch_stream(conn: sqlite3.Connection | None, a: float, b: float) -> dict:
    """Requests in [a, b) and the lost ones by cause, with the bytes read."""
    n, nbytes = (_all(conn, "SELECT COUNT(*), COALESCE(SUM(bytes), 0) FROM fetches WHERE ts>=? AND ts<?", (a, b)) or [(0, 0)])[0]
    lost: dict[str, int] = {}
    for error, status, k in _all(conn, f"SELECT error, status, COUNT(*) FROM fetches WHERE ts>=? AND ts<? AND ({_ERRORED}) GROUP BY 1, 2", (a, b)):  # noqa: S608 — constant fragment; values go as parameters
        c = _cause(error, status)
        lost[c] = lost.get(c, 0) + k
    return {"requests": n, "bytes": int(nbytes), "lost": lost}


def _records(home: Path, a: float, b: float) -> int:
    n = 0
    folder = home / "explorer" / "out"
    for f in sorted(folder.glob("*.jsonl")) if folder.is_dir() else []:
        for rec in read_jsonl(f):
            at = rec.get("found_at")
            if isinstance(at, (int, float)) and a <= at < b:
                n += 1
    return n


def _publication_delay(main: sqlite3.Connection | None, a: float, b: float) -> dict:
    rows = _all(main, "SELECT first_seen_at, published_at FROM items WHERE source='explorer' AND published_at IS NOT NULL "
                      "AND first_seen_at>=? AND first_seen_at<?", (a, b))
    delays = [fs - pub for fs, pub in rows if fs >= pub]
    out: dict = {"n": len(delays), "left_out": len(rows) - len(delays), "median_s": None}
    if delays:
        out["median_s"] = statistics.median(delays)
    return out


def _waiting(fr: sqlite3.Connection | None, now: float) -> dict:
    n, sites, oldest = (_all(fr, "SELECT COUNT(*), COUNT(DISTINCT site), MIN(added_at) FROM explorer_frontier WHERE status='queued'")
                        or [(0, 0, None)])[0]
    return {"urls": n, "sites": sites, "oldest_age_s": None if oldest is None else max(0.0, now - oldest)}


def _held(fr: sqlite3.Connection | None, since: float) -> dict[str, dict]:
    """URLs that will not be fetched because their site was stopped in the window (a stop drops the site's queue), by the
    code of the stop reason."""
    out: dict[str, dict] = {}
    for reason, urls, sites in _all(fr, "SELECT s.status_reason, COUNT(f.url), COUNT(DISTINCT s.site) FROM explorer_sites s "
                                        "LEFT JOIN explorer_frontier f ON f.site=s.site AND f.status IN ('dropped', 'queued') "
                                        "WHERE s.status != 'open' AND COALESCE(s.status_at, 0) >= ? GROUP BY s.status_reason", (since,)):
        code = stopcodes.code_of(reason) or "unknown"
        d = out.setdefault(code, {"urls": 0, "sites": 0})
        d["urls"] += urls
        d["sites"] += sites
    return out


def _lost_cycles(beats: list[dict], a: float, b: float) -> dict[str, int]:
    """Explorer cycles that were due, not excused and did not work, by the code they gave."""
    out: dict[str, int] = {}
    for x in beats:
        if x["who"] == "explorer" and a <= x["at"] < b and x.get("due") and not x.get("worked") \
                and x.get("awake") is not False and x.get("online") is not False:
            c = x.get("why") or "unknown"
            out[c] = out.get(c, 0) + 1
    return out


def _budget(home: Path) -> int:
    try:
        from .policy import Policy
        v = Policy.load(home).get("explorer", "daily_bytes", default=DEFAULT_DAILY_BYTES)
        return int(v)
    except Exception:  # noqa: BLE001 — a policy this build cannot read must not stop the score; the shipped default stands
        return DEFAULT_DAILY_BYTES


# -- one measure over [a, b) -----------------------------------------------------------------------------------------------
def measure(home: Path, a: float, b: float, now: float, *, days: float, beats: list[dict] | None = None,
            point_in_time: bool = False) -> dict:
    """The score of the span ``a`` to ``b`` (``b`` at most ``now``). ``point_in_time`` adds what is only known as of now."""
    b = min(b, now + 1e-6)
    fr = _open(home / "explorer" / EXPLORER_DB)
    main = _open(home / "ninshubur.db")
    try:
        pages = (_all(fr, "SELECT COUNT(*) FROM explorer_frontier WHERE fetched_at>=? AND fetched_at<?", (a, b)) or [(0,)])[0][0]
        worked_days = sorted({r[0] for r in _all(fr, "SELECT DISTINCT date(fetched_at, 'unixepoch') FROM explorer_frontier "
                                                     "WHERE fetched_at>=? AND fetched_at<?", (a, b))})
        streams = {"explorer": _fetch_stream(fr, a, b), "daemon": _fetch_stream(main, a, b)}
        records = _records(home, a, b)
        delay = _publication_delay(main, a, b)
        waiting = _waiting(fr, now) if point_in_time else None
        held = _held(fr, a) if point_in_time else {}
    finally:
        for c in (fr, main):
            if c is not None:
                c.close()
    beats = heartbeat.read(home, a, b) if beats is None else [x for x in beats if a <= x["at"] <= b]
    up = uptime.compute(beats, b, max((b - a) / DAY, 1e-9))
    span_days = (b - a) / DAY
    return {
        "from": day_of(a), "to": day_of(max(a, b - 1)), "days": days, "span_days": span_days,
        "pages": pages, "pages_budget": int(PAGES_PER_RUN * 24 * days), "days_worked": len(worked_days),
        "bytes": streams["explorer"]["bytes"], "bytes_budget": int(_budget(home) * days),
        "requests": {k: _interval(sum(v["lost"].values()), v["requests"]) for k, v in streams.items()},
        "losses": [{"stream": k, "cause": c, "class": _class_of(c)[0], "where": _class_of(c)[1], **_interval(n, v["requests"])}
                   for k, v in streams.items() for c, n in sorted(v["lost"].items(), key=lambda kv: (-kv[1], kv[0]))],
        "uptime": {w: {"share": s.share, "n": s.n, "worked": s.worked, "lost": s.lost} for w, s in up.streams.items()},
        "uptime_excused_h": round(up.excused_h, 2),
        "cycles_lost": _lost_cycles(beats, a, b),
        "records": records, "records_per_100_pages": None if not pages else records * 100.0 / pages,
        "publication_to_stored": delay,
        "waiting": waiting, "held": held,
    }


# -- the stored rows -------------------------------------------------------------------------------------------------------
def store_path(home: Path) -> Path:
    return home / STORE


def stored(home: Path) -> dict[str, dict]:
    return {r["day"]: r for r in read_jsonl(store_path(home)) if isinstance(r, dict) and isinstance(r.get("day"), str)}


def daily_row(home: Path, day: str, now: float, beats: list[dict] | None = None, *, current: bool = False) -> dict:
    a = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC).timestamp()
    m = measure(home, a, a + DAY, now, days=1, beats=beats, point_in_time=current)
    return {"day": day, "partial": now < a + DAY, **{k: v for k, v in m.items() if k not in ("from", "to", "days", "span_days")}}


def store_today(home: Path, now: float) -> dict:
    """Write (or replace) today's row: one row a day, whatever the number of runs."""
    row = daily_row(home, day_of(now), now, current=True)
    row["at"] = now
    rows = stored(home)
    rows[row["day"]] = row
    keep = [rows[d] for d in sorted(rows)][-KEEP_ROWS:]
    write_private(store_path(home), "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in keep))
    if os.name == "posix":
        try:
            os.chmod(store_path(home).parent, 0o700)
        except OSError:
            pass
    return row


def summary(home: Path, now: float, days: int) -> dict:
    """The score of the last ``days`` UTC days, with a row per day (computed from the data; a past day's URLs waiting
    come from its stored row, when there is one)."""
    names = window_days(now, days)
    a = datetime.strptime(names[0], "%Y-%m-%d").replace(tzinfo=UTC).timestamp()
    beats = heartbeat.read(home, a, now)
    whole = measure(home, a, now, now, days=days, beats=beats, point_in_time=True)
    old = stored(home)
    rows = []
    for d in names:
        r = daily_row(home, d, now, beats, current=(d == names[-1]))
        if r["waiting"] is None and d in old:
            r["waiting"] = old[d].get("waiting")
        rows.append(r)
    whole["rows"] = rows
    whole["day_names"] = names
    return whole


# -- the loss list ---------------------------------------------------------------------------------------------------------
def losses(home: Path, now: float, days: int, s: dict | None = None) -> dict:
    """Causes ranked by cost (``COST_UNIT``), biggest first; ties by the cause's name, so the order is the same every time."""
    s = summary(home, now, days) if s is None else s
    causes: dict[tuple[str, str], dict] = {}

    def entry(stream: str, cause: str) -> dict:
        klass, where = _class_of(cause)
        return causes.setdefault((stream, cause), {
            "cause": cause, "stream": stream, "class": klass, "where": where, "requests_lost": 0, "requests": 0,
            "share": None, "lo": None, "hi": None, "cycles_lost": 0, "cycles": 0, "urls_held": 0, "sites_held": 0, "cost": 0})

    for x in s["losses"]:
        e = entry(x["stream"], x["cause"])
        e.update(requests_lost=x["k"], requests=x["n"], share=x["share"], lo=x["lo"], hi=x["hi"])
    cycles_n = s["uptime"].get("explorer", {}).get("n", 0)
    reasoned = 0
    for code, k in s["cycles_lost"].items():
        e = entry("explorer", code)
        e.update(cycles_lost=k, cycles=cycles_n)
        reasoned += k
    silent = s["uptime"].get("explorer", {}).get("lost", 0) - reasoned
    if silent > 0:
        entry("explorer", "no_heartbeat").update(cycles_lost=silent, cycles=cycles_n)  # a stretch with no beat: not a stop code
    for code, h in s["held"].items():
        entry("explorer", code).update(urls_held=h["urls"], sites_held=h["sites"])
    out = []
    for e in causes.values():
        e["cost"] = e["requests_lost"] + e["cycles_lost"] * PAGES_PER_RUN + e["urls_held"]
        if e["cycles_lost"] and e["cycles"]:
            e["cycle_share"] = _interval(e["cycles_lost"], e["cycles"])
        if e["cost"] > 0:
            out.append(e)
    out.sort(key=lambda e: (-e["cost"], e["cause"], e["stream"]))
    return {"days": days, "from": s["day_names"][0], "to": s["day_names"][-1], "cost": COST_UNIT, "min_n": MIN_N, "causes": out,
            "pages": s["pages"], "requests": {k: v["n"] for k, v in s["requests"].items()}}


# -- text ------------------------------------------------------------------------------------------------------------------
def pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def share_text(i: dict) -> str:
    if not i["n"]:
        return "no requests (n=0)"
    base = f"{i['k']:,} of {i['n']:,} ({pct(i['share'])}"
    return base + (f", 95% interval {pct(i['lo'])} to {pct(i['hi'])})" if i["lo"] is not None else f"; n under {MIN_N}, no interval)")


def age_text(s: float | None) -> str:
    if s is None:
        return "no URL waiting"
    return f"{s / DAY:.1f} days" if s >= DAY else f"{s / 3600:.1f} hours"


def lines(s: dict) -> list[str]:
    days = s["days"]
    out = [f"score, last {days} day{'s' if days != 1 else ''} ({s['day_names'][0]} to {s['day_names'][-1]}, UTC), counts with their n"]
    out.append(f"  pages read        {s['pages']:,} in {days} days ({s['pages'] / days:.1f} a day; the timer's ceiling is "
               f"{s['pages_budget'] // days} a day)")
    out.append(f"  days worked       {s['days_worked']} of {days} (days with at least one page read)")
    out.append(f"  bytes read        {s['bytes']:,} of {s['bytes_budget']:,} budgeted for the window")
    for who in ("explorer", "daemon"):
        r = s["requests"][who]
        out.append(f"  requests lost     {who}: " + (share_text(r) if r["n"] else "no requests in this window (n=0)"))
    for x in s["losses"]:
        if x["k"]:
            out.append(f"    {x['stream']}/{x['cause']}: {share_text(x)}")
    w = s["waiting"] or {"urls": 0, "sites": 0, "oldest_age_s": None}
    out.append(f"  URLs waiting      {w['urls']:,} on {w['sites']:,} sites; oldest {age_text(w['oldest_age_s'])}")
    rp = s["records_per_100_pages"]
    out.append(f"  records           {s['records']:,} written, " + (f"{rp:.1f} per 100 pages (n={s['pages']:,} pages)" if rp is not None
                                                                   else "no pages, so no rate (n=0)"))
    d = s["publication_to_stored"]
    out.append("  publication to stored  " + (f"median {age_text(d['median_s'])} (n={d['n']:,}, {d['left_out']} left out: published after first seen)"
                                              if d["n"] else f"not recorded: no explorer item with a publication time (n=0, {d['left_out']} left out)"))
    for who in heartbeat.WHO:
        u = s["uptime"].get(who)
        out.append(f"  uptime {who:<9} " + (f"{u['share'] * 100:.1f}% worked {u['worked']} of {u['n']} due cycles (n={u['n']})"
                                            if u and u["share"] is not None else "no due cycle counted (n=0)"))
    return out


def table(s: dict) -> list[str]:
    """One line a day."""
    out = ["  day         pages  requests lost (explorer)   records  waiting"]
    for r in s["rows"]:
        q = r["requests"]["explorer"]
        w = r.get("waiting")
        out.append(f"  {r['day']}  {r['pages']:5d}  {q['k']:>4} of {q['n']:<5} {pct(q['share']):>7}   {r['records']:7d}  "
                   + (f"{w['urls']:,}" if w else "n/a") + ("  (partial day)" if r["partial"] else ""))
    return out


def loss_lines(rep: dict) -> list[str]:
    out = [f"losses, last {rep['days']} days ({rep['from']} to {rep['to']}, UTC), ranked by cost",
           f"  cost = {rep['cost']}"]
    if not rep["causes"]:
        out.append(f"  nothing lost in this window (n={rep['requests']['explorer']} explorer requests, "
                   f"{rep['requests']['daemon']} daemon requests)")
        return out
    for i, e in enumerate(rep["causes"], 1):
        parts = []
        if e["requests_lost"]:
            parts.append(f"requests {e['requests_lost']:,} of {e['requests']:,} ({pct(e['share'])}"
                         + (f", 95% {pct(e['lo'])} to {pct(e['hi'])})" if e["lo"] is not None else f"; n under {rep['min_n']}, no interval)"))
        if e["cycles_lost"]:
            parts.append(f"runs lost {e['cycles_lost']:,} of {e['cycles']:,}")
        if e["urls_held"]:
            parts.append(f"{e['urls_held']:,} URLs held on {e['sites_held']:,} sites")
        out.append(f"  {i}. {e['cause']} [{e['stream']}, {e['class']}] cost {e['cost']:,}: " + "; ".join(parts))
    return out


# -- the page's route --------------------------------------------------------------------------------------------------------
PAGE_DAYS = (7, 14, 30)


def route(site, request) -> tuple[int, dict]:
    """``GET /api/score?days=7|14|30``: the summary with its daily rows, and the loss ranking. Counts and codes only, no URL;
    only for the page itself (its token, no foreign Origin). It reads and stores nothing."""
    from urllib.parse import parse_qs, urlsplit

    from .tryit import _guard_get
    if (bad := _guard_get(request)) is not None:
        return bad
    raw = (parse_qs(urlsplit(request.path).query).get("days") or ["7"])[0]
    if not raw.isdigit() or int(raw) not in PAGE_DAYS:
        return 422, {"error": "days is 7, 14 or 30"}
    now = site.now() if callable(getattr(site, "now", None)) else time.time()
    s = summary(site.home, now, int(raw))
    return 200, {"generated_at": now, "days": int(raw), "choices": list(PAGE_DAYS), "summary": s,
                 "losses": losses(site.home, now, int(raw), s)}


def register() -> None:
    """Add the Performance tab's route and script to the page (called by web.py once its registries exist)."""
    from .web import GET_ROUTES, JS, STATIC
    GET_ROUTES.setdefault("/api/score", route)
    STATIC.setdefault("/static/score.js", ("score.js", JS))
