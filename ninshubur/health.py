# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur health``: ``ok``, ``degraded`` or ``stopped``, each with reasons and since when.

Twenty-one rules, each a short code, one plain sentence and a start time:

``database_unreadable``  ``ninshubur.db`` is there and can't be read (damaged, or not this user's to read): ``degraded``.
``database_replaced``  ``ninshubur.db`` was emptied, removed or swapped since this folder had it (``database.id`` holds its
                    id): ``degraded``.
``settings_unreadable``  ``settings.yaml`` can't be read, so every command that loads the config refuses: ``degraded``.
``config_unreadable``  ``config.yaml`` is refused, so every command that loads it refuses: ``degraded``.
``profiles_missing``  ``NINSHUBUR_PROFILES`` names a file that isn't there, so every command that reads profiles refuses: ``degraded``.
``policy_unreadable``  ``policy.yaml`` is refused, so every command that needs it refuses: ``degraded``.
``stop_file``       a STOP file is present (the global one, or the explorer's own): ``stopped``.
``cannot_store``    the disk of the data folder has less room than one tick of the daemon writes (``TICK_CRAWL_BYTES``), or a
                    daemon works in the folder and can't write to it: ``degraded``. Looked up when asked: a daemon on a full
                    disk can leave no word of it.
``daemon_stopped``  the daemon ran in this folder and has given no sign for ``STOPPED_AWAKE_S`` seconds in which the machine was
                    awake: ``degraded``. Not for one ended with Ctrl-C, nor for one
                    ended by SIGTERM or SIGHUP until the machine restarts, nor beside ``cannot_store``, since a daemon that
                    can't write gives no sign either.
``clock_jump``      the daemon found the clock days ahead of the last time it ran and fetches nothing for its first
                    minutes (``clockwatch``): ``degraded``.
``clock_was_ahead`` the clock came back from a time days ahead, by which something was already deleted or stopped; for
                    two weeks: ``degraded``.
``source_stopped``  an enabled source is quarantined, past its review or broken, or its trust block changed and it was not
                    tested since, so nothing is fetched from it: ``degraded``.
                    A broken source that ``address_gone`` names is not repeated here.
``source_failing``  an enabled source gave no good answer in its last three runs or more, the first of them an awake
                    day ago or more, or in its last two, the first a week ago or more (``FAILING_AFTER``): ``degraded``.
``explorer_idle``   the explorer read no page for ``IDLE_AWAKE_S`` awake seconds while URLs wait that it may read
                    now: ``degraded``. A URL held back by its site's pages a day or by its order (paused, finished, out of
                    pages today) does not count, and a run that found nothing to read starts the time again.
``ticks_failing``   the daemon gives its sign and its ticks fail: ``TICKS_FAILED`` or more over ``TICKS_FAILING_S`` with none
                    that worked between, the last within an hour: ``degraded``.
``source_suspect``  an enabled source is ``suspect``, so what it brings is held: ``degraded``. One that is recovering from a
                    cut page (``cutpage``) is said only when items wait or it has not recovered in a day.
``source_overdue``  a source is overdue by more than two of its intervals, awake time only: ``degraded``. The time counts from
                    when it could first run, if that is later than its due time: its admission, or the end of a pause or
                    a stop. A source that no run asks (a page source of ``gold build``) is never overdue.
``address_gone``    an address of an enabled source answered 401/403/404/410 five times in a row and is no longer asked
                    (``schedule.gone_text``, the line ``status`` prints), or the source's follow-up links were refused in
                    five runs in a row (``schedule.followups_text``): ``degraded`` until a person clears the source.
``source_failed``   the last run of an enabled source raised, most often on a wrong setting: ``degraded``.
``waits_unreadable`` ``explorer/pace.db`` is there and the stored Retry-After waits in it can't be read, so no site is
                    asked: ``degraded``; the line says what to do.
``waits_unwritable`` ``explorer/pace.db``, its folder or ``explorer/turns/`` can't be written, so no site is asked:
                    ``degraded``.
``feed_unread``     a feed of an enabled source is left out because it is over the size limit, or is neither UTF-8 nor declared
                    Latin-1; the source's other feeds are read: ``degraded`` until it answers well or leaves the config.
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
import os
import re
import shutil
import sqlite3
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from . import control, cutpage, heartbeat, lockfile
from .config import ConfigError, load_config
from .db import ID_NAME, UNREADABLE_SOURCES, connect_readonly, db_path, unreadable_sources, unreadable_text
from .pace import pace_path, stored_waits, unreadable_remedy, unwritable, waits_problem
from .policy import Policy, PolicyError

