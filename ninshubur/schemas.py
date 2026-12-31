# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Schema registry and projection: the only way payload data becomes stored data.

``project(data, schema, now)`` keeps **only** declared fields, validates and sanitises each
value, taint-scans text, and reports violations. Undeclared fields never leave this function.
"""
from __future__ import annotations

import html
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

from . import detectors, money
from .live import FIELD_EVENTS_MAX, HUB, taint_detail
from .policy import check_url

FIVE_YEARS = 5 * 365.25 * 86400
THREE_YEARS = 3 * 365.25 * 86400

# ---------------------------------------------------------------------------------------------
# Registry. One entry per adapter version. ``root`` is a dotted path to the list of records
# (omit for a top-level list; a dict at the root is treated as a single record). ``path`` on a
# field reads a nested value. Nothing outside ``fields`` is ever read into a row.
# ---------------------------------------------------------------------------------------------
# A Workday posting path: /job/ then segments of URL-safe characters, none of them only dots or %2e (no "." or ".." step).
_WD_SEG = r"(?!(?:\.|%2[eE])+(?:/|$))[A-Za-z0-9_.~%+-]+"
_WD_PATH = rf"^/job/{_WD_SEG}(?:/{_WD_SEG})*$"
SCHEMAS: dict[str, dict] = {
    "provider_model.v1": {
        "max_items": 200,
        "required": ["provider", "model_id", "page"],
        "fields": {
            "provider": {"type": "enum", "values": ["anthropic", "openai"]},
            "model_id": {"type": "str", "max": 64, "pattern": r"^[a-z0-9][a-z0-9.-]{1,60}$"},
            "page": {"type": "str", "max": 40, "pattern": r"^[a-z-]+$"},
            "name": {"type": "str", "max": 80, "text": True},
            "input_per_mtok": {"type": "float", "min": 0, "max": 10_000},
            "output_per_mtok": {"type": "float", "min": 0, "max": 10_000},
            "long_context_threshold": {"type": "int", "min": 1_000, "max": 100_000_000},
            "long_context_input": {"type": "float", "min": 0, "max": 10_000},
            "long_context_output": {"type": "float", "min": 0, "max": 10_000},
            "context": {"type": "int", "min": 1_000, "max": 100_000_000},
            "max_output": {"type": "int", "min": 100, "max": 100_000_000},
            "status": {"type": "enum", "values": ["active", "legacy", "deprecated", "retired"]},
            "retires_at": {"type": "str", "max": 60},
            "deprecated_at": {"type": "str", "max": 60},
            "efforts": {"type": "list_str", "max": 12, "max_items": 8},
            "default_effort": {"type": "str", "max": 12, "pattern": r"^[a-z]+$"},
        },
    },
    "confs_tech.v1": {
        "max_items": 500,
        "required": ["name", "url", "startDate"],
        "fields": {
            "name": {"type": "str", "max": 200, "text": True},
            "url": {"type": "url"},
            "startDate": {"type": "date"},
            "endDate": {"type": "date"},
            "city": {"type": "str", "max": 80},
            "country": {"type": "str", "max": 80},
            "cfpUrl": {"type": "url"},
            "cfpEndDate": {"type": "date"},
            "online": {"type": "bool"},
        },
    },
    "hn_story.v1": {
        "root": "hits",
        "max_items": 200,
        "required": ["objectID", "title", "created_at"],
        "fields": {
            "objectID": {"type": "str", "max": 20, "pattern": r"^\d+$"},
            "title": {"type": "str", "max": 300, "text": True},
            "url": {"type": "url"},
            "author": {"type": "str", "max": 40},
            "created_at": {"type": "datetime"},
            "points": {"type": "int", "min": 0, "max": 1_000_000},
            "num_comments": {"type": "int", "min": 0, "max": 1_000_000},
        },
    },
    "hn_comment.v1": {
        "root": "hits",
        "max_items": 200,
        "required": ["objectID", "created_at"],
        "fields": {
            "objectID": {"type": "str", "max": 20, "pattern": r"^\d+$"},
            "story_id": {"type": "int", "min": 1, "max": 10**10},
            "author": {"type": "str", "max": 40},
            "created_at": {"type": "datetime"},
            "comment_text": {"type": "str", "max": 4000, "text": True},
        },
    },
    "greenhouse_jobs.v1": {
        "root": "jobs",
        "max_items": 2000,
        "required": ["id", "title", "absolute_url"],
        "fields": {
            "id": {"type": "int", "min": 1, "max": 10**12},
            "title": {"type": "str", "max": 200, "text": True},
            "updated_at": {"type": "datetime"},
            "first_published": {"type": "datetime"},
            "location": {"type": "str", "max": 120, "path": "location.name"},
            "absolute_url": {"type": "url"},
        },
    },
    # Ashby's public job posting API. `id` is in every live answer but not in Ashby's field list; the
    # descriptions (descriptionHtml, descriptionPlain) and the address are not declared, so never stored.
    # Workplace and employment types are short words, not enums, so a new value from Ashby is kept, not invalid.
    "ashby_jobs.v1": {
        "root": "jobs",
        "max_items": 2000,
        "required": ["id", "title", "jobUrl"],
        "fields": {
            "id": {"type": "str", "max": 36, "pattern": r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"},
            "title": {"type": "str", "max": 200, "text": True},
            "publishedAt": {"type": "datetime"},
            "location": {"type": "str", "max": 120},
            # the other places the job is open in; of each only the name, never the address (up to 32 seen, 22 Dec 2026)
            "secondaryLocations": {"type": "list_str", "max": 120, "max_items": 40, "path": "secondaryLocations[].location"},
            "department": {"type": "str", "max": 120, "text": True},
            "workplaceType": {"type": "str", "max": 20, "pattern": r"^[A-Za-z]{1,20}$"},
            "employmentType": {"type": "str", "max": 20, "pattern": r"^[A-Za-z]{1,20}$"},
            "isRemote": {"type": "bool"},
            "isListed": {"type": "bool"},
            "jobUrl": {"type": "url"},
        },
    },
    # Lever's public postings API (github.com/lever/postings-api), a top-level list. `createdAt` is in every live
    # answer (epoch milliseconds, checked 18 Nov 2026) but not in Lever's field list; it is when the posting was
    # created, the nearest thing Lever gives to a posted date. The descriptions, lists, salary and apply link
    # are not declared, so never stored. Workplace type is a short word, not an enum, so a new value is kept.
    "lever_postings.v1": {
        "max_items": 2000,
        "required": ["id", "text", "hostedUrl"],
        "fields": {
            "id": {"type": "str", "max": 36, "pattern": r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"},
            "text": {"type": "str", "max": 200, "text": True},
            "createdAt": {"type": "datetime"},
            "location": {"type": "str", "max": 120, "path": "categories.location"},
            "allLocations": {"type": "list_str", "max": 120, "max_items": 40, "path": "categories.allLocations"},
            "department": {"type": "str", "max": 120, "text": True, "path": "categories.department"},
            "team": {"type": "str", "max": 120, "text": True, "path": "categories.team"},
            "commitment": {"type": "str", "max": 80, "text": True, "path": "categories.commitment"},
            "workplaceType": {"type": "str", "max": 20, "pattern": r"^[A-Za-z-]{1,20}$"},
            "country": {"type": "str", "max": 2, "pattern": r"^[A-Z]{2}$"},
            "hostedUrl": {"type": "url"},
        },
    },
    # A Workday careers site's job search (`/wday/cxs/{tenant}/{site}/jobs`, adapter workday), one page of 20. `postedOn` is
    # relative text ("Posted 3 Days Ago"); the adapter turns the exact forms into a day and drops "30+ Days Ago".
    # Facets, the requisition list and anything else in the answer are not declared, so never stored.
    "workday_postings.v1": {
        "root": "jobPostings",
        "max_items": 20,
        "required": ["title", "externalPath"],
        "fields": {
            "title": {"type": "str", "max": 200, "text": True},
            "externalPath": {"type": "str", "max": 300, "pattern": _WD_PATH},
            "locationsText": {"type": "str", "max": 120, "text": True},
            "postedOn": {"type": "str", "max": 40, "pattern": r"^Posted [A-Za-z0-9+ ]{1,30}$"},
            "bulletFields": {"type": "list_str", "max": 40, "max_items": 3},
        },
    },
    # An Eightfold careers site's position search (`/api/pcsx/search`, adapter eightfold): `data.positions` of one page.
    # `postedTs` is epoch seconds. The position link is a path on the site's own host, so only that shape is kept.
    # Scores, facets and filter definitions in the answer are not declared, so never stored.
    "eightfold_positions.v1": {
        "root": "data.positions",
        "max_items": 100,
        "required": ["id", "name", "positionUrl"],
        "fields": {
            "id": {"type": "str", "max": 20, "pattern": r"^[0-9]{1,20}$"},
            "name": {"type": "str", "max": 200, "text": True},
            "locations": {"type": "list_str", "max": 120, "max_items": 10},
            "postedTs": {"type": "datetime"},
            "positionUrl": {"type": "str", "max": 80, "pattern": r"^/careers/job/[0-9]{1,20}$"},
            "department": {"type": "str", "max": 120, "text": True},
            "displayJobId": {"type": "str", "max": 40, "pattern": r"^[A-Za-z0-9_-]{1,40}$"},
            "workLocationOption": {"type": "str", "max": 20, "pattern": r"^[A-Za-z_-]{1,20}$"},
        },
    },
    # A Phenom careers site's job list (`/api/jobs`, adapter phenom): `jobs[].data` of one page of 100. `posted_date` is ISO 8601.
    # The description is the one HTML field kept: reduced to text and cut at 2000 characters. Coordinates, ATS codes,
    # salary tags, the apply link, logos and the rest of `data` are not declared, so never stored.
    "phenom_jobs.v1": {
        "root": "jobs",
        "max_items": 100,
        "required": ["slug", "title"],
        "fields": {
            "slug": {"type": "str", "max": 64, "pattern": r"^[A-Za-z0-9_-]{1,64}$", "path": "data.slug"},
            "req_id": {"type": "str", "max": 40, "pattern": r"^[A-Za-z0-9_-]{1,40}$", "path": "data.req_id"},
            "title": {"type": "str", "max": 200, "text": True, "path": "data.title"},
            "full_location": {"type": "str", "max": 120, "text": True, "path": "data.full_location"},
            "posted_date": {"type": "datetime", "path": "data.posted_date"},
            "description": {"type": "str", "max": 2000, "text": True, "path": "data.description"},
        },
    },
    # Atlassian's careers listings (`/endpoint/careers/listings`, adapter atlassian): one top-level list of every open role
    # (202 on 13 Dec 2026), so the cap sits well above it; the adapter hands over at most `max_items` and says how many it left.
    # The listing gives no posted date, only an update time, which is not declared. `overview` is HTML, reduced to text and cut
    # at 2000 characters. Responsibilities, qualifications (pay text included), the portal block and the apply link are not
    # declared, so never stored.
    "atlassian_listings.v1": {
        "max_items": 400,
        "required": ["id", "title"],
        "fields": {
            "id": {"type": "int", "min": 1, "max": 10**9, "whole": True},
            "title": {"type": "str", "max": 200, "text": True},
            "locations": {"type": "list_str", "max": 120, "max_items": 10},
            "category": {"type": "str", "max": 80, "text": True},
            "overview": {"type": "str", "max": 2000, "text": True},
        },
    },
    # One row of Google's careers results page (adapter google_careers). The page carries its rows as arrays inside the
    # `AF_initDataCallback({key: 'ds:1', ...})` block; the adapter names three positions of each (0 id, 1 title, 9 places)
    # and hands them over as these fields. Every other position (descriptions, apply link, timestamps) is never read.
    # One page is 20 rows (13 Dec 2026); the cap leaves room for a change of page size without ever reading a second page.
    "google_careers.v1": {
        "max_items": 50,
        "required": ["id", "title"],
        "fields": {
            "id": {"type": "str", "max": 24, "pattern": r"^[0-9]{1,24}$"},
            "title": {"type": "str", "max": 200, "text": True},
            "places": {"type": "list_str", "max": 120, "max_items": 10},
        },
    },
    # A model's reply to `ninshubur qualify`. Not a crawled payload, but untrusted text all the same, so it
    # goes through the same projection: only these three fields are read and the reason is taint-scanned.
    "llm_qualify.v1": {
        "max_items": 1,
        "required": ["label", "evidence"],
        "fields": {
            "label": {"type": "str", "max": 24, "pattern": r"^[a-z][a-z0-9_-]{0,23}$"},
            "evidence": {"type": "list_str", "max_items": 12, "max": 6},
            "reason": {"type": "str", "max": 300, "text": True},
        },
    },
    # The same reply from `ninshubur qualify --rank`, which also gives fit. fit is not required here, so a reply
    # without a usable one still parses and the qualifier names the fault (bad_fit) instead of bad_shape.
    "llm_qualify_rank.v1": {
        "max_items": 1,
        "required": ["label", "evidence"],
        "fields": {
            "label": {"type": "str", "max": 24, "pattern": r"^[a-z][a-z0-9_-]{0,23}$"},
            "fit": {"type": "int", "min": 0, "max": 100, "whole": True},  # 64.9 is refused, not cut to 64
            "evidence": {"type": "list_str", "max_items": 12, "max": 6},
            "reason": {"type": "str", "max": 300, "text": True},
        },
    },
    "statuspage_summary.v1": {
        "root": "incidents",
        "max_items": 100,
        "required": ["id", "name", "status"],
        "fields": {
            "id": {"type": "str", "max": 40, "pattern": r"^[A-Za-z0-9_-]+$"},
            "name": {"type": "str", "max": 200, "text": True},
            "status": {"type": "enum", "values": ["investigating", "identified", "monitoring", "resolved", "postmortem",
                                                  "scheduled", "in_progress", "verifying", "completed"]},
            "impact": {"type": "enum", "values": ["none", "minor", "major", "critical", "maintenance"]},
            "created_at": {"type": "datetime"},
            "updated_at": {"type": "datetime"},
            "resolved_at": {"type": "datetime"},
            "shortlink": {"type": "url"},
        },
    },
    "statuspage_components.v1": {
        "root": "components",
        "max_items": 200,
        "required": ["id", "name", "status"],
        "fields": {
            "id": {"type": "str", "max": 40, "pattern": r"^[A-Za-z0-9_-]+$"},
            "name": {"type": "str", "max": 120, "text": True},
            "status": {"type": "enum", "values": ["operational", "degraded_performance", "partial_outage",
                                                  "major_outage", "under_maintenance"]},
            "updated_at": {"type": "datetime"},
        },
    },
    # A US drug label from openFDA (adapter openfda, which joins openFDA's lists of texts into one text per field, so each is
    # scanned). The day stays text, YYYYMMDD, and the adapter reads it: a label in force can be older than ``plausible`` allows a
    # date to be. No company, person or package text is declared.
    "fda_label.v1": {
        "root": "results",
        "max_items": 1,
        "required": ["set_id"],
        "fields": {
            "set_id": {"type": "str", "max": 36, "pattern": r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z"},
            "effective_time": {"type": "str", "max": 8, "pattern": r"^\d{8}\Z"},
            "brand_names": {"type": "str", "max": 300, "text": True},
            "generic_names": {"type": "str", "max": 300, "text": True},
            "active_ingredients": {"type": "str", "max": 600, "text": True},
            "drug_interactions": {"type": "str", "max": 10000, "text": True},
            "contraindications": {"type": "str", "max": 10000, "text": True},
            "boxed_warning": {"type": "str", "max": 10000, "text": True},
        },
    },
    "fda_recall.v1": {
        "root": "results",
        "max_items": 100,
        "required": ["recall_number", "product_description"],
        "fields": {
            "recall_number": {"type": "str", "max": 40, "pattern": r"^[A-Z0-9-]{3,40}\Z"},
            "report_date": {"type": "str", "max": 8, "pattern": r"^\d{8}\Z"},
            "classification": {"type": "enum", "values": ["Class I", "Class II", "Class III", "Not Yet Classified"]},
            "product_description": {"type": "str", "max": 1000, "text": True},
            "reason_for_recall": {"type": "str", "max": 1000, "text": True},
        },
    },
    # One entry of an RSS 2.0 or Atom 1.0 feed (adapter feed, rows built by parse/feedxml.py). No author or any person
    # field is declared. max_items 100 equals statuspage_summary.v1, the lowest cap of the list-shaped
    # schemas (hn_story.v1 and lever are 200 and up). The adapter hands over only a feed's newest 100 entries (feed.newest),
    # so a feed that lists its archive is trimmed, not flagged. The link must be
    # https (the url type): an entry that only offers an http link has no link and is dropped.
    "feed_entry.v1": {
        "max_items": 100,
        "required": ["id", "title", "link"],
        "fields": {
            "id": {"type": "str", "max": 300},
            "title": {"type": "str", "max": 200, "text": True},
            "link": {"type": "url"},
            "published": {"type": "datetime"},
            "updated": {"type": "datetime"},
            "summary": {"type": "str", "max": 500, "text": True},
        },
    },
    # The page address a page source (adapters/gold_pages.py) was shown by the admission probe: the one declared field.
    # The page's own text is never read into a record.
    "gold_page.v1": {
        "max_items": 1,
        "required": ["url"],
        "fields": {"url": {"type": "url"}},
    },
    # People and organisations extracted from event web pages (adapter event_sites). Names obey NAME_RULE;
    # the handle may only be a LinkedIn profile URL, stored as text and never fetched.
    "event_person.v1": {
        "max_items": 300,
        "required": ["name", "role"],
        "fields": {
            "name": {"type": "str", "max": 60, "text": True, "pattern": r"^(?!.*(\d|@|https?:))[^\W\d_][\w'’.-]*(?: [^\W\d_][\w'’.-]*){1,4}$"},
            "title": {"type": "str", "max": 120, "text": True},
            "company": {"type": "str", "max": 120, "text": True},
            "talk": {"type": "str", "max": 200, "text": True},
            "handle": {"type": "url", "hosts": ["linkedin.com", "www.linkedin.com"], "path_prefix": "/in/"},
            "role": {"type": "enum", "values": ["speaker", "host", "panelist"]},
            "layer": {"type": "enum", "values": ["jsonld", "microdata", "cards"]},
        },
    },
    "event_org.v1": {
        "max_items": 300,
        "required": ["name", "role"],
        "fields": {
            "name": {"type": "str", "max": 120, "text": True},
            "domain": {"type": "host"},
            "role": {"type": "enum", "values": ["sponsor", "exhibitor", "partner", "organizer"]},
            "tier_text": {"type": "str", "max": 40},
            "layer": {"type": "enum", "values": ["jsonld", "microdata", "cards", "section"]},
        },
    },
}


class SchemaError(Exception):
    pass


def get_schema(schema_id: str) -> dict:
    try:
        s = SCHEMAS[schema_id]
    except KeyError:
        raise SchemaError(f"unknown schema {schema_id!r}") from None
    validate_schema(schema_id, s)
    return s


_TYPES = {"str", "date", "datetime", "int", "float", "money", "bool", "enum", "url", "host", "list_str"}

# What an order (orders.py) may ask of one of its fields. A field that gives no size gets the default; one that asks for
# more than the limit is refused when the order is loaded, so a long string or list can never get through by being declared.
ORDER_LIMITS = {"str_default": 200, "str_max": 500, "list_default": 10, "list_max": 20, "item_default": 100, "item_max": 200,
                "enum_values": 20, "enum_value_len": 40}


def validate_schema(schema_id: str, s: dict) -> None:
    if not isinstance(s.get("fields"), dict) or not s["fields"]:
        raise SchemaError(f"{schema_id}: no fields")
    for name, spec in s["fields"].items():
        if spec.get("type") not in _TYPES:
            raise SchemaError(f"{schema_id}.{name}: bad type {spec.get('type')!r}")
        if spec["type"] == "enum" and not spec.get("values"):
            raise SchemaError(f"{schema_id}.{name}: enum without values")
    for r in s.get("required", []):
        if r not in s["fields"]:
            raise SchemaError(f"{schema_id}: required field {r!r} not declared")


ORDER_ID = re.compile(r"^[a-z][a-z0-9-]{2,39}\Z")


def order_schema_id(order_id: str) -> str:
    return f"order.{order_id}.v1"


def order_schema(fields: dict[str, dict]) -> dict:
    """The schema of an order's records, from the order's fields as ``orders.parse`` checked them. The projection then
    keeps only these fields: a string is cut to its ``max`` (default 200, never above 500), a list to ``max_items`` items
    (default 10, never above 20) of at most ``max`` characters (default 100), and a record without a required field is
    dropped. One record at the root (``max_items`` 1). A date may be of any year (``any_date``): ``plausible``, five years back to
    three ahead, is about when a feed or a job board posts, and says nothing about an order's topic."""
    lim = ORDER_LIMITS
    out: dict[str, dict] = {}
    for name, spec in fields.items():
        t = spec["type"]
        if t == "str":
            out[name] = {"type": "str", "max": min(int(spec.get("max", lim["str_default"])), lim["str_max"]), "text": True}
        elif t == "list_str":
            out[name] = {"type": "list_str", "max": min(int(spec.get("max", lim["item_default"])), lim["item_max"]),
                         "max_items": min(int(spec.get("max_items", lim["list_default"])), lim["list_max"])}
        elif t == "enum":
            out[name] = {"type": "enum", "values": list(spec.get("values") or [])}
        else:
            out[name] = {"type": t}
    return {"max_items": 1, "any_date": True, "required": [n for n, spec in fields.items() if spec.get("required")], "fields": out}


