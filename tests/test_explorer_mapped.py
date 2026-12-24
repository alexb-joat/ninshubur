# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What an order's ``how`` block reads out of a page (``extract.mapped``): JSON-LD objects of the listed types, then
microdata, through dotted paths; raw capped strings and string lists; a Person never entered; a bounded walk.

The fixture pages are in ``tests/samples/structured/``: invented content on topics the code never names (open datasets
in JSON-LD, used cars in microdata), one page with Person objects at every depth, one with no structured data."""
from __future__ import annotations

import json
import random
import time
from pathlib import Path

import pytest

from ninshubur.explorer import extract as ex
from ninshubur.explorer.extract import MAPPED_CAPS, extract, mapped
from ninshubur.parse.htmltree import parse_html

SAMPLES = Path(__file__).parent / "samples" / "structured"
BASE = "https://shelf.example/listing"
FILES = ("dataset_jsonld.html", "car_microdata.html", "with_person.html", "plain.html")

DATASET = {"structured": {"types": ["Dataset"], "map": {
    "name": "name", "publisher": "publisher.name", "coverage": "temporalCoverage", "keywords": "keywords",
    "download": "distribution.contentUrl", "page": "url", "format": "distribution.encodingFormat"}}}
CAR = {"structured": {"types": ["Car"], "map": {
    "name": "name", "maker": "brand.name", "price": "offers.price", "year": "vehicleModelDate", "link": "url"}}}


def doc_of(name: str):
    return parse_html((SAMPLES / name).read_bytes())


def ld_doc(blob) -> object:
    return parse_html("<script type='application/ld+json'>" + json.dumps(blob) + "</script>")


def walk_strings(v):
    """Every string in a nested value, to look for what must never be there."""
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for k, x in v.items():
            yield k
            yield from walk_strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from walk_strings(x)


# -- JSON-LD ------------------------------------------------------------------------------------------------------

def test_json_ld_dotted_paths_and_list_takes_the_first_item_with_the_property():
    recs = mapped(doc_of("dataset_jsonld.html"), BASE, DATASET)
    assert recs[0] == {
        "name": "Coastal sensor readings 2025", "publisher": "Harbour Survey Office", "coverage": "2025-01-01/2025-12-31",
        "keywords": ["tides", "temperature", "coast"],
        # the first distribution has no contentUrl: the list takes the first item that has the property
        "download": "https://shelf.example/files/coastal-2025.json", "format": "text/csv",
        "page": "https://shelf.example/datasets/coastal-2025"}


def test_json_ld_records_come_in_page_order_and_a_missing_field_is_left_out():
    recs = mapped(doc_of("dataset_jsonld.html"), BASE, DATASET)
    assert [r["name"] for r in recs] == ["Coastal sensor readings 2025", "Glacier outlines 2020"]
    assert recs[1] == {"name": "Glacier outlines 2020", "publisher": "Ice Atlas Group", "coverage": "2020",
                       "page": "https://shelf.example/datasets/glaciers-2020"}


def test_only_the_listed_types_are_read():
    assert mapped(doc_of("dataset_jsonld.html"), BASE, {"structured": {"types": ["Book"], "map": {"name": "name"}}}) == []
    sites = mapped(doc_of("dataset_jsonld.html"), BASE, {"structured": {"types": ["WebSite"], "map": {"n": "name"}}})
    assert sites == [{"n": "Open Data Shelf"}]


def test_a_type_written_as_an_iri_or_with_a_prefix_is_the_same_type():
    d = ld_doc({"@type": "http://schema.org/Dataset", "name": "A"})
    assert mapped(d, BASE, {"structured": {"types": ["schema:Dataset"], "map": {"n": "name"}}}) == [{"n": "A"}]
    d = ld_doc({"@type": ["Thing", "schema:Dataset"], "name": "B"})
    assert mapped(d, BASE, {"structured": {"types": ["Dataset"], "map": {"n": "name"}}}) == [{"n": "B"}]


def test_strings_and_lists_of_strings_only():
    d = ld_doc({"@type": "Dataset", "name": "N", "n": 42, "f": 2.5, "b": True, "nul": None, "nan": float("nan"),
                "obj": {"name": "Named", "x": {"deep": 1}}, "nameless": {"x": 1}, "val": {"@value": "wrapped"},
                "mix": ["a", 1, None, {"name": "n"}, ["nested"], True, {"x": 1}]})
    fields = {k: k for k in ("n", "f", "b", "nul", "nan", "obj", "nameless", "val", "mix")}
    [rec] = mapped(d, BASE, {"structured": {"types": ["Dataset"], "map": fields}})
    assert rec == {"n": "42", "f": "2.5", "b": "true", "obj": "Named", "val": "wrapped", "mix": ["a", "1", "n", "true"]}
    assert all(isinstance(v, str) or (isinstance(v, list) and all(isinstance(x, str) for x in v)) for v in rec.values())


def test_values_are_capped_and_whitespace_is_collapsed():
    d = ld_doc({"@type": "Dataset", "name": "x" * 5000, "tags": [f"t{i}" for i in range(500)], "w": "a \n\t b",
                "link": "https://far.example/" + "p" * 3000, "page": "javascript:alert(1)"})
    fields = {"name": "name", "tags": "tags", "w": "w", "link": "link", "url": "url"}
    [rec] = mapped(d, BASE, {"structured": {"types": ["Dataset"], "map": fields}})
    assert len(rec["name"]) == MAPPED_CAPS["value"]
    assert len(rec["tags"]) == MAPPED_CAPS["items"] and all(len(t) <= MAPPED_CAPS["value"] for t in rec["tags"])
    assert rec["w"] == "a b"
    assert "link" in rec  # a path that doesn't name a URL stays text; the next two are URL properties
    d = ld_doc({"@type": "Dataset", "name": "n", "url": "https://far.example/" + "p" * 3000, "sameAs": "javascript:alert(1)"})
    [rec] = mapped(d, BASE, {"structured": {"types": ["Dataset"], "map": {"u": "url", "s": "sameAs", "name": "name"}}})
    assert rec == {"name": "n"}  # over-long and non-http(s) links are dropped, the record goes on


def test_at_most_fifty_records_and_fields_forty():
    d = ld_doc([{"@type": "Dataset", "name": f"n{i}"} for i in range(200)])
    assert len(mapped(d, BASE, {"structured": {"types": ["Dataset"], "map": {"n": "name"}}})) == ex.MAX_RECORDS
    many = {f"f{i}": "name" for i in range(100)}
    [rec] = mapped(ld_doc({"@type": "Dataset", "name": "n"}), BASE, {"structured": {"types": ["Dataset"], "map": many}})
    assert len(rec) == MAPPED_CAPS["fields"]


@pytest.mark.parametrize("how", [None, {}, [], "x", {"structured": None}, {"structured": {"types": [], "map": {"a": "b"}}},
                                 {"structured": {"types": ["Dataset"], "map": {}}},
                                 {"structured": {"types": ["Dataset"], "map": {"a": ""}}},
                                 {"structured": {"types": ["Dataset"], "map": {"a": "x..y"}}},
                                 {"structured": {"types": ["Dataset"], "map": {"a": 7, 3: "name"}}},
                                 {"structured": {"types": [7, None], "map": {"a": "name"}}},
                                 {"structured": {"types": "Dataset", "map": {"a": "name"}}},
                                 {"structured": {"types": ["Dataset"], "map": {"a": ".".join(["p"] * 20)}}}])
def test_a_how_block_that_asks_for_nothing_gives_nothing(how):
    assert mapped(doc_of("dataset_jsonld.html"), BASE, how) == []


# -- microdata ----------------------------------------------------------------------------------------------------

def test_microdata_item_types_are_matched_by_their_ending_and_nested_items_are_reached_by_path():
    recs = mapped(doc_of("car_microdata.html"), BASE, CAR)
    assert recs == [
        {"name": "Meadow 1.2 hatchback", "maker": "Meadow Motors", "price": "4200", "year": "2016",
         "link": "https://shelf.example/cars/meadow-12"},
        {"name": "Reedmoor estate", "maker": "Reedmoor", "price": "7900"}]  # http:// and https:// itemtypes both match


def test_microdata_ignores_items_of_other_types():
    recs = mapped(doc_of("car_microdata.html"), BASE, {"structured": {"types": ["Organization"], "map": {"n": "name"}}})
    assert recs == [{"n": "Dealer side box"}]


def test_microdata_repeated_property_is_a_list_and_the_first_wins_in_a_path():
    html = ("<div itemscope itemtype='https://schema.org/Car'><b itemprop='name'>A</b><i itemprop='tag'>x</i>"
            "<i itemprop='tag'>y</i><i itemprop='tag'>z</i></div>")
    [rec] = mapped(parse_html(html), BASE, {"structured": {"types": ["Car"], "map": {"name": "name", "tags": "tag"}}})
    assert rec == {"name": "A", "tags": ["x", "y", "z"]}


def test_microdata_values_are_read_where_html_keeps_them_and_text_in_the_order_of_the_page():
    html = ("<div itemscope itemtype='https://schema.org/Car'><h2 itemprop='name'>Low <em>Pass</em> estate</h2>"
            "<link itemprop='url' href='/cars/low-pass'><img itemprop='image' src='/img/a.jpg' alt='A car on a hill'>"
            "<data itemprop='seats' value='5'>five seats</data><meter itemprop='wear' value='0.3'>a third</meter>"
            "<data itemprop='doors'>4</data></div>")
    paths = {k: k for k in ("name", "url", "image", "seats", "wear", "doors")}
    assert mapped(parse_html(html, keep_attrs=ex.KEEP), BASE, {"structured": {"types": ["Car"], "map": paths}}) == [
        {"name": "Low Pass estate", "url": "https://shelf.example/cars/low-pass", "image": "https://shelf.example/img/a.jpg",
         "seats": "5", "wear": "0.3", "doors": "4"}]


def test_json_ld_comes_before_microdata():
    html = ("<script type='application/ld+json'>{\"@type\":\"Car\",\"name\":\"from ld\"}</script>"
            "<div itemscope itemtype='https://schema.org/Car'><b itemprop='name'>from md</b></div>")
    recs = mapped(parse_html(html), BASE, {"structured": {"types": ["Car"], "map": {"n": "name"}}})
    assert [r["n"] for r in recs] == ["from ld", "from md"]


# -- Person -------------------------------------------------------------------------------------------------------

PERSON_DATA = ("Quillon Ferrow", "quillon@guide.example", "+99 555 0100", "Mirabel Thorne", "mirabel@guide.example", "Osric Vane",
               "Pell Ansgar", "+99 555 0111", "Tamsin Holt", "Ulla Brandt", "Wendeline Marsh", "wendeline@guide.example",
               "Yorick Dane", "+99 555 0122")


def test_the_person_fixture_data_never_appears_in_mapped_output():
    doc = doc_of("with_person.html")
    # every path an order could write to reach a person, on both formats, and the types that are Person
    paths = {"creator": "creator.name", "email": "creator.email", "founder": "publisher.founder.name",
             "contact": "publisher.contactPoint.telephone", "author": "author.name", "editor": "editor.name",
             "name": "name", "publisher": "publisher.name", "coverage": "temporalCoverage"}
    recs = mapped(doc, BASE, {"structured": {"types": ["Dataset", "Person"], "map": paths}})
    # the author list holds a Person first and an organisation second: the path reaches the organisation
    assert recs == [{"name": "Ridge trail counts", "publisher": "Ridge Club", "coverage": "2024", "author": "Ridge Club Volunteers"},
                    {"name": "Ridge trail maps", "publisher": "Ridge Club"}]
    seen = " ".join(walk_strings(recs))
    for secret in PERSON_DATA:
        assert secret not in seen
    # asked for Person alone: nothing, on either format
    assert mapped(doc, BASE, {"structured": {"types": ["Person"], "map": {"n": "name", "e": "email"}}}) == []


def test_a_list_of_mixed_types_takes_the_first_item_that_is_not_a_person():
    d = ld_doc({"@type": "Dataset", "name": "N", "author": [{"@type": "Person", "name": "Hidden Hana"},
                                                              {"@type": "Organization", "name": "Org Ltd"}],
                "people": [{"@type": ["Thing", "Person"], "name": "Hidden Ivo"}, "plain"]})
    [rec] = mapped(d, BASE, {"structured": {"types": ["Dataset"], "map": {"a": "author.name", "p": "people"}}})
    assert rec == {"a": "Org Ltd", "p": ["plain"]}


def test_an_object_that_is_a_person_among_other_types_is_not_read():
    d = ld_doc({"@type": ["Dataset", "Person"], "name": "Hidden Jorun"})
    assert mapped(d, BASE, {"structured": {"types": ["Dataset"], "map": {"n": "name"}}}) == []


def test_a_listed_type_inside_a_person_is_not_reached():
    d = ld_doc({"@type": "Person", "name": "Hidden Kai", "knows": {"@type": "Dataset", "name": "Inside"}})
    assert mapped(d, BASE, {"structured": {"types": ["Dataset"], "map": {"n": "name"}}}) == []
    html = ("<div itemscope itemtype='https://schema.org/Person'><span itemprop='name'>Hidden Lis</span>"
            "<div itemprop='knows' itemscope itemtype='https://schema.org/Car'><span itemprop='name'>Inside</span></div></div>")
    # a Car inside a Person item is also a top-level itemscope of the page: it is read as itself, the person is not
    recs = mapped(parse_html(html), BASE, {"structured": {"types": ["Car"], "map": {"n": "name"}}})
    assert all("Hidden" not in s for s in walk_strings(recs))


def test_an_event_inside_a_person_at_the_document_root_is_not_read_as_a_record_either():
    """``_walk`` is shared with today's event and job records: a Person at the root takes everything under it with it."""
    blob = {"@type": "Person", "name": "Hidden Mats", "performerIn": {"@type": "Event", "name": "Inside", "startDate": "2026-01-01"}}
    assert ex.records([blob], BASE) == []


