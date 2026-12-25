# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The baseline extractor and its scorer: generic rules on synthetic pages, honest empties, and the same output every run."""
from __future__ import annotations

import hashlib
import json

from ninshubur.gold import audit as A
from ninshubur.gold import build as B
from ninshubur.gold import evalx
from ninshubur.gold import extract as X
from ninshubur.gold.fields import FIELDS
from ninshubur.stats import wilson

F = {f.name: f for f in (
    A.Field("title_code", "Code", "In the \"Reference code\" line.", "text"),
    A.Field("published", "Publication date", "", "date"),
    A.Field("employment_type", "Employment type", "", "choice", ("Full time", "Part time", "Contract")),
    A.Field("location", "Location", "", "list"),
    A.Field("cpv", "Main classification (CPV) code", "Section 2: \"Main classification (cpv)\".", "number"),
    A.Field("doi", "DOI", "\"Related DOI:\" under the abstract.", "text"),
    A.Field("subject", "Subject", "", "text"),
)}


def run(html: str, *names: str) -> dict[str, X.Hit]:
    return X.extract(html, tuple(F[n] for n in names))


def test_json_ld_key_matches_by_name_and_joins_a_dict():
    html = ('<script type="application/ld+json">{"@type":"JobPosting","employmentType":"FULL_TIME","datePosted":"2026-07-22",'
            '"jobLocation":{"@type":"Place","address":{"@type":"PostalAddress","addressLocality":"Lyon","addressCountry":"France"}}}'
            '</script>')
    h = run(html, "employment_type", "published", "location")
    assert h["employment_type"] == X.Hit("Full time", "json-ld")
    assert h["published"] == X.Hit("2026-07-22", "json-ld")          # no key named like the field: a key with "date" in it
    assert h["location"] == X.Hit("Lyon, France", "json-ld")         # "jobLocation" ends with "location"


def test_meta_tags_lose_their_prefix_and_dates_are_written_iso():
    html = '<head><meta name="citation_doi" content="10.1000/xyz"><meta name="citation_date" content="2020/08/11"></head>'
    h = run(html, "doi", "published")
    assert h["doi"] == X.Hit("10.1000/xyz", "meta") and h["published"] == X.Hit("2020-08-11", "meta")


def test_label_with_a_colon_and_label_alone_on_a_line():
    html = ("<table><tr><td>Employment type:</td><td>Part-time</td></tr><tr><td>Location</td><td>Berlin | Remote</td></tr></table>"
            "<p>Related DOI: <a href='x'>10.5555/abc</a> (see below)</p>")
    h = run(html, "employment_type", "location", "doi")
    assert h["employment_type"].value == "Part time" and h["employment_type"].via == "label"
    assert h["location"].value == "Berlin | Remote"
    assert h["doi"].value.startswith("10.5555/abc")


def test_inline_tags_do_not_split_a_label_and_hint_names_are_labels():
    html = "<div><b>Main classification (<i>cpv</i>)</b>: 45000000-7 Construction work</div>"
    assert run(html, "cpv")["cpv"] == X.Hit("45000000", "label")           # label from the hint's quoted name, number cut to digits


def test_a_label_that_only_starts_a_longer_label_is_not_a_match():
    html = "<div>Location Type: Remote</div><div>Locations</div><div>Paris</div>"
    assert run(html, "location")["location"].value == ""


def test_nothing_found_is_an_empty_answer_and_hostile_input_is_survived():
    assert run("<html><body>nothing here</body></html>", "doi", "published", "location")["doi"] == X.NOTHING
    run("<<<>>><div" * 5000 + "\x00" * 10, "doi")
    run(b"\xff\xfe<script>alert(1)</script>", "doi")
    html = '<script type="application/ld+json">{"employmentType":</script><meta name="" content="x"><meta name="a">'
    assert run(html, "employment_type")["employment_type"] == X.NOTHING


def test_script_text_is_never_read_as_page_text():
    html = "<script>var s = 'DOI: 10.1/inscript';</script><div>DOI: 10.1/real</div>"
    assert run(html, "doi")["doi"].value == "10.1/real"


def test_find_date_forms():
    assert X.find_date("Submitted on 3 Dec 2024.") == "2024-12-03"
    assert X.find_date("December 3, 2024") == "2024-12-03"
    assert X.find_date("03/12/2024 23:59") == "2024-12-03"
    assert X.find_date("2024-12-03T10:00:00Z") == "2024-12-03"
    assert X.find_date("no date 99/99/9999") == ""


# ------------------------------------------------------------------------------------------------------------------ scorer

PAGE_OK = "<div>Reference code: AB-1</div>"


def folder(tmp_path, pairs, pages):
    """pairs: rows as the builder writes them; pages: sha -> html. Returns the pairs file."""
    (tmp_path / "pages").mkdir(parents=True, exist_ok=True)
    for sha, html in pages.items():
        (tmp_path / "pages" / f"{sha}.html").write_text(html, encoding="utf-8")
    f = tmp_path / "pairs.jsonl"
    B.write_pairs(f, pairs)
    return f


