# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Bug hunt, adapters area: odd values and malformed input that a site controls must be dropped, never crash a read."""
from __future__ import annotations

import json
import random
import sys
import time
from html import escape

import pytest

from ninshubur.adapters.base import Fetched, FetchPlan, all_adapters, get_adapter
from ninshubur.adapters.provider_docs import _tokens, parse_page
from ninshubur.config import SourceConfig
from ninshubur.items import item_uid
from ninshubur.parse import htmltree, people
from ninshubur.parse.htmltree import parse_html
from ninshubur.parse.people import extract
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


def feed_items(items: str):
    plan = FetchPlan(url="https://blog.example.com/feed.xml", key="feed:x", max_bytes=1_000_000)
    body = f"<rss><channel>{items}</channel></rss>".encode()
    src = SourceConfig(name="feed", adapter="feed", params={})
    return get_adapter("feed").parse(src, Fetched(plan=plan, status=200, body=body), NOW).items


@pytest.mark.parametrize("guids", [
    ("&lt;1@blog.example.com&gt;", "&lt;2@blog.example.com&gt;"),     # markup-shaped: sanitising left nothing
    ("post &lt;1&gt;", "post &lt;2&gt;"),                               # part of it left, the same for both
    ("post &amp;lt;1&amp;gt;", "post &amp;lt;2&amp;gt;"),               # the same, escaped twice
    ("https://blog.example.com/" + "a" * 300 + "1", "https://blog.example.com/" + "a" * 300 + "2"),  # alike past the cap
])
def test_two_entries_with_different_guids_stay_two_records(guids):
    items = feed_items("".join(f"<item><title>t{i}</title><guid>{g}</guid><link>https://blog.example.com/{i}</link></item>"
                               for i, g in enumerate(guids)))
    assert len(items) == 2 and len({i.uid for i in items}) == 2


@pytest.mark.parametrize("title", ["", "   ", "&lt;br&gt;", "&lt;img src=x&gt;", "\u200b", "&amp;lt;p&amp;gt;"])
def test_a_post_whose_title_comes_out_empty_is_left_out(title):
    """Only in feeds: a job with such a title still counts as a job on its board (tests/test_careers_adapters.py)."""
    assert feed_items(f"<item><title>{title}</title><guid>1</guid><link>https://blog.example.com/1</link></item>") == []


def test_a_title_of_hidden_characters_only_is_still_a_finding():
    (item,) = feed_items("<item><title>\u202e</title><guid>1</guid><link>https://blog.example.com/1</link></item>")
    assert (item.taint_severity, item.taint_codes) == ("high", ("hidden_unicode",))


@pytest.mark.parametrize("guid", ["tag:blog.example.com,2026:1", "v2 -> a < b", "a < b", "a > b", "b" * 300])
def test_an_ordinary_guid_keeps_the_id_it_always_had(guid):
    (item,) = feed_items(f"<item><title>t</title><guid>{escape(guid)}</guid><link>https://blog.example.com/1</link></item>")
    assert item.uid == item_uid("feed", guid)


@pytest.mark.parametrize("guid", ["\u202e" + "a" * 320, "\u202epost &lt;1&gt;", "post &lt;\u202e1&gt;", "a" * 320 + "\u202e"],
                         ids=["long", "tag-shaped", "inside a tag", "past the cap"])
def test_a_hidden_character_in_an_id_that_is_replaced_is_still_a_finding(guid):
    """The id was cleaned before the schema looked at it, so the check for hidden characters saw a clean one."""
    (item,) = feed_items(f"<item><title>t</title><guid>{guid}</guid><link>https://blog.example.com/1</link></item>")
    assert (item.tainted, item.taint_severity, item.taint_codes) == (True, "high", ("hidden_unicode",))


def test_a_replaced_id_without_a_hidden_character_is_no_finding():
    (item,) = feed_items(f"<item><title>t</title><guid>{'a' * 320}</guid><link>https://blog.example.com/1</link></item>")
    assert not item.tainted and item.taint_codes == ()


BAD_LINKS = ["http://[", "//[", "https://[x]/speakers", "http://ex\u2100ample.com/sponsors"]


