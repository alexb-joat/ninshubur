# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur health``: ``ok``, ``degraded`` or ``stopped``, each with reasons and since when.

Seven rules, each a short code, one plain sentence and a start time:

``stop_file``       a STOP file is present (the global one, or the explorer's own): ``stopped``.
``explorer_idle``   the explorer read no page for ``IDLE_AWAKE_S`` awake seconds while URLs wait that it may read
                    now: ``degraded``. A URL held back by its site's pages a day or by its order (paused, finished, out of
                    pages today) does not count, and a run that found nothing to read starts the time again.
``source_overdue``  a source is overdue by more than two of its intervals, awake time only: ``degraded``.
``address_gone``    an address of an enabled source answered 401/403/404/410 five times in a row and is no longer asked
                    (``schedule.gone_text``, the line ``status`` prints), or the source's follow-up links were refused in
                    five runs in a row (``schedule.followups_text``): ``degraded`` until a person clears the source.
``source_failed``   the last run of an enabled source raised, most often on a wrong setting: ``degraded``.
``handoff_unread``  explorer hand-off lines have waited ``UNREAD_AFTER_S`` awake seconds for main to read them: ``degraded``.
``lock_expired``    a lock file is older than its lease (``lockfile.STALE_S``): ``degraded``.

The state is the worst rule hit. While a STOP file exists the other rules stay quiet, since a stopped crawler is
overdue by design and its STOP row already says so. Awake time is the time since a moment minus what the heartbeats
excuse (suspend, offline, machine off: ``heartbeat.excused``); with no heartbeat it is plain elapsed time.

Everything here reads: the STOP files, the two databases (opened read only), the hand-off folder, the lock files' ages
and the heartbeat folder. Nothing is written. A row's text holds no page text and no URL (the one address in an
``address_gone`` row is a host and path from the config, without its scheme); a source name is shortened and cleaned. ``why`` holds at most ``MAX_WHY`` rows.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from . import control, heartbeat, lockfile
from .config import ConfigError, load_config
from .db import connect_readonly
from .policy import Policy, PolicyError

IDLE_AWAKE_S = 3 * 3600
UNREAD_AFTER_S = 15 * 60
OVERDUE_INTERVALS = 2
MAX_WHY = 5
STATES = ("ok", "degraded", "stopped")
_NAME_BAD = re.compile(r"[^A-Za-z0-9_.\-]+")


@dataclass(frozen=True)
class Reason:
    code: str
    text: str
    since: float
    severity: str  # "stopped" or "degraded"

    def as_json(self) -> dict:
        return {"code": self.code, "text": self.text, "since": round(self.since)}


@dataclass
class Health:
    state: str = "ok"
    since: float | None = None
    why: list[Reason] = field(default_factory=list)

    def as_json(self) -> dict:
        """The three keys ``/healthz`` adds to its answer: ``state``, ``since`` and ``why`` (at most five rows)."""
        return {"state": self.state, "since": None if self.since is None else round(self.since),
                "why": [r.as_json() for r in self.why[:MAX_WHY]]}


def _name(raw: object) -> str:
    """A name from a config or a note, made plain: letters, digits and ``_.-`` only, at most 40 of them."""
    return _NAME_BAD.sub("_", str(raw)).strip("_")[:40] or "?"


STARTING_S = 600.0  # how long after the machine's start a daemon may still be on its way


def check(home: Path, now: float, *, inbox_enabled: bool = True, unusable: list[tuple[str, str]] = ()) -> Health:
    """The state of the data folder at ``now``. Never raises for a missing or unreadable part: that part's rule is skipped."""
    home = Path(home)
    rows: list[Reason] = []
    stop = _stop_rule(home, now)
    if stop is not None:
        rows.append(stop)
    else:
        beats = heartbeat.read(home, now - 60 * 86400, now)
        boot = heartbeat.boot_seen(now)  # the night before this start is excused before the daemon's first beat says so,
        if boot is not None and now - boot > STARTING_S:  # but a daemon that stays away was perhaps gone before it
            boot = None
        excused = heartbeat.excused(beats, now, "daemon", boot=boot)
        for_explorer = heartbeat.excused(beats, now, "explorer", boot=boot)
        for rule in (_explorer_idle, _sources_overdue, _address_gone, _source_failed, _handoff_unread, _lock_expired):
            if rule is _handoff_unread and not inbox_enabled:
                continue
            try:
                hit = rule(home, now, for_explorer if rule is _explorer_idle else excused)
            except (OSError, sqlite3.Error):
                hit = None  # a part that cannot be read says nothing; it does not make the whole answer fail
            if hit is not None:
                rows.append(hit)
        if unusable:  # from the config, so ``read`` passes it in
            from .schedule import unusable_text
            more = f" ({len(unusable) - 1} more sources can't be set up)" if len(unusable) > 1 else ""
            name, why = unusable[0]
            rows.append(Reason("source_failed", unusable_text(_name(name), why) + more, now, "degraded"))
    rows = rows[:MAX_WHY]
    if not rows:
        return Health()
    worst = "stopped" if any(r.severity == "stopped" for r in rows) else "degraded"
    return Health(worst, min(r.since for r in rows if r.severity == worst), rows)


