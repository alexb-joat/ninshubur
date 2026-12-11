# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""``ninshubur gold``: make the blind-check sheet for a frozen sample (a JSONL file of records with their API values, which
the person who owns the sample made; no command here draws one), score a filled sheet, and fetch each record's page
(``gold build``, in ``build.py``)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from . import audit as A
from .fields import FIELDS, NAMES
from .pages import read_pairs, removed_counts, write_private

DEFAULT_SEED = 7


def _gold_dir(app) -> Path:
    return Path(app.home) / "gold"


def cmd_sheet(args, app) -> int:
    """Write the sheet page for a sample. Reads one file, writes one file, sends nothing."""
    try:
        records = A.read_sample(Path(args.sample))
        page = A.render_sheet(records, FIELDS, seed=args.seed, names=NAMES)
    except (OSError, ValueError) as e:
        print(f"gold sheet: {e}", file=sys.stderr)
        return 2
    out = Path(args.output) if args.output else Path(args.sample).with_name(f"sheet-{A.sheet_id(records, args.seed)}.html")
    if args.dry_run:
        print(f"would write {out} ({len(records)} records, {len(page):,} bytes)")
        return 0
    write_private(out, page)           # holds ids and links only, but it is yours alone like every file gold writes
    print(f"{out}\n{len(records)} records, sheet {A.sheet_id(records, args.seed)}; open it in a browser: file://{out.resolve()}")
    return 0


def cmd_check(args, app) -> int:
    """Score a filled sheet's CSV against the frozen API values. Reads two files, writes nothing, sends nothing."""
    try:
        records = A.read_sample(Path(args.sample))
        answers = A.read_answers(Path(args.answers), A.sheet_id(records, args.seed))
        s = A.score(records, FIELDS, answers)
    except (OSError, ValueError) as e:
        print(f"gold check: {e}", file=sys.stderr)
        return 2
    gone = _pages_gone(Path(args.sample))
    if args.json:
        print(json.dumps({**s, "pages_gone": gone}, indent=2, ensure_ascii=False))
    else:
        print(A.format_score(s))
        if gone:
            print("\n" + gone_line(gone))
    return 0


def _pages_gone(sample: Path) -> dict[str, int]:
    """Saved pages of this sample's records that were removed (retention or forget), from the pairs file beside the sample.
    The sheet's answers stay valid without them; only a run of the extractor needs the pages. No pairs file, or one that can't
    be read, says nothing."""
    try:
        return removed_counts(read_pairs(sample.with_name("pairs.jsonl")))
    except (OSError, ValueError):
        return {}


def gone_line(gone: dict[str, int]) -> str:
    return (f"{sum(gone.values())} saved pages are gone ({', '.join(f'{v} removed by {k}' for k, v in gone.items())}); "
            "this score reads the sheet and the frozen API values, so it is unchanged; `eval-extract` leaves those records out")


def add_parsers(sub) -> None:
    g = sub.add_parser("gold", help="gold sets: a frozen sample from a source's API, a blind-check sheet, its score")
    gs = g.add_subparsers(dest="gold_cmd", required=True)
    sh = gs.add_parser("sheet", help="write the blind-check page for a sample (no API value is written into it)")
    sh.add_argument("--sample", required=True, metavar="FILE", help="the frozen sample (JSONL)")
    sh.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"record order seed (default {DEFAULT_SEED})")
    sh.add_argument("-o", "--output", metavar="FILE", help="page path (default: sheet-<id>.html beside the sample)")
    sh.add_argument("--dry-run", action="store_true", help="say what would be written; write nothing")
    sh.set_defaults(fn=cmd_sheet, main_db=False)
    ck = gs.add_parser("check", help="score a filled sheet's CSV against the sample's API values (agreement with 95%% intervals)")
    ck.add_argument("--sample", required=True, metavar="FILE", help="the frozen sample the sheet was made from")
    ck.add_argument("--answers", required=True, metavar="CSV", help="the CSV exported from the sheet page")
    ck.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"the seed the sheet was made with (default {DEFAULT_SEED})")
    ck.add_argument("--json", action="store_true", help="print JSON instead of the table")
    ck.set_defaults(fn=cmd_check, main_db=False)
    from . import build, evalx
    build.add_parsers(gs)
    evalx.add_parsers(sub)
