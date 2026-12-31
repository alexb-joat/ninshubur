# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What a reader takes from a page, so that "changed" can mean "the reader would see something else".

Only for the HTML adapters the daemon reads. Each view is made from what that adapter's own parser gets: whatever the
parser cannot see cannot change what it makes of the page. Anything doubtful returns None, and the caller then compares
the bytes, which is the side that reads once too often rather than once too few. Feeds, JSON and text are compared by
their bytes. Kept out of the adapter modules on purpose: a change here does not make every stored answer count as unread.
"""
from __future__ import annotations

import json
import re

from .parse.htmltree import iter_nodes, parse_html

_WS = re.compile(r"\s+")


def _event_site(body: bytes) -> list | None:
    """The parsed tree, whole: tags, the attributes the parser keeps, texts in page order, and the JSON-LD blocks."""
    doc = parse_html(body)
    if doc.limited:  # the parser stopped early: what it dropped is not known to be the same
        return None
    nodes = []
    for n in iter_nodes(doc.root):
        if n.tag == "meta" and "itemprop" not in n.attrs:
            continue  # read by no layer of the parser (only microdata reads a meta): request ids, tokens, render times
        texts = [(at, _WS.sub(" ", t)) for at, t in zip(n.text_at, n.texts, strict=True) if t.strip()]
        nodes.append((n.depth, n.tag, sorted(n.attrs.items()), texts))
    return [nodes, doc.ld_blocks]


def _google_careers(body: bytes) -> list | None:
    """The job rows: they come from a script's data, so the visible page says nothing about them."""
    from .adapters.google_careers import rows_of
    rows, _ = rows_of(body.decode("utf-8"))
    return rows


VIEWS = {"event_sites": _event_site, "google_careers": _google_careers}


def view_of(adapter: str, body: bytes) -> bytes | None:
    """The bytes to compare for this adapter's answer, or None to compare the answer itself."""
    make = VIEWS.get(adapter)
    if make is None:
        return None
    try:
        view = make(body)
        return None if view is None else json.dumps(view, sort_keys=True).encode("ascii")
    except Exception:  # noqa: BLE001 - a page this cannot view is compared by its bytes
        return None
