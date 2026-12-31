# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur score``: how the crawler performed, as numbers with their n, read from its own data folder.

Nothing here is a judgement: every count says of how many, and every share of requests or cycles carries its Wilson 95%
interval (``stats.wilson``), or says that n is too small for one (under ``MIN_N``).

Where the numbers come from, all read-only:

* **pages**: rows of the explorer's ``explorer_frontier`` with status ``fetched`` and a ``fetched_at`` in the window (a
  ``failed`` row has a ``fetched_at`` too, but brought no page); **days worked**: UTC days with at least one page;
  **URLs waiting**: rows still ``queued``, as of now (a point in time, so a past day has one only when
  ``ninshubur score`` stored a row that day);
* **requests and losses**: rows of ``fetches`` (the explorer's own database and the main one). A request is lost when it
  has an ``error`` (a refusal or detector code, or an exception class) or an HTTP status of 400 or more; the cause is
  that code, named by ``stopcodes`` where the table has it;
  the explorer's soft-404 probes (``PROBE_PATH``) are not requests: they are counted on their own line, ``probes``, and cost no pages;
  nor are its requests that failed as a run found this machine offline (no answer, a transport cause, and the run's beat
  said ``online: false`` within ``OFFLINE_WITHIN_S``): the cycle charged no site for them, and they are counted as ``offline_requests``;
* **bytes** against the explorer's ``daily_bytes`` budget, **pages** against the timer's ceiling (``PAGES_PER_RUN`` a
  run, one run an hour);
* **uptime**: ``uptime.py``, from the heartbeats; the cycles missed between two beats are lost on the days they fell due,
  so a day after a dead stretch is not 100%, and the days add up to their window. Time the machine was off or asleep is
  excused on both sides of a midnight;
* **records per 100 pages**: lines in ``explorer/out/*.jsonl`` written in the window, over pages in the window; the
  hand-off keeps ``handoff.KEEP_DAYS`` days of files, so an older day has no records count and the rate covers only the
  kept days;
* **publication to stored**: for items of the source ``explorer`` that carry a publication time, the median of
  ``first_seen_at - published_at`` (items whose publication time is later than they were first seen are left out and
  counted); with none, the line says so.

``ninshubur score`` stores today's row in ``<data home>/score/daily.jsonl`` (one row a day; running it again replaces that
day's row, so it is idempotent). ``losses`` ranks what went wrong by its cost; ``docs/USAGE.md`` section 8f says what each
number means.
"""
from __future__ import annotations

import bisect
import contextlib
import json
import os
import sqlite3
import statistics
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

from . import heartbeat, stopcodes, uptime
from .db import connect_readonly
from .explorer.handoff import KEEP_DAYS as RECORD_KEEP_DAYS
from .explorer.store import DB_NAME as EXPLORER_DB
from .home import not_utf8
from .logs import read_jsonl
from .stats import wilson

MIN_N = 20             # under this many requests or cycles a share gets no interval: Wilson is defined, but says too little
PAGES_PER_RUN = 20     # `explore run --limit` default; the timer fires hourly (heartbeat.EXPLORER_PERIOD_S)
DEFAULT_DAILY_BYTES = 50_000_000
DAY = 86400.0
STORE = "score/daily.jsonl"
KEEP_ROWS = 400
REPLACE_TRIES = 50 if sys.platform == "win32" else 1  # Windows refuses to replace a file that another writer or reader has open this instant
COST_UNIT = ("pages lost: requests (explorer or daemon) that brought no page, plus explorer runs lost before any request "
             f"times the pages a run may read ({PAGES_PER_RUN}, an upper bound), plus URLs dropped for good when a site was "
             "stopped for that cause (an environment stop gives its URLs back when the site reopens, so those are not counted)")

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
class Unreadable(Exception):
    """A database that is there and gives no answer. Its text is the line to show: nothing was counted, nothing stored."""


def _unreadable(name: str, e: Exception) -> Unreadable:
    why = (getattr(e, "strerror", None) or str(e) or type(e).__name__).splitlines()[0]
    return Unreadable(f"{name} database could not be read ({why}); no score was made or stored")


class _Db(NamedTuple):
    """A database by the name a person knows it by; ``conn`` is None when there is no file yet."""
    name: str
    conn: sqlite3.Connection | None


def _open(path: Path, name: str) -> _Db:
    """Raises ``Unreadable`` for a file that is there and cannot be opened. An empty file is one of these: SQLite would
    take it for a new database, and the day would be stored as zeros."""
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return _Db(name, None)
    except OSError as e:
        raise _unreadable(name, e) from e
    try:
        if not path.stat().st_size:
            raise sqlite3.DatabaseError("the file is empty")
        return _Db(name, connect_readonly(path=path))
    except (sqlite3.Error, OSError) as e:
        raise _unreadable(name, e) from e


def _all(db: _Db, sql: str, params: tuple = ()) -> list[tuple]:
    """The rows; none when there is no file or no such table yet. Raises ``Unreadable`` for any other error, because "could
    not be read" must never look like a day with nothing in it."""
    if db.conn is None:
        return []
    try:
        return [tuple(r) for r in db.conn.execute(sql, params)]
    except sqlite3.Error as e:
        if str(e).startswith("no such table"):
            return []
        raise _unreadable(db.name, e) from e


def _interval(k: int, n: int) -> dict:
    out: dict = {"n": n, "k": k, "share": None, "lo": None, "hi": None}
    if n > 0:
        out["share"] = k / n
        if n >= MIN_N:
            out["lo"], out["hi"] = wilson(k, n)
    return out


REFUSED = "refused:"  # the fetcher writes a gate's refusal as ``refused:<code>`` (fetch.py); each code is its own cause


def _cause(error: str | None, status: int | None) -> str:
    first = (error or "").split(",")[0].strip()
    if first.startswith(REFUSED):
        sub = stopcodes.code_of(first[len(REFUSED):])
        return REFUSED + sub if sub else "refused"
    code = stopcodes.code_of(first) if first else ""
    return code or (f"http_{status}" if status else "unknown")


def _class_of(code: str) -> tuple[str, str]:
    if code.startswith(REFUSED):
        code = code[len(REFUSED):]
    row = stopcodes.TABLE.get(code)
    if row:
        return row.cls, row.where
    return (stopcodes.ENVIRONMENT, "") if code in stopcodes.ENV_CAUSES else ("none", "")


PROBE_PATH = "/ninshubur-probe-"  # the soft-404 probe's path up to its random part (explorer/gate.py builds it; a test holds the two together)


def is_probe(url: str) -> bool:
    """A fetch of the explorer's soft-404 probe: the URL's path (not its host or query) starts with ``PROBE_PATH``."""
    return urlsplit(url).path.startswith(PROBE_PATH)


def _probe_summary(rows: list[tuple]) -> dict:
    """Probes asked, by what came back: a 404 is the answer a site with real 404s gives (the good one); a 2xx or 3xx stops
    the site and is counted as ``soft_404`` from the frontier; the rest is by cause (``http_429``, a timeout, a refusal).
    The gate judges a probe by its status alone, so a 404 or a 200 whose page was over the probe's 64 kB is still that answer."""
    out: dict = {"n": len(rows), "not_found": 0, "answered": 0, "other": {}}
    for status, error in rows:
        if status == 404:
            out["not_found"] += 1
        elif status == 200 or (not error and status is not None and status < 400):
            out["answered"] += 1
        else:
            c = _cause(error, status)
            out["other"][c] = out["other"].get(c, 0) + 1
    out["other"] = dict(sorted(out["other"].items(), key=lambda kv: (-kv[1], kv[0])))
    return out


OFFLINE_WITHIN_S = 60.0  # a run that finds the machine offline ends and beats right after the request that failed (0.2 s at most, n=33, 12 to 18 Dec)


def _offline_times(beats: list[dict]) -> list[float]:
    """When the explorer's runs ended offline (their beats say ``online: false``), oldest first."""
    return sorted(x["at"] for x in beats if x["who"] == "explorer" and x.get("online") is False)


def _offline_rows(page: list[tuple], offline_at: list[float]) -> set[int]:
    """Which requests (indexes into ``page``) this machine could not send: no answer came back, the cause is a transport
    fault (``ENV_CAUSES``; a robots.txt that did not answer is written as a refusal and is one too) and the run ended
    offline within ``OFFLINE_WITHIN_S`` after it. A cycle ends on the first request that finds the machine offline, so each
    offline run takes out one request, the last before its beat: an earlier one was asked while the machine was online.
    The cycle counted nothing against the site, so neither does the score."""
    last: dict[float, tuple[float, int]] = {}
    for i, (_url, status, _by, error, ts) in enumerate(page):
        cause = _cause(error, status)
        if status or cause.removeprefix(REFUSED) not in stopcodes.ENV_CAUSES:
            continue
        j = bisect.bisect_left(offline_at, ts)
        if j < len(offline_at) and offline_at[j] - ts <= OFFLINE_WITHIN_S and (offline_at[j] not in last or ts >= last[offline_at[j]][0]):
            last[offline_at[j]] = (ts, i)
    return {i for _ts, i in last.values()}


def _fetch_stream(db: _Db, a: float, b: float, *, probes: bool = False,
                  offline_at: list[float] | None = None) -> dict:
    """Requests in [a, b) and the lost ones by cause, with the bytes read. ``probes`` (the explorer's stream): its soft-404
    probes are not requests; they leave the counts, the bytes and the losses and come back under ``probes``. So do its
    requests made while this machine was offline (``offline_at``, ``_offline_rows``), which come back under ``offline``."""
    if probes:
        rows = _all(db, "SELECT url, status, bytes, error, ts FROM fetches WHERE ts>=? AND ts<?", (a, b))
        asked = [(st, er) for url, st, _by, er, _ts in rows if is_probe(url)]
        page = [r for r in rows if not is_probe(r[0])]
        offline = _offline_rows(page, offline_at or [])
        sent = [r for i, r in enumerate(page) if i not in offline]
        lost: dict[str, int] = {}
        for _url, status, _by, error, _ts in sent:
            if (error or "") != "" or (status or 0) >= 400:
                c = _cause(error, status)
                lost[c] = lost.get(c, 0) + 1
        return {"requests": len(sent), "bytes": sum(r[2] or 0 for r in sent), "lost": lost, "probes": _probe_summary(asked),
                "offline": len(page) - len(sent)}
    n, nbytes = (_all(db, "SELECT COUNT(*), COALESCE(SUM(bytes), 0) FROM fetches WHERE ts>=? AND ts<?", (a, b)) or [(0, 0)])[0]
    lost = {}
    for error, status, k in _all(db, f"SELECT error, status, COUNT(*) FROM fetches WHERE ts>=? AND ts<? AND ({_ERRORED}) GROUP BY 1, 2", (a, b)):  # noqa: S608 — constant fragment; values go as parameters
        c = _cause(error, status)
        lost[c] = lost.get(c, 0) + k
    return {"requests": n, "bytes": int(nbytes), "lost": lost}


def record_times(home: Path) -> list[float]:
    """The ``found_at`` of every record line the hand-off still keeps (read once per summary, not once per day)."""
    out: list[float] = []
    folder = home / "explorer" / "out"
    for f in sorted(folder.glob("*.jsonl")) if folder.is_dir() else []:
        for rec in read_jsonl(f):
            at = rec.get("found_at")
            if isinstance(at, (int, float)):
                out.append(float(at))
    return out


def records_from(now: float) -> float:
    """The start of the oldest UTC day whose hand-off file is still kept; records before it are pruned, not absent."""
    return day_start(now) - (RECORD_KEEP_DAYS - 1) * DAY


def _publication_delay(main: _Db, a: float, b: float) -> dict:
    rows = _all(main, "SELECT first_seen_at, published_at FROM items WHERE source='explorer' AND published_at IS NOT NULL "
                      "AND first_seen_at>=? AND first_seen_at<?", (a, b))
    delays = [fs - pub for fs, pub in rows if fs >= pub]
    out: dict = {"n": len(delays), "left_out": len(rows) - len(delays), "median_s": None}
    if delays:
        out["median_s"] = statistics.median(delays)
    return out


def _waiting(fr: _Db, now: float) -> dict:
    n, sites, oldest = (_all(fr, "SELECT COUNT(*), COUNT(DISTINCT site), MIN(added_at) FROM explorer_frontier WHERE status='queued'")
                        or [(0, 0, None)])[0]
    return {"urls": n, "sites": sites, "oldest_age_s": None if oldest is None else max(0.0, now - oldest)}


def _held(fr: _Db, since: float) -> dict[str, dict]:
    """URLs dropped because their site was stopped in the window (a stop drops the site's queue), by the code of the stop
    reason. Only ``dropped`` rows: a ``queued`` one is already in "URLs waiting". An environment stop
    may give them back to the queue (``stopcodes._reopen``): delayed, not lost. ``back`` counts those:
    a site whose probes got no answer reopens only when the last one met a transport fault (``stopcodes.resume_sites``)."""
    out: dict[str, dict] = {}
    for reason, urls, sites in _all(fr, "SELECT s.status_reason, COUNT(f.url), COUNT(DISTINCT s.site) FROM explorer_sites s "
                                        "LEFT JOIN explorer_frontier f ON f.site=s.site AND f.status='dropped' "
                                        "WHERE s.status != 'open' AND COALESCE(s.status_at, 0) >= ? GROUP BY s.status_reason", (since,)):
        code = stopcodes.code_of(reason) or "unknown"
        d = out.setdefault(code, {"urls": 0, "sites": 0, "back": 0})
        d["urls"] += urls
        d["sites"] += sites
        if _class_of(code)[0] == stopcodes.ENVIRONMENT and (code != "probe_no_answer" or stopcodes.cause_of(reason) in stopcodes.ENV_CAUSES):
            d["back"] += urls
    return out


def _lost_beats(beats: list[dict], a: float, b: float) -> list[tuple[dict, float]]:
    """Explorer beats in [a, b) that were due, not excused and did not work, each with the time the run could have
    started (the previous explorer beat, at most one period back)."""
    out, prev = [], None
    for x in sorted((x for x in beats if x["who"] == "explorer"), key=lambda r: r["at"]):
        if a <= x["at"] < b and x.get("due") and not x.get("worked") \
                and x.get("awake") is not False and x.get("online") is not False:
            start = x["at"] - float(x.get("period_s") or heartbeat.EXPLORER_PERIOD_S)
            out.append((x, max(start, prev["at"]) if prev else start))
        prev = x
    return out


def _lost_cycles(lost: list[tuple[dict, float]], fetch_times: list[float] | None = None) -> dict[str, int]:
    """The lost runs by the code they gave; with ``fetch_times``, only the runs that made no request (a run whose
    requests all failed is already counted, request by request, under their own causes)."""
    out: dict[str, int] = {}
    for x, start in lost:
        if fetch_times is not None and any(start < t <= x["at"] for t in fetch_times):
            continue
        c = x.get("why") or "unknown"
        out[c] = out.get(c, 0) + 1
    return out


def _away(beats: list[dict], now: float) -> dict[str, list[tuple[float, float]]]:
    """What the beats excuse for each stream (``heartbeat.excused``). The explorer's holds all of it: the daemon's, and the hours
    before its own offline runs."""
    return {who: heartbeat.excused(beats, now, who) for who in heartbeat.WHO}


def _day_uptime(beats: list[dict], a: float, b: float, now: float | None = None,
                away: dict[str, list[tuple[float, float]]] | None = None) -> tuple[dict, float]:
    """Uptime of [a, b) by stream, and the excused hours in it. ``beats`` (oldest first) reach from before ``a`` up to
    ``now`` (default ``b``), also past ``b``: only the beat after a night says that the machine was off or asleep in it.
    ``away`` is ``_away`` of them, when the caller has it. The cycles missed between two beats are lost in the
    span they fell due in (``uptime.lost_within``), so days add up to their window. A stream with no beat before ``a``
    counts from its first beat in the span and says so (``since``); one with no beat and no lost cycle in it is left out."""
    now = b if now is None else now
    beats = [x for x in beats if x["at"] <= now]
    away = _away(beats, now) if away is None else away
    out: dict[str, dict] = {}
    for who in heartbeat.WHO:
        mine = [x for x in beats if x["who"] == who]
        if not mine:
            continue
        count = {"worked": 0, "lost": 0, "idle": 0, "excused": 0}
        inside = [x for x in mine if a <= x["at"] < b]
        for x in inside:
            count[uptime.kind_of(x)] += 1
        gaps = sum(uptime.lost_within(away[who], x, after, now, a, b) for x, after in zip(mine, [*mine[1:], None], strict=True))
        if not inside and not gaps:
            continue
        lost = count["lost"] + gaps
        n = count["worked"] + lost
        first = mine[0]
        out[who] = {"share": count["worked"] / n if n else None, "n": n, "worked": count["worked"], "lost": lost,
                    "since": first["at"] if first["at"] > a + float(first["period_s"]) else None}
    start = max(a, beats[0]["at"]) if beats else b
    return out, sum(max(0.0, min(z, b, now) - max(s, start)) for s, z in away["explorer"]) / 3600


def _budget(home: Path) -> int:
    try:
        from .policy import Policy
        v = Policy.load(home).get("explorer", "daily_bytes", default=DEFAULT_DAILY_BYTES)
        return int(v)
    except Exception:  # noqa: BLE001 — a policy this build cannot read must not stop the score; the shipped default stands
        return DEFAULT_DAILY_BYTES


# -- one measure over [a, b) -----------------------------------------------------------------------------------------------
PAGES_SQL = "FROM explorer_frontier WHERE status='fetched' AND fetched_at>=? AND fetched_at<?"


def read_beats(home: Path, a: float, now: float) -> list[dict]:
    """The beats from ``a`` to ``now``, with the ones before ``a`` that the heartbeat folder still keeps: a day's uptime
    needs the last beat before it and the first one after it."""
    return heartbeat.read(home, a - heartbeat.KEEP_DAYS * DAY, now)


def measure(home: Path, a: float, b: float, now: float, *, days: float, beats: list[dict] | None = None,
            point_in_time: bool = False, record_at: list[float] | None = None,
            away: dict[str, list[tuple[float, float]]] | None = None) -> dict:
    """The score of the span ``a`` to ``b`` (``b`` at most ``now``). ``point_in_time`` adds what is only known as of now.
    ``beats`` reach back before ``a`` and on to ``now`` (``read_beats``); ``record_at`` is ``record_times(home)`` and ``away``
    is ``_away`` of the beats, each worked out once. Raises ``Unreadable`` for a database it cannot read."""
    b = min(b, now + 1e-6)
    kept = records_from(now)
    beats = read_beats(home, a, now) if beats is None else beats
    offline_at = _offline_times(beats)  # read past ``b``: the beat of a run that went offline comes after its request
    fr = main = None
    try:
        fr = _open(home / "explorer" / EXPLORER_DB, "the explorer's")
        main = _open(home / "ninshubur.db", "the main")
        pages = (_all(fr, f"SELECT COUNT(*) {PAGES_SQL}", (a, b)) or [(0,)])[0][0]  # noqa: S608 — constant fragment
        worked_days = sorted({r[0] for r in _all(fr, f"SELECT DISTINCT date(fetched_at, 'unixepoch') {PAGES_SQL}", (a, b))})  # noqa: S608
        rec_a = max(a, kept)
        if rec_a >= b:
            pages_kept = 0
        elif rec_a == a:
            pages_kept = pages
        else:
            pages_kept = (_all(fr, f"SELECT COUNT(*) {PAGES_SQL}", (rec_a, b)) or [(0,)])[0][0]  # noqa: S608
        streams = {"explorer": _fetch_stream(fr, a, b, probes=True, offline_at=offline_at), "daemon": _fetch_stream(main, a, b)}
        fetch_times = [r[0] for r in _all(fr, "SELECT ts, url FROM fetches WHERE ts>? AND ts<?", (a - heartbeat.EXPLORER_PERIOD_S, b)) if not is_probe(r[1])]
        delay = _publication_delay(main, a, b)
        waiting = _waiting(fr, now) if point_in_time else None
        held = _held(fr, a) if point_in_time else {}
    finally:
        for db in (fr, main):
            if db is not None and db.conn is not None:
                db.conn.close()
    record_at = record_times(home) if record_at is None else record_at
    records = sum(1 for t in record_at if rec_a <= t < b) if rec_a < b else None
    up, excused_h = _day_uptime(beats, a, b, now, away)
    lost = _lost_beats(beats, a, b)
    span_days = (b - a) / DAY
    return {
        "from": day_of(a), "to": day_of(max(a, b - 1)), "days": days, "span_days": span_days,
        "pages": pages, "pages_budget": int(PAGES_PER_RUN * 24 * days), "days_worked": len(worked_days),
        "bytes": streams["explorer"]["bytes"], "bytes_budget": int(_budget(home) * days),
        "requests": {k: _interval(sum(v["lost"].values()), v["requests"]) for k, v in streams.items()},
        "losses": [{"stream": k, "cause": c, "class": _class_of(c)[0], "where": _class_of(c)[1], **_interval(n, v["requests"])}
                   for k, v in streams.items() for c, n in sorted(v["lost"].items(), key=lambda kv: (-kv[1], kv[0]))],
        "probes": streams["explorer"]["probes"], "offline_requests": streams["explorer"]["offline"],
        "uptime": up,
        "uptime_excused_h": round(excused_h, 2),
        "cycles_lost": _lost_cycles(lost), "cycles_lost_before_a_request": _lost_cycles(lost, fetch_times),
        "records": records, "records_from": day_of(rec_a) if rec_a < b else None,
        "records_per_100_pages": None if records is None or not pages_kept else records * 100.0 / pages_kept,
        "records_pages": pages_kept,
        "publication_to_stored": delay,
        "waiting": waiting, "held": held,
    }


# -- the stored rows -------------------------------------------------------------------------------------------------------
def store_path(home: Path) -> Path:
    return home / STORE


def stored(home: Path) -> dict[str, dict]:
    return {r["day"]: r for r in read_jsonl(store_path(home)) if isinstance(r, dict) and isinstance(r.get("day"), str)}


def daily_row(home: Path, day: str, now: float, beats: list[dict] | None = None, *, current: bool = False,
              record_at: list[float] | None = None, away: dict[str, list[tuple[float, float]]] | None = None) -> dict:
    a = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC).timestamp()
    m = measure(home, a, a + DAY, now, days=1, beats=beats, point_in_time=current, record_at=record_at, away=away)
    return {"day": day, "partial": now < a + DAY, **{k: v for k, v in m.items() if k not in ("from", "to", "days", "span_days")}}


@contextlib.contextmanager
def _locked(path: Path):
    """One writer at a time for ``path`` (the morning timer and a hand-run ``ninshubur score`` can meet): an exclusive
    ``flock`` on a lock file beside it where the platform has one; elsewhere the unique temp file below still keeps
    every write whole, and ``_replace`` waits out a refused replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl
    except ImportError:  # Windows: no flock
        yield
        return
    fd = os.open(path.with_name(path.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _replace(tmp: str, path: Path) -> None:
    """``os.replace``; on Windows, which answers "access denied" while another thread or process has the target open, a few
    more tries 20 ms apart (about a second in all) before the error is let through."""
    for left in range(REPLACE_TRIES - 1, -1, -1):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if not left:
                raise
            time.sleep(0.02)


def _write_whole(path: Path, text: str) -> None:
    """Write through a temp file of its own (a fixed temp name lets two writers tear each other's file), 0600, then
    replace."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        _replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


class HistoryUnreadable(Exception):
    """The stored rows are in another encoding; the message says what is wrong and the way out."""


def _read_whole(path: Path) -> bytes:
    """The file's bytes, none when there is no file; tried again as in ``_replace`` while Windows refuses to open a file that
    another writer is replacing."""
    for left in range(REPLACE_TRIES - 1, -1, -1):
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return b""
        except PermissionError:
            if not left:
                raise
            time.sleep(0.02)
    return b""


def _history(path: Path) -> dict[str, dict]:
    """``stored`` for the writer, which keeps only what it read. So a file that cannot be read, is not plain UTF-8, or in
    which no line is a row, raises instead of reading as empty; a line that was cut off is still skipped."""
    data = _read_whole(path)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise HistoryUnreadable(not_utf8(e)) from None
    if text.startswith("\ufeff"):
        raise HistoryUnreadable("it starts with a byte order mark. Save the file again as UTF-8 without one")
    rows = {}
    for line in text.split("\n"):
        with contextlib.suppress(ValueError):
            r = json.loads(line)
            if isinstance(r, dict) and isinstance(r.get("day"), str):
                rows[r["day"]] = r
    if text.strip() and not rows:
        raise HistoryUnreadable("no line of it can be read. Save the file again as UTF-8, or move it away")
    return rows


def store_today(home: Path, now: float) -> dict:
    """Write (or replace) today's row: one row a day, whatever the number of runs. A database that cannot be read raises
    before anything is written, so the row that is there stays. Raises OSError or HistoryUnreadable when the stored rows are
    there and cannot be read: writing then would replace them with this one."""
    row = daily_row(home, day_of(now), now, current=True)
    row["at"] = now
    path = store_path(home)
    with _locked(path):
        rows = _history(path)
        rows[row["day"]] = row
        keep = [rows[d] for d in sorted(rows)][-KEEP_ROWS:]
        _write_whole(path, "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in keep))
    if os.name == "posix":
        with contextlib.suppress(OSError):
            os.chmod(path.parent, 0o700)
    return row


def summary(home: Path, now: float, days: int) -> dict:
    """The score of the last ``days`` UTC days, with a row per day (computed from the data; a past day's URLs waiting
    come from its stored row, when there is one)."""
    names = window_days(now, days)
    a = datetime.strptime(names[0], "%Y-%m-%d").replace(tzinfo=UTC).timestamp()
    beats = read_beats(home, a, now)
    away = _away(beats, now)
    record_at = record_times(home)
    whole = measure(home, a, now, now, days=days, beats=beats, point_in_time=True, record_at=record_at, away=away)
    old = stored(home)
    rows = []
    for d in names:
        r = daily_row(home, d, now, beats, current=(d == names[-1]), record_at=record_at, away=away)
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
            "share": None, "lo": None, "hi": None, "cycles_lost": 0, "cycles_lost_before_a_request": 0, "cycles": 0,
            "urls_held": 0, "sites_held": 0, "urls_back": 0, "urls_return": False, "cost": 0})

    for x in s["losses"]:
        e = entry(x["stream"], x["cause"])
        e.update(requests_lost=x["k"], requests=x["n"], share=x["share"], lo=x["lo"], hi=x["hi"])
    cycles_n = s["uptime"].get("explorer", {}).get("n", 0)
    early = s.get("cycles_lost_before_a_request", s["cycles_lost"])
    reasoned = 0
    for code, k in s["cycles_lost"].items():
        e = entry("explorer", code)
        e.update(cycles_lost=k, cycles_lost_before_a_request=early.get(code, 0), cycles=cycles_n)
        reasoned += k
    silent = s["uptime"].get("explorer", {}).get("lost", 0) - reasoned
    if silent > 0:  # a stretch with no beat (not a stop code): no run, so no request either
        entry("explorer", "no_heartbeat").update(cycles_lost=silent, cycles_lost_before_a_request=silent, cycles=cycles_n)
    for code, h in s["held"].items():
        entry("explorer", code).update(urls_held=h["urls"], sites_held=h["sites"], urls_back=h["back"],
                                       urls_return=h["urls"] > 0 and h["back"] == h["urls"])
    out = []
    for e in causes.values():
        # a run whose requests failed is already in requests_lost; URLs an environment stop gives back are delayed, not lost
        e["cost"] = (e["requests_lost"] + e["cycles_lost_before_a_request"] * PAGES_PER_RUN
                     + e["urls_held"] - e["urls_back"])
        if e["cycles_lost"] and e["cycles"]:
            e["cycle_share"] = _interval(e["cycles_lost"], e["cycles"])
        if e["cost"] > 0 or e["cycles_lost"] or e["urls_held"]:  # a cause that cost nothing new still shows, last
            out.append(e)
    out.sort(key=lambda e: (-e["cost"], e["cause"], e["stream"]))
    return {"days": days, "from": s["day_names"][0], "to": s["day_names"][-1], "cost": COST_UNIT, "min_n": MIN_N, "causes": out,
            "pages": s["pages"], "requests": {k: v["n"] for k, v in s["requests"].items()}, "probes": s["probes"],
            "offline_requests": s.get("offline_requests", 0)}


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


def probe_text(p: dict) -> str:
    """One plain sentence about the soft-404 probes; they are not requests and cost no pages."""
    if not p["n"]:
        return "no soft-404 probes asked (n=0)"
    other = ", ".join(f"{c} {k:,}" for c, k in p["other"].items())
    return (f"{p['n']:,} soft-404 probe{'' if p['n'] == 1 else 's'}: {p['not_found']:,} answered 404 (the answer a site with real 404s "
            f"gives), {p['answered']:,} answered 2xx or 3xx (the site is stopped; counted as soft_404 from the frontier)"
            + (f", the rest by cause: {other}" if other else ""))


def offline_text(n: int) -> str:
    """The explorer's requests that failed as a run found this machine offline; no site was charged for them."""
    return f"{n:,} request{'' if n == 1 else 's'} made while this machine was offline"


def lines(s: dict) -> list[str]:
    days = s["days"]
    out = [f"score, last {days} day{'s' if days != 1 else ''} ({s['day_names'][0]} to {s['day_names'][-1]}, UTC), counts with their n"]
    out.append(f"  pages read        {s['pages']:,} in {_plural(days, 'day')} ({s['pages'] / days:.1f} a day; the timer's ceiling is "
               f"{s['pages_budget'] // days} a day)")
    out.append(f"  days worked       {s['days_worked']} of {days} (days with at least one page read)")
    out.append(f"  bytes read        {s['bytes']:,} of {s['bytes_budget']:,} budgeted for the window")
    for who in ("explorer", "daemon"):
        r = s["requests"][who]
        out.append(f"  requests lost     {who}: " + (share_text(r) if r["n"] else "no requests in this window (n=0)"))
    for x in s["losses"]:
        if x["k"]:
            out.append(f"    {x['stream']}/{x['cause']}: {share_text(x)}")
    out.append("  probes            " + probe_text(s["probes"]) + "; not in the requests above")
    if s.get("offline_requests"):
        out.append("  offline           " + offline_text(s["offline_requests"]) + "; not in the requests above")
    w = s["waiting"] or {"urls": 0, "sites": 0, "oldest_age_s": None}
    out.append(f"  URLs waiting      {w['urls']:,} on {w['sites']:,} sites; oldest {age_text(w['oldest_age_s'])}")
    rp = s["records_per_100_pages"]
    since = (f" since {s['records_from']} (older hand-off files are pruned after {RECORD_KEEP_DAYS} days)"
             if s.get("records_from") and s["records_from"] != s["day_names"][0] else "")
    out.append(f"  records           {s['records'] or 0:,} written{since}, "
               + (f"{rp:.1f} per 100 pages (n={s['records_pages']:,} pages)" if rp is not None else "no pages, so no rate (n=0)"))
    d = s["publication_to_stored"]
    out.append("  publication to stored  " + (f"median {age_text(d['median_s'])} (n={d['n']:,}, {d['left_out']} left out: published after first seen)"
                                              if d["n"] else f"not recorded: no explorer item with a usable publication time (n=0, {d['left_out']} left out)"))
    for who in heartbeat.WHO:
        u = s["uptime"].get(who)
        out.append(f"  uptime {who:<9} " + (f"{u['share'] * 100:.1f}% worked {u['worked']} of {u['n']} due cycles (n={u['n']})"
                                            + (f", counted from its first beat {_hm(u['since'])}" if u.get("since") else "")
                                            if u and u["share"] is not None else "no due cycle counted (n=0)"))
    return out


def _hm(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M UTC")


def table(s: dict) -> list[str]:
    """One line a day."""
    out = ["  day         pages  requests lost (explorer)   records  waiting"]
    for r in s["rows"]:
        q = r["requests"]["explorer"]
        w = r.get("waiting")
        rec = f"{r['records']:7d}" if r["records"] is not None else f"{'pruned':>7}"
        out.append(f"  {r['day']}  {r['pages']:5d}  {q['k']:>4} of {q['n']:<5} {pct(q['share']):>7}   {rec}  "
                   + (f"{w['urls']:,}" if w else "n/a") + ("  (partial day)" if r["partial"] else ""))
    return out


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}" + ("" if n == 1 else "s")


def run_text(e: dict) -> str:
    early = e.get("cycles_lost_before_a_request", e["cycles_lost"])
    out = f"runs lost {e['cycles_lost']:,} of {e['cycles']:,}"
    if early != e["cycles_lost"]:
        out += f" ({e['cycles_lost'] - early:,} after requests, counted as requests)"
    return out


def held_text(e: dict) -> str:
    out = f"{_plural(e['urls_held'], 'URL')} dropped on {_plural(e['sites_held'], 'site')}"
    if e.get("urls_return"):
        return out + " (they return when the site reopens; not in the cost)"
    back = e.get("urls_back", 0)
    return out + (f" ({back:,} of them return when their site reopens; those are not in the cost)" if back else "")


def loss_lines(rep: dict) -> list[str]:
    out = [f"losses, last {rep['days']} days ({rep['from']} to {rep['to']}, UTC), ranked by cost",
           f"  cost = {rep['cost']}"]
    if not rep["causes"]:
        out.append(f"  nothing lost in this window (n={rep['requests']['explorer']} explorer requests, "
                   f"{rep['requests']['daemon']} daemon requests)")
        out.append("  probes: " + probe_text(rep["probes"]) + "; they cost no pages")
        if rep.get("offline_requests"):
            out.append("  offline: " + offline_text(rep["offline_requests"]) + "; not in the ranking")
        return out
    for i, e in enumerate(rep["causes"], 1):
        parts = []
        if e["requests_lost"]:
            parts.append(f"requests {e['requests_lost']:,} of {e['requests']:,} ({pct(e['share'])}"
                         + (f", 95% {pct(e['lo'])} to {pct(e['hi'])})" if e["lo"] is not None else f"; n under {rep['min_n']}, no interval)"))
        if e["cycles_lost"]:
            parts.append(run_text(e))
        if e["urls_held"]:
            parts.append(held_text(e))
        out.append(f"  {i}. {e['cause']} [{e['stream']}, {e['class']}] cost {e['cost']:,}: " + "; ".join(parts))
    out.append("  probes: " + probe_text(rep["probes"]) + "; they cost no pages and are not in the ranking")
    if rep.get("offline_requests"):
        out.append("  offline: " + offline_text(rep["offline_requests"]) + "; not in the ranking")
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
    try:
        s = summary(site.home, now, int(raw))
    except Unreadable as e:
        return 503, {"error": str(e)}
    return 200, {"generated_at": now, "days": int(raw), "choices": list(PAGE_DAYS), "summary": s,
                 "losses": losses(site.home, now, int(raw), s)}


def register() -> None:
    """Add the Performance tab's route and script to the page (called by web.py once its registries exist)."""
    from .web import GET_ROUTES, JS, STATIC
    GET_ROUTES.setdefault("/api/score", route)
    STATIC.setdefault("/static/score.js", ("score.js", JS))
