# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The fault drill: eight environment faults, offline, each ending in "recovered" or "stopped, and says why".

    python scripts/drill.py

Every case runs in its own temporary home with a mock network and a clock the case holds; nothing touches ~/.ninshubur, no request
leaves the machine, and no case sleeps. It prints ``case N <name>: passed`` or ``case N <name>: failed: <why>`` and exits 0 only when
all eight pass; then three checks that ``ninshubur uptime`` counts right on a clock the check holds (``uptime N ...``, same exit
code). The checks look at the state a case leaves (the queue, the site rows, the STOP file), not at names in the code, so the
same script can be run against an older checkout to see which cases that checkout fails.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess  # noqa: S404 - to get a process id that is gone; never imported by the package
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))  # the checkout this script sits in, not an installed copy

import httpx  # noqa: E402

from ninshubur import heartbeat, uptime  # noqa: E402
from ninshubur.config import load_config  # noqa: E402
from ninshubur.explorer import killswitch, store  # noqa: E402
from ninshubur.explorer.cycle import run_cycle  # noqa: E402
from ninshubur.explorer.extract import extract  # noqa: E402
from ninshubur.explorer.frontier import Limits  # noqa: E402
from ninshubur.explorer.gate import ExplorerGate  # noqa: E402
from ninshubur.explorer.sandbox import check_output  # noqa: E402
from ninshubur.home import ensure_home  # noqa: E402
from ninshubur.policy import Policy  # noqa: E402

NOW = 1_796_126_400.0  # 2026-12-01 12:00 UTC
HOUR, DAY = 3600.0, 86400.0
HTML = {"Content-Type": "text/html; charset=utf-8"}


class Failed(Exception):
    """A case's check did not hold; the message says what was seen."""


def check(ok: bool, why: str) -> None:
    if not ok:
        raise Failed(why)


