# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The stop table (ninshubur/stopcodes.py): every code has a row, a code with no row is a stop that waits for Alex."""
import ast
import json
import re
from pathlib import Path

import httpx
import pytest

from ninshubur import stopcodes
from ninshubur.explorer import killswitch, ladder, store
from ninshubur.explorer.cycle import CLOCK_JUMP, OFFLINE, TOO_MANY_ERRORS
from ninshubur.logs import read_jsonl
from ninshubur.stopcodes import ENVIRONMENT, SAFETY, TABLE, classify
from tests.test_explorer_ladder import Env, InProcess, html, no_network, site

ROOT = Path(stopcodes.__file__).parent
STOP_SITES = ("explorer/frontier.py", "explorer/ladder.py", "explorer/gate.py", "explorer/tripwire.py", "explorer/cycle.py")
# strings in those files that start like a stop reason (`word:`) but are not one; each says why
NOT_A_STOP = {"cycle_error": "per-URL outcome, has its own row `cycle_error`",
              "redirect_refused": "a fetch outcome for one URL (the redirect target was not queued); no site is stopped by it",
              "refused": "the fetcher's `refused:<code>` error text, a refusal of one request",
              "explore": "the `explore run` command's own messages", "https": "a URL"}


def _prefixes(path: Path):
    """The leading static text of every string literal and f-string in a module."""
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value
        elif isinstance(node, ast.JoinedStr):
            lead = ""
            for part in node.values:
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    lead += part.value
                else:
                    break
            yield lead


def _found_in_code() -> set[str]:
    out: set[str] = set()
    for name in STOP_SITES:
        for text in _prefixes(ROOT / name):
            m = re.match(r"([a-z][a-z_0-9]*):", text)
            if m:
                out.add(m.group(1))
    return out


def test_every_row_has_a_known_class_and_a_reason():
    for code, row in TABLE.items():
        assert row.code == code and row.cls in (SAFETY, ENVIRONMENT), code
        assert row.why.endswith("."), code


def test_environment_rows_have_a_backoff_and_say_so_when_they_have_no_cap():
    no_cap = {"offline", "byte_budget", "lock_stale", "lock_busy", "handoff_torn", "handoff_write_failed"}
    for code, row in TABLE.items():
        if row.cls == ENVIRONMENT:
            assert row.backoff_s and all(b >= 0 for b in row.backoff_s), code
            assert (row.cap is None) == (code in no_cap), code
            assert row.cap is None or row.cap >= 1, code
        else:
            assert not row.backoff_s and row.cap is None, code  # a safety row has nothing to wait for


def test_every_stop_reason_written_in_the_explorer_has_a_row():
    missing = sorted(c for c in _found_in_code() - set(NOT_A_STOP) if c not in TABLE)
    assert not missing, f"stop reasons with no row in stopcodes.TABLE: {missing}"
    assert {"ssrf_connect", "ssrf_redirect"} <= TABLE.keys()  # gate.py writes f"ssrf_{via}: {code}"


def test_the_ladder_and_detector_code_sets_have_rows():
    for code in ladder.INTEGRITY | ladder.PARSER_STOPS:
        assert code in TABLE, code
    text = (ROOT / "detectors.py").read_text()
    codes = set(re.findall(r'Finding\("(?:high|medium|integrity)", "(\w+)"', text)) | {"url_ip_literal", "url_punycode", "url_userinfo"}
    assert len(codes) >= 15 and not [c for c in codes if c not in TABLE], [c for c in codes if c not in TABLE]
    assert "schema_drift" in TABLE


def test_a_code_with_no_row_is_safety():
    assert classify("some_new_stop: a reason") is stopcodes.UNKNOWN and stopcodes.UNKNOWN.cls == SAFETY
    assert classify("") is stopcodes.UNKNOWN and classify(None) is stopcodes.UNKNOWN
    assert classify("probe_no_answer: 3 probes without an answer (last: ConnectTimeout)").cls == ENVIRONMENT
    assert classify("taint: high-severity content (x) on https://a.example/").cls == SAFETY


