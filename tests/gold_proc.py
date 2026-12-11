# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""One real process for the race tests in ``test_gold_races.py``: a ``gold build`` or a ``forget``, run through the real
command (``ninshubur.__main__.main``) on the data folder ``NINSHUBUR_HOME`` names. It asks nothing of the network: every
request goes to a fake transport, and time is a fake clock. The test orders two of these processes by files in a folder
it controls (``GATE``): a process makes a file when it reaches a point, and waits for a file before it goes on.

    python tests/gold_proc.py build SAMPLE OUT GATE [--hold-check | --hold-page] [--only SOURCE]...
    python tests/gold_proc.py forget NAME GATE

``--hold-check``: right after the build's forgotten-name check of a page, make ``GATE/checked`` and wait for ``GATE/go``
before the build goes on to save it. ``--hold-page``: make ``GATE/fetching`` when the first arXiv page is asked for, and
answer only once ``GATE/go`` exists. ``forget`` makes ``GATE/waiting`` each time it asks for the gold folder's lock.
Each process prints ``requests sent: N`` (the pages and robots.txt files it asked the fake transport for) at the end.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

WAIT_S = 120.0      # the longest a process waits for a file the test makes; reached only when the test itself has died


def wait_file(path: Path) -> None:
    deadline = time.monotonic() + WAIT_S
    while not path.exists():
        if time.monotonic() > deadline:
            sys.exit(f"gold_proc: {path} never appeared")
        time.sleep(0.01)


async def await_file(path: Path) -> None:
    deadline = time.monotonic() + WAIT_S
    while not path.exists():
        if time.monotonic() > deadline:
            raise RuntimeError(f"gold_proc: {path} never appeared")
        await asyncio.sleep(0.01)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("sample")
    b.add_argument("out")
    b.add_argument("gate")
    b.add_argument("--hold-check", action="store_true")
    b.add_argument("--hold-page", action="store_true")
    b.add_argument("--only", action="append", default=[])
    f = sub.add_parser("forget")
    f.add_argument("name")
    f.add_argument("gate")
    a = ap.parse_args(argv)

    from ninshubur.__main__ import main as cli
    from ninshubur.gold import build as B
    from ninshubur.gold import pages
    from tests.conftest import Seen, make_transport, public_resolver
    from tests.test_gold_build import HTML, Clock, routes_ok
    from tests.test_gold_pages import NAME

    gate = Path(a.gate)
    if a.cmd == "forget":
        real_locked = pages.locked

        def locked(*args, **kw):
            (gate / "waiting").touch()
            return real_locked(*args, **kw)
        pages.locked = locked
        return cli(["forget", "person", a.name, "--yes"])

    seen = Seen()
    first = {"/abs/2001.00001": {"body": f"<html><p>{NAME}</p></html>", **HTML}}
    routes = routes_ok({("arxiv.org", path): spec for path, spec in first.items()})
    if a.hold_page:
        spec = routes[("arxiv.org", "/abs/2001.00001")]

        async def held(request):
            import httpx
            (gate / "fetching").touch()
            await await_file(gate / "go")
            return httpx.Response(200, headers=spec["headers"], content=spec["body"].encode())
        routes[("arxiv.org", "/abs/2001.00001")] = lambda request: held(request)
    if a.hold_check:
        real_check = pages.shows_forgotten_name

        def check(forgotten, body):
            verdict = real_check(forgotten, body)
            (gate / "checked").touch()
            wait_file(gate / "go")
            return verdict
        pages.shows_forgotten_name = check

    clock = Clock()
    real_make = B.make_fetcher
    B.make_fetcher = lambda app, transport=None, **kw: real_make(app, transport=make_transport(routes, seen),
                                                                  resolve=public_resolver, sleep=clock.sleep, now=clock.now)
    args = ["gold", "build", "--sample", a.sample, "--out", a.out]
    for s in a.only:
        args += ["--only", s]
    try:
        return cli(args)
    finally:
        print(f"requests sent: {len(seen.calls)}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
