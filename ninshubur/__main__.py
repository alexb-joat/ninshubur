# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""ninshubur command line."""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import errno
import json
import os
import random
import sqlite3
import sys
import time
from datetime import datetime
from functools import cached_property
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from . import __version__, admission, control, ordercli, orders, recipecli, resultfeed
from .adapters.base import all_adapters, get_adapter, run_projection, source_hosts
from .analyze import qualify as qualifier
from .analyze.suggest import TOP, Suggester
from .boardcmd import add_command as add_boards_command
from .companies import ALIASES_FILE, evidence_items
from .companies import companies as company_list
from .companies import dupes as company_dupes
from .config import TOP_KEYS, ConfigError, SourceConfig, amount, load_config
from .db import connect, connect_readonly, db_path, j, one, rows, uj, unreadable_sources, unreadable_text
from .envvars import FOLDER_VARS, load_dotenv
from .explorer import cli as explorecli
from .explorer.cli import add_commands as add_explore_commands
from .export import STATUS_ORDER, calendar_day, parse_since, prospects_for_event, stored_day, weekly_digests
from .export import export as export_files
from .export_facts import export_provider_facts
from .feedback import Feedback, FeedbackError
from .fetch import Fetcher, RobotsCache, reviewed_prefix
from .home import data_home, default_home, ensure_home, private_files
from .ingest import Ingestor
from .labelsheet import LabelSheetError
from .labelsheet import meta_path as label_meta_path
from .labelsheet import read_sheet as read_label_sheet
from .labelsheet import write as write_label_sheet
from .live import HUB
from .llm import LLMClient, LLMError, cloud_name, reply_limit, slot_from_config
from .logs import write_private
from .look import add_command as add_look_command
from .ordercli import add_commands as add_order_commands
from .ordersheet import add_verbs as add_order_sheet_verbs
from .ordertry import add_verbs as add_order_try_verbs
from .policy import Policy, PolicyError, host_of
from .profiles import PROFILE_KEYS, ProfileError, load_profiles, load_qualify_file
from .recipecli import add_commands as add_recipe_commands
from .replay import NoReplayFolder
from .runreport import run as run_report
from .schedule import (
    DROPPED_EVENTS,
    CrawlBusy,
    Scheduler,
    SourcePaused,
    budgets,
    failure_text,
    health_label,
    per_source_stats,
    status_summary,
    unread_feeds_text,
)
from .schemas import SchemaError, check_registry
from .settings import add_commands as add_settings_commands
from .sinks.ics import IcsSink
from .termsafe import guarded_output

REPO_FILES = "https://github.com/alexb-joat/ninshubur/blob/main"  # the example files: a pip install does not have them


class App:
    """Everything a command needs, built once. Fails closed on policy, config or schema errors. ``_main`` has read the
    ``.env`` before; the demo, which must not, builds this by itself."""

    def __init__(self, *, transport=None, verbose: bool = False, quiet_overlay: bool = False, starts_daemon: bool = False):
        if starts_daemon:  # first, so that a start one of the next lines refuses is not taken for a stop on purpose
            control.daemon_starts(data_home())
        self.home = ensure_home(data_home())
        self.policy = Policy.load(self.home)
        self.cfg = load_config(self.home, policy=self.policy, quiet_overlay=quiet_overlay)
        self.profiles = load_profiles(self.home)
        check_registry()
        self._transport = transport
        # One clock for every component, so a test (or a replay) can pin it in one place.
        self.now = time.time
        tz_name = str(self.cfg.get("timezone", default="UTC"))
        try:
            self.tz = ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, ValueError):  # "" or a path is a ValueError
            print(f"warning: time zone {tz_name!r} not found (on Windows: pip install tzdata); using UTC", file=sys.stderr)
            self.tz = ZoneInfo("UTC")
        self.verbose = verbose

    # Main's database and what is built on it open on first use. ``_main`` opens it up front unless the command sets
    # ``main_db=False`` (the explorer's run, check, status, stop, resume): those never open ninshubur.db, and the
    # explorer's service can't write there.
    @cached_property
    def conn(self):
        return connect(self.home)

    @cached_property
    def fetcher(self) -> Fetcher:
        return Fetcher(self.conn, self.policy, self.cfg, self.home, transport=self._transport, now=self.now)

    @cached_property
    def ingestor(self) -> Ingestor:
        return Ingestor(self.conn, self.policy, self.cfg, self.home, now=self.now)

    @cached_property
    def scheduler(self) -> Scheduler:
        return Scheduler(self.conn, self.policy, self.cfg, self.home, self.fetcher, self.ingestor, now=self.now,
                         rng=random.Random())  # noqa: S311 — scheduling jitter / resampling, not security

    @cached_property
    def suggester(self) -> Suggester:
        return Suggester(self.conn, self.policy, self.cfg, self.profiles, now=self.now, home=self.home)

    @cached_property
    def sinks(self) -> list:
        return [IcsSink(self.conn, self.home, str(self.cfg.get("sinks", "ics", "path", default="feeds/timings.ics")),
                        now=self.now), resultfeed.FeedSink(self.conn, self.home, self.tz, self.now)]

    @cached_property
    def feedback(self) -> Feedback:
        return Feedback(self.conn, self.sinks, now=self.now)

    def local(self, ts: float | None) -> str:
        if not ts:
            return "-"
        return datetime.fromtimestamp(ts, self.tz).strftime("%Y-%m-%d %H:%M")

    def day(self, ts: float | None) -> str:
        return stored_day(ts, self.tz)


# --- commands --------------------------------------------------------------------------------
def refused_while_stopped(app: App) -> int | None:
    """2, after printing why, when the global STOP file exists: a command that would fetch refuses before anything else."""
    line = control.refuse_if_stopped(app.home, app.local)
    if line is None:
        return None
    print(f"refused: {line}", file=sys.stderr)
    return 2


def _other_default(home: Path) -> Path | None:
    """The default data folder when it exists and is not ``home``: a service installed without the variable uses it."""
    try:
        other = default_home()
        return other if other.is_dir() and other.resolve() != home.resolve() else None
    except (OSError, RuntimeError):
        return None


def _say(text: str, out=None) -> None:
    """Tell what `stop` or `resume` did. Telling is a step of its own: a terminal that can't show a letter or a full
    disk behind the output must not turn what was done into an error."""
    out = out or sys.stdout
    try:
        try:
            print(text, file=out, flush=True)
        except UnicodeError:
            encoding = getattr(out, "encoding", None) or "ascii"
            print(text.encode(encoding, "replace").decode(encoding), file=out, flush=True)
    except (OSError, ValueError):
        with contextlib.suppress(OSError, ValueError, AttributeError):  # or the flush at exit fails and changes the exit code
            os.dup2(os.open(os.devnull, os.O_WRONLY), out.fileno())


def _holds(home: Path) -> bool:
    """Whether the crawlers' own check refuses to fetch for this folder."""
    try:
        return control.refuse_if_stopped(home) is not None
    except (OSError, ValueError):
        return False


def cmd_stop(args, app) -> int:
    """Stop all fetching: the daemon, ``run``, ``lookup`` and the explorer refuse every request until ``resume``."""
    unread = getattr(args, "env_unread", None)
    home, known, was, failed = os.environ.get("NINSHUBUR_HOME") or "~/.ninshubur", False, None, None
    try:
        home, known = data_home().absolute(), True
        was = control.read_stop(home)
        control.stop(home, args.reason, by="alex", now=time.time())
    except (OSError, RuntimeError, ValueError) as e:  # RuntimeError: a ~name that is no user
        failed = getattr(e, "strerror", None) or e
    stopped = known and _holds(home)
    if known and not stopped:  # no room for the note, maybe: the file is the switch, so an empty one stops too
        with contextlib.suppress(OSError):
            home.mkdir(parents=True, exist_ok=True)
            control.stop_path(home).touch(mode=0o600)
        stopped = _holds(home)
    if stopped:
        note = control.read_stop(home) or {}
        if was:
            _say(control.stopped_line(home) + " (already stopped; the first note is kept)")
        elif failed and not control.stop_path(home).stat().st_size:
            _say(f"stopped, but the reason is missing: it could not be written ({failed}). The empty STOP file stops all "
                 "fetching all the same; nothing starts until `ninshubur resume`.")
        else:
            _say(f"stopped: {note.get('reason')}. A running fetch halts at its next request; nothing starts until `ninshubur resume`.")
        _say(f"data folder: {home}")
        if other := _other_default(home):
            _say(f"The default folder {other} was not touched, and a service may use it; to stop that one too: "
                 f"{_with_folder('~/.ninshubur', 'stop')}")
        _say("coarser switch, if the service is installed: systemctl --user stop ninshubur.service")
    else:
        _say(f"NOT stopped: the STOP file could not be written in {home}: {failed}. Make that folder writable for you, or "
             "name the right one in NINSHUBUR_HOME, and run `ninshubur stop` again.", sys.stderr)
    if unread:
        _say(f"warning: {unread}. That file may name another data folder; this command acted only on {home}. For the other one "
             f"type: {_with_folder('/path/to/that/folder', 'stop')}", sys.stderr)
    return 3 if unread or not stopped else 0


def cmd_health(args, app) -> int:
    """ok, degraded or stopped, each with its reasons and since when. Exit code 0, 1 or 2."""
    from . import health
    if args.no_daemon:
        known = control.read_heartbeat(data_home()) is not None
        if known and not control.end_heartbeat(data_home(), anyone=True):
            print("health: the data folder can't be written, so nothing was changed", file=sys.stderr)
            return 1
        print("health: a daemon that doesn't run is no longer reported, until one runs again" if known else
              "health: no daemon ever ran in this data folder, so none is missed")
        return 0
    now = time.time()
    h = health.read(data_home(), now)
    if args.json:
        print(json.dumps(h.as_json(), ensure_ascii=False))
    else:
        tz = ZoneInfo("UTC")
        local = lambda t: datetime.fromtimestamp(t, tz).strftime("%Y-%m-%d %H:%M UTC")  # noqa: E731
        print("\n".join(health.lines(h, local)))
    return health.STATES.index(h.state)


def cmd_uptime(args, app) -> int:
    """Of the cycles due while the machine was awake and online, the share that worked; n; the excused hours."""
    from . import uptime
    rep = uptime.read(data_home(), time.time(), args.days)
    if args.json:
        print(json.dumps(rep.as_json()))
    else:
        tz = ZoneInfo("UTC")
        print("\n".join(uptime.lines(rep, lambda t: datetime.fromtimestamp(t, tz).strftime("%Y-%m-%d %H:%M UTC"))))
    return 0


