# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A link whose path ends in a file the explorer can't read (a table, a PDF, an archive) is refused before any request, as an image
is (test_explorer_image_links.py): four such files took four pages of one order in six days."""
from __future__ import annotations

import pytest

from ninshubur.explorer.frontier import Frontier, Limits
from ninshubur.explorer.store import connect
from ninshubur.logs import read_jsonl
from tests.conftest import NOW


def make(home, policy, **limits):
    return Frontier(connect(home), policy, home, now=lambda: NOW, limits=Limits(**limits) if limits else None)


@pytest.mark.parametrize("path", ["/files/flow.csv", "/files/FLOW.CSV", "/flow.csv?v=3", "/a/tables.xlsx", "/a/old.xls", "/a/report.pdf",
                                  "/a/all.zip", "/a/form.docx", "/a/2026%20report.pdf", "/a/dump.csv.gz"])
def test_a_link_to_a_file_is_refused_before_a_request(home, policy, path):
    got = make(home, policy).offer(f"https://data.example{path}", depth=1, found_from="https://data.example/")
    assert not got.queued and got.code == "not_a_page"


@pytest.mark.parametrize("path", ["/report.csv-guide", "/files?format=csv", "/files?name=flow.csv", "/csv", "/csv/", "/flow.csv/", "/flow.csv.html",
                                  "/pdf", "/how-to-open.pdfs", "/data.json", "/v1.2", "/page.php", "/zip.aspx"])
def test_a_page_with_a_file_s_name_in_its_address_is_still_queued(home, policy, path):
    assert make(home, policy).offer(f"https://data.example{path}", depth=1).queued


@pytest.mark.parametrize("types", [("text/html", "text/csv"), ("text/html", "text/*")])
def test_a_file_is_asked_for_when_the_config_accepts_its_type(home, policy, types):
    assert make(home, policy, content_types=types).offer("https://data.example/flow.csv", depth=1).queued


def test_a_refused_file_is_logged_with_its_type_and_leaves_its_place_to_a_page(home, policy):
    f = make(home, policy)
    page = "https://data.example/"
    files = [f"https://data.example/files/{n}.csv" for n in range(5)]
    assert f.choose_links([*files, "https://data.example/rivers"], "data.example", depth=1, n=1, found_from=page) == ["https://data.example/rivers"]
    f.offer(files[0], depth=1, found_from=page)
    (line,) = [r for r in read_jsonl(f.log.path) if r.get("code") == "not_a_page"]
    assert line["event"] == "frontier_refused" and line["detail"] == "text/csv"
