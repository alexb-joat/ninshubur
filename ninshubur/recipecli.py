# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur recipe``: import, list, show, retire, undo and check a recipe (docs/design/recipes/SPEC.md, section 5).

import, retire and undo change files only under the data folder's ``recipes/``, each change with a backup and one audit line
(``recipes.apply``, ``retire``, ``undo``), and only with ``--yes``; without it they say what they would write. list and show read.
check reads a saved page through the parser sandbox and prints what each field gives; it writes nothing and fetches nothing.
Every verb takes ``--json``. Exit codes: 0 done, 1 a write failed, 2 refused or only previewed.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import orders, recipes
from .home import data_home
from .schemas import sanitize_str


def _say(args, payload: dict, text: list[str]) -> None:
    print(json.dumps(payload, ensure_ascii=False) if args.json else "\n".join(text))


def _fail(args, message: str, *, code: int = 2, extra: dict | None = None) -> int:
    if args.json:
        print(json.dumps({"ok": False, "error": message, **(extra or {})}, ensure_ascii=False))
    else:
        print(f"recipe: {message}", file=sys.stderr)
    return code


def _shown(v) -> str:
    """A value read from a page, as it may be printed: one plain line (no control or bidi character reaches the terminal)."""
    if isinstance(v, list):
        return ", ".join(_shown(x) for x in v)
    return sanitize_str(str(v), 500) or ""


def _read_recipe(path: str) -> recipes.Recipe:
    p = Path(path)
    try:
        return recipes.parse(recipes.read_file(p).decode("utf-8"))
    except UnicodeDecodeError:
        raise recipes.RecipeError(f"{p.name} is not UTF-8 text") from None


def _pages(args, home: Path) -> list[recipes.PageIn]:
    pages, urls = args.page or [], args.url or []
    if not pages:
        raise recipes.RecipeError("give at least one --page SAVED.html with its --url URL: a recipe is stored only after it read "
                                  "a saved page of its site (`ninshubur recipe check` shows what it reads)")
    if len(pages) != len(urls):
        raise recipes.RecipeError("give one --url for each --page: the address the page was saved from")
    if len(pages) > recipes.MAX_PAGES:
        raise recipes.RecipeError(f"at most {recipes.MAX_PAGES} pages")
    out, cap = [], page_cap(home)
    for f, u in zip(pages, urls, strict=True):
        try:
            body = orders.read_file(Path(f), cap=cap)  # a regular file only, at most what the explorer would fetch
        except orders.OrderError as e:
            raise recipes.RecipeError(f"--page {e}") from None
        if not u.startswith(("https://", "http://")):
            raise recipes.RecipeError(f"--url {u[:80]!r} must be the page's http(s) address")
        out.append(recipes.PageIn(u, body, "text/html"))
    return out


def _policy(home: Path):
    from .policy import Policy, PolicyError
    try:
        return Policy.load(home)
    except (PolicyError, OSError):
        return None


def page_cap(home: Path) -> int:
    """The largest saved page a recipe is checked on: the explorer's ``max_body_bytes``, as the cycle would fetch it."""
    from .explorer.frontier import Limits
    policy = _policy(home)
    return Limits.from_policy(policy).max_body_bytes if policy is not None else Limits().max_body_bytes


def _reader(home: Path):
    return recipes.sandbox_reader(_policy(home))


def _verdict(home: Path, r: recipes.Recipe, pages: list[recipes.PageIn]) -> tuple[orders.Order, recipes.Verdict]:
    try:
        order = orders.load(home, r.order)
    except orders.OrderError as e:
        raise recipes.RecipeError(f"the recipe reads for order {r.order}, which cannot be loaded: {e}") from None
    return order, recipes.validate(r, order, pages, read=_reader(home) if pages else None)


