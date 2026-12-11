# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""``ninshubur eval-extract``: score the baseline extractor against the API values, offline.

It reads ``pairs.jsonl`` and the page snapshots ``gold build`` stored, runs ``extract.extract`` on each page, and compares
every answer with the pair's API value after ``audit.normalise`` (the same comparison the blind check uses). Per source and
field it prints: n (records whose page loaded), agreement with a Wilson 95% interval, the same for the records where the API
has a value (an empty field that both leave empty is an agreement, and says little), and how many answers the extractor
found at all. Records whose page did not load are left out of n and counted by reason. Every disagreement goes to a file.

Reads files, sends nothing, and prints the same text every time it is run on the same files: sorted rows, no clock, no
paths beyond the ones given. The disagreements file may hold page and API values (job boards included): it is written only
inside ``<data folder>/gold`` (``pages.pinned_file``), mode 0600; ``forget`` deletes it when it shows the name and the retention
sweep deletes it after ``retention.gold_pages_days``. It is written under the gold lock (``pages.locked``), from the pairs
file as it is then: when ``forget`` or the sweep changed it since it was first read, the scores are made again first.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

from ..stats import wilson
from . import audit as A
from . import pages
from .extract import extract
from .fields import FIELDS
from .pages import make_private_dirs, pinned_file, read_pairs, removed_counts, snapshot_path, write_private

DISAGREEMENTS = "eval-extract-disagreements.jsonl"


def _ci(k: int, n: int) -> tuple[str, str]:
    if not n:
        return "—", "—"
    lo, hi = wilson(k, n)
    return f"{k / n:.0%}", f"{lo:.0%}–{hi:.0%}"


def evaluate(pairs: list[dict], folder: Path) -> dict:
    """Score every pair whose page is on disk. Returns the table rows, the not-loaded counts and the disagreements."""
    stats: dict[tuple[str, str], dict] = {}
    not_loaded: dict[str, Counter] = {}
    loaded: Counter = Counter()
    disagreements: list[dict] = []
    for p in sorted(pairs, key=lambda d: (d["source"], d["id"])):
        src = p["source"]
        if src not in FIELDS:
            not_loaded.setdefault(src, Counter())["no fields declared"] += 1
            continue
        path = snapshot_path(folder, p["sha256"]) if p.get("sha256") else None
        if path is None or not path.exists():
            why = p.get("error") or ("page file missing" if p.get("sha256") else "no page")
            not_loaded.setdefault(src, Counter())[why.split(" (")[0]] += 1
            continue
        loaded[src] += 1
        hits = extract(path.read_bytes(), FIELDS[src])
        for f in FIELDS[src]:
            h = hits[f.name]
            api = A.api_value(p["api"].get(f.name, ""))
            st = stats.setdefault((src, f.name), {"n": 0, "k": 0, "with_api": 0, "k_with_api": 0, "found": 0})
            agree = A.agrees(f.kind, h.value, api)
            st["n"] += 1
            st["k"] += agree
            st["found"] += bool(h.value)
            if A.is_present(api):
                st["with_api"] += 1
                st["k_with_api"] += agree
            if not agree:
                disagreements.append({"source": src, "id": p["id"], "url": p["url"], "field": f.name, "via": h.via or "-",
                                      "page_answer": h.value or "(nothing found)",
                                      "api": A.show(api) if A.is_present(api) else "(none)"})
    seen = set(loaded) | set(not_loaded)
    for src in FIELDS:
        if src in seen:
            for f in FIELDS[src]:
                stats.setdefault((src, f.name), {"n": 0, "k": 0, "with_api": 0, "k_with_api": 0, "found": 0})
    rows = [{"source": s, "field": fld, **v} for (s, fld), v in sorted(stats.items())]
    return {"pairs": len(pairs), "gone": removed_counts(pairs), "loaded": dict(sorted(loaded.items())),
            "not_loaded": {s: dict(sorted(c.items())) for s, c in sorted(not_loaded.items())},
            "rows": rows, "disagreements": disagreements}