class Clock:
    def __init__(self, t: float = NOW):
        self.t = t

    def now(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.t += s


class Parser:
    """The sandbox's contract without bwrap: extract, then the parent's own re-check. ``on_parse`` may raise (a kill)."""

    def __init__(self, on_parse: Callable[[int], None] | None = None):
        self.calls, self.on_parse = 0, on_parse

    def parse(self, body: bytes, url: str, content_type: str) -> dict:
        self.calls += 1
        if self.on_parse:
            self.on_parse(self.calls)
        return check_output(json.dumps(extract(body, url, content_type)).encode(), 2_000_000)


def page(title: str, links=()) -> bytes:
    a = "".join(f"<a href='{u}'>{u}</a>" for u in links)
    return f"<html><head><title>{title}</title></head><body><p>{title} page</p>{a}</body></html>".encode()


class Net:
    """A mock network: a few hosts, each answering from ``pages``; ``robots`` is the status robots.txt answers with;
    ``fault`` (if set) is called with every request first and may raise or move the clock. Records every request path."""

    def __init__(self, hosts: dict[str, dict[str, bytes]]):
        self.hosts, self.robots, self.fault, self.asked = hosts, 404, None, []

    def handler(self, request: httpx.Request) -> httpx.Response:
        host = request.extensions.get("sni_hostname") or request.url.host
        self.asked.append((host, request.url.path))
        if self.fault:
            self.fault(request)
        if host not in self.hosts:
            return httpx.Response(599, text="unexpected host")
        if request.url.path == "/robots.txt":
            r = httpx.Response(self.robots, text="User-agent: *\nAllow: /\n" if self.robots == 200 else "x")
        else:
            body = self.hosts[host].get(request.url.path)
            r = httpx.Response(404, text="not here") if body is None else httpx.Response(200, headers=HTML, content=body)
        return httpx.Response(r.status_code, headers=r.headers, stream=r.stream)  # unread, as the network delivers it


class Rig:
    """One explorer on a temporary home, as the timer's `explore run` builds it, with a held clock and a mock network."""

    def __init__(self, home: Path, net: Net, clock: Clock | None = None, *, resolve=None):
        os.environ["NINSHUBUR_HOME"] = str(home)
        ensure_home(home)
        self.home, self.net, self.clock = home, net, clock or Clock()
        policy = Policy.load(home)
        self.gate = ExplorerGate(store.connect(home), policy, load_config(home, policy=policy), home,
                                 transport=httpx.MockTransport(net.handler), resolve=resolve or (lambda h: ["93.184.216.34"]),
                                 sleep=self.clock.sleep, now=self.clock.now)
        self.gate.frontier.limits = Limits(min_delay_s=0.0)
        self.fr = self.gate.frontier

    def cycle(self, *, limit: int = 10, online: Callable[[], bool] | None = lambda: True, parser: Parser | None = None):
        return asyncio.run(run_cycle(self.gate, parser or Parser(), limit, online=online))

    def status(self, url: str) -> str | None:
        r = self.fr.conn.execute("SELECT status FROM explorer_frontier WHERE url=?", (url,)).fetchone()
        return r[0] if r else None

    def site(self, name: str) -> dict:
        r = self.fr.conn.execute("SELECT * FROM explorer_sites WHERE site=?", (name,)).fetchone()
        return dict(r) if r else {}

    def stopped(self) -> bool:
        return killswitch.read_stop(self.home) is not None

    def paths(self, host: str) -> list[str]:
        return [p for h, p in self.net.asked if h == host]


def known_site(rig: Rig, host: str = "one.example", pages: tuple[str, ...] = ("/a",)) -> None:
    """Read the front page once (the soft-404 probe passes, the site enters its trial) and leave ``pages`` queued."""
    rig.fr.offer(f"https://{host}/")
    rig.cycle()
    check(rig.site(host).get("stage") == "trial", f"setup: {host} is {rig.site(host).get('stage')}, not in trial")
    for p in pages:
        check(rig.status(f"https://{host}{p}") == "queued", f"setup: {p} is not queued")


# -- the cases ------------------------------------------------------------------------------------------------------------------
def case_wake_with_no_network(tmp: Path) -> str:
    net = Net({"one.example": {"/": page("One", links=["/a"]), "/a": page("A")}, "new.example": {"/": page("New")}})
    rig = Rig(tmp / "home", net)
    known_site(rig)
    rig.fr.offer("https://new.example/")

    def no_wifi(request):
        raise httpx.ConnectError("[Errno -3] Temporary failure in name resolution")
    net.fault = no_wifi
    for _ in range(30):  # a night of hourly runs fired by a laptop that is awake but has no route
        rig.clock.t += HOUR
        rep = rig.cycle(online=lambda: False)
        check(rep.halted is not None and not rep.lines, f"a run without a network went on: halted={rep.halted!r}, lines={len(rep.lines)}")
    check(rig.status("https://one.example/a") == "queued" and rig.status("https://new.example/") == "queued",
          "a URL left the queue while the machine had no network")
    check(rig.site("new.example").get("probe_misses") == 0, f"a site lost a try to the missing network ({rig.site('new.example')})")
    check(not rig.stopped(), "the explorer stopped itself for a missing network")
    net.fault = None
    rig.clock.t += HOUR
    rep = rig.cycle()
    check(rig.status("https://one.example/a") == "fetched", f"the queue did not go on once the network was back ({rep.halted!r})")
    return "recovered: 30 runs offline cost no site a try and no URL its place; the first run online read the queue"


def case_a_name_that_does_not_resolve(tmp: Path) -> str:
    net = Net({"down.example": {"/": page("Down")}, "other.example": {"/": page("Other")}})
    dns = {"ok": False}
    rig = Rig(tmp / "home", net, resolve=lambda h: ["93.184.216.34"] if dns["ok"] or h != "down.example" else [])
    rig.fr.offer("https://down.example/")
    for _ in range(3):  # another host resolves, so the machine is online: the name is the problem
        rig.cycle()
        rig.clock.t += DAY
    check(not rig.stopped(), "failed lookups wrote the STOP file (the 1 Dec false tripwire)")
    s = rig.site("down.example")
    check(s.get("status") == "stopped" and "probe_no_answer" in (s.get("status_reason") or ""), f"the site did not stop on its tries: {s.get('status')}")
    dns["ok"] = True
    rig.clock.t += DAY  # the stop's backoff is a day from the stop; a day has gone
    rep = rig.cycle()
    check(rig.site("down.example").get("status") == "open",
          f"the site stayed stopped after its name resolved again and a day passed: {rig.site('down.example').get('status_reason')}")
    check(rig.status("https://down.example/") == "fetched", f"the site was reopened but not read: {[x.code for x in rep.lines]}")
    return "recovered: the lookups were not counted by the tripwire, the site stopped on its three tries and was reopened a day later"


def case_the_clock_jumps_across_a_suspend(tmp: Path) -> str:
    net = Net({"jump.example": {"/": page("Jump")}})
    rig = Rig(tmp / "home", net)
    rig.fr.offer("https://jump.example/")

    def suspend(request):
        rig.clock.t += 7986.153  # the wall clock runs on while the machine sleeps: 7,986,153 ms in one stored request
        raise httpx.ReadError("connection reset after wake")
    net.fault = suspend
    rig.cycle()
    s = rig.site("jump.example")
    check(s.get("probe_misses", 0) == 0, f"a request cut by a suspend cost its site a try ({s.get('probe_misses')} of 3)")
    check(rig.status("https://jump.example/") == "queued", f"the URL left the queue ({rig.status('https://jump.example/')})")
    check(not rig.stopped(), "the explorer stopped itself for a jumped clock")
    net.fault = None
    rig.fr.conn.close()
    rig.clock.t += HOUR
    rig = Rig(tmp / "home", net, clock=rig.clock)  # the next timer run: a new process, an hour on (robots.txt is asked again after 10 min)
    rig.cycle()
    check(rig.status("https://jump.example/") == "fetched", "the URL was not read once the clock was steady")
    return "recovered: the cut request was not held against its site; the next run read the URL"


def case_robots_unreachable(tmp: Path) -> str:
    net = Net({"one.example": {"/": page("One", links=["/a"]), "/a": page("A")}})
    rig = Rig(tmp / "home", net)
    known_site(rig)
    before = rig.fr.conn.execute("SELECT since_useful FROM explorer_sites WHERE site='one.example'").fetchone()[0]
    net.robots = 503  # the site's robots.txt is down: nothing on the host may be read until it answers
    rig.clock.t += DAY
    rig.cycle()
    check("/a" not in rig.paths("one.example"), "a page was fetched while robots.txt could not be read")
    check(rig.status("https://one.example/a") == "queued", f"the page was lost to the outage ({rig.status('https://one.example/a')})")
    after = rig.fr.conn.execute("SELECT since_useful FROM explorer_sites WHERE site='one.example'").fetchone()[0]
    check(after == before, f"the outage counted as a page without yield ({before} -> {after})")
    net.robots = 404
    rig.clock.t += HOUR
    rig.cycle()
    check(rig.status("https://one.example/a") == "fetched", "the page was not read once robots.txt answered")
    return "recovered: the page waited in the queue, uncounted, and was read after robots.txt answered; nothing was fetched meanwhile"


def case_a_run_killed_halfway(tmp: Path) -> str:
    hosts = {f"{n}.example": {"/": page(n.upper())} for n in ("a", "b", "c")}
    net = Net(hosts)
    rig = Rig(tmp / "home", net)
    for h in hosts:
        rig.fr.offer(f"https://{h}/")

    def kill(n: int) -> None:
        if n == 2:
            raise KeyboardInterrupt  # SIGINT/SIGTERM: not an Exception, so nothing in the cycle swallows it

    try:
        rig.cycle(parser=Parser(kill))
    except KeyboardInterrupt:
        pass
    else:
        raise Failed("the kill did not reach the top of the cycle")
    rig.fr.conn.close()
    rig2 = Rig(tmp / "home", net, clock=rig.clock)  # the next timer run: a new process, the same folder
    check(rig2.fr.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "the database was damaged by the kill")
    check(not rig2.stopped(), "a kill left a STOP file")
    rig2.cycle()
    left = [h for h in hosts if rig2.status(f"https://{h}/") != "fetched"]
    check(not left, f"URLs not read after the next run: {left}")
    again = [h for h in hosts if [p for hh, p in net.asked if hh == h].count("/") > 1]
    check(again == ["b.example"] or not again, f"more than the interrupted URL was read twice: {again}")
    return "recovered: the next run found the database whole and read the three URLs, the interrupted one twice at most"


def case_a_stale_lock(tmp: Path) -> str:
    from ninshubur.lockfile import STALE_S, held

    class Busy(Exception):
        pass

    path = tmp / "crawl.lock"
    gone = subprocess.Popen([sys.executable, "-c", "pass"])  # noqa: S603 - our own interpreter
    gone.wait()
    path.write_text(f"pid {gone.pid}\n")  # a writer killed with its lock
    with held(path, Busy):
        pass
    check(not path.exists(), "the lock taken over from a dead writer was not released")
    path.write_text(f"pid {os.getpid()}\n")  # a pid that is alive, a lock nobody has renewed for longer than any write takes
    old = time.time() - STALE_S - 60
    os.utime(path, (old, old))
    with held(path, Busy):
        pass
    path.write_text(f"pid {os.getpid()}\n")  # a live writer's fresh lock must never be taken
    try:
        with held(path, Busy):
            raise Failed("a live writer's lock was taken over")
    except Busy:
        pass
    check(path.exists(), "a live writer's lock was removed")
    return "recovered: a dead writer's lock and an unrenewed one were taken over; a live one was left alone"


def case_a_half_written_handoff(tmp: Path) -> str:
    from ninshubur.db import connect
    from ninshubur.demo import admit
    from ninshubur.explorer.handoff import Writer, out_dir, read_inbox
    from ninshubur.logs import JsonlLog

    home = ensure_home(tmp / "home")
    os.environ["NINSHUBUR_HOME"] = str(home)
    (home / "config.yaml").write_text((ROOT / "config.example.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    admit(home, NOW)
    policy = Policy.load(home)
    cfg, conn = load_config(home, policy=policy), connect(home)

    def rec(name: str) -> dict:
        return {"type": "event", "name": name, "url": "https://one.example/e", "start": "2027-05-01", "end": "", "place": "Novi Sad",
                "org": "", "site": "one.example", "page": "https://one.example/", "stage": "trial", "taint": []}

    def titles() -> list[str]:
        return [r[0] for r in conn.execute("SELECT title FROM items ORDER BY id")]

    log = JsonlLog(home / "explorer" / "logs" / "explorer.jsonl")
    Writer(home, log, now=lambda: NOW).write([rec("First"), rec("Second")])
    path = next(out_dir(home).iterdir())
    raw = path.read_bytes()
    path.write_bytes(raw[:-40])  # the run was killed in the middle of its second line
    first = read_inbox(conn, policy, cfg, home, now=lambda: NOW)
    check(titles() == ["First"], f"the reader did not take the whole line and wait for the rest: {titles()}")
    Writer(home, log, now=lambda: NOW).write([rec("Third")])  # the next run ends the torn line before its own
    second = read_inbox(conn, policy, cfg, home, now=lambda: NOW)
    check(titles() == ["First", "Third"], f"the line after the tear was not read: {titles()}")
    check(second.bad == 1, f"the torn line was not reported as bad ({second.bad}, {second.reasons})")
    return f"recovered: read {first.stored} then {second.stored} whole lines; the torn one was counted as bad, not stored"


def case_the_byte_budget_is_spent(tmp: Path) -> str:
    net = Net({"one.example": {"/": page("One")}, "two.example": {"/": page("Two")}})
    rig = Rig(tmp / "home", net)
    rig.fr.offer("https://one.example/")
    rig.fr.offer("https://two.example/")
    rig.cycle(limit=1)
    used = rig.gate.fetcher.bytes_today()
    check(used > 0, "setup: nothing was counted against the day's bytes")
    rig.gate.fetcher.daily_bytes = used  # exactly what the first page cost: the day's budget is spent
    rep = rig.cycle()
    check(not rep.lines, f"requests went out with the budget spent ({[x.code for x in rep.lines]})")
    check(rig.status("https://two.example/") == "queued" and rig.site("two.example").get("probe_misses", 0) == 0,
          "the spent budget was held against a site or cost a URL its place")
    check(not rig.stopped(), "the explorer stopped itself for a spent budget")
    rig.clock.t += DAY + HOUR  # the 24-hour window slides on
    rig.cycle()
    check(rig.status("https://two.example/") == "fetched", "the queue did not go on once the window had slid")
    return "stopped for the day, and says why (byte budget); nothing was counted against any site; the next day's run read the queue"


CASES = (
    ("wake with no network", case_wake_with_no_network),
    ("a name that does not resolve", case_a_name_that_does_not_resolve),
    ("the clock jumps across a suspend", case_the_clock_jumps_across_a_suspend),
    ("robots.txt unreachable", case_robots_unreachable),
    ("a run killed halfway", case_a_run_killed_halfway),
    ("a stale lock", case_a_stale_lock),
    ("a half-written hand-off file", case_a_half_written_handoff),
    ("the byte budget spent", case_the_byte_budget_is_spent),
)


# -- uptime counted right ------------------------------------------------------------------------------------------------------
def _beats(home: Path, plan: list[dict], first: float = NOW) -> None:
    """Write explorer beats on the held clock: ``at`` is hours after ``first``; the rest are the beat's own fields."""
    for b in plan:
        heartbeat.beat(home, "explorer", now=first + b.pop("at") * HOUR, period_s=heartbeat.EXPLORER_PERIOD_S, **b)


def _explorer(home: Path, hours: float, first: float = NOW):
    rep = uptime.compute(heartbeat.read(home, first - DAY, first + hours * HOUR), first + hours * HOUR, 2)
    return rep, rep.streams["explorer"]


def uptime_offline_hours_are_excused(tmp: Path) -> str:
    """Six hourly runs on a machine with no route (due, did not work, offline) cost nothing: the hours are excused."""
    ok = {"due": True, "worked": True, "online": True}
    off = {"due": True, "worked": False, "online": False, "why": "offline"}
    _beats(tmp, [{"at": 0, **ok}, *({"at": h, **off} for h in range(1, 7)), {"at": 7, **ok}])
    rep, st = _explorer(tmp, 7)
    check((st.worked, st.lost, st.excused) == (2, 0, 6) and abs(rep.excused_h - 6.0) < 0.01 and st.share == 1.0,
          f"offline hours counted wrong: worked {st.worked}, lost {st.lost}, offline beats {st.excused}, excused {rep.excused_h:.2f} h")
    return "six offline hours excused, none lost"


def uptime_asleep_hours_are_excused_and_a_stand_still_is_not(tmp: Path) -> str:
    """A laptop asleep for five hours (the next beat says so) loses no cycle; the same five hours awake and silent lose five."""
    ok = {"due": True, "worked": True, "online": True}
    _beats(tmp / "asleep", [{"at": 0, **ok}, {"at": 6, **ok, "slept_s": 5 * HOUR}])
    rep, st = _explorer(tmp / "asleep", 6)
    check((st.worked, st.lost) == (2, 0) and abs(rep.excused_h - 5.0) < 0.01,
          f"a suspend counted wrong: worked {st.worked}, lost {st.lost}, excused {rep.excused_h:.2f} h")
    _beats(tmp / "still", [{"at": 0, **ok}, {"at": 6, **ok}])
    rep, st = _explorer(tmp / "still", 6)
    check((st.worked, st.lost) == (2, 5) and rep.excused_h == 0.0,
          f"a stand-still counted wrong: worked {st.worked}, lost {st.lost} (want 2 and 5), excused {rep.excused_h:.2f} h")
    return "five hours asleep cost nothing, five hours awake and silent cost five cycles"


def uptime_a_stand_still_up_to_now_is_counted(tmp: Path) -> str:
    """No beat for four awake hours after the last one: the process that should have run was not there; three cycles lost."""
    _beats(tmp, [{"at": 0, "due": True, "worked": True, "online": True}])
    rep, st = _explorer(tmp, 4)
    check((st.worked, st.lost) == (1, 3), f"the stand-still up to now counted wrong: worked {st.worked}, lost {st.lost} (want 1 and 3)")
    check(abs(st.share - 0.25) < 1e-9, f"the share is {st.share}, want 0.25")
    return "four awake hours without a beat: three cycles lost, share 0.25"


UPTIME_CASES = (
    ("offline hours are excused", uptime_offline_hours_are_excused),
    ("asleep hours are excused, a stand-still is not", uptime_asleep_hours_are_excused_and_a_stand_still_is_not),
    ("a stand-still up to now is counted", uptime_a_stand_still_up_to_now_is_counted),
)


def run_cases(cases, label: str, start: int = 1) -> int:
    failed = 0
    for n, (name, fn) in enumerate(cases, start):
        with tempfile.TemporaryDirectory() as tmp:
            try:
                how = fn(Path(tmp))
                print(f"{label} {n} {name}: passed ({how})")
            except Failed as e:
                failed += 1
                print(f"{label} {n} {name}: failed: {e}")
            except Exception as e:  # noqa: BLE001 - a case that crashed is a failed case, with its type and message
                failed += 1
                print(f"{label} {n} {name}: failed: {type(e).__name__}: {str(e)[:200]}")
    return failed


def main() -> int:
    failed = run_cases(CASES, "case")
    print(f"{len(CASES) - failed} of {len(CASES)} cases passed" if failed else f"all {len(CASES)} cases passed")
    bad = run_cases(UPTIME_CASES, "uptime")
    print(f"{len(UPTIME_CASES) - bad} of {len(UPTIME_CASES)} uptime checks passed" if bad else f"all {len(UPTIME_CASES)} uptime checks passed")
    return 1 if failed or bad else 0


if __name__ == "__main__":
    sys.exit(main())
