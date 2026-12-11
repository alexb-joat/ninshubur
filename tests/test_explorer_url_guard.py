# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The explorer cycle's guard for each URL: an exception the cycle doesn't expect, at any step of one URL, ends that
URL only. Before it, one bad page ended the whole cycle with a traceback, the rest of the batch was never fetched,
and the URL that broke it stayed queued, so the next timer run hit it first and broke again.

Every case runs a three-URL batch (a, b, c; b breaks) through the real gate and frontier with the mock transport
and the in-process parser, in a temporary home."""
from __future__ import annotations

import pytest

from ninshubur.explorer import cycle
from ninshubur.explorer.ladder import Ladder
from ninshubur.logs import read_jsonl
from tests.test_explorer_ladder import Env, InProcess, html, site

MARKER = "MARKER-7f3c-quoted-page-text"  # an exception message that quotes a page: it must never be written or shown
URLS = [f"https://{n}.example/" for n in "abc"]
BAD = URLS[1]


class Boom(RuntimeError):
    pass


def env(home, policy):
    pages = {"/": html("Home", links=["/more"], events=["PyDay"])}
    e = Env(home, policy, {(f"{n}.example", "*"): site(pages) for n in "abc"})
    for u in URLS:
        e.fr.offer(u)
    return e


def events(home, name=None) -> list[dict]:
    p = home / "explorer" / "logs" / "explorer.jsonl"
    return [x for x in read_jsonl(p) if name is None or x["event"] == name] if p.exists() else []


def files_hold(root, text: str) -> list[str]:
    return [str(p) for p in root.rglob("*") if p.is_file() and text.encode() in p.read_bytes()]


def frontier(e, url) -> tuple[str, str | None]:
    r = e.fr.conn.execute("SELECT status, outcome FROM explorer_frontier WHERE url=?", (url,)).fetchone()
    return r[0], r[1]


def inject(step: str, e, monkeypatch) -> tuple[InProcess, object]:
    """Make the URL ``BAD`` raise ``Boom(MARKER)`` at ``step``; returns the sandbox and on_records to run with."""
    sandbox, got = InProcess(), []

    def boom():
        raise Boom(MARKER)

    if step == "probe":
        real = e.gate.probe_soft404

        async def probe(host):
            if host == "b.example":
                boom()
            return await real(host)
        monkeypatch.setattr(e.gate, "probe_soft404", probe)
    elif step == "fetch":
        real_fetch = e.gate.fetch

        async def fetch(url, **k):
            if url == BAD:
                boom()
            return await real_fetch(url, **k)
        monkeypatch.setattr(e.gate, "fetch", fetch)
    elif step == "parse":
        class Breaks(InProcess):
            def parse(self, body, url, ct):
                if url == BAD:
                    boom()
                return super().parse(body, url, ct)
        sandbox = Breaks()
    elif step == "read_page":
        class Marks(InProcess):  # tags b's parsed page so read_page knows which one to break on
            def parse(self, body, url, ct):
                o = super().parse(body, url, ct)
                return {**o, "title": "break-here"} if url == BAD else o
        sandbox, real_read = Marks(), cycle.read_page

        def read(o):
            if o["title"] == "break-here":
                boom()
            return real_read(o)
        monkeypatch.setattr(cycle, "read_page", read)
    elif step == "record":
        real_record = e.fr.record

        def record(url, **k):
            if url == BAD:
                boom()
            return real_record(url, **k)
        monkeypatch.setattr(e.fr, "record", record)
    elif step == "ladder":
        real_after = Ladder.after_fetch

        def after_fetch(self, site_, url, **k):
            if url == BAD:
                boom()
            return real_after(self, site_, url, **k)
        monkeypatch.setattr(Ladder, "after_fetch", after_fetch)
    elif step == "follow":
        real_offer = e.fr.offer

        def offer(url, **k):
            if k.get("found_from") == BAD:
                boom()
            return real_offer(url, **k)
        monkeypatch.setattr(e.fr, "offer", offer)
    elif step == "handoff":
        def on_records(recs):
            if recs[0]["page"] == BAD:
                boom()
            got.extend(recs)
        return sandbox, on_records
    return sandbox, got.extend


# the step each injection point is reported as: read_page is part of the parse
STEPS = {"probe": "probe", "fetch": "fetch", "parse": "parse", "read_page": "parse", "record": "record",
         "ladder": "ladder", "follow": "follow", "handoff": "handoff"}


@pytest.mark.parametrize("where", list(STEPS))
def test_url_guard_one_url_that_raises_ends_only_itself(home, policy, monkeypatch, capsys, where):
    e = env(home, policy)
    sandbox, on_records = inject(where, e, monkeypatch)
    rep = e.cycle(sandbox=sandbox, on_records=on_records)
    # the other two were fetched, read and recorded as on any day
    a, b, c = rep.lines
    assert (a.url, c.url) == (URLS[0], URLS[2]) and a.code == c.code == "ok" and not a.error_step and not c.error_step
    assert frontier(e, URLS[0]) == frontier(e, URLS[2]) == ("fetched", "ok")
    assert e.stage("a.example") == e.stage("c.example") == "trial"
    # the one that raised is marked with the exception's type, and the step it came from is on its line
    assert (b.url, b.code, b.error_step) == (BAD, "cycle_error:Boom", STEPS[where])
    assert frontier(e, BAD) == ("failed", "cycle_error:Boom")
    assert rep.errors == 1 and rep.halted is None
    # it leaves the queue, so the next run does not take it first and break again
    assert BAD not in [r["url"] for r in e.fr.next_batch(10)]
    # nothing about the bug is held against the site: no probe miss, no stop
    s = e.ladder.site("b.example")
    assert (s["status"], s["probe_misses"]) == ("open", 0)
    # the message, which can quote a page, is in no file and on no output
    out = capsys.readouterr()
    assert MARKER not in out.out + out.err and files_hold(home, MARKER) == []


def test_url_guard_a_failure_before_the_record_counts_no_page_against_the_site(home, policy, monkeypatch):
    e = env(home, policy)
    sandbox, on_records = inject("parse", e, monkeypatch)
    e.cycle(sandbox=sandbox, on_records=on_records)
    s = e.ladder.site("b.example")
    assert (s["status"], s["pages_total"], s["since_useful"], s["clean_fetches"]) == ("open", 0, 0, 0)


def test_url_guard_keyboard_interrupt_still_ends_the_cycle(home, policy, monkeypatch):
    e = env(home, policy)

    class Interrupted(InProcess):
        def parse(self, body, url, ct):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        e.cycle(sandbox=Interrupted())
    assert events(home, "cycle_error") == []


# -- step 2: the log, the halt after three, and `explore run` -------------------------------------------------------
def test_url_guard_logs_one_cycle_error_with_the_type_and_step_only(home, policy, monkeypatch):
    e = env(home, policy)
    sandbox, on_records = inject("ladder", e, monkeypatch)
    e.cycle(sandbox=sandbox, on_records=on_records)
    [ev] = events(home, "cycle_error")
    assert {k: v for k, v in ev.items() if k not in ("at", "ts")} == {
        "event": "cycle_error", "url": BAD, "site": "b.example", "step": "ladder", "type": "Boom"}
    assert files_hold(home, MARKER) == []


def test_url_guard_three_failures_halt_the_cycle(home, policy):
    """A bug that breaks every URL must not burn the whole batch: the third one halts, the rest stays queued."""
    names = "abcde"
    e = Env(home, policy, {(f"{n}.example", "*"): site({"/": html("Home")}) for n in names})
    for n in names:
        e.fr.offer(f"https://{n}.example/")

    class Breaks(InProcess):
        def parse(self, body, url, ct):
            if url[8] in "bcd":
                raise Boom(MARKER)
            return super().parse(body, url, ct)

    rep = e.cycle(sandbox=Breaks())
    assert [x.code for x in rep.lines] == ["ok", "cycle_error:Boom", "cycle_error:Boom", "cycle_error:Boom"]
    assert rep.errors == cycle.MAX_URL_ERRORS == 3 and rep.halted == cycle.TOO_MANY_ERRORS
    assert not any(h == "e.example" for h, *_ in e.seen.calls)
    assert frontier(e, "https://e.example/") == ("queued", None)
    assert len(events(home, "cycle_error")) == 3


def test_url_guard_run_exit_and_lines():
    from ninshubur.explorer.cli import error_line, run_exit, run_line
    rep = cycle.CycleReport(lines=[cycle.Line(URLS[0], "ok"), cycle.Line(BAD, "cycle_error:Boom", error_step="parse")])
    assert run_exit(rep) == 1
    assert run_line(rep.lines[1]).endswith(f"{BAD}; failed in parse, a bug in the explorer: taken off the queue")
    assert error_line(rep, "L").startswith("explore run: 1 of 2 pages failed with an unexpected error")
    assert error_line(rep, "L").endswith("in L (event cycle_error)")
    rep.halted = cycle.TOO_MANY_ERRORS
    assert run_exit(rep) == 1
    rep.halted = cycle.NO_BUDGET  # the explorer's own stop still says 2
    assert run_exit(rep) == 2
    assert run_exit(cycle.CycleReport(lines=[cycle.Line(URLS[0], "ok")])) == 0


def run_with_fault(home, monkeypatch, capsys) -> tuple[int, str, str]:
    """`explore run` from a temporary home, every request faked (no network), b's parse raising ``Boom(MARKER)``."""
    from ninshubur.__main__ import main
    from ninshubur.explorer.gate import ExplorerGate, Outcome
    from tests.conftest import NOW, write_config, write_profiles
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    write_config(home)
    write_profiles(home)

    async def probe(self, host):  # every site's random path answers 404
        return False

    async def fetch(self, url, *, record=True):
        body = html("Home", links=["/more"])["body"].encode()
        return Outcome(url=url, status=200, code="ok", body=body, bytes=len(body), content_type="text/html",
                       final_url=url, addrs=("93.184.216.34",))

    class Breaks(InProcess):
        def unavailable(self):
            return None

        def parse(self, body, url, ct):
            if url == BAD:
                raise Boom(MARKER)
            return super().parse(body, url, ct)

    monkeypatch.setattr(ExplorerGate, "probe_soft404", probe)
    monkeypatch.setattr(ExplorerGate, "fetch", fetch)
    monkeypatch.setattr("ninshubur.explorer.cli._sandbox", lambda app: Breaks())
    monkeypatch.setattr("ninshubur.explorer.cli._online", lambda app: None)
    assert main(["explore", "offer", *URLS]) == 0
    capsys.readouterr()
    code = main(["explore", "run"])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_url_guard_explore_run_names_the_count_and_the_log(home, monkeypatch, capsys):
    """The other pages are read, the run exits 1, its last line names how many failed and where the log is, and the
    exception's message is in no file under the home and on neither stream."""
    code, out, err = run_with_fault(home, monkeypatch, capsys)
    log = home / "explorer" / "logs" / "explorer.jsonl"
    assert code == 1
    assert "3 pages, 3 probes, 0 records" in out and "failed in parse, a bug in the explorer" in out
    assert out.count("\nok ") + out.startswith("ok ") == 2
    assert err.strip().splitlines()[-1] == (
        f"explore run: 1 of 3 pages failed with an unexpected error, a bug in the explorer rather than the site; it was "
        f"taken off the queue, and the exception type and step are in {log} (event cycle_error)")
    assert [(x["step"], x["type"]) for x in events(home, "cycle_error")] == [("parse", "Boom")]
    assert MARKER not in out + err and files_hold(home, MARKER) == []