def _page_lines(v: recipes.Verdict) -> list[str]:
    lines = []
    for i, p in enumerate(v.pages, 1):
        lines.append(f"page {i}: {len(p.records)} record{'s' if len(p.records) != 1 else ''}"
                     + ("" if p.used else " (the recipe was not used)") + (", every mapped field" if p.agrees else ""))
        for j, rec in enumerate(p.records, 1):
            lines.append(f"  record {j}")
            lines += [f"    {k}: {_shown(val)}" for k, val in rec.items()]
    return lines


def _pages_json(v: recipes.Verdict) -> list[dict]:
    return [{"sha256": p.sha256, "used": p.used, "agrees": p.agrees,
             "records": [{k: _shown(val) for k, val in rec.items()} for rec in p.records]} for p in v.pages]


# -- the verbs -------------------------------------------------------------------------------------------------------------
def cmd_import(args, _app) -> int:
    home = data_home()
    try:
        r = _read_recipe(args.file)
        pages = _pages(args, home)
        order, v = _verdict(home, r, pages)
    except recipes.RecipeError as e:
        return _fail(args, str(e))
    if not v.ok:
        return _fail(args, "; ".join(v.refusals), extra={"pages": _pages_json(v), "line_bytes": v.line_bytes})
    r = r.with_provenance(pages=[p.sha256 for p in v.pages], agreement=v.agreement)
    out = recipes.apply(r, home=home, now=recipes._now(), write=args.yes)
    if out.error:
        return _fail(args, out.error, code=1)
    if out.refusals:
        return _fail(args, "; ".join(out.refusals))
    from .explorer.sandbox import MAX_HEADER
    rec = out.record or {}
    what = (f"version {r.version} for {order.id} on {r.site}, shape {r.shape}; request line up to {v.line_bytes:,} of "
            f"{MAX_HEADER:,} bytes; agreement {r.provenance['agreement']}")
    payload = {"ok": True, "verb": "import", "recipe": r.id, "file": f"{recipes.RECIPES_DIR}/{r.id}.json", "written": bool(rec),
               "change": rec.get("id"), "version": r.version, "line_bytes": v.line_bytes, "agreement": r.provenance["agreement"],
               "pages": _pages_json(v)}
    if rec:
        text = [f"import: wrote {recipes.RECIPES_DIR}/{r.id}.json ({what}; change #{rec['id']}; `ninshubur recipe undo` puts it back)"]
    else:
        text = [f"import: would write {recipes.RECIPES_DIR}/{r.id}.json ({what})", *_page_lines(v),
                "Nothing was written: run again with --yes to write it."]
    _say(args, payload, text)
    return 0 if rec else 2


def cmd_list(args, _app) -> int:
    good, bad = recipes.scan(data_home())
    rows = [{"id": r.id, "order": r.order, "site": r.site, "shape": r.shape, "version": r.version, "by": r.provenance["by"],
             "agreement": r.provenance["agreement"]} for r in good]
    text = [f"{x['id']}  {x['order']}  {x['site']}  {x['shape']}  v{x['version']}  by {x['by']}  agreement {x['agreement']}"
            for x in rows] or ["no recipes"]
    text += [f"{name}: not read ({why})" for name, why in bad.items()]
    _say(args, {"ok": True, "recipes": rows, "unreadable": bad}, text)
    return 0


def cmd_show(args, _app) -> int:
    try:
        r = recipes.load(data_home(), args.id)
    except recipes.RecipeError as e:
        return _fail(args, str(e))
    _say(args, {"ok": True, "recipe": r.to_data()}, [json.dumps(r.to_data(), ensure_ascii=False, indent=2)])
    return 0


def cmd_retire(args, _app) -> int:
    out = recipes.retire(args.id, home=data_home(), now=recipes._now(), write=args.yes)
    if out.error:
        return _fail(args, out.error, code=1)
    if out.refusals:
        return _fail(args, "; ".join(out.refusals))
    rec = out.record or {}
    payload = {"ok": True, "verb": "retire", "recipe": args.id, "written": bool(rec), "change": rec.get("id")}
    text = ([f"retire: {args.id} is retired (change #{rec['id']}; `ninshubur recipe undo` puts it back)"] if rec
            else [f"retire: would remove {recipes.RECIPES_DIR}/{args.id}.json (kept as a backup). Run again with --yes to retire it."])
    _say(args, payload, text)
    return 0 if rec else 2


