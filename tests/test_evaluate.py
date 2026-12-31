# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Evaluation: a rater is scored only on the evidence the person labelled, missing answers count against it, and the
numbers match ones worked out by hand (the textbook kappa table from test_stats, laid out as a 50-row sheet)."""
from __future__ import annotations

import json
import os

import pytest

from ninshubur import evaluate as E
from ninshubur import labelsheet as L
from ninshubur import stats as S
from ninshubur.analyze import qualify as Q
from ninshubur.db import connect
from tests.conftest import NOW
from tests.test_label_sheet import PROFILE, fill, subj
from tests.test_qualify import cli  # noqa: F401  (a fixture)

N = 50
# Person: fit on rows 1-25, no_fit on 26-50. Rater: fit/fit 20, fit/no_fit 5, no_fit/fit 10, no_fit/no_fit 15.
TRUTH = {i: ("fit" if i <= 25 else "no_fit") for i in range(1, N + 1)}
RATER = {i: ("fit" if i <= 20 or 26 <= i <= 35 else "no_fit") for i in range(1, N + 1)}


@pytest.fixture
def sheet(home):
    path, _ = L.write([subj(i, total=2) for i in range(1, N + 1)], PROFILE, home, sample=N, seed=7, now=NOW)
    fill(path, TRUTH, libreoffice=True)
    return path


def copy_with(home, sheet, labels: dict[int, str], name: str = "rater.csv", edit=None, **extra) -> object:
    """A filled copy of the sheet; ``extra`` sets the same columns on every row, ``edit(row)`` changes rows one by one."""
    p = home / "feeds" / name
    p.write_text(sheet.read_text(encoding="utf-8-sig"), encoding="utf-8")
    fill(p, labels, edit=edit or ((lambda r: r.update(extra)) if extra else None))
    return p


def store(conn, sheet_obj, answers: dict[int, tuple[str, str | None]], *, model="local-3b", slot="local", phash="p0",
          wrong_evidence: set[int] = frozenset()) -> None:
    cur = conn.execute("INSERT INTO llm_runs(task, profile, slot, model, prompt_hash, started_at) VALUES ('qualify','acme',?,?,?,?)",
                       (slot, model, phash, NOW))
    for r in sheet_obj.rows:
        if r.row not in answers:
            continue
        status, label = answers[r.row]
        conn.execute("""INSERT INTO qualifications(run_id, profile, subject_key, subject_name, model, prompt_hash, evidence_hash,
                        status, label, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                     (cur.lastrowid, "acme", r.subject.key, r.subject.name, model, phash,
                      "0" * 16 if r.row in wrong_evidence else r.subject.evidence_hash, status, label, NOW))


def test_a_rater_copy_scores_the_hand_worked_numbers(home, sheet):
    s = L.read_sheet(sheet)
    rep = E.evaluate(s, [E.sheet_rater(copy_with(home, sheet, RATER), s, "second")], reps=500, now=NOW)
    r = rep["raters"][0]
    assert (r["n"], r["agree"], r["answered"], r["failed"], r["missing"]) == (N, 35, N, 0, 0)
    assert r["kappa"] == pytest.approx(0.4) and r["agreement_ci"] == pytest.approx(S.wilson(35, 50))
    assert r["positive_precision"] == pytest.approx(20 / 30) and r["positive_recall"] == pytest.approx(20 / 25)
    # discordant on "fit": 10 said fit where the person did not, 5 missed: 2 * (C(15,0)+...+C(15,5)) / 2^15
    assert r["mcnemar_p"] == pytest.approx(2 * 4944 / 32768)
    assert r["confusion"] == {"fit": {"fit": 20, "no_fit": 5}, "no_fit": {"fit": 10, "no_fit": 15}}
    assert rep["baseline"]["agree"] == 25 and rep["sheet"]["totals_recorded"] is True
    assert "verdict" not in r  # a sheet copy is not a local model


