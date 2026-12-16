# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The bench's hand-written web (tests/samples/bench): every file the manifest lists is there, every order parses, and each
order's planted records are counted. Everything is invented and sits on reserved example hosts."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from ninshubur import orders

BENCH = Path(__file__).parent / "samples" / "bench"
MANIFEST = json.loads((BENCH / "manifest.json").read_text())
ORDER_FILES = sorted((BENCH / "orders").glob("*.yaml"))
RESERVED = (".example", "example.org", "example.net")


def test_every_listed_host_is_a_reserved_name_and_every_listed_file_exists():
    for host, site in MANIFEST["hosts"].items():
        assert host.endswith(RESERVED), host
        for path, entry in site["paths"].items():
            assert path.startswith("/")
            if "file" in entry:
                assert (BENCH / host / entry["file"]).is_file(), (host, path)
        for pat in site.get("patterns", []):
            assert (BENCH / host / pat["file"]).is_file(), (host, pat)
        if "file" in site["default"]:
            assert (BENCH / host / site["default"]["file"]).is_file(), host
    folders = {p.name for p in BENCH.iterdir() if p.is_dir() and p.name not in ("orders", "recipes")}
    assert folders == set(MANIFEST["hosts"]), "a folder with no manifest entry, or an entry with no folder"


def test_every_order_parses_and_names_only_listed_hosts():
    assert len(ORDER_FILES) >= 8
    for p in ORDER_FILES:
        o = orders.parse(p.read_text(), file_id=p.stem)
        assert o.where["sites"], p.name
        assert set(o.where["sites"]) <= set(MANIFEST["hosts"]), p.name


def test_the_planted_count_per_order(capsys):
    """Prints the planted count per order (the check of the brief's step 2); each planted record is on a listed page of a listed host
    and gives a value for every required field of its order."""
    parsed = {p.stem: orders.parse(p.read_text(), file_id=p.stem) for p in ORDER_FILES}
    per = Counter(r["order"] for r in MANIFEST["planted"])
    for oid, n in sorted(per.items()):
        print(f"{oid}: {n} planted")
    out = capsys.readouterr().out
    assert set(per) == set(parsed), "an order with no planted record, or a planted record of no order"
    assert all(f"{oid}: {n} planted" in out for oid, n in per.items())
    for r in MANIFEST["planted"]:
        o = parsed[r["order"]]
        assert r["site"] in o.where["sites"]
        assert all(f in r["fields"] for f in o.required), r
        assert set(r["fields"]) <= set(o.fields), r
        assert r["key"] in r["fields"]
        assert r["page"].startswith(f"https://{r['site']}/")
    assert sum(per.values()) == len(MANIFEST["planted"])


def test_topics_beyond_events_and_jobs_and_the_traps_are_there():
    per = {r["order"] for r in MANIFEST["planted"]}
    assert len(per - {"gatherings", "openings"}) >= 6
    assert {r["via"] for r in MANIFEST["planted"]} == {"json-ld", "microdata", "plain-html"}
    assert sum(1 for r in MANIFEST["planted"] if r["needs_recipe"]) >= 4
    assert len({r["site"] for r in MANIFEST["planted"] if r["needs_recipe"]}) == 2, "two sites with records in plain HTML only"
    assert len(MANIFEST["decoys"]) >= 3 and MANIFEST["persons"]
    paths = [e for s in MANIFEST["hosts"].values() for e in s["paths"].values()]
    assert any(e.get("status") == 301 for e in paths), "an off-host redirect"
    assert any(e.get("pad_to", 0) > 1_000_000 for e in paths), "a page over the body cap"
    assert any(s["default"].get("status") == 200 for s in MANIFEST["hosts"].values()), "a soft 404"
    assert any(s.get("patterns") for s in MANIFEST["hosts"].values()), "a calendar without end"
    assert any("/robots.txt" in s["paths"] for s in MANIFEST["hosts"].values()), "a robots.txt disallow"


@pytest.mark.parametrize("name", [p.name for p in ORDER_FILES])
def test_no_order_turns_a_person_field_on(name):
    o = orders.parse((BENCH / "orders" / name).read_text(), file_id=name.removesuffix(".yaml"))
    assert o.how["person_fields"] == "off"


def test_each_bench_recipe_reads_for_a_bench_order_on_one_of_its_sites_and_the_recipe_traps_are_there():
    from ninshubur import recipes
    from ninshubur.explorer import psl
    parsed = {p.stem: orders.parse(p.read_text(), file_id=p.stem) for p in ORDER_FILES}
    files = sorted((BENCH / "recipes").glob("*.yaml"))
    assert len(files) == 2
    for f in files:
        r = recipes.parse(f.read_text())
        assert r.id == f.stem and r.order in parsed
        assert r.site in {psl.registrable(h) for h in parsed[r.order].where["sites"]}
    quenby = (BENCH / "journal.quenby.example" / "index.html").read_text()
    assert "display:none" in quenby.replace(" ", ""), "a hidden article on a recipe page"
    assert "archive.harlow.example" in MANIFEST["hosts"], "a page of a recipe site with another layout"
