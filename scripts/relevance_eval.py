#!/usr/bin/env python3
# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""How well lexical, embedding and hybrid relevance put a person's positive rows first, on filled label sheets.

    python scripts/relevance_eval.py SHEET.csv...            print the table
    python scripts/relevance_eval.py SHEET.csv... -o R.json  also write the numbers

Each row is scored on the sheet's own evidence text, the text its label was given on:

* lexical   ``relevance.lexical`` with the sheet's profile (as suggestions score today)
* embedding ``embed.similarity``: best cosine to the profile's anchors, from ``llm.local.embed_model``
* hybrid    0.35 lexical + 0.35 embedding, the Phase 2 weights; recency and reputation are left out because a
            sheet row has neither, and a term that is the same for every row does not change the order
* rescaled  0.35 lexical + 0.35 ``embed.rescale``d embedding, as suggestions score once switched on: the profile's
            scale (median 0, 99th percentile 1) is read from the database (``--db``, opened read-only), where
            ``ninshubur embed`` fitted it on unlabelled items; without a stored scale this column is left out

Nothing is fitted to the labels: anchors, prefixes and weights are fixed before the run, so each sheet is held out.
Average precision and recall in the top 20% come from ``ninshubur.stats`` with 95% bootstrap intervals; ties count
against the ranker, which matters for lexical (many rows share a score), so lexical AP is also given as its mean over
random orders inside its ties. The rows that are not the positive label
(no and unsure) are negatives, as in ``ninshubur evaluate``.

Texts go to the local slot only, through ``LLMClient.embed``; its ledger and log go to a throwaway folder, so the
live database is not written. The output holds counts and scores, never a company name.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import random
import sqlite3
import statistics
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ninshubur import stats as S  # noqa: E402
from ninshubur.analyze import embed  # noqa: E402
from ninshubur.analyze import relevance as rel  # noqa: E402
from ninshubur.config import load_config  # noqa: E402
from ninshubur.db import connect  # noqa: E402
from ninshubur.home import data_home  # noqa: E402
from ninshubur.llm import LLMClient  # noqa: E402
from ninshubur.policy import Policy  # noqa: E402
from ninshubur.profiles import load_profiles  # noqa: E402

TOP = 0.2
TIE_ORDERS = 2000  # random orders inside lexical's ties, for the tie-fair mean
METHODS = ("lexical", "embedding", "hybrid", "rescaled")


def read_sheet(path: Path) -> tuple[dict, list[str], list[str]]:
    meta = json.loads(Path(f"{path}.meta.json").read_text(encoding="utf-8"))
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    return meta, [r["label"].strip().lower() for r in rows], [r["evidence"] for r in rows]


def block(truth: list[str], scores: dict[str, list[float]], positive: str) -> dict:
    n, pos = len(truth), sum(t == positive for t in truth)
    out = {"n": n, "positives": pos, "random_ap": S.expected_ap_random(n, pos), "random_recall_top": S.top_count(n, TOP) / n}
    ap = S.score_stat(S.average_precision, positive)
    for m in (m for m in METHODS if m in scores):
        out[m] = {"ap": S.average_precision(truth, scores[m], positive), "ap_ci": S.bootstrap_scores(truth, scores[m], ap),
                  "recall_top": S.recall_at_fraction(truth, scores[m], positive, TOP)}
    for m in (m for m in METHODS[1:] if m in scores):
        out[f"{m}_minus_lexical"] = S.paired_bootstrap_diff(truth, scores[m], scores["lexical"], ap)
    rnd = random.Random(S.SEED)  # noqa: S311 - tie order for a statistic, not security
    out["lexical_ap_random_ties"] = statistics.mean(
        S.average_precision(truth, [x + rnd.random() * 1e-9 for x in scores["lexical"]], positive) for _ in range(TIE_ORDERS))
    return out


