# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur sources boards``: the job boards crawled text links, and watching one.

Board candidates are never fetched until a person runs ``--watch``. ``--watch`` fetches the board once through the
watching source's own gate (a preview, nothing stored), asks, then writes ``boards.yaml`` and one audit line in
``logs/boards.jsonl``. The daemon follows ``boards.yaml`` the way it follows ``config.yaml``.
"""
from __future__ import annotations

import asyncio
import dataclasses
import sys
from pathlib import Path

from . import control
from .adapters.base import get_adapter
from .adapters.hn import company_of
from .boards import AUDIT, OVERLAY, PLATFORMS, board_links, read_watched, watch_entry, write_watched
from .db import j, one, rows, uj

LIST_SQL = """SELECT bc.*, (SELECT count(*) FROM board_mentions m WHERE m.platform=bc.platform
              AND m.board=bc.board COLLATE NOCASE) AS mentions FROM board_candidates bc"""


def _board_sources(app, adapter: str) -> list:
    return [s for s in app.cfg.sources.values() if s.adapter == adapter and s.enabled]


def _watched_by(app) -> dict[tuple[str, str], str]:
    """(platform, board lowercased) -> the source that fetches it, from the loaded config (boards.yaml merged in)."""
    out: dict[tuple[str, str], str] = {}
    for platform, (adapter, _, _) in PLATFORMS.items():
        for s in _board_sources(app, adapter):
            raw = s.params.get("boards") or ([s.params["board"]] if s.params.get("board") else [])
            for b in raw if isinstance(raw, list) else []:
                out.setdefault((platform, str(b).lower()), s.name)
    return out


def _refused_while_stopped(app) -> int | None:
    line = control.refuse_if_stopped(app.home, app.local)
    if line is None:
        return None
    print(f"refused: {line}", file=sys.stderr)
    return 2


def scan_stored(app) -> tuple[int, int]:
    """Board links in comments already stored by HN sources (no fetch): (comments read, new mentions)."""
    names = [s.name for s in app.cfg.sources.values() if s.adapter == "hn"]
    if not names:
        return 0, 0
    marks = ",".join("?" * len(names))
    read = new = 0
    where = "kind IN ('hiring','social','service_request') AND tainted=0 AND source IN (" + marks + ")"
    sql = "SELECT source, url, text, attrs FROM items WHERE " + where  # noqa: S608 — a '?' list; names go as parameters
    for r in rows(app.conn, sql, tuple(names)):
        attrs = uj(r["attrs"]) or {}
        if attrs.get("classification") == "SEEKING_WORK":
            continue
        read += 1
        refs = board_links(r["text"] or "")
        if refs:
            company = attrs.get("company") or company_of(r["text"] or "")
            new += app.ingestor.store_boards(r["source"], [(b.platform, b.board, r["url"], company) for b in refs])
    app.conn.commit()
    return read, new


def _preview(app, src, platform: str, board: str) -> tuple[int, list[str], str | None]:
    """One fetch of one board through ``src``'s gate, parsed and not stored: (postings, first titles, error)."""
    adapter = get_adapter(src.adapter)
    one_board = dataclasses.replace(src, params={**{k: v for k, v in src.params.items() if k != "board"}, "boards": [board]})
    plans = adapter.plan(one_board, {}, app.now())
    if not plans:
        return 0, [], f"the {platform} adapter refused the board name {board!r}"
    plan = plans[0]
    f = asyncio.run(app.fetcher.fetch(plan, one_board, adapter.spec))
    # A preview must not count as a fetch, or the first real run would see the board as unchanged and skip it.
    app.conn.execute("DELETE FROM fetch_state WHERE key=?", (plan.key,))
    app.conn.commit()
    if f.error or f.status != 200 or f.findings:
        why = f.error or (f"HTTP {f.status}" if f.status != 200 else ", ".join(x.code for x in f.findings))
        return 0, [], why
    parsed = adapter.parse(one_board, f, app.now())
    return len(parsed.items), [i.title for i in parsed.items[:3]], None


