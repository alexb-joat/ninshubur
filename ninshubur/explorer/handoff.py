# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The one-way handoff from the explorer to main Ninshubur: capped JSONL files, and nothing else.

The explorer *writes* records (events and jobs from sites in trial or admitted) to
``~/.ninshubur/explorer/out/YYYY-MM-DD.jsonl``. Main Ninshubur *reads* them: it never opens the explorer's database,
and the explorer never opens main's. Killing the explorer (``kill -9``, OOM, a full disk) can leave at worst a torn
last line, which the reader skips; main keeps running either way.

Caps (writer and reader both enforce them): a line is at most ``MAX_LINE`` bytes, a file at most ``MAX_FILE`` bytes,
``KEEP_DAYS`` files are kept. The reader re-validates every line against the schema below, scans its text for taint
again, and stores what passes as a Tier 3 item of the source ``explorer``, always **held** and marked "found by
explorer"; the explorer's own taint codes travel with it. A line that fails any check is counted and skipped, never
stored. One flag stops reading: ``explorer: {read_inbox: false}`` in config.yaml.

A version 1 event line may also carry ``published``, the date the page itself states it was published (text, at most its cap,
only when it parses and is no later than a day after the fetch): the reader keeps it as the item's publication time and
takes lines without it as before. Version 2 lines are described next.

Line version 2 carries a record of an *order* (``orders.py``): ``{v, id, order, fields, site, page, stage, taint,
found_at}``. The reader accepts it only for an order that is running now, or one that is paused now and was running at the line's
``found_at`` (``orders.ran_stretches``, from the orders' audit log), so a pause loses nothing found before it; only with the fields that order declares (every
required one present, each of its declared type and inside its size: a wrong one refuses the whole line, nothing is
coerced), and then runs the fields through the order's schema (``order.<id>.v1``) like any adapter's record. It is stored
held, Tier 3, as the other lines are. Version 1 lines are read exactly as before.

A version 2 line may also carry ``again: true``: the page was read a second time (``much.look_again``) and this is the only record
on it of its thing (``orders.thing``: the name, the links and the days, not the price or another value that changes). When main
holds no record of the line's id and exactly one of that thing from that page, the line replaces it: the same row, the new values,
the change on record. In every other case a line adds or updates by its id alone, and a page that gave nothing sends no line, so
it takes nothing away.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import math
import os
import re
import sqlite3
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .. import detectors, money
from .. import orders as order_files
from ..adapters.base import AdapterSpec
from ..config import Config, SourceConfig
from ..db import one, rows, write_lock
from ..erase import Forgotten, person_norm
from ..forget_orders import Person
from ..ingest import Ingestor
from ..items import DateRef, Item, item_uid
from ..logs import JsonlLog
from ..policy import Policy, check_url, host_of
from ..schemas import ORDER_LIMITS, _iso_or_mail, get_schema, parse_when, project, register_order, sanitize_str, written_zone
from .caps import OPTIONAL_KEYS, RECORD_CAPS
from .traps import canonical

VERSION = 1
ORDER_VERSION = 2
MAX_LINE = 4096
MAX_FILE = 2_000_000
KEEP_DAYS = 14
READ_PER_CALL = 4_000_000
FILE_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}\.jsonl$")
MAX_TIME = 4_102_444_800  # 2100-01-01: no hand-off line is from later
KEYS = frozenset({"v", "id", "type", "name", "url", "start", "end", "place", "org", "site", "page", "stage", "taint",
                  "found_at"})
# A line may also carry ``published`` (OPTIONAL_KEYS): the date the page states it was published, text of at most its cap. It is
# there only when it parses and is not in the future; lines written before the field existed lack it and are still read.
SKEW = 86400  # a publication date up to a day after the fetch (or after main's clock) is clock skew and kept; later is not
ORDER_KEYS = frozenset({"v", "id", "order", "fields", "site", "page", "stage", "taint", "found_at"})
CAPS = {"id": 24, **RECORD_CAPS, "site": 253, "page": 2048}  # the explorer's record caps, so the two can't drift
SOURCE = SourceConfig(name="explorer", adapter="explorer", trust={"tier": 3, "owner": "Ninshubur explorer",
                                                                  "legal_basis": "public_business_info"})
SPEC = AdapterSpec(name="explorer", kind="discovery", hosts=frozenset(), schema="", expected_content_type="",
                   base_interval_s=86400, max_interval_s=86400 * 7, default_tier=3, legal_basis="public_business_info")
INBOX_SCHEMA = """CREATE TABLE IF NOT EXISTS explorer_inbox (
    file TEXT PRIMARY KEY, offset INTEGER NOT NULL DEFAULT 0, lines INTEGER NOT NULL DEFAULT 0,
    stored INTEGER NOT NULL DEFAULT 0, bad INTEGER NOT NULL DEFAULT 0, at REAL, head TEXT)"""
INBOX_COLUMNS = {"head": "TEXT"}  # added since the table's first version: an older table gains them in place


def out_dir(home: Path) -> Path:
    return home / "explorer" / "out"


def first_line_print(start_of_file: bytes) -> str | None:
    """A file's fingerprint: the hash of its first whole line (looked for in its first ``MAX_LINE`` + 1 bytes), or
    None while that line isn't whole. Beside the offset it tells today's file from a new one under the same name."""
    n = start_of_file.find(b"\n", 0, MAX_LINE + 1)
    return hashlib.sha256(start_of_file[:n + 1]).hexdigest()[:32] if n >= 0 else None