def event_page(html: str):
    plan = FetchPlan(url="https://conf.example.com/", key="event_sites:u1:home", purpose="event homepage: Conf")
    src = SourceConfig(name="events", adapter="event_sites", params={})
    return get_adapter("event_sites").parse(src, Fetched(plan=plan, status=200, body=html.encode()), NOW)


@pytest.mark.parametrize("bad", BAD_LINKS)
def test_a_link_nobody_can_read_does_not_stop_the_event_page(bad):
    ld = json.dumps({"@type": "Event", "sponsor": {"name": "Ld Co", "url": bad}})
    res = event_page(f'<a href="{bad}">Speakers</a><a href="/speakers">Speakers</a>'
                     f'<div class="sponsors"><div class="c"><a href="{bad}"><img alt="Acme"></a></div>'
                     f'<div class="c"><a href="https://bco.example/"><img alt="Bco"></a></div></div>'
                     f'<script type="application/ld+json">{ld}</script>'
                     f'<div itemscope itemtype="https://schema.org/Organization"><span itemprop="name">Md Co</span>'
                     f'<meta itemprop="url" content="{bad}"></div>')
    assert {e.name for e in res.items[0].entities} == {"Ld Co", "Md Co", "Acme", "Bco"}
    assert [p.url for p in res.followups] == ["https://conf.example.com/speakers"]


@pytest.mark.parametrize("odd_type", [[{}], [["Person"]], [1, {"a": 1}], {"@id": "x"}, 7])
def test_json_ld_with_an_odd_type_does_not_stop_the_event_page(odd_type):
    ld = json.dumps([{"@type": odd_type, "name": "Nobody"},
                     {"@type": "Event", "sponsor": {"name": "Ld Co"}}])
    res = event_page(f'<script type="application/ld+json">{ld}</script>')
    assert [e.name for e in res.items[0].entities] == ["Ld Co"]


@pytest.mark.parametrize("page, md, ids", [
    ("models-overview", "| Feature | A | B |\n| Claude API ID | a-1 | b-2 |\n| Context window | 1M |\n| Max output |\n"
                        "| Default effort | high |\n| Retirement |\n", ["a-1", "b-2"]),
    ("pricing", "| Model | Base input |\n| Claude A (over , tokens) | $1 | - | - | - | $2 |\n| Claude B | $1 | - | - | - | $2 |\n",
     ["claude-b"]),
])
def test_a_table_with_a_short_row_or_a_bare_comma_is_still_read(page, md, ids):
    assert [r["model_id"] for r in parse_page("anthropic", page, md)] == ids


def test_a_model_page_with_punctuation_where_numbers_stand_keeps_what_it_can_read():
    md = ("Model ID: `gpt-x`\na large, context window and, max output tokens\n"
          "| Input | $. | 1M tokens |\n| Output | $1.2.3 | 1M tokens |\n")
    assert parse_page("openai", "model-pages", md) == [{"model_id": "gpt-x", "status": "active"}]


def test_a_long_context_multiplier_that_is_no_number_is_left_out():
    md = ("Model ID: `gpt-x`\n| Input | $2 | 1M tokens |\n| Output | $8 | 1M tokens |\n"
          "Prompts with more than 200K input tokens are priced at ..x input and 1.5x output.\n")
    (row,) = parse_page("openai", "model-pages", md)
    assert row["input_per_mtok"] == 2 and "long_context_input" not in row


def test_a_long_run_of_digits_and_commas_is_read_in_linear_time():
    md = "Model ID: `gpt-x`\n" + "1," * 100_000   # the page's cap is 200,000 bytes; this took minutes
    start = time.perf_counter()
    parse_page("openai", "model-pages", md)
    assert time.perf_counter() - start < 5


def test_a_deeply_nested_page_with_many_card_groups_is_read_in_seconds():
    """Every group asked every ancestor for its heading by walking that ancestor's whole subtree."""
    html = "<div>" * 190 + "<ul><li class='a'>x</li><li class='a'>y</li></ul>" * 5000
    start = time.perf_counter()
    extract(parse_html(html), "https://conf.example.com/")
    assert time.perf_counter() - start < 15


LONG = "9" * 5_000   # past the 4,300 digits int() takes from a text, and past the largest float


