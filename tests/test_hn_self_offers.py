# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A Hacker News comment in which a person offers their own work is not stored; the sweep and ``forget person`` remove the
ones stored earlier. Company posts stay, with their application address. Every comment here is invented."""
from __future__ import annotations

import json

import pytest

from ninshubur import erase
from ninshubur.__main__ import main
from ninshubur.adapters.base import get_adapter
from ninshubur.db import connect, rows
from ninshubur.fetch import Fetched, FetchPlan
from ninshubur.items import DateRef, EntityRef, Item
from ninshubur.selfoffer import is_self_offer
from tests.conftest import NOW, Env, grep_home, write_config, write_profiles

OFFERS = [
    "We are two developers. SEEKING WORK | Vue and Django",
    "SEEKING WORK | Location: 9 Invented Street, Exford | born 1988 | ada@example.org | +1 555 010 0100",
    "seeking work: front-end developer, remote.",
    "SEEKING WORK - Brass Owl agency, we build web apps. hi@brassowl.example",
    "Madrid | SEEKING WORK | Data analyst",
    "*SEEKING WORK* sysadmin, part time",
    "Location: Kyiv Remote: yes Willing to relocate: yes Technologies: PHP",
    "Remote: yes Technologies: Scala Résumé/CV: example.com/r.pdf",
    "I am a designer looking for work. bo@example.com",
    "I'm currently looking for a new position in DevOps.",
    "I'm available for contract work from May.",
    "I am open to new opportunities, mostly backend.",
    "Hire me, I write good documentation.",
    "I’m seeking freelance gigs in video editing.",
    "We are a boutique studio and we're available for new projects. s@example.io",
    "I am searching for an internship in data science.",
    "SEEKING WORK | SEO consultant | EU",
]
NOT_OFFERS = [
    "Acme Inc | SDR | Remote | jobs@acme.example",
    "Nimbus | Head of Growth | Berlin | Series A, 40 people.",
    "SEEKING FREELANCER | Remote | Need a Django developer. c@example.com",
    "I'm looking for a freelance designer for our launch.",
    "I am looking for a co-founder for a climate idea. e@example.org",
    "We are looking for new teammates. careers@pine.example",
    "Is this position still open? I sent an email on Monday.",
    "Pine | Sales | If you're looking for work, apply: jobs@pine.example",
    "Elm | Engineer | We don't consider SEEKING WORK agencies. hr@elm.example",
    "Oak | Marketing | I'm the hiring manager, write me: m@oak.example",
    "Fir | SRE | Location: Rome Remote: no Send your CV: fir@fir.example",
    "I'm looking for a contract developer for three weeks.",
    "Our team is hiring, and I'm happy to answer questions.",
]
OFFER = "SEEKING WORK | Location: 9 Invented Street, Exford | born 1988 | ada.quillon@example.org | +1 555 010 0100 | Ada Quillon"
POST = "Acme Inc | Sales Development Representative | Lisbon | Apply: jobs@acme.example"
PRIVATE = ("Invented Street", "ada.quillon@example.org", "555 010 0100", "Quillon", "ada_q")


@pytest.mark.parametrize("text", OFFERS)
def test_a_self_offer_is_recognised(text):
    assert is_self_offer(text)


@pytest.mark.parametrize("text", NOT_OFFERS)
def test_a_post_or_reply_is_not_a_self_offer(text):
    assert not is_self_offer(text)


def _comments(*pairs) -> bytes:
    hits = [{"objectID": str(49922800 + n), "story_id": 49922569, "author": a, "created_at": "2026-10-02T08:00:00Z", "comment_text": t}
            for n, (a, t) in enumerate(pairs)]
    return json.dumps({"hits": hits, "nbHits": len(hits), "page": 0, "hitsPerPage": 200}).encode()


def _ingest(env: Env, body: bytes):
    a, src = get_adapter("hn"), env.cfg.sources["hn"]
    plan = FetchPlan(url="https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_49922569", key="hn:comments:49922569",
                     schema="hn_comment.v1")
    got = Fetched(plan=plan, status=200, body=body, headers={"content-type": "application/json"}, changed=True, fetched_at=NOW)
    env.ingestor.ensure_source(src, a.spec)
    env.ingestor.ingest(src, a.spec, a.parse(src, got, NOW), got)
    env.conn.commit()


def test_a_self_offer_never_reaches_disk(home):
    write_config(home)
    env = Env(home, {})
    _ingest(env, _comments(("ada_q", OFFER), ("acme_cto", POST)))
    stored = rows(env.conn, "SELECT kind, text FROM items")
    assert [(r["kind"], "jobs@acme.example" in r["text"]) for r in stored] == [("hiring", True)]
    for needle in PRIVATE:
        assert grep_home(home, needle) == [], needle


def _old_row(env: Env, cid: str, author: str, text: str, kind: str = "social", **attrs):
    """A row as an earlier version stored it: straight into the table, past today's gate."""
    company = attrs.get("company")
    it = Item(uid=f"hn:comment:{cid}", source="hn", kind=kind, title=text[:80], url=f"https://news.ycombinator.com/item?id={cid}",
              text=text, published_at=NOW, dates=[DateRef("posted", NOW)], legal_basis="public_business_info", tier=3,
              entities=[EntityRef(type="company", name=company, key=f"company:{company.lower().replace(' ', '-')}")] if company else [],
              attrs={"hn_id": cid, "story_id": 49922569, "author": author, **attrs})
    env.ingestor._store_item(it, env.cfg.sources["hn"], NOW, held=False)
    env.conn.commit()


