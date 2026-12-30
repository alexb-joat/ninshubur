# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A page that named a forgotten person inside a longer text is read again: because its records were owed, after a pause of its order,
or by ``look_again``. The name stays out of the rows and of their older values. All names are invented."""
from __future__ import annotations

import pytest

from ninshubur.__main__ import main
from ninshubur.erase import Forgotten
from ninshubur.explorer import handoff
from tests.conftest import NOW
from tests.test_explorer_handoff_kept import full_disk, once, open_shop, titles
from tests.test_explorer_paused_midrun import to
from tests.test_look_again import DAY, make
from tests.test_look_again import shelf_page as shelf

HOUR = 3600


def shelf_page(records: dict[str, str]) -> str:
    """``shelf`` with addresses that hold no spaces."""
    page = shelf(records)
    for n, name in enumerate(records):
        page = page.replace(f"/d/{name}", f"/d/{n}")
    return page


PAGE = shelf_page({"Recital by Jane Roe": "A", "Songs of Jane Roe-Hale": "A", "North pier": "A"})
LEFT = ["North pier", "Recital by [removed]", "Songs of Jane Roe-Hale"]


def forget(name: str = "Jane Roe") -> None:
    assert main(["forget", "person", name, "--yes"]) == 0


def held(s) -> str:
    """All that main holds of the records, as one text."""
    return "\n".join(str(tuple(r)) for t in ("items", "item_changes") for r in s.main.execute(f"SELECT * FROM {t}"))  # noqa: S608


def check(s) -> None:
    assert titles(s) == LEFT
    assert "Jane Roe'" not in held(s) and 'Jane Roe"' not in held(s)
    s.main.close()


def test_the_name_stays_out_when_an_owed_page_is_read_again(home, monkeypatch):
    s = open_shop(home, {"/list": PAGE}, once())
    s.offer("/list")
    with monkeypatch.context() as m:
        full_disk(m, after=1)
        s.run()
    assert titles(s) == ["Recital by Jane Roe"]
    forget()
    assert titles(s) == ["Recital by [removed]"]
    assert s.run() == ["/list"]
    check(s)


def test_the_name_stays_out_when_a_page_is_read_again_after_a_pause(home):
    s = open_shop(home, {"/list": PAGE}, once(state="draft"))
    to(s, "running", s.e.clock.now())
    s.offer("/list")
    s.run()
    forget()
    to(s, "paused", s.e.clock.now())      # the second of the read: main has the records, and the page is read once more
    to(s, "running", s.e.clock.now() + 10)
    assert s.run() == ["/list"]
    check(s)


@pytest.mark.parametrize("changed", [False, True])
def test_the_name_stays_out_when_look_again_reads_the_page(home, changed):
    s = open_shop(home, {"/list": PAGE}, make("7d"))
    s.offer("/list")
    s.run()
    forget()
    s.pages["/list"] = PAGE.replace('"A"', '"B"') if changed else PAGE + " "      # another ETag, so no 304
    assert s.run(7 * DAY) == ["/list"]
    if changed:
        assert {r["publisher"] for r in s.rows()} == {"B"}      # the row is still kept up to date
    check(s)


def test_a_record_that_is_the_person_stays_out(home, monkeypatch):
    """The control: a whole field that is the name was refused before as well."""
    s = open_shop(home, {"/list": shelf_page({"Jane Roe": "A", "North pier": "A"})}, once())
    s.offer("/list")
    with monkeypatch.context() as m:
        full_disk(m, after=1)
        s.run()
    forget()
    assert s.run() == ["/list"] and titles(s) == ["North pier"]
    s.main.close()


@pytest.mark.parametrize(("text", "kept"), [
    ("Recital by Jane Roe", "Recital by [removed]"),
    ("Jane Roe, piano; JANE  ROE, voice.", "[removed], piano; [removed], voice."),
    ("with Dr. Jane Roe and Al Poe", "with Dr. [removed] and Al Poe"),
    ("An evening with J. María Núñez.", "An evening with [removed]."),
    ("An evening with J. Mari\u0301a Nu\u0301n\u0303ez", "An evening with [removed]"),
    ("songs of Jane Roe-Hale, Mary-Jane Roe and Jane Roe Jr", "songs of Jane Roe-Hale, Mary-Jane Roe and Jane Roe Jr"),
    ("Jane and Roe, Jane Doe", "Jane and Roe, Jane Doe"),
    ("a week in Paris", "a week in Paris"),
    (["Jane Roe", "Al Poe"], ["[removed]", "Al Poe"]),
    (["readings by Jane Roe", "tea"], ["readings by [removed]", "tea"]),
    (12, 12)])
def test_what_is_taken_out_of_a_value(home, text, kept):
    s = open_shop(home, {}, once(), at=NOW)
    for name in ("Jane Roe", "J. María Núñez", "Paris"):
        Forgotten(s.main).add("person", Forgotten(s.main).marks("person", [name]), NOW)
    assert handoff.without_forgotten(Forgotten(s.main), text) == kept
    s.main.close()


def test_with_nobody_forgotten_nothing_is_looked_up(home):
    s = open_shop(home, {}, once())
    assert handoff.without_forgotten(Forgotten(s.main), "Recital by Jane Roe") == "Recital by Jane Roe"
    s.main.close()
