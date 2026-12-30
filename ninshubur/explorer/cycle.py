# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One explorer cycle: probe, fetch, parse in the sandbox, follow links, move sites on the trial ladder.

For each URL the frontier releases (at most one per site, within the site's day cap for its rung):

1. a site never probed gets the random-path soft-404 probe first (one request); no answer uses up the site's page
   for today, and ``probe_tries`` tries without an answer stop it, so a dead site never holds up the queue;
2. the gate fetches the page (STOP file, DNS pin, deadline, caps, robots: all in the gate and the shared fetcher);
3. the body goes to the bwrap parser and its answer is re-checked and taint-scanned (``sandbox.py``); the body stays
   in memory and is never written anywhere;
4. the frontier records the page (near-duplicates, parked, no yield), the ladder moves the site (``ladder.py``);
5. links from an untainted page are offered to the frontier, ``links_per_page`` at most (``Frontier.choose_links``) and ``max_hops`` from a
   candidate (``yield_hops`` more on the site of a page that brought a new record): text from a page can only *propose* a URL, the frontier decides;
6. records (events, jobs) from sites in trial or admitted go to ``on_records`` (the one-way handoff), each once: a page that
   repeats one already handed off adds nothing. The read itself notes that the page owes its records (``Frontier.record``), and only
   the finished hand-off takes that away, so after a kill or a full disk a later run reads the page again. A URL queued for an
   order the caller named (``run_cycle(orders=...)``) is asked of the parser with the order's ``how`` block instead, and its
   mapped records go in place of events and jobs (``OrderRead``); a page with none is ``no_structured_data``;
7. a page that gave such records is read again after the order's ``much.look_again``, once the new pages of the run are taken,
   as a page of the order's and the site's day like any other (``order_batch``). It asks with the validators of the last read,
   and a 304 renews only the date of the read. A read that brings no record changes nothing that was handed off before, and
   ``MAX_MISSES`` such reads in a row end it.

The cycle halts at once when the STOP file appears, the sandbox can't run (fail closed: an unparsed page is never
used), the 24-hour byte budget is used up, or a request gets no answer while this machine is offline. Those are the
explorer's own stops, not the page's: the URL stays queued and nothing is counted against its site.

An exception the cycle doesn't expect, from any step of one URL, ends that URL only: it leaves the queue marked
``cycle_error:<Type>``, the log gets its type and step (never its message, which can quote the page), and the rest of
the batch goes on. Three in one cycle halt it, since that is a bug that would break every URL; the next timer run tries
again, and three halted cycles in a row write the STOP file, which waits for Alex (``stopcodes``, row ``cycle_errors``).

