# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Edge inputs to the explorer: odd encodings, corrupted files, extreme command-line numbers."""
from __future__ import annotations

import json
import random

import pytest

from ninshubur.__main__ import main
from ninshubur.config import load_config
from ninshubur.db import connect
from ninshubur.explorer import handoff, store, traps, tripwire
from ninshubur.explorer.cli import run_exit
from ninshubur.explorer.cycle import NO_BUDGET, CycleReport
from ninshubur.policy import check_url
from tests.conftest import NOW, write_config, write_profiles

BAD = "\ud800"  # a lone surrogate: valid in a JSON escape, not encodable as UTF-8


def line(**kw) -> bytes:
    r = {"v": 1, "id": "a", "type": "event", "name": "PyDay", "url": "https://one.example/e", "start": "2027-05-01", "end": "",
         "place": "", "org": "", "site": "one.example", "page": "https://one.example/p", "stage": "trial", "taint": [], "found_at": NOW}
    r.update(kw)
    return json.dumps(r).encode()


@pytest.fixture
def cli(home, capsys, monkeypatch):
    async def refuse(self, *a, **k):
        raise AssertionError("a CLI test tried to fetch")
    monkeypatch.setattr("ninshubur.explorer.gate.ExplorerGate.fetch", refuse)
    monkeypatch.setattr("ninshubur.explorer.gate.ExplorerGate.probe_soft404", refuse)
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    write_config(home, admit=False)
    write_profiles(home)

    def run(*argv):
        code = main(list(argv))
        out = capsys.readouterr()
        return code, out.out + out.err
    return run


def test_a_canonical_url_is_already_canonical():
    rnd = random.Random(23)
    parts = ["a", "A", "1", "/", "//", ";sid=", ";jsessionid=", "?", "&", "=", "%", "%2F", "+", " ", "é", "#"]
    for _ in range(4000):
        url = "https://ex.org/" + "".join(rnd.choice(parts) for _ in range(rnd.randint(0, 12)))
        if check_url(url) is None:
            once = traps.canonical(url)
            assert traps.canonical(once) == once, url


def test_the_readers_line_check_answers_any_value():
    values = [None, True, False, 0, -1, 10 ** 400, 1.5, float("nan"), float("inf"), "", " ", "x" * 5000, BAD, [], [1], [[]], {}, {"a": 1}]
    for key in ("v", "id", "type", "name", "url", "start", "end", "place", "org", "site", "page", "stage", "taint", "found_at"):
        for value in values:
            got, why = handoff.check_line(line(**{key: value}))
            assert (got is None) == bool(why), (key, value)


@pytest.mark.parametrize("bad", [{"id": "a" + BAD}, {"name": "n" + BAD}, {"url": "https://one.example/" + BAD},
                                 {"place": BAD}, {"page": "https://one.example/" + BAD}, {"taint": [BAD]}, {"published": BAD}])
def test_a_line_with_unencodable_text_is_refused_and_the_next_one_is_read(home, policy, bad):
    write_config(home)
    conn = connect(home)
    d = handoff.out_dir(home)
    d.mkdir(parents=True)
    (d / "2026-11-19.jsonl").write_bytes(line(**bad) + b"\n" + line(id="b", name="Good one") + b"\n")
    rep = handoff.read_inbox(conn, policy, load_config(home, policy=policy), home, now=lambda: NOW)
    assert rep.bad == 1 and rep.stored == 1


def test_a_url_with_bytes_that_are_not_utf8_is_refused_at_the_command_line(cli):
    code, out = cli("explore", "offer", "https://ex.org/?q=\udcff")
    said, why, address = out.split()[:3]
    assert (code, said, why) == (1, "refused:", "url_unparseable") and address.startswith("https://ex.org/?q=")


def test_a_candidate_url_that_cannot_be_stored_is_counted_as_refused(home):
    conn = store.connect(home)
    got = store.add_candidates(conn, [store.Candidate("https://ex.org/?q=" + BAD, "hn", "hn"), store.Candidate("https://ex.org/", "hn", "hn")], NOW)
    assert (got.new, got.refused) == (1, 1)


@pytest.mark.parametrize("days", ["1000000000000", "20000000"])
def test_yield_refuses_an_absurd_number_of_days(cli, days):
    cli("explore", "offer", "https://ex.org/a")
    code, out = cli("explore", "yield", "--days", days)
    assert code == 2 and "--days" in out


@pytest.mark.parametrize("note", ["[" * 4096, '{"by": "alex", "at": 1e300, "reason": "r"}', '{"by": "alex", "at": NaN, "reason": "r"}'])
def test_any_stop_file_stops_and_can_be_shown_and_resumed(cli, home, note):
    (home / "explorer").mkdir(exist_ok=True)
    (home / "explorer" / "STOP").write_text(note)
    code, out = cli("explore", "run")
    assert code == 2 and "explore resume" in out
    assert cli("explore", "status")[0] == 0
    assert cli("explore", "resume")[0] == 0 and not (home / "explorer" / "STOP").exists()


@pytest.mark.parametrize("at", ["NaN", "Infinity", "1e300"])
def test_yield_skips_a_handoff_line_with_an_impossible_time(cli, home, at):
    d = handoff.out_dir(home)
    d.mkdir(parents=True)
    (d / "2026-11-19.jsonl").write_text(f'{{"id": "a", "site": "s", "page": "p", "found_at": {at}}}\n')
    cli("explore", "offer", "https://ex.org/a")
    assert cli("explore", "yield")[0] == 0


def test_a_spent_byte_budget_is_waiting_not_a_failed_run():
    """The budget slides on by itself and the halt costs no request, so the timer's unit must not show failed."""
    assert run_exit(CycleReport(halted=NO_BUDGET)) == 0


def test_the_tripwire_counts_past_a_log_line_nested_too_deep_to_read(home):
    log = tripwire.log_path(home)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_bytes(b"[" * 100_000 + b"\n" + json.dumps({"at": NOW, "event": "ssrf_attempt", "via": "connect"}).encode() + b"\n")
    assert tripwire.count(home, now=NOW, window_s=100).n == 1
    assert tripwire.tripped_by(home, limit=3, window_s=100).error is None