# -- no structured data -------------------------------------------------------------------------------------------

def test_a_page_with_no_structured_data_gives_no_records():
    assert mapped(doc_of("plain.html"), BASE, DATASET) == []
    assert mapped(doc_of("plain.html"), BASE, CAR) == []


# -- the walk is bounded and linear -------------------------------------------------------------------------------

def test_a_deeply_nested_json_ld_block_is_not_read_and_does_not_crash():
    n = 150_000
    raw = '{"@type":"Dataset","name":"deep","x":' + "[" * n + "]" * n + "}"
    doc = parse_html("<script type='application/ld+json'>" + raw + "</script>")
    t0 = time.perf_counter()
    assert mapped(doc, BASE, DATASET) == []
    assert time.perf_counter() - t0 < 2


def test_a_huge_flat_json_ld_document_finishes_within_the_walk_bound():
    blob = [{"@type": "Dataset", "name": f"n{i}", "tags": ["a"] * 3} for i in range(2500)]  # under the parser's 200,000-character block
    doc = ld_doc(blob)
    t0 = time.perf_counter()
    recs = mapped(doc, BASE, {"structured": {"types": ["Dataset"], "map": {"n": "name", "t": "tags"}}})
    assert len(recs) == ex.MAX_RECORDS
    assert time.perf_counter() - t0 < 2


