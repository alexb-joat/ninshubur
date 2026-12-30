#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Count what the self-offer filter misses and what it drops wrongly on a set of invented comments.

    python tests/samples/self_offers/measure.py SET [--list]      from the repository's root

Each comment goes through the real Hacker News adapter, so its HTML is cleaned as in a run; the adapter's SEEKING_WORK label
is what keeps a comment out of the store. The interval is Wilson's, 95%. ``--list`` prints every wrong one.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from math import sqrt
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import ninshubur  # noqa: E402
from ninshubur.adapters.base import get_adapter  # noqa: E402
from ninshubur.config import SourceConfig  # noqa: E402
from ninshubur.fetch import Fetched, FetchPlan  # noqa: E402

NOW = 1_790_000_000.0


def read(path: Path) -> list[list[str]]:
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]
    return [ln.split("\t") for ln in lines]


def dropped(texts: list[str]) -> list[bool]:
    """Whether the adapter labels each comment a self-offer."""
    hits = [{"objectID": str(1000 + n), "story_id": 1, "author": "someone", "created_at": "2026-09-01T08:00:00Z", "comment_text": t}
            for n, t in enumerate(texts)]
    body = json.dumps({"hits": hits, "nbHits": len(hits), "page": 0, "hitsPerPage": 200}).encode()
    plan = FetchPlan(url="https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_1", key="hn:comments:1", schema="hn_comment.v1")
    got = Fetched(plan=plan, status=200, body=body, headers={"content-type": "application/json"}, changed=True, fetched_at=NOW)
    items = get_adapter("hn").parse(SourceConfig(name="hn", adapter="hn"), got, NOW).items
    label = {i.attrs["hn_id"]: i.attrs.get("classification") for i in items}
    assert len(label) == len(texts), f"{len(texts)} comments went in, {len(label)} came out"
    return [label[str(1000 + n)] == "SEEKING_WORK" for n in range(len(texts))]


def wilson(k: int, n: int, z: float = 1.96) -> str:
    p, d = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / d, z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return f"{k} of {n} ({p:.0%}, 95% interval {max(0, mid - half):.0%} to {min(1, mid + half):.0%})"


def main(argv: list[str]) -> int:
    rows = read(Path(argv[0]))
    out = dropped([r[2] for r in rows])
    wrong = [(label, form, text) for (label, form, text), d in zip(rows, out, strict=True) if d != (label == "P")]
    n = Counter(r[0] for r in rows)
    k = Counter(w[0] for w in wrong)
    print(f"filter: {Path(ninshubur.__file__).parent / 'selfoffer.py'}")
    print(f"personal offers kept (misses): {wilson(k['P'], n['P'])}")
    print(f"clean comments dropped:        {wilson(k['C'], n['C'])}")
    print("wrong by form:", ", ".join(f"{a}/{b} {c}" for (a, b), c in sorted(Counter(w[:2] for w in wrong).items())) or "none")
    if "--list" in argv:
        for w in wrong:
            print("\t".join(w))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
