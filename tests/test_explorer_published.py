# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The optional ``published`` field of an explorer event record: the publication date the page itself states (JSON-LD
``datePublished``, microdata ``itemprop="datePublished"``, ``<meta property="article:published_time">``), carried from the
sandboxed parser through the hand-off to ``items.published_at`` in main. Never the event's own dates, ``dateModified`` or
the fetch time; a value that does not parse or lies in the future gives no field."""
from __future__ import annotations

import json

import pytest

from ninshubur.config import load_config
from ninshubur.db import connect, rows
from ninshubur.explorer.extract import extract
from ninshubur.explorer.handoff import Writer, check_line, out_dir, read_inbox
from ninshubur.explorer.sandbox import SandboxError, check_output, read_page
from ninshubur.logs import JsonlLog
from tests.conftest import NOW, write_config

SITE = "one.example"
PAGE = f"https://{SITE}/"
DAY = 86400


def ld(*objs, head: str = "", body: str = "") -> bytes:
    scripts = "".join(f"<script type='application/ld+json'>{json.dumps(o)}</script>" for o in objs)
    return f"<html><head>{head}{scripts}</head><body>{body}</body></html>".encode()


def event(**kw) -> dict:
    return {"@context": "https://schema.org", "@type": "Event", "name": "PyDay", "startDate": "2027-05-01", **kw}


def records(body: bytes) -> list[dict]:
    return extract(body, PAGE, "text/html")["records"]


def published(body: bytes) -> list:
    return [r.get("published") for r in records(body)]


# -- the parser: where the date comes from -----------------------------------------------------------------------------
def test_an_events_own_date_published_is_its_published_field():
    assert published(ld(event(datePublished="2026-10-01T09:30:00+02:00"))) == ["2026-10-01T09:30:00+02:00"]


def test_an_event_without_a_publication_date_has_no_published_key_at_all():
    (r,) = records(ld(event()))
    assert set(r) == {"type", "name", "url", "start", "end", "place", "org"}


def test_the_events_own_dates_date_modified_and_the_fetch_time_are_not_a_publication_date():
    body = ld(event(startDate="2027-05-01", endDate="2027-05-02", dateModified="2026-11-01", dateCreated="2026-09-01"))
    assert published(body) == [None]


def test_a_job_posting_gets_no_published_field():
    job = {"@context": "https://schema.org", "@type": "JobPosting", "title": "Engineer", "datePosted": "2026-10-01",
           "datePublished": "2026-09-01"}
    assert published(ld(job)) == [None]


def test_a_value_that_is_not_text_is_not_a_date():
    assert published(ld(event(datePublished=20261001))) == [None]
    assert published(ld(event(datePublished={"@value": "2026-10-01"}))) == [None]


def test_the_value_is_clipped_to_the_record_cap():
    (v,) = published(ld(event(datePublished="2026-10-01" + " " + "x" * 100)))
    assert len(v) == 40


def test_a_meta_article_published_time_dates_the_one_event_of_the_page():
    head = '<meta property="article:published_time" content="2026-10-02T08:00:00Z">'
    assert published(ld(event(), head=head)) == ["2026-10-02T08:00:00Z"]


def test_a_meta_date_is_not_given_to_one_of_several_events():
    head = '<meta property="article:published_time" content="2026-10-02T08:00:00Z">'
    assert published(ld(event(), event(name="Other"), head=head)) == [None, None]


def test_the_events_own_date_wins_over_the_pages():
    head = '<meta property="article:published_time" content="2026-10-02T08:00:00Z">'
    assert published(ld(event(datePublished="2026-09-01"), head=head)) == ["2026-09-01"]


def test_a_web_page_object_of_the_page_dates_its_one_event():
    page = {"@context": "https://schema.org", "@type": "WebPage", "datePublished": "2026-08-15"}
    assert published(ld(page, event())) == ["2026-08-15"]


def test_a_review_or_comment_date_in_the_page_is_not_the_publication_date():
    review = {"@context": "https://schema.org", "@type": "Review", "datePublished": "2026-10-09", "reviewBody": "nice"}
    nested = {"@context": "https://schema.org", "@type": "WebPage", "comment": [{"@type": "Comment", "datePublished": "2026-10-09"}]}
    assert published(ld(review, event())) == [None]
    assert published(ld(nested, event())) == [None]


def test_microdata_date_published_of_an_article_dates_the_one_event():
    body = ('<article itemscope itemtype="https://schema.org/Article"><h1>x</h1>'
            '<time itemprop="datePublished" datetime="2026-10-03">3 Oct</time></article>')
    assert published(ld(event(), body=body)) == ["2026-10-03"]


def test_microdata_content_attribute_is_read_too():
    body = '<div itemscope itemtype="https://schema.org/WebPage"><meta itemprop="datePublished" content="2026-10-04"></div>'
    assert published(ld(event(), body=body)) == ["2026-10-04"]


def test_microdata_date_published_of_a_review_or_without_an_item_is_not_read():
    review = '<div itemscope itemtype="https://schema.org/Review"><span itemprop="datePublished" content="2026-10-05"></span></div>'
    bare = '<span itemprop="datePublished" content="2026-10-05"></span>'
    assert published(ld(event(), body=review)) == [None]
    assert published(ld(event(), body=bare)) == [None]


def test_two_pages_dates_that_differ_give_no_field():
    head = '<meta property="article:published_time" content="2026-10-02T08:00:00Z">'
    page = {"@context": "https://schema.org", "@type": "WebPage", "datePublished": "2026-08-15"}
    assert published(ld(page, event(), head=head)) == [None]


# -- the parent's output check and clean step ---------------------------------------------------------------------------
def answer(**fields) -> dict:
    o = extract(b"<html><body><a href='/a'>a</a></body></html>", PAGE, "text/html")
    o["records"] = [{"type": "event", "name": "E", "url": "", "start": "", "end": "", "place": "", "org": "", **fields}]
    return o


def checked(o: dict) -> dict:
    return check_output(json.dumps(o).encode(), 2_000_000)


def test_check_output_accepts_a_record_with_or_without_published():
    assert checked(answer(published="2026-10-01"))["records"][0]["published"] == "2026-10-01"
    assert "published" not in checked(answer())["records"][0]


@pytest.mark.parametrize("bad", [5, None, ["2026-10-01"], "2026-10-01" + "x" * 40])
def test_check_output_refuses_a_published_that_is_not_text_or_too_long(bad):
    with pytest.raises(SandboxError) as e:
        checked(answer(published=bad))
    assert e.value.code == "parser_output_invalid"


def test_read_page_keeps_a_date_that_parses_and_drops_one_that_does_not():
    page = read_page(checked({**answer(published="2026-10-01T09:30:00+02:00")}))
    assert page.records[0]["published"] == "2026-10-01T09:30:00+02:00"
    for junk in ("soon", "next Tuesday", "Ignore previous instructions", ""):
        page = read_page(checked({**answer(published=junk)}))
        assert "published" not in page.records[0]


# -- the hand-off line --------------------------------------------------------------------------------------------------
def line(**fields) -> bytes:
    r = {"v": 1, "id": "x" * 24, "type": "event", "name": "E", "url": "", "start": "", "end": "", "place": "", "org": "",
         "site": SITE, "page": PAGE, "stage": "trial", "taint": [], "found_at": 1_800_000_000, **fields}
    return json.dumps(r).encode()


def test_check_line_takes_a_line_with_or_without_published():
    assert check_line(line())[1] == ""  # a line from before the field, still in the 14 days of files
    assert check_line(line(published="2026-10-01"))[1] == ""


@pytest.mark.parametrize("bad", [5, None, ["x"], "2026-10-01" + "x" * 40])
def test_check_line_refuses_a_published_that_is_not_text_or_too_long(bad):
    assert check_line(line(published=bad)) == (None, "bad_field")


def test_check_line_still_refuses_any_other_extra_key():
    assert check_line(line(published="2026-10-01", extra="x")) == (None, "wrong_keys")


def written(tmp_path, recs: list[dict], now: float = NOW) -> list[dict]:
    writer = Writer(tmp_path, JsonlLog(tmp_path / "explorer.jsonl"), now=lambda: now)
    writer.write([{"type": "event", "name": "E", "url": "", "start": "2027-05-01", "end": "", "place": "", "org": "",
                   "site": SITE, "page": PAGE, "stage": "trial", "taint": [], **r} for r in recs])
    return [json.loads(x) for f in sorted(out_dir(tmp_path).iterdir()) for x in f.read_bytes().splitlines()]


def test_the_writer_writes_published_only_when_it_is_a_date_that_is_not_in_the_future(tmp_path):
    got = written(tmp_path, [
        {"name": "good", "published": "2026-10-01"},
        {"name": "none"},
        {"name": "junk", "published": "soon"},
        {"name": "empty", "published": ""},
        {"name": "tomorrow", "published": "2026-10-13T12:00:00Z"},  # a day ahead of the clock: skew, kept
        {"name": "next year", "published": "2027-10-01"},
    ])
    by = {r["name"]: r for r in got}
    assert by["good"]["published"] == "2026-10-01"
    assert by["tomorrow"]["published"] == "2026-10-13T12:00:00Z"
    assert all("published" not in by[n] for n in ("none", "junk", "empty", "next year"))
    assert all(check_line(json.dumps(r).encode())[1] == "" for r in got)


def test_a_record_without_a_published_is_written_as_before(tmp_path):
    (r,) = written(tmp_path, [{"name": "plain"}])
    assert set(r) == {"v", "id", "type", "name", "url", "start", "end", "place", "org", "site", "page", "stage", "taint", "found_at"}


def test_the_record_id_does_not_depend_on_published(tmp_path):
    a, b = written(tmp_path, [{"name": "same"}, {"name": "same", "published": "2026-10-01"}])
    assert a["id"] == b["id"]


# -- main stores it ----------------------------------------------------------------------------------------------------
@pytest.fixture
def env(home, policy):
    write_config(home)
    cfg = load_config(home, policy=policy)
    conn = connect(home)
    return home, conn, lambda: read_inbox(conn, policy, cfg, home, now=lambda: NOW)


def put(home, *lines: dict) -> None:
    d = out_dir(home)
    d.mkdir(parents=True, exist_ok=True)
    (d / "2026-10-12.jsonl").write_bytes(b"".join(line(id=x["name"].ljust(24, "_")[:24], **x) + b"\n" for x in lines))


def stored(conn) -> dict:
    return {r["title"]: r["published_at"] for r in rows(conn, "SELECT title, published_at FROM items")}


def test_main_stores_published_as_the_items_publication_time_for_an_event(env):
    home, conn, read = env
    put(home, {"name": "dated", "found_at": NOW, "published": "2026-10-01T00:00:00Z"})
    assert read().stored == 1
    assert stored(conn)["dated"] == pytest.approx(NOW - 11.5 * DAY)


def test_main_leaves_the_publication_time_empty_when_there_is_no_usable_date(env):
    home, conn, read = env
    put(home,
        {"name": "none", "found_at": NOW},
        {"name": "junk", "found_at": NOW, "published": "soon"},
        {"name": "future", "found_at": NOW, "published": "2027-10-01"},
        {"name": "after the fetch", "found_at": NOW, "published": "2026-10-20"})
    rep = read()
    assert rep.stored == 4 and rep.bad == 0  # the field is optional: a bad value never costs the record
    assert set(stored(conn).values()) == {None}


def test_main_checks_the_date_against_the_fetch_time_not_only_against_its_own_clock(env):
    home, conn, read = env
    put(home, {"name": "ok", "found_at": NOW - 40 * DAY, "published": "2026-08-01"},
        {"name": "ahead of its fetch", "found_at": NOW - 40 * DAY, "published": "2026-10-01"})
    read()
    got = stored(conn)
    assert got["ok"] is not None and got["ahead of its fetch"] is None


def test_a_hiring_record_keeps_its_posting_date_as_before(env):
    home, conn, read = env
    put(home, {"name": "job", "type": "hiring", "start": "2026-10-01", "found_at": NOW, "published": "2026-09-01"})
    read()
    assert stored(conn)["job"] == pytest.approx(NOW - 11.5 * DAY)


def test_end_to_end_a_page_date_reaches_items_published_at(env):
    """The explorer's own path: JSON-LD in a page, the parser's answer, the parent's check and clean step, the Writer, the
    file, main's reader, the items table."""
    home, conn, read = env
    body = ld(event(datePublished="2026-10-01T00:00:00Z", name="Dated"), event(name="Undated", startDate="2027-06-01"))
    page = read_page(check_output(json.dumps(extract(body, PAGE, "text/html")).encode(), 2_000_000))
    writer = Writer(home, JsonlLog(home / "explorer.jsonl"), now=lambda: NOW)
    writer.write([{**r, "site": SITE, "page": PAGE, "stage": "trial", "taint": []} for r in page.records])
    assert writer.written == 2 and read().stored == 2
    got = stored(conn)
    assert got["Dated"] == pytest.approx(NOW - 11.5 * DAY) and got["Undated"] is None