def test_the_doc_table_is_the_one_in_the_code():
    """docs/guardrails.md prints the table; its codes, classes, waits and caps are the code's, and none is left out."""
    text = (ROOT.parent / "docs" / "guardrails.md").read_text(encoding="utf-8")
    block = text.split("The table (waits and caps", 1)[1].split("\n\n", 2)[1]
    seen: dict[str, tuple[str, str, str]] = {}
    for line in block.splitlines()[2:]:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        assert len(cells) == 5, line
        for code in re.findall(r"`(\w+)`", cells[0]):
            seen[code] = (cells[1], cells[3], cells[4])
    assert set(seen) == set(TABLE), sorted(set(seen) ^ set(TABLE))
    for code, row in TABLE.items():
        cls, wait, cap = seen[code]
        assert cls == row.cls, code
        assert (wait == "never") == (not row.backoff_s), code
        if row.cls == SAFETY:
            assert cap == "never resumes", code
        elif row.cap is not None:
            assert cap == str(row.cap), code
        else:
            assert cap.startswith("none"), code


def test_a_new_stop_reason_in_the_code_fails_this_table(tmp_path):
    """The scan itself: a module that writes a reason with no row is reported."""
    mod = tmp_path / "m.py"
    mod.write_text('def f(fr):\n    fr.stop_site("a.example", f"brand_new_stop: {1}")\n')
    found = {m.group(1) for t in _prefixes(mod) if (m := re.match(r"([a-z][a-z_0-9]*):", t))}
    assert found == {"brand_new_stop"} and "brand_new_stop" not in TABLE


@pytest.mark.parametrize("note,code", [({"by": "alex"}, "stop_alex"), ({"by": "tripwire"}, "tripwire"), ({"by": "stopcodes"}, "stopcodes"),
                                       ({"by": "?"}, "stop_file"), (None, "stop_file"), ({"by": "the web page"}, "stop_alex")])
def test_a_stop_file_is_classed_by_who_wrote_it(note, code):
    assert stopcodes.stop_code(note) == code and classify(code).cls == SAFETY


# -- step 3: what resumes by itself, with a clock we hold --------------------------------------------------------------------
DAYS = 86400.0


def reasons(e) -> dict:
    return {r["site"]: (r["status"], r["status_reason"], r["resumes"], r["probe_misses"])
            for r in e.fr.conn.execute("SELECT site, status, status_reason, resumes, probe_misses FROM explorer_sites")}


def misses(e, n=3, why="ConnectTimeout"):
    """``n`` probes of down.example without an answer; returns the stop reason of the last."""
    out = None
    for _ in range(n):
        out = e.fr.note_probe_miss("down.example", why)
    return out


def stopped_at(e, t):
    e.fr.conn.execute("UPDATE explorer_sites SET status_at=? WHERE site='down.example'", (t,))
    e.fr.conn.commit()


def test_a_site_that_did_not_answer_is_reopened_after_a_day_with_its_urls(home, policy):
    e = Env(home, policy, {})
    store.add_candidates(e.fr.conn, [store.Candidate("https://down.example/", "logged_link", "test")], e.clock.t)
    e.fr.offer("https://down.example/", candidate_id=1)
    e.fr.offer("https://down.example/a")
    assert misses(e).startswith("probe_no_answer")
    store.set_status(e.fr.conn, 1, "rejected", "probe_no_answer", e.clock.t)
    t = e.clock.t
    assert stopcodes.resume_sites(e.fr, t + DAYS - 1) == []  # not before the wait
    assert reasons(e)["down.example"][0] == "stopped"
    assert stopcodes.resume_sites(e.fr, t + DAYS) == ["down.example"]
    assert reasons(e)["down.example"] == ("open", None, 1, 0)
    queued = {u for (u,) in e.fr.conn.execute("SELECT url FROM explorer_frontier WHERE status='queued'")}
    assert queued == {"https://down.example/", "https://down.example/a"}
    assert e.fr.conn.execute("SELECT status FROM explorer_candidates WHERE id=1").fetchone()[0] == "candidate"
    assert [x["event"] for x in read_jsonl(home / "explorer" / "logs" / "explorer.jsonl")][-1] == "site_resumed"