def unusable(cfg) -> list[tuple[str, str]]:
    """(name, why) for each enabled source that can't be set up: it may have no row in the database to say so."""
    from .schedule import unusable_setting  # lazy, so health stays light
    return [(n, found[1]) for n, s in cfg.sources.items() if s.enabled and (found := unusable_setting(s))]


def read(home: Path, now: float) -> Health:
    """``check`` for a command or the page: it also asks the config whether main reads the hand-off files at all (when
    the config cannot be read, it assumes it does)."""
    inbox, broken = True, []
    try:
        cfg = load_config(home, policy=Policy.load(home), quiet_overlay=True)
        inbox = cfg.get("explorer", "read_inbox", default=True) is not False
        broken = unusable(cfg)
    except (PolicyError, ConfigError, OSError):
        pass
    return check(home, now, inbox_enabled=inbox, unusable=broken)


def lines(h: Health, local=None) -> list[str]:
    """The state as printed: one line for the state, then one per reason with since when."""
    fmt = local or (lambda t: f"{t:.0f}")
    head = h.state + (f" since {fmt(h.since)}" if h.since is not None else "")
    return [f"health: {head}"] + [f"  {r.code}: {r.text} (since {fmt(r.since)})" for r in h.why]


# -- rule 1 ----------------------------------------------------------------------------------------------------------
def _stop_rule(home: Path, now: float) -> Reason | None:
    from .explorer import killswitch
    for note, path, what in ((control.read_stop(home), control.stop_path(home), "All fetching is stopped"),
                             (killswitch.read_stop(home), Path(home) / "explorer" / "STOP", "The explorer is stopped")):
        if note is None:
            continue
        at = note.get("at")
        if type(at) not in (int, float):
            try:
                at = path.stat().st_mtime
            except OSError:
                at = now
        by = _name(note.get("by", "?"))
        fix = "`ninshubur resume`" if what.startswith("All") else "`ninshubur explore resume`"
        return Reason("stop_file", f"{what} by a STOP file (set by {by}); {fix} starts it again.", float(at), "stopped")
    return None


# -- rules 2 to 5 ----------------------------------------------------------------------------------------------------
def _explorer_conn(home: Path) -> sqlite3.Connection | None:
    from .explorer.store import DB_NAME
    try:  # not explorer_home(), which makes the folder: a health check only reads
        return connect_readonly(path=Path(home) / "explorer" / DB_NAME)
    except (FileNotFoundError, sqlite3.Error):
        return None


def _main_conn(home: Path) -> sqlite3.Connection | None:
    try:
        return connect_readonly(home)
    except (FileNotFoundError, sqlite3.Error):
        return None


def _readable_now(home: Path, conn: sqlite3.Connection, now: float) -> tuple[int, float]:
    """The queued URLs the explorer may read now, by the rules of ``Frontier.next_batch`` and ``cycle.order_batch``: how many, and
    since when the oldest has been queued (0 and ``now`` when there is none)."""
    from .explorer.frontier import Limits, stage_day_cap
    from .explorer.reach import orders as reach_orders
    today = heartbeat.utc_day(now)
    found = conn.execute("""SELECT f.order_id AS oid, COALESCE(s.stage, 'candidate') AS stage, s.day AS day, s.pages_day AS pages,
                                   MIN(f.added_at) AS oldest, COUNT(*) AS n
                            FROM explorer_frontier f LEFT JOIN explorer_sites s ON s.site = f.site
                            WHERE f.status='queued' AND COALESCE(s.status, 'open')='open' GROUP BY f.site, f.order_id""").fetchall()
    try:
        limits = Limits.from_policy(Policy.load(home))
        found = [r for r in found if r["day"] != today or r["pages"] < stage_day_cap(r["stage"], limits)]
    except (PolicyError, ValueError, TypeError):
        pass  # the explorer does not start on a broken policy either: whatever is queued waits
    if any(r["oid"] is not None for r in found):
        left = reach_orders.running(home, conn, now).left
        found = [r for r in found if r["oid"] is None or left.get(r["oid"], 0) > 0]
    return sum(r["n"] for r in found), min((float(r["oldest"]) for r in found), default=now)


