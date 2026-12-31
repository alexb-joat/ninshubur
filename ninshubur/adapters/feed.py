# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""RSS 2.0 and Atom 1.0 feeds a person lists in a source's ``params.feeds`` (Tier 2, public content).

The one adapter whose hosts come from the source's own config: exactly the hosts of the https URLs listed in
``params.feeds`` (at most ``MAX_FEEDS``), handed to the fetcher as its per-source allowlist through the same
``extra_hosts`` gate event sites use. A feed's content never adds a host: an entry that links elsewhere only
becomes a *candidate* (a host to consider admitting), never a fetch target. XML that declares a DOCTYPE or ENTITY
is refused before any parser runs (``parse/feedxml.py``) and goes down the quarantine path as a structure finding.
Only id, title, link, dates and a text summary are kept (schema ``feed_entry.v1``); no author or person field."""
from __future__ import annotations

import hashlib
import re
from html import unescape

from ..config import SourceConfig
from ..detectors import has_hidden_unicode
from ..items import DateRef, Item, apply_taint, item_uid
from ..parse.feedxml import read_feed
from ..policy import check_url, host_of, same_site
from ..schemas import _TAG, FIVE_YEARS, THREE_YEARS, Projection, get_schema, parse_when, plausible, project, sanitize_str
from .base import AdapterSpec, Fetched, FetchPlan, ParseResult, register

MAX_FEEDS = 5            # feed URLs per source: one source is one site or one reader's short list, not a crawl
MAX_CANDIDATES = 20      # distinct entry-link hosts offered per fetched feed
FEED_MAX_BYTES = 1_000_000
WORLDWIDE_ID = re.compile(r"(?:https?://|tag:|urn:)", re.I)  # an id no two feeds share, unless they list the same entry


def feed_urls(params: dict) -> tuple[list[str], list[str]]:
    """(usable feed URLs, problems in plain words). A usable URL is https, has no userinfo, no IP-literal host and no
    port other than 443; at most MAX_FEEDS are used, in the order listed; repeats are ignored."""
    raw = params.get("feeds")
    if raw is None:
        return [], ["params.feeds is missing: list the feed URLs, e.g. feeds: [https://blog.example.com/feed.xml]"]
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return [], [f"params.feeds must be a list of https URLs, not {type(raw).__name__}"]
    urls: list[str] = []
    problems: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            problems.append(f"feed {str(item)[:60]!r} is not a URL string")
            continue
        url = item.strip()
        why = {"url_not_https": "only https feeds are read", "url_scheme": "only https feeds are read",
               "url_userinfo": "a URL with a user name or password is refused", "url_ip_literal": "an IP address is not a feed host",
               "url_port": "only the default port 443 is read", "url_punycode": "internationalised (xn--) hosts are refused"}
        code = check_url(url)
        if code:
            problems.append(f"feed {url[:80]!r} refused: {why.get(code, code)}")
        elif url in urls:
            continue
        elif len(urls) >= MAX_FEEDS:
            problems.append(f"feed {url[:80]!r} ignored: at most {MAX_FEEDS} feeds per source")
        else:
            urls.append(url)
    return urls, problems


def newest(rows: list[dict], cap: int) -> tuple[list[dict], int]:
    """(at most ``cap`` rows, how many were left out): the newest by published or updated date, in the feed's own order
    among equal or missing dates. A feed that lists its whole archive is trimmed to its newest posts, not flagged: the
    schema's ``too_many_items`` would cost a harmless feed reputation on every new post until it was quarantined."""
    if len(rows) <= cap:
        return rows, 0
    def when(r: dict) -> float:
        ts = parse_when(r.get("published") or r.get("updated") or "")
        return ts if ts is not None else float("-inf")
    keep = sorted(range(len(rows)), key=lambda i: when(rows[i]), reverse=True)[:cap]
    return [rows[i] for i in sorted(keep)], len(rows) - cap


def apart(rows: list[dict]) -> list[dict]:
    """A guid that one feed gives to entries with different links tells none of them apart: each gets its link added."""
    links: dict[str, set[str]] = {}
    for r in rows:
        if r.get("id") and r.get("link"):
            links.setdefault(r["id"], set()).add(r["link"])
    return [{**r, "id": f"{r['id']} {r['link']}"} if r.get("link") and len(links.get(r.get("id"), ())) > 1 else r for r in rows]


def whole_ids(rows: list[dict]) -> list[dict]:
    """The rows with every id in a form the schema keeps whole. An id is what tells two entries apart, and the text
    sanitiser strips ``<...>`` and cuts at the field's cap, which made different guids one record. Such an id gets a hash
    of what the feed wrote; every other one is left as it is, so stored records keep theirs. The schema looks for hidden
    characters in what it is handed, and a replaced id has none left, so what the feed wrote is looked at here."""
    cap = int(get_schema("feed_entry.v1")["fields"]["id"]["max"])
    out = []
    for row in rows:
        raw = row.get("id")
        if raw is not None:
            clean = sanitize_str(raw, len(raw) * 4) or ""
            if len(clean) > cap or not clean or _TAG.search(unescape(raw)):
                mark = "#" + hashlib.sha256(raw.encode()).hexdigest()[:32]
                row = {**row, "id": clean[:cap - len(mark)].rstrip() + mark}
                if has_hidden_unicode(raw):
                    row["_pretaint"] = [("high", "hidden_unicode")]
        out.append(row)
    return out