def test_json_ld_work_grows_in_step_with_the_page_not_faster():
    """A wrapper object nested a few levels at each of N siblings: doubling N must not more than about double the time."""
    def cost(n: int) -> float:
        blob = {"@graph": [{"@type": "Thing", "a": {"b": {"c": [{"@type": "Other", "k": i}]}}} for i in range(n)]}
        doc = ld_doc(blob)
        best = 1e9
        for _ in range(3):
            t0 = time.perf_counter()
            mapped(doc, BASE, DATASET)
            best = min(best, time.perf_counter() - t0)
        return best
    small, large = cost(2000), cost(4000)
    assert large < small * 3 + 0.01


def test_the_walk_stops_at_its_node_budget():
    seen = []
    blob = {"@graph": [{}] * 30_000 + [{"@type": "Dataset", "name": "late"}]}
    for obj in ex._walk(blob, ordered=True):
        seen.append(obj)
    assert len(seen) <= 20_000
    assert mapped(ld_doc(blob), BASE, DATASET) == []  # the one Dataset sits past the budget: not reached, no hang


def test_microdata_work_is_bounded_by_the_page_visit_budget():
    items = "".join("<div itemscope itemtype='https://schema.org/Car'>" + "<div>" * 3 + "<b itemprop='name'>car</b>" + "</div>" * 3 + "</div>"
                    for _ in range(3000))
    doc = parse_html("<body>" + items + "</body>")
    t0 = time.perf_counter()
    recs = mapped(doc, BASE, CAR)
    assert time.perf_counter() - t0 < 3
    assert recs == [{"name": "car"}]  # equal records are one record


