# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Redaction: contact details go, the rest of the line stays readable, and a second pass changes nothing."""
from __future__ import annotations

import pytest

from ninshubur.analyze.qualify import _flat
from ninshubur.redact import PLACEHOLDERS, redact

CASES = [
    ("Apply to jobs@acme.example or ask Sam", "Apply to [email] or ask Sam", {"email": 1}),
    ("mail first.last+hiring@mail.acme.example.", "mail [email].", {"email": 1}),
    ("write to jobs at acme dot example today", "write to [email] today", {"email": 1}),
    ("careers [at] acme [dot] co [dot] uk", "[email]", {"email": 1}),
    ("founders(at)acme(dot)example", "[email]", {"email": 1}),
    ("Details: https://acme.example/careers?id=7#top and more", "Details: [link] and more", {"link": 1}),
    ("see www.acme.example/jobs (remote)", "see [link] (remote)", {"link": 1}),
    ("ftp://files.acme.example/x.pdf", "[link]", {"link": 1}),
    ("Read https://acme.example/jobs. Then apply!", "Read [link]. Then apply!", {"link": 1}),
    ("ping @sam_dev or @acme-hq on the usual place", "ping [handle] or [handle] on the usual place", {"handle": 2}),
    ("call +381 21 555 0100 after ten", "call [phone] after ten", {"phone": 1}),
    ("tel (555) 010-0199.", "tel [phone].", {"phone": 1}),
    ("tel 555.010.0199", "tel [phone]", {"phone": 1}),
    ("a@b.example, https://x.example, @sam, +44 20 7946 0000", "[email], [link], [handle], [phone]",
     {"email": 1, "link": 1, "handle": 1, "phone": 1}),
]


@pytest.mark.parametrize("raw, want, counts", CASES)
def test_contact_details_are_replaced_and_counted(raw: str, want: str, counts: dict):
    r = redact(raw)
    assert r.text == want and r.counts == counts and r.total == sum(counts.values())


@pytest.mark.parametrize("raw", [
    "Senior Engineer, Platform (Remote, EMEA)",
    "Salary 120000 - 150000 EUR, or $120,000-$150,000",
    "Founded 2019, Series B 2024-2026, 250 people",
    "Python 3.11.4 and PostgreSQL 16.2 on 10.0.0.1",
    "Great at scale; a dot plot is fine; look at the team page",
    "acme.example builds C++ tooling; rating 4.5/5",
    "Order #1234567890 shipped; ISO 8601 date 2026-11-13 23:10",
    "Office hours 9-17, 40 h/week, 100% remote",
    "We pay 1,500-2,500 a month",
    "Posted 13.11.2026 23:10, closes 01/12/2026 18:00",
])
def test_ordinary_text_is_left_alone(raw: str):
    r = redact(raw)
    assert r.text == raw and r.counts == {}


def test_a_second_pass_changes_nothing():
    for raw, _, _ in CASES:
        once = redact(raw)
        twice = redact(once.text)
        assert twice.text == once.text and twice.counts == {}
    assert all(redact(p).counts == {} for p in PLACEHOLDERS.values())


def test_empty_and_none():
    assert redact(None).text == "" and redact("").counts == {} and redact("").total == 0


def test_no_address_survives_in_a_mixed_post():
    post = ("Acme | Remote (EU) | Full-time | https://acme.example/jobs\n"
            "We build data tools. Email sam.lee@acme.example or DM @samlee; phone +1 (555) 010-0199.\n"
            "Alternatively: careers at acme dot example.")
    out = redact(post).text
    for leak in ("acme.example/jobs", "sam.lee@", "@samlee", "010-0199", "acme dot example"):
        assert leak not in out
    assert out.startswith("Acme | Remote (EU) | Full-time | [link]")