def without_implausible_dates(rows: list[dict], now: float) -> tuple[list[dict], int]:
    """(rows, entries left out). A readable date more than 5 years back or 3 years ahead is dropped before the schema
    sees it, so a quiet blog's old posts are not counted as broken fields (``schema_drift``, H4); an entry left with
    no date at all is left out rather than stored as if it were new. A date nobody can read still reaches the schema
    and counts against it."""
    kept: list[dict] = []
    left_out = 0
    for row in rows:
        row = dict(row)
        dropped = False
        for key in ("published", "updated"):
            ts = parse_when(row[key]) if key in row else None
            if ts is not None and not plausible(ts, now):
                del row[key]
                dropped = True
        if dropped and "published" not in row and "updated" not in row:
            left_out += 1
            continue
        kept.append(row)
    return kept, left_out


@register
class Feed:
    spec = AdapterSpec(
        name="feed", kind="news", hosts=frozenset(), schema="feed_entry.v1", schemas=("feed_entry.v1",),
        expected_content_type="application/rss+xml|application/atom+xml",
        base_interval_s=3 * 3600, max_interval_s=24 * 3600, default_tier=2, legal_basis="public_business_info",
        min_delay_s=2.0,
        questions=("What did the sites I follow publish since I last looked?",),
    )

    # -- hosts: only the ones the person wrote into this source's params ----------------------------------------
    def source_hosts(self, src: SourceConfig) -> frozenset[str]:
        return frozenset(host_of(u) for u in feed_urls(src.params)[0])

    def plan_problems(self, src: SourceConfig) -> list[str]:
        return feed_urls(src.params)[1]

    def plan(self, src: SourceConfig, state: dict, now: float) -> list[FetchPlan]:
        return [FetchPlan(url=u, key=f"feed:{host_of(u)}:{hashlib.sha256(u.encode()).hexdigest()[:12]}", purpose=f"feed of {host_of(u)}",
                          max_bytes=FEED_MAX_BYTES)
                for u in feed_urls(src.params)[0]]

    def parse(self, src: SourceConfig, fetched: Fetched, now: float) -> ParseResult:
        feed_host = host_of(fetched.plan.url)
        read = read_feed(fetched.body, fetched.plan.max_bytes, fetched.final_url or fetched.plan.url)  # relative links: after redirects
        if read.findings:
            p = Projection()
            p.findings.extend(read.findings)
            return ParseResult(projection=p)
        schema = get_schema("feed_entry.v1")
        rows, left_out = without_implausible_dates(apart(read.rows), now)
        rows, trimmed = newest(rows, int(schema["max_items"]))
        whole = whole_ids(rows)
        cap = int(schema["fields"]["id"]["max"])
        # The id an earlier version stored for one that is written another way now: it cut the text and left out ``<...>``
        was = {sanitize_str(w["id"], cap): sanitize_str(r["id"], cap) for r, w in zip(rows, whole, strict=True) if w is not r}
        proj = project(whole, schema, now, allowlisted_hosts=(feed_host,))
        # A title of markup or invisible characters only comes out empty: nothing to show. One with a high finding goes on,
        # so that it is recorded and dropped like every hostile entry.
        titled = [r for r in proj.rows if r["title"] or r["_severity"] == "high"]
        proj.dropped_rows += len(proj.rows) - len(titled)
        proj.rows = titled
        res = ParseResult(projection=proj)
        if trimmed:
            res.notes.append(f"{trimmed} older {'entry' if trimmed == 1 else 'entries'} of {feed_host} left out: "
                             f"a feed read keeps its newest {schema['max_items']}")
        if left_out:
            res.notes.append(f"{left_out} {'entry' if left_out == 1 else 'entries'} of {feed_host} dated more than "
                             f"{FIVE_YEARS / 31_557_600:.0f} years back or {THREE_YEARS / 31_557_600:.0f} ahead left out")
        if proj.dropped_rows:
            res.notes.append(f"{proj.dropped_rows} {'entry' if proj.dropped_rows == 1 else 'entries'} of {feed_host} left out: "
                             f"{'its' if proj.dropped_rows == 1 else 'their'} title, link or id is missing, not readable or only markup")
        seen: set[str] = set()
        several = len(feed_urls(src.params)[0]) > 1
        for row in proj.rows:
            at = row.get("published") or row.get("updated")
            # "1", "2", "3" are only an entry's own within its feed: beside other feeds the id says which one. ``entry`` is the
            # id without the feed, by which ingest finds an entry stored before, or listed by two of the feeds.
            uid = plain = item_uid(src.name, row["id"])
            own = not WORLDWIDE_ID.match(row["id"])
            if own and several:
                uid = item_uid(src.name, f"{fetched.plan.url}|{row['id']}")
            old = was.get(row["id"])
            item = Item(
                uid=uid, source=src.name, kind="news", title=row["title"], url=row["link"],
                text=row.get("summary", ""), published_at=at, dates=[DateRef("posted", at)] if at else [],
                attrs={"feed_host": feed_host, "updated_at": row.get("updated")} | ({"entry": plain} if own or old is not None else {}),
                legal_basis=src.legal_basis,
                was=None if old is None else item_uid(src.name, old),
            )
            apply_taint(item, row)
            res.items.append(item)
            h = host_of(row["link"])
            if h and not item.tainted and not same_site(h, feed_host) and h not in seen and len(seen) < MAX_CANDIDATES:
                seen.add(h)
                res.candidates.append((h, row["link"], "linked from a feed entry"))  # offered to the person, never fetched
        return res
