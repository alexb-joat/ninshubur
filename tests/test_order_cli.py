# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur order`` (ninshubur/ordercli.py): the verbs new, edit, preview, apply, pause, resume, list, log and undo, driven through the
real parser in a temporary data folder. Every write leaves one audit line and ``undo`` puts the earlier file back."""
from __future__ import annotations

import json
import os
import random
from pathlib import Path

import pytest

from ninshubur import ordercli, orders
from ninshubur.__main__ import main
from ninshubur.explorer import frontier, store
from tests.conftest import NOW
from tests.test_orders import COURSES


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(ordercli, "_now", lambda: NOW)


@pytest.fixture
def run(capsys):
    def go(*argv: str) -> tuple[int, str, str]:
        code = main(["order", *argv])
        cap = capsys.readouterr()
        return code, cap.out, cap.err
    return go


def put(home: Path, text: str = COURSES, name: str = "courses-ml") -> Path:
    p = home / "orders" / f"{name}.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def audit(home: Path) -> list[dict]:
    return orders.read_audit(home)


def tree(home: Path) -> set[str]:
    return {str(p.relative_to(home)) for p in home.rglob("*")}


def test_the_whole_life_of_an_order_in_a_temp_data_folder(home, run):
    code, out, _ = run("new", "demo-order", "--title", "Demo", "--question", "What is on the demo pages?")
    assert code == 0 and "demo-order is draft" in out and (home / "orders" / "demo-order.yaml").is_file()
    code, out, _ = run("edit", "demo-order", "where.sites=learn.alder.example,courses.birchwood.example", "much.pages_per_day=30")
    assert code == 0 and "+  sites: [learn.alder.example, courses.birchwood.example]" in out
    code, out, _ = run("preview", "demo-order")
    assert code == 0 and "writes: 1 file, 1 schema, 2 URLs queued on 2 sites" in out
    code, out, _ = run("apply", "demo-order", "--yes", "--note", "first run")
    assert code == 0 and "demo-order is running" in out
    assert orders.load(home, "demo-order").state == "running"
    code, out, _ = run("pause", "demo-order")
    assert code == 0 and orders.load(home, "demo-order").state == "paused"
    code, out, _ = run("resume", "demo-order")
    assert code == 0 and orders.load(home, "demo-order").state == "running"
    code, out, _ = run("list")
    assert code == 0 and out.startswith("running  demo-order") and "pages 0/30" in out and "no history (0 pages" in out
    code, out, _ = run("log")
    assert [r["event"] for r in audit(home)] == ["apply"] * 5
    assert [r.get("note") for r in audit(home)] == ["new", "edit", "first run", "pause", "resume"]
    assert out.count("\n") == 5                       # one line a change
    code, out, _ = run("undo")
    assert code == 0 and orders.load(home, "demo-order").state == "paused"


def test_preview_prints_the_exact_writes_and_writes_nothing(home, run):
    put(home)
    before = tree(home)
    code, out, _ = run("preview", "courses-ml")
    assert code == 0
    assert "writes: 1 file, 1 schema, 2 URLs queued on 2 sites" in out
    assert "url: https://learn.alder.example/  queued" in out and "url: https://courses.birchwood.example/  queued" in out
    assert "schema: order.courses-ml.v1" in out and "pages a day: 10 at first, up to 40 once its sites are admitted (limited by sites)" in out
    assert "records a day: no history (0 pages read for this order; the first 20 pages measure it)" in out
    assert "what an order cannot do:" in out and "admits nothing" in out
    assert tree(home) == before and not (home / "explorer").exists() and not (home / "logs" / "orders.jsonl").exists()


def test_the_spec_example_previews_and_an_edit_that_would_not_fit_one_hand_off_line_is_refused_in_one_line(home, run):
    put(home)
    code, out, _ = run("preview", "courses-ml")
    assert code == 0 and "warning" not in out and "refused" not in out
    before = tree(home)
    code, out, err = run("edit", "courses-ml", "fields.tags={type: list_str, max_items: 20, max: 200}")
    assert code != 0 and tree(home) == before
    text = out + err
    assert "the declared fields can take up to" in text and "that fit" in text and "shrink" in text


def test_preview_counts_a_url_the_frontier_already_holds_as_not_queued(home, run, policy):
    put(home)
    conn = store.connect(home)
    frontier.Frontier(conn, policy, home, now=lambda: NOW).offer("https://learn.alder.example/")
    conn.close()
    code, out, _ = run("preview", "courses-ml", "--json")
    facts = json.loads(out)
    assert facts["writes"] == "1 file, 1 schema, 1 URL queued on 1 site"
    assert [(u["queued"], u["code"]) for u in facts["urls"]] == [(False, "already_known"), (True, None)]
    assert facts["counts"] == {"files": 1, "schemas": 1, "urls": 1, "sites": 1}


def test_every_verb_takes_json_and_says_what_the_text_says(home, run):
    code, out, _ = run("new", "json-order", "--json")
    new = json.loads(out)
    assert code == 0 and new["ok"] and new["written"] and new["state"] == "draft" and new["change"] == 1
    for argv in (["edit", "json-order", "much.pages_per_day=25"], ["apply", "json-order", "--yes"], ["pause", "json-order"],
                 ["resume", "json-order"]):
        code, out, _ = run(*argv, "--json")
        j = json.loads(out)
        assert code == 0 and j["ok"] and j["order"] == "json-order" and j["written"]
    assert [json.loads(run(*a, "--json")[1]) for a in (["list"], ["log"])][0]["orders"][0]["pages_quota"] == 25
    assert len(json.loads(run("log", "--json")[1])["log"]) == 5
    code, out, _ = run("undo", "--json")
    assert code == 0 and json.loads(out)["undoes"] == 5
    code, out, err = run("apply", "json-order", "--json")                     # no --yes: refused, as JSON, on stdout
    assert code == 2 and json.loads(out) == {"ok": False, "error": json.loads(out)["error"]} and "--yes" in json.loads(out)["error"]


def test_each_write_leaves_one_audit_line_and_undo_puts_the_earlier_file_back(home, run):
    p = put(home)
    original = p.read_bytes()
    lines = []
    for argv in (["edit", "courses-ml", "much.pages_per_day=10"], ["apply", "courses-ml", "--yes"], ["pause", "courses-ml"]):
        assert run(*argv)[0] == 0
        lines.append(len(audit(home)))
    assert lines == [1, 2, 3]                                      # one line each, never two
    assert all(set(r) >= {"id", "ts", "event", "order", "file", "before", "after"} for r in audit(home))
    backups = sorted(os.listdir(home / "backups" / "orders"))
    assert backups == ["1.yaml", "2.yaml", "3.yaml"]
    for _ in range(3):
        assert run("undo")[0] == 0
    assert p.read_bytes() == original                              # three undos, back to the file as it was
    assert len(audit(home)) == 6
    code, _, err = run("undo")
    assert code == 2 and "nothing to undo" in err


def test_undo_dry_run_shows_the_diff_and_writes_nothing(home, run):
    put(home)
    run("pause", "courses-ml")   # a draft cannot be paused
    run("edit", "courses-ml", "much.pages_per_day=10")
    code, out, _ = run("undo", "--dry-run")
    assert code == 0 and "nothing is written" in out and "pages_per_day: 40" in out
    assert len(audit(home)) == 1 and "pages_per_day: 10" in (home / "orders" / "courses-ml.yaml").read_text()


def test_a_running_order_is_edited_only_with_yes(home, run):
    put(home)
    assert run("apply", "courses-ml", "--yes")[0] == 0
    n = len(audit(home))
    code, out, _ = run("edit", "courses-ml", "much.pages_per_day=12")
    assert code == 2 and "nothing is written without --yes" in out and "+  pages_per_day: 12" in out
    assert len(audit(home)) == n and orders.load(home, "courses-ml").much["pages_per_day"] == 40
    code, _, _ = run("edit", "courses-ml", "much.pages_per_day=12", "--yes")
    assert code == 0 and orders.load(home, "courses-ml").much["pages_per_day"] == 12 and orders.load(home, "courses-ml").state == "running"


@pytest.mark.parametrize("argv, words", [
    (["much.pages_per_day=100000"], "much.pages_per_day must be a whole number from 1 to 480"),
    (["much.nothing=1"], None),
    (["id=other"], "id cannot be edited"),
    (["state=running"], "state cannot be edited"),
    (["how.person_fields=on"], "how.person_fields: on is not built yet"),
    (["fields.nowhere.type=str"], "there is no 'nowhere'"),
    (["where.sites=localhost"], "where.sites"),
    (["nokey"], "is not KEY=VALUE"),
])
def test_a_change_that_is_refused_says_why_in_one_line_and_changes_nothing(home, run, argv, words):
    p = put(home)
    before = p.read_bytes()
    code, out, err = run("edit", "courses-ml", *argv)
    assert code == 2 and out == "" and err.startswith("order: ") and err.count("\n") == 1
    if words:
        assert words in err
    assert p.read_bytes() == before and not (home / "logs" / "orders.jsonl").exists()


def test_edit_can_set_a_list_a_flow_value_and_remove_a_key(home, run):
    put(home)
    assert run("edit", "courses-ml", "where.search=[a b, c d]", "much.stop={records: 5}", "fields.price=",
               "how.structured.map.price=")[0] == 0
    o = orders.load(home, "courses-ml")
    assert o.where["search"] == ["a b", "c d"] and o.much["stop"] == {"records": 5} and "price" not in o.fields
    assert run("edit", "courses-ml", "much.stop=")[0] == 0 and orders.load(home, "courses-ml").much["stop"] is None


def test_new_refuses_an_id_that_exists_or_is_not_valid_and_copies_with_from(home, run):
    put(home)
    code, _, err = run("new", "courses-ml")
    assert code == 2 and "courses-ml.yaml exists" in err
    code, _, err = run("new", "Bad_Id")
    assert code == 2 and "must be 3 to 40 characters" in err
    code, _, err = run("new", "hiring")
    assert code == 2 and "bundled order" in err
    assert run("new", "courses-two", "--from", "courses-ml")[0] == 0
    a, b = orders.load(home, "courses-ml"), orders.load(home, "courses-two")
    assert (b.state, b.fields, b.where, b.much) == ("draft", a.fields, a.where, a.much) and b.id == "courses-two"
    assert run("new", "courses-three", "--from", "missing-one")[0] == 2


def test_apply_needs_yes_and_a_stopped_order_is_not_started_again(home, run):
    p = put(home)
    before = p.read_bytes()
    code, _, err = run("apply", "courses-ml")
    assert code == 2 and "--yes" in err and p.read_bytes() == before
    put(home, COURSES.replace("id: courses-ml", "id: courses-ml\nstate: stopped"))
    code, _, err = run("apply", "courses-ml", "--yes")
    assert code == 2 and "waits for Alex" in err


def test_pause_and_resume_say_which_states_they_work_on(home, run):
    put(home)
    assert "is draft" in run("pause", "courses-ml")[2]
    assert "is a draft" in run("resume", "courses-ml")[2]
    assert run("apply", "courses-ml", "--yes")[0] == 0
    assert "already running" in run("resume", "courses-ml")[2]
    assert run("pause", "courses-ml")[0] == 0
    assert "is paused" in run("pause", "courses-ml")[2]
    put(home, COURSES.replace("id: courses-ml", "id: courses-ml\nstate: stopped"))
    assert "waits for Alex" in run("resume", "courses-ml")[2]


def test_an_order_that_is_not_there_or_not_valid_is_one_plain_line(home, run):
    code, _, err = run("preview", "nothing-here")
    assert code == 2 and err.startswith("order: nothing-here.yaml cannot be opened")
    put(home, "id: courses-ml\n")
    code, _, err = run("preview", "courses-ml")
    assert code == 2 and err.startswith("order: ") and err.count("\n") == 1


def test_list_names_a_file_that_is_refused_and_does_not_hide_the_others(home, run):
    put(home)
    put(home, "id: broken-one\n", name="broken-one")
    code, out, _ = run("list")
    assert code == 0 and "draft    courses-ml" in out and "refused   broken-one.yaml:" in out
    j = json.loads(run("list", "--json")[1])
    assert [o["id"] for o in j["orders"]] == ["courses-ml"] and list(j["refused"]) == ["broken-one.yaml"]


def test_list_with_no_orders_says_how_to_make_one(home, run):
    code, out, _ = run("list")
    assert code == 0 and "ninshubur order new ID" in out


def test_a_met_stop_rule_sets_done_with_one_audit_line_and_resume_starts_the_count_again(home, run, monkeypatch):
    put(home, COURSES.replace("stop: {records: 200, days: 30}", "stop: {records: 3, days: 30}"))
    assert run("apply", "courses-ml", "--yes")[0] == 0
    since = orders.running_since(home, orders.load(home, "courses-ml"))
    assert since is not None and abs(since - NOW) < 5
    assert orders.stop_met(orders.load(home, "courses-ml"), home, NOW + 60) is None
    out = home / "explorer" / "out"
    out.mkdir(parents=True)
    (out / "2026-10-12.jsonl").write_text("".join(json.dumps({"v": 2, "order": "courses-ml", "found_at": NOW + 10 + i}) + "\n"
                                                    for i in range(3)))
    n = len(audit(home))
    code, text, _ = run("list")
    assert code == 0 and "set courses-ml done (records: 3 of 3)" in text
    assert orders.load(home, "courses-ml").state == "done" and len(audit(home)) == n + 1
    assert "stop rule met, records: 3 of 3" in audit(home)[-1]["note"]
    assert run("list")[0] == 0 and len(audit(home)) == n + 1       # nothing more to set
    monkeypatch.setattr(ordercli, "_now", lambda: NOW + 3600)
    assert run("resume", "courses-ml")[0] == 0                     # a new stretch: the 3 records before it no longer count
    assert orders.stop_met(orders.load(home, "courses-ml"), home, NOW + 3700) is None


def test_the_days_of_a_stop_rule_count_from_the_start_of_the_running_stretch(home, run):
    put(home, COURSES.replace("stop: {records: 200, days: 30}", "stop: {days: 2}"))
    assert run("apply", "courses-ml", "--yes")[0] == 0
    o = orders.load(home, "courses-ml")
    assert orders.stop_met(o, home, NOW + 2 * 86400 - 60) is None
    assert orders.stop_met(o, home, NOW + 2 * 86400 + 60) == "days: it has run 2 days"
    assert [x.id for x in orders.running_unmet(home, NOW + 3 * 86400)] == []
    assert [x.id for x in orders.running_unmet(home, NOW + 3600)] == ["courses-ml"]


# --- an edit keeps the text a person typed -------------------------------------------------------------------------------------
@pytest.mark.parametrize("arg, key, value", [
    ("title=Flats #2 list", "title", "Flats #2 list"),
    ("title=Jobs: remote", "title", "Jobs: remote"),
    ("title=2026", "title", "2026"),
    ("title=2026-02-30", "title", "2026-02-30"),
    ("title=yes", "title", "yes"),
    ("title=[draft] looms", "title", "[draft] looms"),
    ('title="Free" courses, & more', "title", '"Free" courses, & more'),
    ('title="Free courses"', "title", '"Free courses"'),
    ("title= #1 looms ", "title", "#1 looms"),
    ("question=Which flats near stop #4 are free?", "question", "Which flats near stop #4 are free?"),
    ("question=a = b # c", "question", "a = b # c"),
    ("where.search=c #, py", "where.search", ["c #", "py"]),
    ("where.search=#1 loom", "where.search", ["#1 loom"]),
    ("where.search=c#", "where.search", ["c#"]),
    ("where.search=2026, loom: used", "where.search", ["2026", "loom: used"]),
    ('where.search=["c #, py", loom]', "where.search", ["c #, py", "loom"]),
    ("where.sites=a.example, b.example", "where.sites", ["a.example", "b.example"]),
    ("much.pages_per_day=010", "much.pages_per_day", 10),
    ("much.pages_per_day= 12 ", "much.pages_per_day", 12),
    ("much.stop={records: 0100}", "much.stop", {"records": 100}),
])
def test_an_edit_keeps_the_text_as_it_was_typed(home, run, arg, key, value):
    put(home)
    code, _, err = run("edit", "courses-ml", arg)
    assert code == 0, err
    got = orders.load(home, "courses-ml").to_data()
    for part in key.split("."):
        got = got[part]
    assert got == value and type(got) is type(value)


@pytest.mark.parametrize("arg, words", [
    ("fields.language={type: enum, values: [a, b]} #, c", "#"),
    ("how.structured.map.name=name #2", "#"),
    ("much.look_again=#7d", "#"),
    ("where.search=[c, py] # loom", "#"),
    ("much.pages_per_day=1:30", "1:30"),
    ("much.pages_per_day=0x1F", "0x1F"),
    ("title=", "title must be text"),
    ("question=  ", "question must be text"),
])
def test_an_edit_that_would_drop_or_change_what_was_typed_is_refused(home, run, arg, words):
    p = put(home)
    before = p.read_bytes()
    code, out, err = run("edit", "courses-ml", arg)
    assert code == 2 and out == "" and words in err and err.count("\n") == 1 and "the file is not" not in err
    assert p.read_bytes() == before and audit(home) == []


@pytest.mark.parametrize("key", ["where.sites", "where.search", "where.sources"])
def test_a_list_of_nothing_but_commas_does_not_empty_the_list(home, run, key):
    p = put(home)
    before = p.read_bytes()
    code, _, err = run("edit", "courses-ml", f"{key}= , ")
    assert code == 2 and key in err and p.read_bytes() == before
    assert run("edit", "courses-ml", f"{key}=[]")[0] == 0 and orders.load(home, "courses-ml").where[key.split(".")[1]] == []


def test_any_text_typed_is_kept_whole_or_refused(home):
    """Seeded texts full of the characters YAML gives a meaning: an edit keeps each one whole, or refuses it with an OrderError."""
    rnd = random.Random(20261224)
    bits = ["#", " #", ": ", " - ", "'", '"', "[", "]", "{", "}", "&a ", "*a", "!!int ", "|", ">", "%", "@", "`", "~", "null", "yes", "010", "2026-02-30",
            "1:30", "\\", "\\n", "loom", "ткань", "🧵", " ", "\t", "\n", "\x07", "\ud800", "\x85", "\u2028", "<<", "=", "?", "---", "...", "\r"]
    order, kept = orders.parse(COURSES), 0
    for _ in range(200):
        text = "".join(rnd.choice(bits) for _ in range(rnd.randint(1, 7)))
        for key in ("title", "question", "where.search"):
            try:
                got = orders.edited(order, [f"{key}={text}"])
            except orders.OrderError as e:
                str(e).encode()
                continue
            kept += 1
            shown = orders.preview(got, home=home)     # what the write would do: the file says the same, or nothing is written
            assert shown.refusals or orders.parse(shown.new_text) == got
            if key == "where.search":
                if not text.lstrip().startswith("["):
                    assert got.where["search"] == [x.strip() for x in text.split(",") if x.strip()], ascii(text)
            else:
                assert getattr(got, key) == text.strip(), ascii(text)
    assert kept > 250