def register_order(order_id: str, fields: dict[str, dict]) -> str:
    """Register ``order.<id>.v1`` from an order's fields and return its id. Only a name of the form ``order.<id>.v1`` is
    ever written, so an order can't replace the schema of an adapter. Raises SchemaError."""
    if not isinstance(order_id, str) or not ORDER_ID.match(order_id):
        raise SchemaError(f"order id {order_id!r} is not a valid order id")
    sid = order_schema_id(order_id)
    schema = order_schema(fields)
    validate_schema(sid, schema)
    SCHEMAS[sid] = schema
    return sid


def unregister_order(order_id: str) -> None:
    """Take an order's schema out of the registry (nothing happens if it was not there)."""
    if isinstance(order_id, str) and ORDER_ID.match(order_id):
        SCHEMAS.pop(order_schema_id(order_id), None)


def check_registry() -> list[str]:
    """Return the ids of every schema that loads; raise SchemaError on the first bad one."""
    for k, v in SCHEMAS.items():
        validate_schema(k, v)
    return sorted(SCHEMAS)


# --- sanitisers --------------------------------------------------------------------------------
_TAG = re.compile(r"<[^>]{0,500}>")
_WS = re.compile(r"\s+")
_CODE = re.compile(r"[a-z0-9_]{1,40}")   # the shape of a detector code


