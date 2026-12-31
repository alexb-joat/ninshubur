# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What the page says after a click, and what the click wrote. The page's own scripts run in Node on a small stand-in for the
browser's page (tests/page_dom.js) and talk to a real ``web.Site`` on an invented data folder; tests/page_clicks.js holds the
clicks. Mostly two tabs, late answers and lost ones: the page must say what is true, and a save may only change what was seen."""
from __future__ import annotations

import json
import shutil
import subprocess
from functools import partial
from pathlib import Path

import pytest

from ninshubur.db import connect
from tests.conftest import write_config
from tests.test_web import Page, data, populated  # noqa: F401 - fixtures
from tests.test_web_orders import COURSES, put

NODE = shutil.which("node")
CLICKS = Path(__file__).with_name("page_clicks.js")
PROFILES = "profiles:\n" + "".join(f"""\
  {name}:
    keywords: [platform]
    qualify:
      question: First question of {name}?
      must: [rule one of {name}]
""" for name in ("alpha", "beta", "gamma"))

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed: the page's scripts were not run")


def _run(page: Page, name: str) -> dict:
    """Run one scenario against ``page``; returns what it printed."""
    got = subprocess.run([NODE, str(CLICKS), name, str(page.port), page.site.token],  # noqa: S603
                         capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
    assert got.returncode == 0, got.stderr[-2000:]
    return json.loads(got.stdout)


@pytest.fixture
def clicks(home):
    """A site on a new data folder with three profiles."""
    write_config(home)
    (home / "profiles.yaml").write_bytes(PROFILES.encode())
    connect(home).close()
    page = Page(home)
    yield partial(_run, page)
    page.close()


@pytest.fixture
def crawled(data):  # noqa: F811
    """The same against test_web.py's data folder, which has sources, items and a run behind it."""
    page = Page(data)
    yield partial(_run, page)
    page.close()


# --- Prompts: a question saved in another tab ----------------------------------------------------------
def test_a_profile_only_looked_at_shows_the_saved_question_on_return(clicks):
    got = clicks("prompts_untouched_profile")
    assert got == {"box": "Second question of alpha?", "chip": ""}


def test_an_edit_waits_when_its_question_was_saved_elsewhere(clicks):
    got = clicks("prompts_typed_then_saved_elsewhere")
    assert got["back"]["box"] == "My own question of alpha?" and got["back"]["apply"] is False
    assert "The saved question of alpha changed after you started this edit." in got["back"]["page"]
    assert "Second question of alpha?" in got["compared"]["diff"] and got["compared"]["apply"] is True
    assert got["discarded"] == got["file"] == "Second question of alpha?" and got["chip"] == ""


def test_an_open_profile_saved_elsewhere_is_refused_and_discard_reads_it_again(clicks):
    got = clicks("prompts_saved_elsewhere_while_open")
    assert "The saved question of alpha changed after you started this edit." in got["page"]
    assert got["file"] == "Second question of alpha?" and got["chip"] == ""


def test_a_question_saved_elsewhere_under_the_apply_dialog_stays(clicks):
    got = clicks("prompts_saved_elsewhere_under_the_dialog")
    assert "Not done" in got["dialog"] and "changed" in got["dialog"]
    assert got["file"] == "Second question of alpha?"


def test_undo_refuses_when_another_change_came_after_the_one_shown(clicks):
    got = clicks("prompts_undo_after_another_change")
    assert got["asked"].startswith("Undo change #1, the question of beta?")
    assert "Not done" in got["said"] and "change #1 is no longer the last one (#2 is)" in got["said"]
    assert got["beta"] == "Second question of beta?" and got["gamma"] == "Second question of gamma?"


def test_undo_of_another_profile_keeps_the_edit_on_the_page(clicks):
    got = clicks("prompts_undo_of_another_profile")
    assert "is replaced by" not in got["asked"] and got["said"].startswith("Undid change #1, the question of beta")
    assert got["beta"] == "First question of beta?" and got["box"] == "My own question of alpha?"


def test_a_late_answer_never_puts_one_profiles_question_under_another(clicks):
    got = clicks("prompts_two_quick_picks")
    assert got["title"].endswith("gamma.qualify") and got["box"] == "First question of gamma?" and got["chip"] == ""
    assert got["between"]["title"].endswith("beta.qualify") and got["between"]["box"] is False  # no box to type alpha's into