def cmd_score(args, app) -> int:
    """How the crawler performed over N days, each number with its n; stores today's row, one a day."""
    from . import score
    home, now = data_home(), time.time()
    code = 0
    try:
        if args.losses:
            rep = score.losses(home, now, args.days)
            print(json.dumps(rep) if args.json else "\n".join(score.loss_lines(rep)))
            return 0
        if not args.no_store:
            try:
                score.store_today(home, now)
            except OSError as e:
                print(f"today's row was not stored: cannot use {e.filename or score.store_path(home)}: {e.strerror or type(e).__name__}; "
                      "make the file and its folder readable and writable for you", file=sys.stderr)
                code = 1
            except score.HistoryUnreadable as e:
                print(f"today's row was not stored: cannot use {score.store_path(home)}: {e}", file=sys.stderr)
                code = 1
        s = score.summary(home, now, args.days)
    except score.Unreadable as e:
        print(f"score: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(s))
    else:
        print("\n".join(score.lines(s) + [""] + score.table(s)))
    return code


def cmd_bench(args, app) -> int:
    """Real orders on a hand-written offline web, scored (ninshubur/bench.py); reads no data folder."""
    from . import bench
    return bench.main(as_json=args.json, write_baseline=args.write_baseline, against=args.against, samples=args.samples)


def whole_days(text: str) -> int:
    try:
        days = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number of days") from None
    from .heartbeat import KEEP_DAYS
    if not 1 <= days <= KEEP_DAYS:
        raise argparse.ArgumentTypeError(f"days must be 1 to {KEEP_DAYS} (heartbeats are kept {KEEP_DAYS} days)")
    return days


def cmd_uptime_backfill(args, app) -> int:
    """Rebuild the explorer's hourly history before the first real heartbeat from the frontier's fetched_at. A preview
    unless --write; reads the explorer database and never writes `logs/beats/`."""
    from . import uptime_backfill as ub
    home, now = data_home(), time.time()
    try:
        conn = ub.open_frontier(home)
    except (FileNotFoundError, sqlite3.Error):
        print("uptime-backfill: no explorer database to read, so there is nothing to rebuild", file=sys.stderr)
        return 1
    try:
        stop = ub.cutoff(home, now)
        beats = ub.reconstruct(conn, stop)
    except sqlite3.Error as e:
        print(f"uptime-backfill: could not read the frontier ({type(e).__name__})", file=sys.stderr)
        return 1
    finally:
        conn.close()
    tz = ZoneInfo("UTC")
    fmt = lambda t: datetime.fromtimestamp(t, tz).strftime("%Y-%m-%d %H:%M UTC")  # noqa: E731
    if not beats:
        print("uptime-backfill: no whole hour with a page read before the first real heartbeat; nothing to rebuild")
        return 0
    worked = sum(1 for b in beats if b["worked"])
    lost = sum(1 for b in beats if b["due"] and not b["worked"])
    print(f"uptime-backfill: {len(beats)} hours from {fmt(beats[0]['at'])} to {fmt(stop)}: {worked} with a page read, "
          f"{lost} with URLs waiting and none read (lost), {len(beats) - worked - lost} with nothing waiting")
    if args.write:
        print(f"wrote {ub.write(home, beats)} (reconstructed, apart from logs/beats/); `ninshubur uptime` now shows it on its own line")
    else:
        print("preview only; nothing written. Add --write to keep it.")
    return 0


def positive_days(text: str) -> float:
    try:
        days = float(text)
    except ValueError:
        days = 0.0
    if not 0 < days <= 365:
        raise argparse.ArgumentTypeError("days must be a number above 0 and at most 365")
    return days


def cmd_serve(args, app) -> int:
    from . import web
    return web.run(args.port)


def cmd_demo(args, app) -> int:
    from . import demo
    return demo.run(args.dir, args.port, open_browser=not args.no_open, check=args.check)


def cmd_resume(args, app) -> int:
    home = data_home().absolute()
    note = control.read_stop(home)
    if note is None:
        _say("fetching isn't stopped; nothing to do")
    elif args.dry_run:
        _say(control.stopped_line(home).replace("starts it again", "would start it again"))
    else:
        try:
            control.resume(home, now=time.time())
        except ValueError:  # the log line can't hold a reason that is no text; the switch is what counts
            if control.stop_path(home).exists():
                raise
        _say(f"resumed; fetching was stopped by {note['by']}: {note['reason']}")
    _say(f"data folder: {home}")
    return 0


def _paid_models(cfg) -> list[tuple[str, str | None]]:
    """The slot and name of every model an enabled remote slot can be asked for."""
    out: list[tuple[str, str | None]] = []
    if cfg.get("llm", "router", "enabled"):
        out += [("router", str(m)) for m in cfg.get("llm", "router", "models", default={}) or {}]
    if cfg.get("llm", "cloud", "enabled"):
        out.append(("cloud", None))
    return out


def cmd_check(args, app: App) -> int:
    print(f"ninshubur {__version__}")
    print(f"home      {app.home}")
    print(f"config    {app.cfg.path or '(defaults; no config.yaml found)'}")
    for key in sorted(str(k) for k in app.cfg.data if k not in TOP_KEYS):
        print(f"  note: ignored {key}: not a key of config.yaml")
    print(f"policy    shipped + {'user tightening' if (app.home / 'policy.yaml').is_file() else 'no user policy'}")
    for t in app.policy.tightened:
        print(f"  in effect: {t}")
    for n in app.policy.notes:
        print(f"  note: {n}")
    if (app.home / "policy.yaml").is_file():
        print("  a running daemon read policy.yaml when it started: after a change, stop it and start it again")
    print(f"schemas   {len(check_registry())} loaded")
    print(f"adapters  {', '.join(sorted(all_adapters()))}")
    print(f"profiles  {', '.join(app.profiles) or '(none; add profiles.yaml for suggestions)'}")
    now = app.now()
    bad = 0
    for src in app.cfg.sources.values():
        try:
            spec = get_adapter(src.adapter).spec
        except KeyError as e:
            print(f"  source {src.name}: {e.args[0]}")
            bad += 1
            continue
        due = src.review_due_at()
        flag = "REVIEW OVERDUE" if due is not None and due <= now else f"review due {app.day(due)}"
        if src.enabled and admission.current(app.conn, src) is None:  # a warning, like an overdue review: it does not fail the check
            flag += f"  NOT ADMITTED: run `ninshubur sources test {src.name}`"
        if src.schema_id not in spec.schemas and src.schema_id != spec.schema:
            print(f"  source {src.name}: schema {src.schema_id} is not one of {spec.schemas}")
            bad += 1
        extra = f"  +{len(app.cfg.watched[src.name])} board(s) from boards.yaml" if app.cfg.watched.get(src.name) else ""
        print(f"  source {src.name:<20} {src.adapter:<12} tier {src.tier}  {flag}{extra}")
    if app.suggester.aliases_error:
        print(f"  aliases: {app.suggester.aliases_error}")
        bad += 1
    for slot, model in _paid_models(app.cfg):  # the same functions `qualify` asks, so the two can't disagree
        try:
            reply_limit(slot_from_config(app.cfg, slot, model), 1)
        except LLMError as e:
            print(f"  model {model or '(none)'} on slot {slot}: {e.message}")
            bad += 1
    print("llm       local endpoint configured; Tier B/C off in this phase")
    print("ok" if bad == 0 else f"{bad} problem(s)")
    return 0 if bad == 0 else 1


async def _no_pause(_seconds: float) -> None:
    """A replay reads local files, so there is no server to be polite to: the per-host pause is skipped."""


def use_replay(app: App, transport, resolve, *, pace: bool = False) -> None:
    """Fetch from fixtures instead of the network. The daemon's "is the network back?" check is skipped too: it resolves
    real host names, and a replay needs no network. ``pace``: keep the per-host pause and book the shared clock, as the
    demo does so its Crawler screen shows the pause; otherwise a replay neither waits nor books, and leaves the live
    crawl's dates, page marks and stored items as they were."""
    app.fetcher = Fetcher(app.conn, app.policy, app.cfg, app.home, transport=transport, resolve=resolve,
                          **({} if pace else {"sleep": _no_pause}))
    if not pace:
        app.scheduler.replayed, app.scheduler.ingestor.replaying = {}, True
        app.fetcher.gate.shared = None  # no request leaves this fetcher, so it takes no turn on the real hosts' clock
    app.fetcher.offline = True  # no connection can leave this fetcher, so the admission gate lets its runs through
    app.scheduler.fetcher = app.fetcher
    app.scheduler.reachable = lambda host: True


def per_tick_limit(value, default: int = 256) -> int:
    """``relevance.embeddings.per_tick`` as a count: a whole number, 0 (embed nothing) or more; a negative number is 0.
    Anything that is not a number (text, a list, nothing) is the default, so one bad line in the config does not stop
    the daemon's embedding step."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return default
    if isinstance(value, int):
        return max(0, value)
    try:
        n = int(float(value))
    except (ValueError, OverflowError):
        return default
    return max(0, n)


async def embed_new_items(app: App) -> None:
    """The daemon's step before suggestions, when relevance.embeddings.enabled: embed up to ``per_tick`` new items
    (newest first) on the local slot and refit the scales that are due. A failure is logged to policy.jsonl and the
    tick goes on; items without a vector are scored by the lexical formula until a later tick embeds them."""
    from .analyze import embed

    model = str(app.cfg.get("llm", "local", "embed_model", default="") or "")
    per_tick = per_tick_limit(app.cfg.get("relevance", "embeddings", "per_tick", default=256))
    try:
        async with LLMClient(app.conn, app.policy, app.cfg, app.home, now=app.now) as client:
            await embed.fill(app.conn, client.embed, model, app.profiles, prefixes=embed.prefixes(app.cfg), limit=per_tick)
    except Exception as e:  # noqa: BLE001 - whatever goes wrong here, the tick still rebuilds suggestions and sinks
        app.scheduler.ingestor.policy_log.write({"event": "embed_error", "error": getattr(e, "code", type(e).__name__),
                                                 "detail": str(e)[:200]})


def prepare_daemon(app: App) -> None:
    """What the daemon does after each tick (rebuild suggestions, write the sinks and weekly digests) and its profile watch."""
    def after_tick() -> None:
        built = app.suggester.build_all(age_now=app.scheduler.ingestor.age_now())
        if HUB.on:
            HUB.emit("suggestion", verdict="built", reason=f"{len(built)} suggestions rebuilt after the tick", count=len(built))
        for sink in app.sinks:
            sink.write_all()
        kept: list[Path] = []
        for path in weekly_digests(app.conn, app.suggester, app.home, list(app.profiles), app.now(), app.tz, kept=kept):
            print(f"weekly digest written: {path}")
        for path in kept:
            print(f"  the changed file that was there is kept as {path}")
    app.scheduler.after_tick = after_tick
    if app.cfg.get("relevance", "embeddings", "enabled", default=False):
        app.scheduler.before_suggest = lambda: embed_new_items(app)
    app.scheduler.watch_profiles(app.profiles, on_change=lambda: setattr(app.suggester, "resolver", app.suggester._load_resolver()))


def _listing(app: App, name: str) -> list[str]:
    from .adapters.base import get_adapter, listing

    src = app.cfg.sources[name]
    adapter = get_adapter(src.adapter)
    if not hasattr(adapter, "listing"):
        return []
    found = rows(app.conn, "SELECT kind, title, url, text, published_at, fetched_at, attrs FROM items WHERE source=? AND tainted=0 AND held=0",
                 (name,))
    state = one(app.conn, "SELECT state FROM sources WHERE name=?", (name,))
    return listing(adapter, src, [{**r, "attrs": uj(r["attrs"])} for r in found], uj(state["state"]) if state else {})


def cmd_run(args, app: App) -> int:
    if (code := refused_while_stopped(app)) is not None:
        return code
    if args.replay:
        from .replay import replay_resolver, replay_transport
        use_replay(app, replay_transport(Path(args.replay)), replay_resolver)
    if args.daemon:
        prepare_daemon(app)
        print(f"daemon: tick every {app.cfg.get('scheduler', 'tick_s')}s; Ctrl-C to stop")
        try:
            with control.mark_stop_signals(app.home):
                asyncio.run(app.scheduler.daemon())
        except KeyboardInterrupt:
            control.end_heartbeat(app.home)
        return 0
    try:
        reports = asyncio.run(app.scheduler.run_once(force=args.force, only=args.source))
    except KeyError as e:
        print(e.args[0], file=sys.stderr)  # a KeyError prints its message in quotes
        return 2
    except SourcePaused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    except CrawlBusy as e:
        who = e.holder() or "a process"
        print(f"refused: another crawl is running on this data folder ({who} holds {e.args[0]}); run again when it ends",
              file=sys.stderr)
        return 2
    if not reports:
        print(_why_nothing_ran(app, forced=args.force))
    when = lambda r: "next: not moved by a replay" if args.replay else f"next {app.local(r.next_due_at)}"  # noqa: E731
    for r in reports:
        again = f" ({r.reread} read again)" if r.reread else ""
        print(f"{r.source:<20} fetched {r.fetched} changed {r.changed} unchanged {r.unchanged}{again} refused {r.refused} errors {r.errors} "
              f"| stored {r.stored} dropped {r.dropped} held {r.held} | health {r.health} | {when(r)}"
              + "".join(f" | {text}" for text in (r.note, failure_text(r)) if text))
    for r in reports:
        for line in _listing(app, r.source):
            print(line)
    swept = app.scheduler.retention_sweep() or {}
    if swept.pop("gold_busy", None):      # row G64: not stamped, so the next sweep makes it again
        from .gold import pages
        print(f"NOT SWEPT: another gold command held {app.home / 'gold' / pages.LOCK} for more than {pages.LOCK_WAIT_S:g} s, so "
              "saved pages older than retention.gold_pages_days were not deleted; the next sweep tries again", file=sys.stderr)
    if not_read := swept.pop("gold_folders_not_read", None):     # row G64: the person is told, by name; the log has a count
        print(f"NOT SWEPT: {len(not_read)} folder(s) under {app.home / 'gold'} could not be read, so saved pages in them may "
              f"be older than retention.gold_pages_days: {', '.join(not_read)}. Make them readable, or delete them by hand",
              file=sys.stderr)
    if any(swept.values()):
        print("retention sweep: removed " + ", ".join(f"{v} {k}" for k, v in swept.items() if v))
    if line := _waiting_offers(app):
        print(line)
    built = app.suggester.build_all()
    for s in app.sinks:
        s.write_all()
    rg = app.suggester.last_regroup
    print(f"suggestions: {len(built)} built; `ninshubur suggest` to review"
          + (f"; {rg['expire']} per-posting hiring suggestion(s) expired, now one per company" if rg.get("expire") else ""))
    return 0


def _badges(s: dict) -> str:
    tier = max((e.get("tier", 3) for e in s["evidence"]), default=3)  # the weakest evidence sets the badge
    b = [f"T{tier}"]
    if tier >= 2:
        b.append("unverified")
    if s["status"] == "held":
        b.append(f"held:{s.get('held_reason')}")
    if s.get("exploring"):
        b.append("exploring")
    return " ".join(b)


def _print_suggestion(app: App, s: dict, full: bool = False) -> None:
    print(f"#{s['id']} [{s['kind']}] {s['title']}  ({_badges(s)})")
    print(f"    value {s['est_value']:.0f} USD  cost {s['est_cost']:.0f} USD  roi {s['roi']:.1f}  confidence {s['confidence']:.2f}"
          f"  profile {s.get('profile') or '-'}")
    win = ""
    if s.get("best_window_start"):
        win = f" (best: {calendar_day(s['best_window_start'])} to {calendar_day(s['best_window_end'])})"
    print(f"    due {calendar_day(s.get('deadline'))}{win}  expires {calendar_day(s['expires_at'])}")
    for r in s["reasons"][: None if full else 2]:
        print(f"    - {r}")
    if full:
        print("    steps:")
        for i, st in enumerate(s["steps"], 1):
            print(f"      {i}. {st}")
        print("    evidence:")
        for e in s["evidence"]:
            vals = ", ".join(f"{k}={v}" for k, v in e.get("values", {}).items())
            print(f"      {e.get('url')}  [{e.get('source')} T{e.get('tier')}] fetched {app.local(e.get('fetched_at'))}  {vals}")
        print(f"    status {s['status']}  created {app.local(s['created_at'])}")
        if s["kind"] == "conference_prospecting" and s["entity_keys"]:
            pr = prospects_for_event(app.conn, s["entity_keys"][0][6:])
            print(f"    prospects ({len(pr)}, unverified; verify role and company before contact):")
            for r in pr:
                flag = " [page held]" if r.get("page_held") else ""
                print(f"      {r['role']:<9} {r['name'][:32]:<32} {(r.get('title') or '')[:28]:<28} {(r.get('company') or r.get('domain') or '')[:28]:<28} "
                      f"{(r.get('handle') or '')[:44]:<44} {r['source_url'][:50]}{flag}")
            print("    full list: ninshubur export prospects --event " + s["entity_keys"][0][6:])


def _minutes(text: str) -> int:
    """``45m``, ``45``, ``2h`` or ``1.5h`` as whole minutes (an argparse type)."""
    s = text.strip().lower()
    try:
        minutes = int(float(s[:-1]) * 60) if s.endswith("h") else int(s.removesuffix("m"))
    except (ValueError, OverflowError):  # not a number, or an infinite one
        minutes = 0
    if minutes < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a length of time; write minutes (45m) or hours (2h, 1.5h)")
    return minutes


def _one_or_more(text: str) -> int:
    try:
        n = int(text)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number of 1 or more")
    return n


def _minutes_spent(text: str) -> int:
    try:
        n = int(text)
    except ValueError:
        n = -1
    if not 0 <= n <= 10080:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number of minutes from 0 to 10080 (a week)")
    return n


def _usd_cap(text: str) -> float:
    n = amount(text)
    if n is None:
        raise argparse.ArgumentTypeError(f"{text!r} is not an amount: give US dollars as a number of 0 or more, such as 0.50")
    return n


def _no_sources(app: App) -> str:
    return (f"no sources configured: list them under `sources:` in {app.home / 'config.yaml'} (examples: {REPO_FILES}/config.example.yaml) "
            "or add one with `ninshubur sources add`")


def _why_nothing_ran(app: App, *, forced: bool) -> str:
    """One line for a ``run`` that asked no source: the reason that holds, and the next step."""
    if not app.cfg.sources:
        return _no_sources(app)
    if not any(src.enabled for src in app.cfg.sources.values()):
        return "nothing to run: every source is paused; `ninshubur sources enable NAME` resumes one"
    if forced:
        return "nothing to run: no source can run now; `ninshubur status` says why for each"
    return "nothing due (use --force to run anyway)"


def _why_no_suggestions(args, app: App) -> str:
    """One line for an empty ``suggest``: the reason that holds, and the next step where there is one."""
    word = "held" if args.held else "new"
    status = (word,)
    if args.plan and (left := app.suggester.list(status=status, profile=args.profile, kind=args.kind, top=1000, explore=False)):
        shortest = min(float(s["cost_parts"].get("human_minutes", 0)) for s in left)
        return f"no suggestion fits in {args.plan} min; the shortest takes {shortest:.0f} min"
    counts = {r["status"]: r["n"] for r in rows(app.conn, "SELECT status, COUNT(*) AS n FROM suggestions GROUP BY status ORDER BY status")}
    filters = " and ".join(f"{name} {value}" for name, value in (("profile", args.profile), ("kind", args.kind)) if value)
    if filters and counts.get(word):
        return f"no {word} suggestions of {filters}; {counts[word]} {word} without that filter"
    if args.held:
        return "no suggestions held"
    if counts:
        return "no new suggestions; the others are: " + ", ".join(f"{k} {n}" for k, n in counts.items())
    if not app.cfg.sources:
        return "no suggestions yet; " + _no_sources(app)
    if waiting := [n for n, c in app.cfg.sources.items() if c.enabled and admission.current(app.conn, c) is None]:
        return (f"no suggestions yet; not admitted, so not fetched: {', '.join(waiting)}. Run `ninshubur sources test --all`, "
                "then `ninshubur run`")
    if one(app.conn, "SELECT 1 FROM sources WHERE last_run_at IS NOT NULL UNION ALL SELECT 1 FROM fetches LIMIT 1") is None:
        return "no suggestions yet; run `ninshubur run` first"
    return "no suggestions: nothing fetched so far matches a profile; `ninshubur profiles check` says what each profile can feed"


def cmd_suggest(args, app: App) -> int:
    if args.regroup_dry_run:
        rg = app.suggester.regroup(dry_run=True)
        total = sum(rg["new_rows"].values())
        print(f"dry run, nothing written: {rg['live_per_posting']} live per-posting hiring suggestion(s)")
        print(f"  {rg['expire']} of them belong to {rg['companies']} company key(s) and expire on the next `ninshubur run`")
        print(f"  {total} per-company suggestion row(s) will be created"
              + (": " + ", ".join(f"{p} {n}" for p, n in rg["new_rows"].items()) if rg["new_rows"] else ""))
        print(f"  {rg['moved']} live per-company suggestion(s) whose postings moved to another key (an alias) expire")
        print(f"  {rg['past_expiry']} are past their own expiry date and expire on the next run anyway")
        print(f"  {rg['stay_live']} cover no posting that still qualifies; they stay live until their own expiry date")
        print(f"  {rg['decided_untouched']} per-posting suggestion(s) a person accepted, dismissed or marked done stay untouched")
        return 0
    status = ("held",) if args.held else ("new",)
    kw = {"status": status, "profile": args.profile, "kind": args.kind}
    items = app.suggester.plan(args.plan, **kw) if args.plan else app.suggester.list(top=args.top, **kw)
    if not items and args.profile and args.profile not in app.profiles:  # one that left profiles.yaml still lists what it has
        print(f"unknown profile {args.profile!r}; known: {', '.join(app.profiles) or 'none'}", file=sys.stderr)
        return 2
    if not args.plan and not args.held and (why := app.suggester.exploration()[1]):
        print(f"warning: {why}", file=sys.stderr)
    if args.json:
        print(json.dumps(items, indent=2, default=str))
        return 0
    if not items:
        print(_why_no_suggestions(args, app))
        return 0
    if args.plan:
        mins = sum(i["cost_parts"].get("human_minutes", 0) for i in items)
        print(f"plan for {args.plan} min: {len(items)} suggestion(s), {mins:.0f} min, "
              f"{sum(i['est_value'] for i in items):.0f} USD expected value")
    for s in items:
        _print_suggestion(app, s)
    return 0


def cmd_show(args, app: App) -> int:
    s = app.suggester.get(args.id)
    if not s:
        print(f"no suggestion {args.id}", file=sys.stderr)
        return 2
    _print_suggestion(app, s, full=True)
    return 0


def cmd_feedback(args, app: App) -> int:
    try:
        if args.cmd == "accept":
            s, pushed = app.feedback.accept(args.id)
            print(f"#{s['id']} accepted" + (f"; pushed to {', '.join(f'{n} ({e})' for n, e in pushed)}" if pushed else ""))
        elif args.cmd == "dismiss":
            s = app.feedback.dismiss(args.id, args.reason)
            print(f"#{s['id']} dismissed")
        else:
            s, _ = app.feedback.done(args.id, args.outcome, args.minutes)
            print(f"#{s['id']} done ({args.outcome})")
    except FeedbackError as e:
        print(e, file=sys.stderr)
        return 2
    for sink in app.sinks:
        sink.write_all()
    return 0


def _resolve_event(app: App, ref: str) -> dict | None:
    """An event item by id, uid or title fragment, or the event behind a #suggestion id."""
    if ref.startswith("#"):
        sg = app.suggester.get(int(ref[1:]))
        if not sg or sg["kind"] != "conference_prospecting":
            return None
        ref = sg["entity_keys"][0][6:]
    r = one(app.conn, "SELECT id, uid, url, title FROM items WHERE kind='event' AND (uid=? OR CAST(id AS TEXT)=?)", (ref, ref))
    if r is None:
        r = one(app.conn, "SELECT id, uid, url, title FROM items WHERE kind='event' AND title LIKE ? ORDER BY published_at DESC LIMIT 1", (f"%{ref}%",))
    return r


def cmd_lookup(args, app: App) -> int:
    if (code := refused_while_stopped(app)) is not None:
        return code
    srcs = [s for s in app.cfg.sources.values() if s.adapter == "event_sites" and s.enabled]
    if not srcs:
        print("no admitted event_sites source in config.yaml (see config.example.yaml)", file=sys.stderr)
        return 2
    ev = _resolve_event(app, args.event)
    if not ev or not ev["url"]:
        print(f"no event matching {args.event!r} with a URL", file=sys.stderr)
        return 2
    if args.replay:
        from .replay import replay_resolver, replay_transport
        use_replay(app, replay_transport(Path(args.replay)), replay_resolver)
    print(f"{'dry run: ' if args.dry_run else ''}{ev['title']} ({ev['url']})")
    report, collected = asyncio.run(app.scheduler.crawl_event(srcs[0].name, dict(ev), dry_run=args.dry_run))
    print(f"fetched {report.fetched} refused {report.refused} errors {report.errors} | "
          f"stored {report.stored} dropped {report.dropped} held {report.held} | {report.note}".rstrip(" |"))
    if report.unadmitted:
        return 2
    for plan, f, parsed in collected:
        it = parsed.items[0] if parsed.items else None
        a = it.attrs if it else {}
        print(f"  {f.final_url or plan.url}")
        print(f"    {a.get('persons', 0)} people, {a.get('orgs', 0)} organisations via {a.get('layer') or 'sections'}; "
              f"{len(parsed.dropped_rows)} hostile rows dropped; contact data seen: {a.get('contact_data', 0)}; "
              f"follow-ups: {len(parsed.followups)}; candidates: {len(parsed.candidates)}"
              + (f"; findings: {', '.join(x.code for x in parsed.findings)}" if parsed.findings else ""))
        if args.dry_run and it:
            for e in it.entities[:40]:
                print(f"      {e.role or e.type:<9} {e.name[:32]:<32} {(e.title or '')[:28]:<28} {(e.company or e.domain or '')[:28]:<28} {e.handle or ''}")
            if len(it.entities) > 40:
                print(f"      ... {len(it.entities) - 40} more")
    if not args.dry_run:
        app.suggester.build_all()
        print("suggestions rebuilt; `ninshubur suggest --kind conference_prospecting`")
    return 0


def state_of(app: App) -> dict:
    """The one JSON the web page and ``status --json`` both show."""
    from .webstate import build_state
    return build_state(app.home, app.policy, app.cfg, app.conn, app.now(), tz=app.tz.key)


def cmd_status(args, app: App) -> int:
    app.scheduler.sync_sources()
    if args.json:
        print(json.dumps(state_of(app), ensure_ascii=False, indent=2))
        return 0
    s = status_summary(app.conn, app.now())
    print("sources: " + (", ".join(f"{k} {v}" for k, v in sorted(s["by_health"].items())) or "none"))
    for src in s["sources"]:
        due = (src["reviewed_at"] or 0) + (src["review_every_days"] or 0) * 86400
        reason = f"  ({src['health_reason']})" if src["health_reason"] and src["health"] != "ok" else ""
        print(f"  {src['name']:<20} {src['adapter']:<12} T{src['tier']} rep {src['reputation']:.2f} {health_label(src):<20} "
              f"next {app.local(src['next_due_at']):<16} review {app.day(due)}{reason}")
        if src["gone"]:
            print(f"    {src['gone']}; `ninshubur sources review {src['name']} --clear` asks again")
        if src["dropped"]:
            print(f"    {src['dropped']}; `ninshubur sources review {src['name']}` lists their UIDs, and `--clear-event UID` asks one again")
    from . import control
    from .explorer import killswitch
    if control.read_stop(app.home):
        print(control.stopped_line(app.home, app.local))
    if killswitch.read_stop(app.home):  # the source row above still says ok: the explorer's own STOP file says otherwise
        from .explorer.cli import _stopped_line
        print(_stopped_line(app) + "; `ninshubur explore status` lists why")
    waiting = [n for n, c in app.cfg.sources.items() if c.enabled and admission.current(app.conn, c) is None]
    if waiting:
        print(f"not admitted (no current admission record, not fetched): {', '.join(waiting)}; "
              "run `ninshubur sources test --all`")
    print(f"items held {s['items_held']}, tainted {s['items_tainted']}; quarantine rows (7 d) {s['quarantine_7d']}; "
          f"new candidates {s['candidates_new']}")
    print("suggestions: " + (", ".join(f"{k} {v}" for k, v in sorted(s["suggestions"].items())) or "none"))
    from .erase import Forgotten, files_left, last_sweep
    for etype, began in files_left(app.conn):
        print(f"NOT FINISHED: a `forget {etype}` did not finish with the files (begun {app.local(began)}), so they may still "
              "name them; run the same `ninshubur forget` again")
    if line := _waiting_offers(app):
        print(line)
    at, rep = last_sweep(app.conn)
    listed = Forgotten(app.conn).counts()
    removed = ", ".join(f"{v} {k}" for k, v in rep.items() if v) or "nothing to remove"
    print("retention: " + (f"last sweep {app.local(at)} ({removed})" if at else "no sweep yet (runs with `ninshubur run`, hourly)")
          + f"; forgotten list: {listed.get('person', 0)} person, {listed.get('company', 0)} company mark(s)")
    return 0


def _short(text: str) -> str:
    return repr(text if len(text) <= 120 else text[:117] + "...")


def _say_feeds(leaving: list, one_word: bool) -> None:
    """The preview's lines about the result feeds: every entry, because the filter takes any that mentions the name."""
    if not leaving:
        return
    print(f"  {len(leaving)} feed {'entry' if len(leaving) == 1 else 'entries'} will no longer be handed out by your result feeds "
          "(Atom and JSON lines): each mentions the name or goes with what is erased. Later entries that mention it are left out too.")
    if one_word:
        print("  the name is one word, which may as well be a place or a month: the feeds leave out every entry that mentions it, "
              "whoever or whatever it means, also where the row behind it stays")
    for feed, title in leaving:
        print(f"    feed {feed}: {_short(title)}")


def _say_orders(o) -> None:
    """The preview's lines about what orders hold."""
    words = (("deleted", "row(s) deleted, with their older values"), ("edited", "row(s) kept with the name replaced"),
             ("older", "older value(s) removed"))
    short = _short
    if o.one_word and o.shown:
        print("  the name is one word, which may as well be a place or a month: no order row, hand-off line or order file is "
              "deleted or changed, and none is kept from being stored again. Rows that hold it, to check yourself:")
    for order, what, title, matched in o.shown:      # every row, not a sample: the yes that follows cannot be undone
        print(f"  order {order}, {what}: {short(title)} ("
              + ", ".join(f"{k}={short(v)}" for k, v in matched) + ")")
    for order, n in sorted(o.per_order.items()):
        print(f"  order {order}: " + "; ".join(f"{n[k]} {w}" for k, w in words if n[k]))
    for path, f in sorted(o.files.items()):
        print(f"  {path}: {f[3]} line(s) removed or with the name replaced")
    if o.close:
        print(f"  order values close to the name, left as they are, each may be another person ({len(o.close)}):")
        for v in sorted(o.close)[:20]:
            print(f"    {v!r}")
    for p in o.unread:
        print(f"  NOT CHECKED: cannot read {p}")
    print("  files you exported elsewhere (with --out, a browser download, a copy) are out of reach: delete or export them again")


def _waiting_offers(app: App) -> str | None:
    """Stored self-offer comments, counted: they are deleted only by hand."""
    from .erase import self_offers
    n = len(self_offers(app.conn))
    return (f"{n} stored comment(s) in which a person offers their own work are still kept; "
            "`ninshubur sweep --dry-run` lists them, `ninshubur sweep` asks and deletes") if n else None


def cmd_sweep(args, app: App) -> int:
    """The retention sweep, run now by hand: preview, confirm, delete."""
    from . import erase
    from .selfoffer import offer_words
    now = app.ingestor.age_now()
    seen = erase.sweep_preview(app.conn, app.policy, now)
    offers = seen["self_offers"]
    print(f"{seen['total']} database row(s) will be removed by this sweep (saved gold pages are files and are not counted)")
    print(f"  {len(offers)} stored comment(s) in which a person offers their own work, with the rows made from them"
          + (":" if offers else ""))
    for r in offers:
        line = " ".join((r["text"] or "").split())[:70]
        print(f"  {r['url']}  {line}\n    matched: \"{offer_words(r['text'])}\"")
    for name in seen["companies"]:
        print(f"  company record: {name}")
    print(f"  past their date: {seen['persons']} person(s), {seen['snapshots']} snapshot(s), {seen['quarantine']} quarantine row(s)")
    if seen["emptied"]:
        print(f"{seen['emptied']} suggestion(s) built on them will be emptied")
    if args.dry_run:
        print("dry run: nothing changed")
        return 0
    if not args.yes:
        if not sys.stdin.isatty():
            print("refusing to delete without confirmation: pass --yes (or --dry-run to only look)", file=sys.stderr)
            return 2
        if input("This cannot be undone. Delete? [y/N] ").strip().lower() not in ("y", "yes"):
            print("nothing changed")
            return 1
    done = erase.sweep(app.conn, app.policy, now, app.ingestor.policy_log, app.home, at=app.now(),
                       offers={o["id"] for o in offers})
    print("removed: " + (", ".join(f"{v} {k}" for k, v in done.items() if v and isinstance(v, int)) or "nothing"))
    held = erase.log_pending(app.conn)
    if held:
        print(_log_held(app), file=sys.stderr)
    if done.get("gold_busy") or done.get("gold_folders_not_read"):
        print("saved gold pages were not all swept; `ninshubur run` tries again", file=sys.stderr)
        return 1
    return 1 if held else 0


def _log_held(app: App) -> str:
    """What ``forget`` and ``sweep`` say when deleted rows are still in the write-ahead log."""
    return (f"NOT FINISHED: the rows are deleted, but another program is reading the database, so {db_path(app.home)}-wal may "
            "still hold their text. `ninshubur run --daemon` tries again every few minutes; or close the other program (the page, the "
            "explorer) and run `ninshubur sweep`")


def cmd_forget(args, app: App) -> int:
    """Erase one person or company: preview, confirm, delete, list the name as not to be collected again."""
    from . import erase
    log = app.ingestor.policy_log
    if args.lift:
        lifted: list[str] = []
        n = erase.lift(app.conn, args.type, args.name, log, lifted=lifted)
        if not (n or lifted):
            print(f"{args.name!r} is not on the forgotten list; nothing changed")
            return 1
        print(f"{args.name!r} is off the forgotten list ({n} mark(s) removed"
              + (f"; forgotten names lifted, as the check writes them: {', '.join(lifted)}" if lifted else "")
              + "). Nothing is restored; the next crawl may collect it again.")
        return 0
    if (args.name or "").strip() and not any(ch.isalnum() for ch in args.name):
        print("forget needs a name with a letter or digit in it: a name of symbols alone can't be found the same way in "
              "pages and in text, so nothing was changed", file=sys.stderr)
        return 2
    from .companies import Resolver
    resolver = Resolver.load(app.cfg, app.profiles, app.home) if args.type == "company" else None
    t = erase.find(app.conn, args.type, args.name, resolver, home=app.home)
    if not t.query:
        print("forget needs a name", file=sys.stderr)
        return 2
    files = erase.exported_mentions(app.home, t.names)
    tried = erase.rehearse(app.conn, t, app.now(), app.home, list(app.profiles), app.tz)
    if t.stored:
        print(f"forget {t.etype} {t.query!r} would remove:")
        if t.also:      # every one, however many: a shared domain can bring in a company nobody meant
            print(f"  {len(t.also)} " + ("other company name(s), found by a shared domain or an alias, deleted and kept out too: " if t.by_name else
                                         "company name(s) found by what you typed, deleted and kept out: ") + "; ".join(t.also))
        for e in t.entities[:20]:
            about = ", ".join(str(x) for x in (e.get("title"), e.get("company") or e.get("domain"), e.get("role")) if x)
            print(f"  {e['type']} record: {e['name']}" + (f" ({about})" if about else "") + f", from {e['source']}")
        if len(t.entities) > 20:
            print(f"  ... and {len(t.entities) - 20} more records")
        if t.links:
            print(f"  {t.links} link(s) between those records and crawled pages")
        if t.offers:
            print(f"  {len(t.offers)} comment(s) in which a person offers their own work and that name it:")
            for r in t.offers[:20]:
                print(f"    {r['url']}")
        if t.item_ids:
            print(f"  {len(t.item_ids)} hiring posting(s) from {', '.join(t.sources)}, with their dates, changes and signals")
        for n, what in ((t.signals, "signal(s)"), (t.aliases, "alias row(s)"), (t.qualifications, "stored qualify answer(s)")):
            if n:
                print(f"  {n} {what}")
        if t.snapshots:
            print(f"  its postings in {t.snapshots} kept snapshot(s) of the sources that listed them")
        if t.boards:
            if t.etype == "person":
                named = ", ".join(f"{b['platform']} {b['board']}" for b in t.boards[:20]) + (", ..." if len(t.boards) > 20 else "")
                print(f"  the name on {len(t.boards)} found job board(s): {named} (the board stays)")
            else:       # every one, with the company it shows: the reader can see a board that is somebody else's
                named = ", ".join(f"{b['platform']} {b['board']} (shows {b['company'] or 'no company'})" for b in t.boards)
                print(f"  {len(t.boards)} found job board(s): {named}, with the pages that linked them")
        if t.candidates:
            print(f"  its own host in {len(t.candidates)} row(s) of the hosts found in content (`ninshubur sources candidates`)")
        if t.suggestions:
            print(f"  {len(t.suggestions)} suggestion(s) about it: emptied and marked redacted")
        if t.texts:
            print(f"  the name in {t.texts} suggestion, feedback or qualify text(s): replaced with {erase.REMOVED}")
        if t.robots:
            print(f"  {len(t.robots)} stored robots.txt answer(s) that name it or are its own host's: deleted, and asked for "
                  f"again when the host is next fetched ({', '.join(t.robots[:5])}{', ...' if len(t.robots) > 5 else ''})")
        if t.gold_pages or t.gold_lines:
            print(f"  {t.gold_pages} saved evaluation page(s) under gold/ that show it, or whose record's address or values "
                  f"name it: deleted; {t.gold_lines} pair line(s) marked removed by forget (their addresses and values taken "
                  "out), and `gold build` will not ask for those records again")
    elif not (t.orders and (t.orders.per_order or t.orders.shown)):
        none = f"no {t.etype} record is stored under {t.query!r}"
        print((f"{none}; see the close matches below" if t.near
               else f"{none}; what mentions it is listed or counted below" if t.crawled_mentions or tried.leaving
               else f"nothing stored matches {t.etype} {t.query!r}") + (" (it is already on the forgotten list)" if t.already_forgotten else ""))
    if t.orders is not None:
        _say_orders(t.orders)
    for order, title, hit in tried.in_address:
        print(f"  order {order}, left, the name is only inside a web address: {_short(title or '')} ("
              + ", ".join(f"{k}={_short(v)}" for k, v in hit) + ")")
    _say_feeds(tried.leaving, len(t.query.split()) == 1)
    if other := sorted({e["name"] for e in t.entities if t.etype == "person" and e["name"].casefold() != t.query.casefold()}):
        print("  counted as the same person: " + ", ".join(repr(n) for n in other))
    if t.near:
        print(f"close matches, not deleted, because each may be another {t.etype} ({len(t.near)}):")
        for n in t.near[:20]:
            print(f"  {n!r}")
        print(f'  if one of them is the {t.etype} you mean, run `ninshubur forget {t.etype} "<that name>"`'
              + (f" ({len(t.near) - 20} more not shown)" if len(t.near) > 20 else ""))
    print("  the name goes on the forgotten list as a salted hash, so a later crawl does not store it again"
          + " (a namesake is not stored either)")
    if len(t.query) < 3:
        print(f"not searched: {t.query!r} is shorter than 3 characters, so your notes, crawled texts, saved pages and files were not "
              "searched for it")
    if t.crawled_mentions:
        print(f"not changed: {t.crawled_mentions} crawled text(s) that mention the name (posting titles, comments); "
              "forget does not edit crawled text")
    if t.staff_rows:
        print(f"not changed: {t.staff_rows} person record(s) that name it as their employer; forget a person by name")
    from .gold.audit import is_sample
    samples = [p for p in files if is_sample(p)]
    for p in samples:      # louder than the list below: a sample keeps every API value of its records, not only declared fields
        print(f"WARNING: the gold sample {p} shows the name and keeps all of those records' API values; it is your own "
              "input and forget does not edit it: remove those lines, or the file, yourself")
    if t.orders is not None:      # the order sheets and item lists are cleaned, unless something else in them shows the name
        rx = erase._Written(t.names)
        cleaned = {p for p, f in t.orders.files.items() if rx and not rx.search(f[1].decode("utf-8", "ignore"))}
        files = [p for p in files if p not in cleaned]
    if rx := erase._Written(t.names):     # the result feeds are written again: listed only if one would still show it
        again = {app.home / "feeds" / f"{p.stem}{p.suffix}" for p in files
                 if p.suffix in (".atom", ".jsonl") and p.stem.startswith(("results-", "order-"))
                 and not rx.search(json.dumps(tried.feeds.get(p.stem, []), ensure_ascii=False))}
        files = [p for p in files if p not in again]
    handed = [p for p in files if p.parent == app.home / "explorer" / "out"]
    if handed:
        print(f"not changed: {len(handed)} explorer hand-off file(s) that show the name, in {handed[0].parent}; the explorer deletes "
              "each once 14 newer ones exist" + (", and its postings in them are not stored again" if t.etype == "company" else ""))
    if files := [p for p in files if p not in samples and p not in handed]:
        print("not changed: your own files that show the name (exports, config, backups); edit, delete or re-export them yourself:")
        for p in files[:20]:
            print(f"  {p}")
        if len(files) > 20:
            print(f"  ... and {len(files) - 20} more")
    print("not changed: logs and backups may still hold the name. The logs (logs/, explorer/logs/) and the database's fetch history "
          "keep the addresses that were fetched, and copies you made of the data folder are not looked at")
    if t.etype == "company" and t.sources:
        print(f"note: {', '.join(t.sources)} will still be fetched; postings of this company are skipped at storage. "
              "If a source reads only this company's board, take the board out of config.yaml "
              "(the database mirrors a source's config until then).")
    if t.etype == "company" and (watched := [b["board"] for b in t.boards if b["status"] == "watched"]):
        print(f"note: you watch {', '.join(watched)}, so it will still be fetched and its postings skipped at storage; stop that "
              f"with `ninshubur sources boards --unwatch {watched[0]}`")
    if args.dry_run:
        print("dry run: nothing changed")
        return 0
    if not args.yes:
        if not sys.stdin.isatty():
            print("refusing to erase without confirmation: pass --yes (or --dry-run to only look)", file=sys.stderr)
            return 2
        if input("This cannot be undone. Erase? [y/N] ").strip().lower() not in ("y", "yes"):
            print("nothing changed")
            return 1
    def rebuild() -> None:     # the calendar feed is rebuilt, so it no longer shows the name
        for sink in app.sinks:
            sink.write_all()

    done = erase.forget(app.conn, t, app.now(), log, home=app.home, after=rebuild)
    words = {"entities": "record(s)", "links": "page link(s)", "items": "posting(s)", "signals": "signal(s)", "aliases": "alias row(s)",
             "qualifications": "qualify answer(s)", "suggestions": "suggestion(s) emptied", "texts": "text(s) with the name replaced",
             "snapshots": "snapshot(s) trimmed", "order_rows": "order row(s) deleted", "order_edits": "order row(s) with the name replaced",
             "order_changes": "older value(s) of order rows removed", "order_file_lines": "line(s) of order files changed",
             "robots": "stored robots.txt answer(s)", "candidates": "candidate host row(s)",
             "boards": "found job board(s) " + ("deleted" if t.etype == "company" else "without the name"),
             "gold_pages": "saved evaluation page(s) deleted",
             "offers": "self-offer comment(s) deleted"}
    parts = [f"{v} {words[k]}" for k, v in done.items() if v and k in words]
    print(f"erased: {', '.join(parts) or 'no stored rows'}; forgotten list +{done['listed']} mark(s); logged in logs/policy.jsonl "
          "(a hash and counts, no name)")
    for p in done.get("order_files_not_read", ()):
        print(f"NOT CHECKED: {p} could not be read or rewritten and may show the name; run forget again, or delete the file")
    gold = app.home / "gold"
    if done.get("gold_locked_out"):      # fail closed: the pages could not be checked, so the person is told and the exit is 1
        from .gold import pages
        held = (f"because another gold command held the gold folder's lock ({gold / pages.LOCK}) for more than "
                f"{pages.LOCK_WAIT_S:g} s")
        if n := done.get("gold_busy"):
            print(f"NOT CHECKED: {n} saved page(s) under {gold} were not read, {held}; they may show the name, and none of "
                  f"them was deleted. Run the same forget again when that command ends, or delete {gold} by hand", file=sys.stderr)
        else:     # the holder may be a build about to save a page it checked before the name was listed
            print(f"NOT CHECKED: no saved page under {gold} was read, {held}; a page that command saves may show the name. "
                  f"Run the same forget again when that command ends, or delete {gold} by hand", file=sys.stderr)
    if done.get("gold_unreadable"):
        print(f"NOT CHECKED: {done['gold_unreadable']} saved page(s) under {gold} could not be read, so they may show the "
              "name; delete them yourself if they do", file=sys.stderr)
    if folders := done.get("gold_folders_not_read"):
        print(f"NOT CHECKED: {len(folders)} folder(s) under {gold} could not be read, so the pages in them may show the name: "
              f"{', '.join(folders)}. Make them readable and run the same forget again, or delete them by hand", file=sys.stderr)
    for f, bad in done.get("gold_pairs_not_read", []):
        if bad is None:
            print(f"NOT CHECKED: {f} could not be read, so its lines may still name it with their addresses and values. Make "
                  "it readable and run the same forget again, or delete it by hand", file=sys.stderr)
        else:
            print(f"NOT CHECKED: {f}, lines {', '.join(map(str, bad))}, are not pair lines this version reads; the other lines "
                  "were checked, these were left as they are and may name it. Fix or delete them and run the same forget "
                  "again", file=sys.stderr)
    if done.get("log_busy"):
        print(_log_held(app), file=sys.stderr)
    return 1 if (done.get("log_busy") or done.get("gold_locked_out") or done.get("gold_unreadable") or done.get("gold_unreadable_folders")
                 or done.get("gold_pairs_unreadable") or done.get("order_files_not_read")) else 0


def cmd_budget(args, app: App) -> int:
    b = budgets(app.conn, app.cfg, app.now())
    print(f"bytes today      {b['bytes']['used']:,.0f} / {b['bytes']['cap']:,}")
    print(f"human minutes    {b['human_minutes']['used']:.0f} / {b['human_minutes']['cap']}")
    guess = {k: b[k]["estimated"] for k in ("llm_usd", "llm_tokens")}
    print(f"llm usd          {b['llm_usd']['used']:.4f} / {b['llm_usd']['cap']}"
          + (f" ({guess['llm_usd']:.4f} of it estimated)" if guess["llm_usd"] else ""))
    print(f"llm tokens       {b['llm_tokens']['used']:.0f} / {b['llm_tokens']['cap']}"
          + (f" ({guess['llm_tokens']:.0f} of it estimated)" if guess["llm_tokens"] else ""))
    print("per source (bytes today, parse ok/fail, taint events):")
    for r in per_source_stats(app.conn, app.now()):
        print(f"  {r['source']:<20} {r['bytes']:>12,.0f}  {r['parse_ok']}/{r['parse_fail']}  {r['taint_events']}")
    return 0


# --- sources ---------------------------------------------------------------------------------
def cmd_sources_list(args, app: App) -> int:
    app.scheduler.sync_sources()
    if not app.cfg.sources:
        print(_no_sources(app))
    bad = unreadable_sources(app.conn)
    for src in app.cfg.sources.values():
        if src.name in bad:
            print(unreadable_text(src.name, bad[src.name]))
            continue
        row = app.ingestor.source(src.name) or {}
        print(f"{src.name:<20} {src.adapter:<12} T{src.tier} rep {row.get('reputation', 0):.2f} "
              f"{health_label(row) if row else '?':<20} "
              f"owner {src.trust.get('owner')!s:<30} licence {src.trust.get('licence')}  review {app.day(src.review_due_at())}"
              + (f"  +{len(app.cfg.watched[src.name])} board(s) from boards.yaml" if app.cfg.watched.get(src.name) else "")
              + (f"  robots exception {_path_exception_note(src)}" if src.robots_reviewed_paths else ""))
    return 0


def _path_exception_note(src: SourceConfig) -> str:
    """The reviewed robots path exception a source's trust block records, in one phrase (empty when it records none)."""
    if not src.robots_reviewed_paths:
        return ""
    return f"for {', '.join(src.robots_reviewed_paths)} (terms: {src.robots_reviewed_terms_url})"


def _test_source(app: App, src: SourceConfig, how: str = "sources test") -> tuple[list, dict]:
    """Run H1-H8 on ``src``. A pass writes its admission record (``how`` says which command); a refusal writes nothing."""
    checks, test = _probe_source(app, src)
    if Policy.admitted(checks):
        admission.write(app.conn, src, checks, how=how, now=app.now())
        row = app.ingestor.source(src.name)
        if row is not None:  # a renewed review holds from now on, not from the next run
            app.ingestor.ensure_source(src, get_adapter(src.adapter).spec)
    return checks, test


def _probe_source(app: App, src: SourceConfig) -> tuple[list, dict]:
    adapter = get_adapter(src.adapter)
    spec = adapter.spec
    state: dict = {}
    if "events" in spec.needs:  # event-sites names no host of its own: it reads the homepages of events other sources stored
        state["events"] = app.scheduler.events_for(spec)
    plans = adapter.plan(src, state, app.now())
    for problem in getattr(adapter, "plan_problems", lambda s: [])(src):  # params the adapter refused to plan (feed: a non-https URL)
        print(f"  note: {problem}", file=sys.stderr)
    probe_hosts: set[str] = set(source_hosts(adapter, src))  # feed: the hosts of the https URLs the person listed
    if spec.dynamic_hosts:
        # Probe the one event page its next run would ask first, and let H3 accept that page's host, the same
        # extra_hosts gate a run uses. With no stored event there is nothing to probe, so H4-H6 fail and it says why.
        plans = plans[:1]
        probe_hosts |= {host_of(p.url) for p in plans}
        if not plans:
            print(f"  note: {src.name} has no stored event with a URL to probe; its pages come from events other "
                  "sources stored, so run those first", file=sys.stderr)
    test: dict = {"urls": [p.url for p in plans], "schema_known": True}
    if probe_hosts:
        test["source_hosts"] = sorted(probe_hosts)
    if not plans:
        test.update(status=None, size=None, field_validity=None)
        return app.policy.admission_check(src.trust, spec, test, now=app.now()), test
    if not source_hosts(adapter, src):
        return _probe_plan(app, src, adapter, plans[0], probe_hosts, test)
    # Feed: the admission record covers every listed URL, so each one is probed, in order, and the first refusal is the
    # answer (its own H1-H8 rows). The requests stop there: a feed after it is tested once it can pass.
    for i, plan in enumerate(plans, 1):
        checks, result = _probe_plan(app, src, adapter, plan, probe_hosts, dict(test))
        ok = Policy.admitted(checks)
        if len(plans) > 1:
            print(f"  note: feed {i} of {len(plans)} {plan.url}: {'passed' if ok else 'REFUSED, rows below'}", file=sys.stderr)
        if not ok:
            break
    return checks, result


def _probe_plan(app: App, src: SourceConfig, adapter, plan, probe_hosts: set[str], test: dict) -> tuple[list, dict]:
    """Fetch one plan through the one gate, parse it as a run would, and run H1-H8 on what came back."""
    spec = adapter.spec
    test["probed_url"] = plan.url
    # A probe must not count as a fetch, and on a live home it must not erase the daemon's. It asks unconditionally (a
    # 304 would leave nothing to check), then puts the page's fetch state back as it was: the daemon's ETag and content
    # hash if it had fetched the page, no row if it had not (else the first real run would see the page as unchanged).
    cols = "key, url, etag, last_modified, content_hash, last_fetched_at, last_changed_at, size"
    before = app.conn.execute(f"SELECT {cols} FROM fetch_state WHERE key=?", (plan.key,)).fetchone()  # noqa: S608 - fixed columns
    f = asyncio.run(app.fetcher.fetch(plan, src, spec, extra_hosts=probe_hosts, unconditional=True))
    app.conn.execute("DELETE FROM fetch_state WHERE key=?", (plan.key,))
    if before is not None:
        app.conn.execute(f"INSERT INTO fetch_state({cols}) VALUES (?,?,?,?,?,?,?,?)", tuple(before))  # noqa: S608 - fixed columns
    app.conn.commit()
    codes = [x.code for x in f.findings]
    test.update(status=f.status, size=len(f.body), tls_ok="cert_error" not in codes, off_host_redirect="off_host_redirect" in codes,
                content_type=f.headers.get("content-type"),
                robots_allowed=f.error not in ("refused:robots_disallow", "refused:robots_unreachable", "refused:robots_crawl_delay"),
                unauthenticated=spec.needs_key_env is None, max_bytes=plan.max_bytes, error=f.error, codes=codes)
    robots = app.fetcher.robots.cached(host_of(plan.url))
    if (robots and robots["status"] in (401, 403) and robots["status"] == src.robots_reviewed_status
            and host_of(plan.url) in spec.hosts):
        test["robots_exception"] = robots["status"]
    path_prefix = None
    if (robots and src.robots_reviewed_paths and not plan.derived_from
            and f.error not in ("refused:robots_disallow", "refused:robots_unreachable")
            and app.fetcher.path_exception_possible(host_of(plan.url), robots["status"], spec)
            and not RobotsCache.evaluate(robots["body"], robots["status"], plan.url)[0]):
        path_prefix = reviewed_prefix(urlsplit(plan.url).path, src.robots_reviewed_paths)  # the fetch went through on it
    if f.status == 200 and not f.findings:
        # Parse exactly as a run would (the adapter's own parser, then its schema), so H4 measures the real
        # extraction rather than a generic JSON projection that non-JSON sources cannot pass.
        parsed = adapter.parse(src, f, app.now())
        proj = parsed.projection or run_projection(f, plan.schema or src.schema_id or spec.schema, app.now(), spec=spec)
        test["field_validity"] = round(proj.field_validity, 3)
        test["rows"] = len(proj.rows)
        test["doc_findings"] = [x.code for x in proj.findings]
        if parsed.notes:
            test["notes"] = list(parsed.notes)
    else:
        test["field_validity"] = None
    checks = app.policy.admission_check(src.trust, spec, test, now=app.now())
    # No answer at all (no network, DNS, TLS): every row that would judge the site says that instead, and still fails.
    no_answer = not f.status and f.error and (f.error.lower().endswith(("error", "timeout"))
                                              or (f.error == "refused:robots_unreachable" and not (robots and robots["status"])))
    if no_answer:
        host = host_of(plan.url)
        said = {"H2": ("robots.txt disallows the planned path", f"not checked: {host} could not be reached"),
                "H4": ("schema missing or field validity", "not checked: no page was read"),
                "H5": ("test fetch status", f"{host} could not be reached (network, DNS or certificate); check the connection, "
                                            "then run this again")}
        checks = [dataclasses.replace(c, detail=said[c.criterion][1])
                  if not c.ok and c.criterion in said and c.detail.startswith(said[c.criterion][0]) else c for c in checks]
    if path_prefix:  # the robots line never reads as a plain pass: it names the exception, its prefix and the terms
        checks = [dataclasses.replace(c, detail=c.detail.removesuffix("; robots allows")
                                      + f"; allowed by a reviewed exception: robots.txt disallows {urlsplit(plan.url).path} "
                                        f"for every crawler, and the trust block records {path_prefix} against the terms at "
                                        f"{src.robots_reviewed_terms_url}")
                  if c.criterion == "H2" and c.ok else c for c in checks]
    return checks, test


def cmd_sources_test(args, app: App) -> int:
    if (code := refused_while_stopped(app)) is not None:
        return code
    if args.all and args.name:
        print(f"sources test takes a source name or --all, not both: run `ninshubur sources test {args.name}` for that "
              "one, or `ninshubur sources test --all` for every enabled source", file=sys.stderr)
        return 2
    if args.all:
        return _test_all(app)
    if not args.name:
        print("name a source, or use --all to test every enabled one", file=sys.stderr)
        return 2
    src = app.cfg.sources.get(args.name)
    if src is None:
        print(f"unknown source {args.name!r} (add it to config.yaml first, or use `sources add`)", file=sys.stderr)
        return 2
    checks, test = _test_source(app, src)
    if src.robots_reviewed_paths:
        print(f"  reviewed robots exception recorded {_path_exception_note(src)}")
    for c in checks:
        print(f"  {c.criterion} {'PASS' if c.ok else 'FAIL'}  {c.detail}")
    if app.verbose:
        print(json.dumps(test, indent=2, default=str))
    ok = Policy.admitted(checks)
    print("admitted" if ok else "REFUSED: fix the failing hard criteria before enabling this source")
    return 0 if ok else 1


def _test_all(app: App) -> int:
    """`sources test --all`: every enabled source, one after another through the same fetcher and request pace, one line each."""
    names = [s.name for s in app.cfg.sources.values() if s.enabled]
    if not names:
        print("no enabled sources in config.yaml; nothing to test")
        return 0
    admitted: list[str] = []
    refused: list[str] = []
    for name in names:
        try:
            checks, _ = _test_source(app, app.cfg.sources[name])
        except KeyError as e:  # an adapter this version doesn't have: that source can't pass, the others still run
            refused.append(name)
            print(f"{name:<20} REFUSED  {e.args[0] if e.args else 'unknown adapter'}")
            continue
        if Policy.admitted(checks):
            admitted.append(name)
            print(f"{name:<20} admitted")
        else:
            refused.append(name)
            failed = ", ".join(f"{c.criterion} ({c.detail})" for c in checks if not c.ok)
            print(f"{name:<20} REFUSED  {failed}")
    print(f"{len(admitted)} admitted, {len(refused)} refused of {len(names)} enabled source(s)"
          + (f"; refused: {', '.join(refused)}" if refused else ""))
    return 1 if refused else 0


def cmd_sources_add(args, app: App) -> int:
    if (code := refused_while_stopped(app)) is not None:
        return code
    params: dict = {}
    for kv in args.param or []:
        k, _, v = kv.partition("=")
        try:
            params[k] = yaml.safe_load(v)
        except yaml.YAMLError:
            params[k] = v
    if args.from_candidate:
        c = one(app.conn, "SELECT * FROM candidates WHERE id=?", (args.from_candidate,))
        if not c:
            print(f"no candidate {args.from_candidate}", file=sys.stderr)
            return 2
        params.setdefault("host", c["host"])
    try:
        spec = get_adapter(args.adapter).spec
    except KeyError as e:
        print(e.args[0], file=sys.stderr)
        return 2
    if args.schema and args.schema != spec.schema and args.schema not in spec.schemas:  # `check` rejects it, so it is never written
        print(f"--schema {args.schema} is not one adapter {args.adapter} writes; use {' or '.join(spec.schemas or (spec.schema,))}, "
              "or leave --schema out", file=sys.stderr)
        return 2
    tier = int(args.tier)
    tier_days = int(app.policy.tier(tier)["review_every_days"])
    if args.review_every_days is not None and args.review_every_days < 1:
        print(f"--review-every-days must be 1 or more, got {args.review_every_days}; leave it out for the tier's own {tier_days} days",
              file=sys.stderr)
        return 2
    trust = {"tier": tier, "owner": args.owner, "owner_url": args.owner_url, "terms_url": args.terms_url, "licence": args.licence,
             "legal_basis": args.legal_basis, "rate_limit": args.rate_limit,
             "expected_content_type": args.content_type or spec.expected_content_type,
             "schema": args.schema or spec.schema, "reviewed_by": args.reviewed_by, "reviewed_at": time.strftime("%Y-%m-%d"),
             "review_every_days": args.review_every_days or tier_days}
    if args.robots_reviewed_status is not None:
        trust["robots_reviewed_status"] = args.robots_reviewed_status
    if args.robots_reviewed_path:  # the loader's own check (1 to 3 prefixes, both fields, https) judges them
        trust["robots_reviewed_paths"] = list(args.robots_reviewed_path)
    if args.robots_reviewed_terms_url is not None:
        trust["robots_reviewed_terms_url"] = args.robots_reviewed_terms_url
    try:
        from .config import _source
        src = _source(args.name, {"adapter": args.adapter, "params": params, "trust": trust}, app.policy, [])
    except ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    path = app.cfg.path or (app.home / "config.yaml")
    data = (yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}) or {}
    if args.name in (data.get("sources") or {}) and not args.replace:
        print(f"source {args.name!r} already exists in {path}; nothing was changed. "
              f"Pass --replace to overwrite it (config.yaml is copied to a .bak file first).", file=sys.stderr)
        return 2
    checks, _ = _test_source(app, src, how="sources add")
    if src.robots_reviewed_paths:
        print(f"  reviewed robots exception recorded {_path_exception_note(src)}")
    for c in checks:
        print(f"  {c.criterion} {'PASS' if c.ok else 'FAIL'}  {c.detail}")
    if not Policy.admitted(checks):
        print("REFUSED: not written to config", file=sys.stderr)
        return 1
    backup = None
    if path.is_file():
        stamp = time.strftime("%Y-%m-%d-%H%M%S")
        backup = path.with_name(f"{path.name}.bak-{stamp}")
        n = 1
        while backup.exists():  # two writes in one second keep both copies
            n += 1
            backup = path.with_name(f"{path.name}.bak-{stamp}-{n}")
        write_private(backup, path.read_text(encoding="utf-8"))
    old = (data.get("sources") or {}).get(args.name) or {}
    kept = ["enabled", *(("base_interval_s", "max_interval_s") if old.get("adapter") == args.adapter else ())]
    entry = {"adapter": args.adapter, "params": params, "trust": trust} | {k: old[k] for k in kept if k in old}
    data["sources"] = {**(data.get("sources") or {}), args.name: entry}
    write_private(Path(os.path.realpath(path)), yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    if args.from_candidate:
        app.conn.execute("UPDATE candidates SET status='admitted' WHERE id=?", (args.from_candidate,))
    print(f"admitted: {args.name} written to {path}")
    if backup:
        print(f"  the previous config.yaml is saved as {backup.name}; `sources add` rewrites the file, so comments in it are not kept")
    return 0


def cmd_sources_review(args, app: App) -> int:
    row = app.ingestor.source(args.name)
    if row is None:
        print(f"unknown source {args.name!r}", file=sys.stderr)
        return 2
    column = unreadable_sources(app.conn).get(args.name)
    if column:
        print(unreadable_text(args.name, column))
    else:
        print(f"{args.name}: health {row['health']} ({row['health_reason'] or '-'}), reputation {row['reputation']:.2f}, "
              f"taint events 24h {app.ingestor.taint_events_24h(args.name)}")
    for q in rows(app.conn, "SELECT ts, severity, detector_codes, url_hash, excerpt_hash, action FROM quarantine WHERE source=? "
                            "ORDER BY ts DESC LIMIT 20", (args.name,)):
        print(f"  {app.local(q['ts'])}  {q['severity']:<9} {q['action']:<18} {q['detector_codes']}  "
              f"url#{q['url_hash'] or '-'} excerpt#{q['excerpt_hash'] or '-'}")
    if column:  # nothing of this row is read or written: a --clear would store new values over the fault
        if args.clear or args.clear_event:
            print("nothing was cleared", file=sys.stderr)
            return 1
        return 0
    state = uj(row["state"])
    if text := unread_feeds_text(args.name, state, full=True):
        print(f"  {text}")
    flagged = {uid: st for uid, st in (state.get("per_event") or {}).items() if st.get("flagged") or int(st.get("fails", 0)) > 0}
    if flagged:
        from .adapters.event_sites import EventSites
        print(f"  per-event flags ({len(flagged)}):")
        for uid, st in list(flagged.items())[:30]:
            ev = one(app.conn, "SELECT title, url FROM items WHERE uid=?", (uid,)) or {}
            codes = ",".join(st.get("flagged") or [st.get("code") or ""])
            ends = "no longer asked" if EventSites.dropped(st) else "may be asked again"
            print(f"    {uid}  {ev.get('title', '?')[:50]:<50} {host_of(ev.get('url') or '') or '-'}  fails {st.get('fails', 0)} "
                  f"{codes}  {ends}")
    if args.clear_event:
        pe = state.setdefault("per_event", {})
        if args.clear_event in pe:
            pe[args.clear_event] = {"fails": 0, "pages": int(pe[args.clear_event].get("pages", 0))}
            state.get(DROPPED_EVENTS, {}).pop(args.clear_event, None)
            app.conn.execute("UPDATE sources SET state=? WHERE name=?", (j(state), args.name))
            print(f"cleared event {args.clear_event}")
        else:
            print(f"no per-event state for {args.clear_event}", file=sys.stderr)
    if args.clear:
        row = app.ingestor.clear(args.name)
        print(f"cleared: health {row['health']}, reputation {row['reputation']:.2f}")
    return 0


def cmd_sources_candidates(args, app: App) -> int:
    if args.reject or args.reject_host:
        if args.reject:
            n = app.conn.execute("UPDATE candidates SET status='rejected' WHERE id=? AND status='new'", (args.reject,)).rowcount
        else:
            n = app.conn.execute("UPDATE candidates SET status='rejected' WHERE status='new' AND (host=? OR host LIKE ?)",
                                 (args.reject_host.lower(), "%." + args.reject_host.lower())).rowcount
        print(f"rejected {n} candidate(s)")
        return 0
    cs = rows(app.conn, "SELECT * FROM candidates WHERE status='new' ORDER BY count DESC, last_seen DESC LIMIT ?", (args.top,))
    if not cs:
        print("no new candidates")
    for c in cs:
        print(f"#{c['id']:<4} {c['host']:<40} x{c['count']:<4} via {c['found_in_source']:<16} {c['reason']}  e.g. {c['example_url']}")
    print("candidates are never fetched; admit one with `sources add NAME --adapter A --from-candidate ID ...`")
    return 0


def cmd_sources_toggle(args, app: App) -> int:
    from .sourcectl import SourceError, toggle
    try:
        print(toggle(app.cfg.path, app.ingestor, args.name, args.cmd == "enable"))
    except SourceError as e:
        print(e, file=sys.stderr)
        return 2
    return 0


def cmd_profiles(args, app: App) -> int:
    if not app.profiles:
        print(f"no profiles: create {app.home / 'profiles.yaml'} (an example to start from: {REPO_FILES}/profiles.example.yaml)")
        return 1
    for p in app.profiles.values():
        print(f"{p.name}: {len(p.keywords)} keywords, {len(p.pains)} pains, cities {', '.join(p.cities) or '-'}, "
              f"home {p.home_base or '-'}/{p.home_country or '-'}, targets {len(p.target_companies)}, tools {len(p.tools_in_use)}, "
              f"thresholds {p.thresholds}")
        if args.pcmd == "check":
            for kind, why in p.builders_available().items():
                print(f"    {kind:<24} {why}")
            q = p.qualify
            print(f"    {'qualify':<24} " + (f"ok: one {q.subject} at a time, answers {'/'.join(q.labels)} (positive: {q.positive}), "
                                             f"{len(q.must)} must, {len(q.must_not)} must_not" if q
                                             else "not set (add a qualify: block with a question to use `ninshubur qualify`)"))
            if p.unknown_keys:
                print(f"    warning: unknown key(s) ignored: {', '.join(p.unknown_keys)} (known: {', '.join(PROFILE_KEYS)})")
            if not p.home_country and p.countries:
                print("    warning: home_country unset; every trip outside the home city is costed as abroad")
            kinds = {get_adapter(src.adapter).spec.kind for src in app.cfg.sources.values() if src.enabled}
            print(f"    admitted source kinds: {', '.join(sorted(kinds)) or 'none'}")
    return 0


def cmd_companies(args, app: App) -> int:
    resolver = app.suggester.refresh_resolver()
    found = company_list(app.conn, resolver)
    if app.suggester.aliases_error:
        print(f"warning: {app.suggester.aliases_error} (the last good aliases are in use)")
    for w in resolver.warnings:
        print(f"note: {w}", file=sys.stderr)
    if args.dupes:
        pairs = company_dupes(found)
        if args.json:
            print(json.dumps([{"a": {"key": d.a.key, "name": d.a.name}, "b": {"key": d.b.key, "name": d.b.name},
                               "distance": d.distance, "why": d.why, "alias_line": d.alias_line, "hint": d.hint}
                              for d in pairs], indent=2, ensure_ascii=False))
            return 0
        if not pairs:
            print(f"no near-miss names among {len(found)} companies")
            return 0
        print(f"{len(pairs)} near-miss pair(s) among {len(found)} companies; nothing is merged until you say so")
        for d in pairs:
            print(f"  {d.a.name} ({d.a.key}, {d.a.postings})  ~  {d.b.name} ({d.b.key}, {d.b.postings})  [{d.why}]")
            print(f"    {d.hint}:" + (f"  {d.alias_line}" if d.alias_line else ""))
        print(f"aliases file: {app.home / ALIASES_FILE}")
        return 0
    if args.json:
        print(json.dumps([c.as_dict() for c in found], indent=2, ensure_ascii=False))
        return 0
    if not found:
        print("no companies yet: they come from hiring items (run `ninshubur run` with a greenhouse or hn source)")
        return 0
    width = min(40, max(len(c.key) for c in found))
    print(f"{'KEY':<{width}}  {'NAME':<28} {'POSTINGS':>8} {'CLOSED':>6} {'HELD':>4}  {'FIRST':<10} {'LAST':<10}  SOURCES")
    for c in found:
        print(f"{c.key[:width]:<{width}}  {c.name[:28]:<28} {c.postings:>8} {c.closed:>6} {c.held:>4}  {app.day(c.first_at):<10} "
              f"{app.day(c.last_at):<10}  {', '.join(c.sources)}")
    print(f"{len(found)} companies, {sum(c.postings for c in found)} postings; `ninshubur companies --dupes` lists near-miss names")
    return 0


def _qualify_evidence(app: App) -> tuple[dict, dict]:
    """(hiring items grouped by company key, display names by key)."""
    resolver = app.suggester.refresh_resolver()
    names = {c.key: c.name for c in company_list(app.conn, resolver)}
    return evidence_items(app.conn, resolver), names


def qualify_subjects(app: App, profile) -> list:
    """The subjects a profile's question is asked about: every company with usable evidence, in key order. Label
    sheets draw from this list with a seed, so it is never reordered here; ``qualify`` orders its own copy."""
    groups, names = _qualify_evidence(app)
    return qualifier.build_subjects(groups, names, profile)


def _by_meaning(app: App, profile, subjects: list, groups: dict) -> tuple[list, str]:
    """``subjects`` closest in meaning to the profile first when relevance.embeddings.enabled, and a line saying so."""
    if not app.cfg.get("relevance", "embeddings", "enabled", default=False):
        return subjects, "key order (relevance.embeddings.enabled is off)"
    from .analyze import embed

    model = str(app.cfg.get("llm", "local", "embed_model", default="") or "")
    scores = embed.group_scores(app.conn, model, profile, groups, prefixes=embed.prefixes(app.cfg))
    if scores is None:
        return subjects, "key order (the profile's anchors have no vectors yet: run `ninshubur embed`)"
    have = sum(s.key in scores for s in subjects)
    rest = "" if have == len(subjects) else "; the rest after them, in key order"
    return (qualifier.order_subjects(subjects, scores),
            f"closest in meaning to the profile first ({have} of {len(subjects)} with a vector{rest})")


def _money(usd: float) -> str:
    return f"${usd:.2f}" if usd >= 0.995 or usd == 0 else f"${usd:.4f}"


def _print_qualification(r: dict) -> None:
    cited = ",".join(str(n) for n in r["cited"]) or "-"
    if r["status"] != "ok":
        head = f"failed ({r['error']})"
    elif r.get("fit") is None:
        head = r["label"]
    else:
        head = f"{r['label']} fit {r['fit']}"
    note = f"  [{r['error']}]" if r["status"] == "ok" and r["error"] else ""
    print(f"  {head:<22} {r['name'][:32]:<32} lines {cited:<10} {r['reason'] or ''}{note}")


def _sheet_meta(path: str | None) -> dict | None:
    """The meta file given with --meta, or None to use the one beside the sheet."""
    if not path:
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        raise ValueError(f"cannot read --meta {path}: {e.strerror or e}") from None
    except json.JSONDecodeError as e:
        raise ValueError(f"--meta {path} is not valid JSON ({e})") from None


def _sheet_mismatch(sheet, profile) -> str | None:
    """Why this profile's question cannot be asked on this sheet, or None."""
    if sheet.meta.get("profile") != profile.name:
        return f"it was drawn for profile {sheet.meta.get('profile')!r}, not {profile.name!r}"
    if tuple(profile.qualify.labels) != sheet.labels:
        return (f"the question's answers ({', '.join(profile.qualify.labels)}) differ from the sheet's ({', '.join(sheet.labels)}); "
                "a second prompt must keep the same answers so it can be scored against the same labels")
    return None


def cmd_qualify(args, app: App) -> int:
    profile = app.profiles.get(args.profile)
    if profile is None:
        print(f"unknown profile {args.profile!r}; known: {', '.join(app.profiles) or 'none'}", file=sys.stderr)
        return 2
    if profile.qualify is None:
        print(f"profile {profile.name} has no qualify: block; add one with a question (an example: {REPO_FILES}/profiles.example.yaml)", file=sys.stderr)
        return 2
    if args.show:
        if args.rank:
            print("--show lists the newest stored answer per subject and model, with its fit when it has one; drop --rank",
                  file=sys.stderr)
            return 2
        found = qualifier.latest(app.conn, profile.name, args.model)
        if args.json:
            print(json.dumps(found, indent=2, ensure_ascii=False))
            return 0
        if not found:
            print(f"no stored answers for profile {profile.name} yet; `ninshubur qualify --profile {profile.name} --dry-run` shows what a run would ask")
            return 0
        for r in found:
            _print_qualification({**r, "name": f"{r['subject_name']} ({r['model']})"})
        counts: dict[str, int] = {}
        for r in found:
            k = r["label"] if r["status"] == "ok" else "failed"
            counts[k] = counts.get(k, 0) + 1
        print(f"{len(found)} stored answer(s): " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
        return 0

    if args.qualify_file:
        try:
            profile = dataclasses.replace(profile, qualify=load_qualify_file(Path(args.qualify_file), profile.name))
        except ProfileError as e:
            print(f"cannot use {args.qualify_file}: {e}", file=sys.stderr)
            return 2
    if args.rank:
        profile = dataclasses.replace(profile, qualify=dataclasses.replace(profile.qualify, rank=True))
    if args.from_sheet:
        try:
            sheet = read_label_sheet(Path(args.from_sheet), meta=_sheet_meta(args.meta))
        except (LabelSheetError, ValueError) as e:
            print(f"cannot ask on {args.from_sheet}: {e}", file=sys.stderr)
            return 2
        problem = _sheet_mismatch(sheet, profile)
        if problem:
            print(f"cannot ask on {Path(args.from_sheet).name}: {problem}", file=sys.stderr)
            return 2
        subjects = [r.subject for r in sheet.rows]
        phash, drawn = qualifier.prompt_hash(profile.qualify), sheet.meta.get("prompt_hash")
        if phash == drawn:
            how = "is the one the sheet was drawn with"
        elif profile.qualify.rank and qualifier.prompt_hash(dataclasses.replace(profile.qualify, rank=False)) == drawn:
            how = f"is the sheet's {drawn} with fit asked too (--rank)"
        else:
            how = f"differs from the sheet's {drawn}"
        print(f"from sheet {sheet.path.name} (sha256 {sheet.sha256[:16]}): {len(subjects)} subject(s), evidence exactly as drawn; "
              f"prompt {phash} {how}")
    else:
        groups, names = _qualify_evidence(app)
        subjects, order = _by_meaning(app, profile, qualifier.build_subjects(groups, names, profile), groups)
    try:
        plan = qualifier.plan(app.conn, app.cfg, profile, subjects, slot_name=args.slot, model=args.model,
                              again=args.again, limit=args.limit)
    except LLMError as e:
        print(f"cannot qualify: {e.message} (slot {args.slot}; models and prices are set under llm: in config.yaml)", file=sys.stderr)
        return 2
    plan.drawn = bool(args.from_sheet)   # a sheet's evidence may be older than what is stored now
    q = profile.qualify
    shown = sum(len(s.lines) for s in subjects)
    print(f"profile {profile.name}: {len(subjects)} subject(s) ({q.subject}) with evidence, {shown} line(s) shown of "
          f"{sum(s.total for s in subjects)}, {sum(s.redactions for s in subjects)} contact detail(s) redacted")
    where = "this machine" if plan.slot.local else f"remote, {plan.slot.base_url}"
    if plan.slot.local and cloud_name(plan.slot.model):
        where = "an Ollama cloud model, which runs on another computer: the local slot will refuse it"
    print(f"model {plan.slot.model} on slot {plan.slot.name} ({where}); answers: {'/'.join(q.labels)}"
          + ("; with fit 0-100 (--rank)" if q.rank else ""))
    print(f"to ask: {len(plan.todo)}; unchanged since their last good answer: {plan.unchanged - plan.unclear}"
          + (f"; not asked again after an unclear reply: {plan.unclear}" if plan.unclear else "")
          + (f"; --limit {args.limit}" if args.limit is not None else ""))
    if not args.from_sheet:
        print(f"order: {order}")
    cost = "no charge (local model)" if plan.slot.local else (
        f"about {_money(plan.usd)}, at most about {_money(plan.worst_usd)} if every answer needs its one retry")
    print(f"estimate: about {plan.input_tokens} input tokens, up to {plan.output_tokens} output tokens; {cost}")
    if args.dry_run:
        print("dry run: nothing was sent, nothing was stored")
        return 0
    if not plan.todo:
        qualifier.take_up(app.conn, plan)
        print("nothing to ask (use --again to ask anyway)")
        return 0
    if not plan.slot.local and args.max_usd is None:
        print("a remote model runs only under a cap: add --max-usd AMOUNT (the estimate is above)", file=sys.stderr)
        return 2

    def show(r: dict) -> None:
        _print_qualification({**r, "name": r["subject"].name})

    async def go():
        async with LLMClient(app.conn, app.policy, app.cfg, app.home, now=app.now) as client:
            return await qualifier.run(app.conn, client, profile, plan, max_usd=args.max_usd, now=app.now,
                                       on_result=None if args.json else show)

    try:
        rep = asyncio.run(go())
    except LLMError as e:
        print(f"stopped: {e.message}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted: what was answered is kept, and the next run asks the rest", file=sys.stderr)
        return 130
    if args.json:
        print(json.dumps({"run_id": rep.run_id, "status": rep.status, "detail": rep.detail, "asked": rep.asked, "answered": rep.answered,
                          "failed": rep.failed, "unchanged": rep.unchanged, "usd": rep.usd,
                          "usd_estimated": rep.usd_estimated, "input_tokens": rep.input_tokens,
                          "output_tokens": rep.output_tokens, "labels": dict(rep.labels), "errors": dict(rep.errors)}, indent=2))
    else:
        labels = ", ".join(f"{k} {v}" for k, v in sorted(rep.labels.items())) or "none"
        failed = f"; failed {rep.failed} ({', '.join(f'{k} {v}' for k, v in sorted(rep.errors.items()))})" if rep.failed else ""
        guess = f" ({_money(rep.usd_estimated)} of it estimated: the real cost of some calls is not known)" if rep.usd_estimated else ""
        print(f"run {rep.run_id} {rep.status}: asked {rep.asked} of {len(plan.todo)}, answered {rep.answered} ({labels}){failed}; "
              f"{rep.input_tokens} + {rep.output_tokens} tokens, {_money(rep.usd)}{guess}")
        print(f"stored in table qualifications; `ninshubur qualify --profile {profile.name} --show` lists the answers")
    if rep.status == "failed":
        causes = ", ".join(f"{k} {v}" for k, v in sorted(rep.errors.items()))
        after = ", and the next run asks them again" if not rep.errors["unclear_reply"] else ""
        print(f"nothing was answered: {rep.failed} of {rep.asked} failed ({causes}); logs/llm.jsonl has a line per call{after}",
              file=sys.stderr)
    if rep.errors["unclear_reply"]:
        print(f"{rep.errors['unclear_reply']} got an unclear reply and will not be asked again by itself; the same command with "
              "--again asks every company again", file=sys.stderr)
    if rep.status == "failed":
        return 1
    if rep.status != "done":
        why = f": {rep.detail}" if rep.detail else ""
        print(f"the run stopped early ({rep.status.split(':', 1)[1]}){why}; what was answered is kept, and the next run asks the rest",
              file=sys.stderr)
        return 1
    return 0


def cmd_embed(args, app: App) -> int:
    from .analyze import embed

    model = str(app.cfg.get("llm", "local", "embed_model", default="") or "")
    if not model:
        print("llm.local.embed_model is empty: name an embedding model the local slot serves", file=sys.stderr)
        return 2
    on = "on" if app.cfg.get("relevance", "embeddings", "enabled", default=False) else "off (relevance.embeddings.enabled)"

    async def go(dry_run: bool):
        async with LLMClient(app.conn, app.policy, app.cfg, app.home, now=app.now) as client:
            return await embed.fill(app.conn, client.embed, model, app.profiles, prefixes=embed.prefixes(app.cfg),
                                    batch=args.batch, dry_run=dry_run)

    try:
        counts = asyncio.run(go(args.dry_run))
    except LLMError as e:
        print(f"stopped: {e.message}; vectors made before the stop are kept", file=sys.stderr)
        return 1
    except ValueError as e:  # the model answered with the wrong number of vectors
        print(f"stopped: {e}; vectors made before the stop are kept", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"model": model, "dry_run": args.dry_run, **counts}, indent=2))
        return 0
    verb = "would embed" if args.dry_run else "embedded"
    print(f"{verb} {counts['items']} items and {counts['anchors']} profile anchors with {model} on the local slot; "
          f"{counts['items_cached']} items and {counts['anchors_cached']} anchors were current."
          + (f" {counts['skipped']} vectors were empty, not finite or of odd length, or their "
             "text was refused, and were not kept." if counts.get("skipped") else "")
          + f" Use in suggestions: {on}")
    return 0


