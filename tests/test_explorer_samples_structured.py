# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The fixture pages for an order's ``how`` block (``tests/samples/structured/``): invented content on topics the code
never names (open datasets in JSON-LD, used cars in microdata), one page with Person objects at every depth, one with no
structured data. ``test_explorer_mapped.py`` reads them."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from ninshubur.explorer import extract as ex
from ninshubur.parse.htmltree import parse_html

SAMPLES = Path(__file__).parent / "samples" / "structured"
FILES = ("dataset_jsonld.html", "car_microdata.html", "with_person.html", "plain.html")


def doc_of(name: str):
    return parse_html((SAMPLES / name).read_bytes())


@pytest.mark.parametrize("name", FILES)
def test_each_fixture_page_exists_and_parses(name):
    path = SAMPLES / name
    assert path.is_file()
    doc = parse_html(path.read_bytes())
    assert doc.count > 5 and not doc.limited


def test_the_fixture_topics_are_ones_the_code_never_names():
    """So a pass on these pages is not a pass by keyword."""
    pkg = Path(ex.__file__).parents[1]
    hits = [str(p.relative_to(pkg)) for p in pkg.rglob("*.py") if re.search(r"\b(Dataset|Car|DataDownload|Brand)\b", p.read_text())]
    assert hits == []


def test_the_parsed_fixtures_have_what_the_mapped_tests_lean_on():
    assert len(doc_of("dataset_jsonld.html").ld_blocks) == 1
    assert doc_of("car_microdata.html").find_all(pred=lambda n: n.attrs.get("itemtype", "").endswith("/Car"))
    assert len(doc_of("with_person.html").ld_blocks) == 1
    assert doc_of("with_person.html").find_all(pred=lambda n: n.attrs.get("itemtype", "").endswith("/Person"))
    assert not doc_of("plain.html").ld_blocks
    assert not doc_of("plain.html").find_all(pred=lambda n: "itemscope" in n.attrs)