A request that got no answer for a reason of this machine's or the network's (a lookup that failed, a robots.txt that did not
answer, a timeout) leaves its URL queued and costs the site one of its three tries; three in a row stop the site, and
``stopcodes.resume_sites`` reopens it after a wait that grows (1, 3, 7 days, three times at most). If the clock moved by more than
``JUMP_S`` while one URL had no answer (a suspend), the cycle ends and nothing is counted. How each halt ended is told to
``stopcodes`` (``_settle``): the environment ones count toward a cap of runs in a row and then write the STOP file.
"""
from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import sqlite3
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from urllib.parse import urlsplit

from .. import __version__, stopcodes
from ..fetch import Fetched, retry_after_s
from . import looks, store, traps, yields
from .extract import MAX_RECORDS, sent_how
from .frontier import SSRF_CODES
from .gate import THROTTLED, ExplorerGate
from .handoff import NotWritten, record_id
from .ladder import Ladder
from .sandbox import Page, Sandbox, SandboxError, read_page


@dataclass
class Line:
    url: str
    code: str
    status: int | None = None
    bytes: int = 0
    stage: str = ""
    moved: str = ""          # "trial -> admitted" and the like
    links_offered: int = 0
    links_queued: int = 0
    ssrf_links: int = 0
    hidden_links: int = 0
    records: int = 0
    stopped: str | None = None
    taint_codes: tuple[str, ...] = ()   # the detectors the page tripped, those of its worst severity first
    error_step: str = ""                # the step an unexpected exception came from (code is cycle_error:<Type>)
    left_out: int = 0                   # records the page lists past ``MAX_RECORDS``: not read
    lapsed: dict[str, int] = field(default_factory=dict)  # records not handed off, by why: closed, over, cancelled
    said: str = ""                      # what a person reads in place of ``code``, when the code's words are not enough


DETECTED = {"active_html": "active HTML", "hidden_unicode": "hidden characters", "prompt_injection": "instructions aimed at an AI",
            "shell_fragment": "shell commands", "private_key": "a private key", "api_key_like": "what looks like an API key"}
NO_STRUCTURED = "no_structured_data"  # the page was read fine and held none of what the order maps: no records, and this cause
TAINT_LOST = "taint_high"  # a frontier row's word for a page a high finding kept out, with the count and the codes after it
HOW_TOO_LARGE = "how_too_large"       # the order's ``how`` block does not fit the request line: its URLs are read as plain pages
RECIPE_NO_MATCH = "recipe_no_match"   # the page was read with the order's recipe (no structured data) and the recipe gave no record


@dataclass(frozen=True)
class OrderRead:
    """What the cycle needs of a running order to read its pages: the ``how`` block the sandbox is asked with, and the names of
    the fields the order declares as links (type ``url``), whose values must pass the URL policy, and the fields a record must
    have (sent with a recipe as its ``need``). ``of`` takes them from a loaded order (anything with ``how``, ``fields`` and
    ``required``), so the cycle imports nothing from ``orders.py``."""
    how: dict
    links: frozenset[str] = frozenset()
    required: tuple[str, ...] = ()
    again: float = 0.0   # seconds between two reads of a page that gave records (``much.look_again``); 0: never read again
    per_day: int = 0     # the order's ``much.pages_per_day``
    pauses: tuple[tuple[float, float], ...] = ()   # when the order was paused and resumed (``orders.pauses``)
    stored: Callable[[list[dict]], int] | None = None  # how many of one page's records the order would store (``reach/orders.py``)

    @property
    def mark(self) -> str | None:
        """What a page's records are read with: another mark, and an unchanged page has to come back in full. None with recipes
        on, as a recipe can change between two reads."""
        if self.how.get("recipes") == "on":
            return None
        said = json.dumps([__version__, self.how, sorted(self.links), self.required], sort_keys=True, default=str)
        return hashlib.sha256(said.encode()).hexdigest()[:16]

    @classmethod
    def of(cls, order) -> OrderRead:
        much = getattr(order, "much", None) or {}
        look = much.get("look_again")   # "12h" or "7d", as orders.py checks it
        return cls(sent_how(order.how, order.fields), frozenset(n for n, spec in order.fields.items() if spec.get("type") == "url"),
                   tuple(getattr(order, "required", ()) or ()), int(look[:-1]) * {"h": 3600, "d": 86400}[look[-1]] if look else 0,
                   much.get("pages_per_day", 0))


@dataclass
class _Recipe:
    """The recipe the page was asked with: its id and version for the trace, and whether it went with the request."""
    id: str
    version: int
    sent: bool = True


def _address(url: str) -> str:
    """``url`` without what two spellings of one page differ in: ``www.``, a closing slash, session and tracking parameters."""
    return traps.canonical(url).replace("://www.", "://", 1).rstrip("/")


def _recipe_for(home, spec: OrderRead | None, row: dict, final: str) -> tuple[dict | None, _Recipe | None]:
    """The order's ``how`` block with the current recipe for this page's site and shape added, when the order's switch is on and
    person fields are off; else ``(None, None)`` and the page is read exactly as without recipes. A recipe file that does not
    load is no recipe (``recipes.current``)."""
    if spec is None or home is None or spec.how.get("recipes") != "on" or spec.how.get("person_fields") != "off":
        return None, None

    from .. import recipes  # here, not at the top: only an order with recipes on reads the store
    from . import psl
    site = row.get("site") or ""
    if psl.registrable((urlsplit(final).hostname or "").lower()) != site:
        return None, None
    r = recipes.current(home, row.get("order_id") or "", site, traps.shape(final))
    if r is None:
        return None, None
    return {**spec.how, "recipe": r.wire(need=spec.required)}, _Recipe(r.id, r.version)


def _order_read(orders: Mapping[str, OrderRead | dict] | None, row: dict) -> OrderRead | None:
    """The order a queued URL is read for, when the caller gave one for its id (a bare ``how`` block is an order with no link
    fields); None for every other URL, which is read as it always was."""
    spec = (orders or {}).get(row.get("order_id") or "")
    return OrderRead(spec) if isinstance(spec, dict) else spec


def _parse(sandbox: Sandbox, out, url: str, spec: OrderRead | None, recipe: tuple[dict | None, _Recipe | None] = (None, None)
           ) -> tuple[Page, bool]:
    """The page, read once; with an order, asked for its mapped records too. The flag says the order's ``how`` block was too
    large for the request, so the page was read without it: its links and events are as good as ever. With a recipe, ``how``
    carries it; if that no longer fits the request line, the page is asked again without it (``sent`` turns False)."""
    final = out.final_url or url
    if spec is None:
        return read_page(sandbox.parse(out.body, final, out.content_type)), False
    with_recipe, r = recipe
    if with_recipe is not None and r is not None:
        try:
            return read_page(sandbox.parse(out.body, final, out.content_type, how=with_recipe), spec.links, spec.stored), False
        except SandboxError as e:
            if e.code != HOW_TOO_LARGE:
                raise
        r.sent = False
    try:
        return read_page(sandbox.parse(out.body, final, out.content_type, how=spec.how), spec.links, spec.stored), False
    except SandboxError as e:
        if e.code != HOW_TOO_LARGE:
            raise
    return read_page(sandbox.parse(out.body, final, out.content_type)), True


def _order_fields(page: Page) -> list[dict]:
    """The page's mapped records as the fields to hand off: a value that is empty (a refused link) is left out, and a record with
    nothing left is not a record."""
    return [f for f in ({k: v for k, v in m.items() if v} for m in page.mapped) if f]


@dataclass
class CycleReport:
    lines: list[Line] = field(default_factory=list)
    probes: int = 0
    records: list[dict] = field(default_factory=list)
    halted: str | None = None
    stopped_for_alex: str | None = None   # set when this halt was the one that wrote the STOP file (stopcodes.note_halt)

    @property
    def errors(self) -> int:
        """URLs whose work raised an exception the cycle doesn't expect (a bug of ours, logged as cycle_error)."""
        return sum(1 for x in self.lines if x.error_step)

    @property
    def requests(self) -> int:
        return self.probes + sum(1 for x in self.lines if x.code not in ("probe_no_answer", "soft_404"))


NO_SANDBOX = "the parser sandbox can't run; see `ninshubur explore check`"
OFFLINE = ("this machine is offline (no fixed host of an enabled source resolves with a route); nothing was counted "
           "against any site and the queue waits")
# Three, not one: a single odd page is that page; three in one cycle is a bug that would break every URL of the
# batch, and each would leave the queue marked as failed for nothing.
MAX_URL_ERRORS = 3
TOO_MANY_ERRORS = (f"{MAX_URL_ERRORS} pages failed with an unexpected error, a bug in the explorer rather than the sites; "
                   "the rest of the queue waits (event cycle_error in explorer/logs)")
