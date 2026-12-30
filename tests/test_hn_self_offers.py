# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A Hacker News comment in which a person offers their own work is not stored; ``sweep`` by hand and ``forget person`` remove the
ones stored earlier. Company posts stay, with their application address. Every comment here is invented."""
from __future__ import annotations

import json
import re
import time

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
    # wordings the first patterns missed, one of each kind
    "St. Louis, MO. Seeking freelance work. nell@example.org",
    "Location: Bristol Remote: yes Relocation: open Technologies: C++ Resume: hugh.example/r.pdf Email: hugh@example.com",
    "I'm a student looking for a summer internship in embedded systems.",
    "Available for freelance work. Motion design and video.",
    "I do logo and icon design. Portfolio: tinyfoxmark.example, email hey@tinyfoxmark.example",
    "I'm interested in this position. My email is femi.a@example.org",
    "Our studio is looking for new clients. Branding and web. hi@fernandflint.example",
    "My wife is looking for a job in UX research. Her email: noor.v@example.org",
    "Product designer | Remote | Open to work | Portfolio: signe.example",
    "Senior Vue developer. 10+ years. EU time zone. bogdan@example.org",
    "Is this role open to someone in Peru? I've got ten years of .NET. inti@example.com",
    "I'm between contracts and can start on Monday. SRE. 555 010 0171",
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
    "I'm looking for a role description, the link only shows the company page.",
    "I'm looking for work-life balance, and most posts don't mention it.",
    "I am open to work permits questions, but ask our HR team first.",
    "Yarrow | Developer | Remote I'm available immediately for calls with candidates. tess@yarrow.example",
    "Onyx | SEEKING FREELANCER | I'm looking for remote contract work to be done on our API. dev@onyxmill.example",
    "People seeking work should post in the other thread.",
    "Hi, I'm Dev, engineering lead at Pikework. We're looking for a senior Elixir engineer. Write to dev@pikework.example",
    "I'm looking for freelance work done on my garden app, iOS. Contact: gus@example.net",
    "I've been here for two years. Ask me anything about the team: lin@linnet.example",
    "Role: Go developer Location: Madrid Remote: yes, in Spain Relocation: yes Contact: go@almenara.example",
    # numbers that are no phone number: a date range, a year range, a price range, an IP address
    "The outage lasted from 2026-11-03 to 2026-11-05 and nobody noticed.",
    "I lived there 2009 - 2014 and the trams ran all night.",
    "Rent there is 1200 - 1500 a month these days.",
    "Try 192.168.100.200 in the browser, the router answers there.",
    "The router (192.168.100.200) answers there.",
    "I lived there (2009 - 2014) and the trams ran all night.",
    "The outage lasted 03.11.2026 - 05.11.2026 and nobody noticed.",
    "Nobody noticed the outage of 03-11-2026.",
    "Rent there is 800 - 1200 a month these days.",
    "The old town had 90 000 - 120 000 visitors.",
    "The book is ISBN-13 978-0-00-000000-2 and still in print.",
    "The trams stopped for COVID-19 2020 - 2021 and came back.",
    # a slash or a longer dash in a date, a season, a range
    "The outage lasted 03/11/2026 - 05/11/2026 and nobody noticed.",
    "The outage lasted 2026/11/03 - 2026/11/05 and nobody noticed.",
    "The fair ran 11/29 - 12/03 and nobody noticed.",
    "They played there in 2025/26 2026/27 as well.",
    "The rule held 01/2026 - 03/2027 and then went.",
    "I lived there 2009 \u2013 2014 and the trams ran all night.",
    "The part on pages 1234\u20131257 is the best one.",
    "Rent there is 1 200 \u2013 1 500 a month these days.",
    # a company that seeks somebody
    "Tamarisk Labs seeks a Go engineer in Berlin, mail sam@example.org",
    "Tamarisk Labs seeks experienced backend developers in Berlin, mail sam@example.org",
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


@pytest.mark.parametrize("number", ["+1 555 010 0171", "(555) 010-0171", "555-010-0171", "555.010.0171", "+44 20 7946 0000", "5550100171",
                                    "01.61.49.60.00", "55.50.10.71", "0161-496-0000", "Tel-555-010-0171", "Tel.0161 496 0000", "-555 010 0171",
                                    "978-555-0171", "5501-0171", "1800-120 300", "Tel-01 61 49 60 00",
                                    "0171/3920 417", "0171/3920417", "0171 / 39 20 417", "064/555-017", "+381 64/555-0171", "+49 (0)171/3920417",
                                    "(0171)/3920417", "06/12 34 56 78", "555/010-0171",
                                    "0171\u20133920417", "555\u2011010\u20110171", "555\u2212010\u22120171"])
def test_a_phone_number_still_marks_a_self_offer(number):
    assert is_self_offer(f"SRE, ten years, can start on Monday. {number}")


@pytest.mark.parametrize("words", ["seeks on-site work", "seeks work as a designer", "seeks an engineer role", "seeks a new job as an editor",
                                   "seeks to work as a developer", "seeks full-time remote work", "ready for on-site or remote", "prefers onsite"])
def test_a_person_who_seeks_work_is_still_a_self_offer(words):
    assert is_self_offer(f"Go engineer, ten years in Exford, {words}. ada@example.org")


@pytest.mark.parametrize("words", ["we do ", "we build ", "agency ", "I applied "])
def test_repeated_pitch_words_are_judged_quickly(words):
    """The filter sees a comment before it is cut to 4,000 characters. 20,000 of these took 0.6 to 1.4 s."""
    text = "ada@example.org " + words * (20000 // len(words))
    took = []
    for _ in range(3):
        start = time.process_time()
        is_self_offer(text)
        took.append(time.process_time() - start)
    assert min(took) < 0.3


def test_pitch_words_far_apart_still_mark_a_self_offer():
    assert is_self_offer("We build small sites. " + "Trams run here all night. " * 60 + "All of it for startups. ada@example.org")


def test_a_long_run_of_dashes_is_judged_quickly():
    """4,000 characters is the most a stored comment holds. This run took over 200 ms, so a page of 200 such comments took 43 s."""
    took = []
    for _ in range(5):
        start = time.process_time()
        assert not is_self_offer("-" * 4000)
        took.append(time.process_time() - start)
    assert min(took) < 0.1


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


def _by_hand(env, now):
    """The sweep as the ``sweep`` command makes it: with the ids a person was shown."""
    return erase.sweep(env.conn, env.policy, now, offers={o["id"] for o in erase.self_offers(env.conn)})


def test_the_sweep_removes_stored_self_offers(old):
    done = _by_hand(old, NOW + 60)
    assert done["self_offer_comments"] == 2
    assert _ids(old.conn) == ["3", "4"]
    for needle in ("Invented Street", "Wrenfield", "bo_w"):
        assert grep_home(old.home, needle) == [], needle
    assert _by_hand(old, NOW + 120).get("self_offer_comments", 0) == 0


def test_a_self_offer_once_read_as_a_company_leaves_no_company(old):
    _old_row(old, "5", "cy", "Cy Fernlow | Sales | I am looking for work", kind="hiring", classification="HIRING", company="Cy Fernlow")
    _by_hand(old, NOW + 60)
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


# --- nothing stored is deleted without the person's own command (second reader, 25 Dec) ---
COMPANY = ("Oakline | Growth Lead | Remote. I'm Dana, the founder, and I'm available for new questions here all day. "
           "Apply: jobs@oakline.example")


def test_the_hourly_sweep_deletes_no_stored_self_offer(old):
    assert "self_offer_comments" not in (erase.sweep_if_due(old.conn, old.policy, NOW + 60) or {})
    assert "self_offer_comments" not in erase.sweep(old.conn, old.policy, NOW + 7200)
    assert _ids(old.conn) == ["1", "2", "3", "4"]


def test_status_counts_the_waiting_ones(old, capsys):
    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "2 stored comment(s)" in out and "ninshubur sweep --dry-run" in out


def test_the_command_says_how_many_rows_go_and_which_companies(old, capsys):
    _old_row(old, "5", "cy", "Cy Fernlow | Sales | I am looking for work", kind="hiring", classification="HIRING", company="Cy Fernlow")

    def total():
        names = [r["name"] for r in rows(old.conn, "SELECT name FROM sqlite_master WHERE type='table' AND name != 'meta'")]
        return sum(rows(old.conn, f"SELECT COUNT(*) AS n FROM {n}")[0]["n"] for n in names)  # noqa: S608 — names from the schema

    before = total()
    assert main(["sweep", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert total() == before
    assert "company record: Cy Fernlow" in out and "matched: \"I am looking for work\"" in out
    said = int(re.search(r"(\d+) database row\(s\) will be removed", out).group(1))
    assert main(["sweep", "--yes"]) == 0
    assert before - total() == said > 0


def test_a_company_post_and_its_company_survive(old):
    assert not is_self_offer(COMPANY)
    _old_row(old, "6", "dana", COMPANY, kind="hiring", classification="HIRING", company="Oakline")
    assert main(["sweep", "--yes"]) == 0
    assert "6" in _ids(connect(old.home))
    assert "Oakline" in [r["name"] for r in rows(connect(old.home), "SELECT name FROM entities")]


@pytest.mark.parametrize("text", [
    "I'm available for new questions about the role.",
    "We never hire me-too managers.",
    "Pine | Engineer | Send your Resume/CV: hr@pine.example and apply today",
    "Elm | Sales | Apply at elm.example. Willing to relocate: we pay for it",
    "Fir | SRE | We are hiring. I'm looking for work samples, send them",
    "I'm looking for a developer for this role.",
])
def test_wordings_the_reader_found_wrongly_dropped(text):
    assert not is_self_offer(text)


@pytest.mark.parametrize("text", [
    "I am looking for a Senior Backend Engineer role.",
    "I'm a senior developer looking for remote React work.",
    "I'm looking for a data platform job.",
    "I'm available for new contracts.",
])
def test_common_offers_the_reader_found_kept(text):
    assert is_self_offer(text)


@pytest.mark.parametrize("text", [
    "Acme | SDR | Remote. Please include in your email: Resume/CV: and two lines about you.",
    "Nimbus | Sales | Lisbon. Willing to relocate: we pay for it.",
    "Pine | Engineer | Oslo. No agencies, and no SEEKING WORK | posts in this thread.",
    "Cedar | Marketing. We're taking on new clients faster than we can hire",
    "Birch | Backend. We are available for work trials of one week, paid.",
])
def test_a_company_post_without_hiring_words_survives_too(text):
    assert not is_self_offer(text)
