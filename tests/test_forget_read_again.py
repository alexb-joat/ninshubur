# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A page that named a forgotten person inside a longer text is read again: because its records were owed, after a pause of its order,
or by ``look_again``. The name stays out of the rows and of their older values. All names are invented."""
from __future__ import annotations

import json

import pytest

from ninshubur.__main__ import main
from ninshubur.erase import Forgotten
from ninshubur.explorer import handoff
from ninshubur.forget_orders import REMOVED, Person
from tests.conftest import NOW, needs_linux
from tests.test_explorer_handoff_kept import full_disk, once, open_shop, titles
from tests.test_explorer_paused_midrun import to
from tests.test_look_again import DAY, make
from tests.test_look_again import shelf_page as shelf

HOUR = 3600


def shelf_page(records: dict[str, str]) -> str:
    """``shelf`` with addresses that hold no spaces."""
    page = shelf(records)
    for n, name in enumerate(records):
        page = page.replace("/d/" + json.dumps(name)[1:-1], f"/d/{n}")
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


@needs_linux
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


@needs_linux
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


@needs_linux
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


@needs_linux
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
    ("seen by Jane. Roe deer too", "seen by [removed] deer too"),      # a word too many, rather than a name too few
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


# One written word that is two to the list, initials without spaces, vowel signs, a nickname in quotes, commas, an apostrophe, a slash,
# another script's punctuation, and nine words.
NAMES = ["Anne-Marie", "J.R. Roe", "राम सिंह", 'Jane "Jay" Roe', "Roe, Janet", "Siobhán O'Roe", "Jo (Joy) Roe", "Mari\u0301a Roe",
         "Ａｎｎ・Ｒｏｅ", "Ana Maria Luisa del Pilar de la Roe Doe"]


TEXTS = ["Recital by {}", "{}, piano, and Al Poe", "An evening (with {}) at 8", "for {}.", "{0} plays; {0} sings",
         "songs of {}-Hale by others", "{}"]


def test_a_page_read_again_loses_what_forget_takes_out(home):
    s = open_shop(home, {}, once(), at=NOW)
    fg, wrong = Forgotten(s.main), []
    for name in NAMES:
        fg.add("person", fg.marks("person", [name]), NOW)
    for name in NAMES:
        for text in TEXTS:
            want, got = (scrub(text.format(name)) for scrub in (Person(name, [name]).scrub, lambda v: handoff.without_forgotten(fg, v)))
            assert (REMOVED in want) == ("-Hale" not in text)
            if got != want:
                wrong.append((name, got, want))
    assert wrong == []
    s.main.close()


@needs_linux
def test_the_rows_after_a_page_is_read_again_are_as_forget_left_them(home):
    """The command and the reading, on the same names."""
    page = shelf_page({f"Recital by {n}": "A" for n in NAMES})
    s = open_shop(home, {"/list": page}, make("7d"))
    s.offer("/list")
    s.run()
    shown = [x.removeprefix("Recital by ") for x in titles(s)]      # as a person reads and types it: the store composes the accents
    assert len(shown) == len(NAMES)
    for name in shown:
        forget(name)
    left = titles(s)
    assert left == ["Recital by [removed]"] * len(NAMES)
    s.pages["/list"] = page + " "
    assert s.run(7 * DAY) == ["/list"] and titles(s) == left
    assert s.main.execute("SELECT COUNT(*) FROM item_changes").fetchone()[0] == 0
    s.main.close()
