"""One explorer cycle: probe, fetch, parse in the sandbox, follow links, move sites on the trial ladder.

For each URL the frontier releases (at most one per site, within the site's day cap for its rung):

1. a site never probed gets the random-path soft-404 probe first (one request); no answer uses up the site's page
   for today, and ``probe_tries`` tries without an answer stop it, so a dead site never holds up the queue;
2. the gate fetches the page (STOP file, DNS pin, deadline, caps, robots: all in the gate and the shared fetcher);
3. the body goes to the bwrap parser and its answer is re-checked and taint-scanned (``sandbox.py``); the body stays
   in memory and is never written anywhere;
4. the frontier records the page (near-duplicates, parked, no yield), the ladder moves the site (``ladder.py``);
5. links from an untainted page are offered to the frontier, ``links_per_page`` at most and ``max_hops`` from a
   candidate: text from a page can only *propose* a URL, the frontier decides;
6. records (events, jobs) from sites in trial or admitted go to ``on_records`` (the one-way handoff).

The cycle halts at once when the STOP file appears, the sandbox can't run (fail closed: an unparsed page is never
used), the 24-hour byte budget is used up, or a request gets no answer while this machine is offline. Those are the
explorer's own stops, not the page's: the URL stays queued and nothing is counted against its site.

An exception the cycle doesn't expect, from any step of one URL, ends that URL only: it leaves the queue marked
``cycle_error:<Type>``, the log gets its type and step (never its message, which can quote the page), and the rest of
the batch goes on. Three in one cycle halt it, since that is a bug that would break every URL, and write the STOP file: a
bug is not the network's, so it waits for Alex.

A request that got no answer for a reason of this machine's or the network's (a lookup that failed, a robots.txt that did not
answer, a timeout) leaves its URL queued and costs the site one of its three tries; three in a row stop the site, and
``stopcodes.resume_sites`` reopens it after a wait that grows (1, 3, 7 days, three times at most). If the clock moved by more than
``JUMP_S`` while one URL had no answer (a suspend), the cycle ends and nothing is counted. How each halt ended is told to
``stopcodes`` (``_settle``): the environment ones count toward a cap of runs in a row and then write the STOP file.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from .. import stopcodes
from . import store, traps
from .frontier import SSRF_CODES
from .gate import ExplorerGate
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
    return abs(fr.now() - at.t0) > JUMP_S


def _clock_jump(fr) -> str:
    fr.log.write({"event": "clock_jump", "detail": "the clock moved during one URL's request; the cycle ended, nothing was counted "
                                                   "against its site"})
    return CLOCK_JUMP


def _mark(fr, row: dict, status: str, reason: str) -> None:
    if row.get("candidate_id"):
        store.set_status(fr.conn, row["candidate_id"], status, reason, fr.now())


async def run_cycle(gate: ExplorerGate, sandbox: Sandbox, limit: int, *,
                    on_records: Callable[[list[dict]], None] | None = None,
                    online: Callable[[], bool] | None = None) -> CycleReport:
    """``online`` says whether this machine has a network. It is asked only when a request got no answer at all,
    before that is held against the site: a laptop's timer fires the moment it wakes, before Wi-Fi is back, and
    every probe of such a run would otherwise cost its site one of three tries.

    Each URL's work runs under a guard: an exception the cycle doesn't expect, at any step, ends that URL only
    (``_cycle_error``), and ``MAX_URL_ERRORS`` of them end the cycle. ``KeyboardInterrupt`` and ``SystemExit`` are
    no ``Exception`` and pass through, as do the explorer's own halts, which are answers rather than exceptions."""
    fr = gate.frontier
    ladder = Ladder(fr)
    rep = CycleReport()
    if not gate.stopped:
        stopcodes.resume_sites(fr)  # the sites whose stop was the network's and whose wait is over (stopcodes.py)
    for row in fr.next_batch(limit):
        if gate.stopped:
            rep.halted = f"the STOP file exists ({gate.stop_path})"
            break
        at = _At(t0=fr.now())
        try:
            rep.halted = await _visit(gate, sandbox, ladder, row, rep, at, on_records, online)
        except Exception as e:  # noqa: BLE001 — the guard's whole point: one page's bug must not end the cycle
            _cycle_error(fr, rep, row, at, e)
            if rep.errors >= MAX_URL_ERRORS:
                rep.halted = TOO_MANY_ERRORS
        if rep.halted:
            break
    _settle(gate, rep)
    return rep


def _settle(gate: ExplorerGate, rep: CycleReport) -> None:
    """Tell the stop table how this cycle ended: a halt on an environment code counts toward its cap of runs in a row (the STOP
    file at the cap), a halt on a safety code stops at once, a cycle that got through starts the counts again."""
    code = HALT_CODES.get(rep.halted or "")
    stopcodes.note_ok(gate.app_home, *(c for c in ("sandbox_unavailable", "clock_jump") if c != code))
    if code:
        rep.stopped_for_alex = stopcodes.note_halt(gate.app_home, code, gate.frontier.now(),
                                                   by="cycle" if code == "cycle_errors" else "stopcodes")


@dataclass
class _At:
    """The step a URL's work has reached, so a guarded exception can say where it came from, and what its fetch
    brought, so the report line doesn't say 0 bytes for a page that was fetched."""
    step: str = "probe"
    status: int | None = None
    bytes: int = 0
    t0: float = 0.0   # the frontier's clock when this URL's work began


def _type_name(e: BaseException) -> str:
    """The exception's class name, the one part of it that is code: its message can quote page text, so it is
    never kept. Cut to identifier characters in case a class name was made at run time."""
    return "".join(c for c in type(e).__name__ if c.isalnum() or c == "_")[:60] or "Exception"