def pair(source, id_, html, api, **kw):
    sha = hashlib.sha256(html.encode()).hexdigest() if html is not None else None
    return {"v": 1, "source": source, "id": id_, "url": f"https://example.org/{id_}", "final_url": f"https://example.org/{id_}",
            "status": 200 if html is not None else None, "fetched_at": "2026-12-07T00:00:00Z", "sha256": sha,
            "bytes": 0, "error": kw.get("error"), "api": api}


def arxiv_pairs():
    pages = {}
    rows = []
    for i, (doi_on_page, api_doi) in enumerate([("10.1/a", "10.1/a"), ("10.1/b", "10.1/WRONG"), (None, "")]):
        html = f'<meta name="citation_doi" content="{doi_on_page}">' if doi_on_page else "<p>plain</p>"
        rows.append(pair("arxiv", f"id{i}", html, {"doi": api_doi, "primary_category": "cs.LG", "submitted": "", "versions": "1",
                                                     "journal_ref": ""}))
        pages[rows[-1]["sha256"]] = html
    rows.append(pair("arxiv", "idX", None, {"doi": "10.1/c"}, error="refused:robots_disallow"))
    rows.append(pair("arxiv", "idY", None, {"doi": "10.1/c"}, error="http_500"))
    return rows, pages


def test_scores_per_field_with_wilson_and_leaves_unloaded_pages_out_of_n(tmp_path):
    rows, pages = arxiv_pairs()
    r = evalx.evaluate(rows, folder(tmp_path, rows, pages).parent)
    doi = next(x for x in r["rows"] if x["source"] == "arxiv" and x["field"] == "doi")
    assert (doi["n"], doi["k"], doi["with_api"], doi["k_with_api"], doi["found"]) == (3, 2, 2, 1, 2)
    assert r["not_loaded"] == {"arxiv": {"http_500": 1, "refused:robots_disallow": 1}}
    assert r["loaded"] == {"arxiv": 3}
    txt = evalx.format_table(r)
    lo, hi = wilson(2, 3)
    assert f"{lo:.0%}–{hi:.0%}" in txt and "2 not loaded" in txt
    assert [d["id"] for d in r["disagreements"] if d["field"] == "doi"] == ["id1"]
    d = next(d for d in r["disagreements"] if d["field"] == "doi")
    assert d["page_answer"] == "10.1/b" and d["api"] == "10.1/WRONG" and d["via"] == "meta"


def test_comparison_is_the_blind_checks_normalise():
    # same function object, not a copy
    assert evalx.A.normalise is A.normalise
    assert evalx.A is A


def test_two_runs_print_byte_identical_output_and_files(home, tmp_path, capsys):
    rows, pages = arxiv_pairs()
    pf = folder(tmp_path, rows, pages)
    from ninshubur.__main__ import main
    outs, files = [], []
    for k in range(2):
        dis = home / "gold" / f"dis{k}-disagreements.jsonl"       # only inside the gold folder (pages.pinned_file)
        assert main(["eval-extract", "--pairs", str(pf), "--disagreements", str(dis)]) == 0
        outs.append(capsys.readouterr().out)
        files.append(dis.read_bytes())
    assert outs[0] == outs[1] and files[0] == files[1] and files[0]
    assert "arxiv" in outs[0]
    assert json.loads(files[0].splitlines()[0])["source"] == "arxiv"


def test_every_declared_source_is_scored_with_its_fields(tmp_path):
    for src, fields in FIELDS.items():
        html = "<p>x</p>"
        rows = [pair(src, "1", html, {f.name: "" for f in fields})]
        r = evalx.evaluate(rows, folder(tmp_path / src, rows, {rows[0]["sha256"]: html}).parent)
        assert [x["field"] for x in r["rows"]] == sorted(f.name for f in fields)
        assert all(x["k"] == x["n"] == 1 for x in r["rows"])           # nothing found agrees with an API that has nothing


def test_missing_snapshot_is_counted_not_loaded(tmp_path):
    rows = [pair("arxiv", "1", "<p>a</p>", {"doi": ""})]
    pf = folder(tmp_path, rows, {})
    r = evalx.evaluate(rows, pf.parent)
    assert r["not_loaded"] == {"arxiv": {"page file missing": 1}} and r["loaded"] == {}


def test_missing_pairs_file_is_an_error_with_the_fix(home, tmp_path, capsys):
    from ninshubur.__main__ import main
    (tmp_path / "pairs.jsonl").write_text("")
    assert main(["eval-extract", "--pairs", str(tmp_path / "pairs.jsonl")]) == 2
    assert "gold build" in capsys.readouterr().err


def test_extractor_makes_no_network_or_model_call():
    src = open(X.__file__, encoding="utf-8").read() + open(evalx.__file__, encoding="utf-8").read()
    for word in ("httpx", "requests", "urllib", "socket", "anthropic", "ollama", "subprocess"):
        assert f"import {word}" not in src and f"from {word}" not in src



def test_an_embed_does_not_hide_the_rest_of_the_page():
    from ninshubur.gold.extract import page_lines
    assert page_lines("<p>a</p><embed src=x><p>b</p><object><embed></embed>no</object><svg/><p>c</p>") == ["a", "b", "c"]