def _strip_hidden(text: str) -> str:
    return detectors.strip_invisible(text)


def _encodable(text: str) -> bool:
    """False for a lone surrogate (a \\ud800 escape is legal JSON), which no database or file can take."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def sanitize_str(value: Any, max_len: int = 1000) -> str | None:
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        return None
    if not _encodable(value):
        return None
    value = unicodedata.normalize("NFC", value)
    value = _TAG.sub(" ", value)
    value = html.unescape(value)
    value = _TAG.sub(" ", value)  # entities may have decoded into tags
    value = _strip_hidden(value)
    value = _WS.sub(" ", value).strip()
    if len(value) > max_len:
        value = value[:max_len].rstrip()
    return value


_MONTH_D_Y = re.compile(r"^(?P<m>[A-Za-z]{3,9})\.?\s+(?P<d>\d{1,2}),?\s+(?P<y>\d{4})$")
_MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
     "November", "December"], 1)}
_WEEK_ONLY = re.compile(r"\d{4}-?W\d\d(?!-?\d)", re.ASCII)


_END_OF_DAY = re.compile(r"^(\d{4}-?(?:\d\d-?\d\d|W\d\d-?\d)[Tt ])24((?::?00){0,2}(?:[.,]0+)?(?:Z|[+-][\d:.]+)?)$")


def _iso_or_mail(s: str) -> datetime | None:
    """ISO 8601 or RFC 2822 text as a datetime, without a zone when the text names none. 24:00 is the next day's midnight, as
    Python itself reads it since 3.14."""
    late = _END_OF_DAY.match(s)
    try:
        d = datetime.fromisoformat((f"{late[1]}00{late[2]}" if late else s).replace("Z", "+00:00"))
        return d + timedelta(days=1) if late else d
    except (ValueError, OverflowError):
        pass
    try:
        return parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError, OverflowError):  # OverflowError: a year or offset of twenty digits
        return None


def written_zone(value: Any) -> int | None:
    """The offset from UTC, in seconds, that a text ``parse_when`` reads names (0 for ``Z``), or None when it names none."""
    d = _iso_or_mail(value.strip()) if isinstance(value, str) and len(value) <= 64 else None
    offset = d.utcoffset() if d is not None else None
    return None if offset is None else int(offset.total_seconds())


def parse_when(value: Any) -> float | None:
    """Strict: ISO 8601, RFC 2822, ``Month D, YYYY``. Returns a UTC epoch or None. Never guesses."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            v = float(value)
        except OverflowError:  # a JSON integer may have hundreds of digits
            return None
        if v > 1e12:  # milliseconds
            v /= 1000.0
        return v if 0 < v < 4e9 else None
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s or len(s) > 64:
        return None
    if _WEEK_ONLY.match(s):  # Python reads an ISO week as its Monday; a week is no day
        return None
    d = _iso_or_mail(s)
    if d is not None:
        try:
            return d.replace(tzinfo=d.tzinfo or UTC).timestamp()
        except (ValueError, OverflowError):
            pass
    m = _MONTH_D_Y.match(s)
    if m:
        month = _MONTH_WORDS.get(m.group("m").lower())  # the word or its usual short form: "Market 12, 2026" names no day
        if month:
            try:
                return datetime(int(m.group("y")), month, int(m.group("d")), tzinfo=UTC).timestamp()
            except ValueError:
                return None
    return None


