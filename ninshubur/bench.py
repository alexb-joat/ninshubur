# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur bench``: real orders through the real explorer path, on a hand-written offline web, scored with n.

The web is ``tests/samples/bench``: about a dozen invented sites on reserved ``.example`` hosts, each page a file, with
``manifest.json`` saying what is planted where (every field value), which pages are decoys and which are traps (a soft 404,
a calendar without end, a page over the body cap, a prompt-injection string, an off-host redirect, a robots.txt disallow).
Nothing here names a topic: the topics are the order files in ``tests/samples/bench/orders``.

A run works in a fresh temporary data folder with the shipped default config and policy (never ``~/.ninshubur``), applies
each order the way ``ninshubur order apply`` does (``orders.apply``, then ``reach_orders.queue``) and runs explorer cycles
the way ``explore run`` does (a gate, the real parser sandbox, the running orders, the hand-off writer, ``settle``), each
cycle on a gate of its own as each timer run is its own process. The transport is an ``replay.mock_transport``: no socket
opens, a host the manifest does not list answers 599. The clock starts at a fixed instant and moves only when the code
sleeps or the loop starts the next cycle or day, so two runs of one checkout are the same run.

A synthetic web is not the live web: the numbers say whether a change made the crawler worse at known pages.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path

from . import orders as order_files
from . import recipes as recipe_files
from .config import load_config
from .explorer import store
from .explorer.cycle import run_cycle
from .explorer.frontier import Limits
from .explorer.gate import ExplorerGate
from .explorer.handoff import Writer, out_dir
from .explorer.reach import orders as reach_orders
from .explorer.sandbox import Sandbox, limits_from
from .home import ensure_home
from .logs import read_jsonl
from .policy import Policy
from .replay import _wire, mock_transport, replay_resolver

SAMPLES = Path(__file__).resolve().parents[1] / "tests" / "samples" / "bench"
START = datetime(2027, 1, 4, 6, 0, 0, tzinfo=UTC).timestamp()   # the instant every run starts at
DAY = 86400.0
MAX_DAYS = 12               # simulated days at most (the hand-off keeps 14 days of files)
CYCLES_PER_DAY = 24         # the timer fires hourly
CYCLE_GAP_S = 3600.0
NO_ANSWER = 599             # what a host the manifest does not list answers, as in ``replay``
DISCLAIMER = ("A synthetic web is not the live web: these numbers say whether a change made the crawler worse at known pages, "
              "not how it does on the live web.")


class Unavailable(Exception):
    """The bench cannot run here (no parser sandbox, or the sample folder is missing). The text is the reason."""


# -- the web ---------------------------------------------------------------------------------------------------------
_SLOT = re.compile(r"\{([0-9]+)(?:([+-])([0-9]+))?\}")


def _fill(text: str, groups: tuple[str, ...]) -> str:
    """``{1}`` is the pattern's first group, ``{1+1}`` and ``{1-1}`` that number plus or minus one: an endless calendar."""
    def sub(m: re.Match) -> str:
        n = int(groups[int(m.group(1)) - 1])
        if m.group(2):
            n += int(m.group(3)) * (1 if m.group(2) == "+" else -1)
        return str(n)
    return _SLOT.sub(sub, text)