NO_BUDGET = "the byte budget for 24 hours is used up (explorer: daily_bytes in policy.yaml); the queue waits"
# One URL's work (the probe, robots.txt, the page, redirect hops) is bounded by the fetcher's deadline of 20 s a request. A clock that
# moved by more than this while one URL had no answer was a suspend or a time sync: the failure says nothing about the site.
JUMP_S = 600.0
CLOCK_JUMP = ("the clock moved by more than 10 minutes while one URL was being asked for (a suspend, or a time sync); nothing was "
              "counted against its site and the queue waits")
# The stop table's code for each halt (stopcodes.py); a halt with no entry here (the STOP file) is Alex's own.
HALT_CODES = {NO_SANDBOX: "sandbox_unavailable", OFFLINE: "offline", NO_BUDGET: "byte_budget", CLOCK_JUMP: "clock_jump",
              TOO_MANY_ERRORS: "cycle_errors"}


def _candidate_status(stage: str, stopped: str | None, by_frontier: bool) -> str:
    """What a candidate's row says after its page. A site the frontier stopped (soft-404, no answer to the probe,
    parked, near-duplicates, no yield) was not worth reading: ``rejected``. One stopped for what it sent or tried
    (taint, an integrity or parser failure, a denied address) is ``quarantined``."""
    if stopped:
        return "rejected" if by_frontier else "quarantined"
    return stage


def _offline(fr) -> str:
    fr.log.write({"event": "offline", "detail": "no fixed host of an enabled source is reachable; the cycle ended, "
                                                "nothing was counted against any site"})
    return OFFLINE


def _jumped(fr, at: _At) -> bool:
    return abs((fr.now() if at.answered is None else at.answered) - at.t0) > JUMP_S


def _clock_jump(fr) -> str:
    fr.log.write({"event": "clock_jump", "detail": "the clock moved during one URL's request; the cycle ended, nothing was counted "
                                                   "against its site"})
    return CLOCK_JUMP


def _mark(fr, row: dict, status: str, reason: str) -> None:
    if row.get("candidate_id"):
        store.set_status(fr.conn, row["candidate_id"], status, reason, fr.now())


async def run_cycle(gate: ExplorerGate, sandbox: Sandbox, limit: int, *,
                    on_records: Callable[[list[dict]], bool | NotWritten | None] | None = None,
                    online: Callable[[], bool] | None = None,
                    orders: Mapping[str, OrderRead | dict] | None = None,
                    only_listed_orders: bool = False,
                    order_pages_left: Mapping[str, int] | None = None,
                    sites_at_once: int = 1) -> CycleReport:
    """``online`` says whether this machine has a network. It is asked only when a request got no answer at all,
    before that is held against the site: a laptop's timer fires the moment it wakes, before Wi-Fi is back, and
    every probe of such a run would otherwise cost its site one of three tries.

    ``on_records`` may answer ``NotWritten`` when it could not write them all for now: the page is read again. False says that they
    were refused: those records are handed off again when a later page shows them.

    ``orders`` maps an order's id to what reading its pages takes (an ``OrderRead``, or just its ``how`` block). A queued URL
    that carries one of those ids is read with the order's ``how`` block, and what it hands off is the page's mapped records
    (``{"order", "fields", "site", "page", "stage", "taint"}``) in place of the event and job records; a page read fine that
    held none of them is the cause ``no_structured_data``. With no mapping (the default) every URL is read as it always was.

    ``only_listed_orders`` is for a caller that passes the running orders: a queued URL of any order that is not in ``orders``
    (paused, finished, a draft, or an order whose file is gone) is skipped, and stays queued. ``order_pages_left`` is how many more
    pages each order may read today (its ``pages_per_day`` less what it read); an order with none left is skipped the same way, and
    one with some is stopped after that many in this cycle. Neither changes how a URL of no order is read.

    ``sites_at_once`` sites are asked at the same time (``_Ahead``), each at its own pace, and what they answer is worked through in
    order as with one. When the cycle halts, up to that many answers less one are not read
    (``_keep_dropped``): their pages count for the day, and a URL answered 429 or 5xx waits for a later day.

    Each URL's work runs under a guard: an exception the cycle doesn't expect, at any step, ends that URL only
    (``_cycle_error``), and ``MAX_URL_ERRORS`` of them end the cycle. ``KeyboardInterrupt`` and ``SystemExit`` are
    no ``Exception`` and pass through, as do the explorer's own halts, which are answers rather than exceptions."""
    fr = gate.frontier
    ladder = Ladder(fr)
    rep = CycleReport()
    if not gate.stopped:
        stopcodes.resume_sites(fr)  # the sites whose stop was the network's and whose wait is over (stopcodes.py)
    left = dict(order_pages_left or {})
    ahead = _Ahead(gate, ladder, order_batch(fr, limit, orders if only_listed_orders else None, left), sites_at_once)
    dropped: list[tuple[dict, _Answer | None]] = []
    while turn := await ahead.turn():
        row, answer = turn
        if gate.stopped:
            rep.halted = f"the STOP file exists ({gate.stop_path})"
            dropped.append(turn)
            break
        at = answer.at if answer else _At(t0=fr.now())
        try:
            if answer and answer.error:
                raise answer.error
            rep.halted = await _visit(gate, sandbox, ladder, row, rep, at, on_records, online, orders, answer)
        except Exception as e:  # noqa: BLE001 — the guard's whole point: one page's bug must not end the cycle
            _cycle_error(fr, rep, row, at, e)
            if rep.errors >= MAX_URL_ERRORS:
                rep.halted = TOO_MANY_ERRORS
        if rep.halted:
            break
    for row, answer in (*dropped, *ahead.ready):
        if answer:
            _keep_dropped(fr, ladder, row, answer)
    _settle(gate, rep)
    return rep