def published_time(value, now: float) -> float | None:
    """The time a ``published`` text names, or None when it is no text, does not parse, or is later than ``now`` plus ``SKEW``."""
    at = parse_when(value) if isinstance(value, str) and value else None
    return at if at is not None and at <= now + SKEW else None


_END_OF_DAY = re.compile(r"^(\d{4}-?(?:\d\d-?\d\d|W\d\d-?\d))[Tt ]24.*")


def event_time(value: str) -> float | None:
    """The day an event starts or ends, as the page wrote it: midnight UTC of that day, like a day without a time, which every
    reader (``export.stored_day``) shows as that day in every zone. 24:00 ends the day in front of it, so it stays that day.
    None for a year before 2000 the page did not write in full: the mail date form reads "99" as 1999, which is a guess."""
    at = parse_when(value)
    d = _iso_or_mail(_END_OF_DAY.sub(r"\1", value.strip())) if at is not None else None
    if d is None:
        return at
    if d.year < 2000 and str(d.year) not in value:
        return None
    return datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp()


def record_id(r: dict) -> str:
    key = "|".join(str(r.get(k, "")) for k in ("site", "type", "name", "start", "url"))
    return hashlib.sha256(key.encode()).hexdigest()[:24]


SHORT_SID = 6    # a guess: a visit's number this short could be guessed by trying, and a site rarely has a million things


def _same_link(value, numbered: bool = True):
    """A record's link as what tells one record from another: ``traps.canonical``, which is made for fetching, with the two things it
    drops that can name another thing put back. A route after ``#`` (``#/e/1``, ``#!/e/1``; an anchor such as ``#tickets`` is not one) and a
    ``sid`` that is a number: of up to ``SHORT_SID`` digits always, of up to ten when ``numbered``; a session in letters or longer stays out."""
    try:
        if not isinstance(value, str):
            return value
        said = urlsplit(value)
        at = urlsplit(canonical(value))
        sid = [(k, v) for k, v in parse_qsl(said.query)
               if k.lower() == "sid" and v.isdigit() and len(v) <= (10 if numbered else SHORT_SID)]
        query = urlencode(sorted(parse_qsl(at.query, keep_blank_values=True) + sid))
        route = said.fragment.removeprefix("!").rstrip("/")
        return urlunsplit((at.scheme, at.netloc, at.path, query, route if route.startswith("/") else ""))
    except ValueError:  # not an address: the line check refuses it, so its id is never used
        return value


NAME_PATHS = ("name", "headline", "title", "legalName", "itemOffered.name")    # the structured values that are a thing's name


def sid_names_things(order: order_files.Order, records: list[dict]) -> bool:
    """Whether one page's links show that a long numbered ``sid`` names the thing there: two of them differ in it. A visit's number is the
    same on every link of a page and new at the next read."""
    said = set()
    for fields in records:
        for n, v in fields.items():
            if order.fields.get(n, {}).get("type") == "url" and _same_link(v) != _same_link(v, False):
                said.add(tuple(x for k, x in parse_qsl(urlsplit(v).query) if k.lower() == "sid"))
    return len(said) > 1