def test_stored_answers_count_only_on_the_labelled_evidence(home, sheet):
    s = L.read_sheet(sheet)
    conn = connect(home)
    answers = {i: ("ok", TRUTH[i]) for i in range(1, N + 1)}
    answers[2] = ("failed", None)
    answers[3] = ("ok", "fit")  # stored twice below: the newest answer counts
    del answers[4]
    store(conn, s, answers, wrong_evidence={5})
    store(conn, s, {3: ("ok", "no_fit")})
    assert E.stored_pairs(conn, s) == [("local-3b", "p0")]
    r = E.stored_rater(conn, s, "local-3b", "p0")
    assert (r.failed, r.missing, r.local) == (1, 2, True)  # row 2 failed; rows 4 (never asked) and 5 (other evidence) missing
    assert r.labels[1] == r.labels[3] == r.labels[4] == E.FAILED and r.labels[2] == "no_fit"
    assert r.source == "run 1, 2"


def test_local_verdict_against_the_best_remote_rater(home, sheet):
    s = L.read_sheet(sheet)
    conn = connect(home)
    store(conn, s, {i: ("ok", TRUTH[i]) for i in range(1, N + 1)}, model="perfect")
    store(conn, s, {i: ("ok", TRUTH[i]) for i in range(1, N - 6)}, model="gappy")  # 7 rows unanswered
    raters = [E.stored_rater(conn, s, "perfect", "p0"), E.stored_rater(conn, s, "gappy", "p0"),
              E.sheet_rater(copy_with(home, sheet, RATER), s, "remote")]
    rep = E.evaluate(s, raters, reps=300, now=NOW)
    good, gappy, remote = rep["raters"]
    assert good["verdict"]["result"] == "non-inferior" and good["verdict"]["against"] == "remote"
    assert good["verdict"]["difference"] == pytest.approx(1 - 0.7)
    assert gappy["missing"] == 7 and gappy["verdict"]["result"] == "not shown non-inferior"
    md = E.render_markdown(rep)
    assert "| perfect | p0 |" in md and "non-inferior vs remote" in md and "(7 without a usable answer)" in md