def order_batch(fr, limit: int, orders: Mapping | None, left: dict[str, int]):
    """The URLs a cycle reads, in order: first the queued ones, ``fr.next_batch`` without the URLs of an order not in ``orders`` (when ``orders`` is
    given: paused, finished, a draft, or gone) or with no pages left today in ``left``, and without a URL whose order used its last
    page on an earlier URL of this batch. ``left`` is counted down as URLs are given out. After them, with what room is left under
    ``limit``, the pages of ``orders`` that are due for another read (``Frontier.due_again``), one per site in all. With two or
    more orders that have pages to read, they take turns for the places (``_in_turns``). With the queued ones come the pages that owe
    their records, and those that gave them while their order was paused (``Frontier.handed_in_pause``).
    ``explore run --dry-run`` plans with it too, so what it lists is what the run would read."""
    skip = {i for i, k in left.items() if k <= 0}
    if orders is not None:
        skip |= fr.queued_orders() - set(orders)
    waits = {i: o.again for i, o in (orders or {}).items() if i not in skip and isinstance(o, OrderRead) and o.again}
    # A quarter of an order's pages a day go to pages unread for twice its time, so new pages cannot starve them: where the
    # order's pages left are a multiple of four, such a page goes before the next new one. No clock and no state. Three pages a day
    # never leave a multiple of four to read, so there it is the second of the three.
    share = {i: 2 for i, o in (orders or {}).items() if isinstance(o, OrderRead) and o.per_day == 3}
    late ={oid: fr.due_again({oid: 2 * wait}, limit) for oid, wait in waits.items()}
    paused = {i: urls for i, o in (orders or {}).items() if i not in skip and isinstance(o, OrderRead)
              and (urls := fr.handed_in_pause(i, o.pauses) if o.pauses else ())}
    also = {"also": [u for urls in paused.values() for u in urls]} if paused else {}
    if len((fr.queued_orders() - skip) | set(waits) | set(paused)) > 1:
        every = fr.next_batch(_EVERY, skip_orders=skip, per_order=True, **also)
        first = dict.fromkeys(r["order_id"] for r in every if r["order_id"] is not None)  # by their best URL
        first.update(dict.fromkeys(i for i, w in waits.items() if fr.due_again({i: w}, 1)))
        if len(first) > 1:
            yield from _in_turns(fr, limit, orders, left, list(first), every, waits, late, share)
            return
    sites: set[str] = set()
    room = limit
    for row in fr.next_batch(limit, skip_orders=skip, **also):
        own = row.get("order_id")
        while room > 0 and late.get(own) and left.get(own, 0) > 0 and left[own] % 4 == share.get(own, 0):
            old = late[own].pop(0)
            if old["site"] not in sites:
                sites.add(old["site"])
                room -= 1
                left[own] -= 1
                yield old
        if room <= 0:
            break
        if row["site"] in sites:
            continue
        oid = row.get("order_id")
        if oid in left:
            if left[oid] <= 0:  # its pages for today were used up by an earlier URL of this batch
                continue
            left[oid] -= 1
        sites.add(row["site"])
        room -= 1
        yield row
    if not waits or room <= 0:  # also the forecast's planner, which knows new pages only
        return
    for row in fr.due_again(waits, room, skip_sites=sites):
        oid = row["order_id"]
        if oid in left:
            if left[oid] <= 0:
                continue
            left[oid] -= 1
        yield row


_EVERY = 1 << 40  # no limit: every queued URL that stands first for its site and order


def _in_turns(fr, limit: int, orders: Mapping | None, left: dict[str, int], ids: list[str], every: list[dict],
              waits: dict, late: dict, share: dict):
    """``order_batch`` for two or more orders. A URL of no order keeps its place in the ranking; a place that ranks as an order's
    goes to the order whose turn it is, and past one that can use none (no pages left today, or only sites this batch has).
    The order that had the fewest pages today starts, so a site that two orders wait for changes hands from run to run."""
    def used(oid: str) -> int:
        o = (orders or {}).get(oid)
        return o.per_day - left[oid] if oid in left and isinstance(o, OrderRead) and o.per_day else 0

    ring = deque(sorted(ids, key=used))  # a stable sort: equals stay in the order of their best URL
    queues: dict[str, deque] = {i: deque() for i in ids}
    for row in every:
        if row["order_id"] is not None:
            queues[row["order_id"]].append(row)
    sites: set[str] = set()

    def free(pages) -> dict | None:
        while pages:
            row = pages.popleft()
            if row["site"] not in sites:
                return row
        return None

    def turn(pick) -> dict | None:
        for _ in range(len(ring)):
            oid = ring[0]
            ring.rotate(-1)
            if left.get(oid, 1) > 0 and (row := pick(oid)) is not None:
                if oid in left:
                    left[oid] -= 1
                return row
        return None

    late = {i: deque(pages) for i, pages in late.items()}

    def new_page(oid: str) -> dict | None:
        # the quarter for re-reads, as in ``order_batch``: it goes before the order's next new page
        if queues[oid] and late.get(oid) and oid in left and left[oid] % 4 == share.get(oid, 0) and (old := free(late[oid])):
            return old
        return free(queues[oid])

    room = limit
    for row in every:
        if room <= 0:
            return
        if row["order_id"] is not None:
            row = turn(new_page)
        elif row["site"] in sites:
            row = None
        if row is not None:
            sites.add(row["site"])
            room -= 1
            yield row
    while room > 0 and (row := turn(new_page)) is not None:  # a re-read took a place that ranked as a new page's
        sites.add(row["site"])
        room -= 1
        yield row
    due: dict[str, deque] = {}

    def due_page(oid: str) -> dict | None:
        if oid not in due:
            due[oid] = deque(fr.due_again({oid: waits[oid]}, _EVERY, skip_sites=sites) if oid in waits else ())
        return free(due[oid])

    while room > 0 and (row := turn(due_page)) is not None:
        sites.add(row["site"])
        room -= 1
        yield row