def _to_rewrite(app) -> dict[str, list[dict]] | None:
    """``boards.yaml``'s boards, for a command that writes the file back. None, with the reason printed, when any part of
    it cannot be read: the write puts back only what was read, so every other board in it would be lost."""
    w = read_watched(app.home)
    if not w.problems:
        return w.by_source
    print(f"refused: {app.home / OVERLAY} can't be used as it is, so nothing was written (a write would drop what can't be read): "
          f"{' '.join('; '.join(w.problems).split())}. Correct the file, then run this again", file=sys.stderr)
    return None


def _watch(args, app) -> int:
    if (code := _refused_while_stopped(app)) is not None:
        return code
    c = one(app.conn, "SELECT * FROM board_candidates WHERE id=?", (args.watch,))
    if c is None:
        print(f"no board candidate #{args.watch} (list them with `ninshubur sources boards --all`)", file=sys.stderr)
        return 2
    platform, board = c["platform"], c["board"]
    adapter = PLATFORMS[platform][0]
    if (owner := _watched_by(app).get((platform, board.lower()))) is not None:
        app.conn.execute("UPDATE board_candidates SET status='watched', status_at=? WHERE id=?", (app.now(), c["id"]))
        app.conn.commit()
        print(f"{platform} board {board} is already fetched by source {owner}")
        return 0
    choices = _board_sources(app, adapter)
    if args.into:
        src = app.cfg.sources.get(args.into)
        if src is None or src.adapter != adapter or not src.enabled:
            names = ", ".join(s.name for s in choices) or "none"
            print(f"--into {args.into}: not an enabled {adapter} source (enabled {adapter} sources: {names})", file=sys.stderr)
            return 2
    elif not choices:
        print(f"no enabled source uses the {adapter} adapter, so there is nothing to add board {board} to. Admit one first "
              f"(it runs the H1-H8 checklist): `ninshubur sources add job-boards-{adapter} --adapter {adapter} "
              f"--param boards={board} --tier 2 --owner ... --owner-url ... --terms-url ... --licence ... "
              f"--rate-limit ... --reviewed-by YOU`", file=sys.stderr)
        return 2
    elif len(choices) > 1:
        print(f"several enabled {adapter} sources ({', '.join(s.name for s in choices)}); pick one with --into", file=sys.stderr)
        return 2
    else:
        src = choices[0]
    if _to_rewrite(app) is None:  # before the board is fetched
        return 2
    n, titles, err = _preview(app, src, platform, board)
    if err:
        print(f"not watched: the preview fetch of {platform} board {board} failed ({err})", file=sys.stderr)
        return 1
    print(f"{platform} board {board} ({c['company'] or 'company not named'}): {n} open posting(s)")
    for t in titles:
        print(f"  - {t}")
    if not args.yes:
        if not sys.stdin.isatty():
            print("not watched: add --yes to confirm without a terminal", file=sys.stderr)
            return 2
        if input(f"watch it in source {src.name}? [y/N] ").strip().lower() not in ("y", "yes"):
            print("not watched")
            return 0
    if (by_source := _to_rewrite(app)) is None:  # read again: the file may have changed while the question waited
        return 2
    by_source.setdefault(src.name, []).append(watch_entry(board, c["example_url"], app.now()))
    write_watched(app.home, by_source, {"event": "watch", "source": src.name, "platform": platform, "board": board,
                                        "candidate": c["id"], "from": c["example_url"], "postings": n})
    app.conn.execute("UPDATE board_candidates SET status='watched', status_at=? WHERE id=?", (app.now(), c["id"]))
    app.conn.commit()
    print(f"watching {platform} board {board} in source {src.name} ({OVERLAY}; the daemon follows it at its next tick)")
    return 0


