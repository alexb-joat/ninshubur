# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Of the comments in the hiring threads only a company's job ad and a request to hire are stored; the rest leaves a count.
Every comment here is invented."""
from __future__ import annotations

import time

import pytest

from ninshubur.adapters.base import get_adapter
from ninshubur.config import SourceConfig
from ninshubur.fetch import Fetched, FetchPlan
from ninshubur.selfoffer import sort_comment
from tests.conftest import NOW
from tests.test_hn_self_offers import _comments

ADS = [
    "Fernwick Labs | Backend Engineer | Remote (EU) | Full-time | We build timetables for ferries. Apply: jobs@fernwick.example",
    "Oriel Grid | Data Engineer | Oslo | ONSITE | 700-850k NOK | Python, Airflow. Contact hanne@orielgrid.example",
    "We're hiring two firmware engineers in Eindhoven: https://copperline.example/careers",
    "Hi, I'm the CTO at Lintel. We're hiring two backend developers in Prague, write to me: cto@lintel.example",
    "Cobble | Product Engineer | NYC | In person | We are 12 people building tools for masons. Reach me at ann@cobble.example",
    "Quoin | Full-stack Developer | Remote | Full-time | Quoin makes scheduling software for clinics. talk@quoin.example",
    "Senior Reliability Engineer @ Pellucid. You will run 400 nodes across three regions. Remote.",
    "Tern & Vale is looking for a technical writer in Cork. Send your CV to people@ternvale.example",
    "Wir suchen eine Entwicklerin (m/w/d) in Bremen. Bewerbung an jobs@hafenwerk.example",
    "Buscamos una persona de soporte en Bilbao. Envía tu CV a empleo@riaverde.example",
    "Компания «Пример» ищет инженера в Казань, резюме на hr@primer.example",
]
REQUESTS = [
    "SEEKING FREELANCER | Remote | Shopify theme fixes, two weeks | ops@larkmere.example",
    "Looking for someone to move our shop to a new host. Our budget is 900 EUR.",
    "Can anybody recommend a freelancer for a small logo?",
]
NEITHER = [
    "",
    "Great thread, thanks.",
    "Is anyone else finding this month's thread shorter than usual?",
    "Ada Invented | Designer | Lisbon | Remote US, full-time",
    "Ada Invented | Backend engineer | Remote | Python, Go, 9 years",
    "Contractor | React, Node | EU hours | 60 EUR/h",
    "Ten years of COBOL, mainframes and patience. ada@example.org",
    "Looking for a team that needs a Go developer. 8 years.",
    "Our team was cut and we want to stay together, three mobile devs. trio@example.org",
    "We are hiring nobody, we are two devs who need work. duo@example.org",
    "Need a website? I build them. My portfolio is at ada.example",
    "Suche Stelle als Entwickler in Köln, Bewerbungsunterlagen auf Anfrage. ada@example.org",
    "Necesito un trabajo de programador, tengo experiencia. ada@example.org",
    "Potrzebuję pracy, testuję aplikacje. ada@example.org",
    "Ищу работу, верстаю сайты, резюме на ada@example.org",
    "Two of us, ex-fintech, we want our next adventure together. Kotlin and Swift. pair@example.org",
    "Join us? No, let us join you! Three QA folks from Porto, qa3@example.org",
    "Now hiring managers ignore anyone over 50. Mainframe veteran, bert@example.org",
    "Our client left and we have empty weeks. Our studio needs a designer's dream brief. studio@example.org",
    "We're a couple of illustrators, our budget friendly packs start at $200. ink@example.org",
    "Visa sponsorship possible? Go developer from Tbilisi, nino@example.org",
    "Entwickler, Leipzig, C# und Azure, ab Januar verfügbar. Bewerbungsmappe auf Wunsch. olaf@example.org",
    "Buscamos clientes: somos dos programadores de Quito. dosq@example.org",
    "Делаем сайты под ключ, команда из трёх человек. Ищем заказы. tri@example.org",
    "Seeking a manager that values quiet testers. quiet@example.org",
    "We need an engineer's challenge, the two of us. pals@example.org",
    "Our budget is tight at home, so any night shift helps. Java. nita@example.org",
    "Apply now, they said. So here is a tired accountant from Riga: acc@example.org",
    "Wir suchen Projekte als Entwickler-Duo. duo2@example.org",
    "Buscamos proyecto, dos desarrolladores de Rosario. ros@example.org",
    "Ищем команду, два разработчика из Томска. tomsk@example.org",
    "Szukamy firmy, dwóch programistów z Gdyni. gd@example.org",
    "Contractor since 2009 | Firmware | Hybrid | Aachen | cont@example.org",
    "Marlow | Platform engineer | Ghent | full-time | marlow@example.org",
    "Freed up unexpectedly, so if someone needs a technical editor for a book, say hello.",
    "Rask & Datter | Translation | Remote | our rates start at 0.10 EUR a word | rask@example.org",
    "Hledám práci, dělám weby. ada@example.org",
]


@pytest.mark.parametrize("text", ADS)
def test_a_job_ad_is_an_ad(text):
    assert sort_comment(text) == "ad"


@pytest.mark.parametrize("text", REQUESTS)
def test_a_request_to_hire_is_a_request(text):
    assert sort_comment(text) == "request"


@pytest.mark.parametrize("text", NEITHER)
def test_anything_else_or_a_doubt_is_neither(text):
    assert sort_comment(text) == "neither"


@pytest.mark.parametrize("words", ["-", "a ", "1 ", "I ", "we need ", "our team ", "looking for a ", "Seeks ", "@a", "a@b.c ", "ищу ", "+1 (", "| "])
def test_a_hostile_comment_is_sorted_quickly(words):
    """20,000 characters, five times what a stored comment holds."""
    text, took = words * (20000 // len(words)), []
    for _ in range(3):
        start = time.process_time()
        sort_comment(text)
        took.append(time.process_time() - start)
    assert min(took) < 0.8


def _labels(texts: list[str], **params) -> list[str]:
    a = get_adapter("hn")
    src = SourceConfig(name="hn", adapter="hn", params=params, trust={"legal_basis": "public_business_info"})
    plan = FetchPlan(url="https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_1", key="hn:comments:1", schema="hn_comment.v1")
    body = _comments(*((f"user_{n}", t) for n, t in enumerate(texts)))
    got = Fetched(plan=plan, status=200, body=body, headers={"content-type": "application/json"}, changed=True, fetched_at=NOW)
    return [i.attrs["classification"] for i in a.parse(src, got, NOW).items]


TALK = [NEITHER[1], NEITHER[2]]
PEOPLE = ["Ping me on Telegram, @ada_invented", "Eight years of Go behind me and a free spring", "My brother is a welder in Exford",
          "Ищу проекты, пишите в личку", NEITHER[7], NEITHER[8]]


def test_keep_talk_keeps_small_talk_and_still_no_person():
    assert _labels(TALK + PEOPLE, keep_talk=True) == ["OTHER"] * 2 + ["UNCLEAR"] * len(PEOPLE)


@pytest.mark.parametrize("value", [None, False, "yes", 1, "true"])
def test_small_talk_is_dropped_unless_keep_talk_is_true(value):
    assert _labels(TALK, keep_talk=value) == ["UNCLEAR"] * 2


def test_a_changed_keep_talk_reads_the_threads_again():
    assert "keep_talk" in get_adapter("hn").read_params
