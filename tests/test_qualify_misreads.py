# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Qualifier misreads: what the code decides so that a model is not led to a wrong yes.

Two misreads were seen in a run on a small local model: a role open only in another region read as open to a
person elsewhere, and a support role read as the engineering work the question asked for. A model's judgement
cannot be tested here; these tests pin what code decides: that the place and the kind of role reach the model
once and plainly, and that crawler keywords are not passed off as the roles a company named. All fixtures are
made up."""
from __future__ import annotations

import pytest

from ninshubur.analyze import qualify as Q
from ninshubur.db import j
from ninshubur.profiles import Qualify
from tests.conftest import NOW

QUAL = Qualify(question="Could this employer plausibly hire an engineer based in Elbonia, working remotely?",
               labels=("yes", "no", "unsure"), subject="employer",
               must=("an open role is engineering work", "that role can be done remotely from Elbonia"),
               must_not=("the only open roles are sales roles",))


def posting(i: int, title: str, attrs: dict, text: str = "") -> dict:
    return {"id": i, "kind": "hiring", "source": "board", "title": title, "text": text, "attrs": j(attrs),
            "published_at": NOW, "first_seen_at": NOW, "tainted": 0, "held": 0, "person_data": 0}


def keyword_post() -> dict:
    """A post whose title and roles attribute are the crawler's own matched keywords, as a free-text board gives them."""
    return posting(1, "Acme Widgets: engineer, ai, backend",
                   {"board": "acme", "roles": ["engineer", "ai", "backend", "platform"]},
                   "Acme Widgets | Support Engineer | Remote (US based) | Full-time We build widgets.")


def structured_post() -> dict:
    return posting(2, "Technical Support Engineer",
                   {"location": "Remote (US)", "department": "Support Engineering", "workplace": "Remote",
                    "employment": "FullTime", "remote": True})


def test_the_places_and_the_kind_of_role_reach_the_line():
    line, _ = Q.evidence_line(structured_post())
    assert "Technical Support Engineer" in line
    assert "location: Remote (US)" in line
    assert "department: Support Engineering" in line
    text_line, _ = Q.evidence_line(keyword_post())
    assert "Support Engineer | Remote (US based)" in text_line


def test_crawler_keywords_are_shown_once_and_not_called_roles():
    line, _ = Q.evidence_line(keyword_post())
    assert "roles:" not in line, "matched keywords are not the roles the company named"
    assert line.count("backend") == 1, "the keyword list is said once, not as a title and again as an attribute"
    assert "keywords: engineer, ai, backend, platform" in line


def test_a_title_that_is_a_real_role_is_kept():
    item = posting(3, "Support Engineer", {"roles": ["engineer"], "location": "Remote (US)"})
    line, _ = Q.evidence_line(item)
    assert line.startswith("Support Engineer")
    assert "keywords: engineer" in line


def test_the_keyword_list_can_be_longer_than_the_title_and_is_kept_whole():
    line, _ = Q.evidence_line(keyword_post())
    assert "platform" in line


@pytest.mark.parametrize("reply", ['{"label": "Yes", "evidence": [1], "reason": "Remote."}',
                                   '```json\n{"label": "yes", "evidence": [1], "reason": "Remote."}\n```'])
def test_a_reply_is_still_read_as_before(reply):
    a = Q.parse_reply(reply)
    assert isinstance(a, Q.Answer) and a.label == "yes" and a.cited == (1,)