_CLOCK = r"(?:(?:,\s*|\s+)\d{1,2}:\d{2}(?::\d{2})?(?:\s*(?:Z|[A-Z]{3,4}|[+-]\d{2}:?\d{2}))?)?"   # a time after the day, not read here
_DAY_FORMS = tuple(re.compile(rf"(?:[A-Za-z]{{3,9}}\.?,?\s+)?{form}{_CLOCK}", re.ASCII) for form in (
    r"(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?P<m>[A-Za-z]{3,9})\.?,?\s+(?P<y>\d{4})",      # 4 May 2024, Sat, 04 May 2024 10:30:00 +0100
    r"(?P<m>[A-Za-z]{3,9})\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<y>\d{4})"))    # May 4, 2024
_ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ].+)?|\d{8}(?:T.+)?", re.ASCII)
_YEAR_FIRST = re.compile(r"(?P<y>\d{4})([/.])(?P<m>\d{1,2})\2(?P<d>\d{1,2})", re.ASCII)
_MONTH_WORDS = {**_MONTHS, **{m[:3]: i for m, i in _MONTHS.items()}, "sept": 9}
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def written_day(value: Any) -> str | None:
    """The calendar day a text names, as ``YYYY-MM-DD``, or None. It is the day as written: a time and its offset after it never move
    it to the day before or after (``2024-05-04T23:30-05:00`` is 2024-05-04). Read are the ISO form, the year first with slashes or
    dots, and a day with its month in English words, the full word or its usual short form (``4 May 2024``, ``Sat, 04 May 2024
    10:30:00 GMT``, ``May 4th, 2024``). Never guessed, so None: a month and a year, a year alone, a week, ``04/05/2024`` (April or
    May), a day the calendar does not have, and any other text."""
    if not isinstance(value, str) or not value.strip() or len(value) > 64:
        return None
    s = value.strip()
    try:
        if _ISO_DAY.fullmatch(s):
            return datetime.fromisoformat(s.replace("Z", "+00:00")).date().isoformat()
        if m := _YEAR_FIRST.fullmatch(s):
            return date(int(m["y"]), int(m["m"]), int(m["d"])).isoformat()
        for form in _DAY_FORMS:
            if (m := form.fullmatch(s)) and (month := _MONTH_WORDS.get(m["m"].lower())):
                first = s[:m.start("d") if form is _DAY_FORMS[0] else m.start("m")].strip(" ,.\t\n").lower()
                if first and not any(first == w or first in (w[:3], w[:4], w[:5]) for w in _WEEKDAYS):
                    return None   # a word before the day that is no weekday: this text says more than a date
                return date(int(m["y"]), month, int(m["d"])).isoformat()
    except ValueError:
        pass
    return None


