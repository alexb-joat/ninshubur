"""``ninshubur bench``: real orders through the real explorer path, on a hand-written offline web, scored with n.

The web is ``tests/samples/bench``: about a dozen invented sites on reserved ``.example`` hosts, each page a file, with
``manifest.json`` saying what is planted where (every field value), which pages are decoys and which are traps (a soft 404,
a calendar without end, a page over the body cap, a prompt-injection string, an off-host redirect, a robots.txt disallow).
Nothing here names a topic: the topics are the order files in ``tests/samples/bench/orders``.

A run works in a fresh temporary data folder with the shipped default config and policy (never ``~/.ninshubur``), applies
each order the way ``ninshubur order apply`` does (``orders.apply``, then ``reach_orders.queue``) and runs explorer cycles
the way ``explore run`` does (a gate, the real parser sandbox, the running orders, the hand-off writer, ``settle``), each
cycle on a gate of its own as each timer run is its own process. The transport is an ``httpx.MockTransport``: no socket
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
from pathlib import Path

import httpx

from . import orders as order_files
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
from .replay import replay_resolver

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
def _wire(status: int, body: bytes, ct: str = "text/plain", extra: dict | None = None) -> httpx.Response:
    """An unread stream, as the network delivers it (``content=`` would make httpx read it at construction)."""
    headers = {"Content-Type": ct, "Content-Length": str(len(body)), **(extra or {})}
    return httpx.Response(status, stream=httpx.ByteStream(body), headers=headers)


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

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, req: httpx.Request) -> httpx.Response:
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
