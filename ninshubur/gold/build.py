"""The gold builder: for each record of a frozen sample, fetch its page through Ninshubur's own ``Fetcher`` and keep the HTML
beside the API values, so an extractor can be scored against them.

``ninshubur gold build --sample FILE`` writes, in ``--out`` (default: the sample's folder)::

    pages/<sha256>.html     the page as it came back; local only, never in a repository
    pairs.jsonl             one line per record: source, id, url, final_url, status, fetched_at, sha256, bytes, error, api
    build-summary.jsonl     one line per run: requests, loaded, refused (with the code) and seconds, per host

Every request goes through ``fetch.Fetcher`` with the live policy and config as they are: robots.txt (and the host's crawl
delay: 15 s on arXiv), the per-host pace shared with the daemon, the byte caps and the STOP file. Nothing here loosens a
guardrail. The page URLs come from the sample, and each is checked against the fixed shape its source's pages have
(``PAGE_URL``) before it is asked for; a source with no such shape is skipped. A refused source is recorded and skipped, never
retried by another route.

Resumable: a record whose page is already on disk (its pair line has a hash and the file exists) is not fetched again.
A record that failed or was refused is tried again on the next run.

Privacy: the pairs file holds the sample's API values for the declared fields only (``fields.py``), which carry no person
field. The page snapshots may hold personal data (TED notices carry contact persons), so they stay under ``~/.ninshubur/gold``.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from ..adapters.base import FetchPlan
from ..adapters.gold_pages import HOSTS, MIN_DELAY_S, PAGE_MAX_BYTES
from ..fetch import STOPPED, Fetcher
from . import admit
from . import audit as A
from .fields import FIELDS

PAIRS_VERSION = 1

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


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def api_values(r: A.Record) -> dict[str, str]:
    """The record's API values for the declared fields (and a declared field's ``<field>_code``), nothing else."""
    declared = {f.name for f in FIELDS.get(r.source, ())}
    keep = declared | {f"{n}_code" for n in declared}
    return {k: v for k, v in sorted(r.api.items()) if k in keep}


# ------------------------------------------------------------------------------------------------------------- pairs file

def read_pairs(path: Path) -> list[dict]:
    if not Path(path).exists():
        return []
    out = []
    for i, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError as e:
            raise ValueError(f"{path}:{i}: not JSON ({e.msg}); each line is one pair") from None
        if d.get("v") != PAIRS_VERSION:
            raise ValueError(f"{path}:{i}: pairs version {d.get('v')!r}, this reader knows {PAIRS_VERSION}")
        out.append(d)
    return out


def write_pairs(path: Path, rows: list[dict]) -> None:
    tmp = Path(path).with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def snapshot_path(out: Path, sha: str) -> Path:
    return Path(out) / "pages" / f"{sha}.html"


def _store(out: Path, body: bytes) -> str:
    sha = hashlib.sha256(body).hexdigest()
    p = snapshot_path(out, sha)
    if not p.exists():
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(body)
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
    return sha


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


def _pair(r: A.Record, **kw) -> dict:
    d = {"v": PAIRS_VERSION, "source": r.source, "id": r.id, "url": r.url, "final_url": r.url, "status": None,
         "fetched_at": None, "sha256": None, "bytes": 0, "error": None, "api": api_values(r)}
    d.update(kw)
    return d


async def _one_source(fetcher: Fetcher, source: str, ps: admit.PageSource, todo: list[A.Record], out: Path,
                      results: dict[str, dict], flush, stats: HostStats, progress) -> None:
    spec, src = ps.spec, ps.src
    stats.host = ", ".join(sorted(spec.hosts))
    t0 = time.monotonic()
    wall = net = 0
    left_alone = ""
    for i, r in enumerate(todo, 1):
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
        stats.requests += 1
        f = await fetcher.fetch(plan, src, spec, health=ps.health, review_due_at=ps.review_due_at, unconditional=True)
        row = _pair(r, status=f.status, final_url=f.final_url or r.url, fetched_at=_iso(f.fetched_at) if f.fetched_at else None,
                    bytes=len(f.body))
        err = f.error
        if err == STOPPED:
            results[r.key] = _pair(r, error="stopped")
            stats.note = "stopped: the STOP file exists, nothing more was asked"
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
        else:
            row["sha256"] = _store(out, f.body)
            stats.loaded += 1
        if not err:
            net = 0
        wall = wall + 1 if str(f.status) in WALL_STOP_CODES else 0
        if wall >= WALL_LIMIT and not left_alone:
            left_alone = f"{WALL_LIMIT} answers of {f.status} in a row"
        results[r.key] = row
        flush()
        progress(f"{source} {i}/{len(todo)} {'ok' if row['sha256'] else row['error']}")
    stats.seconds = time.monotonic() - t0
    if left_alone:
        stats.note = left_alone


class _Stopped(Exception):
    pass


def plan(records: list[A.Record], out: Path, only: set[str] | None, limit: int | None) -> tuple[dict[str, list[A.Record]], int]:
    """What a run would fetch, by source, and how many records are already on disk."""
    have = {(d["source"], d["id"]): d for d in read_pairs(Path(out) / "pairs.jsonl")}
    todo: dict[str, list[A.Record]] = {}
    done = 0
    for r in records:
        if only and r.source not in only:
            continue
        if _loaded(out, have.get((r.source, r.id))):
            done += 1
            continue
        todo.setdefault(r.source, [])
        if limit is None or len(todo[r.source]) < limit:
            todo[r.source].append(r)
    return todo, done


def build(fetcher: Fetcher, records: list[A.Record], out: Path, *, app, only: set[str] | None = None, limit: int | None = None,
          progress=lambda s: None) -> dict:
    """Fetch what is missing and write ``pairs.jsonl`` (sample order) after every record. Returns a summary.

    ``app`` holds the live config and database: a source's pages are asked for only through an admitted source of the page
    adapter for its host (``admit.find``); with none, nothing is sent for that source and its summary says what to run."""
    out = Path(out)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    pairs_file = out / "pairs.jsonl"
    prior = {(d["source"], d["id"]): d for d in read_pairs(pairs_file)}
    results: dict[str, dict] = {}
    for r in records:
        old = prior.get((r.source, r.id))
        results[r.key] = old if old else _pair(r, error="not fetched yet")
        results[r.key]["api"] = api_values(r)        # the sample is the truth for API values, even on a re-run

    def flush() -> None:
        write_pairs(pairs_file, [results[r.key] for r in records])

    todo, already = plan(records, out, only, limit)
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
            await asyncio.gather(*(_one_source(fetcher, s, admitted[s], rs, out, results, flush, stats[s], progress)
                                   for s, rs in todo.items()), return_exceptions=True)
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
                                                        "unadmitted": st.unadmitted}
                         for s, st in sorted(stats.items())}}
    with open(out / "build-summary.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(summary, ensure_ascii=False, sort_keys=True) + "\n")
    return summary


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
    return Fetcher(app.conn, app.policy, app.cfg, Path(app.home), transport=transport, resolve=resolve, **kw)


def format_summary(s: dict) -> str:
    lines = [f"wall time {s['wall_s']:.0f} s; {s['already_on_disk']} records were already on disk", "",
             f"{'host':<28} {'requests':>8} {'loaded':>7} {'skipped':>8} {'seconds':>8}  refused / failed"]
    for host, h in s["hosts"].items():
        what = "; ".join([f"refused {k} x{v}" for k, v in h["refused"].items()] + [f"{k} x{v}" for k, v in h["failed"].items()])
        lines.append(f"{host:<28} {h['requests']:>8} {h['loaded']:>7} {h['skipped']:>8} {h['seconds']:>8.0f}  {what or '-'}")
        if h["note"]:
            lines.append(f"{'':<28} note: {h['note']}")
    return "\n".join(lines)


def expected_seconds(todo: dict[str, list[A.Record]], crawl_delay: dict[str, float] | None = None) -> float:
    """The longest source's wait: sources run side by side, each one request at a time."""
    crawl_delay = crawl_delay or {"arxiv": 15.0}
    return max((len(rs) * max(MIN_DELAY_S, crawl_delay.get(s, 0.0)) for s, rs in todo.items()), default=0.0)