def test_each_reopening_waits_longer_and_the_cap_ends_in_a_stop_for_alex(home, policy):
    e = Env(home, policy, {})
    e.fr.offer("https://down.example/")
    t = e.clock.t
    for n, wait in enumerate((DAYS, 3 * DAYS, 7 * DAYS)):
        assert misses(e)
        stopped_at(e, t)
        assert stopcodes.resume_sites(e.fr, t + wait - 1) == [] and stopcodes.resume_sites(e.fr, t + wait) == ["down.example"]
        assert reasons(e)["down.example"][2] == n + 1
        t += wait
    assert misses(e)  # a fourth stop: the cap is 3
    stopped_at(e, t)
    assert stopcodes.resume_sites(e.fr, t + 365 * DAYS) == []
    status, reason, n, _ = reasons(e)["down.example"]
    assert status == "stopped" and reason.startswith("resume_cap: ") and "probe_no_answer" in reason and n == 3
    assert classify(reason).cls == SAFETY
    assert stopcodes.resume_sites(e.fr, t + 3650 * DAYS) == []  # and it stays, whatever the clock says


@pytest.mark.parametrize("why", ["robots_disallow", "host_denied", "cert_error", "address_refused", "", "SomethingNew"])
def test_a_probe_that_was_refused_is_never_reopened_by_itself(home, policy, why):
    e = Env(home, policy, {})
    e.fr.offer("https://down.example/")
    assert misses(e, why=why)
    assert stopcodes.resume_sites(e.fr, e.clock.t + 3650 * DAYS) == []
    assert reasons(e)["down.example"][0] == "stopped"


@pytest.mark.parametrize("code", sorted(c for c, r in TABLE.items() if r.cls == SAFETY))
def test_nothing_clears_a_safety_code_by_itself(home, policy, code):
    """Whatever stands as a site's stop reason, ten years later nothing has reopened it; the STOP file is not touched either."""
    e = Env(home, policy, {})
    e.fr.offer("https://down.example/")
    e.fr.stop_site("down.example", f"{code}: reason text (last: ConnectTimeout)")
    killswitch.stop(home, f"{code}: x", by="alex", now=e.clock.t)
    assert stopcodes.resume_sites(e.fr, e.clock.t + 3650 * DAYS) == []
    for _ in range(50):
        stopcodes.note_halt(home, "offline", e.clock.t)
        stopcodes.note_ok(home, "sandbox_unavailable", "clock_jump")
    assert reasons(e)["down.example"][0] == "stopped" and killswitch.read_stop(home) is not None


def test_an_unknown_code_is_never_reopened(home, policy):
    e = Env(home, policy, {})
    e.fr.offer("https://down.example/")
    e.fr.stop_site("down.example", "made_up_code: x (last: ConnectTimeout)")
    assert stopcodes.resume_sites(e.fr, e.clock.t + 3650 * DAYS) == [] and reasons(e)["down.example"][0] == "stopped"


def test_halts_in_a_row_stop_the_explorer_only_at_the_cap(home):
    cap = TABLE["sandbox_unavailable"].cap
    for i in range(cap - 1):
        assert stopcodes.note_halt(home, "sandbox_unavailable", 1000.0 + i) is None
    assert killswitch.read_stop(home) is None
    why = stopcodes.note_halt(home, "sandbox_unavailable", 2000.0)
    note = killswitch.read_stop(home)
    assert why and note["by"] == "stopcodes" and "sandbox_unavailable" in note["reason"] and f"{cap} runs in a row" in note["reason"]
    assert stopcodes.stop_code(note) == "stopcodes" and classify("stopcodes").cls == SAFETY


def test_a_run_that_went_through_ends_the_count(home):
    for _ in range(5):
        stopcodes.note_halt(home, "sandbox_unavailable", 1000.0)
    stopcodes.note_ok(home, "sandbox_unavailable")
    for _ in range(5):
        assert stopcodes.note_halt(home, "sandbox_unavailable", 1000.0) is None
    assert killswitch.read_stop(home) is None


def test_a_halt_with_no_cap_never_stops_the_explorer(home):
    for code in ("offline", "byte_budget"):
        for _ in range(300):
            assert stopcodes.note_halt(home, code, 1000.0) is None
    assert killswitch.read_stop(home) is None


def test_a_halt_in_the_safety_class_stops_at_once(home):
    assert stopcodes.note_halt(home, "made_up_code", 1000.0)  # no row: safety, so the first halt is the stop
    assert killswitch.read_stop(home)["by"] == "stopcodes"