def cmd_evaluate(args, app: App) -> int:
    """Score stored answers and filled sheet copies against a person's labels. Sends nothing; reads the database read-only."""
    from . import evaluate as ev
    conn = None
    try:
        sheet = read_label_sheet(Path(args.sheet), meta=_sheet_meta(args.meta))
        raters = []
        try:
            conn = connect_readonly(app.home)
        except FileNotFoundError:
            pass  # no database yet: only --rater files can score
        pairs = ev.stored_pairs(conn, sheet) if conn else []
        if args.model:
            pairs = [p for p in pairs if p[0] in args.model]
            absent = [m for m in args.model if m not in {p[0] for p in pairs}]
            if absent:
                print(f"no stored answers on this sheet's evidence for {', '.join(absent)}; ask with "
                      f"`ninshubur qualify --profile {sheet.meta['profile']} --from-sheet {args.sheet} --model M`", file=sys.stderr)
                return 2
        if args.prompt_hash:
            pairs = [p for p in pairs if p[1].startswith(tuple(args.prompt_hash))]
        raters += [ev.stored_rater(conn, sheet, m, h) for m, h in pairs]
        for spec in args.rater or []:
            path, _, name = spec.partition("=")
            raters.append(ev.sheet_rater(Path(path), sheet, name or None))
        if not raters:
            print("nothing to score: no stored answers on this sheet's evidence and no --rater file; ask with "
                  f"`ninshubur qualify --profile {sheet.meta['profile']} --from-sheet {args.sheet}`", file=sys.stderr)
            return 2
        prices = ev.load_prices(Path(args.prices)) if args.prices else None
        rep = ev.evaluate(sheet, raters, reps=args.reps, seed=args.seed, now=app.now(), prices=prices)
    except (LabelSheetError, ValueError) as e:
        print(f"cannot evaluate: {e}", file=sys.stderr)
        return 2
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
        print("cannot evaluate: database is older than this build; run `ninshubur status` once to migrate it", file=sys.stderr)
        return 2
    finally:
        if conn:
            conn.close()
    md = ev.render_markdown(rep)
    print(ev.to_json(rep) if args.json else md, end="")
    if not args.no_save:
        if args.output:  # only its own endings go: in "qwen-2.5" the ".5" is part of the name
            out = Path(args.output)
            stem = out.with_suffix("") if out.suffix.lower() in (".md", ".json") else out
            md_path, json_path = (stem.with_name(stem.name + end) for end in (".md", ".json"))
        else:
            md_path, json_path = ev.report_paths(app.home, rep)
        write_private(md_path, md)
        write_private(json_path, ev.to_json(rep))
        print(f"report written: {md_path} and {json_path.name} (readable by you only)", file=sys.stderr)
    return 0


