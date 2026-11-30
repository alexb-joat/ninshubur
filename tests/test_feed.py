"""RSS and Atom feeds: refused before any XML parser runs, read through a declared schema, never a fetch target."""
from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

from ninshubur.parse import feedxml
from tests.conftest import load_sample

MAX = 1_000_000


@pytest.fixture
def no_parser(monkeypatch):
    """Any XML parser entry point that runs fails the test: a refused body never reaches one."""
    def boom(*a, **k):
        raise AssertionError("an XML parser ran on a body that had to be refused first")
    for name in ("fromstring", "XML", "parse", "iterparse", "XMLParser", "XMLPullParser"):
        monkeypatch.setattr(ET, name, boom)


@pytest.mark.parametrize("sample, code", [
    ("feed/billion_laughs.xml", "xml_doctype"),
    ("feed/external_entity.xml", "xml_entity"),
    ("feed/doctype_only.xml", "xml_doctype"),
])
def test_refuse_declarations_before_parsing(no_parser, sample, code):
    root, finding = feedxml.parse_xml(load_sample(sample), MAX)
    assert root is None and finding.code == code and finding.severity == "high"


@pytest.mark.parametrize("body, code", [
    (b"\xef\xbb\xbf  \n<?xml version='1.0'?><!DOCTYPE x><rss/>", "xml_doctype"),  # after a BOM and whitespace
    (b"<rss><channel><!doctype lower></channel></rss>", "xml_doctype"),             # any case
    (b"<rss><![CDATA[ <!ENTITY a 'b'> ]]></rss>", "xml_entity"),                    # anywhere in the body, CDATA included
    (b"<rss><! DOCTYPE x></rss>", "xml_doctype"),                                   # a space inside the marker
    ("<?xml version='1.0' encoding='UTF-16'?><rss/>".encode("utf-16"), "xml_encoding"),
    (b"<?xml version='1.0' encoding='cp037'?><rss/>", "xml_encoding"),
    (b"<rss>\x00<channel/></rss>", "xml_encoding"),
    (b"<rss>" + b"<a/>" * 60_000 + b"</rss>", "xml_too_many_elements"),
    (b" \n ", "xml_empty"),
])
def test_refuse_odd_bodies_before_parsing(no_parser, body, code):
    root, finding = feedxml.parse_xml(body, MAX)
    assert root is None and finding.code == code


def test_refuse_a_body_over_the_plan_cap_before_parsing(no_parser):
    root, finding = feedxml.parse_xml(b"<rss>" + b"x" * 5000 + b"</rss>", 1000)
    assert root is None and finding.code == "xml_too_large"


def test_refuse_malformed_xml():
    root, finding = feedxml.parse_xml(load_sample("feed/malformed.xml"), MAX)
    assert root is None and finding.code == "xml_malformed"


def test_refuse_xml_nested_too_deep():
    deep = b"<a>" * 40 + b"</a>" * 40
    root, finding = feedxml.parse_xml(deep, MAX)
    assert root is None and finding.code == "xml_too_deep"


def test_clean_feeds_do_reach_the_parser():
    for sample, tag in (("feed/rss.xml", "rss"), ("feed/atom.xml", "{http://www.w3.org/2005/Atom}feed")):
        root, finding = feedxml.parse_xml(load_sample(sample), MAX)
        assert finding is None and root.tag == tag