IDLE_AWAKE_S = 3 * 3600
UNREAD_AFTER_S = 15 * 60
OVERDUE_INTERVALS = 2
FAILING_AFTER = ((3, 86400), (2, 7 * 86400))  # (failed runs in a row, awake seconds since the first): either will do; a
# source that is asked once a week backs off to a month, so its third failure would come too late
# What one tick of the daemon writes, so what must be free. Each tick writes every source's row, and SQLite appends a changed
# page to the write-ahead log as one frame: the page (4096) and its header (24). A tick that reads a source adds its fetch log,
# items and dates: measured on the sample conference source (3 items, first read) 206,000 bytes of log and a new 12,288-byte
# pace.db. The daemon's lines (heartbeats, logs) stay in the rest. A larger page needs more; a write that fails leaves the log
# grown to the disk's last block, so a disk that was too small for one is below this limit from then on.
WAL_FRAME_BYTES = 4096 + 24
TICK_CRAWL_BYTES = 206_000 + 12_288
TICKS_FAILED = 3
TICKS_FAILING_S = 600.0
MAX_NAMED = 20  # sources one line names; `ninshubur status` lists them all
MAX_WHY = 5
SMALL_TABLES = ("meta", "sources", "admissions")
STATES = ("ok", "degraded", "stopped")
_NAME_BAD = re.compile(r"[^A-Za-z0-9_.\-]+")
CLOCK_SAID_S = 14 * 86400.0  # how long `clock_was_ahead` is said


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


def _names(names: list[str]) -> str:
    """Source names in one row, the first ``MAX_NAMED`` of them."""
    more = f" and {len(names) - MAX_NAMED} more (`ninshubur status` lists them)" if len(names) > MAX_NAMED else ""
    return ", ".join(names[:MAX_NAMED]) + more


STARTING_S = 600.0  # how long after the machine's start a daemon may still be on its way
# How long a daemon may give no sign while the machine is awake, or since it started. It gives one every 30 s, and in a long crawl as
# long as requests finish. One that hangs is killed after 600 s (WatchdogSec=) and back 30 s later, and after a start it waits for the
# login: three times that is no hiccup any more, and still soon enough to lose little.
STOPPED_AWAKE_S = 1800.0


def check(home: Path, now: float, *, inbox_enabled: bool = True, unusable: list[tuple[str, str]] = (),
          settings: str = "", untested: frozenset[str] = frozenset(),
          policy_refused: bool = False, config_refused: bool = False, profiles_missing: bool = False) -> Health:
    """The state of the data folder at ``now``. Never raises for a missing or unreadable part: that part's rule is skipped.
    ``unusable``, ``settings``, ``untested``, ``profiles_missing`` and the two ``_refused`` come from the config and policy files, so ``read``
    passes them in."""
    home = Path(home)
    rows: list[Reason] = []
    stop = _stop_rule(home, now)
    if stop is not None:
        rows.append(stop)
    else:
        if (hit := _database_unreadable(home, now)) is not None:  # first: most rules below say nothing without it
            rows.append(hit)
        if waits_problem(pace_path(home)):  # without the folder: ``/healthz`` shows this line
            rows.append(Reason("waits_unreadable", "The stored Retry-After waits can't be read. "
                               + unreadable_remedy("explorer/pace.db in the data folder"), now, "degraded"))
        if unwritable(pace_path(home)):
            rows.append(Reason("waits_unwritable", "explorer/pace.db in the data folder, its folder or explorer/turns/ can't be written, so "
                               "no site is asked: fetching has stopped until the permissions are put right.", now, "degraded"))
        if policy_refused:  # from ``read`` too. Not why: that text quotes the file and names the folder, and ``/healthz`` shows this line
            rows.append(Reason("policy_unreadable", "policy.yaml is refused, so every command that needs it refuses and no daemon can start "
                               "(`ninshubur stop` still works). `ninshubur check` says what is wrong with it.", now, "degraded"))
        if config_refused and not settings:  # a broken settings.yaml makes the config refuse too, and has its own line
            rows.append(Reason("config_unreadable", "config.yaml is refused, so every command that loads it refuses and no daemon can start "
                               "(`ninshubur stop` still works). `ninshubur check` says what is wrong with it.", now, "degraded"))
        if profiles_missing:  # from ``read``. Without the path: ``/healthz`` shows this line
            rows.append(Reason("profiles_missing", "NINSHUBUR_PROFILES names a file that is not there, so every command that reads profiles "
                               "refuses. Correct the path, or unset NINSHUBUR_PROFILES to use profiles.yaml in the data folder.", now, "degraded"))
        if settings:  # from ``read``, like ``unusable``
            rows.append(Reason("settings_unreadable", f"settings.yaml can't be used, so every command that loads the configuration refuses: "
                               f"{settings}.", now, "degraded"))
        beats = heartbeat.read(home, now - 60 * 86400, now)
        boot = heartbeat.boot_seen(now)  # the night before this start is excused before the daemon's first beat says so,
        if boot is not None and now - boot > STARTING_S:  # but a daemon that stays away was perhaps gone before it
            boot = None
        excused = heartbeat.excused(beats, now, "daemon", boot=boot)
        for_explorer = heartbeat.excused(beats, now, "explorer", boot=boot)
        for rule in (_database_replaced, _cannot_store, _daemon_stopped, _clock_jump, _clock_was_ahead, partial(_source_stopped, untested=untested),
                     _ticks_failing, _source_failing, partial(_source_suspect, untested=untested), _explorer_idle,
                     partial(_sources_overdue, untested=untested), _address_gone, _source_failed,
                     _feed_unread, _source_row_unreadable,
                     _handoff_unread, _lock_expired):
            if rule is _handoff_unread and not inbox_enabled:
                continue
            if any((rule, r.code) in ((_daemon_stopped, "cannot_store"), (_clock_jump, "daemon_stopped")) for r in rows):
                continue  # a daemon that can't write gives no sign, and a stopped one does not "go on by itself"
            if rule is _ticks_failing and any(r.code in ("cannot_store", "daemon_stopped") for r in rows):
                continue
            try:
                hit = rule(home, now, for_explorer if rule is _explorer_idle else excused)
            except (OSError, sqlite3.Error):
                hit = None  # a part that cannot be read says nothing; it does not make the whole answer fail
            if hit is not None:
                rows.append(hit)
        if unusable:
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


