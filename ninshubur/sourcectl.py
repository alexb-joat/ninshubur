# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Pause and resume one source: what ``ninshubur sources enable|disable`` does, shared with the web page.

Two things change together: the ``enabled`` flag in ``config.yaml`` (so the next start agrees) and the source's row (through the
ingestor, which logs the change in the policy log). A pause leaves the source's health alone, so a quarantine outlasts it:
only ``ninshubur sources review NAME --clear`` ends one.
"""
from __future__ import annotations

import copy
import os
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
    until = (f"its trust block's reviewed_at is renewed and `ninshubur sources test {name}` has passed"
             if row["health"] == "review_overdue" else f"`ninshubur sources review {name} --clear`")
    return f"; still {row['health']} ({row['health_reason'] or '-'})" + (f": it fetches nothing until {until}" if verb == "enable" else "")


def _value(node, key: str):
    """The value node under ``key`` in a mapping node (the last one, as ``safe_load`` takes it), or None."""
    found = None
    for k, v in node.value:
        if isinstance(k, yaml.ScalarNode) and k.tag == "tag:yaml.org,2002:str" and k.value == key:
            found = v
    return found


def _uses(root, target) -> int:
    """How many places in the composed file reach ``target``: more than one means an alias shares it."""
    seen, uses, stack = set(), 0, [root]
    while stack:
        node = stack.pop()
        uses += node is target
        if id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, yaml.MappingNode):
            stack.extend(part for pair in node.value for part in pair)
        elif isinstance(node, yaml.SequenceNode):
            stack.extend(node.value)
    return uses


def _edit(text: str, name: str, flag: str) -> str:
    """``text`` with ``sources.<name>.enabled`` set to ``flag`` (``true`` or ``false``) and every other character as it was."""
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as e:
        raise SourceError(f"config.yaml does not parse: {e.__class__.__name__}") from None
    sources = _value(root, "sources") if isinstance(root, yaml.MappingNode) else None
    node = _value(sources, name) if isinstance(sources, yaml.MappingNode) else None
    if not isinstance(node, yaml.MappingNode) or not (node.value or node.flow_style):
        raise SourceError(f"cannot edit {name!r}: its entry in config.yaml is not a mapping with keys of its own")
    if _uses(root, node) > 1:  # the deep-copied data shares it too, so the check after the edit would not see the other source flip
        raise SourceError(f"cannot edit {name!r}: its entry in config.yaml is shared with another key through an alias; nothing was written")
    old = _value(node, "enabled")
    if old is not None:  # replace the value's own text
        start, end = old.start_mark.index, old.end_mark.index
        glue = " " if start == end and text[start - 1:start] == ":" else ""
        return text[:start] + glue + flag + text[end:]
    eol = "\r\n" if "\r\n" in text else "\n"
    if node.flow_style:  # {a: 1}: the key goes right after the brace
        at = node.start_mark.index + 1
        return text[:at] + f"enabled: {flag}" + ("," if node.value else "") + (" " if node.value else "") + text[at:]
    first = node.value[0][0].start_mark
    line_start = first.index - first.column
    return text[:line_start] + " " * first.column + f"enabled: {flag}" + eol + text[line_start:]


def toggle(cfg_path: Path | None, ingestor, name: str, enable: bool) -> str:
    """Write the flag to config.yaml, apply it to the source row, and return the line the command prints. Raises SourceError.

    Only the one ``enabled`` value is edited in the file's own text, so comments, quoting, blank lines, line endings and a
    byte order mark stay as they are. The edited text is parsed again and written only if it equals the old data with that one
    flag changed; otherwise nothing is written.
    """
    if not cfg_path or not Path(cfg_path).is_file():
        raise SourceError("no config.yaml to edit")
    raw = Path(cfg_path).read_bytes()  # bytes, so a CRLF file is not turned into LF on the way in
    try:
        text = raw.decode("utf-8")
        old = yaml.safe_load(text) or {}
    except (UnicodeDecodeError, yaml.YAMLError) as e:
        raise SourceError(f"config.yaml does not parse: {e.__class__.__name__}") from None
    if not isinstance(old, dict) or name not in (old.get("sources") or {}):
        raise SourceError(f"unknown source {name!r}")
    verb = "enable" if enable else "disable"
    bom, body = ("\ufeff", text[1:]) if text.startswith("\ufeff") else ("", text)
    new = bom + _edit(body, name, "true" if enable else "false")
    expected = copy.deepcopy(old)
    expected["sources"][name]["enabled"] = enable
    try:
        same = yaml.safe_load(new) == expected
    except yaml.YAMLError:
        same = False
    if not same:
        raise SourceError(f"cannot change {name!r} without altering something else in config.yaml; nothing was written")
    if new != text:
        write_private(Path(os.path.realpath(cfg_path)), new, newline="")  # the file's own line endings, on Windows too
    ingestor.set_enabled(name, enable, f"{verb}d by operator")
    return f"{name} {verb}d" + held_note(name, verb, ingestor.source(name))