def format_table(r: dict) -> str:
    nl = sum(sum(c.values()) for c in r["not_loaded"].values())
    lines = [f"{r['pairs']} pairs: {sum(r['loaded'].values())} pages loaded and scored, {nl} not loaded (left out of n)"]
    if r.get("gone"):
        lines.append("  " + ", ".join(f"{v} saved pages removed by {k}" for k, v in r["gone"].items())
                     + " (see docs/guardrails.md, row G64); their records are in the not-loaded counts below")
    for s, c in r["not_loaded"].items():
        lines.append(f"  not loaded, {s}: " + "; ".join(f"{why} x{n}" for why, n in c.items()))
    lines += ["", f"{'source':<11} {'field':<18} {'n':>4} {'agree':>6} {'95% interval':>11}   {'API has':>7} {'agree':>6} "
                  f"{'95% interval':>11}  {'found':>5}"]
    for x in r["rows"]:
        a, ci = _ci(x["k"], x["n"])
        a2, ci2 = _ci(x["k_with_api"], x["with_api"])
        lines.append(f"{x['source']:<11} {x['field']:<18} {x['n']:>4} {a:>6} {ci:>11}   {x['with_api']:>7} {a2:>6} "
                     f"{ci2:>11}  {x['found']:>5}")
    lines += ["", "agree = the extractor's answer equals the API value after normalising (nothing found equals an empty API value);",
              "API has = only records where the API has a value; found = records where the extractor found something."]
    return "\n".join(lines)


def _bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def cmd_eval_extract(args, app) -> int:
    pairs_file = Path(args.pairs)
    try:
        first = _bytes(pairs_file)      # read before the pairs are parsed: a change after this is seen under the lock
        pairs = read_pairs(pairs_file)
    except (OSError, ValueError) as e:
        print(f"eval-extract: {e}", file=sys.stderr)
        return 2
    if not pairs:
        print(f"eval-extract: {pairs_file} has no pairs; run `ninshubur gold build --sample FILE` first", file=sys.stderr)
        return 2
    folder = pairs_file.resolve().parent
    out = Path(args.disagreements) if args.disagreements else folder / DISAGREEMENTS
    if not args.no_save and (why := pinned_file(app.home, out)) is not None:    # before anything is printed or written
        print(f"refused: {why}", file=sys.stderr)
        return 2
    r = evaluate(pairs, folder)
    if not args.no_save:
        make_private_dirs(app.home, out.resolve().parent)
        try:
            with pages.locked(app.home):    # forget and the sweep hold it from listing files to writing their marks
                if _bytes(pairs_file) != first:     # they changed the pairs meanwhile: score the pages that are left
                    r = evaluate(read_pairs(pairs_file), folder)
                write_private(out, "".join(json.dumps(d, ensure_ascii=False, sort_keys=True) + "\n" for d in r["disagreements"]))
        except pages.Busy as e:
            print(f"refused: {e}; nothing was written", file=sys.stderr)
            return 1
        except (OSError, ValueError) as e:
            print(f"eval-extract: {e}; nothing was written", file=sys.stderr)
            return 2
    if args.json:
        print(json.dumps({k: v for k, v in r.items() if k != "disagreements"}, indent=2, ensure_ascii=False, sort_keys=True))
    else:
        print(format_table(r))
    if not args.no_save:
        print(f"{len(r['disagreements'])} disagreements written to {out}", file=sys.stderr)
    return 0


def add_parsers(sub) -> None:
    ev = sub.add_parser("eval-extract", help="score the baseline extractor against a gold set's API values "
                                             "(offline; agreement with 95%% intervals)")
    ev.add_argument("--pairs", required=True, metavar="FILE",
                    help="the pairs.jsonl `gold build` wrote (page snapshots are read from pages/ beside it)")
    ev.add_argument("--disagreements", metavar="FILE",
                    help=f"where the disagreements go (default: {DISAGREEMENTS} beside the pairs). Only inside <data folder>/gold, "
                         "in a file whose name ends in disagreements.jsonl; any other place is refused")
    ev.add_argument("--no-save", action="store_true", help="print only; write no disagreements file")
    ev.add_argument("--json", action="store_true", help="print the table as JSON")
    ev.set_defaults(fn=cmd_eval_extract, main_db=False)