def cmd_export(args, app: App) -> int:
    try:
        return _export(args, app)
    except OSError as e:   # the file can't be made there: a folder, no permission, a full disk
        print(f"export {args.what}: cannot write {args.output or app.home / 'feeds'}: {e.strerror or e}", file=sys.stderr)
        return 2


def _export_feeds(args, app: App) -> int:
    """An Atom and a JSON-lines file for each profile and each order, or for the one profile named."""
    if args.output or args.since or args.format:
        print("export feed: takes --profile only; it always writes <name>.atom and <name>.jsonl under feeds/", file=sys.stderr)
        return 2
    if args.profile and args.profile not in app.profiles:
        print(f"export feed: no profile {args.profile!r}; `ninshubur profiles` lists them", file=sys.stderr)
        return 2
    written = [p for name in ([args.profile] if args.profile else app.profiles)
               for p in resultfeed.write_profile(app.conn, app.home, name, now=app.now(), tz=app.tz)]
    if not args.profile:
        every, broken = orders.load_all(app.home)
        written += [p for o in every for p in resultfeed.write_order(app.conn, app.home, o.id, now=app.now(), tz=app.tz)]
        for name, why in broken.items():
            print(f"export feed: order {name} left out: {why}", file=sys.stderr)
    for path in written:
        print(f"written {path}")
    return 0