def test_microdata_text_is_cut_and_a_chain_of_nested_items_is_followed_once():
    deep = "<div itemscope itemtype='https://schema.org/Car'>" + "".join(
        f"<div itemprop='p{i}' itemscope itemtype='https://schema.org/Thing'>" for i in range(150)) + "<i itemprop='name'>x</i>" + "</div>" * 151
    recs = mapped(parse_html("<body>" + deep + "</body>"), BASE,
                  {"structured": {"types": ["Car"], "map": {"n": "p0.p1.p2.p3.p4.p5.p6.p7"}}})
    assert recs == []  # a path past 8 segments is not accepted; nothing is read from it
    long_text = "<div itemscope itemtype='https://schema.org/Car'><p itemprop='name'>" + "word " * 5000 + "</p></div>"
    [rec] = mapped(parse_html(long_text), BASE, {"structured": {"types": ["Car"], "map": {"n": "name"}}})
    assert len(rec["n"]) == MAPPED_CAPS["value"]


# -- the sandbox entry point --------------------------------------------------------------------------------------

def test_extract_without_a_how_block_has_exactly_the_keys_it_always_had():
    body = (SAMPLES / "dataset_jsonld.html").read_bytes()
    assert "mapped" not in extract(body, BASE, "text/html")
    assert "mapped" not in extract(body, BASE, "text/html", None)


def test_extract_with_a_how_block_adds_mapped_and_keeps_every_other_key():
    body = (SAMPLES / "dataset_jsonld.html").read_bytes()
    plain, with_how = extract(body, BASE, "text/html"), extract(body, BASE, "text/html", DATASET)
    assert with_how.pop("mapped")[0]["name"] == "Coastal sensor readings 2025"
    assert with_how.pop("mapped_notes") == []
    assert with_how == plain
    assert extract(b'{"a": 1}', BASE, "application/json", DATASET)["mapped"] == []


# -- what real pages do: pointers, line breaks, addresses, image objects, fillers ----------------------------------------------
THING = {"structured": {"types": ["Dataset"], "map": {"name": "name", "url": "url", "by": "publisher.name", "photo": "image", "notes": "description"}}}


def thing(**more) -> dict:
    return {"@type": "Dataset", "name": "Tide tables", "url": "/tides", **more}


def test_a_pointer_to_a_node_told_elsewhere_on_the_page_is_followed():
    office = {"@type": "Organization", "@id": "https://shelf.example/#office", "name": "Harbour Office"}
    want = {"name": "Tide tables", "url": "https://shelf.example/tides", "by": "Harbour Office"}
    to = {"@id": office["@id"]}
    assert mapped(ld_doc({"@graph": [thing(publisher=to), office]}), BASE, THING) == [want]
    assert mapped(ld_doc({"@graph": [office, thing(publisher=[to])]}), BASE, THING) == [want]
    two = parse_html("".join(f"<script type='application/ld+json'>{json.dumps(b)}</script>" for b in (thing(publisher=to), office)))
    assert mapped(two, BASE, THING) == [want]                                    # the node in another block of the page
    image = {"@type": "ImageObject", "@id": "#photo", "contentUrl": "/tides.jpg"}
    assert mapped(ld_doc([thing(image={"@id": "#photo"}), image]), BASE, THING)[0]["photo"] == "https://shelf.example/tides.jpg"