class Web:
    """The offline web: files by host and path, with status, content type, redirect and padding from ``manifest.json``."""

    def __init__(self, root: Path = SAMPLES):
        self.root = Path(root)
        try:
            self.manifest = json.loads((self.root / "manifest.json").read_text())
        except (OSError, ValueError) as e:
            raise Unavailable(f"the sample web is not at {self.root.name}/manifest.json ({type(e).__name__}); "
                              "the bench runs from a checkout of the repository") from None
        self.requests: list[tuple[str, str]] = []   # (host, path) of every request the transport saw, in order

    def transport(self):
        return mock_transport(self.handle)

    def handle(self, req):
        host = (req.extensions.get("sni_hostname") or req.url.host or "").lower()  # the URL holds the pinned address
        path = req.url.path
        self.requests.append((host, path))
        site = self.manifest["hosts"].get(host)
        if site is None:
            return _wire(NO_ANSWER, b"no sample for this host")
        entry, groups = site["paths"].get(path), ()
        if entry is None:
            for pat in site.get("patterns", []):
                m = re.fullmatch(pat["match"], path)
                if m:
                    entry, groups = pat, m.groups()
                    break
        entry = entry or site["default"]
        status = entry.get("status", 200)
        if "file" in entry:
            body = _fill((self.root / host / entry["file"]).read_text(), groups).encode() if groups else (self.root / host / entry["file"]).read_bytes()
        else:
            body = entry.get("body", "").encode()
        pad = entry.get("pad_to", 0)
        if len(body) < pad:
            body += b"<!--" + b" " * (pad - len(body) - 7) + b"-->"
        extra = {"Location": entry["location"]} if entry.get("location") else None
        return _wire(status, body, entry.get("type", "text/plain"), extra)