def _export(args, app: App) -> int:
    if args.what == "run-report":
        args.format = args.format or "md"
        # main_db is off for it (see _main): it reads the database read-only
        return run_report(args, app.home, app.now())
    if args.what == "feed":
        return _export_feeds(args, app)
    if args.what == "provider-facts":
        kept: list[Path] = []
        path = export_provider_facts(app.conn, app.home, app.now(), out=Path(args.output) if args.output else None, kept=kept)
        print(f"written {path}")
        for old in kept:
            print(f"  the changed file that was there is kept as {old}")
        return 0
    statuses = tuple(x.strip() for x in args.status.split(",") if x.strip())
    if args.profile and args.profile not in app.profiles:
        print(f"unknown profile {args.profile!r}; known: {', '.join(app.profiles) or 'none'}", file=sys.stderr)
        return 2
    unknown = [x for x in statuses if x not in STATUS_ORDER]
    if args.what in ("digest", "suggestions") and (unknown or not statuses):
        print(f"--status: {', '.join(map(repr, unknown)) or 'none given'}; known: {', '.join(STATUS_ORDER)}", file=sys.stderr)
        return 2
    if args.what == "items" and args.profile:
        print("export items holds everything gathered, for no one profile: leave --profile out, or use `export suggestions --profile`", file=sys.stderr)
        return 2
    if args.what == "label-sheet":
        if not args.profile:
            print("label-sheet needs --profile (the sheet is drawn for one profile's question)", file=sys.stderr)
            return 2
        profile = app.profiles[args.profile]
        try:
            path, sheet = write_label_sheet(qualify_subjects(app, profile) if profile.qualify else [], profile, app.home,
                                            sample=args.sample, seed=args.seed, now=app.now(),
                                            out=Path(args.output) if args.output else None, force=args.force,
                                            exclude=[Path(x) for x in args.exclude])
        except LabelSheetError as e:
            print(e, file=sys.stderr)
            return 2
        q = profile.qualify
        print(f"written {path}")
        print(f"  {len(sheet.rows)} row(s) drawn from {sheet.population} with seed {sheet.seed}, over {len(sheet.strata)} strata "
              f"(counts in {label_meta_path(path).name}); no model output is in the sheet")
        for x in sheet.excluded:
            print(f"  left out {x['in_population']} subject(s) already on {x['sheet']}")
        if sheet.set_aside:
            print(f"  the meta file of the sheet drawn here before is kept as {sheet.set_aside.name}; read a copy of that sheet with --meta")
        if len(sheet.rows) < sheet.asked:
            print(f"  note: {sheet.asked} were asked for, but only {sheet.population} have evidence")
        print(f"  question: {q.question}")
        print(f"  fill the label column with one of: {', '.join(q.labels)}; note is free text; leave the other columns as they are")
        return 0
    kept = []
    try:
        fmt = args.format or ("md" if args.what == "digest" else "csv")
        if args.what in ("items", "prospects") and fmt == "md":
            fmt = "csv"
        path = export_files(app.conn, app.suggester, app.home, what=args.what, fmt=fmt, profile=args.profile,
                            statuses=statuses, since=parse_since(args.since, app.now()), now=app.now(), tz=app.tz,
                            out=Path(args.output) if args.output else None, event=args.event, kept=kept)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    print(f"written {path}")
    for old in kept:
        print(f"  the changed file that was there is kept as {old}")
    if args.format == "html":
        print("open it in a browser and use Print to PDF for a PDF copy")
    return 0