def test_a_torn_streak_file_starts_over_and_never_raises(home):
    (home / "explorer").mkdir(exist_ok=True)
    (home / "explorer" / "halt-streak.json").write_text('{"sandbox_unav')
    assert stopcodes.note_halt(home, "sandbox_unavailable", 1000.0) is None
    assert json.loads((home / "explorer" / "halt-streak.json").read_text())["sandbox_unavailable"]["n"] == 1


# -- the cycle uses it ------------------------------------------------------------------------------------------------------
def flaky(state):
    def handler(request: httpx.Request) -> httpx.Response:
        if state["down"]:
            raise httpx.ConnectTimeout("timed out")
        return site({"/": html("Home", links=["/a"]), "/a": html("A")})(request)
    return handler


def test_the_cycle_reopens_a_stopped_site_before_it_picks_its_batch(home, policy):
    state = {"down": True}
    e = Env(home, policy, {("down.example", "*"): flaky(state)})
    e.fr.offer("https://down.example/")
    for i in range(3):  # three runs on three days, each told the machine is online: the site did not answer
        assert e.cycle(online=lambda: True).lines[0].code == "probe_no_answer"
        e.clock.t += 86400 if i < 2 else 0  # a new day's page budget each time
    assert reasons(e)["down.example"][0] == "stopped"
    state["down"] = False
    e.clock.t += 3600
    assert e.cycle(online=lambda: True).lines == []  # a day has not passed since the stop
    e.clock.t += DAYS
    rep = e.cycle(online=lambda: True)
    assert [x.code for x in rep.lines] == ["ok"] and reasons(e)["down.example"][0] == "open"


def test_a_clock_that_jumped_during_a_failed_request_costs_its_site_nothing(home, policy):
    """Seen on 24 Nov: one stored request took 7,986,153 ms. A laptop suspended mid-request and woke with the answer lost."""
    holder = {}

    def suspend(request: httpx.Request) -> httpx.Response:
        holder["e"].clock.t += 7986.153  # the wall clock runs on while the machine sleeps
        raise httpx.ReadError("connection reset after wake")
    e = holder["e"] = Env(home, policy, {("jump.example", "*"): suspend})
    e.fr.offer("https://jump.example/")
    rep = e.cycle(online=lambda: True)
    assert rep.halted == CLOCK_JUMP and rep.lines == []
    assert reasons(e)["jump.example"][3] == 0  # no probe miss
    assert [r[0] for r in e.fr.conn.execute("SELECT status FROM explorer_frontier")] == ["queued"]
    assert json.loads((home / "explorer" / "halt-streak.json").read_text())["clock_jump"]["n"] == 1


def test_a_failed_request_in_an_ordinary_time_still_counts_against_its_site(home, policy):
    e = Env(home, policy, {("slow.example", "*"): flaky({"down": True})})
    e.fr.offer("https://slow.example/")
    rep = e.cycle(online=lambda: True)
    assert rep.halted is None and reasons(e)["slow.example"][3] == 1


def test_a_page_whose_host_did_not_answer_stays_queued_and_is_not_a_page_without_yield(home, policy):
    state = {"down": False}
    e = Env(home, policy, {("one.example", "*"): flaky(state)})
    e.fr.offer("https://one.example/")
    e.cycle(online=lambda: True)  # probed, read, in trial; /a is queued
    before = e.fr.conn.execute("SELECT since_useful FROM explorer_sites WHERE site='one.example'").fetchone()[0]
    state["down"] = True
    e.clock.t += 3600
    rep = e.cycle(online=lambda: True)
    assert [x.code for x in rep.lines] == ["ConnectTimeout"]
    assert e.fr.conn.execute("SELECT status FROM explorer_frontier WHERE url='https://one.example/a'").fetchone()[0] == "queued"
    assert e.fr.conn.execute("SELECT since_useful FROM explorer_sites WHERE site='one.example'").fetchone()[0] == before


def test_an_answer_ends_the_count_of_misses(home, policy):
    e = Env(home, policy, {})
    e.fr.offer("https://one.example/")
    e.fr.note_probe_miss("one.example", "ConnectTimeout")
    e.fr.note_probe_miss("one.example", "ConnectTimeout")
    e.fr.record("https://one.example/", status=200, body=b"<html>x</html>", outcome="ok", useful=True)
    assert e.fr.conn.execute("SELECT probe_misses FROM explorer_sites WHERE site='one.example'").fetchone()[0] == 0