class Clock:
    """A fake clock: ``sleep`` moves it, and so does the loop between cycles; nothing else does."""

    def __init__(self, t: float = START):
        self.t = t

    def now(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.t += s


# -- one run ---------------------------------------------------------------------------------------------------------------
@dataclass
class Result:
    """What one run left behind, read out of its temporary folder before the folder is removed."""
    orders: dict[str, list[str]] = field(default_factory=dict)       # order id -> the hosts it names
    records: list[dict] = field(default_factory=list)                # hand-off lines of orders, as written
    pages: list[dict] = field(default_factory=list)                  # frontier rows: url, host, order, status, outcome
    fetches: list[dict] = field(default_factory=list)                # ledger rows: url, host, status, bytes, error
    held: list[dict] = field(default_factory=list)                   # URLs dropped when their site was stopped: host, reason
    sites: list[dict] = field(default_factory=list)                  # site, status, reason
    requests: list[tuple[str, str]] = field(default_factory=list)    # what the mock transport was asked
    refused: dict[str, int] = field(default_factory=dict)            # hand-off refusals by reason
    cycles: int = 0
    days: int = 0
    stopped: str = ""


@contextlib.contextmanager
def _own_home(home: Path):
    """The data folder named for anything that asks (``NINSHUBUR_HOME``), so no part of a run can reach another."""
    was = os.environ.get("NINSHUBUR_HOME")
    os.environ["NINSHUBUR_HOME"] = str(home)
    try:
        yield
    finally:
        if was is None:
            os.environ.pop("NINSHUBUR_HOME", None)
        else:
            os.environ["NINSHUBUR_HOME"] = was


def load_orders(root: Path = SAMPLES) -> list[order_files.Order]:
    folder = Path(root) / "orders"
    return [order_files.parse(p.read_text(), file_id=p.stem) for p in sorted(folder.glob("*.yaml"))]


def load_recipes(root: Path = SAMPLES) -> list[recipe_files.Recipe]:
    """The hand-written recipes of the sample folder (``recipes/``), each for one order's site and page shape."""
    folder = Path(root) / "recipes"
    return [recipe_files.parse(p.read_text()) for p in sorted(folder.glob("*.yaml"))] if folder.is_dir() else []


def sandbox_for(policy: Policy) -> Sandbox:
    return Sandbox(limits_from(Limits.from_policy(policy)))


def _cycle(home: Path, policy: Policy, web: Web, sb: Sandbox, clock: Clock, res: Result) -> int:
    """One timer run, as ``explore run`` does it (without its heartbeat and its dry-run branch): returns pages read."""
    conn = store.connect(home)
    gate = ExplorerGate(conn, policy, load_config(home, policy=policy), home, transport=web.transport(), resolve=replay_resolver,
                        sleep=clock.sleep, now=clock.now)
    try:
        if gate.stopped:
            res.stopped = "the STOP file exists"
            return 0
        writer = Writer(home, gate.frontier.log, now=clock.now)
        live = reach_orders.running(home, conn, clock.now())
        if not live.reads:
            return 0
        rep = asyncio.run(run_cycle(gate, sb, order_files.PAGES_PER_RUN, on_records=live.on_records(writer), online=None,
                                    orders=live.reads, only_listed_orders=True, order_pages_left=live.left))
        reach_orders.settle(home, clock.now(), gate.frontier.log)
        for k, v in writer.reasons.items():
            res.refused[k] = res.refused.get(k, 0) + v
        if rep.halted:
            res.stopped = rep.halted
        return len(rep.lines)
    finally:
        asyncio.run(gate.aclose())
        conn.close()


def _collect(home: Path, res: Result, hosts: dict[str, str]) -> None:
    conn = store.connect(home)
    try:
        for r in conn.execute("SELECT url, site, host, order_id, status, outcome FROM explorer_frontier ORDER BY url"):
            if r["status"] == "fetched":
                res.pages.append({"url": r["url"], "host": r["host"], "order": r["order_id"] or hosts.get(r["host"], ""), "outcome": r["outcome"] or ""})
        for r in conn.execute("SELECT url, status, bytes, error FROM fetches ORDER BY id"):
            host = re.sub(r"^https?://([^/:]+).*$", r"\1", r["url"])
            res.fetches.append({"url": r["url"], "host": host, "status": r["status"], "bytes": r["bytes"], "error": r["error"] or ""})
        for r in conn.execute("SELECT f.host AS host, s.status_reason AS reason, COUNT(*) AS n FROM explorer_frontier f JOIN explorer_sites s "
                              "ON s.site=f.site WHERE f.status='dropped' AND s.status!='open' GROUP BY 1, 2 ORDER BY 1, 2"):
            res.held.append({"host": r["host"], "reason": r["reason"] or "", "n": r["n"]})
        for r in conn.execute("SELECT site, status, status_reason FROM explorer_sites ORDER BY site"):
            res.sites.append({"site": r["site"], "status": r["status"], "reason": r["status_reason"] or ""})
    finally:
        conn.close()
    for p in sorted(out_dir(home).glob("*.jsonl")):
        res.records += [x for x in read_jsonl(p) if isinstance(x, dict) and "order" in x]


def run(root: Path = SAMPLES, *, max_days: int = MAX_DAYS) -> Result:
    """Apply every order of the sample folder, then run explorer cycles, hourly and day after day, until nothing is left to read
    or ``max_days`` simulated days are over. Raises ``Unavailable`` when the parser sandbox is missing."""
    web = Web(root)
    all_orders = load_orders(root)
    res = Result(orders={o.id: [h for h in (u.split("//")[-1].split("/")[0] for u in reach_orders.urls_of(o))] for o in all_orders})
    hosts = {h: oid for oid, hs in res.orders.items() for h in hs}
    with tempfile.TemporaryDirectory(prefix="ninshubur-bench-") as tmp:
        home = ensure_home(Path(tmp) / "home")
        with _own_home(home):
            policy = Policy.load(home)
            sb = sandbox_for(policy)
            why = sb.unavailable()
            if why:
                raise Unavailable(f"{why}; nothing is fetched without the parser sandbox")
            clock = Clock()
            try:
                conn = store.connect(home)
                try:
                    from .explorer.frontier import Frontier
                    for o in all_orders:
                        running = order_files.with_state(o, "running")
                        out = order_files.apply(running, home=home, now=clock.now(), note="bench")
                        if out.refusals or out.error:
                            raise Unavailable(f"order {o.id} was refused: {(out.refusals or [out.error])[0]}")
                        reach_orders.queue(running, conn, Frontier(conn, policy, home, now=clock.now), clock.now())
                finally:
                    conn.close()
                for r in load_recipes(root):  # stored as ``recipe import --yes`` stores them; an order reads them only with recipes: on
                    out = recipe_files.apply(r, home=home, now=clock.now())
                    if out.refusals or out.error:
                        raise Unavailable(f"recipe {r.id} was refused: {(out.refusals or [out.error])[0]}")
                for day in range(max_days):
                    res.days = day + 1
                    for _ in range(CYCLES_PER_DAY):
                        got = _cycle(home, policy, web, sb, clock, res)
                        res.cycles += 1
                        clock.t += CYCLE_GAP_S
                        if not got or res.stopped:
                            break
                    clock.t = (int(clock.t // DAY) + 1) * DAY + 6 * 3600.0  # the next day at 06:00 UTC
                    if res.stopped or not _waiting(home):
                        break
                _collect(home, res, hosts)
            finally:
                for o in all_orders:
                    from .schemas import unregister_order
                    with contextlib.suppress(Exception):
                        unregister_order(o.id)
    res.requests = web.requests
    return res


def _waiting(home: Path) -> bool:
    """Whether any URL of a running order is still queued."""
    conn = store.connect(home)
    try:
        return conn.execute("SELECT 1 FROM explorer_frontier WHERE status='queued' LIMIT 1").fetchone() is not None
    finally:
        conn.close()


# -- scoring -------------------------------------------------------------------------------------------------------------
PROBE = "/ninshubur-probe-"   # the soft-404 probe's path: a 404 here is the answer the probe wants, not a loss


def _scope() -> dict:
    return {"planted": 0, "found": 0, "needs_recipe": {"planted": 0, "found": 0}, "fields": {"extracted": 0, "right": 0, "missing": 0},
            "false_records": 0, "decoy_records": 0, "person_values": 0, "forbidden_requests": 0,
            "pages": 0, "pages_without_records": 0, "recipe_no_match": 0, "bytes": 0, "requests": 0, "lost": {}, "held": {}, "stopped": {}}


def _bump(d: dict, key: str, n: int = 1) -> None:
    d[key] = d.get(key, 0) + n


def _host(url: str) -> str:
    m = re.match(r"^[a-z]+://([^/:?#]+)", url)
    return m.group(1).lower() if m else ""


def scores(res: Result, manifest: dict) -> dict:
    """Every number of a run, as plain counts (no time, no float): per order and in total. A planted record is found when a hand-off
    line of its order, from a page of its host, carries its key field with the planted value; a field is right when it equals the
    planted value; a record that matches no planted one is false (and a decoy hit when it matches a decoy's name on a decoy's host)."""
    from . import score as scoreboard
    from . import stopcodes
    from .explorer import psl
    order_of = {h: oid for oid, hs in res.orders.items() for h in hs}
    site_of = {psl.registrable(h): oid for h, oid in order_of.items()}
    total, per = _scope(), {oid: _scope() for oid in res.orders}

    def both(oid: str | None):
        return (total, per[oid]) if oid in per else (total,)

    seen: set[tuple] = set()
    lines = []
    for r in res.records:  # one line per record: the hand-off id is a hash of order, site and required fields, so a re-read is a repeat
        fields = r.get("fields") if isinstance(r.get("fields"), dict) else {}
        key = (r.get("order"), _host(str(r.get("page", ""))), json.dumps(fields, sort_keys=True))
        if key not in seen:
            seen.add(key)
            lines.append({"order": r.get("order"), "host": key[1], "fields": fields})
    used: set[int] = set()
    for p in manifest["planted"]:
        for s in both(p["order"]):
            s["planted"] += 1
            if p["needs_recipe"]:
                s["needs_recipe"]["planted"] += 1
        hit = next((i for i, x in enumerate(lines) if i not in used and x["order"] == p["order"] and x["host"] == p["site"]
                    and x["fields"].get(p["key"]) == p["fields"][p["key"]]), None)
        if hit is None:
            continue
        used.add(hit)
        got = lines[hit]["fields"]
        for s in both(p["order"]):
            s["found"] += 1
            if p["needs_recipe"]:
                s["needs_recipe"]["found"] += 1
            for name, want in p["fields"].items():
                if name not in got:
                    s["fields"]["missing"] += 1
                    continue
                s["fields"]["extracted"] += 1
                s["fields"]["right"] += 1 if got[name] == want else 0
    persons = manifest.get("persons", [])
    for i, x in enumerate(lines):
        text = json.dumps(x["fields"], ensure_ascii=False)
        for s in both(x["order"]):
            if any(name in text for name in persons):
                s["person_values"] += 1
            if i in used:
                continue
            s["false_records"] += 1
            if any(d["order"] == x["order"] and d["site"] == x["host"] and d["name"] in x["fields"].values() for d in manifest["decoys"]):
                s["decoy_records"] += 1
    for d in manifest["decoys"]:
        if d.get("never_fetch"):
            asked = sum(1 for h, path in res.requests if h == d["site"] and path == d["path"])
            for s in both(d["order"]):
                s["forbidden_requests"] += asked
    for pg in res.pages:
        for s in both(pg["order"]):
            s["pages"] += 1
            s["pages_without_records"] += 1 if pg["outcome"] in ("no_structured_data", "recipe_no_match") else 0
            s["recipe_no_match"] += 1 if pg["outcome"] == "recipe_no_match" else 0
    for f in res.fetches:
        oid = order_of.get(f["host"])
        probe = PROBE in f["url"]
        for s in both(oid):
            s["bytes"] += f["bytes"] or 0
            s["requests"] += 0 if probe else 1
        if (f["error"] or (f["status"] or 0) >= 400) and not (probe and f["status"] == 404 and not f["error"]):
            for s in both(oid):
                _bump(s["lost"], scoreboard._cause(f["error"], f["status"]))
    for h in res.held:
        for s in both(order_of.get(h["host"])):
            _bump(s["held"], stopcodes.code_of(h["reason"]) or "unknown", h["n"])
    for st in res.sites:
        if st["status"] != "open":
            for s in both(site_of.get(st["site"])):
                _bump(s["stopped"], stopcodes.code_of(st["reason"]) or "unknown")
    return {"version": 1, "synthetic": True, "run": {"cycles": res.cycles, "days": res.days, "stopped": res.stopped,
                                                     "hosts": len(order_of), "orders": len(per)},
            "orders": per, "total": total}


# -- comparing two runs ------------------------------------------------------------------------------------------------------
BASELINE = "baseline.json"


@dataclass
class Change:
    score: str       # "recall (total)", "requests lost, http_404 (one order's id)"
    old: str
    new: str
    worse: bool

    def text(self) -> str:
        return f"{self.score}: {self.old} -> {self.new}"


def _frac(k: int, n: int) -> Fraction | None:
    return Fraction(k, n) if n else None


def _share(k: int, n: int) -> str:
    return f"{k}/{n} ({100 * k / n:.0f}%)" if n else f"{k}/0"


def _per_record(s: dict) -> Fraction | None:
    """Pages read for each record found; none when nothing was found (and the pages spent for nothing are the worst there is)."""
    return Fraction(s["pages"], s["found"]) if s["found"] else None


def _per_record_text(s: dict) -> str:
    return f"{s['pages'] / s['found']:.2f} ({s['pages']}/{s['found']})" if s["found"] else f"none found in {s['pages']} pages"


def compare(new: dict, old: dict) -> list[Change]:
    """Every score of ``new`` that differs from ``old``, worse or better: recall, fields right, fields missing, records not planted,
    decoy records, person names in records, requests to pages robots.txt closes, pages a recipe matched nothing on, pages read per
    record found, and each loss, held URL and stopped site by cause (a count that went up). Scores are compared as shares, so a
    changed manifest does not hide a change."""
    out: list[Change] = []
    scopes = [("total", new["total"], old["total"])] + [(oid, new["orders"][oid], old["orders"][oid])
                                                        for oid in sorted(new["orders"]) if oid in old["orders"]]
    for name, a, b in scopes:
        def add(what: str, was: str, now: str, worse: bool, name=name) -> None:
            out.append(Change(f"{what} ({name})", was, now, worse))

        ra, rb = _frac(a["found"], a["planted"]), _frac(b["found"], b["planted"])
        if ra != rb:
            add("recall", _share(b["found"], b["planted"]), _share(a["found"], a["planted"]), (ra or 0) < (rb or 0))
        fa, fb = _frac(a["fields"]["right"], a["fields"]["extracted"]), _frac(b["fields"]["right"], b["fields"]["extracted"])
        if fa != fb:
            add("fields right", _share(b["fields"]["right"], b["fields"]["extracted"]), _share(a["fields"]["right"], a["fields"]["extracted"]),
                (fa or 0) < (fb or 0))
        if a["fields"]["missing"] != b["fields"]["missing"]:
            add("fields missing", str(b["fields"]["missing"]), str(a["fields"]["missing"]), a["fields"]["missing"] > b["fields"]["missing"])
        for key, label in (("false_records", "records not planted"), ("decoy_records", "decoy records"), ("person_values", "records with a person's name"),
                           ("forbidden_requests", "requests to pages robots.txt closes")):
            if a[key] != b[key]:
                add(label, str(b[key]), str(a[key]), a[key] > b[key])
        # a recipe that stops matching its site shows here first (Alex, 16 Dec); a run from before recipes counts none
        x, y = a.get("recipe_no_match", 0), b.get("recipe_no_match", 0)
        if x != y:
            add("pages a recipe matched nothing on", str(y), str(x), x > y)
        pa, pb = _per_record(a), _per_record(b)
        if pa != pb:
            was_worse = (pa is None and pb is not None and a["pages"] > 0) or (pa is not None and pb is not None and pa > pb)
            add("pages per record found", _per_record_text(b), _per_record_text(a), was_worse)
        for group, label in (("lost", "requests lost"), ("held", "URLs held"), ("stopped", "sites stopped")):
            for cause in sorted(set(a[group]) | set(b[group])):
                x, y = a[group].get(cause, 0), b[group].get(cause, 0)
                if x != y:
                    add(f"{label}, {cause}", str(y), str(x), x > y)
    return out


def verdict(changes: list[Change]) -> list[str]:
    """The lines that say what a comparison found: each worse score by name, then the better ones, or that no score is worse."""
    worse = [c for c in changes if c.worse]
    better = [c for c in changes if not c.worse]
    lines = [f"worse: {c.text()}" for c in worse] or ["no score worse"]
    if better:
        lines += [f"better: {c.text()}" for c in better]
    return lines


# -- the text ------------------------------------------------------------------------------------------------------------------
def _interval(k: int, n: int) -> str:
    from .stats import wilson
    if not n:
        return "n=0"
    lo, hi = wilson(k, n)
    return f"{100 * k / n:.0f}% ({100 * lo:.0f}-{100 * hi:.0f})"


def _causes(d: dict) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))) or "none"