def _settle(gate: ExplorerGate, rep: CycleReport) -> None:
    """Tell the stop table how this cycle ended: a halt on an environment code counts toward its cap of runs in a row (the STOP
    file at the cap), a halt on a safety code stops at once, a cycle that got through starts the counts again."""
    code = HALT_CODES.get(rep.halted or "")
    # cycle_errors starts again only after a cycle that read a page with no error of ours (Alex, 2 Dec): an offline,
    # byte-budget or empty-queue cycle says nothing about whether the bug is gone, so it keeps the count
    read_a_page = any(x.status is not None and not x.error_step for x in rep.lines)
    ok = [c for c in ("sandbox_unavailable", "clock_jump") if c != code]
    if read_a_page and code != "cycle_errors":
        ok.append("cycle_errors")
    stopcodes.note_ok(gate.app_home, *ok)
    if code:
        rep.stopped_for_alex = stopcodes.note_halt(gate.app_home, code, gate.frontier.now())


@dataclass
class _At:
    """The step a URL's work has reached, so a guarded exception can say where it came from, and what its fetch
    brought, so the report line doesn't say 0 bytes for a page that was fetched."""
    step: str = "probe"
    status: int | None = None
    bytes: int = 0
    t0: float = 0.0   # the frontier's clock when this URL's work began
    answered: float | None = None  # and when its site had answered, for a URL asked before its turn (``_Ahead``)


@dataclass
class _Answer:
    """What a URL's site answered before the URL's turn came. Nothing is recorded, queued or parsed for it until then."""
    at: _At
    probe: Fetched | None = None
    page: Fetched | None = None
    error: Exception | None = None  # a bug of ours on the way, raised when the turn comes


def _to_probe(ladder: Ladder, site: str) -> bool:
    s = ladder.site(site)
    return s.get("stage") == "candidate" and s.get("soft404") is None


async def _ask(gate: ExplorerGate, ladder: Ladder, row: dict) -> _Answer:
    """The requests of one URL (robots.txt, the probe, the page) and nothing else of ``_visit``."""
    a = _Answer(_At(t0=gate.frontier.now()))
    try:
        if _to_probe(ladder, row["site"]):
            a.probe = await gate.ask_probe(row["host"])
        if (a.probe is None or gate.probe_passed(a.probe)) and not gate.stopped:
            a.at.step = "fetch"
            a.page = await gate.ask(row["url"])
    except Exception as e:  # noqa: BLE001 — it ends this URL only, in its turn (``run_cycle``)
        a.error = e
    a.at.answered = gate.frontier.now()
    return a


class _Ahead:
    """The batch's URLs in order, each with its site's answer when that was asked for ahead of its turn.

    Up to ``most`` sites are asked at the same time, then what they answered is worked through one URL after the other, in the
    batch's order and with no request open: the parser and the database never hold up a site's answer, and the rows are those of
    asking one at a time. What a site is asked, and how fast, is the fetcher's as ever: one request at a time per host, its pauses,
    robots.txt, the breaker, the clock shared with other processes. Beyond that, two names at one address are never asked together,
    a name that doesn't resolve is asked alone, and near the end of the day's bytes there are only as many as fit at full size."""

    def __init__(self, gate: ExplorerGate, ladder: Ladder, batch: Iterable[dict], most: int):
        self.gate, self.ladder, self.most = gate, ladder, most
        self.batch, self.held = iter(batch), None  # held: taken from the batch, not asked yet
        self.ready: deque[tuple[dict, _Answer | None]] = deque()

    async def turn(self) -> tuple[dict, _Answer | None] | None:
        """The next URL; its answer is None when it is to be asked now. None at the batch's end."""
        if not self.ready:
            rows = self._together()
            if len(rows) < 2:
                self.ready.extend((row, None) for row in rows)
            else:
                self.ready.extend(zip(rows, await asyncio.gather(*(_ask(self.gate, self.ladder, row) for row in rows)), strict=True))
        return self.ready.popleft() if self.ready else None

    def _together(self) -> list[dict]:
        rows, used = [], set()
        most = 1 if self.most <= 1 or self.gate.stopped else max(1, min(self.most, self.gate.pages_left()))
        while len(rows) < most:
            row = self.held or next(self.batch, None)
            self.held = None
            if row is None:
                break
            if row.get("again"):    # a second read: asked in its own turn, after what it was last read as is forgotten
                if rows:
                    self.held = row
                    break
                return [row]
            # What two of them must not share. Nothing is looked up when one is asked at a time.
            own = {row["site"], *self.gate.addresses(row["host"])} if most > 1 else {row["site"]}
            alone = most > 1 and len(own) == 1
            if rows and (alone or own & used):
                self.held = row
                break
            rows.append(row)
            used |= own
            if alone:
                break
        return rows


