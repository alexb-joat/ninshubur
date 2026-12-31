# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur forget`` keeps its word: the name is gone from every table that Ninshubur wrote it in, however it is spelled
there, and the next crawl does not bring it back. Every name here is invented."""
from __future__ import annotations

import json

import pytest

from ninshubur import erase
from ninshubur.companies import Resolver
from ninshubur.db import one, rows
from tests import test_erase
from tests.conftest import NOW, needs_linux

env, cli = test_erase.env, test_erase.cli   # the fixtures, bound here so the linter sees no redefinition
_cells, _names, _note, _recrawl = test_erase._cells, test_erase._names, test_erase._note, test_erase._recrawl
PAGE = "https://news.ycombinator.com/item?id="


def _forget(env, etype, name):
    resolver = Resolver.load(env.cfg, env.profiles, env.home) if etype == "company" else None
    t = erase.find(env.conn, etype, name, resolver, home=env.home)
    return t, erase.forget(env.conn, t, NOW, env.ingestor.policy_log, home=env.home)


def _boards(conn):
    return {r["board"]: r["company"] for r in rows(conn, "SELECT board, company FROM board_candidates")}


# --- the snapshots a crawl keeps -----------------------------------------------------------------------
def test_a_crawl_after_forget_keeps_the_company_out_of_the_snapshots(env):
    _forget(env, "company", "Acme Inc")
    before = one(env.conn, "SELECT MAX(id) AS n FROM snapshots WHERE source='acme-jobs'")["n"]
    _recrawl(env)
    snap = one(env.conn, "SELECT id, items_json FROM snapshots WHERE source='acme-jobs' ORDER BY id DESC")
    assert snap["id"] > before      # the board was read again and a new snapshot made
    assert "Acme" not in snap["items_json"]
    assert _cells(env.conn, "Acme Inc") <= {("sources", "params"), ("entities", "company")}    # the two the preview names


def test_forget_again_clears_a_snapshot_an_earlier_version_filled_after_the_first_forget(env):
    _forget(env, "company", "Acme Inc")
    leaked = [{"uid": "x:1", "kind": "hiring", "title": "Engineer", "attrs": {"company": "Acme Inc", "board": "acme"}},
              {"uid": "x:2", "kind": "hiring", "title": "Welder", "attrs": {"company": "Orbit Systems", "board": "orbit"}}]
    sid = env.conn.execute("INSERT INTO snapshots(source, taken_at, items_json) VALUES ('acme-jobs', ?, ?)", (NOW, json.dumps(leaked))).lastrowid
    t, done = _forget(env, "company", "acme")
    assert t.stored and t.snapshots == 1 and done["snapshots"] == 1
    assert [p["uid"] for p in json.loads(one(env.conn, "SELECT items_json FROM snapshots WHERE id=?", (sid,))["items_json"])] == ["x:2"]


# --- the job boards found in crawled text --------------------------------------------------------------
def test_forget_company_takes_its_found_job_boards_and_later_pages_do_not_bring_them_back(env):
    store = env.ingestor.store_boards
    store("hn", [("greenhouse", "quillfeather", PAGE + "1", "Quillfeather Works"), ("lever", "orbit", PAGE + "2", "Orbit Systems")])
    store("hn", [("greenhouse", "quillfeather", PAGE + "3", "Quillfeather Works")])
    t, done = _forget(env, "company", "quillfeather works")
    assert t.stored and [b["board"] for b in t.boards] == ["quillfeather"] and done["boards"] == 1
    assert _boards(env.conn) == {"orbit": "Orbit Systems"}
    assert {r["board"] for r in rows(env.conn, "SELECT board FROM board_mentions")} == {"orbit"}
    # the next page that links the board, with the company's name in any spelling, or with no name at all
    assert store("hn", [("greenhouse", "quillfeather", PAGE + "4", "QUILLFEATHER WORKS Inc")]) == 0
    assert store("hn", [("greenhouse", "Quillfeather", PAGE + "5", None)]) == 0
    assert store("hn", [("ashby", "quillfeather-works", PAGE + "6", None)]) == 0      # another board under its own name
    assert _boards(env.conn) == {"orbit": "Orbit Systems"}
    assert {r["board"] for r in rows(env.conn, "SELECT board FROM board_mentions")} == {"orbit"}
    # a typing mistake is taken back: the board can be found again
    erase.lift(env.conn, "company", "Quillfeather Works")
    assert store("hn", [("greenhouse", "quillfeather", PAGE + "7", None)]) == 1


def test_forget_company_finds_a_board_with_no_company_name_by_its_token(env):
    env.ingestor.store_boards("hn", [("ashby", "quillfeather-works", PAGE + "1", None), ("ashby", "quill", PAGE + "2", None)])
    t, done = _forget(env, "company", "Quillfeather Works Ltd")
    assert [b["board"] for b in t.boards] == ["quillfeather-works"] and done["boards"] == 1
    assert _boards(env.conn) == {"quill": None}      # a shorter token is another name


def test_forget_person_takes_the_name_off_a_found_board_and_the_board_stays(env):
    store = env.ingestor.store_boards      # the first poster's name is kept as the company until a page names a better one
    store("hn", [("ashby", "footprint", PAGE + "1", "Jane Example")])
    t, done = _forget(env, "person", "jane example")
    assert t.stored and done["boards"] == 1 and _boards(env.conn) == {"footprint": None}
    store("hn", [("ashby", "footprint", PAGE + "2", "Jane Example")])
    assert _boards(env.conn) == {"footprint": None}
    store("hn", [("ashby", "footprint", PAGE + "3", "Footprint")])
    assert _boards(env.conn) == {"footprint": "Footprint"}


def test_cli_forget_company_counts_the_found_boards_and_the_list_no_longer_shows_them(cli, home):
    from ninshubur.db import connect
    conn = connect(home)
    conn.execute("INSERT INTO board_candidates(platform, board, company, example_url, found_in_source, first_seen, last_seen) "
                 "VALUES ('greenhouse', 'quillfeather', 'Quillfeather Works', ?, 'hn', ?, ?)", (PAGE + "1", NOW, NOW))
    conn.close()
    code, out = cli("forget", "company", "Quillfeather Works", "--yes")
    assert code == 0 and "nothing stored matches" not in out
    assert "1 found job board(s): greenhouse quillfeather" in out and "1 found job board(s) deleted" in out
    assert "quillfeather" not in cli("sources", "boards", "--all")[1].lower()


# --- a name as people write it -------------------------------------------------------------------------
def _person(conn, name, key, retention=None):
    conn.execute("INSERT INTO entities(type, key, name, source, legal_basis, fetched_at, retention_until) VALUES ('person',?,?,'s','b',?,?)",
                 (key, name, NOW, retention))


def _texts(conn, sid):
    s = one(conn, "SELECT steps FROM suggestions WHERE id=?", (sid,))
    return json.loads(s["steps"])[0], one(conn, "SELECT reason FROM feedback WHERE suggestion_id=? ORDER BY id DESC", (sid,))["reason"]


@pytest.mark.parametrize(("written", "typed"), [
    ('Jane "JD" Roe', 'Jane "JD" Roe'),             # a quotation mark is stored as \\" in a JSON column
    ("Мария Петрова", "мария петрова"),             # SQLite's LIKE ignores the case of A to Z only
    ("élodie durand", "Élodie Durand"),
    ("E\u0301lodie Durand", "Élodie Durand"),       # the accent as a character of its own
    ("Jane\n  Roe", "Jane Roe"),
    ("Back\\Slash Roe", "back\\slash roe"),
])
def test_forget_takes_a_name_out_of_the_written_texts_however_it_is_spelled(env, written, typed):
    built = erase.find(env.conn, "person", "Nobody Atall").texts
    sid = _note(env.conn, written)
    _person(env.conn, written, "person:x")
    t, done = _forget(env, "person", typed)
    assert t.stored and done["texts"] == built + 2
    assert _texts(env.conn, sid) == ("Ask [removed] for an intro", "wrote to [removed], no reply")


def test_forget_company_with_quotation_marks_leaves_no_text_that_names_it(env):
    sid = _note(env.conn, 'ООО "Ромашка"')
    _, done = _forget(env, "company", 'ооо "ромашка"')
    assert done["texts"] == 2 and "омашка" not in " ".join(_texts(env.conn, sid))


def test_a_text_that_does_not_name_it_is_neither_counted_nor_rewritten(env):
    sid = _note(env.conn, "Ada Lovelace")       # _note stores its JSON with other spacing than Ninshubur writes
    before = rows(env.conn, "SELECT * FROM suggestions")
    t, done = _forget(env, "person", "Nobody Atall")
    assert t.texts == 0 and not t.stored and done["texts"] == 0
    assert rows(env.conn, "SELECT * FROM suggestions") == before and sid


def test_the_count_of_crawled_mentions_sees_a_quoted_name_inside_json(env):
    item = one(env.conn, "SELECT id FROM items WHERE kind='hiring' ORDER BY id")["id"]
    env.conn.execute("UPDATE items SET attrs=? WHERE id=?", (json.dumps({"lead": 'Jane "JD" Roe', "n": [1, None]}), item))
    env.conn.execute("INSERT INTO item_changes(item_id, at, field, old, new) VALUES (?,?,'title','Ask JANE \"JD\" ROE','x')", (item, NOW))
    assert erase.find(env.conn, "person", 'Jane "JD" Roe').crawled_mentions == 2


# --- many people expiring together ---------------------------------------------------------------------
def test_the_sweep_deletes_any_number_of_people_that_expire_together(env):
    sid = _note(env.conn, "Person Number1099")
    for i in range(1100):       # SQLite refuses an expression over 1,000 deep
        _person(env.conn, f"Person Number{i}", f"person:n{i}", NOW - 1)
    rep = erase.sweep(env.conn, env.policy, NOW, env.ingestor.policy_log)
    assert rep["persons"] == 1100 and erase.last_sweep(env.conn)[0] == NOW
    assert not {n for n in _names(env.conn, "person") if n.startswith("Person Number")}
    assert _texts(env.conn, sid) == ("Ask [removed] for an intro", "wrote to [removed], no reply")


# --- what is stored while the question waits ----------------------------------------------------------
def test_a_record_stored_between_the_preview_and_the_yes_goes_too(env):
    t = erase.find(env.conn, "person", "Ada Invented", home=env.home)
    assert not t.stored
    _person(env.conn, "Ada Invented", "person:ada")
    sid = _note(env.conn, "Ada Invented")
    done = erase.forget(env.conn, t, NOW, env.ingestor.policy_log, home=env.home)
    assert done["entities"] == 1 and "Ada Invented" not in _names(env.conn, "person")
    assert _texts(env.conn, sid) == ("Ask [removed] for an intro", "wrote to [removed], no reply")


def test_a_posting_board_and_spelling_stored_while_the_question_waits_go_too(env):
    resolver = Resolver.load(env.cfg, env.profiles, env.home)
    t = erase.find(env.conn, "company", "Quillfeather Works", resolver, home=env.home)
    assert not t.stored
    env.conn.execute("""INSERT INTO items(uid, source, kind, title, first_seen_at, last_seen_at, attrs, legal_basis)
                        VALUES ('q:1', 'hn', 'hiring', 'Welder', ?, ?, ?, 'b')""", (NOW, NOW, json.dumps({"company": "Quillfeather-Works Inc"})))
    env.ingestor.store_boards("hn", [("greenhouse", "quillfeather", PAGE + "1", "Quillfeather Works")])
    sid = _note(env.conn, "Quillfeather-Works Inc")
    done = erase.forget(env.conn, t, NOW, env.ingestor.policy_log, home=env.home)
    assert done["items"] == 1 and done["boards"] == 1
    assert _texts(env.conn, sid) == ("Ask [removed] for an intro", "wrote to [removed], no reply")
    assert not _cells(env.conn, "Quillfeather")


def test_cli_a_record_stored_while_the_question_is_open_goes_too(cli, home, monkeypatch):
    from ninshubur.db import connect

    def answer(_prompt):
        conn = connect(home)
        _person(conn, "Ada Invented", "person:ada")
        conn.close()
        return "y"

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    code, out = cli("forget", "person", "Ada Invented")
    assert code == 0 and "nothing stored matches" in out and "erased: 1 record(s)" in out
    assert "Ada Invented" not in _names(connect(home), "person")


# --- the files that show a name with marks in it ------------------------------------------------------
def test_an_exported_file_that_escapes_the_name_is_listed(tmp_path):
    import csv
    import html

    from ninshubur.export import _md
    name = 'Quill [Works] & "Sons"'
    feeds = tmp_path / "feeds"
    feeds.mkdir()
    (feeds / "digest.md").write_text(f"### #1 {_md(name)}\n", encoding="utf-8")
    (feeds / "digest.html").write_text(f"<h2>{html.escape(name)}</h2>", encoding="utf-8")
    with (feeds / "items.csv").open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerow([name])
    (feeds / "facts.json").write_text(json.dumps({"by": name}), encoding="utf-8")
    (feeds / "other.md").write_text("Quill Works and Sons", encoding="utf-8")
    assert [p.name for p in erase.exported_mentions(tmp_path, [name])] == ["digest.html", "digest.md", "facts.json", "items.csv"]


# --- the explorer's inbox, candidate hosts, and what else shows the name ------------------------------
def _job(org: str, name: str = "Welder", **kw) -> dict:
    return {"type": "hiring", "name": name, "url": f"https://one.example/{name.lower()}", "start": "2026-10-01", "end": "", "place": "Novi Sad",
            "org": org, "site": "one.example", "page": "https://one.example/", "stage": "admitted", "taint": [], **kw}


def _read_inbox(env, *recs):
    from ninshubur.explorer import handoff
    from ninshubur.logs import JsonlLog
    if recs:
        handoff.Writer(env.home, JsonlLog(env.home / "explorer" / "logs" / "explorer.jsonl"), now=lambda: NOW).write(list(recs))
    return handoff.read_inbox(env.conn, env.policy, env.cfg, env.home, now=lambda: NOW)


@needs_linux
def test_a_forgotten_companys_posting_the_explorer_finds_is_not_stored_again(env):
    assert _read_inbox(env, _job("Quillfeather Works"), _job("Other Works", "Painter")).stored == 2
    sid = _note(env.conn, "Quillfeather Works")
    t, done = _forget(env, "company", "Quillfeather Works")
    assert done["items"] == 1 and "Quillfeather Works" in t.names and "[removed]" in _texts(env.conn, sid)[0]
    rep = _read_inbox(env, _job("Quillfeather Works", "Fitter"), _job("Quillfeather Works (quillfeather.example)", "Joiner"), _job("Other Works", "Glazier"))
    assert (rep.stored, rep.updated, rep.forgotten) == (1, 0, 2)
    assert not _cells(env.conn, "Quillfeather") and _cells(env.conn, "Glazier")


def test_a_forgotten_companys_own_host_leaves_the_candidates_and_stays_out(env):
    found = [("jobs.quillfeather.example", "https://jobs.quillfeather.example/a", "careers link"), ("other.example", "https://other.example/", "link")]
    env.ingestor._store_candidates("hn", found)
    t, done = _forget(env, "company", "quillfeather.example")
    assert t.stored and done["candidates"] == 1
    env.ingestor._store_candidates("hn", found)
    assert [r["host"] for r in rows(env.conn, "SELECT host FROM candidates WHERE host LIKE '%quillfeather%' OR host='other.example'")] == ["other.example"]


def test_the_preview_counts_crawled_texts_that_still_name_a_company_and_lists_the_files(cli, home):
    from ninshubur.db import connect
    conn = connect(home)
    conn.execute("""INSERT INTO items(uid, source, kind, title, first_seen_at, last_seen_at, attrs, legal_basis)
                        VALUES ('q:1', 'hn', 'hiring', 'Welder at Quillfeather Works', ?, ?, ?, 'b'),
                               ('q:2', 'hn', 'event', 'Quillfeather Works open day', ?, ?, '{}', 'b'),
                               ('q:3', 'hn', 'event', 'Fair', ?, ?, '{"org": "Quillfeather Works"}', 'b')""",
                     (NOW, NOW, json.dumps({"company": "Quillfeather Works"}), NOW, NOW, NOW, NOW))
    conn.close()
    out = home / "explorer" / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "2026-10-12.jsonl").write_text(json.dumps(_job("Quillfeather Works")) + "\n", encoding="utf-8")
    for folder in ("orders", "recipes"):
        (home / folder).mkdir(exist_ok=True)
        (home / folder / "q.yaml").write_text("title: Quillfeather Works jobs\n", encoding="utf-8")
    code, out = cli("forget", "company", "Quillfeather Works", "--dry-run")
    assert code == 0 and "not changed: 2 crawled text(s) that mention the name" in out      # its own posting goes, so it isn't counted
    assert str(home / "orders" / "q.yaml") in out and str(home / "recipes" / "q.yaml") in out
    assert "1 explorer hand-off file(s)" in out


# --- somebody else's board, and what the preview says --------------------------------------------------
def _found(conn, board, company):
    conn.execute("INSERT INTO board_candidates(platform, board, company, example_url, found_in_source, first_seen, last_seen) "
                 "VALUES ('greenhouse', ?, ?, ?, 'hn', ?, ?)", (board, company, PAGE + "1", NOW, NOW))


def test_a_board_that_shows_another_company_is_neither_deleted_nor_kept_out(env):
    store = env.ingestor.store_boards
    store("hn", [("greenhouse", "quill", PAGE + "1", "Quill Insurance Group"), ("lever", "quill", PAGE + "1", None)])
    t, done = _forget(env, "company", "Quill")
    assert [(b["platform"], b["company"]) for b in t.boards] == [("lever", None)] and done["boards"] == 1
    assert store("hn", [("greenhouse", "quill", PAGE + "2", "Quill Insurance Group"), ("ashby", "quill", PAGE + "2", "Quill Dental")]) == 2
    assert store("hn", [("ashby", "Quill-", PAGE + "3", None), ("workable", "quill", PAGE + "3", "Quill Inc")]) == 0
    # the board that went by its token alone is somebody else's once a page says so
    assert store("hn", [("lever", "quill", PAGE + "4", None)]) == 0
    assert store("hn", [("lever", "quill", PAGE + "4", "Quill Bakery")]) == 1


def test_a_forgotten_posters_name_does_not_bring_a_forgotten_companys_board_back(env):
    _forget(env, "company", "Quillfeather Works")
    _forget(env, "person", "Jane Example")
    assert env.ingestor.store_boards("hn", [("ashby", "quillfeather-works", PAGE + "1", "Jane Example")]) == 0


def test_forgetting_a_person_keeps_no_companys_board_out(env):
    store = env.ingestor.store_boards
    _forget(env, "person", "Charles Quill")
    assert store("hn", [("greenhouse", "charlesquill", PAGE + "1", "Charles Quill Bank"), ("lever", "charles-quill", PAGE + "1", None)]) == 2


def test_a_company_with_a_forgotten_persons_name_is_kept_out_until_it_is_lifted(env):
    store = env.ingestor.store_boards
    _forget(env, "person", "Charles Quill")
    _forget(env, "company", "Charles Quill Ltd")
    assert store("hn", [("lever", "charles-quill", PAGE + "1", None)]) == 0
    erase.lift(env.conn, "company", "Charles Quill")
    assert store("hn", [("lever", "charles-quill", PAGE + "1", None)]) == 1


def test_a_list_written_before_the_company_board_marks_is_still_read(env):
    _forget(env, "company", "Quillfeather Works")
    new = erase.Forgotten(env.conn)._mark("company-seq", "joined:quillfeatherworks")
    assert env.conn.execute("DELETE FROM forgotten WHERE mark=?", (new,)).rowcount == 1     # now as an earlier version left it
    assert env.ingestor.store_boards("hn", [("lever", "quillfeather-works", PAGE + "1", None)]) == 0


def test_cli_the_preview_says_which_company_a_board_shows(cli, home):
    from ninshubur.db import connect
    conn = connect(home)
    _found(conn, "qfw", "Quillfeather Works Inc")
    _found(conn, "quillfeather-works", None)
    conn.close()
    out = cli("forget", "company", "Quillfeather Works", "--dry-run")[1]
    assert "greenhouse qfw (shows Quillfeather Works Inc), greenhouse quillfeather-works (shows no company)" in out


def test_backups_that_show_the_name_are_listed_and_left_alone(cli, home):
    kept = []
    for folder in ("orders", "profiles", "recipes"):
        (home / "backups" / folder).mkdir(parents=True)
        kept.append(home / "backups" / folder / "2.yaml")
        kept[-1].write_text("title: Jobs at Quillfeather Works\n", encoding="utf-8")
    (home / "backups" / "orders" / "3.yaml").write_text("title: Jobs elsewhere\n", encoding="utf-8")
    code, out = cli("forget", "company", "Quillfeather Works", "--yes")
    assert code == 0 and all(str(p) in out for p in kept) and "3.yaml" not in out
    assert all("Quillfeather" in p.read_text(encoding="utf-8") for p in kept)


def test_a_long_list_of_files_says_how_many_are_not_shown(cli, home):
    (home / "backups" / "orders").mkdir(parents=True)
    for i in range(23):
        (home / "backups" / "orders" / f"{i}.yaml").write_text("title: Quillfeather Works\n", encoding="utf-8")
    assert "... and 3 more" in cli("forget", "company", "Quillfeather Works", "--dry-run")[1]


def _posting(conn, uid, company, domain):
    conn.execute("""INSERT INTO items(uid, source, kind, title, first_seen_at, last_seen_at, attrs, legal_basis)
                    VALUES (?, 'hn', 'hiring', 'Welder', ?, ?, ?, 'b')""", (uid, NOW, NOW, json.dumps({"company": company, "domain": domain})))


def test_the_preview_names_every_company_that_goes_with_the_one_typed(cli, home):
    from ninshubur.db import connect
    conn = connect(home)
    _posting(conn, "q:1", "Tinro Payments", "tinro.quillgroup.example")
    _posting(conn, "q:2", "Zelda Bakery", "zelda.quillgroup.example")
    snap = [{"uid": "x:9", "kind": "hiring", "title": "Baker", "attrs": {"company": "Orla Glass", "domain": "orla.quillgroup.example"}}]
    conn.execute("INSERT INTO snapshots(source, taken_at, items_json) VALUES ('hn', ?, ?)", (NOW, json.dumps(snap)))
    conn.close()
    out = cli("forget", "company", "Tinro Payments", "--dry-run")[1]
    assert "2 hiring posting(s)" in out
    line = next(x for x in out.splitlines() if "other company name(s)" in x)
    assert "2 other" in line and "Orla Glass; Zelda Bakery" in line and "Tinro" not in line


def test_the_preview_does_not_call_a_spelling_of_the_name_another_company(cli, home):
    assert "other company name(s)" not in cli("forget", "company", "ACME, Inc.", "--dry-run")[1]


@pytest.mark.parametrize("etype", ["person", "company"])
def test_the_preview_says_a_namesake_stays_out_and_where_the_name_may_remain(cli, etype):
    out = cli("forget", etype, "Quillfeather", "--dry-run")[1]
    assert "a namesake is not stored either" in out
    assert "logs and backups may still hold the name" in out and "fetch history" in out


@pytest.mark.parametrize(("written", "typed"), [("O\u2019Brien", "O'Brien"), ("O'Brien", "O\u2019Brien"), ("WEISS", "Weiß"), ("Weiß", "Weiss")])
def test_an_apostrophe_or_sharp_s_written_the_other_way_is_the_same_name(env, written, typed):
    sid = _note(env.conn, written)
    _forget(env, "company", typed)
    assert _texts(env.conn, sid) == ("Ask [removed] for an intro", "wrote to [removed], no reply")


def test_the_preview_says_a_name_under_three_characters_is_not_looked_for_in_texts(cli):
    assert "shorter than 3 characters" in cli("forget", "company", "QP", "--dry-run")[1]
    assert "shorter than 3 characters" not in cli("forget", "company", "QPR", "--dry-run")[1]


LONG = "Acme Rockets GmbH & Co. KG"


@pytest.mark.parametrize(("typed", "written"), [("Acme Rockets", LONG), (LONG, "Acme Rockets"), ("Acme Rockets Ltd", LONG)])
def test_a_compound_legal_form_is_the_same_company_in_boards_postings_and_later_crawls(env, typed, written):
    store, board = env.ingestor.store_boards, ("greenhouse", "acme-rockets")
    store("hn", [(*board, PAGE + "1", written)])
    _posting(env.conn, "q:1", written, None)
    t, done = _forget(env, "company", typed)
    assert (done["boards"], done["items"]) == (1, 1) and not t.also
    assert store("hn", [(*board, PAGE + "2", written), ("lever", "ar", PAGE + "2", written)]) == 0
    assert erase.Forgotten(env.conn).has("company", name=written)
    erase.lift(env.conn, "company", typed)
    assert store("hn", [("lever", "ar", PAGE + "3", written)]) == 1


@pytest.mark.parametrize(("typed", "other"), [("Mercury", "Mercury Insurance Group"), ("Charles Quill", "Charles Quill Bank"),
                                              ("Quillfeather", "Quillfeather & Co")])
def test_a_longer_name_is_another_company(env, typed, other):
    env.ingestor.store_boards("hn", [("greenhouse", "one", PAGE + "1", other)])
    _posting(env.conn, "q:1", other, None)
    t, done = _forget(env, "company", typed)
    assert (done["boards"], done["items"]) == (0, 0) and not erase.Forgotten(env.conn).has("company", name=other)


def test_a_company_typed_by_its_domain_is_not_called_another_company(cli, home):
    from ninshubur.db import connect
    conn = connect(home)
    _posting(conn, "q:1", "Blue Fern", "bluefern.example.com")
    conn.close()
    out = cli("forget", "company", "example.com", "--dry-run")[1]
    assert "other company name(s)" not in out
    assert "1 company name(s) found by what you typed, deleted and kept out: Blue Fern" in out
