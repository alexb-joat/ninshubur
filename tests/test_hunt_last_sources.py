# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Last hunt, sources: refused board names are named, relative feed links are read, empty job titles are left out."""
from __future__ import annotations

import pytest

from ninshubur.adapters.base import get_adapter
from ninshubur.config import SourceConfig

NOW = 1_798_000_000.0


@pytest.mark.parametrize("name,refused", [("greenhouse", "Acme"), ("ashby", "acme "), ("lever", "acme,beta")])
def test_a_refused_board_name_is_named(name, refused):
    src = SourceConfig(name="jobs", adapter=name, params={"boards": ["globex", refused]})
    problems = get_adapter(name).plan_problems(src)
    assert len(problems) == 1 and repr(refused) in problems[0]
    assert all("globex" in p.url for p in get_adapter(name).plan(src, {}, NOW))