def test_refusals(home, sheet):
    s = L.read_sheet(sheet)
    partial = copy_with(home, sheet, {1: "fit"}, name="partial.csv")
    (home / "feeds" / "partial.csv.meta.json").write_text(L.meta_path(sheet).read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(L.LabelSheetError, match="49 row"):
        E.evaluate(L.read_sheet(partial), [E.sheet_rater(sheet, s)], reps=10)
    mixed = home / "feeds" / "mixed.csv"
    mixed.write_text(sheet.read_text(encoding="utf-8-sig"), encoding="utf-8")
    fill(mixed, RATER, edit=lambda r: r.update(prompt_hash="aaa" if int(r["row"]) % 2 else "bbb"))
    with pytest.raises(L.LabelSheetError, match="mixes answers from 2 prompts"):
        E.sheet_rater(mixed, s)


def test_cli_scores_and_writes_a_private_report(cli, home, sheet):  # noqa: F811
    rater = copy_with(home, sheet, RATER)
    code, out = cli("evaluate", "--sheet", str(sheet), "--no-save")
    assert code == 2 and "nothing to score" in out
    code, out = cli("evaluate", "--sheet", str(sheet), "--model", "ghost")
    assert code == 2 and "no stored answers on this sheet's evidence for ghost" in out
    code, out = cli("evaluate", "--sheet", str(sheet), "--rater", f"{rater}=second", "--reps", "200", "--no-save")
    assert code == 0 and "| second | own | 50/50 | 35 (" in out and "| 0.40 (" in out
    assert not list((home / "feeds").glob("eval-*"))
    code, out = cli("evaluate", "--sheet", str(sheet), "--rater", f"{rater}=second", "--reps", "200", "--json")
    assert code == 0 and "report written" in out
    js, md = sorted((home / "feeds").glob("eval-acme-seed7-*"))
    assert (js.suffix, md.suffix) == (".json", ".md") and md.read_text(encoding="utf-8").startswith("# Evaluation: profile acme")
    if os.name == "posix":  # Windows has no owner-only mode bits to read back
        for p in (md, js):
            assert oct(os.stat(p).st_mode & 0o777) == "0o600"
    data = json.loads(js.read_text(encoding="utf-8"))
    assert data["raters"][0]["kappa"] == pytest.approx(0.4) and len(data["rows"]) == N


# A synthetic provider-facts file: one model with a long-context rate, one without, one with no price.
FACTS = {"$schema": "provider-facts.v1", "generatedAt": "2026-01-02", "providers": {"acmeai": {
    "sources": {"pricing": {"url": "https://example.test/pricing", "fetched": "2026-01-02"}},
    "models": {"acmeai/model-a-1.0": {"apiId": "model-a-1-0", "price": {
                   "input": 2.0, "output": 10.0, "longContext": {"threshold": 2000, "input": 4.0, "output": 15.0}}},
               "acmeai/model-b": {"apiId": "model-b", "price": {"input": 1.0, "output": 5.0}},
               "acmeai/unpriced": {"apiId": "unpriced"}}}}}


@pytest.fixture
def facts(home):
    p = home / "facts.json"
    p.write_text(json.dumps(FACTS), encoding="utf-8")
    return p


def tokens(r):
    """Rows 1-49: 1000 in, 100 out; row 50: 3000 in (over the 2000 long-context threshold), 100 out. Latency 1010..1500."""
    n = int(r["row"])
    r.update(model="model-a-1-0", input_tokens=str(3000 if n == 50 else 1000), output_tokens="100", latency_ms=str(1000 + 10 * n))


def test_f1_tokens_and_list_price_cost_by_hand(home, sheet, facts):
    s = L.read_sheet(sheet)
    rater = E.sheet_rater(copy_with(home, sheet, RATER, edit=tokens), s, "second")
    rep = E.evaluate(s, [rater], reps=500, now=NOW, prices=E.load_prices(facts))
    r = rep["raters"][0]
    # tp 20, fp 10, fn 5: F1 = 2*20 / (2*20 + 10 + 5) = 8/11; its interval is the same seeded bootstrap as kappa's
    assert r["positive_f1"] == pytest.approx(8 / 11)
    truth = [TRUTH[i] for i in range(1, N + 1)]
    assert r["positive_f1_ci"] == S.bootstrap(truth, rater.labels, S.f1_stat("fit"), reps=500)
    assert r["usage"] == {"model": "model-a-1-0", "rows": 50, "input_tokens": 49 * 1000 + 3000, "output_tokens": 5000}
    assert r["median_latency_ms"] == (1250 + 1260) / 2
    # 49 rows at (1000*2 + 100*10)/1e6 = 0.003 each = 0.147; row 50 at the long-context rates (3000*4 + 100*15)/1e6 = 0.0135
    c = r["cost"]
    assert (c["basis"], c["model"], c["long_context_rows"]) == ("list price", "acmeai/model-a-1.0", 1)
    assert c["usd"] == pytest.approx(0.1605) and c["per_company"] == pytest.approx(0.1605 / 50)
    assert c["per_true_yes"] == pytest.approx(0.1605 / 20)
    assert rep["prices"]["generatedAt"] == "2026-01-02" and rep["prices"]["sources"] == ["https://example.test/pricing"]
    assert "not what was paid" in rep["prices"]["note"]
    md = E.render_markdown(rep)
    assert "| 0.40 (" in md and "| 0.73 (" in md  # kappa, then F1 beside it
    assert "| second | model-a-1-0 | 50/50 | 52,000 | 5,000 | 1.3 s | $0.1605 | $0.0032 | $0.0080 |" in md
    assert "generatedAt 2026-01-02" in md and "list-price equivalents" in md and "electricity isn't counted" in md


def test_local_raters_cost_nothing_and_missing_counts_say_so(home, sheet, facts):
    s = L.read_sheet(sheet)
    conn = connect(home)
    store(conn, s, {i: ("ok", "no_fit") for i in range(1, N + 1)})  # a local model that never says fit
    conn.execute("UPDATE qualifications SET input_tokens = 800, output_tokens = 60, latency_ms = 4000 + id")
    raters = [E.stored_rater(conn, s, "local-3b", "p0"),
              E.sheet_rater(copy_with(home, sheet, RATER, name="plain.csv"), s, "plain"),
              E.sheet_rater(copy_with(home, sheet, RATER, name="b.csv", model="model-b", input_tokens="10",
                                      output_tokens="1"), s, "b"),
              E.sheet_rater(copy_with(home, sheet, RATER, name="u.csv", model="unpriced", input_tokens="10"), s, "u")]
    rep = E.evaluate(s, raters, reps=200, now=NOW, prices=E.load_prices(facts))
    local, plain, b, u = rep["raters"]
    assert local["positive_f1"] is None
    assert local["usage"] == {"model": "local-3b", "rows": 50, "input_tokens": 40000, "output_tokens": 3000}
    assert local["median_latency_ms"] == 4025.5 and local["answered_at"] == [E._iso(NOW)] * 2
    assert local["cost"] == {"basis": "local", "usd": 0.0, "per_company": 0.0, "per_true_yes": None,
                             "note": "run on this machine: 0 at list price; electricity isn't counted"}
    assert plain["usage"] is None and plain["cost"]["usd"] is None and plain["cost"]["note"] == "no token counts recorded"
    assert b["cost"]["usd"] == pytest.approx(50 * (10 * 1.0 + 1 * 5.0) / 1e6) and b["cost"]["long_context_rows"] == 0
    assert u["cost"]["usd"] is None and "has no price in facts.json" in u["cost"]["note"]
    md = E.render_markdown(rep)
    assert "| local-3b | p0 | 50/50 | 25 (" in md and "| – | – / 0% |" in md  # never said fit: no F1, no precision
    assert "| plain | – | not recorded | – | – | – | – | – | – |" in md
    assert "No cost for plain: no token counts recorded; u: model 'unpriced' has no price in facts.json." in md


def test_token_and_price_refusals(home, sheet, facts):
    s = L.read_sheet(sheet)
    bad = copy_with(home, sheet, RATER, name="bad.csv", input_tokens="12k")
    with pytest.raises(L.LabelSheetError, match=r"bad.csv row 1: input_tokens is '12k', not a whole number"):
        E.sheet_rater(bad, s)
    mixed = copy_with(home, sheet, RATER, name="mixed.csv", edit=lambda r: r.update(model="m1" if int(r["row"]) % 2 else "m2"))
    with pytest.raises(L.LabelSheetError, match=r"mixes answers from 2 models \(m1, m2\)"):
        E.sheet_rater(mixed, s)
    with pytest.raises(ValueError, match="cannot read the prices file"):
        E.load_prices(home / "absent.json")
    (home / "notfacts.json").write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ValueError, match='no "providers" object'):
        E.load_prices(home / "notfacts.json")
    broken = json.loads(json.dumps(FACTS))
    broken["providers"]["acmeai"]["models"]["acmeai/model-b"]["price"]["output"] = "5"
    (home / "broken.json").write_text(json.dumps(broken), encoding="utf-8")
    with pytest.raises(ValueError, match=r"models\['acmeai/model-b'\]\.price\.output is '5', not a number"):
        E.load_prices(home / "broken.json")
    idx = E.load_prices(facts)["models"]
    assert idx["model-a-1-0"] is idx["model-a-1.0"] is idx["acmeai/model-a-1.0"] and "unpriced" not in idx


