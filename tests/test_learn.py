# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The learning loop proposes and never applies. Proposals come only from the feedback table, stay inside each key's bounds
and within 25% of the current value, need 5 decisions, never name a guardrail key, and the command writes nothing."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ninshubur import learn
from ninshubur import settings as S
from ninshubur.db import connect
from ninshubur.feedback import Feedback
from tests.conftest import NOW, write_config

DAY = 86400.0


def tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class Desk:
    """A data dir with suggestions and the decisions a person recorded on them through feedback.py, as the CLI does."""

    def __init__(self, home: Path):
        self.home = home
        self.conn = connect(home)
        self.t = NOW - 30 * DAY
        self.fb = Feedback(self.conn, [], now=self.tick)
        self.n = 0

    def tick(self) -> float:
        self.t += 60
        return self.t

    def suggestion(self, kind: str) -> int:
        self.n += 1
        cur = self.conn.execute(
            """INSERT INTO suggestions(fingerprint, kind, profile, title, steps, reasons, evidence, confidence, est_value, est_cost,
               expires_at, status, created_at, updated_at) VALUES (?, ?, 'p', 't', '[]', '[]', '[]', 0.5, 10, 5, ?, 'new', ?, ?)""",
            (f"fp-{self.n}", kind, NOW + 30 * DAY, self.t, self.t))
        return int(cur.lastrowid)

    def accepted(self, kind: str, k: int = 1) -> None:
        for _ in range(k):
            self.fb.accept(self.suggestion(kind))

    def dismissed(self, kind: str, k: int = 1) -> None:
        for _ in range(k):
            self.fb.dismiss(self.suggestion(kind))

    def done(self, kind: str, outcome: str, minutes: int | None = None, k: int = 1) -> None:
        for _ in range(k):
            sid = self.suggestion(kind)
            self.fb.accept(sid)
            self.fb.done(sid, outcome, minutes)

    def report(self) -> dict[str, learn.Proposal]:
        self.conn.commit()
        return {p.key: p for p in learn.report(self.home).proposals}

    def close(self) -> None:
        self.conn.commit()
        self.conn.close()


@pytest.fixture
def desk(home):
    write_config(home, sources={})
    d = Desk(home)
    yield d
    d.conn.close()


# --- what may be proposed ------------------------------------------------------------------------
def test_only_base_values_and_minutes_are_candidates_and_never_a_guardrail_key():
    keys = [s.key for s in learn.candidates()]
    assert keys and all(k in S.REGISTRY for k in keys)
    assert all(k.startswith(("base_value_usd.", "costs.minutes.")) for k in keys)
    assert {f"base_value_usd.{k}" for k in ("cfp_submit", "tool_outage")} <= set(keys)
    assert not any(k.startswith(("budgets.", "corroboration", "costs.travel", "llm", "sources", "scheduler", "sinks")) for k in keys)
    leaves = set(S.flatten(S.DEFAULTS))
    guardrail = leaves - set(S.REGISTRY)
    assert not set(keys) & guardrail


def test_every_proposal_names_a_candidate_even_for_kinds_with_no_key(desk):
    desk.accepted("a_kind_no_setting_knows", 8)   # decisions on a kind without a key: nothing to propose for it
    desk.accepted("cfp_submit", 8)
    got = desk.report()
    assert set(got) == {s.key for s in learn.candidates()}
    assert not any("a_kind_no_setting_knows" in k for k in got)


# --- the step clamp, the bounds, the minimum --------------------------------------------------------
def test_all_accepted_moves_up_by_the_step_and_no_further(desk):
    desk.accepted("cfp_submit", 6)                 # default 800; every vote yes: x2, held to +25%
    p = desk.report()["base_value_usd.cfp_submit"]
    assert p.status == "proposal" and p.current == 800 and p.proposed == 1000
    assert p.counts == {"decided": 6, "accepted": 6, "dismissed": 0, "done": 0, "won": 0, "yes_votes": 6, "votes": 6}
    assert "held to 25% by the step limit" in p.why and "6 of 6 votes yes (100%)" in p.why
    assert p.preview == "ninshubur settings preview base_value_usd.cfp_submit=1000"