# --- parser ----------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ninshubur", description="Policy-first intelligence crawler")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="load config, policy and schemas; report sources").set_defaults(fn=cmd_check)
    sp = sub.add_parser("stop", help="stop ALL fetching (daemon, run, lookup, explorer) until `resume`",
                        description="Writes a STOP file in the data folder. Every request is refused while it exists, "
                                    "so it works on any system, with or without a service manager.")
    sp.add_argument("reason", nargs="?", default="stopped by hand", help="why (kept in the file and the policy log)")
    sp.set_defaults(fn=cmd_stop, bare=True)
    rs = sub.add_parser("resume", help="remove the global STOP file")
    rs.add_argument("--dry-run", action="store_true", help="show who stopped it and why; change nothing")
    rs.set_defaults(fn=cmd_resume, bare=True)
    he = sub.add_parser("health", help="ok, degraded or stopped, with the reasons and since when (exit code 0, 1, 2)",
                        description="Is anything standing still: a STOP file, a full disk, a daemon that has stopped, a source "
                                    "that brings nothing, an idle explorer and more (docs/USAGE.md, section 8e). Reads only, "
                                    "except with --no-daemon; works when the config is broken.")
    he.add_argument("--no-daemon", action="store_true",
                    help="stop reporting a daemon that doesn't run (you stopped it for good); one that runs again is watched again")
    he.add_argument("--json", action="store_true", help="the same answer as /healthz's state, since and why")
    he.set_defaults(fn=cmd_health, bare=True)
    up = sub.add_parser("uptime", help="share of awake-and-online due cycles that worked, n, and the excused hours",
                        description="Counted from the heartbeats the daemon and `explore run` write; hours asleep, offline "
                                    "or off are excused and printed beside the number.")
    up.add_argument("--days", type=positive_days, default=7.0, help="how many days back (default 7)")
    up.add_argument("--json", action="store_true", help="the report as JSON")
    up.set_defaults(fn=cmd_uptime, bare=True)
    sc = sub.add_parser("score", help="pages, days worked, requests lost by cause with intervals, URLs waiting; stores today's row",
                        description="Counts read from this data folder, each with its n; a share of 20 or more requests or cycles "
                                    "gets a Wilson 95% interval. Writes one row a day to score/daily.jsonl (running it again "
                                    "replaces that day's row).")
    sc.add_argument("--days", type=whole_days, default=7, help="how many days back, as whole UTC days ending today (default 7)")
    sc.add_argument("--losses", action="store_true",
                    help="rank the causes of loss by what they cost (pages lost); reads only, stores nothing")
    sc.add_argument("--json", action="store_true", help="the score (or with --losses, the ranking) as JSON")
    sc.add_argument("--no-store", action="store_true", help="print only; do not write today's row")
    sc.set_defaults(fn=cmd_score, bare=True)
    be = sub.add_parser("bench", help="real orders through the real explorer path on a hand-written offline web, scored with n",
                        description="Runs the explorer on a synthetic web (tests/samples/bench) in a temporary data folder: "
                                    "never ~/.ninshubur, never the network. Prints the scores, and how they differ from the recorded "
                                    "baseline. A synthetic web is not the live web.")
    be.add_argument("--json", action="store_true", help="the scores as one JSON object, keys sorted, no time in it")
    be.add_argument("--against", metavar="FILE", help="compare this run with the `--json` of another run: exit 1 and name every "
                                                      "score that is worse, else print 'no score worse'")
    be.add_argument("--write-baseline", action="store_true", help="record this run as the baseline (by hand only)")
    be.add_argument("--samples", metavar="DIR", help="a copy of the sample folder to run instead of the checkout's own")
    be.set_defaults(fn=cmd_bench, bare=True, own_home=True)
    ub = sub.add_parser("uptime-backfill", help="one-off: rebuild the explorer's hourly uptime before the first heartbeat "
                                                "from the pages it read (preview; --write keeps it)",
                        description="Reads explorer_frontier.fetched_at (read only) and makes one reconstructed beat per whole "
                                    "UTC hour before the first real explorer heartbeat. It is kept in logs/beats-reconstructed/, "
                                    "never in logs/beats/, and `ninshubur uptime` prints it on its own line. Sleep and off time "
                                    "cannot be known, so its lost count is an upper bound. Without --write it only previews.")
    ub.add_argument("--write", action="store_true", help="write the reconstructed beats (a re-run replaces them)")
    ub.set_defaults(fn=cmd_uptime_backfill, bare=True)
    sv = sub.add_parser("serve", help="Ninshubur's own web page on 127.0.0.1 (read-only database, nothing created)",
                        description="A local page that shows the crawler, the sources, the budgets, the explorer and the settings, "
                                    "and lets you stop all fetching, pause or resume a source, close the explorer's breaker and "
                                    "change a setting (each with a preview first). This machine only. See docs/USAGE.md.")
    sv.add_argument("--port", type=int, help="default 8790, or the config key serve.port (8787 to 8789 belong to Trioditis and Lunete)")
    sv.set_defaults(fn=cmd_serve, bare=True)
    dm = sub.add_parser("demo", help="try the page on invented companies: a throwaway data folder, no network, no model",
                        description="Builds a demo data folder (invented companies, a demo profile, the real pipeline on replay "
                                    "fixtures, a stand-in model on 127.0.0.1), serves the page on it and opens it. Your own data "
                                    "folder is never read. Ctrl+C stops it and removes the folder unless --dir is given.")
    dm.add_argument("--port", type=int, help="the page's port (default 8795, or a free one if that is taken)")
    dm.add_argument("--dir", type=Path, help="keep the demo in DIR instead of a temp folder; a DIR that holds one is reused")
    dm.add_argument("--no-open", action="store_true", help="print the address; don't open a browser")
    dm.add_argument("--check", action="store_true", help="build the demo, report, remove it and exit (no page)")
    dm.set_defaults(fn=cmd_demo, bare=True, own_home=True)
    r = sub.add_parser("run", help="fetch due sources once (or --daemon) and rebuild suggestions")
    r.add_argument("--once", action="store_true", help="(default)")
    how = r.add_mutually_exclusive_group()
    how.add_argument("--daemon", action="store_true")
    r.add_argument("--force", action="store_true", help="ignore schedules")
    r.add_argument("--source", help="only this source")
    how.add_argument("--replay", metavar="DIR", help="serve samples from DIR instead of the network")
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("sources", help="trust registry")
    ss = s.add_subparsers(dest="scmd", required=True)
    ss.add_parser("list").set_defaults(fn=cmd_sources_list)
    t = ss.add_parser("test", help="run the admission checklist (H1-H8) against a configured source")
    t.add_argument("name", nargs="?")
    t.add_argument("--all", action="store_true", help="test every enabled source, one after another; exit 1 if any is refused")
    t.set_defaults(fn=cmd_sources_test)
    a = ss.add_parser("add", help="admit a new source: the checklist must pass before it is written to config")
    a.add_argument("name")
    a.add_argument("--adapter", required=True)
    a.add_argument("--from-candidate", type=int)
    a.add_argument("--param", action="append", help="k=v (repeatable)")
    a.add_argument("--tier", required=True, type=int, choices=[0, 1, 2, 3])
    a.add_argument("--owner", required=True)
    a.add_argument("--owner-url", required=True)
    a.add_argument("--terms-url", required=True)
    a.add_argument("--licence", required=True)
    a.add_argument("--legal-basis", default="public_business_info")
    a.add_argument("--rate-limit", required=True, help="documented or measured limit, free text")
    a.add_argument("--content-type")
    a.add_argument("--schema")
    a.add_argument("--reviewed-by", required=True)
    a.add_argument("--review-every-days", type=int)
    a.add_argument("--robots-reviewed-status", type=int, choices=[401, 403],
                   help="the status this host's robots.txt answers, recorded after you have read the host's terms; "
                        "without it a 401 or 403 on robots.txt puts the whole host off limits")
    a.add_argument("--robots-reviewed-path", action="append", metavar="PREFIX",
                   help="a path prefix (repeat up to 3 times) that this host's robots.txt disallows but whose written terms "
                        "invite programs to use, recorded after you have read them; needs --robots-reviewed-terms-url. "
                        "Honoured only on the adapter's own hosts, and never against a robots.txt rule that names Ninshubur")
    a.add_argument("--robots-reviewed-terms-url", metavar="URL",
                   help="the https URL of the terms that invite that use; needs --robots-reviewed-path")
    a.add_argument("--replace", action="store_true", help="overwrite a source of the same name (config.yaml is copied to a .bak file first)")
    a.set_defaults(fn=cmd_sources_add)
    rv = ss.add_parser("review", help="show quarantine reasons; --clear restores a quarantined source")
    rv.add_argument("name")
    rv.add_argument("--clear", action="store_true")
    rv.add_argument("--clear-event", metavar="UID", help="reset one event's flags (event_sites)")
    rv.set_defaults(fn=cmd_sources_review)
    c = ss.add_parser("candidates", help="hosts discovered in content (never fetched)")
    c.add_argument("--top", type=int, default=30)
    c.add_argument("--reject", type=int, metavar="ID", help="mark one candidate as rejected")
    c.add_argument("--reject-host", metavar="HOST", help="reject every new candidate on this host (and subdomains)")
    c.set_defaults(fn=cmd_sources_candidates)
    add_boards_command(ss)
    for name, about in (("enable", "resume a paused source (a quarantine stays until `review --clear`)"),
                        ("disable", "pause a source (its health and any quarantine stay on record)")):
        e = ss.add_parser(name, help=about)
        e.add_argument("name")
        e.set_defaults(fn=cmd_sources_toggle, cmd=name)
    pr = sub.add_parser("profiles", help="list profiles")
    pr.add_argument("pcmd", nargs="?", default="list", choices=["list", "check"])
    pr.set_defaults(fn=cmd_profiles)
    sg = sub.add_parser("suggest", help="ranked suggestions")
    sg.add_argument("--profile")
    sg.add_argument("--kind")
    sg.add_argument("--top", type=_one_or_more, default=TOP, help=f"how many to list (default {TOP}); exploration_share of them, rounded down, "
                                                         "come from below the cut and are marked exploring")
    sg.add_argument("--plan", type=_minutes, metavar="MINUTES", help="e.g. 45m or 2h: best set within that time")
    sg.add_argument("--held", action="store_true", help="show held suggestions instead")
    sg.add_argument("--json", action="store_true")
    sg.add_argument("--regroup-dry-run", action="store_true",
                    help="count the old one-per-posting hiring suggestions the next run expires in favour of one per "
                         "company; writes nothing")
    sg.set_defaults(fn=cmd_suggest)
    co = sub.add_parser("companies", help="hiring companies, one row per canonical company key")
    co.add_argument("--dupes", action="store_true",
                    help=f"list near-miss names of different companies and the {ALIASES_FILE} line that merges each pair; "
                         "writes nothing")
    co.add_argument("--json", action="store_true")
    co.set_defaults(fn=cmd_companies)
    em = sub.add_parser("embed", help="make the relevance embeddings of stored items and profile anchors on the local model")
    em.add_argument("--dry-run", action="store_true", help="count what would be embedded; send nothing, write nothing")
    em.add_argument("--batch", type=int, default=32, metavar="N", help="texts per request (default: 32)")
    em.add_argument("--json", action="store_true")
    em.set_defaults(fn=cmd_embed)
    ql = sub.add_parser("qualify", help="ask a model the profile's qualify question about each company, from stored evidence")
    ql.add_argument("--profile", required=True)
    ql.add_argument("--slot", choices=["local", "router", "cloud"], default="local",
                    help="which llm: slot answers (default: local, the model on this machine)")
    ql.add_argument("--model", help="model name; on the router slot one of llm.router.models (default: the slot's model)")
    ql.add_argument("--dry-run", action="store_true", help="show what would be asked and the cost estimate; send nothing")
    ql.add_argument("--max-usd", type=_usd_cap, metavar="AMOUNT", help="stop before this much is spent; required for a remote slot")
    ql.add_argument("--limit", type=int, metavar="N",
                    help="ask at most N subjects: the closest in meaning to the profile first when relevance.embeddings.enabled, "
                         "else in key order")
    ql.add_argument("--again", action="store_true", help="also ask subjects whose last good answer is still current, or whose reply was unclear")
    ql.add_argument("--show", action="store_true", help="list the stored answers and send nothing")
    ql.add_argument("--from-sheet", metavar="SHEET", help="ask on a label sheet's subjects and evidence exactly as drawn, "
                    "not on the stored evidence of today (for `ninshubur evaluate`)")
    ql.add_argument("--meta", metavar="FILE", help="the sheet's meta file, when it is not beside the sheet as <sheet>.meta.json")
    ql.add_argument("--qualify-file", metavar="FILE", help="ask a qualify: block from this YAML file instead of the profile's "
                    "(a second prompt to compare; it must keep the same answers)")
    ql.add_argument("--rank", action="store_true", help="also ask for fit, 0 to 100, so the answers can be ranked "
                    "(`ninshubur evaluate` then reports average precision); same answers and rules, its own prompt hash")
    ql.add_argument("--json", action="store_true")
    ql.set_defaults(fn=cmd_qualify)
    sh = sub.add_parser("show")
    sh.add_argument("id", type=int)
    sh.set_defaults(fn=cmd_show)
    ac = sub.add_parser("accept")
    ac.add_argument("id", type=int)
    ac.set_defaults(fn=cmd_feedback, cmd="accept")
    di = sub.add_parser("dismiss")
    di.add_argument("id", type=int)
    di.add_argument("--reason")
    di.set_defaults(fn=cmd_feedback, cmd="dismiss")
    dn = sub.add_parser("done")
    dn.add_argument("id", type=int)
    dn.add_argument("--outcome", required=True, choices=["won", "lost", "meeting", "reply", "none"])
    dn.add_argument("--minutes", type=_minutes_spent)
    dn.set_defaults(fn=cmd_feedback, cmd="done")
    add_explore_commands(sub)
    add_settings_commands(sub)
    order_verbs = add_order_commands(sub)  # `order`: new, edit, preview, apply, pause, resume, list, log, undo (ordercli.py)
    add_recipe_commands(sub)  # `recipe`: import, list, show, retire, undo, check (recipecli.py)
    add_order_try_verbs(order_verbs)  # `order try`, `order results` (ordertry.py)
    add_order_sheet_verbs(order_verbs)  # `order sheet`, `order score` (ordersheet.py)
    add_look_command(sub)
    evp = sub.add_parser("evaluate", help="score stored qualify answers (and filled sheet copies) against a labelled sheet")
    evp.add_argument("--sheet", required=True, help="the labelled sheet (its meta file beside it, or --meta)")
    evp.add_argument("--meta", metavar="FILE", help="the sheet's meta file, when it is not beside the sheet as <sheet>.meta.json")
    evp.add_argument("--model", action="append", metavar="M", help="score only this model's stored answers (repeatable; default: all)")
    evp.add_argument("--prompt-hash", action="append", metavar="H", help="score only answers to this prompt (a prefix is enough)")
    evp.add_argument("--rater", action="append", metavar="CSV[=NAME]", help="also score a filled copy of the sheet (repeatable)")
    evp.add_argument("--reps", type=int, default=10_000, help="bootstrap resamples (default 10000)")
    evp.add_argument("--seed", type=int, default=7, help="bootstrap seed (default 7)")
    evp.add_argument("--prices", metavar="FILE", help="a provider-facts file (`export provider-facts`): adds each rater's "
                                                      "list-price cost (default: tokens only, no cost)")
    evp.add_argument("-o", "--output", metavar="FILE", help="report path (.md and .json are written; default: feeds/eval-<profile>-seed<N>-<date>)")
    evp.add_argument("--no-save", action="store_true", help="print the report only; write nothing")
    evp.add_argument("--json", action="store_true", help="print the JSON report instead of the markdown")
    evp.set_defaults(fn=cmd_evaluate, main_db=False)
    ex = sub.add_parser("export", help="digest (md/html/csv), suggestions (csv), items (csv), prospects (csv), label-sheet (csv), "
                                       "provider-facts (json), run-report (md/json) or feed (atom and jsonl) to feeds/")
    ex.add_argument("what", choices=["digest", "suggestions", "items", "prospects", "label-sheet", "provider-facts", "run-report", "feed"])
    ex.add_argument("--days", type=int, metavar="N", help="run-report: count only the last N days (default: everything stored)")
    ex.add_argument("--sample", type=int, default=100, metavar="N", help="label-sheet: how many rows to draw (default 100)")
    ex.add_argument("--seed", type=int, default=7, help="label-sheet: the same seed draws the same rows (default 7)")
    ex.add_argument("--force", action="store_true", help="label-sheet: replace an existing sheet (its labels are lost)")
    ex.add_argument("--exclude", action="append", default=[], metavar="SHEET",
                    help="label-sheet: leave out every subject already on this earlier sheet (repeatable)")
    ex.add_argument("--event", help="prospects: one event (item id or uid)")
    ex.add_argument("--format", choices=["md", "html", "csv", "json"],
                    help="default: md for the digest and run-report, csv for the rest; json: run-report only")
    ex.add_argument("--profile")
    ex.add_argument("--status", default="new,accepted,held", help="comma list; default new,accepted,held")
    ex.add_argument("--since", metavar="7d", help="only suggestions/items updated in the last N d/w/h")
    ex.add_argument("-o", "--output", help="file path (default: feeds/<what>-<week>[-profile].<fmt>)")
    ex.set_defaults(fn=cmd_export)
    lk = sub.add_parser("lookup", help="crawl one event's pages now (event id, uid, title fragment or #suggestion)")
    lk.add_argument("event")
    lk.add_argument("--dry-run", action="store_true", help="fetch and extract, store nothing, print what was found")
    lk.add_argument("--replay", metavar="DIR", help="serve samples from DIR instead of the network")
    lk.set_defaults(fn=cmd_lookup)
    fg = sub.add_parser("forget", help="erase a person or a company and everything that points at them; never collected again",
                        description="Shows what would be removed, asks, then deletes it and puts a salted hash of the name on "
                                    "the forgotten list. Cannot be undone. Exported files are listed, not changed.")
    fg.add_argument("type", choices=["person", "company"])
    fg.add_argument("name", help='the name as written ("Jane Doe"); for a company also its domain (acme.com)')
    fg.add_argument("--dry-run", action="store_true", help="show what would be removed; change nothing")
    fg.add_argument("--yes", action="store_true", help="erase without asking (needed when not typed at a terminal)")
    fg.add_argument("--lift", action="store_true", help="take the name off the forgotten list (restores nothing)")
    fg.set_defaults(fn=cmd_forget)
    sw = sub.add_parser("sweep", help="run the retention sweep now, after showing what it would delete",
                        description="Deletes what is past its date, and stored comments recognised as a person offering their "
                                    "own work (the filter misses many). The sweep made by `ninshubur run` never deletes those "
                                    "comments. Says how many database rows go (saved gold pages are not counted) and asks "
                                    "first. Cannot be undone.")
    sw.add_argument("--dry-run", action="store_true", help="show what would be removed; change nothing")
    sw.add_argument("--yes", action="store_true", help="delete without asking (needed when not typed at a terminal)")
    sw.set_defaults(fn=cmd_sweep)
    st = sub.add_parser("status", help="source health, held and quarantined counts, last retention sweep")
    st.add_argument("--json", action="store_true", help="everything the web page shows, as one JSON document")
    st.set_defaults(fn=cmd_status)
    sub.add_parser("budget", help="daily budgets and per-source stats").set_defaults(fn=cmd_budget)
    from .gold.cli import add_parsers as add_gold_parsers
    add_gold_parsers(sub)
    return p