async def embed_all(cfg, policy, texts: list[str], anchors: list[str]) -> tuple[list[list[float]], list[list[float]]]:
    query, document = embed.prefixes(cfg)
    with tempfile.TemporaryDirectory() as tmp:
        conn = connect(path=Path(tmp) / "scratch.db")
        async with LLMClient(conn, policy, cfg, Path(tmp)) as client:
            docs = await embed._embed(client.embed, [document + t[:embed.MAX_CHARS] for t in texts], embed.BATCH)
            anc = await embed._embed(client.embed, [query + a for a in anchors], embed.BATCH)
        conn.close()
    return docs, anc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("sheets", nargs="+", type=Path)
    ap.add_argument("--home", type=Path, default=None, help="Ninshubur's data folder (default: the usual one)")
    ap.add_argument("--db", type=Path, default=None,
                    help="database whose stored scales the rescaled column uses, opened read-only (default: HOME/ninshubur.db)")
    ap.add_argument("-o", "--output", type=Path)
    args = ap.parse_args(argv)
    home = args.home or data_home()
    policy = Policy.load(home)
    cfg = load_config(home, policy=policy)
    profiles = load_profiles(home)
    db = args.db or home / "ninshubur.db"
    scales_conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True) if db.exists() else None
    if scales_conn:
        scales_conn.row_factory = sqlite3.Row

    report: dict = {"model": cfg.get("llm", "local", "embed_model"), "prefixes": embed.prefixes(cfg), "sheets": {}}
    pooled_truth: list[str] = []
    pooled: dict[str, list[float]] = {m: [] for m in METHODS}
    methods = list(METHODS)
    positive = None
    for path in args.sheets:
        meta, truth, texts = read_sheet(path)
        profile = profiles[meta["profile"]]
        if positive not in (None, meta["positive"]):
            print("the sheets name different positive labels; evaluate them one at a time", file=sys.stderr)
            return 2
        positive = meta["positive"]
        anchors = embed.anchors(profile)
        docs, anc = asyncio.run(embed_all(cfg, policy, texts, anchors))
        lex = [rel.lexical(t, profile)[0] for t in texts]
        emb = [embed.similarity(d, anc) or 0.0 for d in docs]
        scores = {"lexical": lex, "embedding": emb, "hybrid": [0.35 * a + 0.35 * b for a, b in zip(lex, emb, strict=True)]}
        scale = embed.scale(scales_conn, str(cfg.get("llm", "local", "embed_model")), profile,
                            prefix=embed.prefixes(cfg)[0]) if scales_conn else None
        if scale:
            scores["rescaled"] = [0.35 * a + 0.35 * (embed.rescale(b, scale) or 0.0) for a, b in zip(lex, emb, strict=True)]
            report.setdefault("scales", {})[meta["profile"]] = scale
        elif "rescaled" in methods:
            methods.remove("rescaled")
        name = f"seed {meta.get('seed')}"
        report["sheets"][name] = {"profile": meta["profile"], "anchors": len(anchors), **block(truth, scores, positive)}
        pooled_truth += truth
        for m in METHODS:
            pooled[m] += scores.get(m, [])
    if len(args.sheets) > 1:
        report["sheets"]["pooled"] = block(pooled_truth, {m: pooled[m] for m in methods}, positive)

    def f(x):
        return "n/a" if x is None else f"{x:.2f}"

    print(f"model {report['model']}; positive label: {positive}; ties count against the ranker\n")
    print(f"| rows | n | yes | random AP | {' | '.join(m + ' AP' for m in methods)} | top-20% recall {' / '.join(methods)} (random) |")
    print("|---" * (5 + len(methods)) + "|")
    for name, b in report["sheets"].items():
        cells = [f"{f(b[m]['ap'])} [{f(b[m]['ap_ci'][0])}–{f(b[m]['ap_ci'][1])}]" for m in methods]
        rec = " / ".join(f(b[m]["recall_top"]) for m in methods)
        print(f"| {name} | {b['n']} | {b['positives']} | {f(b['random_ap'])} | {' | '.join(cells)} | {rec} ({f(b['random_recall_top'])}) |")
    print()
    for name, b in report["sheets"].items():
        parts = [f"{m} − lexical AP {b[f'{m}_minus_lexical'][0]:+.2f} [{b[f'{m}_minus_lexical'][1]:+.2f}, {b[f'{m}_minus_lexical'][2]:+.2f}]"
                 for m in methods[1:]]
        print(f"{name}: " + "; ".join(parts) + f"; lexical AP with its ties in random order {b['lexical_ap_random_ties']:.2f}")
    if args.output:
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
