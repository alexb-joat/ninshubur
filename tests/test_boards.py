# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Job boards linked in HN comments: found, stored as board candidates, never fetched until a person watches one."""
from __future__ import annotations

import json

import pytest
import yaml

from ninshubur.adapters.base import FetchPlan, get_adapter
from ninshubur.boards import OVERLAY, board_links, merge_watched, names_board, normalise, read_watched
from ninshubur.config import SourceConfig, load_config
from ninshubur.db import rows
from ninshubur.logs import read_jsonl
from tests.conftest import NOW, SAMPLE_ROUTES, SAMPLES, Env, hn_router, load_sample, write_config, write_profiles
from tests.test_adapters import fetched


# --- finding board links ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, want", [
    ("Apply: https://jobs.ashbyhq.com/Acme/8d215a01-8cac", [("ashby", "Acme")]),
    ("https://job-boards.greenhouse.io/mozilla/jobs/8265116", [("greenhouse", "mozilla")]),
    ("boards.greenhouse.io/JustWorks/jobs/1?gh_jid=1", [("greenhouse", "justworks")]),   # Greenhouse tokens lowercased
    ("see jobs.lever.co/auw/9234d6e2 or jobs.lever.co/auw/other", [("lever", "auw")]),     # once per board
    ("Roles at jobs.lever.co/acme.", [("lever", "acme")]),                                  # sentence-ending full stop
    ("(https://jobs.ashbyhq.com/beta)", [("ashby", "beta")]),
    ("https:&#x2F;&#x2F;jobs.ashbyhq.com&#x2F;gamma", [("ashby", "gamma")]),                 # HTML-escaped text
    ("https://jobs.ashbyhq.com/averyveryverylongcompanyname...", []),                       # cut short by HN
    ("https://jobs.ashbyhq.com/acme.io/careers", []),                                       # runs on: not a token
    ("https://jobs.ashbyhq.com.evil.example/acme", []),                                     # lookalike host
    ("https://evil.jobs.lever.co/acme and notjobs.lever.co/x", []),                         # lookalike subdomains
    ("https://job-boards.eu.greenhouse.io/controlplane/jobs/1", []),                       # EU host: not the adapter's API
    ("https://boards.greenhouse.io/embed/job_board?for=Acme", [("greenhouse", "acme")]),    # Greenhouse's embedded board
    ("https://boards.greenhouse.io/embed/other", []),                                       # "embed" is not a board
    ("https://apply.workable.com/modash/j/C15", []),                                        # no adapter for it
    ("", []),
])
def test_board_links(text, want):
    assert [(b.platform, b.board) for b in board_links(text)] == want


def test_normalise_uses_each_adapters_own_check():
    assert normalise("greenhouse", "Acme") == "acme"
    assert normalise("ashby", "Acme") == "Acme"
    assert normalise("lever", "a" * 65) is None
    assert normalise("ashby", "bad token") is None
    assert normalise("workable", "acme") is None


# --- the HN adapter ----------------------------------------------------------------------------------------------
def _comments_with_links() -> bytes:
    doc = json.loads(load_sample("hn/whoishiring_comments.json"))
    by = {h["author"]: h for h in doc["hits"]}
    by["acme_cto"]["comment_text"] += " Apply: https://jobs.ashbyhq.com/acme-inc and https://jobs.lever.co/acme"
    by["quietlabs"]["comment_text"] += " https://job-boards.greenhouse.io/quietlabs/jobs/1"   # engineering-only: still a board
    by["spammer"]["comment_text"] += " https://jobs.ashbyhq.com/evilcorp"                      # tainted: no board
    doc["hits"].append({**by["x"], "objectID": "49922799", "author": "dev_for_hire",
                        "comment_text": "SEEKING WORK | Remote | portfolio at https://jobs.ashbyhq.com/myself"})
    return json.dumps(doc).encode()


def test_hn_comments_yield_board_candidates():
    a = get_adapter("hn")
    src = SourceConfig(name="hn", adapter="hn", trust={"legal_basis": "public_business_info"})
    plan = FetchPlan(url="https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_49922569",
                     key="hn:comments:49922569", schema="hn_comment.v1")
    res = a.parse(src, fetched(plan, _comments_with_links()), NOW)
    got = {(p, b): (url, company) for p, b, url, company in res.boards}
    assert set(got) == {("ashby", "acme-inc"), ("lever", "acme"), ("greenhouse", "quietlabs")}
    assert got[("ashby", "acme-inc")] == ("https://news.ycombinator.com/item?id=49922701", "Acme Inc")
    assert got[("greenhouse", "quietlabs")][1] == "Quiet Labs"
    assert not res.candidates  # comment links never become host candidates either