def test_all_dismissed_moves_down_by_the_step_and_no_further(desk):
    desk.dismissed("tool_outage", 5)               # default 50 -> at most -25%: 37.5 rounds inside the step to 38
    p = desk.report()["base_value_usd.tool_outage"]
    assert p.status == "proposal" and p.proposed == 38 and p.target == 0


def test_a_mixed_record_moves_in_proportion_inside_the_step(desk):
    desk.accepted("cfp_submit", 72)
    desk.dismissed("cfp_submit", 48)               # 72 of 120 yes (60%, interval 51%-69%): x1.2
    p = desk.report()["base_value_usd.cfp_submit"]
    assert p.proposed == 960 and "x1.20" in p.why and "step limit" not in p.why


def test_wins_and_losses_cast_a_second_vote(desk):
    desk.done("service_request_lead", "won", k=6)
    desk.done("service_request_lead", "lost", k=6)  # 12 yes of 12 accepts + 6 yes of 12 outcomes = 18 of 24: x1.5
    p = desk.report()["base_value_usd.service_request_lead"]
    assert p.counts["yes_votes"] == 18 and p.counts["votes"] == 24 and p.counts["won"] == 6
    assert p.proposed == 500                         # 400 x 1.5 = 600, held to +25%


def test_the_latest_decision_on_a_suggestion_is_the_one_counted(desk):
    for _ in range(5):
        sid = desk.suggestion("outreach_window")
        desk.fb.accept(sid)
        desk.fb.dismiss(sid)                       # accepted, then dismissed: a dismissal
    p = desk.report()["base_value_usd.outreach_window"]
    assert p.counts["accepted"] == 0 and p.counts["dismissed"] == 5 and p.proposed == 150


def test_a_value_proposal_stays_inside_the_bounds(desk, home):
    write_config(home, sources={}, extra={"base_value_usd": {"cfp_submit": 99_000}})
    desk.accepted("cfp_submit", 5)
    p = desk.report()["base_value_usd.cfp_submit"]
    assert p.proposed == S.USD_MAX and "held to the setting's bounds" in p.why


def test_fewer_than_five_decisions_get_no_number(desk):
    desk.accepted("cfp_submit", 4)
    p = desk.report()["base_value_usd.cfp_submit"]
    assert p.status == "too_few" and p.proposed is None and p.preview is None and p.target is None
    assert p.why == "not enough decisions yet (4 of 5)"


def test_an_even_record_fails_the_evidence_check(desk):
    desk.accepted("conference_prospecting", 5)
    desk.dismissed("conference_prospecting", 5)
    p = desk.report()["base_value_usd.conference_prospecting"]
    assert p.status == "unclear" and p.proposed is None and p.preview is None and p.target is None
    assert p.why.endswith("5 of 10 votes yes (50%), 95% interval 24%–76%: not enough evidence to move it (the interval holds 50%)")


# The evidence check: a base value moves only when the 95% Wilson interval of the yes share leaves out one half.
# (yes, no) just inside the rule (a proposal) and just outside it (unclear), at 5, 10 and 20 votes.
@pytest.mark.parametrize(("yes", "no", "status", "interval"), [
    (5, 0, "proposal", "57%–100%"), (4, 1, "unclear", "38%–96%"),
    (0, 5, "proposal", "0%–43%"), (1, 4, "unclear", "4%–62%"),
    (9, 1, "proposal", "60%–98%"), (8, 2, "unclear", "49%–94%"),
    (15, 5, "proposal", "53%–89%"), (14, 6, "unclear", "48%–85%"),
])
def test_the_evidence_check_at_its_boundaries(desk, yes, no, status, interval):
    desk.accepted("cfp_submit", yes)
    desk.dismissed("cfp_submit", no)
    p = desk.report()["base_value_usd.cfp_submit"]
    assert p.status == status and f"{yes} of {yes + no} votes yes" in p.why and f"95% interval {interval}" in p.why
    assert (p.proposed is not None) == (status == "proposal")
    assert ("not enough evidence" in p.why) == (status == "unclear")
    lo, hi = p.interval
    assert (lo > 0.5 or hi < 0.5) == (status == "proposal")