def untested(cfg, home: Path, now: float) -> frozenset[str]:
    """Enabled sources that were tested once, but not since their trust block (a renewed review) or their hosts changed: the
    crawler asks them nothing. One whose review is overdue is left out: renewing it comes first."""
    from . import admission  # lazy, so health stays light
    conn = _main_conn(home)
    if conn is None:
        return frozenset()
    try:
        return frozenset(n for n, s in cfg.sources.items() if s.enabled and ((due := s.review_due_at()) is None or due > now)
                         and admission.latest(conn, n) is not None and admission.current(conn, s) is None)
    except sqlite3.Error:
        return frozenset()
    finally:
        conn.close()


def read(home: Path, now: float) -> Health:
    """``check`` for a command or the page: it also asks the config whether main reads the hand-off files at all (when
    the config cannot be read, it assumes it does)."""
    inbox, broken, waiting, policy_refused, config_refused = True, [], frozenset(), False, False
    try:
        cfg = load_config(home, policy=Policy.load(home), quiet_overlay=True)
        inbox = cfg.get("explorer", "read_inbox", default=True) is not False
        broken = unusable(cfg)
        waiting = untested(cfg, home, now)
    except PolicyError:
        policy_refused = True
    except ConfigError:
        config_refused = True
    except OSError:
        pass
    from .profiles import ProfileError, profiles_path
    from .settings import read_overlay  # lazy, like the rest of what only one rule needs
    profiles_missing = False
    try:
        profiles_path(home)
    except ProfileError:
        profiles_missing = True
    return check(home, now, inbox_enabled=inbox, unusable=broken, settings=read_overlay(home).unreadable, untested=waiting,
                 policy_refused=policy_refused, config_refused=config_refused, profiles_missing=profiles_missing)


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


# -- the other rules ----------------------------------------------------------------------------------------------------
def _explorer_conn(home: Path) -> sqlite3.Connection | None:
    from .explorer.store import DB_NAME
    try:  # not explorer_home(), which makes the folder: a health check only reads
        return connect_readonly(path=Path(home) / "explorer" / DB_NAME)
    except (FileNotFoundError, sqlite3.Error):
        return None


