# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A link whose path names an image is refused before any request: the explorer asks for pages (text/html,
application/json), so the request would come back as ``content_type_mismatch`` and count as a lost one."""
from __future__ import annotations

import pytest

from ninshubur.explorer.frontier import Frontier, Limits
from ninshubur.explorer.store import connect
from ninshubur.logs import read_jsonl
from tests.conftest import NOW


def make(home, policy, **limits):
    return Frontier(connect(home), policy, home, now=lambda: NOW, limits=Limits(**limits) if limits else None)


@pytest.mark.parametrize("path", ["/assets/menu_1.jpg", "/a/b/photo.JPEG", "/x/logo.png?v=3", "/i/pic.webp", "/i/a.gif",
                                  "/i/a.svg", "/i/map%20(1).jpg"])
def test_image_link_is_refused_before_a_request(home, policy, path):
    f = make(home, policy)
    got = f.offer(f"https://shop.example.org{path}", depth=1, found_from="https://shop.example.org/", via="link")
    assert not got.queued and got.code == "not_a_page"


@pytest.mark.parametrize("path", ["/events", "/events.html", "/img/", "/jpg", "/photo.jpg.html", "/data.json", "/a.jpgx"])
def test_page_links_are_still_queued(home, policy, path):
    f = make(home, policy)
    assert f.offer(f"https://shop.example.org{path}", depth=1).queued


def test_image_is_asked_when_the_config_accepts_images(home, policy):
    f = make(home, policy, content_types=("text/html", "image/jpeg"))
    assert f.offer("https://shop.example.org/a.jpg", depth=1).queued


def test_a_refused_image_link_is_logged_with_its_type(home, policy):
    f = make(home, policy)
    f.offer("https://shop.example.org/a.jpg", depth=1, found_from="https://shop.example.org/", via="link")
    (line,) = [r for r in read_jsonl(f.log.path) if r.get("code") == "not_a_page"]
    assert line["event"] == "frontier_refused" and line["detail"] == "image/jpeg" and line["url"].endswith("/a.jpg")