@pytest.fixture
def old(home):
    write_config(home)
    write_profiles(home)
    env = Env(home, {})
    env.ingestor.ensure_source(env.cfg.sources["hn"], get_adapter("hn").spec)
    _old_row(env, "1", "ada_q", OFFER, classification="SEEKING_WORK")
    _old_row(env, "2", "bo_w", "I'm looking for work. Bo Wrenfield, bo@example.org", classification="OTHER")
    _old_row(env, "3", "acme_cto", POST, kind="hiring", classification="HIRING", company="Acme Inc")
    _old_row(env, "4", "elm_hr", "Elm | Engineer | We don't consider SEEKING WORK agencies. Ada Quillon hires: hr@elm.example",
             classification="SEEKING_WORK")
    return env


def _ids(conn):
    return sorted(r["uid"].rsplit(":", 1)[1] for r in rows(conn, "SELECT uid FROM items"))


def test_the_sweep_removes_stored_self_offers(old):
    done = erase.sweep(old.conn, old.policy, NOW + 60)
    assert done["self_offer_comments"] == 2
    assert _ids(old.conn) == ["3", "4"]
    for needle in ("Invented Street", "Wrenfield", "bo_w"):
        assert grep_home(old.home, needle) == [], needle
    assert erase.sweep(old.conn, old.policy, NOW + 120).get("self_offer_comments", 0) == 0


def test_a_self_offer_once_read_as_a_company_leaves_no_company(old):
    _old_row(old, "5", "cy", "Cy Fernlow | Sales | I am looking for work", kind="hiring", classification="HIRING", company="Cy Fernlow")
    erase.sweep(old.conn, old.policy, NOW + 60)
    assert [r["name"] for r in rows(old.conn, "SELECT name FROM entities")] == ["Acme Inc"]
    assert grep_home(old.home, "Fernlow") == []


def test_sweep_dry_run_shows_them_and_changes_nothing(old, capsys):
    assert main(["sweep", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "item?id=1" in out and "item?id=2" in out and "item?id=3" not in out and "item?id=4" not in out
    assert "nothing changed" in out
    assert _ids(connect(old.home)) == ["1", "2", "3", "4"]


def test_sweep_command_asks_and_then_removes(old, capsys):
    assert main(["sweep"]) == 2  # not at a terminal, no --yes
    assert _ids(connect(old.home)) == ["1", "2", "3", "4"]
    assert main(["sweep", "--yes"]) == 0
    assert _ids(connect(old.home)) == ["3", "4"]


@pytest.mark.parametrize("name", ["Ada Quillon", "ada_q"])
def test_forget_person_removes_their_self_offer(old, name, capsys):
    assert main(["forget", "person", name, "--dry-run"]) == 0
    assert "item?id=1" in capsys.readouterr().out
    assert _ids(connect(old.home)) == ["1", "2", "3", "4"]
    assert main(["forget", "person", name, "--yes"]) == 0
    assert _ids(connect(old.home)) == ["2", "3", "4"]  # the company post that names them is counted, not removed
    assert grep_home(old.home, "Invented Street") == []