def test_a_record_that_fails_the_evidence_check_says_why_in_the_summary(desk, cli):
    desk.accepted("cfp_submit", 4)
    desk.dismissed("cfp_submit", 1)
    desk.close()
    code, out, err = cli("settings", "propose")
    assert code == 0, err
    assert "4 of 5 votes yes (80%), 95% interval 38%–96%: not enough evidence" in out
    assert "and a base value a yes share whose 95% interval leaves out 50%" in out


# --- minutes ------------------------------------------------------------------------------------------
def test_minutes_follow_the_median_of_logged_minutes(desk):
    for m in (100, 110, 90, 95, 105):
        desk.done("cfp_submit", "none", m)         # default 120, median 100, inside the step
    desk.done("cfp_submit", "none", None)          # no minutes logged: not counted
    p = desk.report()["costs.minutes.cfp_submit"]
    assert p.status == "proposal" and p.proposed == 100 and p.counts == {"done_with_minutes": 5, "median": 100}
    assert p.preview == "ninshubur settings preview costs.minutes.cfp_submit=100"


def test_minutes_are_clamped_to_the_step(desk):
    for m in (5, 6, 7, 8, 9):
        desk.done("cfp_submit", "won", m)          # median 7, but at most -25% from 120: 90
    p = desk.report()["costs.minutes.cfp_submit"]
    assert p.proposed == 90 and p.target == 7 and "step limit" in p.why


def test_minutes_with_too_few_logs_say_so(desk):
    desk.done("cfp_submit", "none", 30, k=2)
    desk.accepted("cfp_submit", 5)
    p = desk.report()["costs.minutes.cfp_submit"]
    assert p.status == "too_few" and p.why == "not enough decisions yet (2 of 5 done with minutes logged)"


def test_a_zero_default_cannot_be_stepped_and_says_so(desk):
    desk.done("tool_outage", "none", 30, k=5)      # costs.minutes.tool_outage defaults to 0; 25% of 0 is 0
    p = desk.report()["costs.minutes.tool_outage"]
    assert p.status == "held" and p.proposed is None and "set it by hand" in p.why


def test_a_current_value_that_is_not_a_number_is_named_not_guessed(home):
    layers = S.read_layers(home)
    layers.effective["base_value_usd.cfp_submit"] = "lots"
    ds = [learn.Decision(i, "cfp_submit", NOW + i, "accepted") for i in range(5)]
    p = {p.key: p for p in learn.propose(layers, ds, [])}["base_value_usd.cfp_submit"]
    assert p.status == "unreadable" and p.proposed is None and "'lots'" in p.why


# --- rounds -----------------------------------------------------------------------------------------
def test_decisions_before_the_last_change_by_settings_do_not_count_again(desk, home):
    desk.accepted("cfp_submit", 6)
    desk.conn.commit()
    out = S.apply_core(home, ["base_value_usd.cfp_submit=1000"], "", write=True, now=desk.t + 3600)
    assert out.record and out.record["id"] == 1
    p = desk.report()["base_value_usd.cfp_submit"]
    assert p.current == 1000 and p.source == "overlay" and p.status == "too_few"
    assert p.why.startswith("not enough decisions yet (0 of 5 since apply #1 (")
    desk.t += 7200
    desk.accepted("cfp_submit", 5)                 # a new round: 5 new decisions move it from 1000
    p = desk.report()["base_value_usd.cfp_submit"]
    assert p.proposed == 1250 and p.since.startswith("apply #1")