@pytest.mark.parametrize("page, md, row", [
    ("models-overview", "| Feature | A |\n| Claude API ID | a-1 |\n| Context window | {n} |\n| Max output | 64K |\n",
     {"model_id": "a-1", "name": "A", "status": "active", "max_output": 64_000}),
    ("models-overview", "| Feature | A |\n| Claude API ID | a-1 |\n| Context window | 1M |\n| Max output | {n}K tokens |\n",
     {"model_id": "a-1", "name": "A", "status": "active", "context": 1_000_000}),
    ("pricing", "| Model | Base input |\n| Claude A (up to 200,000 tokens) | $1 | - | - | - | $2 |\n"
                "| Claude A (over {n} tokens) | $3 | - | - | - | $4 |\n",
     {"model_id": "claude-a", "name": "Claude A", "input_per_mtok": 1, "output_per_mtok": 2}),
    ("model-pages", "Model ID: `a-1`\n{n} context window\n128,000 max output tokens\n",
     {"model_id": "a-1", "status": "active", "max_output": 128_000}),
    ("model-pages", "Model ID: `a-1`\n400,000 context window\n{n} max output tokens\n",
     {"model_id": "a-1", "status": "active", "context": 400_000}),
    ("model-pages", "Model ID: `a-1`\n| Input | $2 | 1M tokens |\n| Output | $8 | 1M tokens |\n"
                    "Prompts with more than {n}K input tokens are priced at 2x input and 1.5x output.\n",
     {"model_id": "a-1", "status": "active", "input_per_mtok": 2, "output_per_mtok": 8}),
], ids=["context", "output", "threshold", "openai context", "openai output", "openai threshold"])
@pytest.mark.parametrize("n", [LONG, "9" * 400, "9," * 200 + "9", "9" * 16], ids=["5000 digits", "400 digits", "commas", "16 digits"])
def test_a_number_too_long_to_be_one_is_left_out_and_the_rest_of_the_page_is_read(page, md, row, n):
    provider = "openai" if page == "model-pages" else "anthropic"
    assert parse_page(provider, page, md.replace("{n}", n)) == [row]


@pytest.mark.parametrize("cell", ["9" * 10_000 + "x", "9," * 5_000 + "x", "1." + "9" * 10_000 + "x"], ids=["digits", "commas", "decimals"])
def test_a_long_run_of_digits_in_an_overview_cell_is_read_at_once(cell):
    """Every digit was tried as the start of the number, and from each one the rest was read again: 20,000 took 22 s."""
    start = time.perf_counter()
    assert _tokens(cell) is None
    assert time.perf_counter() - start < 1


@pytest.mark.parametrize("cell, n", [
    ("1M tokens", 1_000_000), ("200K", 200_000), ("1.5M", 1_500_000), ("200,000 tokens", 200_000), ("~64 k", 64_000), ("100,000,000", 100_000_000),
    ("up to 1,000,000, in beta", 1_000_000), ("128,000,", 128_000), ("64,000, ", 64_000), ("none", None), ("", None), ("9" * 5_000 + " or 200K", 200_000)])
def test_an_ordinary_number_of_tokens_is_read_as_before(cell, n):
    assert _tokens(cell) == n


def lines_run(html: str) -> tuple[int, int]:
    """(lines of the page reader's code that run while people are extracted from ``html``, nodes on the page)."""
    doc = parse_html(html)
    assert not doc.limited
    files, count = {people.__file__, htmltree.__file__}, 0

    def trace(frame, event, arg):
        nonlocal count
        if frame.f_code.co_filename not in files:
            return None
        count += event == "line"
        return trace

    before = sys.gettrace()
    sys.settrace(trace)
    try:
        extract(doc, "https://conf.example.com/")
    finally:
        sys.settrace(before)
    return count, doc.count


CARDS = "<ul><li class='a'>x</li><li class='a'>y</li></ul>" * 40