class Boom(InProcess):
    def parse(self, *a):
        raise ZeroDivisionError


def _errors_env(home, policy):
    return Env(home, policy, {(f"{n}.example", "*"): site({"/": html(n)}) for n in ("a", "b", "c", "d", "e", "f", "g", "h", "i")})


def _cycle_of(e, names, sandbox):
    """One cycle over three fresh pages; a Boom sandbox makes all three fail with an exception of our own."""
    for n in names:
        e.fr.offer(f"https://{n}.example/")
    rep = e.cycle(sandbox=sandbox, online=lambda: True)
    e.clock.t += 3600
    return rep


def _streak(home) -> int:
    p = home / "explorer" / "halt-streak.json"
    return json.loads(p.read_text()).get("cycle_errors", {}).get("n", 0) if p.exists() else 0


def test_cycle_errors_is_an_environment_row_with_a_cap_of_three_and_cert_error_stays_safety():
    row = TABLE["cycle_errors"]
    assert row.cls == ENVIRONMENT and row.cap == 3 and row.backoff_s
    assert TABLE["cert_error"].cls == SAFETY


def test_three_halted_cycles_of_unexpected_errors_in_a_row_stop_the_explorer_for_alex(home, policy):
    e = _errors_env(home, policy)
    for count, names in ((1, "abc"), (2, "def")):
        rep = _cycle_of(e, names, Boom())
        assert rep.halted == TOO_MANY_ERRORS and rep.stopped_for_alex is None  # cycles 1 and 2: halted, no STOP file
        assert killswitch.read_stop(home) is None and _streak(home) == count
    rep = _cycle_of(e, "ghi", Boom())
    assert rep.halted == TOO_MANY_ERRORS and rep.stopped_for_alex and "cycle_errors: 3 runs in a row" in rep.stopped_for_alex
    note = killswitch.read_stop(home)
    assert note["by"] == "stopcodes" and stopcodes.stop_code(note) == "stopcodes" and classify("stopcodes").cls == SAFETY


def test_a_cycle_that_got_through_between_halts_starts_the_count_again(home, policy):
    e = _errors_env(home, policy)
    for names in ("abc", "def"):
        assert _cycle_of(e, names, Boom()).halted == TOO_MANY_ERRORS
    assert _streak(home) == 2
    assert _cycle_of(e, "g", InProcess()).halted is None  # an answered cycle
    assert _streak(home) == 0 and killswitch.read_stop(home) is None


def test_a_cycle_that_read_no_page_keeps_the_count(home, policy):
    """Alex, 2 Dec: only a cycle that read a page starts the count again; one with nothing to read keeps it."""
    e = _errors_env(home, policy)
    for names in ("abc", "def"):
        assert _cycle_of(e, names, Boom()).halted == TOO_MANY_ERRORS
    assert _cycle_of(e, "", InProcess()).halted is None  # an empty queue: no page read
    assert _streak(home) == 2
    assert _cycle_of(e, "ghi", Boom()).halted == TOO_MANY_ERRORS
    assert killswitch.read_stop(home) is not None


def test_the_count_after_an_answered_cycle_needs_three_halts_again(home):
    stopcodes.note_halt(home, "cycle_errors", 1000.0)
    stopcodes.note_halt(home, "cycle_errors", 1001.0)
    stopcodes.note_ok(home, "cycle_errors")
    assert stopcodes.note_halt(home, "cycle_errors", 1002.0) is None and stopcodes.note_halt(home, "cycle_errors", 1003.0) is None
    assert killswitch.read_stop(home) is None
    assert stopcodes.note_halt(home, "cycle_errors", 1004.0) and killswitch.read_stop(home) is not None


def test_an_offline_halt_leaves_no_stop_however_often_it_repeats(home, policy):
    e = Env(home, policy, {("new.example", "*"): no_network})
    e.fr.offer("https://new.example/")
    for _ in range(30):
        assert e.cycle(online=lambda: False).halted == OFFLINE
        e.clock.t += 3600
    assert killswitch.read_stop(home) is None and reasons(e)["new.example"][3] == 0
