# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The gold builder: for each record of a frozen sample, fetch its page through Ninshubur's own ``Fetcher`` and keep the HTML
beside the API values, so an extractor can be scored against them.

``ninshubur gold build --sample FILE`` writes, in ``--out`` (default: the sample's folder), which must be
``<data folder>/gold`` or a folder inside it (``pages.pinned``)::

    pages/<sha256>.html     the page as it came back, whole (the named exception of row G64); 0600, never in a repository
    pairs.jsonl             one line per record: source, id, url, final_url, status, fetched_at, sha256, bytes, error, api
    build-summary.jsonl     one line per run: requests, loaded, refused (with the code) and seconds, per host

Every request goes through ``fetch.Fetcher`` with the live policy and config as they are, on the data folder's own database
and logs: robots.txt (and the host's crawl delay: 15 s on arXiv), the per-host pace shared with the daemon, the day's byte
budget, the byte caps and the STOP file. A page is asked for only through an admitted source of its host (``admit.py``).
Nothing here loosens a guardrail. The page URLs come from the sample, and each is checked against the fixed shape its
source's pages have (``PAGE_URL``) before it is asked for; a source with no such shape is skipped. A refused source is
recorded and skipped, never retried by another route.

One build at a time per folder: a run holds ``<out>/.build.lock`` (``pages.one_build``) from before anything is swept, read
or sent until it ends, and a second ``gold build`` into that folder refuses at once. Each record's page is checked against
the forgotten list, saved and its pair line written in one section under the gold lock (``pages.locked``), the lock
``forget`` holds while it lists and deletes pages; each write of ``pairs.jsonl`` keeps every line outside the run's sample.

Resumable: a record whose page is already on disk (its pair line has its address and a hash, and the file exists) is not fetched again.
A record that failed or was refused is tried again on the next run. A record whose page was removed by ``forget`` (or
withheld because it shows a forgotten name) is never asked for again; one removed by the retention sweep is asked for again
only when a person runs ``gold build`` again.

Privacy: the pairs file holds the sample's API values for the declared fields only (``fields.py``), which carry no person
field. The page snapshots may hold personal data (TED notices carry contact persons): row G64 says how long they stay and how
``forget`` reaches them.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..adapters.base import FetchPlan
from ..adapters.gold_pages import HOSTS, MIN_DELAY_S, PAGE_MAX_BYTES
from ..erase import Forgotten
from ..fetch import STOPPED, Fetcher, FetchStopped
from . import admit, pages
from . import audit as A
from .fields import FIELDS
from .pages import PAIRS_VERSION, read_pairs, snapshot_path, write_pairs  # noqa: F401 — what other gold commands import from here

# The one shape each source's page URLs have. A sample line whose URL doesn't fit is not fetched.
PAGE_URL = {
    "arxiv": re.compile(r"^https://arxiv\.org/abs/(?:[0-9]{4}\.[0-9]{4,5}|[a-z-]+(?:\.[A-Z]{2})?/[0-9]{7})(?:v[0-9]+)?$"),
    "ted": re.compile(r"^https://ted\.europa\.eu/en/notice/[0-9]+-[0-9]{4}/html$"),
    "ashby": re.compile(r"^https://jobs\.ashbyhq\.com/[A-Za-z0-9._-]+/[0-9a-f-]{36}$"),
    "greenhouse": re.compile(r"^https://job-boards\.greenhouse\.io/[A-Za-z0-9._-]+/jobs/[0-9]+$"),
}
# Which host, tier and legal basis a page has is not decided here: an admitted source of the page adapter says (admit.py).
# MIN_DELAY_S (3.5 s between two pages of a host, on top of the policy's pace and the host's crawl delay, which win when
# longer; arXiv's 15 s comes from its robots.txt) and the byte cap are the adapter's.
WALL_STOP_CODES = ("401", "403", "429")   # this many in a row from one source and the source is left alone
WALL_LIMIT = 3
NET_LIMIT = 3


_iso = pages.iso


def api_values(r: A.Record) -> dict[str, str]:
    """The record's API values for the declared fields (and a declared field's ``<field>_code``), nothing else."""
    declared = {f.name for f in FIELDS.get(r.source, ())}
    keep = declared | {f"{n}_code" for n in declared}
    return {k: v for k, v in sorted(r.api.items()) if k in keep}


# ------------------------------------------------------------------------------------------------------------- pairs file

def _loaded(out: Path, row: dict | None) -> bool:
    return bool(row and row.get("sha256") and snapshot_path(out, row["sha256"]).exists())


# ------------------------------------------------------------------------------------------------------------------ build

@dataclass
class HostStats:
    requests: int = 0
    loaded: int = 0
    refused: dict = field(default_factory=dict)     # code -> count
    failed: dict = field(default_factory=dict)      # error or status -> count
    skipped: int = 0                                # not asked: the source was left alone after a refusal or a wall
    seconds: float = 0.0
    note: str = ""
    host: str = ""                                  # the admitted source's host (empty when no source could ask)
    unadmitted: bool = False                        # no admitted source may ask for these pages: a person has to act
    error: str = ""                                 # the source ended on an error that is not the STOP file
    stopped: bool = False                           # the STOP file appeared (or was there) and the source was cut short by it


def _pair(r: A.Record, **kw) -> dict:
    d = {"v": PAIRS_VERSION, "source": r.source, "id": r.id, "url": r.url, "final_url": r.url, "status": None,
         "fetched_at": None, "sha256": None, "bytes": 0, "error": None, "api": api_values(r)}
    d.update(kw)
    return d


async def _one_source(fetcher: Fetcher, source: str, ps: admit.PageSource, todo: list[A.Record], out: Path,
                      results: dict[str, dict], flush, stats: HostStats, progress, sync, section) -> None:
    """Ask for each record's page in turn. ``section(record, decide)`` is the record's one locked section: under the gold
    lock it takes over the marks on disk, calls ``decide()`` (the forgotten-name check and the save; a record removed by
    forget meanwhile is not saved), writes the record's line, then lets go."""
    spec, src = ps.spec, ps.src
    _SENDER.set(stats)      # this source's own task: the requests its fetches send are counted here (``GoldFetcher``)
    stats.host =", ".join(sorted(spec.hosts))
    t0 = time.monotonic()
    wall = net = 0
    left_alone = ""
    for i, r in enumerate(todo, 1):
        sync()      # a record that ``forget`` marked while this run was going is not asked for
        if results[r.key].get("removed") == "forget":
            stats.skipped += 1
            continue
        if left_alone:
            results[r.key] = _pair(r, error=f"skipped: {left_alone}")
            stats.skipped += 1
            flush()
            continue
        if not PAGE_URL[source].match(r.url):
            results[r.key] = _pair(r, error="refused: url_shape (not the page address this source's pages have)")
            stats.refused["url_shape"] = stats.refused.get("url_shape", 0) + 1
            flush()
            continue
        plan = FetchPlan(url=r.url, key=f"gold:{r.url}", max_bytes=PAGE_MAX_BYTES, expected_content_type="text/html",
                         purpose="gold build")
        f = await fetcher.fetch(plan, src, spec, health=ps.health, review_due_at=ps.review_due_at, unconditional=True)
        err = f.error           # ``stats.requests`` was counted by ``GoldFetcher``, one for each request the fetch sent
        final_ok = bool(PAGE_URL[source].match(f.final_url or r.url))
        row = _pair(r, status=f.status, final_url=(f.final_url or r.url) if final_ok else r.url,
                    fetched_at=_iso(f.fetched_at) if f.fetched_at else None, bytes=len(f.body))
        if err == STOPPED:
            results[r.key] = _pair(r, error="stopped")
            stats.note = "stopped: the STOP file exists, nothing more was asked"
            stats.stopped = True
            flush()
            raise _Stopped
        if err and err.startswith("refused:"):
            code = err.removeprefix("refused:")
            stats.refused[code] = stats.refused.get(code, 0) + 1
            row["error"] = err
            left_alone = f"{source} refused ({code}); the source is left alone"
        elif err:
            row["error"] = err + (f" ({f.error_detail})" if f.error_detail else "")
            stats.failed[err] = stats.failed.get(err, 0) + 1
            net += 1
            if net >= NET_LIMIT:
                left_alone = f"{NET_LIMIT} network errors in a row"
        elif f.findings:
            codes = ",".join(x.code for x in f.findings)
            row["error"] = codes
            stats.failed[codes] = stats.failed.get(codes, 0) + 1
        elif f.status != 200:
            row["error"] = f"http_{f.status}"
            stats.failed[row["error"]] = stats.failed.get(row["error"], 0) + 1
        elif not final_ok:      # a redirect on the same site to somewhere that is not this source's kind of page
            row["error"] = "refused: final_url_shape (the answer came from an address that is not a page address of this source)"
            stats.failed["final_url_shape"] = stats.failed.get("final_url_shape", 0) + 1
        if not err:
            net = 0
        wall = wall + 1 if str(f.status) in WALL_STOP_CODES else 0
        if wall >= WALL_LIMIT and not left_alone:
            left_alone = f"{WALL_LIMIT} answers of {f.status} in a row"
        may_save = row["error"] is None

        def decide(r=r, row=row, body=f.body, may_save=may_save) -> None:
            """Under the gold lock: the forgotten list is read here, after any mark on disk was taken over, and the page is
            saved here, so ``forget`` (which lists pages under the same lock) either is seen by the check or sees the page."""
            if results[r.key].get("removed") == "forget":       # forgotten while this page was asked for: never saved
                stats.failed["removed_by_forget"] = stats.failed.get("removed_by_forget", 0) + 1
                return
            if _record_verdict(fetcher, r) != "clear":           # its address or values named after it was asked for
                results[r.key] = pages.mark_removed(row, "forget")
                stats.failed["removed_by_forget"] = stats.failed.get("removed_by_forget", 0) + 1
                return
            if may_save:
                if (verdict := _forgotten_verdict(fetcher, body)) == "hit":
                    pages.mark_removed(row, "forget")      # the page is not saved, and the line says so without the name
                    row["error"] = "withheld: the page shows a name on the forgotten list; it was not saved"
                    stats.failed["withheld_forgotten_name"] = stats.failed.get("withheld_forgotten_name", 0) + 1
                elif verdict == "unchecked":
                    row["error"] = "not saved: the forgotten-name check could not be made"
                    stats.failed["forgotten_name_unchecked"] = stats.failed.get("forgotten_name_unchecked", 0) + 1
                else:
                    row["sha256"] = pages.store(out, body)
                    stats.loaded += 1
            results[r.key] = row
        section(r, decide)
        row = results[r.key]
        progress(f"{source} {i}/{len(todo)} {'ok' if row['sha256'] else row['error']}")
    stats.seconds = time.monotonic() - t0
    if left_alone:
        stats.note = left_alone


class _Stopped(Exception):
    pass


def _ended_with_error(source: str, exc: BaseException, todo: list[A.Record], results: dict[str, dict], st: HostStats) -> None:
    """A source ended on an error that is not the STOP file (a full disk, a bug): say so in its summary, and mark the
    records it had not reached, so the run is not read as finished."""
    st.error = f"{type(exc).__name__}: {exc}"[:300]
    st.note = f"ended on an error ({st.error}); the records it had not reached were not asked for"
    for r in todo:
        if results[r.key].get("error") == "not fetched yet":
            results[r.key] = _pair(r, error=f"skipped: {source} ended on an error ({type(exc).__name__})")
            st.skipped += 1


def record_text(r: A.Record) -> str:
    """What a record holds that can name someone before its page is asked for: its address and all its API values."""
    vals = [v for x in (r.api or {}).values() for v in (x if isinstance(x, (list, tuple)) else [x])]
    return " ".join(str(x) for x in (r.url, *vals) if x is not None)


def names_forgotten(fg: Forgotten, r: A.Record) -> bool:
    """True when the record's address or one of its API values names someone on the forgotten list: a forgotten name as a
    run of words (Quillfeather Works, quillfeather-works, obrien-works) or with some of its words written together
    (quillfeatherworks, quillfeatherworks-group), the match ``forget`` makes in a pair line (``erase.Names``, the same
    search). Such a record is never asked for."""
    return fg.names_in(record_text(r), joined=True)


def _forgotten_verdict(fetcher: Fetcher, body: bytes) -> str | None:
    """``"hit"`` when the page shows a forgotten name (any length; only checked when the list is not empty), ``"unchecked"``
    when the check could not be made, else None. Neither is saved: fail closed."""
    try:
        return "hit" if pages.shows_forgotten_name(Forgotten(fetcher.conn), body) else None
    except Exception:   # noqa: BLE001 — any failure of the check means "can't tell", and a page that can't be judged is not kept
        return "unchecked"


def _record_verdict(fetcher: Fetcher, r: A.Record) -> str:
    """``"clear"`` when nothing of the record names someone forgotten, ``"named"`` when it does, ``"unchecked"`` when the
    check failed (treated as named: fail closed)."""
    try:
        fg = Forgotten(fetcher.conn)
        return "named" if fg.any() and names_forgotten(fg, r) else "clear"
    except Exception:   # noqa: BLE001 — a record that can't be judged is not asked for
        return "unchecked"


def plan(records: list[A.Record], out: Path, only: set[str] | None, limit: int | None) -> tuple[dict[str, list[A.Record]], int]:
    """What a run would fetch, by source, and how many records are already on disk."""
    have = {(d["source"], d["id"]): d for d in read_pairs(Path(out) / "pairs.jsonl")}
    todo: dict[str, list[A.Record]] = {}
    done = 0
    for r in records:
        if only and r.source not in only:
            continue
        row = have.get((r.source, r.id))
        if _loaded(out, row) and row.get("url") == r.url:     # another address for the same id is another page
            done += 1
            continue
        if row and row.get("removed") == "forget":     # forgotten: never asked for again (a person deletes the line to allow it)
            continue
        todo.setdefault(r.source, []).append(r)

    def failed_at(r: A.Record) -> str:
        """"" for a record not asked for yet, else when its page last failed: with ``--limit`` the others go first."""
        row = have.get((r.source, r.id)) or {}
        unasked = str(row.get("error") or "not fetched").startswith(("not fetched", "skipped", "stopped"))
        return "" if unasked else str(row.get("fetched_at") or "-")

    return {source: sorted(rs, key=failed_at)[:limit] for source, rs in todo.items()}, done


def _line_key(d: dict) -> tuple:
    return (d.get("source"), d.get("id"))


def build(fetcher: Fetcher, records: list[A.Record], out: Path, *, app, only: set[str] | None = None, limit: int | None = None,
          progress=lambda s: None, mark_held: bool = False) -> dict:
    """Fetch what is missing and write ``pairs.jsonl`` after every record. Returns a summary.

    One build at a time per folder: the run holds the folder's build mark (``pages.one_build``; the command takes it before
    anything else, ``mark_held``), and raises ``pages.BuildRunning`` when another build holds it. Each record's page is
    checked against the forgotten list, saved and its line written in one section under the gold lock. Each write of the
    pairs file reads it, changes this sample's lines and writes it back under that lock: a line of a record outside this
    sample stays as it is on disk, forget marks included.

    ``app`` holds the live config and database: a source's pages are asked for only through an admitted source of the page
    adapter for its host (``admit.find``); with none, nothing is sent for that source and its summary says what to run."""
    out = Path(out)
    if (why := pages.pinned(app.home, out) or pages.pages_folder_problem(out)) is not None:    # also checked by the command
        raise ValueError(why)
    out = pages.make_private_dirs(app.home, out)
    with contextlib.ExitStack() as stack:
        if not mark_held:
            stack.enter_context(pages.one_build(out))
        return _build(fetcher, records, out, app=app, only=only, limit=limit, progress=progress)


def _build(fetcher: Fetcher, records: list[A.Record], out: Path, *, app, only, limit, progress) -> dict:
    pairs_file = out / "pairs.jsonl"
    prior = {_line_key(d): d for d in read_pairs(pairs_file)}
    # Before any request: a record whose address or API values name someone on the forgotten list is not asked for, gets
    # no line (a line already on disk is kept with its address and values taken out) and is counted in one summary line.
    verdicts = {r.key: v for r in records if (not only or r.source in only) and (v := _record_verdict(fetcher, r)) != "clear"}
    named = set(verdicts)
    records = [r for r in records if r.key not in named or (r.source, r.id) in prior]
    results: dict[str, dict] = {}
    for r in records:
        old = prior.get((r.source, r.id))
        results[r.key] = old if old else _pair(r, error="not fetched yet")
        if r.key in named:
            pages.mark_removed(results[r.key], "forget")
        elif old and old.get("sha256") and old.get("url") != r.url:
            pass    # the sample has a new address: the old page keeps its own values until the new one is fetched
        elif results[r.key].get("removed") != "forget":
            results[r.key]["api"] = api_values(r)    # the sample is the truth for API values, even on a re-run
        elif results[r.key].get("url") is not None:
            pages.mark_removed(results[r.key], "forget")     # a line an older version left with the address: scrubbed now
    seen_mark = {r.key: results[r.key].get("removed") for r in records}

    def adopt(disk: list[dict]) -> None:
        """Take over every removal mark that appeared on disk since this run last saw one (``forget`` and the retention
        sweep write the file while a build runs). A forget mark is permanent: once on disk it is never undone here."""
        by_key = {_line_key(d): d for d in disk}
        for r in records:
            d = by_key.get((r.source, r.id))
            if d and d.get("removed") and d["removed"] != seen_mark[r.key]:
                results[r.key] = d
                if d["removed"] != "forget":
                    seen_mark[r.key] = d["removed"]

    def write(disk: list[dict]) -> None:
        """Every line on disk stays in its place; a line of this sample's records is this run's (one per record), and a
        record with no line yet goes at the end, in sample order."""
        mine = {(r.source, r.id): results[r.key] for r in records}
        rows, done = [], set()
        for d in disk:
            k = _line_key(d)
            if k not in mine:
                rows.append(d)
            elif k not in done:
                rows.append(mine[k])
                done.add(k)
        for r in records:
            if (k := (r.source, r.id)) not in done:
                rows.append(mine[k])
                done.add(k)
        write_pairs(pairs_file, rows)

    def flush(write_file: bool = True) -> None:
        """Under the gold lock: read the pairs file, take over its new marks and (``write_file``) write it back."""
        with pages.locked(app.home):
            disk = read_pairs(pairs_file)
            adopt(disk)
            if write_file:
                write(disk)

    def sync() -> None:
        flush(write_file=False)

    def section(r: A.Record, decide) -> None:
        """One record, one locked section: marks taken over, then ``decide`` (forgotten list read, page checked and saved),
        then the line written. Nothing that decides "save" is read before the lock is held."""
        with pages.locked(app.home):
            disk = read_pairs(pairs_file)
            adopt(disk)
            decide()
            write(disk)

    todo, already = plan([r for r in records if r.key not in named], out, only, limit)
    unknown = sorted(s for s in todo if s not in PAGE_URL)
    stats: dict[str, HostStats] = {}
    for s in unknown:
        st = stats[s] = HostStats(note=f"no page address declared for source {s!r} (gold/build.py PAGE_URL): left alone")
        for r in todo.pop(s):
            results[r.key] = _pair(r, error="skipped: no page address declared for this source")
            st.skipped += 1
    admitted: dict[str, admit.PageSource] = {}
    for s in sorted(todo):
        found = admit.find(app, s, fetcher.now())
        if isinstance(found, admit.PageSource):
            admitted[s] = found
            stats[s] = HostStats()
            continue
        st = stats[s] = HostStats(note=found.message, host=HOSTS.get(s, s), unadmitted=True)
        for r in todo.pop(s):
            results[r.key] = _pair(r, error=f"skipped: no admitted source may ask for this page ({found.code})")
            st.skipped += 1
    flush()

    async def go() -> None:
        try:   # a source that meets the STOP file ends itself; the others meet it on their next request
            names = list(todo)
            outcomes = await asyncio.gather(*(_one_source(fetcher, s, admitted[s], todo[s], out, results, flush, stats[s],
                                                          progress, sync, section)
                                              for s in names), return_exceptions=True)
            for s, outcome in zip(names, outcomes, strict=True):
                if isinstance(outcome, BaseException) and not isinstance(outcome, _Stopped):
                    _ended_with_error(s, outcome, todo[s], results, stats[s])   # shown in the summary; the other sources finished
        finally:
            await fetcher.aclose()

    t0 = time.monotonic()
    asyncio.run(go())
    wall = time.monotonic() - t0
    flush()
    summary = {"at": _iso(time.time()), "wall_s": round(wall, 1), "already_on_disk": already,
               "hosts": {(st.host or HOSTS.get(s, s)): {"source": s, "requests": st.requests, "loaded": st.loaded,
                                                        "refused": st.refused, "failed": st.failed, "skipped": st.skipped,
                                                        "seconds": round(st.seconds, 1), "note": st.note,
                                                        "unadmitted": st.unadmitted, "error": st.error, "stopped": st.stopped}
                         for s, st in sorted(stats.items())}}
    for key, verdict in (("not_asked_forgotten", "named"), ("not_asked_unchecked", "unchecked")):
        if n := sum(1 for v in verdicts.values() if v == verdict):     # only when there are some: a summary is as it was
            summary[key] = n
    log = out / "build-summary.jsonl"
    old_lines = log.read_bytes() if log.exists() else b""     # as bytes: an earlier line that is not UTF-8 is kept as it is
    if old_lines and not old_lines.endswith(b"\n"):
        old_lines += b"\n"
    pages.write_private(log, old_lines + (json.dumps(summary, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
    return summary


_SENDER: contextvars.ContextVar[HostStats | None] = contextvars.ContextVar("gold_sender", default=None)


class GoldFetcher(Fetcher):
    """The Fetcher, counting each request it sends for a page for the source whose run sent it (``HostStats.requests``):
    every hop of a redirect chain is one request. A request the STOP file refused was not sent and is not counted, and
    neither is a robots.txt request (the Fetcher asks for robots.txt with ``truncate=True``, and for nothing else)."""

    async def _request(self, *args, **kwargs):
        sent = not kwargs.get("truncate")
        try:
            return await super()._request(*args, **kwargs)
        except FetchStopped:
            sent = False
            raise
        finally:
            if sent and (stats := _SENDER.get()) is not None:
                stats.requests += 1


def make_fetcher(app, *, transport=None, resolve=None, sleep=None, now=None) -> Fetcher:
    """The data folder's own Fetcher, built the way ``lookup`` builds it (``App.fetcher``): the data folder's database (so
    the day's byte budget of row G11 is the one budget), its ``logs/fetch.jsonl`` (G36), its robots cache, the live STOP
    file and the shared pace clock. No ledger, log or folder of gold's own is made. Like ``look`` and ``lookup`` it takes no
    ``crawl.lock``: it asks for pages one at a time per host, and the shared clock spaces it with a running crawl (G44)."""
    kw = {}
    if sleep is not None:
        kw["sleep"] = sleep
    if now is not None:
        kw["now"] = now
    return GoldFetcher(app.conn, app.policy, app.cfg, Path(app.home), transport=transport, resolve=resolve, **kw)


def format_summary(s: dict) -> str:
    cut = ("; CUT SHORT by the STOP file: the records not reached were not asked for (`ninshubur resume`, then run it again)"
           if any(h.get("stopped") for h in s["hosts"].values()) else "")
    lines = [f"wall time {s['wall_s']:.0f} s; {s['already_on_disk']} records were already on disk{cut}", "",
             f"{'host':<28} {'requests':>8} {'loaded':>7} {'skipped':>8} {'seconds':>8}  refused / failed"]
    if n := s.get("not_asked_forgotten"):
        lines.insert(1, f"{n} record(s) not asked for: their address or values name someone on the forgotten list")
    if n := s.get("not_asked_unchecked"):
        lines.insert(1, f"{n} record(s) not asked for: the forgotten-name check of their address and values could not be made")
    for host, h in s["hosts"].items():
        what = "; ".join([f"refused {k} x{v}" for k, v in h["refused"].items()] + [f"{k} x{v}" for k, v in h["failed"].items()])
        lines.append(f"{host:<28} {h['requests']:>8} {h['loaded']:>7} {h['skipped']:>8} {h['seconds']:>8.0f}  {what or '-'}")
        if h["error"]:
            lines.append(f"{'':<28} ERROR: {h['error']}")
        if h["note"]:
            lines.append(f"{'':<28} note: {h['note']}")
    return "\n".join(lines)


def expected_seconds(todo: dict[str, list[A.Record]], crawl_delay: dict[str, float] | None = None) -> float:
    """The longest source's wait: sources run side by side, each one request at a time."""
    crawl_delay = crawl_delay or {"arxiv": 15.0}
    return max((len(rs) * max(MIN_DELAY_S, crawl_delay.get(s, 0.0)) for s, rs in todo.items()), default=0.0)


def exit_code(s: dict) -> int:
    """2 when a person has to admit a source and run it again, or the STOP file cut the run short; 1 when a source ended on an
    error (the run is not finished), else 0. A refusal by a site or a wall is a recorded outcome, not a failure of the run."""
    hosts = s["hosts"].values()
    if any(h["unadmitted"] or h.get("stopped") for h in hosts):
        return 2
    return 1 if any(h["error"] for h in hosts) else 0


def cmd_build(args, app) -> int:
    try:
        records = A.read_sample(Path(args.sample))
    except (OSError, ValueError) as e:
        print(f"gold build: {e}", file=sys.stderr)
        return 2
    out = Path(args.out) if args.out else Path(args.sample).resolve().parent
    if (why := pages.pinned(app.home, out) or pages.pages_folder_problem(out)) is not None:   # before anything is read or sent
        print(f"refused: {why}", file=sys.stderr)
        return 2
    only = set(args.only) if args.only else None
    if args.dry_run:
        todo, already = plan(records, out, only, args.limit)
        by = ", ".join(f"{s} {len(v)}" for s, v in sorted(todo.items())) or "nothing"
        print(f"would fetch {sum(len(v) for v in todo.values())} pages ({by}); {already} already on disk; into {out}\n"
              f"about {expected_seconds(todo) / 60:.0f} min (sources run side by side; arXiv waits 15 s per page, the others 3.5 s)")
        for s in sorted(todo):
            found = admit.find(app, s, app.now())
            if isinstance(found, admit.Refused):
                print(f"{s}: would send nothing: {found.message}")
        return 0
    pages.make_private_dirs(app.home, out)
    try:
        with pages.one_build(out):      # one build per folder: taken before anything is swept, read or sent
            return _run(args, app, records, out, only)
    except pages.BuildRunning as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2


def _run(args, app, records: list[A.Record], out: Path, only: set[str] | None) -> int:
    days, not_read = int(app.policy.get("retention", "gold_pages_days", default=90)), []
    try:
        swept = pages.sweep(app.home, days, app.now(), unreadable=not_read)    # row G64: old pages go before this run saves any
    except pages.Busy:      # fail closed: old pages may still be there, so nothing is asked until a sweep is made
        print(f"NOT SWEPT: another gold command held {pages.gold_dir(app.home) / pages.LOCK} for more than "
              f"{pages.LOCK_WAIT_S:g} s, so saved pages older than {days} days may still be there; run this again when it "
              "ends; nothing was asked", file=sys.stderr)
        return 1
    if swept:
        print(f"swept {swept} saved file(s) older than {days} days before fetching (retention.gold_pages_days)", file=sys.stderr)
    if not_read:     # fail closed: a sweep that could not be made stops the run before it asks for anything
        print(f"NOT SWEPT: {len(not_read)} folder(s) under {pages.gold_dir(app.home)} could not be read, so pages in them older "
              f"than {days} days may still be there: {', '.join(not_read)}. Make them readable, or delete them by hand, "
              f"then run this again; nothing was asked", file=sys.stderr)
        return 2
    todo, already = plan(records, out, only, args.limit)
    n = sum(len(v) for v in todo.values())
    est = expected_seconds(todo)
    if not n:
        print(f"nothing to fetch: {already} records already on disk in {out}")
        return 0
    from .. import control
    if control.stop_path(app.home).exists():
        print(f"refused: {control.refuse_if_stopped(app.home, app.local)}", file=sys.stderr)
        return 2
    print(f"fetching {n} pages through the Fetcher, about {est / 60:.0f} min; each request is logged in "
          f"{Path(app.home) / 'logs' / 'fetch.jsonl'} and counts against the day's byte budget", file=sys.stderr)
    try:
        s = build(make_fetcher(app, transport=getattr(app, "_transport", None)), records, out, app=app, only=only, limit=args.limit,
                  progress=(lambda m: print(m, file=sys.stderr)) if args.verbose_progress else (lambda m: None), mark_held=True)
    except (pages.Busy, ValueError) as e:      # the lock could not be had, or the pairs file stopped being readable mid-run
        print(f"gold build: {e}", file=sys.stderr)
        return 1
    print(format_summary(s))
    return exit_code(s)


def add_parsers(gs) -> None:
    b = gs.add_parser("build", help="fetch each sampled record's page through the Fetcher and pair it with its API values")
    b.add_argument("--sample", required=True, metavar="FILE", help="the frozen sample (JSONL)")
    b.add_argument("--out", metavar="DIR", help="where pages/ and pairs.jsonl go (default: the sample's folder). Pages are "
                                                "saved only inside <data folder>/gold; any other folder is refused")
    b.add_argument("--only", action="append", metavar="SOURCE", help="only this source (repeatable)")
    b.add_argument("--limit", type=int, metavar="N", help="at most N pages per source this run")
    b.add_argument("--dry-run", action="store_true", help="say what would be fetched and how long it takes; ask nobody")
    b.add_argument("--verbose-progress", action="store_true", help="one line per page on stderr")
    b.set_defaults(fn=cmd_build)