def _with_held(home: Path, conn: sqlite3.Connection, now: float, n: int, oldest: float) -> tuple[int, float, str]:
    """``_readable_now`` with the URLs that wait although no run may read them: those only failed tries hold back, and those of an
    order whose file is refused (``explorer.due``). The third: a sentence that names the cause, or ""."""
    from .explorer import due
    failure = due.last_failure(home, now)
    held, refused = due.held_back(home, conn, now, failure), due.of_refused_orders(home, conn)
    cause = {due.NO_ANSWER: " Its last tries got no answer.", due.SERVER_ERROR: " Its last tries got only server errors."}.get(failure, "")
    if refused:
        cause += " The file of an order is refused, so its pages are not read."
    return n + len(held) + len(refused), min([*held, *refused, *([oldest] if n else [])], default=now), cause


def _nothing_to_read_at(home: Path, since: float, now: float) -> float:
    """When the explorer last ran after ``since`` and found nothing it may read (``since`` when it did not)."""
    beats = heartbeat.read(home, max(since, now - heartbeat.KEEP_DAYS * 86400), now)
    return max([since, *(float(b["at"]) for b in beats if b["who"] == "explorer" and not b.get("due"))])


def _explorer_idle(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    conn = _explorer_conn(home)
    if conn is None:
        return None
    try:
        last = float(conn.execute("SELECT MAX(fetched_at) AS at FROM explorer_frontier").fetchone()["at"] or 0.0)
        if heartbeat.awake_s(excused, last, now) <= IDLE_AWAKE_S:
            return None
        n, oldest = _readable_now(home, conn, now)
        n, oldest, cause = _with_held(home, conn, now, n, oldest)
        if not n:
            return None
        since = _nothing_to_read_at(home, max(last, oldest), now)
        idle = heartbeat.awake_s(excused, since, now)
        if idle <= IDLE_AWAKE_S:
            return None
        try:
            spent = _bytes_spent(home, conn, now) or cause
        except (sqlite3.Error, PolicyError, OSError):
            spent = cause  # the cause is an extra: without it the rule still speaks
    finally:
        conn.close()
    return Reason("explorer_idle", f"The explorer read no page for {idle / 3600:.0f} awake hours while "
                                   f"{n} {'URL waits' if n == 1 else 'URLs wait'}.{spent}", since, "degraded")


def _bytes_spent(home: Path, conn: sqlite3.Connection, now: float) -> str:
    """One more sentence when the explorer's last run ended on its byte budget: how much of it is used and when the first
    room comes (the budget is a rolling 24 hours, so it comes back as old downloads leave the window). "" otherwise."""
    last = [b for b in heartbeat.read(home, now - 86400, now) if b["who"] == "explorer"][-1:]
    if not last or last[0].get("why") != "byte_budget":
        return ""
    from .explorer.frontier import Limits
    cap = Limits.from_policy(Policy.load(home)).daily_bytes
    rows = conn.execute("SELECT ts, amount FROM budget_ledger WHERE kind='bytes' AND ts>=? ORDER BY ts", (now - 86400,)).fetchall()
    used = left = sum(r["amount"] for r in rows)
    if used < cap:
        return " Its last run stopped on the day's download budget; there is room again, so the next run goes on."
    for r in rows:
        left -= r["amount"]
        if left < cap:
            wait = r["ts"] + 86400 - now
            when = f"{wait / 3600:.0f} h" if wait >= 5400 else f"{max(wait / 60, 1):.0f} min"
            return (f" The day's download budget is used up ({used / 1e6:.0f} of {cap / 1e6:.0f} MB in the last 24 h); "
                    f"the first room comes in about {when}.")
    return ""


def _sources_overdue(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    conn = _main_conn(home)
    if conn is None:
        return None
    try:
        found = conn.execute("""SELECT s.name, s.next_due_at, s.interval_s, s.base_interval_s FROM sources s
                                WHERE s.enabled=1 AND s.health IN ('ok','suspect')
                                  AND EXISTS (SELECT 1 FROM admissions a WHERE a.source = s.name)
                                ORDER BY s.next_due_at""").fetchall()
    finally:
        conn.close()
    late = [r for r in found if heartbeat.awake_s(excused, r["next_due_at"], now)
            > OVERDUE_INTERVALS * max(1, int(r["interval_s"] or r["base_interval_s"] or 1))]
    if not late:
        return None
    first = late[0]
    more = f" and {len(late) - 1} more" if len(late) > 1 else ""
    return Reason("source_overdue", f"Source {_name(first['name'])}{more} is overdue by more than "
                                    f"{OVERDUE_INTERVALS} intervals.", float(first["next_due_at"]), "degraded")


def _address_gone(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    """An enabled source has an address the crawler stopped asking (five answers of 401/403/404/410 in a row, G43). The
    text is the one ``status`` prints for it; the address is shown without its scheme, as the fetch log holds it."""
    from .schedule import FLOOR, floor_text, followups, followups_text, gone_addresses, gone_text  # the crawler's own counting; lazy, so health stays light
    conn = _main_conn(home)
    if conn is None:
        return None
    try:
        found = conn.execute("SELECT name, state FROM sources WHERE enabled=1 ORDER BY name").fetchall()
    finally:
        conn.close()
    hits = []
    for r in found:
        try:
            state = json.loads(r["state"] or "{}")
            line = gone_text(state)
            follow = None if line else followups_text(state)
            floor = None if line or follow else floor_text(state)
        except (ValueError, TypeError, AttributeError):
            continue
        if line:
            hits.append((min((g["since"] or now) for g in gone_addresses(state)[1]), _name(r["name"]), line))
        elif follow:  # the source is broken for it: five runs in a row with a refused follow-up link
            hits.append((float(followups(state)["since"]), _name(r["name"]), follow))
        elif floor:  # the source is broken by the floor: ``main``'s rule, five runs failing with a 401/403/404/410 in the run
            hits.append((float(state[FLOOR]["since"]), _name(r["name"]), floor))
    if not hits:
        return None
    since, name, line = min(hits)
    more = f" ({len(hits) - 1} more sources have addresses gone)" if len(hits) > 1 else ""
    return Reason("address_gone", f"Source {name}: {_plain(line)}{more}", float(since), "degraded")


def _source_failed(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    """An enabled source whose last run raised (``schedule.failed_text``): nothing is read from it, though its health
    stays ``ok``."""
    from .schedule import FAILED, failed_text  # lazy, so health stays light
    conn = _main_conn(home)
    if conn is None:
        return None
    try:
        found = conn.execute("SELECT name, state FROM sources WHERE enabled=1 ORDER BY name").fetchall()
    finally:
        conn.close()
    hits = []
    for r in found:
        try:
            state = json.loads(r["state"] or "{}")
            text = failed_text(_name(r["name"]), state)
            if text:
                hits.append((float(state[FAILED]["at"]), text))
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
    if not hits:
        return None
    since, text = min(hits)
    more = f" ({len(hits) - 1} more sources failed too)" if len(hits) > 1 else ""
    return Reason("source_failed", text + more, since, "degraded")


def _plain(text: str, limit: int = 300) -> str:
    """One plain line: control characters out, cut to ``limit``."""
    s = "".join(ch if ch.isprintable() else " " for ch in text)
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _unread_files(home: Path, conn: sqlite3.Connection | None) -> list[tuple[str, float]]:
    """(name, mtime) of the hand-off files holding whole lines main has not read."""
    from .explorer.handoff import FILE_NAME, out_dir
    d = out_dir(home)
    if not d.is_dir() or d.is_symlink():
        return []
    offsets: dict[str, int] = {}
    if conn is not None:
        try:
            offsets = {r["file"]: int(r["offset"]) for r in conn.execute("SELECT file, offset FROM explorer_inbox")}
        except sqlite3.Error:
            offsets = {}  # main has never read one: no table yet
    out = []
    for p in sorted(d.iterdir()):
        if not FILE_NAME.match(p.name):
            continue
        try:
            st = p.lstat()
            start = offsets.get(p.name, 0)
            if st.st_size <= start:
                continue
            with open(p, "rb") as f:
                f.seek(start)
                rest = f.read(1_000_000)
        except OSError:
            continue
        if b"\n" in rest:  # a tail without a line end is a write in progress, not a backlog
            out.append((p.name, st.st_mtime))
    return out


def _handoff_unread(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    conn = _main_conn(home)
    try:
        unread = _unread_files(home, conn)
    finally:
        if conn is not None:
            conn.close()
    unread = [(n, at) for n, at in unread if heartbeat.awake_s(excused, at, now) > UNREAD_AFTER_S]
    if not unread:
        return None
    since = min(at for _, at in unread)
    return Reason("handoff_unread", f"{len(unread)} explorer hand-off file{'s' if len(unread) > 1 else ''} "
                                    "still hold lines that main has not read.", since, "degraded")


def _lock_expired(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    old = []
    for p in sorted(home.glob("*.lock")):
        try:
            age = now - p.lstat().st_mtime
            if age > lockfile.STALE_S:
                old.append((p.name, p.lstat().st_mtime))
        except OSError:
            continue
    if not old:
        return None
    name, at = old[0]
    return Reason("lock_expired", f"The lock file {_name(name)} is older than its {lockfile.STALE_S // 60}-minute lease; "
                                  "the process that took it has died or hung.", at, "degraded")