def test_a_pointer_that_leads_nowhere_to_itself_or_to_a_person_gives_no_value():
    bare = {"name": "Tide tables", "url": "https://shelf.example/tides"}
    to = {"@id": "#ann"}
    for others in ([], [{"@id": "#ann"}], [{"@id": "#ann", "publisher": to}], [{"@type": "Person", "@id": "#ann", "name": "Ann Example"}],
                   [{"@id": "#ann", "name": "Ann Example"}, {"@type": "Person", "@id": "#ann"}],
                   [{"@type": "Book", "author": {"@type": "Person", "@id": "#ann"}}, {"@id": "#ann", "name": "Ann Example"}]):
        assert mapped(ld_doc({"@graph": [thing(publisher=to), *others]}), BASE, THING) == [bare], others


def test_a_person_is_one_under_an_id_told_short_or_in_full():
    bare = {"name": "Tide tables", "url": "https://shelf.example/tides"}
    for short, full in (("#ann", f"{BASE}#ann"), ("/people#ann", "https://shelf.example/people#ann")):
        for person, named, to in ((full, short, short), (short, full, full), (short, full, short), (full, short, full)):
            others = [{"@type": "Person", "@id": person}, {"@id": named, "name": "Ann Example"}]
            assert mapped(ld_doc({"@graph": [thing(publisher={"@id": to}), *others]}), BASE, THING) == [bare], others
    office = {"@type": "Organization", "@id": f"{BASE}#office", "name": "Harbour Office"}   # the same, for one that is no Person
    assert mapped(ld_doc([thing(publisher={"@id": "#office"}), office]), BASE, THING) == [{**bare, "by": "Harbour Office"}]


def test_a_person_told_only_inside_another_person_is_still_one():
    bare = {"name": "Tide tables", "url": "https://shelf.example/tides"}
    ann = {"@type": "Person", "@id": "#ann"}
    for bob in ({"@type": "Person", "knows": ann}, {"@type": "Person", "knows": [{"@type": "Person", "colleague": ann}]},
                {"@type": "Person", "worksFor": {"@type": "Organization", "member": ann}}):
        others = [{"@id": "#ann", "name": "Ann Example"}, bob]
        assert mapped(ld_doc({"@graph": [thing(publisher={"@id": "#ann"}), *others]}), BASE, THING) == [bare], others
    # what a Person's own data tells about something that is no Person is not taken from there, and takes nothing away
    office = {"@type": "Organization", "@id": "#office", "name": "Harbour Office"}
    bob = {"@type": "Person", "worksFor": {"@type": "Organization", "@id": "#office", "name": "Bob's own words"}}
    got = mapped(ld_doc([thing(publisher={"@id": "#office"}), bob, office]), BASE, THING)
    assert got == [{**bare, "by": "Harbour Office"}]


def test_many_pointers_cost_no_more_than_the_page():
    n = 2000
    blob = {"@graph": [{"@id": f"#{i}", "publisher": {"@id": f"#{(i + 1) % n}"}, "name": f"n{i}"} for i in range(n)]
            + [thing(name=f"t{i}", publisher={"@id": f"#{i}"}) for i in range(60)]}
    began = time.perf_counter()
    recs = mapped(ld_doc(blob), BASE, THING)
    assert len(recs) == 50 and recs[7]["by"] == "n7" and time.perf_counter() - began < 5


def test_a_json_ld_block_with_a_line_break_inside_a_text_is_read():
    raw = json.dumps(thing(description="Read twice a day.%By hand.")).replace("%", "\r\n\t")
    assert mapped(parse_html(f"<script type='application/ld+json'>{raw}</script>"), BASE, THING)[0]["notes"] == "Read twice a day. By hand."


@pytest.mark.parametrize("said", ["https://shelf.example/tides", {"@type": "WebPage", "@id": "https://shelf.example/tides"},
                                  {"@type": "WebPage", "url": "/tides"}])
def test_an_object_without_a_url_has_the_page_it_says_it_is_the_main_thing_of(said):
    obj = {"@type": "Dataset", "name": "Tide tables", "mainEntityOfPage": said}
    assert mapped(ld_doc(obj), BASE, THING) == [{"name": "Tide tables", "url": "https://shelf.example/tides"}]
    assert mapped(ld_doc({**obj, "url": "/own"}), BASE, THING)[0]["url"] == "https://shelf.example/own"


def test_two_objects_that_name_one_page_as_theirs_get_no_url_from_it():
    objs = [{"@type": "Dataset", "name": n, "mainEntityOfPage": "https://shelf.example/listing"} for n in ("Tides", "Winds")]
    assert mapped(ld_doc(objs), BASE, THING) == [{"name": "Tides"}, {"name": "Winds"}]
    assert mapped(ld_doc({**objs[0], "mainEntityOfPage": True}), BASE, THING) == [{"name": "Tides"}]