def cannot_open(e: OSError | sqlite3.Error, home: Path, db: Path | None = None) -> str | None:
    """What to say, and what to do, when the data folder or a database (``db``, else ninshubur.db) can't be opened. None for an error that is not the
    computer's or the file's (a bug of ours), which keeps its traceback."""
    if isinstance(e, OSError):
        at, folder = Path(e.filename or home).absolute(), home.absolute()
        if at != folder and folder not in at.parents and at not in folder.parents and e.errno not in (errno.ENOSPC, errno.EDQUOT):
            return f"cannot use {at}: {e.strerror or type(e).__name__}; check that it is there and that you may read and write it"
        step = ("free some space on its disk" if e.errno in (errno.ENOSPC, errno.EDQUOT)
                else "make it a folder you can write to, or set NINSHUBUR_HOME to a folder you can write to")
        return f"cannot use {e.filename or home}: {e.strerror or type(e).__name__}. The data folder is {home}; {step}"
    db = db or db_path(home)
    match (getattr(e, "sqlite_errorcode", None) or 0) & 0xFF:  # the low byte is the kind, the rest a detail of it
        case sqlite3.SQLITE_NOTADB | sqlite3.SQLITE_CORRUPT:
            return (f"cannot read the database {db}: {e}. Put a good copy back, or move the file away and the next command "
                    "starts an empty one")
        case sqlite3.SQLITE_READONLY | sqlite3.SQLITE_CANTOPEN | sqlite3.SQLITE_PERM:
            return f"cannot write to the database {db}: {e}; make the file and its folder writable"
        case sqlite3.SQLITE_BUSY | sqlite3.SQLITE_LOCKED:
            return f"another program is using the database {db}: {e}; try again when it has finished"
        case sqlite3.SQLITE_FULL | sqlite3.SQLITE_IOERR:
            return f"cannot write to the database {db}: {e}; check that the disk has room"
    return None