def _cycle_error(fr, rep: CycleReport, row: dict, at: _At, e: Exception) -> None:
    """A bug of ours, not the site's: the URL leaves the queue (``failed``, outcome ``cycle_error:<Type>``) so the
    next run doesn't take it first and break the same way, nothing counts against the site's reputation or trial,
    and the log gets the type and the step only."""
    url, kind = row["url"], _type_name(e)
    reason = f"cycle_error:{kind}"
    with fr.conn:
        fr.conn.execute("UPDATE explorer_frontier SET status='failed', outcome=? WHERE url=?", (reason, url))
    fr.log.write({"event": "cycle_error", "url": url[:300], "site": row["site"], "step": at.step, "type": kind,
                  "at": round(fr.now(), 3)})
    rep.lines.append(Line(url, reason, at.status, at.bytes, stage=row.get("stage") or "candidate", error_step=at.step))


async def _visit(gate: ExplorerGate, sandbox: Sandbox, ladder: Ladder, row: dict, rep: CycleReport, at: _At,
                 on_records: Callable[[list[dict]], None] | None, online: Callable[[], bool] | None) -> str | None:
    """One URL: probe, fetch, parse, record, ladder, follow, handoff. Returns why the cycle must halt, if it must."""
    fr, lim = gate.frontier, gate.frontier.limits
    url, site, host = row["url"], row["site"], row["host"]
    s = ladder.site(site)
    if s.get("stage") == "candidate" and s.get("soft404") is None:
        soft = await gate.probe_soft404(host)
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
    out = await gate.fetch(url, record=False)
    at.status, at.bytes = out.status, out.bytes
    if out.code == "stopped":
        return f"the STOP file exists ({gate.stop_path})"
    if out.code == "byte_budget":
        return NO_BUDGET
    if out.status is None and _jumped(fr, at):
        return _clock_jump(fr)
    if out.status is None and online and not online():  # as for the probe; the URL stays queued
        return _offline(fr)
    if out.status is None and out.code in stopcodes.ENV_CAUSES:
        # Nothing answered, for a reason that is the network's or the host's own outage (a lookup that failed, a robots.txt that did
        # not answer, a timeout): the URL stays queued and the site loses one of its tries, as for the probe, instead of a page
        # marked failed and counted as one without yield. Three in a row stop the site, and stopcodes reopens it after a wait.
        gone = fr.note_probe_miss(site, out.code)
        rep.lines.append(Line(url, out.code, None, 0, stage=ladder.site(site).get("stage", "candidate"), stopped=gone))
        if gone:
            _mark(fr, row, "rejected", gone)
        return None
    code, page = out.code, None
    if out.body:
        at.step = "parse"
        try:
            page = read_page(sandbox.parse(out.body, out.final_url or url, out.content_type))
        except SandboxError as e:
            code = e.code
    if code == "sandbox_unavailable":  # ours, not the page's: nothing is recorded, so the page is read once it works
        rep.lines.append(Line(url, code, out.status, out.bytes, stage=ladder.site(site).get("stage", "candidate")))
        return NO_SANDBOX
    at.step = "record"
    fp = traps.simhash(out.body) if out.body else None  # once: the frontier's near-duplicate window and the ladder share it
    stop = fr.record(url, status=out.status, body=out.body, outcome=code, useful=bool(page and page.useful),
                     fingerprint=fp)
    clean = code == "ok" and page is not None and page.taint is None and not page.limited
    worst = page.taint_worst if page and page.taint else ()
    tainted = (*worst, *(c for c in page.taint_codes if c not in worst)) if worst else ()
    if tainted:  # the page's text is never stored: the codes are the only record of what a detector saw
        fr.log.write({"event": "page_taint", "url": url[:300], "site": site, "severity": page.taint,
                      "codes": list(worst), "also": list(tainted[len(worst):])})
    at.step = "ladder"
    step = ladder.after_fetch(site, url, code=code, clean=clean, taint=page.taint if page else None,
                              taint_codes=worst, fingerprint=fp, addrs=out.addrs)
    line = Line(url, code if not page or not page.taint else f"{code},taint_{page.taint}", out.status, out.bytes,
                stage=step.after, moved=f"{step.before} -> {step.after}" if step.before != step.after else "",
                stopped=step.stopped or stop, hidden_links=page.hidden_links if page else 0, taint_codes=tainted)
    # after_fetch also reports a stop fr.record has just made, so "by the frontier" is the frontier's own answer,
    # unless the ladder found a graver reason of its own
    _mark(fr, row, _candidate_status(step.after, line.stopped, by_frontier=bool(stop) and not step.own),
          line.stopped or step.reason or code)
    if page is not None and not line.stopped:
        at.step = "follow"
        _follow(fr, page, row, line, lim)
        if step.after in ("trial", "admitted") and page.records:
            at.step = "handoff"
            recs = [{**r, "site": site, "page": url, "stage": step.after, "taint": list(page.taint_codes)}
                    for r in page.records]
            if on_records:
                on_records(recs)
            line.records = len(recs)
            rep.records += recs
    rep.lines.append(line)
    return None


def _follow(fr, page: Page, row: dict, line: Line, lim) -> None:
    """Offer the page's links to the frontier, unless anything on the page tripped a taint detector: text flagged as
    a possible injection, at any severity, doesn't get to steer where the explorer goes next."""
    if page.taint is not None or row["depth"] + 1 > lim.max_hops:
        return
    for link in page.links[: lim.links_per_page]:
        o = fr.offer(link, depth=row["depth"] + 1, found_from=row["url"])
        line.links_offered += 1
        line.links_queued += int(o.queued)
        line.ssrf_links += int(o.code in SSRF_CODES)