def _unwatch(args, app) -> int:
    if (w := _to_rewrite(app)) is None:
        return 2
    hit = [(s, e) for s, es in w.items() for e in es if e["board"].lower() == args.unwatch.lower()]
    if not hit:
        print(f"{args.unwatch!r} is not in {OVERLAY} (a board listed in config.yaml is removed by editing config.yaml)",
              file=sys.stderr)
        return 2
    for s, e in hit:
        w[s].remove(e)
    write_watched(app.home, w, {"event": "unwatch", "board": args.unwatch, "sources": sorted({s for s, _ in hit})})
    app.conn.execute("UPDATE board_candidates SET status='new', status_at=? WHERE board=? COLLATE NOCASE AND status='watched'",
                     (app.now(), args.unwatch))
    app.conn.commit()
    print(f"stopped watching {args.unwatch} ({', '.join(sorted({s for s, _ in hit}))})")
    return 0


def cmd_sources_boards(args, app) -> int:
    if args.replay:
        from .fetch import Fetcher
        from .replay import replay_resolver, replay_transport
        app.fetcher = Fetcher(app.conn, app.policy, app.cfg, app.home, transport=replay_transport(Path(args.replay)),
                              resolve=replay_resolver)
    if args.scan_stored:
        read, new = scan_stored(app)
        print(f"read {read} stored comment(s); {new} new board mention(s)")
        return 0
    if args.reject is not None:
        n = app.conn.execute("UPDATE board_candidates SET status='rejected', status_at=? WHERE id=?",
                             (app.now(), args.reject)).rowcount
        app.conn.commit()
        print(f"rejected {n} board candidate(s)")
        return 0
    if args.unwatch:
        return _unwatch(args, app)
    if args.watch is not None:
        return _watch(args, app)
    watched = _watched_by(app)
    out = []
    for r in rows(app.conn, LIST_SQL + " ORDER BY mentions DESC, last_seen DESC, id"):
        status = "watched" if (r["platform"], r["board"].lower()) in watched else r["status"]
        if status != "new" and not args.all:
            continue
        out.append({"id": r["id"], "platform": r["platform"], "board": r["board"], "company": r["company"],
                    "mentions": r["mentions"], "first_seen": r["first_seen"], "found_at": r["example_url"],
                    "source": r["found_in_source"], "status": status,
                    "watched_by": watched.get((r["platform"], r["board"].lower()))})
    out = out[:args.top]
    if args.json:
        print(j(out) if out else "[]")
        return 0
    if not out:
        print("no new board candidates" + ("" if args.all else " (--all lists watched and rejected ones too)"))
        return 0
    for b in out:
        print(f"#{b['id']:<4} {b['platform']:<10} {b['board']:<28} {str(b['company'] or '-')[:30]:<30} x{b['mentions']:<3} "
              f"{app.day(b['first_seen'])}  {b['status']:<8} {b['found_at']}")
    print("board candidates are never fetched; watch one with `ninshubur sources boards --watch ID` (one preview fetch, "
          "then it asks)")
    return 0


def add_command(ss) -> None:
    b = ss.add_parser("boards", help="job boards linked in crawled text (never fetched until you --watch one)",
                      description="Greenhouse, Ashby and Lever boards that crawled text links (today: Hacker News hiring "
                                  "comments). They are never fetched until you run --watch, which fetches the board once "
                                  f"as a preview, asks, then adds it to {OVERLAY} (audit lines in {AUDIT}).")
    b.add_argument("--top", type=int, default=50, help="list at most this many (default 50)")
    b.add_argument("--all", action="store_true", help="also list watched and rejected boards")
    b.add_argument("--json", action="store_true", help="print the list as JSON")
    b.add_argument("--watch", type=int, metavar="ID", help="preview the board once, ask, then add it to its source")
    b.add_argument("--into", metavar="SOURCE", help="with --watch: the source to add it to, when several use that adapter")
    b.add_argument("--yes", action="store_true", help="with --watch: don't ask")
    b.add_argument("--unwatch", metavar="BOARD", help=f"remove a board that --watch added to {OVERLAY}")
    b.add_argument("--reject", type=int, metavar="ID", help="mark one board candidate as rejected")
    b.add_argument("--scan-stored", action="store_true",
                   help="find board links in comments already stored (no fetch); run once after upgrading")
    b.add_argument("--replay", metavar="DIR", help="with --watch: serve samples from DIR instead of the network")
    b.set_defaults(fn=cmd_sources_boards)
