# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A page that answers 200 and holds nothing usable is named (in the run's line and log) and is no clean read of its site.
An ordinary page that only resembles one is left alone: hiding a good page is worse than missing a bad one."""
from __future__ import annotations

import json

import pytest

from ninshubur.explorer import looks
from ninshubur.explorer.cli import run_line
from ninshubur.explorer.extract import extract
from ninshubur.explorer.sandbox import check_output, read_page
from tests.test_explorer_ladder import HTML, Env, site

NAV = "".join(f"<a href='/{p}'>{p}</a> " for p in ("a", "b", "c", "d", "e", "f"))
PROSE = "The reef society counts fish every spring and publishes what it finds. " * 40


def html(title: str, body: str, ld: dict | None = None) -> str:
    head = f"<script type='application/ld+json'>{json.dumps(ld)}</script>" if ld else ""
    return f"<html><head><title>{title}</title>{head}</head><body>{body}</body></html>"


def judged(page: str, records_live: int | None = None) -> str:
    p = read_page(check_output(json.dumps(extract(page.encode(), "https://reef.example/x", "text/html")).encode(), 2_000_000))
    return looks.judge(p, 1_800_000_000)


FAILED = {
    "bot check": ("page_bot_check", html("Just a moment...", "<p>Checking your browser before accessing reef.example.</p>")),
    "human": ("page_bot_check", html("Reef", "<h1>Verify you are human</h1><p>Complete the check to go on.</p>")),
    "login title": ("page_login_wall", html("Sign in to Reef · Reef", "<form><input type='password'></form>")),
    "login text": ("page_login_wall", html("Reef", "<h1>Members</h1><p>You must be logged in to view this page.</p>")),
    "consent": ("page_consent_wall", html("Before you continue", "<p>We use cookies.</p><button>Accept all</button>")),
    "oops, cannot find": ("page_not_found", html("Reef", NAV + "<h1>Oops! We can't find that page.</h1><p>Try the menu.</p>")),
    "oops, not found": ("page_not_found", html("Reef", NAV + "<h1>Oops! Page not found</h1><p>Try the menu.</p>")),
    "soft 404": ("page_not_found", html("Page not found | Reef", NAV + "<h1>Page not found</h1><p>Try the menu.</p>")),
    "404 heading": ("page_not_found", html("Reef", NAV + "<h1>404 Not Found</h1>")),
    "soft 404 text": ("page_not_found", html("Reef", NAV + "<h2>Oh</h2><p>The page you are looking for does not exist.</p>")),
    "closed": ("page_closed", html("Diver - Reef", NAV + "<h1>Diver</h1><p>This position has been filled.</p>")),
    "closed by date": ("page_closed", html("Diver", "<h1>Diver</h1><p>" + PROSE + "</p>",
                                           {"@type": "JobPosting", "title": "Diver", "datePosted": "2026-01-01",
                                            "validThrough": "2026-02-01"})),
    "maintenance": ("page_maintenance", html("Reef", "<h1>Down for maintenance</h1><p>Back soon.</p>")),
    "cannot find that": ("page_not_found", html("Oops | Reef", NAV + "<h1>We can't find that</h1>")),
    "unavailable": ("page_maintenance", html("Reef", NAV + "<h2>Temporarily unavailable</h2>")),
    "pay or agree": ("page_consent_wall", html("Reef News", "<p>Agree and continue reading with advertising, or subscribe.</p>")),
    "no such item": ("page_not_found", "<html><body>No such item.</body></html>"),
    "logged in": ("page_login_wall", "<html><body>You have to be logged in to submit.</body></html>"),
    "shell": ("page_empty", html("Reef", "<div id='root'></div><script src='/m.js'></script>")),
}
FINE = {
    "contact": html("Contact", "<h1>Contact</h1><p>Write to us at the harbour.</p><a href='/'>Home</a>"),
    "bare and tiny": html("Reserved", "<h1>Reserved name</h1><p>This name is set aside for examples in documents and is not a "
                          "service. Do not rely on it for testing.</p><a href='https://reef.example/'>More</a>"),
    "a post filled by someone": html("Staff news", NAV + "<p>Since May the position has been filled by her, and the counts go on.</p>"),
    "a role filled after a search": html("Our year", NAV + "<p>After a long wait the role has been filled after a long search.</p>"),
    "a heading that starts with oops": html("Oops! We lost a net", NAV + "<h1>Oops! We lost a net</h1><p>It turned up.</p>"),
    "article about 404": html("Page not found: why our old links broke", NAV + "<h1>Page not found: why our old links broke</h1><p>"
                              "We moved the archive.</p>"),
    "long article with the words": html("Reef news", NAV + "<p>You must be logged in to comment.</p><p>" + PROSE + "</p>"),
    "login help": html("Sign in problems and how we fixed them", NAV + "<p>Some members could not get in.</p>"),
    "maintenance notice": html("Reef", NAV + "<p>The site will be down for maintenance on Sunday.</p><p>" + PROSE + "</p>"),
    "captcha on a form": html("Ask us", NAV + "<h1>Ask</h1><form><textarea></textarea><p>Complete the captcha to send.</p></form>"),
    "an event beside the words": html("Sign in", "<h1>Sign in</h1>", {"@type": "Event", "name": "Count", "startDate": "2028-05-01"}),
    "call for talks": html("Talks", NAV + "<p>Talks are open until May. You must be logged in to submit one.</p>"),
    "a short page with a script": html("Reserved", "<p>This name is set aside for use in documentation examples without needing "
                                       "permission. It is not a service; do not rely on it for testing or monitoring.</p>"
                                       "<script src='/s.js'></script>"),
    "links only": html("Archive", "<h1>Archive</h1>" + NAV),
}


@pytest.mark.parametrize("name", FAILED)
def test_a_failed_page_is_named(name):
    code, page = FAILED[name]
    assert judged(page) == code


@pytest.mark.parametrize("name", FINE)
def test_an_ordinary_page_is_left_alone(name):
    assert judged(FINE[name]) == ""


def job(sentence: str, end: str | None = "2027-06-30") -> str:
    ld = {"@type": "JobPosting", "title": "Diver", "datePosted": "2026-12-01"}
    if end:
        ld["validThrough"] = end
    return html("Diver", NAV + f"<h1>Diver</h1><p>We count fish every spring.</p><p>{sentence}</p>", ld)


# sentences of a job that is still open
OPEN = {
    "open until filled": "This posting is open until the position has been filled.",
    "review until": "Applications are reviewed weekly until the position has been filled.",
    "rolling": "We hire on a rolling basis and take the advert down once the role has been filled.",
    "apply early": "Apply early: we may stop before the deadline if the vacancy has been filled.",
    "after close": "Interviews are held two weeks after applications have closed.",
    "once closed": "Once applications are closed we reply to everyone.",
    "closed on date": "Applications are closed at midnight on 30 June 2027.",
    "by post": "We are no longer accepting applications by post, so please use the form.",
    "cv email": "We are no longer accepting applications by email. Use the button below.",
    "second post": "Our first data role has been filled, and we are now hiring a second engineer.",
    "another open": "The senior position has been filled; this junior one is still open.",
    "one of two": "Note: one of the two posts has been filled. One position is still open.",
    "conditional": "If this position has been filled we will say so here.",
    "negated": "Do not worry, it is not true that this role has been filled.",
    "volunteers": "The role has been filled by volunteers until now, so we want a paid person.",
    "plain": "Send a CV and a short letter. We answer within two weeks.",
}
# those the words alone show to be open, with no closing date on the page
OPEN_BY_WORDS = ("open until filled", "review until", "rolling", "apply early", "after close", "once closed", "by post",
                 "cv email", "conditional", "volunteers", "plain")
CLOSED = ("This position has been filled.", "We are no longer accepting applications.", "Applications are now closed.",
          "This job is no longer available. See our other roles if you like.", "The vacancy has now been filled.",
          "Thank you for your interest before. This position has been filled.")


@pytest.mark.parametrize("name", OPEN)
def test_an_open_job_with_a_coming_closing_date_is_not_called_closed(name):
    assert judged(job(OPEN[name])) == ""


@pytest.mark.parametrize("name", OPEN_BY_WORDS)
def test_a_conditional_closed_sentence_does_not_close_a_job(name):
    assert judged(job(OPEN[name], end=None)) == ""
    assert judged(html("Diver", NAV + f"<h1>Diver</h1><p>{OPEN[name]}</p>")) == ""


@pytest.mark.parametrize("sentence", CLOSED)
def test_a_closed_job_is_still_closed(sentence):
    assert judged(job(sentence, end=None)) == "page_closed"
    assert judged(html("Diver", NAV + f"<h1>Diver</h1><p>{sentence}</p>")) == "page_closed"


def test_a_past_closing_date_closes_and_a_coming_one_beats_the_words():
    assert judged(job(CLOSED[0], end="2026-02-01")) == "page_closed"
    assert judged(job(CLOSED[0])) == ""


def test_an_open_job_is_handed_off(home, policy):
    _, line, got = cycle_of(home, policy, job(OPEN["open until filled"]))
    assert (line.code, len(got)) == ("ok", 1)


def cycle_of(home, policy, page: str):
    e = Env(home, policy, {("reef.example", "*"): site({"/": {"body": page, "headers": HTML}})})
    assert e.fr.offer("https://reef.example/").queued
    got = []
    return e, e.cycle(on_records=got.extend).lines[0], got


@pytest.mark.parametrize("name", FAILED)
def test_a_failed_page_is_no_clean_read_and_the_run_says_why(home, policy, name):
    code, page = FAILED[name]
    e, line, got = cycle_of(home, policy, page)
    assert (line.code, line.records, got, line.stopped) == (code, 0, [], None)
    assert e.stage("reef.example") == "probed"
    assert looks.SAID[code] in run_line(line)
    assert e.fr.conn.execute("SELECT outcome FROM explorer_frontier").fetchone()[0] == code
    log = (home / "explorer" / "logs" / "explorer.jsonl").read_text()
    assert "\"page_unusable\"" in log and code in log


@pytest.mark.parametrize("name, follows", [("bot check", False), ("login title", False), ("consent", False), ("soft 404", True)])
def test_no_link_is_followed_off_a_wall(home, policy, name, follows):
    _, line, _ = cycle_of(home, policy, FAILED[name][1].replace("</body>", NAV + "</body>"))
    assert (line.links_offered > 0) is follows


def test_an_ordinary_page_is_a_clean_read_as_before(home, policy):
    e, line, _ = cycle_of(home, policy, FINE["contact"])
    assert (line.code, e.stage("reef.example")) == ("ok", "trial")


def test_a_page_over_the_size_cap_is_refused_and_its_site_is_not(home, policy):
    big = {"body": "<html><head><title>Big</title></head><body><p>" + "reef " * 2000 + "</p></body></html>", "headers": HTML}
    pages = {"/big": big, "/small": {"body": FINE["contact"], "headers": HTML}}
    e = Env(home, policy, {("reef.example", "*"): site(pages)}, trial_pages_per_day=9, pages_per_site_day=9)
    e.gate.max_bytes = 4000
    assert e.fr.offer("https://reef.example/big").queued and e.fr.offer("https://reef.example/small").queued
    first = e.cycle().lines[0]
    assert (first.code, first.stopped, first.records, e.stage("reef.example")) == ("body_too_large", None, 0, "probed")
    assert "over the size cap" in run_line(first)
    e.clock.t += 86400  # a site not yet in trial is read once a day
    second = e.cycle().lines[0]
    assert (second.code, e.stage("reef.example")) == ("ok", "trial")