# --- storage ----------------------------------------------------------------------------------------------------
def test_store_boards_counts_each_page_once(home):
    write_config(home)
    env = Env(home, dict(SAMPLE_ROUTES))
    store = env.ingestor.store_boards
    assert store("hn", [("ashby", "Zeta", "https://news.ycombinator.com/item?id=1", None)]) == 1
    assert store("hn", [("ashby", "zeta", "https://news.ycombinator.com/item?id=1", "Zeta")]) == 0  # same page again
    assert store("hn", [("ashby", "Zeta", "https://news.ycombinator.com/item?id=2", "Zeta Inc")]) == 1
    (row,) = rows(env.conn, "SELECT * FROM board_candidates")
    assert (row["board"], row["company"], row["status"]) == ("Zeta", "Zeta", "new")  # the page seen again filled it in
    assert rows(env.conn, "SELECT count(*) AS n FROM board_mentions")[0]["n"] == 2


def test_a_company_that_names_the_board_replaces_a_poster_name(home):
    write_config(home)
    env = Env(home, dict(SAMPLE_ROUTES))
    store = env.ingestor.store_boards
    store("hn", [("ashby", "footprint", "https://news.ycombinator.com/item?id=1", "Jane Example")])
    store("hn", [("ashby", "footprint", "https://news.ycombinator.com/item?id=2", "Footprint")])
    store("hn", [("ashby", "footprint", "https://news.ycombinator.com/item?id=3", "Footprint Labs Holding")])
    store("hn", [("ashby", "footprint", "https://news.ycombinator.com/item?id=4", "Someone Else")])
    assert rows(env.conn, "SELECT company FROM board_candidates")[0]["company"] == "Footprint"  # first match, kept
    assert names_board("K2 Space", "k2spacecorporation") and names_board("Close", "close")
    assert not names_board("NYC", "norm-ai") and not names_board("AI", "ai") and not names_board(None, "acme")


def test_board_candidates_are_never_fetched(home):
    write_config(home)
    routes = dict(SAMPLE_ROUTES)
    routes[("hn.algolia.com", "/api/v1/search_by_date")] = hn_router(load_sample("hn/whoishiring_stories.json"),
                                                                      _comments_with_links())
    env = Env(home, routes)
    env.run_once()
    boards = {(r["platform"], r["board"]) for r in rows(env.conn, "SELECT * FROM board_candidates")}
    assert boards == {("ashby", "acme-inc"), ("lever", "acme"), ("greenhouse", "quietlabs")}
    assert env.seen.hosts() & {"jobs.ashbyhq.com", "jobs.lever.co", "api.ashbyhq.com", "api.lever.co"} == set()
    assert not [c for c in env.seen.calls if "/boards/quietlabs/" in c[1]]


# --- boards.yaml ------------------------------------------------------------------------------------------------
def test_merge_watched(home):
    (home / OVERLAY).write_text(yaml.safe_dump({
        "gh": [{"board": "NewCo"}, {"board": "acme"}, {"board": "bad token"}],
        "single": ["two"],
        "hn": ["x"],
        "ghost": ["y"],
    }))
    data = {"sources": {"gh": {"adapter": "greenhouse", "params": {"boards": ["acme"]}},
                        "single": {"adapter": "ashby", "params": {"board": "one"}},
                        "hn": {"adapter": "hn"}}}
    out, added, warnings = merge_watched(data, home)
    assert out["sources"]["gh"]["params"]["boards"] == ["acme", "newco"]       # lowercased for Greenhouse, no duplicate
    assert out["sources"]["single"]["params"]["boards"] == ["one", "two"]      # the singular board is kept
    assert added == {"gh": ["newco"], "single": ["two"]}
    assert data["sources"]["gh"]["params"]["boards"] == ["acme"]               # the caller's dict is untouched
    text = " | ".join(warnings)
    assert "'bad token'" in text and "'hn'" in text and "'ghost'" in text