@pytest.mark.parametrize("kind, title", [("Article", "headline"), ("JobPosting", "title"), ("Dataset", "name")])
def test_two_different_records_never_share_a_page_whatever_names_them(kind, title):
    how = {"structured": {"types": [kind], "map": {"title": title, "by": "publisher.name", "url": "url"}}}
    page = "https://shelf.example/listing"
    objs = [{"@type": kind, title: t, "mainEntityOfPage": page} for t in ("Tides", "Winds")]
    assert mapped(ld_doc(objs), BASE, how) == [{"title": "Tides"}, {"title": "Winds"}]
    same = [{"@type": kind, title: "Open day", "publisher": {"name": n}, "mainEntityOfPage": page} for n in ("Quay", "Mill")]
    assert mapped(ld_doc(same), BASE, how) == [{"title": "Open day", "by": "Quay"}, {"title": "Open day", "by": "Mill"}]
    assert mapped(ld_doc(objs[0]), BASE, how) == [{"title": "Tides", "url": page}]   # alone, it has the page it names


def test_one_thing_told_twice_still_has_the_page_it_names():
    once = {"@type": "Dataset", "name": "Tides", "mainEntityOfPage": "https://shelf.example/tides"}
    for again in (once, {**once, "description": "Hourly"}):
        got = mapped(ld_doc([once, again]), BASE, THING)
        assert got and all(r["url"] == "https://shelf.example/tides" for r in got), got


def test_an_object_without_a_url_that_the_page_is_headed_with_has_the_pages_address():
    item = '<main itemscope itemtype="https://schema.org/Dataset"><h1 itemprop="name">Tide &amp; wind <em>tables</em></h1></main>'
    assert mapped(parse_html(item), BASE, THING) == [{"name": "Tide & wind tables", "url": BASE}]
    ld = "<script type='application/ld+json'>" + json.dumps({"@type": "Dataset", "name": "Tide &amp; wind tables"}) + "</script>"
    assert mapped(parse_html(ld + "<h1> Tide &amp; Wind Tables</h1>"), BASE, THING)[0]["url"] == BASE
    for page in ("<h1>All tables</h1>", "", "<h1>Tide &amp; wind tables</h1><h1>More</h1>", "<h1 hidden>Tide &amp; wind tables</h1>"):
        assert "url" not in mapped(parse_html(ld + page, keep_attrs=ex.KEEP), BASE, THING)[0], page      # a list with one thing on it is not that thing's page


def test_a_url_that_is_no_link_is_not_replaced_by_the_pages_address():
    ld = json.dumps(thing(url="javascript:go()", mainEntityOfPage=BASE))
    page = parse_html(f"<script type='application/ld+json'>{ld}</script><h1>Tide tables</h1>")
    assert mapped(page, BASE, THING) == [{"name": "Tide tables"}]


def test_a_url_field_read_from_another_path_is_not_filled_with_the_pages_address():
    how = {"structured": {"types": ["Dataset"], "map": {"name": "name", "file": "distribution.url"}}}
    ld = json.dumps({"@type": "Dataset", "name": "Tides", "mainEntityOfPage": BASE})
    page = parse_html(f"<script type='application/ld+json'>{ld}</script><h1>Tides</h1>")
    assert mapped(page, BASE, how) == [{"name": "Tides"}]


def test_an_image_given_as_an_object_is_its_address_and_never_its_name():
    def photo(v):
        return mapped(ld_doc(thing(image=v)), BASE, THING)[0].get("photo")
    assert photo({"@type": "ImageObject", "url": "/a.jpg", "name": "The quay"}) == "https://shelf.example/a.jpg"
    assert photo({"@type": "ImageObject", "contentUrl": "/a.jpg", "url": "/about-a"}) == "https://shelf.example/a.jpg"
    assert photo({"@type": "ImageObject", "name": "The quay"}) is None
    assert photo([{"@type": "ImageObject", "url": "/a.jpg"}, "/b.jpg"]) == ["https://shelf.example/a.jpg", "https://shelf.example/b.jpg"]
    assert photo({"@type": "Person", "url": "/ann"}) is None


@pytest.mark.parametrize("filler", ["-", "–", "—", "--", "N/A", "n/a", "null", "undefined", " - "])
def test_a_filler_a_template_writes_for_nothing_is_no_value(filler):
    assert "notes" not in mapped(ld_doc(thing(description=filler)), BASE, THING)[0]
    page = f'<div itemscope itemtype="https://schema.org/Dataset"><b itemprop="name">Tides</b><p itemprop="description">{filler}</p></div>'
    assert mapped(parse_html(page), BASE, THING) == [{"name": "Tides"}]


@pytest.mark.parametrize("text", ["None", "Na", "0", "!!!", "-5", "N/A in winter", "?"])
def test_a_short_text_that_may_say_something_is_kept(text):
    assert mapped(ld_doc(thing(description=text)), BASE, THING)[0]["notes"] == text


