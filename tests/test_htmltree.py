# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
from __future__ import annotations

import time
from pathlib import Path

import pytest

from ninshubur.parse.htmltree import MAX_TEXT, card_groups, json_ld, microdata, parse_html

S = Path(__file__).parent / "samples" / "event_sites"
M = Path(__file__).parent / "malicious" / "event_sites"


def test_active_content_never_enters_the_tree():
    doc = parse_html((M / "script_heavy.html").read_bytes())
    tags = {n.tag for n in doc.find_all()}
    assert not tags & {"script", "style", "iframe", "object"}
    assert doc.scripts == 2 and doc.dropped >= 3
    text = doc.text()
    assert "steal()" not in text and "document.cookie" not in text and "display:none" not in text
    assert "onload" not in str([n.attrs for n in doc.find_all()])  # attribute whitelist
    assert "onerror" not in str([n.attrs for n in doc.find_all("img")])
    assert len(doc.ld_blocks) == 1 and json_ld(doc)[0]["name"] == "Only One"
    hrefs = [h for h, _, _ in doc.links()]
    assert "javascript:alert(3)" in hrefs  # kept as text: policy refuses it later; never executed here


def test_caps_make_hostile_pages_bounded():
    deep = parse_html((M / "deep_nesting.html").read_bytes(), max_depth=200)
    assert deep.limited and deep.count <= 202
    many = parse_html((M / "five_thousand_cards.html").read_bytes(), max_nodes=10_000)
    assert many.limited and many.count <= 10_000
    big_attr = parse_html(b'<a href="' + b"x" * 10_000 + b'">y</a>')
    assert len(big_attr.links()[0][0]) == 2048
    big_text = parse_html(b"<p>" + b"z" * 100_000 + b"</p>")
    assert len(big_text.find_all("p")[0].own_text()) <= 4096
    ld = parse_html(b'<script type="application/ld+json">' + b"[" * 100 + b"]" * 100 + b"</script>")
    assert json_ld(ld, max_depth=32) == []  # too deep: skipped, not raised
    bad = parse_html(b'<script type="application/ld+json">{not json</script>')
    assert json_ld(bad) == []


def test_tree_shape_and_helpers():
    doc = parse_html((S / "cards_linkedin.html").read_bytes())
    groups = card_groups(doc)
    assert any(len(g) == 5 and g[0].key == "div.speaker-card" for g in groups)
    card = next(g for g in groups if g[0].key == "div.speaker-card")[0]
    assert card.lines()[:2] == ["Jane Doe", "Head of Growth at Rocket Labs"]
    assert card.find_all("img") and card.find_all("a")[0].attrs["href"].startswith("https://www.linkedin.com/in/janedoe")
    assert "&" not in doc.find_all("h2")[1].text() or "Partners & Exhibitors" == doc.find_all("h2")[1].text()


def test_microdata():
    doc = parse_html((S / "microdata.html").read_bytes())
    md = [m for m in microdata(doc) if m["type"] == "Person"]
    assert [m["props"]["name"] for m in md] == ["Marie Curie", "Alan Turing", "Katherine Johnson"]
    assert md[0]["props"]["worksFor"] == "Radium Labs" and md[0]["props"]["sameAs"].startswith("https://www.linkedin.com/in/mcurie")


def test_garbage_input_does_not_raise():
    for raw in (b"", b"\xff\xfe\x00garbage<<<>>>", b"<" * 50_000, b"<a <b <c", "<p>ok</p>".encode("utf-16")):
        parse_html(raw)


def _shape(node) -> str:
    own = "".join(t.strip() for t in node.texts)
    return f"{node.tag}({own}{' '.join(_shape(c) for c in node.children)})"


@pytest.mark.parametrize("left_out, written", [
    ("<table><tr><th>A<th>B<tr><td>1<td>2</table><p>x</p>",
     "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table><p>x</p>"),
    ("<table><thead><tr><th>A<tbody><tr><td><b>1<tr><td>2</table>",
     "<table><thead><tr><th>A</th></tr></thead><tbody><tr><td><b>1</b></td></tr><tr><td>2</td></tr></tbody></table>"),
    ("<table><tr><td>1<table><tr><td>in<td>ner</table><td>2</table>",
     "<table><tr><td>1<table><tr><td>in</td><td>ner</td></tr></table></td><td>2</td></tr></table>"),
    ("<ul><li>a<ul><li>b<li>c</ul><li>d</ul>", "<ul><li>a<ul><li>b</li><li>c</li></ul></li><li>d</li></ul>"),
    ("<dl><dt>a<dd>1<dt>b<dd>2</dl>", "<dl><dt>a</dt><dd>1</dd><dt>b</dt><dd>2</dd></dl>"),
])
def test_a_page_may_leave_out_closing_tags(left_out, written):
    assert _shape(parse_html(left_out).root) == _shape(parse_html(written).root)


def test_a_long_table_without_closing_tags_is_read_to_its_end():
    doc = parse_html("<table>" + "<tr><td>a<td>b" * 500 + "</table>")
    assert len(doc.find_all("tr")) == 500 and not doc.limited


@pytest.mark.parametrize("tag", [
    '<embed src="/l.swf">', "<embed/>", "<svg class='logo'/>", "<math/>", "<object><embed></object>",
    "<object><embed></embed></object>", "<svg><svg/></svg>", "<svg><script/><style/><iframe/></svg>",
    "<svg><g><embed></g></svg>", "<video><svg/><math/></video>", "</embed>",
])
def test_an_element_with_no_end_tag_does_not_swallow_the_rest_of_the_page(tag):
    doc = parse_html(f"<header>{tag}</header><h2>Open roles</h2><a href='/r/1'>Welder wanted</a>")
    assert doc.text() == "Open roles Welder wanted" and [h for h, _, _ in doc.links()] == ["/r/1"]


@pytest.mark.parametrize("page", [
    "<svg><text>no</text><svg></svg><text>no</text></svg>", "<svg><svg/><a href='/no'>no</a></svg>",
    "<math><mi>no</mi><svg/><mi>no</mi></math>", "<object><embed></embed>no</object>", "<object><embed/>no</object>",
    "<svg/><script>no</script><style>no</style><!-- no -->", "<script/>no</script>", "<iframe/>no</iframe>",
    "<object><object/>no</object>no</object>",
])
def test_what_a_dropped_element_holds_stays_unread(page):
    doc = parse_html(f"{page}<p>yes</p>")
    assert doc.text() == "yes" and doc.links() == []


def test_a_page_of_loose_less_than_signs_costs_in_step_with_its_size():
    """html.parser hands each of them on as a text of its own, and an element's texts were counted again for every one: 40,000
    held the reader for 5 seconds, and the event sites' reader has no time limit."""
    began = time.process_time()
    doc = parse_html("<p>" + "<" * 40_000 + "</p><p>after</p>")
    assert time.process_time() - began < 2
    p, after = doc.find_all("p")
    assert "".join(p.texts) == "<" * MAX_TEXT and len(p.texts) == len(p.text_at) and after.texts == ["after"]


def test_an_element_keeps_texts_until_they_reach_the_limit():
    doc = parse_html("<p>" + "a" * (MAX_TEXT - 1) + "<br>" + "b" * (2 * MAX_TEXT) + "<br>c</p>")
    assert [len(t) for t in doc.find_all("p")[0].texts] == [MAX_TEXT - 1, MAX_TEXT]  # the one that crosses it is kept, no later one
