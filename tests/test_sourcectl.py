# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``sourcectl.toggle`` changes the one ``enabled`` value and leaves every other byte of config.yaml alone."""
from __future__ import annotations

import copy
import os
import re
import stat

import pytest
import yaml

from ninshubur.sourcectl import SourceError, toggle

BASE = """\
# Operator notes: this comment must survive
home: "~/data"   # end-of-line comment

defaults: &defaults
  adapter: 'rss'
  params: {a: 1}

sources:
  # the first source
  alpha:
    adapter: "rss"   # quoted
    enabled: true    # keep this note
    params:
      url: 'https://example.invalid/feed'

  beta:
    adapter: rss
    # no enabled key here
    params: {x: 1}

  gamma: {adapter: rss, params: {x: 1}}   # flow style

  delta:
    <<: *defaults
    params: {b: 2}

  epsilon:
    adapter: rss
    enabled: false   # off for now

  sibling:
    <<: *defaults

  empty-flow: {}

  zeta:
    adapter: "rss"
    params: {z: 1}
"""

# (eol, bom, final newline)
VARIANTS = [("\n", False, True), ("\r\n", False, True), ("\n", True, True), ("\r\n", True, True), ("\n", False, False), ("\r\n", True, False)]


class FakeIngestor:
    def __init__(self):
        self.calls = []

    def set_enabled(self, name, enable, reason):
        self.calls.append((name, enable, reason))

    def source(self, name):
        return None