# --- a confirmed step whose answer never comes: the server may have done it -------------------------------
LOST = "No answer came from Ninshubur's server, so this may or may not have been done."


def test_stop_without_an_answer_does_not_say_nothing_was_written(clicks):
    got = clicks("stop_without_an_answer")
    assert got["stopped"] is True and LOST in got["said"]
    assert "Not known" in got["said"] and "Not done" not in got["said"]


def test_a_preview_without_an_answer_still_says_nothing_was_written(clicks):
    said = clicks("stop_preview_without_an_answer")["said"]
    assert "Not done" in said and "nothing was written" in said


def test_an_applied_question_without_an_answer_is_read_again(clicks):
    got = clicks("prompts_apply_without_an_answer")
    assert LOST in got["said"] and got["box"] == got["file"] == "My own question of alpha?"


def test_an_applied_setting_without_an_answer_is_read_again(clicks):
    got = clicks("settings_apply_without_an_answer")
    assert "No answer came, but the settings were read again and hold these values." in got["said"]
    assert got["holds"] == got["asked"] and "waiting" not in got["map"]


# --- the Crawler screen --------------------------------------------------------------------------------
def test_look_now_fetches_the_source_its_question_names(crawled):
    got = crawled("look_at_two_sources")
    assert got == {"asked": "Look at claude-status now?", "sent": "claude-status"}


def test_the_crawler_screen_stops_saying_live_when_the_crawler_is_gone(crawled):
    got = crawled("crawler_gone_mid_fetch")
    assert got["idle"] == "daemon not running" and got["during"] == "live · following each fetch"
    assert got["chip"] == "idle · the crawler is not running" and "working…" not in got["steps"]


def test_look_now_says_how_the_look_ended(crawled):
    said = crawled("look_that_failed")["said"]
    assert "Done" not in said and "Failed: the look at acme-jobs did not finish: the look took longer than 60 s and was stopped." in said
    assert "Done: the look at acme-jobs is on the screen. Nothing was stored." in crawled("look_that_worked")["said"]


@pytest.mark.parametrize("name", ["setting_typed_while_an_apply_is_on_its_way", "setting_typed_just_before_the_press"])
def test_apply_writes_the_values_on_screen_and_keeps_the_one_typed_after(clicks, name):
    got = clicks(name)
    assert got["holds"] == got["first"] and got["box"] == got["second"]
    assert f"now {got['first']}" in got["bar"] and f"would be {got['second']}" in got["bar"]
    assert "1 setting change" in got["map"]


def test_an_undone_apply_is_no_longer_called_applied(clicks):
    got = clicks("settings_undone")
    assert got["applied"].startswith("Applied") and "Applied" not in got["bar"]


def test_the_stop_dialog_keeps_its_answer(clicks):
    got = clicks("stop_pressed_right_after_typing")
    assert "already" not in got["later"] and got["later"].startswith(got["first"])
    assert got["previews"] == [False, True]


def test_a_late_answer_never_puts_all_time_numbers_under_seven_days(crawled):
    got = crawled("results_window_changed_twice")
    assert got["after"] == got["before"]


def test_yesterdays_stop_is_not_called_today(clicks):
    got = clicks("stopped_yesterday")
    assert "today" in got["during"] and "By the web page" in got["after"] and "today" not in got["after"]


# --- "Applied" only for values the server holds -----------------------------------------------------------
@pytest.mark.parametrize("name", ["setting_discarded_and_lost", "setting_typed_back_and_lost", "setting_discarded_and_server_gone"])
def test_a_lost_apply_is_not_called_applied_because_no_edit_is_left(clicks, name):
    bar = clicks(name)["bar"]
    assert "Applied" not in bar and "Not known" in bar and LOST in bar


def test_a_lost_apply_can_be_pressed_again(clicks):
    got = clicks("setting_lost")
    assert "Applied" not in got["bar"] and "Not known" in got["bar"] and got["apply"] is True


# --- typed text is never dropped without a word -----------------------------------------------------------
def test_undo_keeps_the_typed_question_of_a_profile_not_on_screen(clicks):
    got = clicks("prompts_undo_of_a_profile_not_on_screen")
    assert "beta" in got["asked"] and "Your edit of beta stays" in got["asked"]
    assert got["file"] == "First question of beta?" and got["box"] == "My long typed question of beta?"
    assert "not saved" in got["chip"] and "Saved elsewhere" in got["page"]


