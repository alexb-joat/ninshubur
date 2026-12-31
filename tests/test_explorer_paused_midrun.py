# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""An order is paused while the explorer reads its pages. Main takes no line found after the pause, so what those pages gave is not in
the results; once the order is resumed they are read again, in full and one time, inside the limits of the site and the order."""
from __future__ import annotations

import pytest

from ninshubur import orders
from ninshubur.explorer.reach import orders as reach_orders
from ninshubur.policy import Policy
from tests.conftest import NOW
from tests.test_explorer_handoff_kept import once, open_shop, titles
from tests.test_look_again import DAY, Shop, make, shelf_page

HOUR = 3600


def to(s, state: str, at: float) -> None:
    o, sha = orders.load_with_sha(s.home, "tides")
    r = orders.apply(orders.with_state(o, state), home=s.home, expect=sha, now=at)
    assert r.code == 0, r


class Pausing(Shop):
    """A shop whose person pauses the order while ``pause_at`` is being read, the first time it is."""
    pause_at = ""

    def answer(self, request):
        if request.url.path == self.pause_at:
            self.pause_at = ""
            to(self, "paused", self.e.clock.now() + 1)
            self.e.clock.t += 5
        return super().answer(request)


def paused_at(home, path: str, pages: dict, order) -> Pausing:
    s = Pausing(home, Policy.load(home), pages, order)
    to(s, "running", s.e.clock.now())
    s.pause_at = path
    return s


@pytest.fixture(params=["read_once", "look_again"])
def draft(request):
    return once(state="draft") if request.param == "read_once" else make("1d", state="draft")


def test_records_found_after_a_pause_come_after_the_resume(home, draft):
    s = paused_at(home, "/list", {"/list": shelf_page({"north": "A"})}, draft)
    s.offer("/list")
    assert s.run() == ["/list"] and titles(s) == [] and s.read.reasons == {"unknown_or_not_running_order": 1}
    assert s.run() == s.run(DAY) == [] and titles(s) == []      # paused: nothing is asked
    to(s, "running", s.e.clock.now() + 10)
    assert s.run() == ["/list"] and titles(s) == ["north"]
    assert s.run() == s.run() == []                             # one time
    s.main.close()


def test_the_page_is_asked_for_in_full_also_after_a_failed_try(home):
    s = paused_at(home, "/list", {"/list": shelf_page({"north": "A"})}, make("7d", state="draft"))
    s.offer("/list")
    s.run()
    to(s, "running", s.e.clock.now() + 10)
    page, s.pages["/list"] = s.pages["/list"], 503
    assert s.run() == ["/list"] and s.run() == []               # busy: a later day
    s.pages["/list"] = page
    assert s.run(DAY) == ["/list"] and s.asked == [("/list", False)] and titles(s) == ["north"]
    s.main.close()


def test_a_page_read_long_before_the_pause_is_not_asked_again(home, draft):
    s = open_shop(home, {"/list": shelf_page({"north": "A"})}, draft)
    to(s, "running", s.e.clock.now())
    s.offer("/list")
    s.run()
    to(s, "paused", s.e.clock.now() + HOUR)
    s.run(2 * HOUR)
    to(s, "running", s.e.clock.now() + 1)
    assert titles(s) == ["north"] and s.run() == []
    s.main.close()


def test_resumed_pages_keep_to_the_pages_a_day(home):
    """The order may read two pages a day: the page of the pause and its retry are both counted."""
    pages = {"/list": shelf_page({"north": "A"}), "/next": shelf_page({"south": "A"})}
    s = paused_at(home, "/list", pages, once(2, state="draft"))
    s.e.clock.t = NOW - NOW % DAY
    s.offer("/list", "/next")
    s.run()
    to(s, "running", s.e.clock.now() + 10)
    assert s.run() == ["/list"] and s.run() == []
    assert s.run(DAY) == ["/next"] and titles(s) == ["north", "south"]
    s.main.close()


def test_a_page_with_nothing_left_at_the_resume_is_not_asked_for_ever(home, draft):
    s = paused_at(home, "/list", {"/list": shelf_page({"north": "A"})}, draft)
    s.offer("/list")
    s.run()
    to(s, "running", s.e.clock.now() + 10)
    s.pages["/list"] = "<html><head><title>x</title></head><body>nothing here now</body></html>"
    assert s.run() == ["/list"] and s.run() == s.run() == []
    s.main.close()


def test_a_record_found_in_the_second_of_the_pause_comes_after_the_resume(home):
    """The audit log keeps whole seconds, so main cannot tell that the line was found before the pause."""
    s = open_shop(home, {"/list": shelf_page({"north": "A"})}, once(state="draft"))
    to(s, "running", s.e.clock.now())
    s.offer("/list")
    inbox, s.inbox = s.inbox, type("Away", (), {"read": lambda self, cfg: None})()
    s.e.clock.t += 0.2
    s.run(HOUR)
    to(s, "paused", s.e.clock.now() + 0.3)
    s.inbox = inbox
    s.run(1)
    assert titles(s) == []
    to(s, "running", s.e.clock.now() + 10)
    assert s.run() == ["/list"] and titles(s) == ["north"]
    s.main.close()


def test_pauses_are_read_from_the_log(home):
    s = open_shop(home, {}, once(state="draft"))
    assert orders.pauses(home) == {}
    for state, at in (("running", 10), ("paused", 20.7), ("running", 30), ("paused", 40), ("draft", 45), ("running", 50.9), ("paused", 60)):
        to(s, state, NOW + at)
    assert orders.pauses(home) == {"tides": [(NOW + 20, NOW + 30), (NOW + 40, NOW + 50)]}    # the last one has not ended
    assert reach_orders.running(home, s.e.fr.conn, NOW + 70).reads == {}
    to(s, "running", NOW + 80)
    assert reach_orders.running(home, s.e.fr.conn, NOW + 90).reads["tides"].pauses[-1] == (NOW + 60, NOW + 80)
    s.main.close()