# A personal profile address written without "https://" or "www.".
BARE_PROFILES = [
    ("linkedin.com/in/ada-sample", "[link]"),
    ("Profile: linkedin.com/in/ben-invented/ (open)", "Profile: [link] (open)"),
    ("m.linkedin.com/in/cara-madeup", "[link]"),
    ("uk.linkedin.com/in/dan-notreal", "[link]"),
    ("rs.linkedin.com/in/eva-fiction?trk=x#about", "[link]"),
    ("LINKEDIN.COM/IN/FAY-SAMPLE", "[link]"),
    ("LinkedIn.com/In/Gus-Invented.", "[link]."),
    ("(linkedin.com/in/hal-madeup)", "([link])"),
    ("[linkedin.com/in/ida-notreal]", "[[link]]"),
    ("<linkedin.com/in/jon-fiction>", "<[link]>"),
    ('"linkedin.com/in/kim-sample"', '"[link]"'),
    ("see linkedin.com/in/lea-invented, then apply", "see [link], then apply"),
    ("is it linkedin.com/in/max-madeup?", "is it [link]?"),
    ("reach me:linkedin.com/in/nia-notreal!", "reach me:[link]!"),
    ("//linkedin.com/in/oto-fiction", "//[link]"),
    ("Ada Sample -linkedin.com/in/ada-sample", "Ada Sample -[link]"),
    ("_linkedin.com/in/ben-invented", "_[link]"),
    ("профильlinkedin.com/in/cara-madeup", "профиль[link]"),
    ("linkedin.com/pub/pia-sample/1/2b/3c4", "[link]"),
    ("linkedin.com/in/%D0%B0%D0%BD%D0%B0", "[link]"),
    ("linkedin.com/in/żaneta-invented-12a", "[link]"),
    ("Acme|linkedin.com/in/rex-madeup|Remote", "Acme|[link]"),
    ("mobile.linkedin.com/in/sia-notreal", "mobile.[link]"),
    ("first linkedin.com/in/tom-fiction and uk.linkedin.com/in/una-sample", "first [link] and [link]"),
    ("hyphenated_and_dots: linkedin.com/in/vic.sample_2;", "hyphenated_and_dots: [link];"),
]


@pytest.mark.parametrize("raw, want", BARE_PROFILES)
def test_bare_profile_addresses_are_replaced(raw: str, want: str):
    r = redact(raw)
    assert r.text == want and r.counts == {"link": want.count("[link]")}
    assert redact(r.text).text == r.text


@pytest.mark.parametrize("raw", [
    "linkedin.com/company/acme-invented",
    "uk.linkedin.com/company/acme-invented/jobs",
    "linkedin.com/jobs/view/1234567",
    "linkedin.com/school/invented-university",
    "linkedin.com/showcase/acme-tools",
    "linkedin.com/feed/",
    "linkedin.com",
    "linkedin.com/in/",
    "linkedin.com/in/.",
    "Paste your linkedin.com/in/ address into the form",
    "We post roles on LinkedIn and on our own page",
    "notlinkedin.com/in/ada-sample",
    "not-linkedin.com/in/ada-sample",
    "linkedin.com.acme.example/in/ada-sample",
    "linkedin.company/in/ada-sample",
    "acme.example/jobs/platform-engineer",
    "acme.example/in/office",
    "careers.acme.example/openings?id=7",
    "jobs.lever.co/acme-invented/0000",
    "boards.greenhouse.io/acmeinvented/jobs/1",
    "Work in/around Berlin, in/out days are flexible",
    "Our stack: Linux, Postgres, and LinkedIn/Indeed ads.",
    "Join us in.Get started/in minutes",
    "Built with node.js/TypeScript and in-house tools",
])
def test_company_job_and_plain_text_stay(raw: str):
    r = redact(raw)
    assert r.text == raw and r.counts == {}


@pytest.mark.parametrize("hidden", ["\u200b", "\u200c", "\u2060", "\ufeff", "\u00ad", "\u200b" * 5])
def test_a_bare_profile_address_broken_by_hidden_characters_does_not_reach_a_model(hidden: str):
    line, n = _flat(f"ask linked{hidden}in.com/in/ada{hidden}-sample today", 200)
    assert line == "ask [link] today" and n == 1