def test_one_id_told_thousands_of_times_costs_in_step_with_the_page():
    def seconds(n: int) -> float:
        blob = [{"@id": "#a", f"k{i}": i} for i in range(n)] + [{"@id": "#a", "name": "Harbour Office"}, thing(publisher={"@id": "#a"})]
        doc = ld_doc(blob)
        began = time.perf_counter()
        assert mapped(doc, BASE, THING)[0]["by"] == "Harbour Office"
        return time.perf_counter() - began
    small, large = min(seconds(700) for _ in range(3)), min(seconds(5600) for _ in range(3))
    assert large < max(small, 0.002) * 30   # eight times the nodes; copying the node each time made it about 64 times the work


# -- a part told inside its whole, a price told as a specification, a block in a wrapper ----------------------------------------------
def _how(kind: str, *money: str, **paths: str) -> dict:
    return {"structured": {"types": [kind], "map": paths, **({"money": list(money)} if money else {})}}


def test_a_part_told_inside_its_whole_has_the_whole_when_it_does_not_name_it():
    lesson = _how("Lesson", name="name", within="partOfCourse.name", any="isPartOf.name")
    course = {"@type": "NightCourse", "name": "Knots", "lesson": [{"@type": "Lesson", "name": "Bowline"}],
              "lessons": {"@type": "Lesson", "name": "Splice", "partOfCourse": {"@type": "Course", "name": "Ropes"}},
              "hasPart": [{"@type": "Lesson", "name": "Hitch"}]}
    assert mapped(ld_doc(course), BASE, lesson) == [
        {"name": "Bowline", "within": "Knots", "any": "Knots"},
        {"name": "Splice", "within": "Ropes", "any": "Knots"},   # its own word comes first
        {"name": "Hitch", "within": "Knots", "any": "Knots"}]


def test_a_part_of_a_part_has_the_whole_of_the_kind_the_path_names():
    nested = {"@type": "BookSeries", "name": "Tides", "containsVolume": {"@type": "Volume", "name": "Two", "chapter": {"@type": "Chapter", "name": "Ebb"}}}
    how = _how("Chapter", name="name", volume="partOfVolume.name", series="partOfSeries.name", nearest="isPartOf.name", other="partOfIssue.name")
    assert mapped(ld_doc(nested), BASE, how) == [{"name": "Ebb", "volume": "Two", "series": "Tides", "nearest": "Two"}]


@pytest.mark.parametrize("blob", [
    {"@type": "Course", "name": "Knots", "isSimilarTo": {"@type": "Lesson", "name": "Bowline"}},          # beside it, not a part of it
    {"@type": "Course", "name": "Knots", "about": [{"@type": "Lesson", "name": "Bowline"}]},
    [{"@type": "Course", "name": "Knots"}, {"@type": "Lesson", "name": "Bowline"}],                        # on one page, not inside
    {"@type": "Person", "name": "Jane Roe", "lesson": {"@type": "Lesson", "name": "Bowline"}},
    {"@type": ["Course", "Person"], "name": "Jane Roe", "hasPart": {"@type": "Lesson", "name": "Bowline"}},
])
def test_a_thing_that_is_not_told_as_a_part_has_no_whole(blob):
    got = mapped(ld_doc(blob), BASE, _how("Lesson", name="name", within="partOfCourse.name", any="isPartOf.name"))
    assert got in ([], [{"name": "Bowline"}])
    assert "Jane Roe" not in list(walk_strings(got))


def test_many_parts_deep_in_wholes_cost_no_more_than_the_page():
    deep = {"@type": "Lesson", "name": "last"}
    for i in range(12):
        deep = {"@type": "Unit", "name": f"u{i}", "hasPart": [*({"@type": "Lesson", "name": f"{i}-{k}"} for k in range(100)), deep]}
    deep["x" * 100_000 + "1"] = {"@type": "Lesson", "name": "under a long name"}
    t0 = time.perf_counter()
    got = mapped(ld_doc(deep), BASE, _how("Lesson", name="name", within="partOfCourse.name"))
    assert len(got) == ex.MAX_RECORDS and time.perf_counter() - t0 < 2.0


def test_a_price_told_only_as_a_price_specification_is_the_offers_price():
    offer = {"@type": "Offer", "priceSpecification": {"@type": "UnitPriceSpecification", "price": 840, "priceCurrency": "GBP", "unitText": "MONTH"}}
    how = _how("Room", "rent", name="name", rent="offers.price", currency="offers.priceCurrency")
    want = [{"name": "Attic", "rent": "840 GBP", "currency": "GBP"}]
    for offers in (offer, [offer], {**offer, "priceSpecification": [offer["priceSpecification"]]}):
        assert mapped(ld_doc({"@type": "Room", "name": "Attic", "offers": offers}), BASE, how) == want
    graph = {"@graph": [{"@type": "Room", "name": "Attic", "offers": {"@id": "#o"}}, {"@id": "#o", **offer, "priceSpecification": {"@id": "#p"}},
                        {"@id": "#p", **offer["priceSpecification"]}]}
    assert mapped(ld_doc(graph), BASE, how) == want
    assert mapped(ld_doc({**offer, "name": "Let"}), BASE, _how("Offer", "rent", name="name", rent="price")) == [{"name": "Let", "rent": "840 GBP"}]
    outside = {**offer, "priceCurrency": "GBP", "priceSpecification": {"price": 840}}   # the currency on the offer
    assert mapped(ld_doc({"@type": "Room", "name": "Attic", "offers": outside}), BASE, how) == want