def order_record_id(order: order_files.Order, fields: dict, site: str, start: str = "", numbered: bool = False) -> str:
    """The same record read again gets the same id: the order, the site and the values of its required fields (all of its
    fields when none is required), so a changed price updates the record main holds instead of adding another. A link counts by its
    canonical form (``traps.canonical``: no tracking parameters, the query sorted), so a list that links to a page with
    ``?utm_source=list`` names the same record as the page itself. ``start`` is for a record its page tells apart from another by the
    day it starts (``reach.orders.starts_apart``), and is part of the id then; every other record has none, so its day may move.

    A ``sid`` of seven to ten digits counts when the page shows that it names things (``numbered``, ``sid_names_things``). Otherwise it
    may be the visit's, so it is left out and the thing's name, with the day of its ``startDate`` when the order reads one, stands for it;
    a record with no name keeps it."""
    from ..results import _bare_name
    names = order.required or sorted(fields)
    said = [n for n, path in ((order.how.get("structured") or {}).get("map") or {}).items() if path in NAME_PATHS]
    bare = [_bare_name(fields.get(n)) for n in said]
    links = [n for n in names if order.fields.get(n, {}).get("type") == "url"]
    drop = not numbered and bool(bare) and all(bare)
    values = [[n, _same_link(fields.get(n), not drop) if n in links else fields.get(n)] for n in names]
    named = []
    if drop and any(_same_link(fields.get(n)) != _same_link(fields.get(n), False) for n in links):
        if not set(said) <= set(names):
            named = [["sid", bare]]
        mapped = (order.how.get("structured") or {}).get("map") or {}
        days = [str(fields[n])[:10] for n, path in mapped.items() if path.split(".")[-1] == "startDate" and fields.get(n)]
        if days:    # two of one name on two days are two things; a lost one is worse than one shown twice
            named.append(["day", days])
    key = json.dumps([order.id, site, values, *([start] if start else []), *named], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(key.encode()).hexdigest()[:24]


# -- the explorer's side --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class NotWritten:
    """The answer of ``on_records`` when a page's records are not all in the file for a reason that passes (a full disk, a file at its
    cap): the page is to be read again from ``since`` on. A record refused for what it says is not such a reason."""
    since: float


class Writer:
    """Appends records to today's file. Never raises into the explorer's cycle: a full disk or a capped file stops
    writing and says so in the explorer log. What was appended is safe once ``sync`` says so."""

    def __init__(self, home: Path, log: JsonlLog, now: Callable[[], float] = time.time):
        self.dir = out_dir(home)
        self.log = log
        self.now = now
        self.written = 0
        self.refused = 0
        self.reasons: dict[str, int] = {}  # why records were refused: the reader's reason codes, line_too_long, file_full
        self.failed: str | None = None
        self.put_off = 0        # records not written for a reason that passes: the disk, or the file's cap
        self._unsynced: Path | None = None

    def _path(self) -> Path:
        return self.dir / (time.strftime("%Y-%m-%d", time.gmtime(self.now())) + ".jsonl")

    def write(self, records: list[dict]) -> None:
        self._append([{"v": VERSION, "id": record_id(r), **{k: r[k] for k in KEYS - {"v", "id", "found_at"}},
                       **({"published": r["published"]} if published_time(r.get("published"), self.now()) is not None else {}),
                       "found_at": round(self.now(), 3)} for r in records])

    def order_record(self, order: order_files.Order, fields: dict, *, site: str, page: str, stage: str,
                     taint: tuple[str, ...] | list[str] = (), start: str = "", again: bool = False,
                     numbered: bool = False) -> bool:
        """Hand off one record of ``order`` (line version 2). The line is checked here with the reader's own check, for this
        order only while it is running, so the explorer never writes a line main would refuse: a refused record is counted
        in ``refused`` and ``reasons`` (the reader's reason codes) and not written. ``start``, ``numbered``: see ``order_record_id``. Returns whether
        the line was written."""
        line = {"v": ORDER_VERSION, "id": order_record_id(order, fields, site, start, numbered), "order": order.id, "fields": fields, "site": site,
                "page": page, "stage": stage, "taint": list(taint), "found_at": round(self.now(), 3), **({"again": True} if again else {})}
        try:
            raw = json.dumps(line, ensure_ascii=False).encode()
        except (TypeError, ValueError):
            self.refused += 1
            self.reasons["not_json"] = self.reasons.get("not_json", 0) + 1
            return False
        _, why = check_line(raw, orders={order.id: order} if order.state == "running" else {})
        if why:
            self.refused += 1
            self.reasons[why] = self.reasons.get(why, 0) + 1
            return False
        before = self.written
        self._append([line])
        return self.written > before

    def _append(self, records: list[dict]) -> None:
        if self.failed or not records:
            self.refused += len(records) if self.failed else 0
            self.put_off += len(records) if self.failed else 0
            return
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            os.chmod(self.dir, 0o700)
            path = self._path()
            fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                size = os.fstat(fd).st_size
                self._unsynced = path
                if size and os.pread(fd, 1, size - 1) != b"\n":  # a line torn by a kill: end it, so the next stands alone
                    _write_all(fd, b"\n")
                    size += 1
                for r in records:
                    line = (json.dumps(r, ensure_ascii=False) + "\n").encode()
                    if len(line) > MAX_LINE or size + len(line) > MAX_FILE:
                        self.refused += 1
                        why = "line_too_long" if len(line) > MAX_LINE else "file_full"
                        self.reasons[why] = self.reasons.get(why, 0) + 1
                        self.put_off += why == "file_full"
                        continue
                    _write_all(fd, line)
                    size += len(line)
                    self.written += 1
            finally:
                os.close(fd)
            self._prune()
        except OSError as e:
            self.refused += len(records)
            self.put_off += len(records)
            self._fail(e)

    def _fail(self, e: OSError) -> None:
        self.failed = f"{type(e).__name__}: {e.strerror or e}"
        self.log.write({"event": "handoff_write_failed", "detail": self.failed[:200]})

    def sync(self) -> bool:
        """Have the disk keep what was appended since the last call. False when it can't: some errors show only here."""
        path, self._unsynced = self._unsynced, None
        if path is None:
            return True
        try:
            fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError as e:
            if e.errno in _NO_SYNC:
                return True
            self._fail(e)
            return False
        with contextlib.suppress(OSError):  # a new file's name is in its folder, which not every system can sync
            fd = os.open(self.dir, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        return True

    def try_again_at(self) -> float:
        """From when the records that were put off have a chance: the next run after a failed write, tomorrow's file after a full one."""
        now = self.now()
        return now if self.failed else now - now % 86400 + 86400

    def _prune(self) -> None:
        files = sorted(p for p in self.dir.iterdir() if FILE_NAME.match(p.name))
        for p in files[:-KEEP_DAYS]:
            p.unlink(missing_ok=True)


# What a file system answers that has no sync at all: the lines are written, and nothing more can be had.
_NO_SYNC = frozenset({errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP})


def _write_all(fd: int, data: bytes) -> None:
    """A disk that is nearly full takes part of a write and calls it no error; the rest then says why it can't."""
    while data:
        data = data[os.write(fd, data):]


# -- main Ninshubur's side ------------------------------------------------------------------------------------------
@dataclass
class InboxReport:
    enabled: bool = True
    files: int = 0
    lines: int = 0
    stored: int = 0
    updated: int = 0
    copies: int = 0  # events main already holds from another page or site: read, not stored again
    forgotten: int = 0          # order records about a forgotten person, and postings of a forgotten company: read, not stored
    tainted: int = 0
    dropped_taint: int = 0
    bad: int = 0
    reasons: dict[str, int] = field(default_factory=dict)
    skipped_files: list[str] = field(default_factory=list)

    def refuse(self, why: str) -> None:
        self.bad += 1
        self.reasons[why] = self.reasons.get(why, 0) + 1


def _str(v, cap: int) -> bool:
    return isinstance(v, str) and len(v) <= cap


def _order_field(value, spec: dict) -> str:
    """Why a value is not what the order declared for the field ("" when it is). Strict: no number is read from a
    string, no string cut, no list shortened."""
    t = spec["type"]
    lim = ORDER_LIMITS
    if t in ("str", "date", "datetime", "host", "url", "enum"):
        if not isinstance(value, str):
            return "wrong_field_type"
        if t == "enum":
            return "" if value in spec["values"] else "wrong_field_type"
        cap = {"str": int(spec.get("max", lim["str_default"])), "date": CAPS["start"], "datetime": CAPS["start"],
               "host": CAPS["site"], "url": CAPS["url"]}[t]
        if len(value) > cap:
            return "field_too_large"
        if t == "url" and check_url(value) or t == "host" and (not value or check_url("https://" + value + "/")):
            return "bad_url"
        return ""
    if t == "money":
        return "wrong_field_type" if money.problem(value) else ""
    if t == "bool":
        return "" if type(value) is bool else "wrong_field_type"
    if t in ("int", "float"):
        if type(value) is not int and not (t == "float" and type(value) is float):
            return "wrong_field_type"
        if isinstance(value, float) and not math.isfinite(value):
            return "wrong_field_type"
        return "" if abs(value) <= (2 ** 53 if t == "int" else 1e18) else "field_too_large"
    if t == "list_str":
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            return "wrong_field_type"
        if len(value) > int(spec.get("max_items", lim["list_default"])) or any(
                len(x) > int(spec.get("max", lim["item_default"])) for x in value):
            return "field_too_large"
        return ""
    return "wrong_field_type"


def _check_order_line(r: dict, orders, ran=None) -> tuple[dict | None, str]:
    """A version 2 line (see the module doc). ``orders`` answers ``.get(id)`` with the order of that id, and ``ran(id, at)`` says
    whether a paused order was running at that time."""
    if set(r) - {"again"} != ORDER_KEYS or r.get("again", True) is not True:
        return None, "wrong_keys"
    if r["stage"] not in ("trial", "admitted"):
        return None, "wrong_version_type_or_stage"
    if not all(_str(r[k], cap) for k, cap in (("id", CAPS["id"]), ("order", 40), ("site", CAPS["site"]), ("page", CAPS["page"]))):
        return None, "bad_field"
    order = orders.get(r["order"]) if orders is not None else None
    if order is None or order.state != "running" and (order.state != "paused" or ran is None):
        return None, "unknown_or_not_running_order"
    if not isinstance(r["fields"], dict):
        return None, "bad_field"
    if not isinstance(r["taint"], list) or len(r["taint"]) > 20 or not all(_str(c, 40) for c in r["taint"]):
        return None, "bad_taint"
    if type(r["found_at"]) not in (int, float) or not 0 <= r["found_at"] < MAX_TIME:
        return None, "bad_time"
    if order.state == "paused" and not ran(order.id, r["found_at"]):
        return None, "unknown_or_not_running_order"
    if any(k not in order.fields for k in r["fields"]):
        return None, "undeclared_field"
    for name in order.required:
        v = r["fields"].get(name)
        if v is None or isinstance(v, str) and not v.strip():
            return None, "missing_required_field"
    for name, v in r["fields"].items():
        why = _order_field(v, order.fields[name])
        if why:
            return None, why
    if check_url(r["page"]):
        return None, "bad_url"
    host = host_of(r["page"]) or ""
    if not (host == r["site"] or host.endswith("." + r["site"])):
        return None, "site_mismatch"
    return r, ""


def check_line(raw: bytes, orders=None, ran=None) -> tuple[dict | None, str]:
    """A line from the explorer, or None and why not. Every key, type and size is checked; nothing is coerced.

    ``orders`` is for version 2 lines: something with ``get(order_id)`` that answers the order. Without it every version 2 line
    is refused (``unknown_or_not_running_order``), and so is a line of an order that is not running. ``ran(order_id, at)`` is main's
    one exception: a paused order's line is read when it answers that the order was running at the line's ``found_at``. The writer
    gives none, so nothing is written for a paused order."""
    if len(raw) > MAX_LINE:
        return None, "line_too_long"
    try:
        r = json.loads(raw)
    except (ValueError, RecursionError):
        return None, "not_json"
    try:  # an escaped lone surrogate is valid JSON and can't be stored: refused here, or it would stop every later read
        json.dumps(r, ensure_ascii=False).encode()
    except (ValueError, RecursionError):
        return None, "bad_field"
    if isinstance(r, dict) and type(r.get("v")) is int and r["v"] == ORDER_VERSION:
        return _check_order_line(r, orders, ran)
    if not isinstance(r, dict) or set(r) - OPTIONAL_KEYS != KEYS:
        return None, "wrong_keys"
    if r["v"] != VERSION or r["type"] not in ("event", "hiring") or r["stage"] not in ("trial", "admitted"):
        return None, "wrong_version_type_or_stage"
    if not all(_str(r[k], cap) for k, cap in CAPS.items() if k in r) or not r["name"].strip():
        return None, "bad_field"
    if not isinstance(r["taint"], list) or len(r["taint"]) > 20 or not all(_str(c, 40) for c in r["taint"]):
        return None, "bad_taint"
    # a time: json.loads also hands over NaN, Infinity and integers of thousands of digits, and float() of such an
    # integer raises, which would stop the reader at this line on every tick
    if type(r["found_at"]) not in (int, float) or not 0 <= r["found_at"] < MAX_TIME:
        return None, "bad_time"
    if check_url(r["page"]) or (r["url"] and check_url(r["url"])):
        return None, "bad_url"
    host = host_of(r["page"]) or ""
    if not (host == r["site"] or host.endswith("." + r["site"])):
        return None, "site_mismatch"
    return r, ""


_CLOCKED = re.compile(r"\d:\d|\d[Tt]\d")


def _item(r: dict, codes: tuple[str, ...], now: float) -> Item:
    name = sanitize_str(r["name"], CAPS["name"]) or ""
    when = event_time if r["type"] == "event" else parse_when  # a job's posted time is a moment, an event's is a day
    at = when(r["start"]) if r["start"] else None
    end = when(r["end"]) if r["end"] else None
    # the publication time of an event is the page's own statement, never later than the fetch (or main's clock) plus a day
    published = at if r["type"] == "hiring" else published_time(r.get("published"), min(float(r["found_at"]), now))
    dates = []
    if at is not None:
        dates.append(DateRef("event_start" if r["type"] == "event" else "posted", at, end if r["type"] == "event" else None))
    moment = parse_when(r["start"]) if r["type"] == "event" and _CLOCKED.search(r["start"]) else None  # tells showings apart
    zone = written_zone(r["start"]) if moment is not None else None  # None: the page names none
    # a job's validThrough, as the page wrote it: the day after which it is no longer open
    closes = {"valid_through": r["end"]} if r["type"] == "hiring" and end is not None else {}
    return Item(uid=item_uid("explorer", r["id"]), source="explorer", kind=r["type"], title=name, url=r["url"] or r["page"],
                text="", published_at=published, dates=dates, tier=3,
                attrs={"found_by": "explorer", "site": r["site"], "page": r["page"], "stage": r["stage"],
                       "place": sanitize_str(r["place"], CAPS["place"]) or "", "org": sanitize_str(r["org"], CAPS["org"]) or "",
                       **({"moment": moment} if moment is not None else {}), **({"zone": zone} if zone is not None else {}), **closes},
                tainted=bool(codes), taint_codes=codes, taint_severity="medium" if codes else None)


def _same_showing(new: dict, held: dict) -> bool:
    """Whether two items of one event on one day (their attrs) are one showing. A day alone adds nothing to what is held, but a
    time is kept when only the day is held: it may be one of several. Where a page names no zone, the clock times are compared."""
    moment, other = new.get("moment"), held.get("moment")
    if moment is None:
        return True
    if other is None:
        return False
    zone, its = new.get("zone"), held.get("zone")
    if zone is None or its is None:
        return moment + (zone or 0) == other + (its or 0)
    return moment == other


# The longest name looked for inside a text, in words as ``person_norm`` counts them ("Anne-Marie" is two).
NAME_WORDS = 20


def _words(text: str) -> list[tuple[int, int]]:
    """Where the words of ``text`` begin and end. ``person_norm`` itself says of each character whether it parts two words, so a name is
    cut here as it was when it went on the list; a combining mark belongs to its word."""
    out, start = [], None
    for i, ch in enumerate(text):
        if ch.isalnum() or person_norm(ch):
            start = i if start is None else start
        elif start is not None:
            out.append((start, i))
            start = None
    return out if start is None else [*out, (start, len(text))]


def without_forgotten(fg: Forgotten, value):
    """``value`` of an order's field, with every forgotten person's name inside a longer text replaced as ``forget person`` replaced it
    in the rows (``forget_orders.Person``), so a page read again brings no name back. The list holds hashes only, so each run of up to
    ``NAME_WORDS`` words is looked up, the longest first, whatever stands between them: "Jane. Roe" is taken for the name too, as a
    word too many gone is better than a name come back. One word alone is no name here, as in ``Inbox._forgotten``."""
    if isinstance(value, list):
        return [without_forgotten(fg, v) for v in value]
    if not isinstance(value, str) or not fg.any():
        return value
    words = _words(value)
    runs = {value[a:b] for i, (a, _) in enumerate(words) for _, b in words[i:i + NAME_WORDS]}
    for name in sorted(fg.persons_of(runs), key=lambda n: (-len(n), n)):
        value = Person(name, [name]).scrub(value)
    return value


def _order_item(r: dict, order: order_files.Order, row: dict, codes: tuple[str, ...]) -> Item:
    """The stored form of a version 2 line: ``row`` is what the order's schema kept (``schemas.project``). The title is the
    first text field the record has, and the link the first URL field, else the page it was read on."""
    title = next((str(row[n]) for n, s in order.fields.items() if s["type"] == "str" and row.get(n)), "") or order.title
    url = next((str(row[n]) for n, s in order.fields.items() if s["type"] == "url" and row.get(n)), "") or r["page"]
    values = {n: row[n] for n in order.fields if n in row}
    # a time is stored as the moment it is; the zone the page wrote it in goes beside it (None: the page names none), for the table
    zones = {n: written_zone(r["fields"].get(n)) for n in values if order.fields[n]["type"] == "datetime"}
    return Item(uid=item_uid("explorer", r["id"]), source="explorer", kind="discovery", title=title[:CAPS["name"]], url=url, text="",
                published_at=None, tier=3,
                attrs={"found_by": "explorer", "order": order.id, "fields": values, "site": r["site"], "page": r["page"],
                       "stage": r["stage"], **({"zones": zones} if zones else {})},
                tainted=bool(codes), taint_codes=codes, taint_severity="medium" if codes else None)


def _still_fits(value, spec: dict) -> bool:
    """Whether a value main stored for a field is still what the order declares for it (its person may have edited the order since)."""
    t = spec["type"]
    if t in ("date", "datetime"):  # stored as a time, see ``schemas.project``
        return type(value) in (int, float)
    return not _order_field(value, spec)


def _keep_from_other_pages(conn: sqlite3.Connection, item: Item, order: order_files.Order) -> None:
    """Fill the fields this page did not give with what another page gave for the same record, so a list that only names a thing does
    not empty what the thing's own page said. ``attrs["read_on"]`` keeps the page of each field that is not from the item's ``page``:
    a field goes empty when the page it was read on is read again without it. A value both pages give is the latest one's. Nothing is
    kept from a record a detector flagged, and of a date and the words kept for it (``Order.words_beside``) only what the latest page gave."""
    held = one(conn, "SELECT attrs, tainted FROM items WHERE uid=?", (item.uid,))
    if held is None or held["tainted"]:
        return
    old = json.loads(held["attrs"] or "{}")
    values, page, had = item.attrs["fields"], item.attrs["page"], old.get("read_on") or {}
    zones = old.get("zones") if isinstance(old.get("zones"), dict) else {}
    read_on = {}
    pairs = {n: w for n in order.fields if (w := order.words_beside(n))}
    said = {pairs[n] for n in pairs if n in values} | {n for n, w in pairs.items() if w in values}
    for n, v in (old.get("fields") or {}).items():
        source = had.get(n, old.get("page"))
        if n not in values and n not in said and source != page and n in order.fields and _still_fits(v, order.fields[n]):
            values[n], read_on[n] = v, source
            if n in zones:
                item.attrs.setdefault("zones", {})[n] = zones[n]
    if read_on:
        item.attrs["read_on"] = read_on


def _replace(conn: sqlite3.Connection, item: Item, order: order_files.Order) -> None:
    """For a line of a second read: give the one record main holds of this thing from this page the new reading's id, so that
    storing ``item`` updates it instead of adding a row. Nothing is renamed when main has the id already, or when none or
    several records of the page are of the thing, or one is flagged."""
    what = order_files.thing(order, item.attrs["fields"])
    if what is None or one(conn, "SELECT 1 AS x FROM items WHERE uid=?", (item.uid,)) is not None:
        return
    same = []
    for r in rows(conn, """SELECT id, attrs FROM items WHERE source=? AND kind='discovery' AND tainted=0
                           AND json_extract(attrs, '$.order')=? AND json_extract(attrs, '$.page')=?""",
                  (SOURCE.name, order.id, item.attrs["page"])):
        old = json.loads(r["attrs"])
        elsewhere = old.get("read_on") or {}
        if order_files.thing(order, {n: v for n, v in (old.get("fields") or {}).items() if n not in elsewhere}) == what:
            same.append(r["id"])
    if len(same) == 1:
        conn.execute("UPDATE items SET uid=? WHERE id=?", (item.uid, same[0]))


class _Orders:
    """The running and paused orders, read from the data folder the first time a version 2 line asks (a tick with only version 1
    lines, or none, never opens the orders folder), and the stretches a paused one ran, read the first time one is asked for."""

    def __init__(self, home: Path):
        self.home = home
        self.by_id: dict[str, order_files.Order] | None = None
        self.stretches: dict[str, list[tuple[float, float]]] | None = None
        self.schemas: dict[str, dict] = {}

    def get(self, order_id: str) -> order_files.Order | None:
        if self.by_id is None:
            self.by_id = {o.id: o for o in order_files.load_all(self.home)[0] if o.state in ("running", "paused")}
        return self.by_id.get(order_id)

    def ran(self, order_id: str, at: float) -> bool:
        """Whether the audit log has the order running at ``at``, in a stretch that has ended."""
        if self.stretches is None:
            self.stretches = order_files.ran_stretches(self.home)
        return any(start <= at <= end for start, end in self.stretches.get(order_id, ()))

    def schema(self, order: order_files.Order) -> dict:
        """The order's schema (``order.<id>.v1``), registered on first use in this read."""
        if order.id not in self.schemas:
            self.schemas[order.id] = get_schema(register_order(order.id, order.fields))
        return self.schemas[order.id]


class Inbox:
    """Main Ninshubur's reader, kept for the daemon's life. The table and the offsets are set up once, and a tick
    with nothing new costs one directory listing: no file is opened, nothing is queried, nothing is built. A file is
    opened only when its size differs from what was read of it, and its offset is asked of the database again then,
    so a second reader (``explore inbox`` beside the daemon) can't make this one read lines twice.

    A file is known by its name and the fingerprint of its first line. When the explorer's folder is cleared and
    today's file is written again, the new file is shorter than the offset, or its first line differs, or the offset
    no longer falls just after a line end: main reads it from its start and logs one ``explorer_inbox_reset`` line.
    A line read again that way is an update of the item main already has (items are keyed by their uid).

    Each record is stored in one transaction with the place reached in the file, so a kill between two lines, or inside one, makes the
    next read go on where this one stopped. Read twice, an old line could bring back a row that a later line had replaced."""

    def __init__(self, conn: sqlite3.Connection, policy: Policy, home: Path, *, ingestor: Ingestor | None = None,
                 now: Callable[[], float] = time.time):
        self.conn, self.policy, self.home, self.now = conn, policy, home, now
        self.ingestor = ingestor
        self.log = JsonlLog(home / "logs" / "policy.jsonl")
        self.offsets: dict[str, int] | None = None  # file name -> bytes read, as of this reader's last look

    def _files(self) -> list[tuple[str, os.stat_result | None]]:
        d = out_dir(self.home)
        if not d.is_dir() or d.is_symlink():
            return []
        out = []
        with os.scandir(d) as it:
            for e in it:
                if FILE_NAME.match(e.name):
                    try:
                        out.append((e.name, e.stat(follow_symlinks=False)))
                    except OSError:
                        out.append((e.name, None))
        return sorted(out, key=lambda x: x[0])

    def _forgotten(self, fields: dict) -> bool:
        """Whether a field of an order's record is a forgotten person, so the next crawl does not store the row again. A value
        of one word is not counted: "Paris" forgotten as a person must not block every row about the city."""
        fg = Forgotten(self.conn)
        if not fg.any():
            return False
        for v in fields.values():
            many = v if isinstance(v, list) else [v]
            if many and all(isinstance(x, str) and " " in person_norm(x) and fg.has("person", name=x)
                            for x in many):
                return True
        return False

    def _is_copy(self, item: Item) -> bool:
        """Whether ``item`` is an event main already holds under another id, found on another page or site: the same address, name
        and start. The first one stays as it is. One without a date is not judged, and a flagged item never keeps a clean one out."""
        at = next((d.at for d in item.dates if d.kind == "event_start"), None)
        if item.kind != "event" or at is None:
            return False
        if one(self.conn, "SELECT 1 AS x FROM items WHERE uid=?", (item.uid,)) is not None:
            return False  # the same record read again: an update
        same = self.conn.execute("""SELECT i.attrs FROM items i JOIN item_dates d ON d.item_id=i.id AND d.kind='event_start' AND d.at=?
                                    WHERE i.source=? AND i.kind='event' AND i.url=? AND i.title=? AND i.tainted=0""",
                                 (at, SOURCE.name, item.url, item.title))
        return any(_same_showing(item.attrs, json.loads(x[0] or "{}")) for x in same)

    def _save_place(self, name: str, offset: int, lines: int, stored: int, bad: int, head: str | None) -> None:
        """Note how far file ``name`` is read, and add to its counts."""
        self.conn.execute("""INSERT INTO explorer_inbox(file, offset, lines, stored, bad, at, head) VALUES (?,?,?,?,?,?,?)
                             ON CONFLICT(file) DO UPDATE SET offset=excluded.offset, lines=lines+excluded.lines,
                               stored=stored+excluded.stored, bad=bad+excluded.bad, at=excluded.at,
                               head=COALESCE(excluded.head, head)""", (name, offset, lines, stored, bad, self.now(), head))

    def read(self, cfg: Config, *, dry_run: bool = False) -> InboxReport:
        """Read what the explorer wrote since last time into main's database (``dry_run``: count, store nothing)."""
        forgotten = Forgotten(self.conn)
        rep = InboxReport(enabled=cfg.get("explorer", "read_inbox", default=True) is not False)
        if not rep.enabled:
            return rep
        try:
            files = self._files()
        except OSError:
            return rep
        if not files:
            return rep
        if self.offsets is None:
            with self.conn:
                self.conn.execute(INBOX_SCHEMA)
                have = {r[1] for r in self.conn.execute("PRAGMA table_info(explorer_inbox)")}
                for col, decl in INBOX_COLUMNS.items():
                    if col not in have:
                        self.conn.execute(f"ALTER TABLE explorer_inbox ADD COLUMN {col} {decl}")
            self.offsets = {r["file"]: int(r["offset"]) for r in self.conn.execute("SELECT file, offset FROM explorer_inbox")}
        ing = self.ingestor
        source_ready = False
        orders = _Orders(self.home)
        budget = READ_PER_CALL
        d = out_dir(self.home)
        for name, lst in files:
            if lst is None:
                rep.skipped_files.append(f"{name}: can't open")
                continue
            if not stat.S_ISREG(lst.st_mode):  # told from the listing: a FIFO is never opened (it would block the tick)
                rep.skipped_files.append(f"{name}: " + ("a symlink, never followed" if stat.S_ISLNK(lst.st_mode)
                                                        else "not a regular file"))
                continue
            if lst.st_size > MAX_FILE:
                rep.skipped_files.append(f"{name}: over {MAX_FILE:,} bytes, read up to the cap")
            known = self.offsets.get(name, 0)  # shorter than that: a new file under an old name, opened to be sure
            if budget <= 0 or known <= lst.st_size and min(lst.st_size, MAX_FILE) <= known:
                continue
            try:
                fd = os.open(d / name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            except OSError:
                rep.skipped_files.append(f"{name}: can't open")
                continue
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):  # swapped since the listing
                    rep.skipped_files.append(f"{name}: not a regular file")
                    continue
                pos = one(self.conn, "SELECT offset, head FROM explorer_inbox WHERE file=?", (name,))
                start = int(pos["offset"]) if pos else 0
                head = first_line_print(os.pread(fd, min(st.st_size, MAX_LINE + 1), 0))
                why = ""
                if start and st.st_size < start:
                    why = "shorter"
                elif start and pos["head"] is not None and head != pos["head"]:
                    why = "first line changed"
                elif start and os.pread(fd, 1, start - 1) != b"\n":  # a row from before fingerprints, or a twin first line
                    why = "offset not at a line end"
                if why:  # a new file under an old name: read from its start
                    if not dry_run:
                        with self.conn:
                            self.conn.execute("UPDATE explorer_inbox SET offset=0, head=? WHERE file=?", (head, name))
                        self.log.write({"event": "explorer_inbox_reset", "file": name, "offset": start, "why": why})
                    start = 0
                self.offsets[name] = start
                end = min(st.st_size, MAX_FILE)
                if start >= end:
                    continue
                chunk = os.pread(fd, min(end - start, budget), start)
            finally:
                os.close(fd)
            cut = chunk.rfind(b"\n") + 1  # only whole lines; a torn tail waits (or is ended by the writer's next line)
            if cut == 0:
                continue
            rep.files += 1
            budget -= cut
            at_line, n_lines, n_stored, saved = start, 0, 0, (0, 0, rep.bad)   # saved: the counts the table has
            for raw in chunk[:cut].split(b"\n")[:-1]:
                at_line += len(raw) + 1
                n_lines += 1
                if not raw.strip():
                    continue
                rep.lines += 1
                r, why = check_line(raw, orders, orders.ran)
                if r is None:
                    rep.refuse(why)
                    continue
                order = row = None
                if r["v"] == ORDER_VERSION:  # an order's record: through the order's own schema, then the same taint rules
                    order = orders.get(r["order"])
                    proj = project(r["fields"], orders.schema(order), self.now())
                    if not proj.rows or any(f.severity == "high" for f in proj.findings):
                        rep.refuse("fields_rejected")
                        continue
                    row = proj.rows[0]
                    findings = [f for n, s in order.fields.items() if s["type"] == "list_str" and isinstance(row.get(n), list)
                                for f in detectors.scan_text(" ".join(row[n]))]
                    if row["_severity"] == "high" or detectors.worst(findings) == "high":
                        rep.dropped_taint += 1
                        continue
                    codes = tuple(dict.fromkeys([*r["taint"], *row["_taint"], *detectors.codes(findings)]))
                else:
                    findings = [f for k in ("name", "place", "org") for f in detectors.scan_text(r[k])]
                    if detectors.worst(findings) == "high":
                        rep.dropped_taint += 1
                        continue
                    codes = tuple(dict.fromkeys([*r["taint"], *detectors.codes(findings)]))
                if order is not None and self._forgotten(r["fields"]):
                    rep.forgotten += 1
                    continue
                if order is not None:
                    row = {n: without_forgotten(forgotten, v) if n in order.fields else v for n, v in row.items()}
                item = _order_item(r, order, row, codes) if order is not None else _item(r, codes, self.now())
                if forgotten.blocks(item):
                    rep.forgotten += 1
                    continue
                if self._is_copy(item):
                    rep.copies += 1
                    continue
                rep.tainted += int(bool(codes))
                if dry_run:
                    n_stored += 1
                    continue
                if not source_ready:
                    ing = ing or Ingestor(self.conn, self.policy, cfg, self.home, now=self.now)
                    ing.ensure_source(SOURCE, SPEC)
                    source_ready = True
                n_stored += 1
                with write_lock(self.conn):
                    if order is not None:
                        if r.get("again"):
                            _replace(self.conn, item, order)
                        _keep_from_other_pages(self.conn, item, order)
                    created = ing._store_item(item, SOURCE, float(r["found_at"]), held=True)
                    self._save_place(name, at_line, n_lines - saved[0], n_stored - saved[1], rep.bad - saved[2], head)
                saved = (n_lines, n_stored, rep.bad)
                rep.stored += int(created)
                rep.updated += int(not created)
            if not dry_run:
                self._save_place(name, start + cut, n_lines - saved[0], n_stored - saved[1], rep.bad - saved[2], head)
                self.offsets[name] = start + cut
        if rep.lines and not dry_run:  # once per batch the explorer handed off, not per tick: what main took and what it refused
            self.log.write({"event": "explorer_inbox", "files": rep.files, "lines": rep.lines, "stored": rep.stored,
                            "updated": rep.updated, "copies": rep.copies, "forgotten": rep.forgotten, "tainted": rep.tainted, "bad": rep.bad,
                            "dropped_taint": rep.dropped_taint, "reasons": rep.reasons})
        return rep


def read_inbox(conn: sqlite3.Connection, policy: Policy, cfg: Config, home: Path, *,
               now: Callable[[], float] = time.time, dry_run: bool = False) -> InboxReport:
    """One read with a reader of its own (the ``explore inbox`` command); the daemon keeps an ``Inbox``."""
    return Inbox(conn, policy, home, now=now).read(cfg, dry_run=dry_run)