def plausible(ts: float, now: float) -> bool:
    return (now - FIVE_YEARS) <= ts <= (now + THREE_YEARS)


# --- projection --------------------------------------------------------------------------------
@dataclass
class Projection:
    rows: list[dict] = field(default_factory=list)
    checked: int = 0
    violations: int = 0
    dropped_rows: int = 0
    dropped_ids: list = field(default_factory=list)  # each dropped row's ``id`` as the site sent it, else None
    findings: list[detectors.Finding] = field(default_factory=list)  # document-level (structure)

    @property
    def field_validity(self) -> float:
        return 1.0 if self.checked == 0 else 1.0 - self.violations / self.checked

    def drift(self, ratio: float) -> bool:
        return self.checked > 0 and (self.violations / self.checked) > ratio


def _walk(obj: Any, path: str | None) -> Any:
    if not path:
        return obj
    cur = obj
    parts = path.split(".")
    for i, part in enumerate(parts):
        if part.endswith("[]"):  # a list of records: the rest of the path is read in each, and the found values are a list
            got = cur.get(part[:-2]) if isinstance(cur, dict) else None
            rest = ".".join(parts[i + 1:])
            return [v for v in (_walk(x, rest) for x in got) if v is not None] if isinstance(got, list) else got
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


def _coerce(value: Any, spec: dict, now: float, *, allowlisted_hosts: tuple[str, ...],
            taint_findings: list[detectors.Finding], det: dict, any_date: bool = False) -> tuple[Any, bool]:
    """Return (clean_value, ok). ``ok`` False means a violation (value is dropped). ``any_date`` takes a date of any year."""
    t = spec["type"]
    if value is None:
        return None, True
    if t == "str":
        if isinstance(value, (dict, list)):
            return None, False
        if spec.get("text") and isinstance(value, str):
            taint_findings.extend(detectors.scan_text(
                value, allowlisted_hosts=allowlisted_hosts,
                base64_run_min=int(det.get("base64_run_min", 200)),
                lookalike_max_distance=int(det.get("lookalike_max_distance", 2))))
        elif isinstance(value, str) and detectors.has_hidden_unicode(value):
            taint_findings.append(detectors.Finding("high", "hidden_unicode", spec.get("_name", "")))
        clean = sanitize_str(value, int(spec.get("max", 1000)))
        if clean is None:
            return None, False
        if spec.get("pattern") and not re.match(spec["pattern"], clean):
            return None, False
        return clean, True
    if t in ("date", "datetime"):
        # an order's ``date`` is the day the page wrote: a time and its offset after it don't move it to the UTC day
        ts = parse_when((written_day(value) if any_date and t == "date" else None) or value)
        if ts is None or not (any_date or plausible(ts, now)):
            return None, False
        return ts, True
    if t == "int":
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return None, False
        try:
            iv = int(value)
        except (TypeError, ValueError, OverflowError):  # OverflowError: JSON 1e400 or Infinity reads as float inf
            return None, False
        if iv < spec.get("min", -2**53) or iv > spec.get("max", 2**53):
            return None, False
        if spec.get("whole") and isinstance(value, float) and value != iv:  # "whole": a fraction is a bad value
            return None, False
        return iv, True
    if t == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return None, False
        try:
            fv = float(value)
        except (TypeError, ValueError, OverflowError):
            return None, False
        if fv != fv or fv < spec.get("min", -1e18) or fv > spec.get("max", 1e18):
            return None, False
        return fv, True
    if t == "money":   # an amount with its currency (``money.py``), taken as it is or not at all
        return ({k: value[k] for k in money.KEYS}, True) if not money.problem(value) else (None, False)
    if t == "bool":
        if isinstance(value, bool):
            return value, True
        if isinstance(value, str) and value.lower() in ("true", "false"):
            return value.lower() == "true", True
        return None, False
    if t == "enum":
        if isinstance(value, str) and value in spec["values"]:
            return value, True
        return None, False
    if t == "url":
        if not isinstance(value, str):
            return None, False
        clean = value.strip()
        if not _encodable(clean) or check_url(clean, allow_punycode=bool(spec.get("allow_punycode"))):
            return None, False
        if spec.get("hosts"):
            from urllib.parse import urlsplit as _us
            u = _us(clean)
            if (u.hostname or "").lower() not in {h.lower() for h in spec["hosts"]}:
                return None, False
            if spec.get("path_prefix") and not u.path.startswith(spec["path_prefix"]):
                return None, False
        return clean, True
    if t == "host":
        if not isinstance(value, str):
            return None, False
        h = value.strip().lower().rstrip(".")
        if not h or len(h) > 253 or check_url("https://" + h + "/"):
            return None, False
        return h, True
    if t == "list_str":
        if not isinstance(value, list):
            return None, False
        out = []
        for v in value[: int(spec.get("max_items", 20))]:
            c = sanitize_str(v, int(spec.get("max", 100)))
            if c:
                out.append(c)
        return out, True
    return None, False