def test_broken_overlay_never_stops_the_config(home):
    write_config(home)
    (home / OVERLAY).write_text("{not: [yaml")
    cfg = load_config(home, quiet_overlay=True)
    assert cfg.sources["acme-jobs"].params["boards"] == ["acme"] and any(OVERLAY in w for w in cfg.warnings)


def test_a_watched_board_joins_one_written_without_a_list():
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / OVERLAY).write_text(yaml.safe_dump({"jobs": [{"board": "newco"}]}))
        data, _, _ = merge_watched({"sources": {"jobs": {"adapter": "greenhouse", "params": {"boards": "acme"}}}}, Path(d))
    assert data["sources"]["jobs"]["params"]["boards"] == ["acme", "newco"]


def test_daemon_follows_boards_yaml(home):
    write_config(home)
    env = Env(home, dict(SAMPLE_ROUTES))
    assert env.scheduler.reload_sources() is False
    (home / OVERLAY).write_text(yaml.safe_dump({"acme-jobs": [{"board": "newco"}]}))
    assert env.scheduler.reload_sources() is True
    src = env.scheduler.cfg.sources["acme-jobs"]
    assert src.params["boards"] == ["acme", "newco"] and env.scheduler.cfg.watched == {"acme-jobs": ["newco"]}
    urls = [p.url for p in get_adapter("greenhouse").plan(src, {}, NOW)]
    assert any("/v1/boards/newco/jobs" in u for u in urls)


# --- the command ------------------------------------------------------------------------------------------------
@pytest.fixture
def cli(home, capsys, monkeypatch):
    from ninshubur.__main__ import main
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: NOW)
    write_config(home)
    write_profiles(home)

    def call(*args: str) -> tuple[int, str]:
        code = main(list(args))
        out = capsys.readouterr()
        return code, out.out + out.err

    return call


def _seed(home, *boards):
    env = Env(home, dict(SAMPLE_ROUTES))
    for i, (platform, board) in enumerate(boards):
        env.ingestor.store_boards("hn", [(platform, board, f"https://news.ycombinator.com/item?id={i}", f"{board} co")])
    env.conn.commit()
    return {r["board"]: r["id"] for r in rows(env.conn, "SELECT id, board FROM board_candidates")}


def test_list_watch_unwatch(cli, home, pauses):
    ids = _seed(home, ("greenhouse", "newco"), ("lever", "leverco"), ("greenhouse", "acme"))
    code, out = cli("sources", "boards", "--json")
    listed = {b["board"]: b for b in json.loads(out)}
    assert code == 0 and set(listed) == {"newco", "leverco"}       # acme is already in acme-jobs: not new
    code, out = cli("sources", "boards", "--all", "--json")
    assert {b["board"]: b["watched_by"] for b in json.loads(out)}["acme"] == "acme-jobs"

    # no terminal and no --yes: asks for --yes, writes nothing
    code, out = cli("sources", "boards", "--watch", str(ids["newco"]), "--replay", str(SAMPLES))
    assert code == 2 and "--yes" in out and not (home / OVERLAY).exists()
    fetches_before = [r.get("url", "") for r in read_jsonl(home / "logs" / "fetch.jsonl")]

    code, out = cli("sources", "boards", "--watch", str(ids["newco"]), "--yes", "--replay", str(SAMPLES))
    assert code == 0 and "3 open posting(s)" in out and "watching greenhouse board newco in source acme-jobs" in out
    assert read_watched(home).by_source["acme-jobs"][0]["board"] == "newco"
    audit = read_jsonl(home / "logs" / "boards.jsonl")
    assert audit[-1]["event"] == "watch" and audit[-1]["board"] == "newco" and audit[-1]["postings"] == 3
    assert load_config(home, quiet_overlay=True).sources["acme-jobs"].params["boards"] == ["acme", "newco"]
    assert len(read_jsonl(home / "logs" / "fetch.jsonl")) == len(fetches_before) + 1   # one preview fetch, only now
    code, out = cli("sources", "list")
    assert "+1 board(s) from boards.yaml" in out
    code, out = cli("sources", "boards", "--json")
    assert {b["board"] for b in json.loads(out)} == {"leverco"}

    code, out = cli("sources", "boards", "--unwatch", "newco")
    assert code == 0 and read_watched(home).by_source == {}
    assert read_jsonl(home / "logs" / "boards.jsonl")[-1]["event"] == "unwatch"
    code, out = cli("sources", "boards", "--unwatch", "acme")
    assert code == 2 and "config.yaml" in out                     # a hand-listed board is not ours to remove