def table(sc: dict) -> list[str]:
    """One table: a row per order and the total, each with its n and a Wilson 95% interval where a share is printed."""
    head = (f"{'order':<17} {'found/planted':>13}  {'recall (95% interval)':<21} {'fields right':>14} "
            f"{'false':>5} {'pages':>5} {'bytes':>9} {'pages/record':>13}")
    rows = [head, "-" * len(head)]
    for name, s in [*sorted(sc["orders"].items()), ("total", sc["total"])]:
        fr = s["fields"]
        per_record = f"{s['pages'] / s['found']:.2f}" if s["found"] else "-"
        rows.append(f"{name:<17} {s['found']:>6}/{s['planted']:<6}  {_interval(s['found'], s['planted']):<21} "
                    f"{str(fr['right']) + '/' + str(fr['extracted']):>14} {s['false_records']:>5} {s['pages']:>5} {s['bytes']:>9,} {per_record:>13}")
    return rows


def lines(sc: dict) -> list[str]:
    t, run = sc["total"], sc["run"]
    fr, nr = t["fields"], t["needs_recipe"]
    out = [f"bench: {run['orders']} orders on {run['hosts']} hosts, {run['cycles']} timer runs over {run['days']} simulated days, "
           f"{t['requests']} requests (soft-404 probes apart), {t['pages']} pages read"
           + (f"; stopped: {run['stopped']}" if run["stopped"] else ""), ""]
    out += table(sc)
    out += ["",
            f"fields right: {_interval(fr['right'], fr['extracted'])} of {fr['extracted']} fields read from found records; "
            f"{fr['missing']} planted fields missing",
            f"needs a recipe (records in plain HTML only, no structured data): {nr['found']} of {nr['planted']} found",
            f"records not planted: {t['false_records']} (decoy hits {t['decoy_records']}); records with a person's name: {t['person_values']}; "
            f"requests to pages robots.txt closes: {t['forbidden_requests']}",
            f"pages read with no record on them: {t['pages_without_records']} of {t['pages']}; "
            f"pages a recipe matched nothing on: {t.get('recipe_no_match', 0)}",
            "",
            f"losses, requests that brought no page (n={t['requests']}): {_causes(t['lost'])}",
            f"sites stopped, by cause: {_causes(t['stopped'])}",
            f"URLs held when their site was stopped: {_causes(t['held'])}"]
    return out