def _why(raw: Any, spec: dict) -> str:
    """Why a field's value was dropped, in a few words (for the Crawler screen)."""
    t = spec["type"]
    if t == "url" and isinstance(raw, str):
        code = check_url(raw.strip(), allow_punycode=bool(spec.get("allow_punycode")))
        return f"not a fetchable URL ({code})" if code else "host or path not allowed for this field"
    if t == "str" and isinstance(raw, str) and spec.get("pattern"):
        return "does not match the field's pattern"
    if t in ("date", "datetime"):
        return "not a date, or implausibly far in the past or future"
    if t == "enum":
        return "not one of the field's values"
    return f"not a valid {t} (got {type(raw).__name__})"


def _where(root: str | None, i: int | None, path: str | None) -> str:
    """The JSON path of a record or a field in it: ``$.jobs[3].location.name``."""
    out = "$" + (f".{root}" if root else "")
    if i is not None:
        out += f"[{i}]"
    return out + (f".{path}" if path else "")


def stored_id(value: Any, schema_id: str) -> str | int | None:
    """``value`` as a row's ``id`` is stored under ``schema_id``, or None when it is not an id that schema takes."""
    clean, ok = _coerce(value, get_schema(schema_id)["fields"]["id"], 0.0, allowlisted_hosts=(), taint_findings=[], det={})
    return clean if ok else None