def _try_database(home: Path) -> None:
    """Read what ``ninshubur status`` reads, and the first rows of every table. Raises sqlite3.Error for what is damaged there.

    Damage deep in a big table (old items, their text) is not seen: that takes a reading of the whole file."""
    from .schedule import status_summary  # lazy, so health stays light
    conn = connect_readonly(home)
    try:
        tables = [r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for name in tables:
            conn.execute(f'SELECT * FROM "{name}" LIMIT 1').fetchone()  # noqa: S608 - names from the database's own schema
        for name in SMALL_TABLES:  # whole, with their indexes: opening the database writes to the first and reads the others
            if name in tables and (found := conn.execute(f"PRAGMA quick_check({name})").fetchone()[0]) != "ok":
                raise sqlite3.DatabaseError(found)
        if "sources" in tables:  # an empty file is a new database
            status_summary(conn, 0.0)
    finally:
        conn.close()


def _database_unreadable(home: Path, now: float) -> Reason | None:
    """A database that is missing is a new folder, and one that is locked for a moment is in use: neither is a reason."""
    for last in (False, True):
        try:
            _try_database(home)
            return None
        except FileNotFoundError:
            return None
        except sqlite3.Error as e:
            kind = (getattr(e, "sqlite_errorcode", None) or sqlite3.SQLITE_CORRUPT) & 0xFF  # none: ``quick_check`` found it
            if kind in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                return None
            if last:  # a program that started to write during the first reading can look like damage (``connect_readonly``)
                if kind in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                    return Reason("database_unreadable", "The database ninshubur.db is damaged. Put a good copy back, or move the file "
                                                         "away and the next command starts an empty one.", now, "degraded")
                return Reason("database_unreadable", "The database ninshubur.db can't be read, so nothing is stored and the sources can't "
                                                     "be checked. `ninshubur status` says why and what to do.", now, "degraded")
    return None


def _database_replaced(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    """The folder had a database with one id, and now has none, an empty one or another."""
    try:
        had = (home / ID_NAME).read_text(encoding="utf-8", errors="replace").strip()
    except FileNotFoundError:
        return None
    if not had:
        return None
    try:
        conn = connect_readonly(home)
    except FileNotFoundError:
        pass
    else:
        try:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
                row = conn.execute("SELECT value FROM meta WHERE key='database_id'").fetchone()
                if row is not None and row["value"] == had:
                    return None
        finally:
            conn.close()
    return Reason("database_replaced", "ninshubur.db is not the database this folder had: it was emptied, removed or swapped, "
                                       f"so stored items and admitted sources may be missing. Put the old file back, or delete {ID_NAME} "
                                       "beside it to keep the new one.", now, "degraded")


def _main_conn(home: Path) -> sqlite3.Connection | None:
    try:
        return connect_readonly(home)
    except (FileNotFoundError, sqlite3.Error):
        return None


def _cannot_store(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    """No room for the daemon's next tick, or a folder it can't write to. Asks the system and writes nothing."""
    if not home.is_dir():
        return None
    if not all(os.access(p, os.W_OK) for p in (home, db_path(home)) if p.exists()):
        from .live import _answers, socket_path, supported
        # A copy on a read-only disk, or another user's folder, is only being looked at; a daemon that answers here is stuck.
        if not (supported() and _answers(socket_path(home))):
            return None
        return Reason("cannot_store", "The daemon can't write to the data folder (its rights changed, or its disk turned read-only), so "
                                      "nothing new is stored. Make it writable again.", now, "degraded")
    disk = shutil.disk_usage(home)
    if not disk.total:  # a disk that doesn't tell its size
        return None
    need = TICK_CRAWL_BYTES + WAL_FRAME_BYTES * _source_rows(home)
    if disk.free >= need:
        return None
    return Reason("cannot_store", f"The disk of the data folder is full: {disk.free // 1024} KB free, and one tick of the daemon can write "
                                  f"{need // 1024} KB. What a site answers can't be stored, so the daemon waits longer and longer "
                                  "before it asks again. Free some space, and it goes on by itself.", now, "degraded")


def _ticks_failing(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    """A daemon that is alive and gets nothing done: the database refuses its writes, or every crawl raises."""
    failed: list[dict] = []
    for beat in reversed(heartbeat.read(home, now - 86400, now, ("daemon",))):
        if beat.get("worked"):
            break
        why = str(beat.get("why") or "")
        if why == "disk_full" or why.startswith("tick_error"):
            failed.append(beat)
    if len(failed) < TICKS_FAILED or now - failed[0]["at"] > 3600 or failed[0]["at"] - failed[-1]["at"] < TICKS_FAILING_S:
        return None
    if failed[0]["why"] == "disk_full":
        what = ("the database can't grow (its disk or a quota is full; `logs/policy.jsonl` has the error). Free some space, "
                "and it goes on by itself.")
    else:
        what = "each ends in an error. `logs/policy.jsonl` names it (tick_error); restart the daemon once that is mended."
    return Reason("ticks_failing", f"The daemon runs, but its ticks fail: {what}", failed[-1]["at"], "degraded")


def _source_suspect(home: Path, now: float, excused: list[tuple[float, float]], *,
                    untested: frozenset[str] = frozenset()) -> Reason | None:
    conn = _main_conn(home)
    if conn is None:
        return None
    try:
        found = conn.execute("""SELECT s.name, s.health_reason,
                                       (SELECT value FROM meta m WHERE m.key=? || s.name) AS cut,
                                       (SELECT COUNT(*) FROM items i WHERE i.source=s.name AND i.held=1 AND i.tainted=0) AS held
                                FROM sources s WHERE s.enabled=1 AND s.health='suspect'
                                  AND EXISTS (SELECT 1 FROM admissions a WHERE a.source = s.name) ORDER BY s.name""",
                             (cutpage.STATE,)).fetchall()
        planted = {r[0] for r in conn.execute("SELECT source FROM admissions WHERE how='demo'")}  # only `demo` writes this
    finally:
        conn.close()
    person, cut = [], []
    for r in found:
        if r["name"] in untested:
            continue
        if r["health_reason"] != cutpage.REASON:
            person.append(r["name"])
            continue
        try:
            since = float(json.loads(r["cut"])["since"])
        except (ValueError, KeyError, TypeError):
            since = 0.0
        if r["held"] or now - since > 86400:
            cut.append((r["name"], r["held"], since))
    if person == ["fernhill-jobs"] and "fernhill-jobs" in planted:
        return Reason("source_suspect", "Nothing is wrong: the demo planted hidden instructions in a fernhill-jobs posting, so what "
                                        "that source brings is held back. To watch it being caught: Crawler > Look now on "
                                        "fernhill-jobs.", now, "degraded")
    if person:
        many = len(person) > 1
        return Reason("source_suspect", f"{len(person)} source{'s are' if many else ' is'} suspect, so what "
                                        f"{'they bring' if many else 'it brings'} is held back: {_names(person)}; `ninshubur sources "
                                        "review NAME` shows why, and with --clear it releases the items.", now, "degraded")
    if not cut:
        return None
    name, held, since = cut[0]
    more = f" and {len(cut) - 1} more" if len(cut) > 1 else ""
    wait = f", {held} new item{'s wait' if held != 1 else ' waits'}" if held else ""
    stuck = (f" If it has not after a day, `ninshubur sources review {_name(name)}` shows why, and with --clear it releases the "
             "items.") if now - since > 86400 else ""
    return Reason("source_suspect", f"A page from {_name(name)}{more} was cut off: what it gave before still shows{wait}. It goes "
                                    f"on by itself after {cutpage.CLEAN_READS} whole reads; `ninshubur run --source {_name(name)}` "
                                    f"reads it now.{stuck}", since or now, "degraded")


def _daemon_stopped(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    beat = control.read_heartbeat(home)
    if beat is None or beat["ended"] == "person":
        return None
    if beat["ended"]:  # by a signal: a shutdown sends the same one, and a service that stays away after a restart is worth telling
        clock = control.awake_clock(now)
        if clock is None or not clock[0] or not beat["boot_id"] or clock[0] == beat["boot_id"]:
            return None
    if beat["awake_s"] is None:  # an older version's: it may have been ended with Ctrl-C, which left no mark then
        return None
    silent = _awake_since(beat, now, excused)
    if silent <= max(STOPPED_AWAKE_S, 3 * (beat["tick_s"] or 0.0)):
        return None
    there = _daemon_there(home, beat, now)
    span = f"{silent / 3600:.0f} hours" if silent >= 2 * 3600 else f"{silent / 60:.0f} minutes"
    text = (f"The daemon hangs: its process is there, but gave no sign for {span} with this computer awake; end it, and " if there else
            f"The daemon has stopped or hangs: it gave no sign for {span} with this computer awake; " if there is None else
            f"The daemon has stopped: it gave no sign for {span} with this computer awake; ")
    last = beat["tried"] or beat["at"]
    # a last sign dated later than now was written under a wrong clock
    return Reason("daemon_stopped", f"{text}`{_start_command(home)}` starts it again. If you do without it, `ninshubur health --no-daemon` ends "
                                    "this message.", last if last <= now else now - silent, "degraded")


def _daemon_there(home: Path, beat: dict, now: float) -> bool | None:
    """Whether a daemon's process still exists: one answers on the socket (the first of two owns it), or the last one that gave a sign is
    there. None where the system doesn't tell."""
    from .live import _answers, socket_path, supported
    if supported() and _answers(socket_path(home)):
        return True
    clock = control.awake_clock(now)
    if beat["pid"] is None or clock and clock[0] and beat["boot_id"] and clock[0] != beat["boot_id"]:
        return False  # process numbers begin anew with each start of the machine
    return control.daemon_process(beat["pid"])


def _awake_since(beat: dict, now: float, excused: list[tuple[float, float]]) -> float:
    """The seconds the machine was awake since the daemon's last sign, or at least that many. The heartbeats alone can't tell
    a suspend the daemon has not reported yet, so the machine's own count is asked (``control.awake_clock``)."""
    clock = control.awake_clock(now)
    if clock is None:  # asked about another time than now
        return heartbeat.awake_s(excused, beat["at"], now)
    boot, awake = clock
    same = beat["boot_id"] == boot if boot and beat["boot_id"] else awake >= beat["awake_s"]
    return awake - beat["awake_s"] if same else awake


def _start_command(home: Path) -> str:
    """What starts this folder's daemon: the service the installer made for it (``deploy/``), if there is one."""
    user = Path(os.path.expanduser("~"))
    for path, named, command in (
            (Path(os.environ.get("XDG_CONFIG_HOME") or user / ".config") / "systemd/user/ninshubur.service",
             f"Environment=NINSHUBUR_HOME={home}\n", "systemctl --user restart ninshubur"),
            (user / "Library/LaunchAgents/dev.alexb-joat.ninshubur.plist",
             f"<string>{home}</string>", "launchctl kickstart -k gui/$(id -u)/dev.alexb-joat.ninshubur")):
        try:
            if named in path.read_text(encoding="utf-8"):
                return command
        except (OSError, ValueError):
            continue
    return "ninshubur run --daemon"


def _clock_jump(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    """The daemon's long wait after a jump of the clock. Nothing to say once the clock is back, or when no daemon has looked for days."""
    from . import clockwatch  # lazy, so health stays light
    conn = _main_conn(home)
    if conn is None:
        return None
    try:
        s = clockwatch.load(conn)
    finally:
        conn.close()
    if s is None or not s.hold or not -clockwatch.STEP_S <= now - s.at <= clockwatch.OFF_S:
        return None
    return Reason("clock_jump", f"The clock is {s.jump / 86400:.0f} days ahead of the daemon's last tick. Either the daemon was off that "
                                "long, or this computer's clock is wrong, so it fetches nothing yet. It goes on by itself after "
                                f"{clockwatch.FETCH_WAIT_S / 60:.0f} minutes of running (about {max(s.hold / 60, 1):.0f} left). If today's date is "
                                "wrong here, set the clock right. `ninshubur run` fetches at once.", s.jumped_at, "degraded")


def _clock_was_ahead(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    """What a wrong clock cost, once it is right again: the daemon believed it, and a sweep went by it."""
    from . import clockwatch
    conn = _main_conn(home)
    if conn is None:
        return None
    try:
        s = clockwatch.load(conn)
    finally:
        conn.close()
    if s is None or not s.ahead or s.at - s.back_at < clockwatch.SETTLE_S or not 0 <= now - s.back_at < CLOCK_SAID_S:
        return None
    names = {"persons": "person records", "quarantine": "held items", "snapshots": "saved pages", "gold_pages": "saved evaluation pages"}
    gone = ", ".join(f"{s.lost[k]} {what if s.lost[k] != 1 else what[:-1]}" for k, what in names.items() if s.lost.get(k))
    n = s.lost.get("sources")
    did = [f"deleted {gone} as too old"] if gone else []
    if n:
        did.append(f"stopped {n} source{'' if n == 1 else 's'} as past the review date")
    return Reason("clock_was_ahead", f"This computer's clock went back by {(s.ahead - s.back_at) / 86400:.0f} days. By the later date the daemon had "
                                     f"{' and '.join(did)}. If the later date was the right one, set the clock right.", s.back_at, "degraded")


def _source_rows(home: Path) -> int:
    conn = None
    try:
        conn = _main_conn(home)
        return int(conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]) if conn else 0
    except sqlite3.Error:  # a full disk can keep SQLite from opening it too
        return 0
    finally:
        if conn:
            conn.close()


def _readable_now(home: Path, conn: sqlite3.Connection, now: float) -> tuple[int, float]:
    """The queued URLs the explorer may read now, by the rules of ``Frontier.next_batch`` and ``cycle.order_batch``: how many, and
    since when the oldest has been queued (0 and ``now`` when there is none)."""
    from .explorer.frontier import NOT_WAITING, Limits, stage_day_cap
    from .explorer.reach import orders as reach_orders
    from .fetch import both_names
    from .policy import host_of
    today = heartbeat.utc_day(now)
    waits = stored_waits(pace_path(home))
    found = conn.execute(f"""SELECT f.url AS url, f.order_id AS oid, COALESCE(s.stage, 'candidate') AS stage, s.day AS day, s.pages_day AS pages,
                                   f.added_at AS added, f.outcome AS outcome
                            FROM explorer_frontier f LEFT JOIN explorer_sites s ON s.site = f.site
                            WHERE f.status='queued' AND COALESCE(s.status, 'open')='open' AND {NOT_WAITING}
                         """, (now,)).fetchall()  # noqa: S608 — a constant
    try:
        limits = Limits.from_policy(Policy.load(home))
        found = [r for r in found if r["day"] != today or r["pages"] < stage_day_cap(r["stage"], limits)]
    except (PolicyError, ValueError, TypeError):
        pass  # the explorer does not start on a broken policy either: whatever is queued waits
    if any(r["oid"] is not None for r in found):
        left = reach_orders.running(home, conn, now).left
        found = [r for r in found if r["oid"] is None or left.get(r["oid"], 0) > 0]
    since = []
    for r in found:
        # a URL that waited, for its host or for itself, counts as queued from the end of that wait
        asked_after = (r["outcome"] or "").rpartition(" after ")[2].partition(" ")[0] if (r["outcome"] or "").startswith("busy ") else ""
        until = max([float(r["added"]), float(asked_after or 0.0), *(waits.get(n, 0.0) for n in both_names(host_of(r["url"])))])
        if until <= now:
            since.append(until)
    return len(since), min(since, default=now)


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


def _source_row_unreadable(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    conn = _main_conn(home)
    if conn is None:
        return None
    try:
        bad = unreadable_sources(conn)
    finally:
        conn.close()
    if not bad:
        return None
    name, column = next(iter(bad.items()))
    more = f" ({len(bad) - 1} more rows are like it)" if len(bad) > 1 else ""
    return Reason("source_row_unreadable", unreadable_text(_name(name), column) + more, now, "degraded")


def _sources_overdue(home: Path, now: float, excused: list[tuple[float, float]], *,
                     untested: frozenset[str] = frozenset()) -> Reason | None:
    conn = _main_conn(home)
    if conn is None:
        return None
    try:
        found = conn.execute("""SELECT s.name, s.adapter, s.next_due_at, s.interval_s, s.base_interval_s, s.state,
                                       MAX(a.admitted_at) AS admitted_at
                                FROM sources s JOIN admissions a ON a.source = s.name
                                WHERE s.enabled=1 AND s.health IN ('ok','suspect')
                                  AND s.name NOT IN (""" + UNREADABLE_SOURCES + """) GROUP BY s.name""").fetchall()  # noqa: S608
    finally:
        conn.close()
    late = []
    for r in found:
        if r["name"] in untested:  # ``source_stopped`` names it, with the cure
            continue
        since = _could_run_since(r, now)
        if (heartbeat.awake_s(excused, since, now) > OVERDUE_INTERVALS * max(1, int(r["interval_s"] or r["base_interval_s"] or 1))
                and not _adapter_is(r["adapter"], "on_demand")):
            late.append((since, r["name"]))
    if not late:
        return None
    since, first = min(late)
    more = f" and {len(late) - 1} more" if len(late) > 1 else ""
    return Reason("source_overdue", f"Source {_name(first)}{more} is overdue by more than "
                                    f"{OVERDUE_INTERVALS} intervals. `ninshubur run` reads what is due now.", since, "degraded")


def _could_run_since(r: sqlite3.Row, now: float) -> float:
    """The latest of a source's due time, its admission and the moment it was started again. Not ``updated_at``: the daemon
    writes that on every tick, so a source it never gets to would never be late. A start dated later than now was written by a clock that ran
    ahead, and says nothing."""
    from .ingest import RESUMED  # lazy, so health stays light
    try:
        resumed = json.loads(r["state"] or "{}").get(RESUMED)
    except (ValueError, AttributeError):
        resumed = None
    return max(float(r["next_due_at"]), float(r["admitted_at"]), float(resumed) if type(resumed) in (int, float) and resumed <= now else 0.0)


def _adapter_is(adapter: str, trait: str) -> bool:
    """A yes-or-no of the adapter's spec: ``on_demand`` (only a command asks its sources) or ``dynamic_hosts`` (each address
    is another site). No for an adapter this version doesn't have: ``source_failed`` names that source."""
    from .adapters.base import get_adapter  # lazy, so health stays light
    try:
        return bool(getattr(get_adapter(adapter).spec, trait))
    except KeyError:
        return False


def _source_stopped(home: Path, now: float, excused: list[tuple[float, float]], *,
                    untested: frozenset[str] = frozenset()) -> Reason | None:
    """Enabled, admitted sources the crawler no longer asks at all. One that was never admitted never started, and a fresh
    install's example sources are such: they raise no alarm. No run asks a page source (``gold build`` does), so nothing may
    have marked it when its review lapsed: its dates are read here."""
    from .ingest import _day  # lazy, so health stays light
    conn = _main_conn(home)
    if conn is None:
        return None
    try:
        found = conn.execute("""SELECT s.name, s.adapter, s.health, s.state, s.last_run_at, s.created_at, s.reviewed_at,
                                       s.review_every_days
                                FROM sources s WHERE s.enabled=1 AND s.health<>'disabled'
                                  AND s.name NOT IN (""" + UNREADABLE_SOURCES + """)
                                  AND EXISTS (SELECT 1 FROM admissions a WHERE a.source = s.name)
                                ORDER BY s.name""").fetchall()  # noqa: S608
    finally:
        conn.close()
    kinds: dict[str, list[str]] = {"quarantined": [], "review_overdue": [], "same_date": [], "untested": [], "broken": []}
    since = []
    for r in found:
        kind = r["health"]
        if kind == "broken" and _gone_line(r["state"], now) is not None:
            continue
        lapses = None if r["reviewed_at"] is None else r["reviewed_at"] + (r["review_every_days"] or 0) * 86400
        if kind in ("ok", "suspect", "review_overdue") and r["name"] in untested:
            kind = "untested"
        elif kind in ("ok", "suspect") and lapses is not None and lapses <= now and _adapter_is(r["adapter"], "on_demand"):
            kind = "review_overdue"
        elif kind == "review_overdue" and lapses is not None and lapses > now:
            kind = "same_date"  # current, and still no later than the date on record as lapsed: ``ingest._review_renewed``
        if kind not in kinds:
            continue
        day = f" ({_day(r['reviewed_at'])})" if kind == "same_date" else ""
        kinds[kind].append(_name(r["name"]) + day)
        if kind == "untested":  # when the config changed is not on record
            at = now
        elif kind == "review_overdue" and lapses is not None:
            at = lapses
        else:  # it was stopped by a run, and has had none since
            at = r["last_run_at"] or r["created_at"]
        since.append(min(float(at), now))
    if not since:
        return None
    said = []
    if kinds["quarantined"]:
        said.append(f"Quarantined: {_names(kinds['quarantined'])}; `ninshubur sources review NAME` shows why, and with "
                    "--clear it starts again.")
    if kinds["review_overdue"]:
        said.append(f"Past the review date: {_names(kinds['review_overdue'])}; re-check the terms, renew reviewed_at in the "
                    "trust block, then run `ninshubur sources test NAME`.")
    if kinds["same_date"]:
        said.append(f"Stopped by a review that lapsed, with no later date since: {_names(kinds['same_date'])}; re-check the terms, set "
                    "reviewed_at to a day later than the one shown and run `ninshubur sources test NAME`, or start it with "
                    "`ninshubur sources review NAME --clear`, which costs reputation.")
    if kinds["untested"]:
        said.append(f"Changed in the config (a renewed review, for one) and not tested since: {_names(kinds['untested'])}; "
                    "run `ninshubur sources test NAME`.")
    if kinds["broken"]:
        said.append(f"Broken: {_names(kinds['broken'])}; `ninshubur sources review NAME` shows why, and with --clear it "
                    "starts again.")
    return Reason("source_stopped", f"Nothing is fetched from {len(since)} source{'' if len(since) == 1 else 's'}. "
                                    f"{' '.join(said)} `ninshubur sources disable NAME` pauses one you don't need.",
                  min(since), "degraded")


def _source_failing(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    """Enabled sources that are asked and bring nothing (``schedule.note_no_answer``). One whose last run raised is in
    ``source_failed``, and one no longer asked is in ``source_stopped`` or ``address_gone``."""
    from .schedule import FAILED, no_answer  # lazy, so health stays light
    conn = _main_conn(home)
    if conn is None:
        return None
    hits, sites, one_host = [], [], False
    try:
        for r in conn.execute("SELECT name, adapter, state FROM sources WHERE enabled=1 AND health IN ('ok','suspect') ORDER BY name").fetchall():
            try:
                state = json.loads(r["state"] or "{}")
            except ValueError:
                continue
            rec = no_answer(state)
            if rec is None or FAILED in state:
                continue
            awake = heartbeat.awake_s(excused, rec["since"], now)
            if not any(rec["n"] >= runs and awake >= seconds for runs, seconds in FAILING_AFTER):
                continue
            hits.append((float(rec["since"]), f"{_name(r['name'])} ({rec['n']} runs, the last: {_name(rec.get('last') or 'no code')})"))
            if _adapter_is(r["adapter"], "dynamic_hosts"):
                sites.append(_name(r["name"]))
            else:
                one_host = True
    finally:
        conn.close()
    if not hits:
        return None
    said = [f"No good answer for a day or longer: {_names([text for _, text in hits])}."]
    if one_host:
        said.append("`ninshubur look NAME` asks once and shows what comes back; if it is well again, `ninshubur run --source NAME` "
                    "reads it and ends this line.")
    for n in sites[:1]:  # a site that failed three times is not asked again, so a run alone would ask nothing
        said.append(f"`ninshubur sources review {n}` lists its sites; for one that is well again, `ninshubur sources review {n} "
                    f"--clear-event UID` and then `ninshubur run --source {n}` read it and end this line.")
    said.append("`ninshubur sources disable NAME` pauses a source.")
    return Reason("source_failing", " ".join(said),
                  min(at for at, _ in hits), "degraded")


def _gone_line(raw: str | None, now: float) -> tuple[float, str] | None:
    """(since, text) when a source's state holds an address gone, a streak of refused follow-up links or the floor's mark."""
    from .schedule import FLOOR, floor_text, followups, followups_text, gone_addresses, gone_text  # the crawler's own counting; lazy, so health stays light
    try:
        state = json.loads(raw or "{}")
        if line := gone_text(state):
            return min((g["since"] or now) for g in gone_addresses(state)[1]), line
        if line := followups_text(state):  # the source is broken for it: five runs in a row with a refused follow-up link
            return float(followups(state)["since"]), line
        if line := floor_text(state):  # broken by the floor: ``main``'s rule, five runs failing with a 401/403/404/410 in the run
            return float(state[FLOOR]["since"]), line
    except (ValueError, TypeError, AttributeError):
        pass
    return None


def _address_gone(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    """An enabled source has an address the crawler stopped asking (five answers of 401/403/404/410 in a row, G43). The
    text is the one ``status`` prints for it; the address is shown without its scheme, as the fetch log holds it."""
    conn = _main_conn(home)
    if conn is None:
        return None
    try:
        found = conn.execute("SELECT name, state FROM sources WHERE enabled=1 ORDER BY name").fetchall()
    finally:
        conn.close()
    hits = [(gone[0], _name(r["name"]), gone[1]) for r in found if (gone := _gone_line(r["state"], now)) is not None]
    if not hits:
        return None
    (since, name, line), *rest = sorted(hits)
    more = f" ({len(rest)} more sources have addresses gone: {_names([n for _, n, _ in rest])})" if rest else ""
    return Reason("address_gone", f"Source {name}: {_plain(line)}{more}", float(since), "degraded")


def _feed_unread(home: Path, now: float, excused: list[tuple[float, float]]) -> Reason | None:
    """A feed left out for its own encoding or size (``schedule.UNREAD_FEEDS``), while the rest of its source is read."""
    from .schedule import UNREAD_FEEDS, unread_feeds_text  # lazy, so health stays light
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
            text = unread_feeds_text(_name(r["name"]), state)
            if text:
                hits.append((min(float(v["since"]) for v in state[UNREAD_FEEDS].values()), _plain(text, 600), _name(r["name"])))
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
    if not hits:
        return None
    (since, text, name), *rest = sorted(hits)
    more = f" {len(rest)} more sources do too: {_names([n for _, _, n in rest])}." if rest else ""
    return Reason("feed_unread", f"{text}{more} `ninshubur sources review {name}` lists them.", since, "degraded")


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
                hits.append((float(state[FAILED]["at"]), text, _name(r["name"])))
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
    if not hits:
        return None
    (since, text, _), *rest = sorted(hits)
    more = f" ({len(rest)} more sources failed too: {_names([n for _, _, n in rest])})" if rest else ""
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
