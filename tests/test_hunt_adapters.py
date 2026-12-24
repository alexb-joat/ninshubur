# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Bug hunt, adapters area: odd values and malformed input that a site controls must be dropped, never crash a read."""
from __future__ import annotations

import random

import pytest

from ninshubur.schemas import SCHEMAS, get_schema, parse_when, project

NOW = 1_798_000_000.0
JOB = {"id": 1, "title": "Engineer", "absolute_url": "https://example.com/1"}


def jobs(**extra):
    return project({"jobs": [{**JOB, **extra}]}, get_schema("greenhouse_jobs.v1"), NOW)


@pytest.mark.parametrize("value", [10**400, -10**400, "Mon, 1 Jan 99999999999999999999 00:00:00 +0000",
                                   "Mon, 1 Jan 2026 00:00:00 +99999999999999999999"])
def test_a_date_too_large_for_the_clock_is_not_a_date(value):
    assert parse_when(value) is None
    proj = jobs(updated_at=value)
    assert proj.rows and "updated_at" not in proj.rows[0]


def test_a_number_too_large_for_a_float_field_drops_the_field():
    rec = {"provider": "openai", "model_id": "abc", "page": "x", "input_per_mtok": 10**400}
    proj = project([rec], get_schema("provider_model.v1"), NOW)
    assert proj.rows and "input_per_mtok" not in proj.rows[0]


@pytest.mark.parametrize("pre", [[1], [["high"]], [["high", "a", "b"]], ["hi"], [None], [["high", "\ud800"]], [[["high"], "x"]]])
def test_a_pretaint_key_a_site_writes_in_its_own_record_does_not_stop_the_read(pre):
    proj = jobs(_pretaint=pre)
    assert len(proj.rows) == 1
    assert proj.rows[0]["_taint"] == ()


def test_an_extractor_still_hands_over_its_findings():
    assert jobs(_pretaint=[("medium", "instruction_like")]).rows[0]["_taint"] == ("instruction_like",)


@pytest.mark.parametrize("url", ["https://example.com/\ud800", "https://example.com/?q=\udfff"])
def test_an_address_with_half_a_character_is_not_an_address(url):
    """A lone surrogate is valid JSON but no database can take it: the insert raised."""
    assert jobs(absolute_url=url).rows == []


@pytest.mark.parametrize("title", ["", "   ", "<br>", "<img src=x>", "\u200b", "&lt;p&gt;"])
def test_a_required_text_that_comes_out_empty_counts_as_missing(title):
    proj = jobs(title=title)
    assert proj.rows == [] and proj.dropped_rows == 1