def test_cli_prices_flag(cli, home, sheet, facts):  # noqa: F811
    rater = copy_with(home, sheet, RATER, edit=tokens)
    code, out = cli("evaluate", "--sheet", str(sheet), "--rater", f"{rater}=second", "--reps", "200", "--no-save")
    assert code == 0 and "| second | model-a-1-0 | 50/50 | 52,000 | 5,000 | 1.3 s | – | – | – |" in out
    assert "Cost: not computed; pass `--prices`" in out
    code, out = cli("evaluate", "--sheet", str(sheet), "--rater", f"{rater}=second", "--reps", "200", "--no-save",
                    "--prices", str(facts))
    assert code == 0 and "| $0.1605 | $0.0032 | $0.0080 |" in out and "generatedAt 2026-01-02" in out
    code, out = cli("evaluate", "--sheet", str(sheet), "--rater", f"{rater}=second", "--no-save",
                    "--prices", str(home / "absent.json"))
    assert code == 2 and "cannot evaluate: cannot read the prices file" in out


# -- ranking by fit ---------------------------------------------------------------------------------
# Person: fit on rows 1-25 (TRUTH). Fits: rows 1-10 and 26-30 tie at 90, rows 11-25 at 50, rows 31-50 at 10.
# The tie puts the 5 no_fit rows first, so the 25 fit rows sit at places 6..30: the j-th at place 5 + j.
FITS = {i: 90 if i <= 10 or 26 <= i <= 30 else 50 if i <= 25 else 10 for i in range(1, N + 1)}
HAND_AP = sum(j / (5 + j) for j in range(1, 26)) / 25