def _keep_dropped(fr, ladder: Ladder, row: dict, answer: _Answer) -> None:
    """A site answered ahead of its URL's turn and the cycle halted before it. The page is not read, but what was asked
    still counts: the probe's verdict, the day's pages, and a busy answer's later day."""
    site, probe, page = row["site"], answer.probe, answer.page
    if probe is not None and probe.status is not None:
        if probe.status in THROTTLED:
            if gone := fr.note_probe_miss(site, f"http_{probe.status}"):
                _mark(fr, row, "rejected", gone)
                return
        elif fr.note_soft404(site, probe.status, probe.headers.get("location", "")):
            _mark(fr, row, "rejected", "soft_404")
            return
        else:
            ladder.probed(site)
    if page is None or page.status is None:
        return
    if page.status == 429 or 500 <= page.status < 600:
        fr.record(row["url"], status=page.status, outcome=f"http_{page.status}",
                  retry_after=retry_after_s(page.headers.get("retry-after"), fr.now()))
    else:
        fr.count_page(site)


def _type_name(e: BaseException) -> str:
    """The exception's class name, the one part of it that is code: its message can quote page text, so it is
    never kept. Cut to identifier characters in case a class name was made at run time."""
    return "".join(c for c in type(e).__name__ if c.isalnum() or c == "_")[:60] or "Exception"


_DISK = frozenset({errno.ENOSPC, errno.EDQUOT, errno.EIO, errno.EROFS} if hasattr(errno, "EDQUOT") else {errno.ENOSPC, errno.EIO, errno.EROFS})
_DB = frozenset({sqlite3.SQLITE_FULL, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_BUSY,
                 sqlite3.SQLITE_LOCKED})


def _of_this_disk(e: Exception) -> bool:
    """Whether ``e`` says that this machine could not write (a full or broken disk, a database another program holds)."""
    if isinstance(e, sqlite3.Error):
        return (getattr(e, "sqlite_errorcode", None) or 0) & 0xff in _DB
    return isinstance(e, OSError) and e.errno in _DISK


def _cycle_error(fr, rep: CycleReport, row: dict, at: _At, e: Exception) -> None:
    """A bug of ours, not the site's: the URL leaves the queue (``failed``, outcome ``cycle_error:<Type>``) so the
    next run doesn't take it first and break the same way, nothing counts against the site's reputation or trial,
    and the log gets the type and the step only. When it is this machine's disk (``_of_this_disk``) the URL stays as it is, to be read
    by a later run."""
    url, kind = row["url"], _type_name(e)
    reason = f"cycle_error:{kind}"
    if _of_this_disk(e):
        pass
    elif row.get("again"):  # the page stays read, with one more miss: it waits for its next time, not the next run
        fr.missed(url, reason)
    else:
        with fr.conn:
            fr.conn.execute("""UPDATE explorer_frontier SET status='failed', owed=NULL, outcome=? || CASE WHEN instr(outcome, 'taint_high lost=')
                               THEN ' | ' || substr(outcome, instr(outcome, 'taint_high lost=')) ELSE '' END WHERE url=?""", (reason, url))
    fr.log.write({"event": "cycle_error", "url": url[:300], "site": row["site"], "step": at.step, "type": kind,
                  "at": round(fr.now(), 3)})
    rep.lines.append(Line(url, reason, at.status, at.bytes, stage=row.get("stage") or "candidate", error_step=at.step))


