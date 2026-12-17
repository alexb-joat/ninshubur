# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A number too big for a float in a user policy, found by the policy hunt of 9 Dec 2026: it raised OverflowError out of
``Policy.load`` instead of becoming a note, as ``.inf`` and ``nan`` already did."""
from __future__ import annotations

import pytest

from ninshubur.policy import Policy, merge_tightening


@pytest.mark.parametrize("path,value", [
    (("fetch", "max_hops"), 10**400), (("fetch", "max_hops"), -(10**400)), (("explorer", "min_delay_s"), 10**400),
    (("explorer", "min_delay_s"), -(10**400)), (("retention", "months"), 10**310), (("fetch", "per_host_rps_max"), 10**309),
    (("reputation", "suspect_below"), -(10**309)),
])
def test_a_number_too_big_for_a_float_is_a_note_and_the_shipped_value_stays(path, value):
    shipped = Policy.load(None).data
    user: dict = {}
    cur = user
    for k in path[:-1]:
        cur = cur.setdefault(k, {})
    cur[path[-1]] = value
    merged, notes = merge_tightening(shipped, user)
    assert merged == shipped
    assert len(notes) == 1 and notes[0].startswith(f"ignored {'.'.join(path)}:") and "not a finite number" in notes[0], notes
    assert len(notes[0]) < 120  # the note does not print the whole number


def test_a_policy_file_with_huge_numbers_loads_with_a_note_for_each(home):
    (home / "policy.yaml").write_text("fetch:\n  max_hops: " + "9" * 400 + "\nexplorer:\n  min_delay_s: -" + "9" * 400 + "\n")
    shipped = Policy.load(None)
    p = Policy.load(home)
    assert len([n for n in p.notes if "not a finite number" in n]) == 2
    assert p.tightened == [] and p.get("fetch", "max_hops") == shipped.get("fetch", "max_hops")