def damaged_databases(home: Path) -> list[tuple[Path, sqlite3.DatabaseError]]:
    """Each of the two databases that can't be read, with SQLite's own reason, found by reading both: an error does not say
    which file it comes from, and advice to move a file away must never name a healthy one."""
    from .explorer.store import DB_NAME as EXPLORER_DB
    out = []
    for path in (db_path(home), home / "explorer" / EXPLORER_DB):
        try:
            conn = connect_readonly(path=path)
        except (FileNotFoundError, sqlite3.OperationalError):
            continue
        except sqlite3.DatabaseError as e:
            out.append((path, e))
            continue
        try:
            if (found := conn.execute("PRAGMA quick_check(1)").fetchone()[0]) != "ok":
                e = sqlite3.DatabaseError(" ".join(str(found).split()))
                e.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
                out.append((path, e))
        except sqlite3.DatabaseError as e:
            if _is_damage(e):
                out.append((path, e))
        finally:
            conn.close()
    return out


def _is_damage(e: sqlite3.Error) -> bool:
    return (getattr(e, "sqlite_errorcode", None) or 0) & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def main(argv: list[str] | None = None, *, dotenv: bool = True) -> int:
    """``dotenv=False``: leave the current folder's ``.env`` alone (the demo runs its commands in a folder of its own)."""
    with private_files(), guarded_output():
        return _main(argv, dotenv)


def _with_folder(folder: str, command: str) -> str:
    """How to type ``ninshubur command`` for one data folder, in the shell this system most likely has."""
    if os.name == "nt":
        return f'$env:NINSHUBUR_HOME="{folder}"; ninshubur {command}'
    return f"NINSHUBUR_HOME={folder} ninshubur {command}"


def _only_reads(args) -> bool:
    if args.fn is cmd_health:
        return not args.no_daemon
    if args.fn is cmd_uptime_backfill:
        return not args.write
    if args.fn is cmd_score:
        return args.no_store or args.losses  # else it stores today's row
    return args.fn in (cmd_uptime, ordercli.cmd_list, ordercli.cmd_show, ordercli.cmd_log, ordercli.cmd_preview,
                       recipecli.cmd_list, recipecli.cmd_show, recipecli.cmd_check)


def _read_dotenv(args) -> str | None:
    """The current folder's ``.env``, read before any command asks for the data folder: `stop` must stop the folder `run`
    uses. A ``bare`` command takes only the names that choose files, never a key. Returns why the command can't go on.

    When the file can't be read and the shell names no data folder, the file may name one: `stop` still stops the folder
    it knows and says so (``args.env_unread``), a command that only reads warns, and everything else is refused, so that
    nothing is started or changed in a folder nobody asked for."""
    bare = getattr(args, "bare", False)
    try:
        load_dotenv(only=FOLDER_VARS if bare else None)
    except ConfigError as e:
        if not bare:
            if getattr(args.fn, "__wrapped__", None) is explorecli.cmd_stop:  # explore commands are wrapped
                return f"{e}. To stop all fetching, the explorer included, type `ninshubur stop`, which works beside this file"
            return str(e)
        why = str(e).replace(", or run ninshubur from another folder", "")
        if "NINSHUBUR_HOME" in os.environ:  # the shell wins over the file, so the folder is known
            print(f"warning: {why}", file=sys.stderr)
        elif args.fn is cmd_stop:
            args.env_unread = why
        elif _only_reads(args):
            print(f"warning: {why}. That file may name another data folder; this reads {data_home()}", file=sys.stderr)
        else:
            command = "resume" if args.fn is cmd_resume else "..."
            return (f"{why}. That file may name the data folder, so nothing was changed. Name the folder yourself; for the "
                    f"default one: {_with_folder('~/.ninshubur', command)}")
    return None


def _main(argv: list[str] | None, dotenv: bool) -> int:
    args = build_parser().parse_args(argv)
    if dotenv and not getattr(args, "own_home", False) and (why := _read_dotenv(args)) is not None:
        print(f"refusing to run: {why}", file=sys.stderr)
        return 3
    if getattr(args, "bare", False):  # `stop` and `resume` must work even when the config, policy or database is broken
        return int(args.fn(args, None) or 0)
    try:
        app = App(verbose=args.verbose, quiet_overlay=getattr(args, "quiet_overlay", False),
                  starts_daemon=getattr(args, "daemon", False) is True)
        if getattr(args, "main_db", True) and getattr(args, "what", None) != "run-report":  # opened up front, so a schema error refuses before any work
            _ = app.conn
    except (PolicyError, ConfigError, ProfileError, SchemaError) as e:
        print(f"refusing to run: {e}", file=sys.stderr)
        return 3
    except (OSError, sqlite3.Error) as e:
        if (why := cannot_open(e, data_home())) is None:
            raise
        print(f"refusing to run: {why}", file=sys.stderr)
        return 3
    try:
        return int(args.fn(args, app) or 0)
    except NoReplayFolder as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    except sqlite3.DatabaseError as e:  # damage met after ninshubur.db was opened, there or in the explorer's database
        if not _is_damage(e) or not (damaged := damaged_databases(app.home)):
            raise
        for path, why in damaged:
            print(f"refusing to run: {cannot_open(why, app.home, path)}", file=sys.stderr)
        return 3
    finally:
        if "fetcher" in app.__dict__:
            try:
                asyncio.run(app.fetcher.aclose())
            except Exception:  # noqa: BLE001, S110 — a failed close at exit must not hide the command's result
                pass
        if "conn" in app.__dict__:
            app.conn.close()


if __name__ == "__main__":
    sys.exit(main())