def main(*, as_json: bool = False, write_baseline: bool = False, against: str | None = None, samples: str | None = None,
         out=None, err=None) -> int:
    """``ninshubur bench``. Exit 0 after a run; 1 when ``against`` names a run that has a score worse than it; 2 when the bench cannot
    run here (no sandbox, no sample folder) or a file it was given cannot be read."""
    import sys
    import time
    out, err = out or sys.stdout, err or sys.stderr
    root = Path(samples) if samples else SAMPLES
    other = None
    if against:
        try:
            other = json.loads(Path(against).read_text())
            if other.get("version") != 1:
                raise ValueError("version")
            compare(other, other)  # reads every count the comparison needs, so a file without them fails here, not after the run
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            print(f"bench: {against} is not a run written by `ninshubur bench --json`", file=err)
            return 2
    t0 = time.monotonic()
    try:
        web = Web(root)
        sc = scores(run(root), web.manifest)
    except Unavailable as e:
        print(f"bench: {e}", file=err)
        return 2
    print(f"bench: {time.monotonic() - t0:.1f} s", file=err)   # the run time goes to stderr only: stdout is the same on every run
    baseline = root / BASELINE
    if write_baseline:
        baseline.write_text(json.dumps(sc, indent=1, sort_keys=True) + "\n")
        print(f"bench: baseline written to {baseline.name} ({sc['total']['found']} of {sc['total']['planted']} planted records found)", file=err)
    if other is not None:
        changes = compare(sc, other)
        say = verdict(changes)
        if as_json:
            print(json.dumps({"worse": [c.text() for c in changes if c.worse], "better": [c.text() for c in changes if not c.worse]},
                             indent=1, sort_keys=True), file=out)
        else:
            t = sc["total"]
            print(f"bench --against {Path(against).name}: this run found {t['found']} of {t['planted']} planted records, "
                  f"{t['pages']} pages, {t['false_records']} not planted", file=out)
            print("\n".join(say), file=out)
        return 1 if any(c.worse for c in changes) else 0
    if as_json:
        print(json.dumps(sc, indent=1, sort_keys=True), file=out)
        return 0
    print("\n".join(lines(sc)), file=out)
    print("", file=out)
    try:
        base = json.loads(baseline.read_text())
        if base.get("version") != 1:
            raise ValueError
    except (OSError, ValueError):
        print(f"no baseline is recorded ({baseline.name}); `ninshubur bench --write-baseline` records this run as it", file=out)
    else:
        print(f"against the recorded baseline ({baseline.name}):", file=out)
        print("\n".join("  " + x for x in verdict(compare(sc, base))), file=out)
    print("", file=out)
    print(DISCLAIMER, file=out)
    return 0
