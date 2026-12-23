# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One event, one item (23 Dec 2026): an event listed on several pages or sites was stored once per listing. 8 of the 12 extra
copies among 244 stored events had the same address, name and start: 7 were Eventbrite events listed on two of its country sites."""
from __future__ import annotations

import pytest

from tests.test_explorer_handoff import env, items, rec  # noqa: F401  (env is a fixture)

EVENT = "https://tickets.example/e/pyday"


def listed(on: str, **kw) -> dict:
    return rec(**{"url": EVENT, "site": on, "page": f"https://{on}/events", **kw})


def test_an_event_listed_on_two_sites_is_stored_once(env):  # noqa: F811
    writer, read, conn = env
    writer.write([listed("tickets.example")])
    assert read().stored == 1
    writer.write([listed("tickets.example.au")])
    rep = read()
    assert (rep.stored, rep.updated, rep.copies, rep.bad) == (0, 0, 1, 0)
    assert len(items(conn)) == 1


def test_a_copy_in_the_same_batch_is_seen(env):  # noqa: F811
    writer, read, conn = env
    writer.write([listed("one.example"), listed("two.example")])
    rep = read()
    assert (rep.stored, rep.copies, len(items(conn))) == (1, 1, 1)


def test_an_event_whose_own_page_names_no_address_is_the_one_listed_elsewhere(env):  # noqa: F811
    writer, read, conn = env
    page = "https://one.example/events/pyday"
    writer.write([rec(url="", page=page), rec(url=page, page="https://one.example/events")])
    rep = read()
    assert (rep.stored, rep.copies, len(items(conn))) == (1, 1, 1)


@pytest.mark.parametrize("other", [{"name": "PyDay workshop"}, {"start": "2028-05-01"}, {"url": "https://tickets.example/e/other"},
                                   {"start": "2027-05-01T18:00"}])
def test_another_name_start_or_address_is_another_event(env, other):  # noqa: F811
    writer, read, conn = env
    writer.write([listed("one.example"), listed("two.example", **other)])
    rep = read()
    assert (rep.stored, rep.copies, len(items(conn))) == (2, 0, 2)


def test_events_without_a_date_and_jobs_are_never_called_copies(env):  # noqa: F811
    writer, read, conn = env
    writer.write([listed(s, start="", **kw) for s in ("one.example", "two.example") for kw in ({}, {"type": "hiring", "name": "Engineer"})])
    rep = read()
    assert (rep.stored, rep.copies) == (4, 0)


def test_a_flagged_item_never_keeps_a_clean_one_out(env):  # noqa: F811
    writer, read, conn = env
    writer.write([listed("one.example", taint=["hidden_text"]), listed("two.example")])
    rep = read()
    assert (rep.stored, rep.copies) == (2, 0)
    assert sorted(r["tainted"] for r in items(conn)) == [0, 1]


def test_the_stored_item_read_again_is_an_update_not_a_copy(env):  # noqa: F811
    writer, read, conn = env
    writer.write([listed("one.example")])
    read()
    writer.write([listed("one.example", place="Belgrade")])
    rep = read()
    assert (rep.stored, rep.updated, rep.copies) == (0, 1, 0)
    assert '"place":"Belgrade"' in items(conn)[0]["attrs"].replace('": "', '":"')


def test_copies_stored_before_are_each_updated_as_before(env):  # noqa: F811
    writer, read, conn = env
    writer.write([listed("one.example"), listed("two.example", name="Old name")])
    read()
    conn.execute("UPDATE items SET title='PyDay'")
    conn.commit()
    writer.write([listed("two.example", name="Old name")])
    assert read().updated == 1 and len(items(conn)) == 2


def test_a_dry_run_counts_the_copies_of_what_is_stored_and_changes_nothing(env):  # noqa: F811
    writer, read, conn = env
    writer.write([listed("one.example")])
    read()
    writer.write([listed("two.example"), listed("two.example", name="Other")])
    rep = read(dry_run=True)
    assert (rep.lines, rep.stored, rep.copies, len(items(conn))) == (2, 0, 1, 1)