def test_a_copy_with_fit_scores_the_hand_worked_ranking(home, sheet):
    s = L.read_sheet(sheet)
    copy = copy_with(home, sheet, RATER, edit=lambda r: r.update(fit=str(FITS[int(r["row"])])))
    rep = E.evaluate(s, [E.sheet_rater(copy, s, "ranker")], reps=500, now=NOW)
    g = rep["raters"][0]["ranking"]
    assert (g["n"], g["positives"], g["without_fit"], g["top_rows"]) == (50, 25, 0, 10)
    assert g["ap"] == pytest.approx(HAND_AP) and g["random_ap"] == pytest.approx(S.expected_ap_random(50, 25))
    assert g["ap_ci"][0] < g["ap"] < g["ap_ci"][1]
    # top 10 rows: places 1-5 are the tied no_fit rows, 6-10 five fit rows: 5 of 25; a random order gets 10/50
    assert g["recall_top"] == pytest.approx(5 / 25) and g["recall_top_random"] == pytest.approx(0.2)
    md = E.render_markdown(rep)
    assert "## Ranking by fit" in md and f"| ranker | own | 50 | 25 | {HAND_AP:.2f} (" in md
    assert f"| {S.expected_ap_random(50, 25):.2f} | 20% of 25 (20%) | 0 |" in md and "top 10 rows" in md


def test_a_row_without_an_answer_ranks_last_and_a_bad_fit_is_refused(home, sheet):
    s = L.read_sheet(sheet)
    # row 1 (fit, scored 90 above) has no label now: its fit is not read and it ranks below row 50's 10
    labels = {**RATER, 1: ""}
    copy = copy_with(home, sheet, labels, edit=lambda r: r.update(fit=str(FITS[int(r["row"])])))
    g = E.evaluate(s, [E.sheet_rater(copy, s, "ranker")], reps=200, now=NOW)["raters"][0]["ranking"]
    # fit rows now: 9 at places 6..14 (j = 1..9), 15 at places 15..29 (j = 10..24), and row 1 at place 50 (j = 25)
    want = (sum(j / (5 + j) for j in range(1, 25)) + 25 / 50) / 25
    assert g["without_fit"] == 1 and g["ap"] == pytest.approx(want)
    bad = copy_with(home, sheet, RATER, name="bad.csv", edit=lambda r: r.update(fit="101" if r["row"] == "3" else "50"))
    with pytest.raises(L.LabelSheetError, match=r"row 3: fit is '101', not a whole number from 0 to 100"):
        E.sheet_rater(bad, s)


def test_a_rater_without_fit_has_no_ranking_and_the_report_says_nothing_about_it(home, sheet):
    s = L.read_sheet(sheet)
    rep = E.evaluate(s, [E.sheet_rater(copy_with(home, sheet, RATER), s, "second")], reps=200, now=NOW)
    assert rep["raters"][0]["ranking"] is None and "Ranking" not in E.render_markdown(rep)