@pytest.mark.parametrize("offer", [
    {"price": "900", "priceCurrency": "GBP", "priceSpecification": {"price": 840, "priceCurrency": "GBP"}},   # the offer's own price
])
def test_an_offers_own_price_comes_before_its_specification(offer):
    how = _how("Room", "rent", name="name", rent="offers.price")
    assert mapped(ld_doc({"@type": "Room", "name": "Attic", "offers": offer}), BASE, how) == [{"name": "Attic", "rent": "900 GBP"}]


@pytest.mark.parametrize("spec", [
    [{"price": 840, "priceCurrency": "GBP"}, {"price": 700, "priceCurrency": "GBP"}],                          # two prices: none is picked
    {"price": 840, "priceCurrency": "GBP", "priceType": "https://schema.org/StrikethroughPrice"},              # a price it no longer has
    {"minPrice": 700, "maxPrice": 840, "priceCurrency": "GBP"},
    "840 a month",
])
def test_a_price_specification_that_leaves_a_choice_gives_no_price(spec):
    how = _how("Room", "rent", name="name", rent="offers.price")
    assert mapped(ld_doc({"@type": "Room", "name": "Attic", "offers": {"priceSpecification": spec}}), BASE, how) == [{"name": "Attic"}]


@pytest.mark.parametrize(("before", "after"), [
    ("//<![CDATA[\n", "\n//]]>"), ("/* <![CDATA[ */", "/* ]]> */"), ("<![CDATA[", "]]>"), ("<!--\n", "\n-->"), ("\n <!-- ", " //-->\n"),
])
def test_a_json_ld_block_in_the_wrapper_old_templates_put_around_scripts_is_read(before, after):
    raw = before + json.dumps({"@type": "Room", "name": "Attic <!-- 2 --> ]]>"}) + after
    doc = parse_html("<script type='application/ld+json'>" + raw + "</script>")
    assert mapped(doc, BASE, _how("Room", name="name")) == [{"name": "Attic <!-- 2 --> ]]>"}]


@pytest.mark.parametrize("raw", ['//<![CDATA[\n{"@type": "Room", "name": "A"', 'var x = {"@type": "Room", "name": "A"};',
                                 "//<![CDATA[\n//]]>", "<!--" * 5000, "<!--" + " " * 50_000, "//" + " " * 50_000])
def test_a_block_that_is_no_json_inside_its_wrapper_still_gives_nothing(raw):
    doc, t0 = parse_html("<script type='application/ld+json'>" + raw + "</script>"), time.perf_counter()
    assert mapped(doc, BASE, _how("Room", name="name")) == [] and time.perf_counter() - t0 < 0.5


def test_an_offer_with_no_price_in_any_form_gives_the_record_without_one():
    how = _how("Room", "rent", name="name", rent="offers.price", currency="offers.priceCurrency")
    for offers in ({"@type": "Offer"}, {"priceCurrency": "GBP"}, [{"@type": "Offer"}, "ask us"], {"priceSpecification": None}, "ask us", []):
        [rec] = mapped(ld_doc({"@type": "Room", "name": "Attic", "offers": offers}), BASE, how)
        assert rec["name"] == "Attic" and "rent" not in rec, offers


def test_no_shape_of_offers_parts_and_pointers_stops_the_reader():
    rng = random.Random(1224)
    names = ["offers", "price", "priceCurrency", "priceSpecification", "priceType", "hasPart", "isPartOf", "partOfSeries", "lesson", "name", "@id", "@type"]
    plain = [None, True, 0, 840, 1.5, "", "840", "GBP", "#a", "#b", "Lesson", "BookSeries", "Person", ["Lesson", "Offer"], [], {}]

    def shape(depth: int):
        kind = rng.random()
        if depth == 0 or kind < 0.35:
            return rng.choice(plain)
        if kind < 0.5:
            return [shape(depth - 1) for _ in range(rng.randint(0, 3))]
        return {n: shape(depth - 1) for n in rng.sample(names, rng.randint(1, 6))}
    how = _how("Lesson", "price", "own", name="name", price="offers.price", currency="offers.priceCurrency", own="price",
               series="partOfSeries.name", whole="isPartOf")
    read = 0
    for _ in range(3000):
        lesson = {"@type": "Lesson", "name": "Bowline", **{n: shape(3) for n in rng.sample(names[:9], 4)}}
        read += len(mapped(ld_doc({"@graph": [{"@type": "BookSeries", "name": "Tides", "hasPart": [lesson, shape(3)]}, shape(4)]}), BASE, how))
    assert read >= 3000