def test_watch_refusals(cli, home):
    ids = _seed(home, ("lever", "leverco"), ("greenhouse", "newco"))
    code, out = cli("sources", "boards", "--watch", str(ids["leverco"]), "--yes")
    assert code == 2 and "no enabled source uses the lever adapter" in out and "sources add" in out
    code, out = cli("sources", "boards", "--watch", str(ids["newco"]), "--yes", "--into", "hn")
    assert code == 2 and "not an enabled greenhouse source" in out
    code, out = cli("sources", "boards", "--watch", "999", "--yes")
    assert code == 2 and "no board candidate #999" in out
    cli("stop", "test")
    code, out = cli("sources", "boards", "--watch", str(ids["newco"]), "--yes", "--replay", str(SAMPLES))
    assert code == 2 and "refused" in out and not (home / OVERLAY).exists()
    cli("resume")
    code, out = cli("sources", "boards", "--reject", str(ids["newco"]))
    assert code == 0 and "rejected 1" in out
    code, out = cli("sources", "boards")
    assert "newco" not in out


DAMAGED = {"another character set": "acme-jobs:\n- {board: keepme, from: André}\n".encode("cp1252"),
           "UTF-16": "acme-jobs:\n- {board: keepme}\n".encode("utf-16"),
           "broken YAML": b"acme-jobs:\n- {board: keepme\n- [\n",
           "a list": b"- keepme\n",
           "one bad entry": b"acme-jobs:\n- {board: keepme}\n- {board: 'not a name'}\n"}


@pytest.mark.parametrize("damage", DAMAGED)
def test_a_boards_file_that_cannot_be_read_is_never_written_over(cli, home, monkeypatch, damage):
    """A write puts back only the boards that were read, so with one entry unread every such board would be lost."""
    monkeypatch.setattr("ninshubur.boardcmd._preview", lambda *a: pytest.fail("the board was fetched before the file was read"))
    ids = _seed(home, ("greenhouse", "newco"))
    (home / OVERLAY).write_bytes(DAMAGED[damage])
    for args in (("--watch", str(ids["newco"]), "--yes", "--replay", str(SAMPLES)), ("--unwatch", "keepme")):
        code, out = cli("sources", "boards", *args)
        line = out.splitlines()[-1]
        assert code == 2 and line.startswith(f"refused: {home / OVERLAY} ") and "nothing was written" in line, out
        assert "Traceback" not in out and (home / OVERLAY).read_bytes() == DAMAGED[damage]
    assert not (home / "logs" / "boards.jsonl").exists()


def test_a_boards_file_damaged_during_the_question_is_not_written_over(cli, home, monkeypatch):
    ids = _seed(home, ("greenhouse", "newco"))

    def preview(*a):
        (home / OVERLAY).write_bytes(DAMAGED["another character set"])
        return 1, [], None
    monkeypatch.setattr("ninshubur.boardcmd._preview", preview)
    code, out = cli("sources", "boards", "--watch", str(ids["newco"]), "--yes")
    assert code == 2 and "nothing was written" in out and (home / OVERLAY).read_bytes() == DAMAGED["another character set"]


def test_scan_stored_backfills_without_fetching(cli, home):
    code, _ = cli("run", "--replay", str(SAMPLES))
    assert code == 0
    env = Env(home, {})
    (uid,) = [r["uid"] for r in rows(env.conn, "SELECT uid FROM items WHERE source='hn' AND tainted=0 "
                                               "AND kind IN ('hiring','social','service_request') LIMIT 1")]
    env.conn.execute("UPDATE items SET text = text || ' https://jobs.ashbyhq.com/zeta' WHERE uid=?", (uid,))
    env.conn.commit()
    fetches = len(read_jsonl(home / "logs" / "fetch.jsonl"))
    code, out = cli("sources", "boards", "--scan-stored")
    assert code == 0 and "1 new board mention(s)" in out
    code, out = cli("sources", "boards", "--scan-stored")
    assert "0 new board mention(s)" in out                        # idempotent
    assert len(read_jsonl(home / "logs" / "fetch.jsonl")) == fetches
    code, out = cli("sources", "boards", "--json")
    assert [b["board"] for b in json.loads(out)] == ["zeta"]