def make(tmp_path, eol="\n", bom=False, final=True, text=BASE):
    text = text if final else text.rstrip("\n")
    text = text.replace("\n", eol)
    raw = (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8")
    p = tmp_path / "config.yaml"
    p.write_bytes(raw)
    p.chmod(0o644)
    return p, raw


def lines(raw: bytes) -> list[bytes]:
    return re.findall(rb"[^\r\n]*(?:\r\n|\n)|[^\r\n]+", raw)


def data_of(raw: bytes) -> dict:
    return yaml.safe_load(raw.decode("utf-8-sig"))


def flipped(raw: bytes, name: str, enable: bool) -> dict:
    d = copy.deepcopy(data_of(raw))
    d["sources"][name]["enabled"] = enable
    return d


CASES = [("alpha", True), ("alpha", False), ("beta", True), ("beta", False), ("gamma", True), ("gamma", False),
         ("delta", True), ("delta", False), ("epsilon", True), ("epsilon", False), ("empty-flow", True), ("empty-flow", False),
         ("zeta", True), ("zeta", False)]


def variant_id(v):
    return f"{'crlf' if v[0] == chr(13) + chr(10) else 'lf'}-{'bom' if v[1] else 'nobom'}-{'nl' if v[2] else 'nonl'}"


@pytest.mark.parametrize("variant", VARIANTS, ids=variant_id)
@pytest.mark.parametrize("name,enable", CASES)
def test_a_toggle_changes_only_the_flag(tmp_path, variant, name, enable):
    p, old = make(tmp_path, *variant)
    out = toggle(p, FakeIngestor(), name, enable)
    new = p.read_bytes()
    assert out.startswith(f"{name} {'enable' if enable else 'disable'}d")
    assert new.startswith(b"\xef\xbb\xbf") == old.startswith(b"\xef\xbb\xbf")
    assert new.endswith((b"\n", b"\r")) == old.endswith((b"\n", b"\r"))
    assert (b"\r\n" in new) == (b"\r\n" in old)
    assert (new.replace(b"\r\n", b"").count(b"\n") == 0) if b"\r\n" in old else (b"\r" not in new)  # no line ending of the other kind appears
    ol, nl = lines(old), lines(new)
    if len(nl) == len(ol):  # one line, and only the flag (its value, or a flag added inside a flow source's braces), may differ
        diff = [i for i, (a, b) in enumerate(zip(ol, nl, strict=True)) if a != b]
        assert len(diff) <= 1
        for i in diff:
            norm = lambda b: re.sub(rb"enabled: (true|false),? ?", b"", b)  # noqa: E731
            assert norm(ol[i]) == norm(nl[i])
    else:  # the key was missing: exactly one new line, every other line as it was
        assert len(nl) == len(ol) + 1
        i = next((i for i in range(len(ol)) if ol[i] != nl[i]), len(ol))
        assert nl[:i] + nl[i + 1:] == ol
        assert (b"enabled: true" if enable else b"enabled: false") in nl[i]
    assert data_of(new) == flipped(old, name, enable)


def test_a_missing_key_is_inserted_as_a_line_at_the_mapping_indent(tmp_path):
    p, old = make(tmp_path)
    toggle(p, FakeIngestor(), "beta", False)
    assert p.read_bytes() == old.replace(b"  beta:\n    adapter: rss\n", b"  beta:\n    enabled: false\n    adapter: rss\n")


def test_a_present_key_keeps_its_note(tmp_path):
    p, old = make(tmp_path)
    toggle(p, FakeIngestor(), "alpha", False)
    assert p.read_bytes() == old.replace(b"enabled: true    # keep this note", b"enabled: false    # keep this note")


def test_a_flow_source_gets_the_key_inside_its_braces(tmp_path):
    p, old = make(tmp_path)
    toggle(p, FakeIngestor(), "gamma", False)
    assert b"gamma: {enabled: false, adapter: rss, params: {x: 1}}   # flow style" in p.read_bytes()


def test_the_shared_defaults_are_never_edited(tmp_path):
    p, old = make(tmp_path)
    toggle(p, FakeIngestor(), "delta", False)
    d = data_of(p.read_bytes())
    assert d["defaults"] == data_of(old)["defaults"]
    assert d["sources"]["delta"]["enabled"] is False
    assert d["sources"]["sibling"] == data_of(old)["sources"]["sibling"]


def test_enable_then_disable_gives_the_file_back_when_the_key_was_there(tmp_path):
    p, old = make(tmp_path)
    toggle(p, FakeIngestor(), "alpha", False)
    toggle(p, FakeIngestor(), "alpha", True)
    assert p.read_bytes() == old


def test_the_row_is_changed_after_the_file(tmp_path):
    p, _ = make(tmp_path)
    ing = FakeIngestor()
    toggle(p, ing, "beta", False)
    assert ing.calls == [("beta", False, "disabled by operator")]


@pytest.mark.skipif(os.name != "posix", reason="file modes are a POSIX notion")
def test_the_file_is_written_private(tmp_path):
    p, _ = make(tmp_path)
    toggle(p, FakeIngestor(), "beta", False)
    assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_an_unknown_source_leaves_the_file_and_the_row_alone(tmp_path):
    p, old = make(tmp_path)
    ing = FakeIngestor()
    with pytest.raises(SourceError, match=r"^unknown source 'nope'$"):
        toggle(p, ing, "nope", False)
    assert p.read_bytes() == old and ing.calls == []


def test_no_config_path_is_the_same_plain_line(tmp_path):
    with pytest.raises(SourceError, match=r"^no config\.yaml to edit$"):
        toggle(None, FakeIngestor(), "alpha", False)


def test_a_file_that_is_gone_is_the_same_plain_line(tmp_path):
    with pytest.raises(SourceError, match=r"^no config\.yaml to edit$"):
        toggle(tmp_path / "gone.yaml", FakeIngestor(), "alpha", False)


def test_a_source_with_no_mapping_is_refused_and_nothing_is_written(tmp_path):
    p, old = make(tmp_path, text="sources:\n  bare:\n  other: {adapter: rss}\n")
    ing = FakeIngestor()
    with pytest.raises(SourceError):
        toggle(p, ing, "bare", False)
    assert p.read_bytes() == old and ing.calls == []


def test_an_edit_that_would_change_anything_else_is_refused(tmp_path):
    # the flag is an anchor that another key reuses: replacing its text would break the alias, so nothing is written
    text = "sources:\n  a:\n    enabled: &on true\n    keep: *on\n"
    p, old = make(tmp_path, text=text)
    ing = FakeIngestor()
    with pytest.raises(SourceError):
        toggle(p, ing, "a", False)
    assert p.read_bytes() == old and ing.calls == []


@pytest.mark.parametrize("name", ["a", "b"])
def test_a_source_that_shares_its_entry_with_another_through_an_alias_is_refused(tmp_path, name):
    # b is written as *x, so a and b are one mapping: flipping either one would flip both
    text = "sources:\n  a: &x\n    adapter: rss\n    enabled: true\n  b: *x\n"
    p, old = make(tmp_path, text=text)
    ing = FakeIngestor()
    with pytest.raises(SourceError):
        toggle(p, ing, name, False)
    assert p.read_bytes() == old and ing.calls == []