@pytest.mark.parametrize("page", [
    lambda n: "<div>" * 190 + "<h1>" + "<b></b>" * n + "</h1>" + CARDS,       # one long heading above every group
    lambda n: "<h1>" * 190 + "<b></b>" * n + CARDS,                           # a heading in a heading, 190 times
    lambda n: "<div>" * 190 + "<h1>" + "<b></b>" * n + "</h1>"                # as many organisations as there is room for
              + "<p itemscope itemtype='https://schema.org/Organization'><i itemprop='name'>A</i></p>" * (n // 4),
], ids=["one heading", "nested headings", "microdata"])
def test_reading_a_nested_page_costs_work_in_step_with_its_size(page):
    """The text of a heading was read again for every ancestor of every group: 283 KB took 89 s. Counted in lines of code
    that run, not in seconds: a page with more nodes may cost more, but no more for each node."""
    (small, small_nodes), (big, big_nodes) = lines_run(page(40)), lines_run(page(160))
    assert (big - small) / (big_nodes - small_nodes) < 100


def test_a_section_heading_still_names_the_role_of_the_cards_under_it():
    html = ("<section class='one'><div><h2>Our exhibitors</h2></div><ul><li class='a'><img alt='Acme'></li><li class='a'><img alt='Bco'></li></ul>"
            "</section><section class='two'><h3>Partners</h3><ul><li class='b'><img alt='Cco'></li><li class='b'><img alt='Dco'></li></ul></section>")
    got = {(o["name"], o["role"]) for o in extract(parse_html(html), "https://conf.example.com/").orgs}
    assert got == {("Acme", "exhibitor"), ("Bco", "exhibitor"), ("Cco", "partner"), ("Dco", "partner")}


ODD = [None, True, 0, -1, 10**400, -10**400, 1e308, float("inf"), float("nan"), "", " ", "<br>", "\ud800", "a" * 10_000, [], {}, [None], [{}],
       ["x", "\udfff"], {"a": 1}, "https://[", "https://example.com/\udfff", "Mon, 1 Jan 99999999999999999999 00:00:00 +0000",
       "9999-12-31T23:59:59-23:59", "0001-01-01T00:00:00+23:00", "1e400", "nan"]


@pytest.mark.parametrize("sid", sorted(s for s in SCHEMAS if not s.startswith("order.")))
def test_no_mix_of_odd_values_raises_or_yields_a_value_storage_cannot_take(sid):
    rng = random.Random(sid)
    schema = get_schema(sid)
    for _ in range(300):
        rec: dict = {}
        for name, spec in schema["fields"].items():
            *parents, leaf = (spec.get("path") or name).split(".")
            cur = rec
            for p in parents:
                cur = cur.setdefault(p.removesuffix("[]"), {})
            cur[leaf] = rng.choice(ODD)
        data: object = [rec]
        for p in reversed((schema.get("root") or "").split(".")) if schema.get("root") else ():
            data = {p: data}
        for row in project(data, schema, NOW).rows:
            json.dumps(row, allow_nan=False, ensure_ascii=False).encode("utf-8")


BODIES = [b"", b"[]", b"{}", b"null", b"1", b'"x"', b"\xff\xfe", b"[1,2]", b'{"jobs":1}', b'{"jobs":[null]}', b'{"data":null}',
          b'{"data":{"positions":1,"count":5}}', b'{"hits":{}}', b'{"incidents":{},"components":[]}', b'[{"id":1e400}]', b"<rss/>",
          b"# x\n| Model | Base input |\n", b"<html></html>", b"AF_initDataCallback({key: 'ds:1', hash: '1', data:[[[null]]]",
          b"AF_initDataCallback({key: 'ds:1', hash: '1', data:[[[\"\\ud800\",\"t\"]]]"]
KEYS = {"lever": "lever:acme:0", "workday": "workday:a.wd1.myworkdayjobs.com:x", "event_sites": "event_sites:u1:home",
        "provider_docs": "provider_docs:anthropic:pricing", "openfda": "openfda:label:x"}


@pytest.mark.parametrize("name", sorted(all_adapters()))
def test_every_adapter_reads_a_junk_body_without_raising(name):
    src = SourceConfig(name=name, adapter=name, params={"provider": "anthropic"}, trust={"hosts": ["careers.example.com"]})
    for schema in (None, "hn_comment.v1") if name == "hn" else (None,):
        plan = FetchPlan(url="https://careers.example.com/x", key=KEYS.get(name, f"{name}:x"), max_bytes=10**6,
                         purpose="event homepage: x", schema=schema)
        for body in BODIES:
            get_adapter(name).parse(src, Fetched(plan=plan, status=200, body=body), NOW)