def test_a_sheet_without_a_positive_row_has_no_ap_and_its_report_is_strict_json():
    g = E.ranking(["no_fit"] * 5, [10, 20, 30, None, 50], "fit", reps=200)
    assert (g["ap"], g["ap_ci"], g["random_ap"], g["recall_top"], g["without_fit"]) == (None, None, None, None, 1)
    assert json.loads(json.dumps(g, allow_nan=False))["ap_ci"] is None  # NaN would write a bare NaN token


def test_stored_fits_rank_and_a_database_from_before_fit_still_scores(home, sheet):
    s = L.read_sheet(sheet)
    conn = connect(home)
    store(conn, s, {i: ("ok", RATER[i]) for i in range(1, N + 1)}, model="opus", slot="router", phash="p0r")
    for r in s.rows:
        conn.execute("UPDATE qualifications SET fit=? WHERE subject_key=?", (FITS[r.row], r.subject.key))
    r = E.stored_rater(conn, s, "opus", "p0r")
    assert E.ranking([x.label for x in s.rows], r.fits, "fit", reps=200)["ap"] == pytest.approx(HAND_AP)
    conn.execute("ALTER TABLE qualifications DROP COLUMN fit")
    assert E.stored_rater(conn, s, "opus", "p0r").fits is None


def test_an_outage_does_not_turn_good_answers_into_the_models_mistakes(home, sheet):
    s = L.read_sheet(sheet)
    conn = connect(home)
    store(conn, s, {i: ("ok", TRUTH[i]) for i in range(1, N)})
    conn.execute("UPDATE qualifications SET attempts=1")
    store(conn, s, {i: ("failed", None) for i in range(1, N + 1)})  # asked again while the server was down
    conn.execute("UPDATE qualifications SET attempts=0, error='http_503' WHERE run_id=2")
    r = E.stored_rater(conn, s, "local-3b", "p0")
    assert (r.failed, r.missing) == (0, 1)  # row 50 never had a reply at all
    assert r.labels[:N - 1] == [TRUTH[i] for i in range(1, N)] and r.labels[-1] == E.FAILED
    shown = {x["subject_key"]: x["status"] for x in Q.latest(conn, "acme")}
    assert shown[s.rows[0].subject.key] == "ok" and shown[s.rows[-1].subject.key] == "failed"


def test_a_bad_reply_before_an_outage_still_counts_against_the_model(home, sheet):
    s = L.read_sheet(sheet)
    conn = connect(home)
    store(conn, s, {1: ("ok", TRUTH[1])})
    store(conn, s, {1: ("failed", None)})
    conn.execute("UPDATE qualifications SET attempts=1, error='http_503' WHERE run_id=2")  # one reply came, the retry did not
    assert E.stored_rater(conn, s, "local-3b", "p0").failed == 1


def test_a_model_that_never_answered_stays_local_and_is_nobodys_yardstick(home, sheet):
    s = L.read_sheet(sheet)
    conn = connect(home)
    store(conn, s, {i: ("ok", TRUTH[i]) for i in range(1, N + 1)}, model="local-real")
    for model, slot in (("local-down", "local"), ("remote-down", "router")):
        store(conn, s, {i: ("failed", None) for i in range(1, N + 1)}, model=model, slot=slot)
    conn.execute("UPDATE qualifications SET attempts=0, error='http_503' WHERE model!='local-real'")
    raters = [E.stored_rater(conn, s, m, "p0") for m in ("local-real", "local-down", "remote-down")]
    assert [r.local for r in raters] == [True, True, False]
    got = E.evaluate(s, raters, reps=200, now=NOW)["raters"]
    assert got[0]["verdict"] == {"against": None, "result": "no remote rater to compare with"}


def test_cli_output_name_with_a_dot_keeps_both_reports(cli, home, sheet):  # noqa: F811
    """``-o qwen-2.5`` wrote ``qwen-2.md``, and ``-o qwen-2.6`` then replaced it."""
    rater = copy_with(home, sheet, TRUTH)
    for name in ("qwen-2.5", "qwen-2.6", "plain.md"):
        code, out = cli("evaluate", "--sheet", str(sheet), "--rater", f"{rater}=second", "--reps", "200", "-o", str(home / "out" / name))
        assert code == 0, out
    assert sorted(p.name for p in (home / "out").iterdir()) == ["plain.json", "plain.md", "qwen-2.5.json", "qwen-2.5.md",
                                                                "qwen-2.6.json", "qwen-2.6.md"]


