"""The near-duplicate stop looks only at pages that yielded nothing.

The rule's purpose is to stop a site that spends pages on near-identical pages yielding nothing (a generated maze, a
tarpit). A site whose every page yields records is bounded by other limits (``pages_per_shape``, ``max_hops``,
``pages_per_site_day``) and must not be stopped for repeating itself. All pages here are invented and use the reserved
``.example`` domain; fingerprints are written by hand, so nothing is downloaded.
"""
from __future__ import annotations

import json

from ninshubur.explorer.frontier import RECENT_WINDOW, Frontier, Limits
from ninshubur.explorer.store import connect
from tests.conftest import NOW

WORDS = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel", "india", "juliet", "kilo", "lima",
         "mike", "november", "oscar", "papa", "quebec", "romeo", "sierra", "tango", "uniform", "victor", "whiskey"]
BODY = b"<html><p>an invented page</p></html>"

# Five fingerprints far apart from each other (at least 16 bits), so only a page's own pair is near it.
FAR = [0x0000_0000_0000_0000, 0x0000_0000_FFFF_FFFF, 0xFFFF_FFFF_0000_0000, 0x00FF_00FF_00FF_00FF, 0xFF00_FF00_FF00_FF00]
BASE = 0x1234_5678_9ABC_DEF0


def make(home, policy, **limits):
    return Frontier(connect(home), policy, home, now=lambda: NOW, limits=Limits(**limits) if limits else None)


def feed(f: Frontier, site: str, pages: list[tuple[int, bool]]) -> list[str | None]:
    """Offer and record one page per (fingerprint, useful) pair, each under its own path; the stops each returned."""
    got: list[str | None] = []
    for word, (fp, useful) in zip(WORDS, pages, strict=False):
        url = f"https://{site}/{word}"
        assert f.offer(url).queued
        got.append(f.record(url, status=200, body=BODY, useful=useful, fingerprint=fp))
        if got[-1]:
            break
    return got


def flip(fp: int, *bits: int) -> int:
    for b in bits:
        fp ^= 1 << b
    return fp


# -- sites that yield: never stopped for repeating themselves -----------------------------------------------------------
def test_ten_useful_pages_within_three_bits_of_each_other_do_not_stop_the_site(home, policy):
    f = make(home, policy)
    fps = [BASE, flip(BASE, 1), flip(BASE, 2), flip(BASE, 3), flip(BASE, 1, 2), flip(BASE, 2, 3), flip(BASE, 5),
           flip(BASE, 9), flip(BASE, 40), flip(BASE, 41, 42)]
    got = feed(f, "yields.example", [(fp, True) for fp in fps])
    assert len(got) == 10 and got == [None] * 10


def test_ten_useful_pages_forming_five_identical_pairs_do_not_stop_the_site(home, policy):
    f = make(home, policy)
    got = feed(f, "pairs.example", [(fp, True) for fp in FAR for _ in range(2)])
    assert len(got) == 10 and got == [None] * 10


# -- traps: still stopped as before -------------------------------------------------------------------------------------
def test_ten_near_identical_pages_that_yield_nothing_stop_the_site(home, policy):
    f = make(home, policy)
    got = feed(f, "maze.example", [(flip(BASE, i % 3), False) for i in range(12)])
    assert got[-1] and got[-1].startswith("near_duplicates") and len(got) == 10
    assert f.offer("https://maze.example/next").code == "site_stopped"


def test_ten_identical_pages_that_yield_nothing_stop_the_site(home, policy):
    """The same page ten times, as on a site whose pages all hold the same first 200 KB and nothing to read."""
    f = make(home, policy)
    got = feed(f, "same.example", [(BASE, False)] * 12)
    assert got[-1] and got[-1].startswith("near_duplicates") and len(got) == 10


def test_useful_pages_among_the_empty_ones_do_not_hide_a_trap(home, policy):
    """Near-identical empty pages with a useful page (far from the rest) after every fourth: the site is stopped
    for them, and never later than the tenth empty page (the window holds only empty pages)."""
    f = make(home, policy)
    pages: list[tuple[int, bool]] = []
    for i in range(23):
        pages.append((FAR[i // 5 % 5], True) if i % 5 == 4 else (flip(BASE, i % 3), False))
    got = feed(f, "mixed.example", pages)
    assert got[-1] and got[-1].startswith("near_duplicates")
    assert sum(1 for _, u in pages[:len(got)] if not u) <= RECENT_WINDOW


def test_the_stop_comes_on_the_tenth_empty_page_with_useful_pages_between(home, policy):
    """The window counts empty pages only: with a useful page between each pair of empty ones, the ninth empty page
    leaves it unfilled and the tenth fills it and stops the site."""
    f = make(home, policy)
    pages: list[tuple[int, bool]] = []
    for i in range(10):
        pages += [(BASE, False), (FAR[i % 5], True)]
    got = feed(f, "tenth.example", pages)
    assert got[-1] and got[-1].startswith("near_duplicates") and len(got) == 19  # 10 empty and 9 useful pages


def test_a_useful_page_leaves_the_window_as_it_was(home, policy):
    f = make(home, policy)
    feed(f, "window.example", [(BASE, False), (flip(BASE, 1), False)])
    before = f._site("window.example")["recent"]
    url = "https://window.example/yields"
    f.offer(url)
    assert f.record(url, status=200, body=BODY, useful=True, fingerprint=FAR[1]) is None
    assert f._site("window.example")["recent"] == before
    assert len(json.loads(before)) == 2


# -- the bound on a site that yields on every page ----------------------------------------------------------------------
def test_an_endless_calendar_that_yields_on_every_page_is_held_by_the_shape_cap(home, policy):
    """Every month of a calendar declares the same event, so every page is useful and the same. The near-duplicate
    stop no longer applies; ``pages_per_shape`` (8) holds it: the ninth month is not queued."""
    f = make(home, policy)
    limit = Limits().pages_per_shape
    fetched = 0
    refused: list[str | None] = []
    for y in (2026, 2027):
        for m in range(1, 13):
            o = f.offer(f"https://cal.example/events/{y}/{m:02d}/")
            if not o.queued:
                refused.append(o.code)
                continue
            assert f.record(o.url, status=200, body=BODY, useful=True, fingerprint=BASE) is None
            fetched += 1
    assert fetched == limit == 8
    assert set(refused) == {"trap_shape"} and len(refused) == 24 - 8