def test_a_late_apply_answer_leaves_the_question_typed_for_another_profile(clicks):
    got = clicks("prompts_late_apply")
    assert got["beta"] == {"box": "My typed question of beta?", "chip": "1 change, not saved"}
    assert got["alpha"] == {"box": "My own question of alpha?", "chip": "", "file": "My own question of alpha?"}


def test_typing_on_after_the_own_apply_is_not_called_saved_elsewhere(clicks):
    got = clicks("prompts_typed_on_after_the_own_apply")
    assert got["box"] == "My own question of alpha, and more?"
    assert "Saved elsewhere" not in got["page"] and got["apply"] is True


# --- an answer is drawn only in the dialog that asked -----------------------------------------------------
@pytest.mark.parametrize("name", ["late_preview_of_another_dialog", "late_answer_of_another_dialog"])
def test_a_late_answer_never_changes_another_dialog(crawled, name):
    got = crawled(name)
    assert got["after"] == got["before"] and got["before"].startswith("Pause claude-status?")


# --- Orders ----------------------------------------------------------------------------------------------
@pytest.fixture
def ordered(home):
    """A site on a new data folder with two running orders."""
    write_config(home)
    connect(home).close()
    for name in ("first-one", "second-one"):
        put(home, COURSES.replace("id: courses-ml", f"id: {name}\nstate: running"), name)
    page = Page(home)
    yield partial(_run, page)
    page.close()


def test_undo_of_an_order_undoes_the_change_its_dialog_shows(ordered):
    got = ordered("undo_order_while_another_changes")
    assert got["sent"] == {"change": 1, "confirm": True}
    assert got["states"] == {"first-one": "running", "second-one": "paused"} and "Undid change #1" in got["page"]


def test_undo_of_an_order_is_refused_when_that_order_changed_again(ordered):
    got = ordered("undo_order_changed_again")
    assert got["states"]["first-one"] == "running" and got["open"] is True
    assert "Not done" in got["said"] and "change #1 is no longer the last one of first-one.yaml (#2 is); nothing was undone. Look again" in got["said"]
    assert "by hand" not in got["said"]


def test_the_focus_goes_back_to_a_button_after_an_apply(clicks):
    got = clicks("focus_after_an_apply")
    assert got["prompts"].startswith("Undo last change") and got["settings"].startswith("Undo apply #")


def test_words_typed_into_an_order_after_its_save_stay(ordered):
    got = ordered("order_typed_on_after_the_save")
    assert got["kept"] == "My second title" and "My second title" in got["titles"]


# --- the map's first line of numbers -----------------------------------------------------------------------
def test_the_map_never_cuts_the_front_of_a_number(clicks):
    got = clicks("map_line_of_long_counts")
    for name in got:  # drawn while hidden: from the left edge, whatever its length
        assert (got[name]["drawn"]["anchor"], got[name]["drawn"]["left"]) == ("start", 4)
    assert got["short"]["seen"] == {"text": "5 ok · 0 paused", "left": 45, "anchor": "start"}  # in the middle, as the name above it
    assert got["long"]["seen"] == {"text": "14 ok · 12 paused · 11 not admitted", "left": 4, "anchor": "start"}
    cut = got["longest"]["seen"]
    assert cut == {"text": "1999 ok · 1999 paused…", "left": 24, "anchor": "start"}  # whole counts only, clear of the next stop


def test_the_focus_goes_to_undo_after_a_step_on_an_order(ordered):
    got = ordered("focus_after_order_steps")
    assert all(x.startswith("Undo last change") for x in got.values()) and len(got) == 2


def test_undo_of_an_order_says_when_it_drops_typed_words(ordered):
    got = ordered("order_undone_with_words_typed")
    assert "Your edit on this page is dropped: the undo closes the form." in got["asked"]
    assert got["title"] == "" and "My first title" not in got["titles"]


def test_undo_of_an_order_leaves_words_typed_after_the_press(ordered):
    got = ordered("order_undone_and_typed_on")
    assert got["title"] == "My third title" and "My first title" not in got["titles"]
    assert "My third title" in got["saved"], got["said"]  # and they can be saved


def test_a_save_after_an_undo_never_overwrites_a_change_made_elsewhere(ordered):
    got = ordered("order_undone_typed_on_and_changed_elsewhere")
    assert "changed since" in got["said"] and "My third title" not in got["saved"]
    assert got["states"]["first-one"] == "paused"