# --- sources of truth -------------------------------------------------------------------------------
def test_only_the_feedback_table_counts_not_the_calibration_counters(desk):
    desk.accepted("cfp_submit", 9)
    desk.dismissed("cfp_submit", 1)                # 9 of 10: passes the evidence check
    before = desk.report()["base_value_usd.cfp_submit"]
    desk.conn.execute("UPDATE calibration SET accepted=500, won=500, multiplier=9 WHERE kind='cfp_submit'")
    desk.conn.execute("UPDATE suggestions SET est_value=99999, confidence=1.0")
    after = desk.report()["base_value_usd.cfp_submit"]
    assert before.to_json() == after.to_json() and before.proposed == 1000


def test_a_forgotten_suggestion_leaves_its_decisions_out(desk):
    desk.accepted("cfp_submit", 5)
    desk.conn.execute("DELETE FROM suggestions WHERE id=1")
    assert desk.report()["base_value_usd.cfp_submit"].counts["decided"] == 4


# --- the command ------------------------------------------------------------------------------------
@pytest.fixture
def cli(capsys, monkeypatch):
    from ninshubur.__main__ import main
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)

    def call(*args: str) -> tuple[int, str, str]:
        code = main(list(args))
        out = capsys.readouterr()
        return code, out.out, out.err
    return call


def test_propose_prints_evidence_and_the_preview_line_and_writes_nothing(desk, home, cli):
    desk.accepted("cfp_submit", 6)
    desk.dismissed("tool_outage", 2)
    S.apply_core(home, ["budgets.hourly_rate_usd=70"], "", write=True, now=NOW)   # an overlay and an audit log exist
    desk.close()
    before = tree(home)
    code, out, err = cli("settings", "propose")
    assert code == 0, err
    assert tree(home) == before                                         # names, sizes, contents, settings.yaml: unchanged
    assert "nothing is written" in out
    assert "base_value_usd.cfp_submit  800 (default)  ->  1000" in out
    assert "6 decided: 6 accepted or done, 0 dismissed; 0 done, 0 won; 6 of 6 votes yes (100%)" in out
    assert "preview: ninshubur settings preview base_value_usd.cfp_submit=1000" in out
    assert "base_value_usd.tool_outage  50 (default)\n    not enough decisions yet (2 of 5)" in out
    assert "have no decisions yet:" in out and "1 proposal(s)" in out
    assert "budgets.hourly_rate_usd" not in out
    # the line it prints is the existing preview flow, and it passes there
    code, out, err = cli("settings", "preview", "base_value_usd.cfp_submit=1000")
    assert code == 0 and "800 (default)  ->  1000" in out, err
    assert tree(home) == before


def test_propose_json_lists_every_candidate(desk, home, cli):
    desk.accepted("cfp_submit", 6)
    desk.close()
    code, out, _ = cli("settings", "propose", "--json")
    data = json.loads(out)
    assert code == 0 and data["problem"] is None and data["decisions"] == 6
    assert data["method"] == {"step": 0.25, "min_decisions": 5, "evidence": "wilson95_excludes_half", "source": "feedback"}
    keys = {k["key"]: k for k in data["keys"]}
    assert set(keys) == {s.key for s in learn.candidates()}
    assert keys["base_value_usd.cfp_submit"]["proposed"] == 1000 and keys["base_value_usd.cfp_submit"]["bounds"] == [0, S.USD_MAX]


def test_propose_without_a_database_says_so_and_creates_none(home, cli):
    write_config(home, sources={})
    before = tree(home)
    code, out, _ = cli("settings", "propose")
    assert code == 0 and "no database yet" in out and "0 proposals: a key needs 5 decisions" in out
    assert tree(home) == before and not (home / "ninshubur.db").exists()


def test_propose_reports_an_unreadable_database_plainly(home, cli):
    write_config(home, sources={})
    (home / "ninshubur.db").write_bytes(b"not a database at all")
    before = tree(home)
    code, out, _ = cli("settings", "propose")
    assert code == 1 and "cannot be read" in out and "0 proposals:" in out
    assert tree(home) == before