def cmd_undo(args, _app) -> int:
    out = recipes.undo(args.change, home=data_home(), now=recipes._now(), write=args.yes)
    if out.error:
        return _fail(args, out.error, code=1)
    if out.refusals:
        return _fail(args, "; ".join(out.refusals))
    rec = out.record or {}
    name = out.path.name if out.path else ""
    payload = {"ok": True, "verb": "undo", "undoes": out.target, "file": name, "written": bool(rec), "change": rec.get("id")}
    text = ([f"undo: change #{out.target} is undone ({name} {'put back' if out.after else 'removed'}; change #{rec['id']})"] if rec
            else [f"undo: would undo change #{out.target} ({name} {'put back' if out.after else 'removed'}). "
                  "Run again with --yes to undo it."])
    _say(args, payload, text)
    return 0 if rec else 2


def cmd_check(args, _app) -> int:
    home = data_home()
    try:
        r = _read_recipe(args.file)
        _, v = _verdict(home, r, _pages(args, home))
    except recipes.RecipeError as e:
        return _fail(args, str(e))
    k, n = v.agreement
    payload = {"ok": v.ok, "recipe": r.id, "version": r.version, "line_bytes": v.line_bytes, "agreement": f"{k}/{n}",
               "refusals": v.refusals, "pages": _pages_json(v)}
    text = [f"check: {r.id} v{r.version} on {n} page{'s' if n != 1 else ''}; agreement {k}/{n}", *_page_lines(v),
            *(f"refused: {x}" for x in v.refusals)]
    _say(args, payload, text)
    return 0 if v.ok else 2


# -- the parser ------------------------------------------------------------------------------------------------------------
def add_commands(sub: argparse._SubParsersAction) -> argparse._SubParsersAction:
    g = sub.add_parser("recipe", help="recipes: where an order's fields sit on one site's pages without structured data",
                       description="A recipe is one data file (docs/design/recipes/SPEC.md). import, retire and undo change files "
                                   "under the data folder's recipes/, each with a backup and one audit line, only with --yes; "
                                   "list, show and check only read. Every verb takes --json.")
    v = g.add_subparsers(dest="recipe_cmd", required=True)

    def verb(name: str, fn, help_: str) -> argparse.ArgumentParser:
        p = v.add_parser(name, help=help_)
        p.add_argument("--json", action="store_true", help="the result as JSON")
        p.set_defaults(fn=fn, bare=True)
        return p

    def pages(p: argparse.ArgumentParser, *, required: bool) -> None:
        p.add_argument("--page", action="append", required=required, metavar="SAVED.html", help="a saved page to check it on")
        p.add_argument("--url", action="append", required=required, metavar="URL", help="the address that page was saved from")

    p = verb("import", cmd_import, "check a recipe against its order and saved pages, then store it")
    p.add_argument("file", metavar="FILE")
    pages(p, required=False)
    p.add_argument("--yes", action="store_true", help="needed: import writes")
    verb("list", cmd_list, "every stored recipe")
    p = verb("show", cmd_show, "one stored recipe")
    p.add_argument("id", metavar="ID")
    p = verb("retire", cmd_retire, "remove a stored recipe (kept as a backup)")
    p.add_argument("id", metavar="ID")
    p.add_argument("--yes", action="store_true", help="needed: retire writes")
    p = verb("undo", cmd_undo, "put back what the latest recipe change (or the change CHANGE) replaced")
    p.add_argument("change", nargs="?", type=int, metavar="CHANGE")
    p.add_argument("--yes", action="store_true", help="needed: undo writes")
    p = verb("check", cmd_check, "read saved pages with a recipe through the sandbox and print each field; writes nothing")
    p.add_argument("file", metavar="FILE")
    pages(p, required=True)
    return v
