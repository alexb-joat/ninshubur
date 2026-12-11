# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Pause and resume one source: what ``ninshubur sources enable|disable`` does, shared with the web page.

Two things change together: the ``enabled`` flag in ``config.yaml`` (so the next start agrees) and the source's row (through the
ingestor, which logs the change in the policy log). A pause leaves the source's health alone, so a quarantine outlasts it:
only ``ninshubur sources review NAME --clear`` ends one.
"""
from __future__ import annotations

from pathlib import Path

import yaml

from .logs import write_private


class SourceError(Exception):
    """A reason the toggle cannot be done, in a plain line."""


def held_note(name: str, verb: str, row: dict | None) -> str:
    """The text after ``<name> <verb>d`` that says whether the source will really fetch again."""
    held = bool(row) and row["health"] not in ("ok", "suspect", "disabled")
    if not held:
        return ""
    until = "its trust block's reviewed_at is renewed" if row["health"] == "review_overdue" else f"`ninshubur sources review {name} --clear`"
    return f"; still {row['health']} ({row['health_reason'] or '-'})" + (f": it fetches nothing until {until}" if verb == "enable" else "")


def toggle(cfg_path: Path | None, ingestor, name: str, enable: bool) -> str:
    """Write the flag to config.yaml, apply it to the source row, and return the line the command prints. Raises SourceError."""
    if not cfg_path:
        raise SourceError("no config.yaml to edit")
    data = yaml.safe_load(Path(cfg_path).read_text(encoding="utf-8")) or {}
    if name not in (data.get("sources") or {}):
        raise SourceError(f"unknown source {name!r}")
    verb = "enable" if enable else "disable"
    data["sources"][name]["enabled"] = enable
    write_private(Path(cfg_path), yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    ingestor.set_enabled(name, enable, f"{verb}d by operator")
    return f"{name} {verb}d" + held_note(name, verb, ingestor.source(name))
