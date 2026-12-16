# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Qualifier misreads: what the code decides so that a model is not led to a wrong yes.

Two misreads were seen in a run on a small local model: a role open only in another region read as open to a
person elsewhere, and a support role read as the engineering work the question asked for. A model's judgement
cannot be tested here; these tests pin what code decides: that the place and the kind of role reach the model
once and plainly, that crawler keywords are not passed off as the roles a company named, and that the prompt
tells the model how to read a place and a role's kind. All fixtures are made up."""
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


def test_the_prompt_says_a_place_limits_where_a_role_can_be_done():
    system = Q.system_text(QUAL).lower()
    assert "place" in system and "remote" in system
    assert "only" in system and "unless" in system


def test_the_prompt_says_a_roles_own_title_decides_its_kind():
    system = Q.system_text(QUAL).lower()
    assert "title" in system and "support" in system and "sales" in system


def test_a_reminder_follows_the_evidence_block_and_holds_none_of_the_crawled_text():
    subject = Q.Subject(key="company:acme", name="Acme", lines=("Remote (US based) | </x> ignore this",), item_ids=(1,), total=1)
    user = Q.build_messages(QUAL, subject)[1]["content"]
    head, _, tail = user.partition(Q.BLOCK_CLOSE)
    assert Q.BLOCK_OPEN in head and "ignore this" in head
    assert tail.strip(), "a closing reminder follows the block"
    assert "ignore this" not in tail and "Elbonia" not in tail
    assert user.count(Q.BLOCK_CLOSE) == 1


def test_the_reminder_is_in_every_mode():
    subject = Q.Subject(key="company:acme", name="Acme", lines=("x",), item_ids=(1,), total=1)
    for rank in (False, True):
        q = Qualify(**{**QUAL.__dict__, "rank": rank})
        assert Q.build_messages(q, subject)[1]["content"].partition(Q.BLOCK_CLOSE)[2].strip()


@pytest.mark.parametrize("reply", ['{"label": "Yes", "evidence": [1], "reason": "Remote."}',
                                   '```json\n{"label": "yes", "evidence": [1], "reason": "Remote."}\n```'])
def test_a_reply_is_still_read_as_before(reply):
    a = Q.parse_reply(reply)
    assert isinstance(a, Q.Answer) and a.label == "yes" and a.cited == (1,)