@pytest.mark.parametrize(("names", "said"), [(("same", "same"), 'two raters are called "same"'), (("truth",), 'a rater can\'t be called "truth"'),
                                             (("row",), 'a rater can\'t be called "row"'), (("subject",), 'a rater can\'t be called "subject"')])
def test_cli_refuses_rater_names_that_would_overwrite_a_column(cli, home, sheet, names, said):  # noqa: F811
    """Two raters of one name were one column, and one called "truth" replaced the person's labels."""
    args = []
    for i, name in enumerate(names):
        args += ["--rater", f"{copy_with(home, sheet, RATER, name=f'r{i}.csv')}={name}"]
    code, out = cli("evaluate", "--sheet", str(sheet), "--reps", "200", "--no-save", *args)
    assert code == 2 and out.startswith("cannot evaluate: ") and said in out and out.count("\n") == 1, out


def test_cost_per_company_is_left_out_when_answered_rows_have_no_token_counts(home, sheet, facts):  # noqa: F811
    """The cost of 2 counted rows was divided by 50 answers and called the cost per company."""
    def two(r):
        r.update(model="model-a-1-0", **({"input_tokens": "1000", "output_tokens": "100"} if int(r["row"]) <= 2 else {}))

    s = L.read_sheet(sheet)
    rep = E.evaluate(s, [E.sheet_rater(copy_with(home, sheet, RATER, edit=two), s, "second")], reps=50, now=NOW, prices=E.load_prices(facts))
    c = rep["raters"][0]["cost"]
    assert c["usd"] == pytest.approx(2 * 0.003) and c["per_company"] is None and c["per_true_yes"] is None
    assert c["note"] == "token counts on 2 of 50 answered rows, so no cost per company"
    md = E.render_markdown(rep)
    assert "| $0.0060 | – | – |" in md and "second: token counts on 2 of 50 answered rows" in md and "No cost for" not in md


def test_json_stays_valid_when_a_number_cannot_be_computed(home, sheet):  # noqa: F811
    """A rater who says the one label of a sheet every time has no kappa: it was written as ``NaN``, which is not JSON."""
    one = {i: "no_fit" for i in range(1, N + 1)}
    fill(sheet, one)
    s = L.read_sheet(sheet)
    rep = E.evaluate(s, [E.sheet_rater(copy_with(home, sheet, one), s, "second")], reps=50, now=NOW)

    def refuse(name):
        raise ValueError(name)

    out = json.loads(E.to_json(rep), parse_constant=refuse)
    assert out["raters"][0]["kappa"] is None and out["raters"][0]["kappa_ci"] == [None, None]
    assert "nan" not in E.render_markdown(rep).lower().split() and "nan–nan" not in E.render_markdown(rep)


def test_a_short_model_name_two_providers_price_differently_takes_neither_price(home, sheet):  # noqa: F811
    two = {"providers": {p: {"models": {f"{p}/m-1": {"price": {"input": v, "output": v}}}} for p, v in (("a", 9.0), ("b", 1.0))}}
    path = home / "facts.json"
    path.write_text(json.dumps(two), encoding="utf-8")
    prices = E.load_prices(path)
    assert prices["models"]["a/m-1"]["price"]["input"] == 9.0 and "m-1" not in prices["models"]
    s = L.read_sheet(sheet)
    named = E.sheet_rater(copy_with(home, sheet, RATER, edit=lambda r: r.update(model="m-1", input_tokens="1", output_tokens="1")), s, "second")
    note = E.evaluate(s, [named], reps=50, now=NOW, prices=prices)["raters"][0]["cost"]["note"]
    assert note == "two prices in facts.json go by 'm-1'; write the model as provider/name"