def test_a_half_minute_median_rounds_up_as_a_person_would(desk):
    for m in (9, 10, 11, 12, 10, 11):
        desk.done("service_request_lead", "none", m)   # default 10; median 10.5 -> 11 (Python's round() would give 10)
    p = desk.report()["costs.minutes.service_request_lead"]
    assert p.counts["median"] == 10.5 and p.status == "proposal" and p.proposed == 11


def test_a_target_that_only_rounds_to_the_current_value_says_so(desk):
    for m in (120, 120, 120, 121, 121, 121, 120, 120, 120, 121):
        desk.done("cfp_submit", "none", m)             # default 120; median 120 exactly
    assert desk.report()["costs.minutes.cfp_submit"].why.endswith("the current value already matches")
    desk.done("cfp_submit", "none", 121)
    desk.done("cfp_submit", "none", 121)
    desk.done("cfp_submit", "none", 121)               # median 120.5 -> 121: a proposal, inside the step
    assert desk.report()["costs.minutes.cfp_submit"].proposed == 121


def test_decisions_on_a_kind_no_setting_covers_are_named_not_silently_dropped(desk, cli):
    desk.accepted("conference_trip", 2)                # an older kind with no base value or minutes key
    desk.close()
    code, out, err = cli("settings", "propose")
    assert code == 0, err
    assert "decided on kinds no setting covers, so not counted: conference_trip 2" in out
    assert "0 proposals: a key needs 5 decisions (accept, dismiss, done) before a number is proposed." in out
    code, out, err = cli("settings", "propose", "--json")
    assert json.loads(out)["uncovered"] == {"conference_trip": 2}


# --- corrections --------------------------------------------------------------------------------------
def test_with_the_clock_set_back_the_decision_made_last_still_counts(desk):
    sids = [desk.suggestion("service_request_lead") for _ in range(6)]
    for sid in sids:
        desk.fb.accept(sid)
    desk.t -= 3600                                  # the clock goes back an hour, then the person changes their mind
    for sid in sids:
        desk.fb.dismiss(sid)
    p = desk.report()["base_value_usd.service_request_lead"]
    assert (p.counts["accepted"], p.counts["dismissed"]) == (0, 6) and p.proposed < p.current


def test_a_decision_taken_back_before_the_last_change_of_the_setting_by_a_wrong_clock_does_not_count_as_a_yes(desk):
    sid = desk.suggestion("service_request_lead")
    desk.fb.accept(sid)
    at = desk.t - 1800                              # the setting was changed half an hour before the accept
    desk.t -= 3600
    desk.fb.dismiss(sid)
    key = "base_value_usd.service_request_lead"
    layers = S.read_layers(desk.home)
    p = learn.propose_one(S.REGISTRY[key], layers, learn.decisions_from(desk.conn), {key: (at, "apply #1")})
    assert p.counts["accepted"] == 0


def test_a_corrected_done_counts_its_minutes_once(desk):
    sids = [desk.suggestion("cfp_submit") for _ in range(5)]
    for sid in sids[:3]:
        for minutes in (100, 10):                   # 100 by mistake, then accepted again and corrected
            desk.fb.accept(sid)
            desk.fb.done(sid, "won", minutes)
    p = desk.report()["costs.minutes.cfp_submit"]
    assert p.status == "too_few" and p.counts == {"done_with_minutes": 3}
    for sid in sids[3:]:
        desk.fb.done(sid, "won", 10)
    desk.fb.accept(sids[0])
    assert desk.report()["costs.minutes.cfp_submit"].counts == {"done_with_minutes": 4}   # open again: not done now
    desk.fb.done(sids[0], "lost")                   # only the outcome is corrected: its minutes stay
    p = desk.report()["costs.minutes.cfp_submit"]
    assert p.counts == {"done_with_minutes": 5, "median": 10}