def cmd_build(args, app) -> int:
    try:
        records = A.read_sample(Path(args.sample))
    except (OSError, ValueError) as e:
        print(f"gold build: {e}", file=sys.stderr)
        return 2
    out = Path(args.out) if args.out else Path(args.sample).resolve().parent
    only = set(args.only) if args.only else None
    todo, already = plan(records, out, only, args.limit)
    n = sum(len(v) for v in todo.values())
    est = expected_seconds(todo)
    if args.dry_run:
        by = ", ".join(f"{s} {len(v)}" for s, v in sorted(todo.items())) or "nothing"
        print(f"would fetch {n} pages ({by}); {already} already on disk; into {out}\n"
              f"about {est / 60:.0f} min (sources run side by side; arXiv waits 15 s per page, the others 3.5 s)")
        for s in sorted(todo):
            found = admit.find(app, s, app.now())
            if isinstance(found, admit.Refused):
                print(f"{s}: would send nothing: {found.message}")
        return 0
    if not n:
        print(f"nothing to fetch: {already} records already on disk in {out}")
        return 0
    from .. import control
    if control.stop_path(app.home).exists():
        print(f"refused: {control.refuse_if_stopped(app.home, app.local)}", file=sys.stderr)
        return 2
    print(f"fetching {n} pages through the Fetcher, about {est / 60:.0f} min; each request is logged in "
          f"{Path(app.home) / 'logs' / 'fetch.jsonl'} and counts against the day's byte budget", file=sys.stderr)
    s = build(make_fetcher(app, transport=getattr(app, "_transport", None)), records, out, app=app, only=only, limit=args.limit,
              progress=(lambda m: print(m, file=sys.stderr)) if args.verbose_progress else (lambda m: None))
    print(format_summary(s))
    return 2 if any(h["unadmitted"] for h in s["hosts"].values()) else 0   # a person has to admit a source, then run it again


def add_parsers(gs) -> None:
    b = gs.add_parser("build", help="fetch each sampled record's page through the Fetcher and pair it with its API values")
    b.add_argument("--sample", required=True, metavar="FILE", help="the frozen sample (JSONL)")
    b.add_argument("--out", metavar="DIR", help="where pages/ and pairs.jsonl go (default: the sample's folder)")
    b.add_argument("--only", action="append", metavar="SOURCE", help="only this source (repeatable)")
    b.add_argument("--limit", type=int, metavar="N", help="at most N pages per source this run")
    b.add_argument("--dry-run", action="store_true", help="say what would be fetched and how long it takes; ask nobody")
    b.add_argument("--verbose-progress", action="store_true", help="one line per page on stderr")
    b.set_defaults(fn=cmd_build)