async def _visit(gate: ExplorerGate, sandbox: Sandbox, ladder: Ladder, row: dict, rep: CycleReport, at: _At,
                 on_records: Callable[[list[dict]], bool | NotWritten | None] | None, online: Callable[[], bool] | None,
                 orders: Mapping[str, OrderRead | dict] | None = None, answer: _Answer | None = None) -> str | None:
    """One URL: probe, fetch, parse, record, ladder, follow, handoff. Returns why the cycle must halt, if it must. ``answer`` is
    what its site was asked for already."""
    fr, lim = gate.frontier, gate.frontier.limits
    url, site, host = row["url"], row["site"], row["host"]
    at.step = "probe"
    if _to_probe(ladder, site):
        soft = await (gate.probe_soft404(host, got=answer.probe) if answer else gate.probe_soft404(host))
        rep.probes += 1
        if soft is None:
            if gate.stopped:
                return f"the STOP file exists ({gate.stop_path})"
            if gate.probe_error == "byte_budget":
                return NO_BUDGET
            if _jumped(fr, at):
                return _clock_jump(fr)
            if online and not online():  # nothing answered: is it the site, or this machine's network?
                return _offline(fr)
            if gate.probe_error in ("no_turn", "retry_after", "waits_unreadable"):  # nothing was asked: the URL stays queued, the site keeps its tries
                rep.lines.append(Line(url, gate.probe_error, stage="candidate"))
                return None
            now = ladder.site(site)
            if now.get("status", "open") != "open":  # the gate stopped it: the probe would have reached a denied address
                gone = now.get("status_reason") or "stopped"
                rep.lines.append(Line(url, gate.probe_error or "probe_no_answer", stage="candidate", stopped=gone))
                _mark(fr, row, "quarantined", gone)
                return None
            gone = fr.note_probe_miss(site, gate.probe_error)
            rep.lines.append(Line(url, "probe_no_answer", stage="candidate", stopped=gone))
            if gone:
                _mark(fr, row, "rejected", gone)
            return None
        if soft:
            gone = ladder.site(site).get("status_reason") or "soft_404"
            rep.lines.append(Line(url, "soft_404", stage="candidate", stopped=gone))
            _mark(fr, row, "rejected", gone)
            return None
        ladder.probed(site)
    at.step = "fetch"
    spec, again = _order_read(orders, row), bool(row.get("again"))
    mark = spec.mark if spec is not None else None
    if again:
        fr.forget_read_as(url)
    if spec is not None and spec.pauses and row.get("owed") is None and url in fr.handed_in_pause(row["order_id"], spec.pauses):
        fr.owe(url, fr.now())   # said before it is asked for: a try without an answer moves the date of its last read
        row = {**row, "owed": fr.now(), "read_as": None}
    same = again and mark is not None and row.get("read_as") == mark  # asked with the last read's validators: 304 is an answer
    out = await gate.fetch(url, record=False, **({"unless_changed": True} if same else {}),
                           **({"got": answer.page} if answer else {}))
    at.status, at.bytes = out.status, out.bytes
    if out.code == "stopped":
        return f"the STOP file exists ({gate.stop_path})"
    if out.code == "byte_budget":
        return NO_BUDGET
    if out.code in ("no_turn", "retry_after", "waits_unreadable"):  # nothing was asked: the URL stays queued
        rep.lines.append(Line(url, out.code, None, 0, stage=ladder.site(site).get("stage", "candidate")))
        return None
    if out.status is None and _jumped(fr, at):
        return _clock_jump(fr)
    if out.status is None and online and not online():  # as for the probe; the URL stays queued
        return _offline(fr)
    if out.status is None and out.code in stopcodes.ENV_CAUSES:
        # Nothing answered, for a reason that is the network's or the host's own outage (a lookup that failed, a robots.txt that did
        # not answer, a timeout): the URL stays queued and the site loses one of its tries, as for the probe, instead of a page
        # marked failed and counted as one without yield. Three in a row stop the site, and stopcodes reopens it after a wait.
        if again:
            fr.unanswered(url, out.code)
        gone = fr.note_probe_miss(site, out.code)
        rep.lines.append(Line(url, out.code, None, 0, stage=ladder.site(site).get("stage", "candidate"), stopped=gone))
        if gone and not again:  # a page that was read stays read, for when its site is opened again
            _mark(fr, row, "rejected", gone)
        return None
    if again and out.code in ("ok", "unchanged") and _address(out.final_url or url) not in (
            _address(url), _address(row.get("ended") or url)):
        # sent somewhere its records did not come from (the page is gone, and a listing or the front page answers for it):
        # what that says is not this page's, so it is a miss
        out = replace(out, code="sent_elsewhere", body=b"")
    if out.code == "unchanged":
        fr.unchanged(url, mark)
        step = ladder.after_fetch(site, url, code="ok", clean=True, taint=None, addrs=out.addrs, again=True)
        rep.lines.append(Line(url, out.code, out.status, out.bytes, stage=step.after, stopped=step.stopped,
                              moved=f"{step.before} -> {step.after}" if step.before != step.after else ""))
        return None
    code, page, how_refused = out.code, None, False
    with_recipe, recipe = (None, None)
    if out.body:
        at.step = "parse"
        with_recipe, recipe = _recipe_for(getattr(gate, "app_home", None), spec, row, out.final_url or url)
        try:
            page, how_refused = _parse(sandbox, out, url, spec, (with_recipe, recipe))
        except SandboxError as e:
            code = e.code
    if code == "sandbox_unavailable":  # ours, not the page's: nothing is recorded, so the page is read once it works
        rep.lines.append(Line(url, code, out.status, out.bytes, stage=ladder.site(site).get("stage", "candidate")))
        return NO_SANDBOX
    at.step = "record"
    fp = traps.simhash(out.body) if out.body else None  # once: the frontier's near-duplicate window and the ladder share it
    # The line's and the frontier row's word for how the page went. For an order's page that is its records, not events or jobs:
    # a page with some is useful to its site, and one read fine with none says so. The ladder is told ``code`` as before.
    outcome, useful = code, bool(page and page.useful)
    if spec is not None and page is not None:
        useful = bool(_order_fields(page))
        read_by_recipe = bool(page.recipe and page.recipe.get("used"))
        if how_refused:
            outcome = HOW_TOO_LARGE
        elif code == "ok" and not useful and page.taint is None and not page.limited and read_by_recipe:
            outcome = RECIPE_NO_MATCH
        elif code == "ok" and not useful and page.taint is None and not page.limited and not page.notes:
            outcome = NO_STRUCTURED
        if page.taint == "high" and code == "ok":  # not "ok": the page's records are lost, and the views count them from here
            lost = page.lost_mapped if spec is not None else page.lost_events
            outcome = f"{TAINT_LOST} lost={lost} codes={','.join(page.taint_worst)}"
    mapped = _order_fields(page) if spec is not None and page is not None else []
    # a page that answered 200 and holds nothing usable: named, never a clean read (``looks.judge``). An order's records from
    # it show that it did hold something.
    unusable = "" if page is None or code != "ok" or page.taint is not None or mapped else looks.judge(page, fr.now())
    if unusable:
        outcome, useful = unusable, False
        fr.log.write({"event": "page_unusable", "url": url[:300], "site": site, "code": unusable})
    past: set[str] = set()  # of ``ids``, those already over or no longer live: kept as seen, but not new
    dead: dict[str, str] = {}  # of ``ids``, those not to hand off, and why (``looks.lapsed``)
    if page is None:
        ids = []
    elif spec is not None:
        ids = [yields.order_key(row["order_id"], spec.required, f, site) for f in mapped]
    else:
        ids = [record_id({**r, "site": site}) for r in page.records]
        past = {i for i, r in zip(ids, page.records, strict=True) if yields.is_over(r, fr.now())}
        dead = {i: why for i, r in zip(ids, page.records, strict=True) if (why := looks.lapsed(r, fr.now()))}
        past |= set(dead)  # kept as seen, so the site is not read further for them
    new = yields.remember(fr.conn, site, url, ids, fr.now(), past) > 0
    owes = on_records is not None and not unusable and (
        bool(mapped) if spec is not None else any(i not in dead and not yields.is_handed(fr.conn, i) for i in ids))
    stop = fr.record(url, status=out.status, body=out.body, outcome=outcome, useful=useful, fingerprint=fp, new=useful and new,
                     retry_after=out.retry_after, again=again, owes=owes)
    if recipe is not None and not recipe.sent:
        fr.log.write({"event": "recipe_too_large", "url": url[:300], "site": site, "order": row.get("order_id"),
                      "recipe": recipe.id, "version": recipe.version})
    elif recipe is not None and page is not None:  # the trace: one line of counts a page read with a recipe, never its text
        got = page.recipe or {}
        fr.log.write({"event": "recipe_read", "url": url[:300], "site": site, "order": row.get("order_id"),
                      "recipe": recipe.id, "version": recipe.version, "used": bool(got.get("used")),
                      "roots": int(got.get("roots") or 0), "records": int(got.get("records") or 0),
                      "kept": len(_order_fields(page)) if got.get("used") else 0})
    clean = code == "ok" and page is not None and page.taint is None and not page.limited and not unusable
    worst = page.taint_worst if page and page.taint else ()
    tainted = (*worst, *(c for c in page.taint_codes if c not in worst)) if worst else ()
    if tainted:  # the page's text is never stored: the codes are the only record of what a detector saw
        fr.log.write({"event": "page_taint", "url": url[:300], "site": site, "severity": page.taint,
                      "codes": list(worst), "also": list(tainted[len(worst):]), "detail": list(page.taint_detail)})
    at.step = "ladder"
    step = ladder.after_fetch(site, url, code=code, clean=clean, taint=page.taint if page else None,
                              taint_codes=worst, fingerprint=fp, addrs=out.addrs, again=again)
    words = ""
    if outcome.startswith(f"{TAINT_LOST} "):  # the row's word is for the views; a person reads this line
        found = ", ".join(DETECTED.get(c, c.replace("_", " ")) for c in page.taint_worst) or "high-severity content"
        words, outcome = f"a detector found {found}, {lost} record{'' if lost == 1 else 's'} not kept", code
    line = Line(url, outcome if not page or not page.taint else f"{outcome},taint_{page.taint}", out.status, out.bytes, said=words,
                stage=step.after, moved=f"{step.before} -> {step.after}" if step.before != step.after else "",
                stopped=step.stopped or stop, hidden_links=page.hidden_links if page else 0, taint_codes=tainted)
    # after_fetch also reports a stop fr.record has just made, so "by the frontier" is the frontier's own answer,
    # unless the ladder found a graver reason of its own
    _mark(fr, row, _candidate_status(step.after, line.stopped, by_frontier=bool(stop) and not step.own),
          line.stopped or step.reason or code)
    if page is not None and page.left_out:
        line.left_out = page.left_out
        fr.log.write({"event": "records_left_out", "url": url[:300], "site": site, "order": row.get("order_id"),
                      "kept": MAX_RECORDS, "left_out": page.left_out})
    if page is not None and not line.stopped:
        at.step = "follow"
        if unusable not in looks.WALLS:  # a wall is named, never worked around: nothing it links to is taken from it
            _follow(fr, page, row, line, lim)
        if spec is not None and page.notes:  # what the sandbox left out of the order's records for size, counts only
            fr.log.write({"event": "mapped_notes", "url": url[:300], "site": site, "order": row.get("order_id"), "notes": page.notes})
        if step.after in ("trial", "admitted") and not unusable and (mapped or spec is None and page.records):
            at.step = "handoff"
            if spec is not None:
                recs = [{"order": row["order_id"], "fields": f, "site": site, "page": url, "stage": step.after,
                         "taint": list(page.taint_codes), **({"again": True} if again or row.get("owed") is not None else {})} for f in mapped]
            else:  # a repeat of a record main already has is left out; an order's record goes again, as its other fields may differ
                todo = {i: r for i, r in zip(ids, page.records, strict=True) if i not in dead and not yields.is_handed(fr.conn, i)}
                for why in dead.values():
                    line.lapsed[why] = line.lapsed.get(why, 0) + 1
                if line.lapsed:
                    fr.log.write({"event": "records_lapsed", "url": url[:300], "site": site, **line.lapsed})
                recs = [{**r, "site": site, "page": url, "stage": step.after, "taint": list(page.taint_codes)}
                        for r in todo.values()]
            wrote = on_records(recs) if on_records and recs else False
            if isinstance(wrote, NotWritten):  # a page that owed its records already has had its second try of the day
                fr.owe(url, wrote.since if row.get("owed") is None else max(wrote.since, fr.now() // 86400 * 86400 + 86400))
                owes = False
            elif spec is None:
                if recs and on_records and wrote is not False:  # not written: tried again on its next page
                    yields.mark_handed(fr.conn, todo)
            elif wrote is not False:
                fr.gave(url, mark, out.final_url or url)
            line.records = len(recs)
            rep.records += recs
    if owes:
        fr.owes_nothing(url)
    rep.lines.append(line)
    return None


def _follow(fr, page: Page, row: dict, line: Line, lim) -> None:
    """Offer the page's links to the frontier, unless anything on the page tripped a taint detector: text flagged as
    a possible injection, at any severity, doesn't get to steer where the explorer goes next."""
    if page.taint is not None:
        return
    depth = row["depth"] + 1  # past max_hops only the site's own links, and only from a page that brought a new record
    for link in fr.choose_links(page.links, row.get("site") or "", depth=depth, n=lim.links_per_page, found_from=row["url"]):
        o = fr.offer(link, depth=depth, found_from=row["url"], order_id=row.get("order_id"))
        line.links_offered += 1
        line.links_queued += int(o.queued)
        line.ssrf_links += int(o.code in SSRF_CODES)
