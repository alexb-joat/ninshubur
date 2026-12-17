# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Gzip bodies that are odd but valid or cut short, found by the policy hunt of 9 Dec 2026: only the first member of a
multi-member body was read, and a stream that never ended was handed on as a whole body."""
from __future__ import annotations

import gzip
import json
import random

import httpx
import pytest

from ninshubur.adapters.base import FetchPlan
from ninshubur.fetch import DECODE_STEP, BoundedDecoder
from tests.test_fetch import HOST, SPEC, SRC, make, run, wire


def _decode(raw: bytes, split: int | None = None) -> tuple[bytes, bool]:
    d = BoundedDecoder("gzip")
    chunks = [raw] if split is None else [raw[i:i + split] for i in range(0, len(raw), split)]
    out = b"".join(b"".join(d.steps(c)) for c in chunks)
    return out, d.complete()


def test_a_body_of_several_gzip_members_is_read_to_its_end():
    parts = [b"A" * 10, b"", b"B" * 100_000, "café".encode(), b"C" * 7]
    raw = b"".join(gzip.compress(p) for p in parts)
    assert _decode(raw) == (b"".join(parts), True)


@pytest.mark.parametrize("split", [1, 2, 3, 7, 64, 1000])
def test_members_are_found_wherever_the_network_cuts_the_chunks(split):
    parts = [b"one" * 50, b"two" * 50, b"three" * 5000]
    raw = b"".join(gzip.compress(p) for p in parts)
    assert _decode(raw, split) == (b"".join(parts), True)


def test_bytes_after_the_last_member_that_are_not_a_member_are_left_out():
    raw = gzip.compress(b"body") + b"\x00" * 10
    assert _decode(raw) == (b"body", True)
    assert _decode(gzip.compress(b"body") + b"trailing text") == (b"body", True)


def test_a_cut_short_member_is_not_complete_and_an_empty_body_is():
    raw = gzip.compress(b"x" * 100_000)
    for cut in (1, 5, 10, len(raw) // 2, len(raw) - 9, len(raw) - 1):
        out, complete = _decode(raw[:cut])
        assert complete is False and len(out) <= 100_000, cut  # a cut inside the 8-byte trailer still gives all the bytes
    assert _decode(b"") == (b"", True)
    assert _decode(gzip.compress(b"a") + gzip.compress(b"b")[:5]) == (b"a", False)


def test_the_stepped_decoding_is_the_whole_gzip_of_any_chunking():
    rng = random.Random(1209)
    for _ in range(200):
        parts = [bytes(rng.randrange(256) for _ in range(rng.randint(0, 3000))) for _ in range(rng.randint(1, 4))]
        raw = b"".join(gzip.compress(p, rng.randint(0, 9)) for p in parts)
        d = BoundedDecoder("gzip")
        sizes = []
        out = b""
        step = rng.randint(1, 500)
        for i in range(0, len(raw), step):
            for piece in d.steps(raw[i:i + step]):
                sizes.append(len(piece))
                out += piece
        assert out == b"".join(parts) and d.complete() and all(s <= DECODE_STEP for s in sizes)


def test_a_bomb_in_a_later_member_is_still_stopped(home, policy):
    raw = gzip.compress(b"{}") + gzip.compress(b"0" * 20_000_000)
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/b"): lambda req: wire(raw, "gzip")}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/b", key="k", max_bytes=1_000_000), SRC, SPEC))
    assert {x.code for x in r.findings} & {"decompression_bomb", "body_too_large"} and r.body == b""


def test_fetch_reads_every_member_of_a_gzip_json_body(home, policy):
    doc = json.dumps({"items": list(range(2000))}).encode()
    raw = gzip.compress(doc[:5000]) + gzip.compress(doc[5000:])
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/two"): lambda req: wire(raw, "gzip")}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/two", key="k"), SRC, SPEC))
    assert r.findings == [] and r.body == doc


def test_fetch_flags_a_gzip_body_that_ends_before_its_stream_does(home, policy):
    raw = gzip.compress(json.dumps({"items": list(range(5000))}).encode())[:-20]
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/cut"): lambda req: wire(raw, "gzip")}
    f, conn, seen, _ = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/cut", key="k"), SRC, SPEC))
    assert [x.code for x in r.findings] == ["bad_encoding"] and r.findings[0].severity == "integrity" and r.body == b""
    assert rows_of(conn) == []  # nothing stored as a fetched page


def rows_of(conn):
    return list(conn.execute("SELECT * FROM fetch_state"))


def test_a_robots_txt_that_ends_before_its_gzip_stream_does_reads_as_unreachable(home, policy):
    raw = gzip.compress(b"User-agent: *\nDisallow: /\n" * 100)[:-20]
    routes = {(HOST, "/robots.txt"): lambda req: httpx.Response(200, headers={"Content-Type": "text/plain", "Content-Encoding": "gzip"},
                                                               stream=httpx.ByteStream(raw)),
              (HOST, "/x"): {"body": {}}}
    f, conn, seen, _ = make(home, policy, routes)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC)).error == "refused:robots_unreachable"