def project(data: Any, schema: dict, now: float | None = None, *, detectors_cfg: dict | None = None,
            allowlisted_hosts: tuple[str, ...] = ()) -> Projection:
    """Keep only declared fields of each record under ``schema``.

    Every row gets ``_taint`` (tuple of codes) and ``_severity`` (None|medium|high) from the
    content detectors run over its text fields. Rows missing a required field are dropped and
    counted; document-level structure findings go to ``Projection.findings``.
    """
    now = time.time() if now is None else now
    det = detectors_cfg or {}
    p = Projection()
    max_depth = int(det.get("max_depth", 32))
    p.findings.extend(detectors.check_structure(data, max_depth=max_depth))
    if any(f.code == "depth_exceeded" for f in p.findings):
        return p
    root = schema.get("root")
    records = _walk(data, root)
    single = isinstance(records, dict)
    if single:
        records = [records]
    if not isinstance(records, list):
        p.findings.append(detectors.Finding("high", "root_shape", type(records).__name__))
        return p
    max_items = int(schema.get("max_items", 1000))
    if len(records) > max_items:
        p.findings.append(detectors.Finding("high", "too_many_items", str(len(records))))
        records = records[:max_items]
    fields: dict = schema["fields"]
    required = list(schema.get("required", []))
    live = HUB.on  # asked once: with nobody watching, the loop below builds no event
    shown = 0
    for i, rec in enumerate(records):
        at = None if single else i
        if not isinstance(rec, dict):
            p.dropped_rows += 1
            p.dropped_ids.append(None)
            p.violations += 1
            p.checked += 1
            if live:
                HUB.emit("item", verdict="dropped", reason=f"a record must be an object, not {type(rec).__name__}",
                         where=_where(root, at, None))
            continue
        row: dict = {}
        taint: list[detectors.Finding] = []
        pre = rec.get("_pretaint")
        if isinstance(pre, list):  # findings an extractor made on text it looked at but does not hand over (e.g. bios)
            # a record is the site's own data too, so any shape may stand here: only (severity, plain code) pairs count
            taint.extend(detectors.Finding(*pair) for pair in pre
                         if isinstance(pair, (list, tuple)) and len(pair) == 2 and isinstance(pair[0], str)
                         and pair[0] in detectors.SEVERITIES and isinstance(pair[1], str) and _CODE.fullmatch(pair[1]))
        bad_required = False
        for name, spec in fields.items():
            raw = _walk(rec, spec.get("path")) if spec.get("path") else rec.get(name)
            p.checked += 1
            spec = {**spec, "_name": name}
            before = len(taint)
            clean, ok = _coerce(raw, spec, now, allowlisted_hosts=allowlisted_hosts, taint_findings=taint, det=det,
                                any_date=schema.get("any_date") is True)
            if live and shown < FIELD_EVENTS_MAX and (raw is not None or name in required):
                shown += 1
                where = _where(root, at, spec.get("path") or name)
                extra = {"record": _where(root, at, None)}  # the screen ties fields to their record, and tells undeclared keys
                if len(taint) > before:
                    extra.update(taint_detail(raw, taint[before:]))
                if not ok:
                    HUB.emit("field", verdict="dropped", reason=_why(raw, spec), name=name, where=where, **extra)
                elif clean is None:
                    HUB.emit("field", verdict="dropped", reason="missing" + (" (required)" if name in required else ""),
                             name=name, where=where, **extra)
                else:
                    HUB.emit("field", verdict="kept", name=name, where=where, value=str(clean)[:200], **extra)
                if shown == FIELD_EVENTS_MAX:
                    HUB.emit("field", verdict="capped", reason=f"the first {FIELD_EVENTS_MAX} field events are shown")
            if not ok:
                p.violations += 1
                if name in required:
                    bad_required = True
                continue
            if clean is None:
                if name in required:
                    bad_required = True
                continue
            row[name] = clean
        if live and taint:
            HUB.emit("taint", verdict=detectors.worst(taint), reason=", ".join(detectors.codes(taint)),
                     codes=list(detectors.codes(taint)), where=_where(root, at, None))
        if bad_required:
            p.dropped_rows += 1
            p.dropped_ids.append(rec.get("id"))
            if live:
                missing = [n for n in required if n not in row]
                HUB.emit("item", verdict="dropped", reason="required field missing or invalid: " + ", ".join(missing),
                         where=_where(root, at, None))
            continue
        row["_taint"] = detectors.codes(taint)
        row["_severity"] = detectors.worst(taint)
        p.rows.append(row)
    ratio = float(det.get("schema_violation_ratio", 0.20))
    if p.drift(ratio):
        p.findings.append(detectors.Finding("high", "schema_drift", f"{p.violations}/{p.checked}"))
    return p
