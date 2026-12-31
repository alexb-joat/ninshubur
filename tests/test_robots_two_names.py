# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A robots.txt that names Ninshubur in two ways: what one name is refused is not opened by an Allow under another."""
import pytest

from ninshubur.fetch import RobotsCache

URL = "https://example.org/jobs/1"


def _allowed(body: str) -> bool:
    return RobotsCache.evaluate(body, 200, URL)[0]


def _groups(*groups: tuple[str, str]) -> str:
    return "\n".join(f"User-agent: {name}\n{rule}\n" for name, rule in groups)


@pytest.mark.parametrize(("refused", "allowed"), [
    ("Ninshubur/0.3", "NinshuburBot"), ("NinshuburBot", "Ninshubur/0.3"),
    ("NinshuburBot", "Ninshubur"), ("ninshubur*", "NinshuburBot")])
@pytest.mark.parametrize("refusal_first", [True, False])
def test_an_allow_under_one_name_does_not_outweigh_a_refusal_under_another(refused, allowed, refusal_first):
    groups = [(refused, "Disallow: /"), (allowed, "Allow: /jobs")]
    assert not _allowed(_groups(*(groups if refusal_first else groups[::-1])))


@pytest.mark.parametrize("name", ["Ninshubur", "NinshuburBot"])
def test_two_groups_of_one_name_are_one_group(name):
    """RFC 9309 2.2.1: the matching groups' rules are combined, so the longer Allow wins."""
    assert _allowed(_groups((name, "Disallow: /"), (name, "Allow: /jobs")))


def test_one_group_under_two_names_keeps_its_own_exception():
    assert _allowed("User-agent: Ninshubur\nUser-agent: NinshuburBot\nDisallow: /\nAllow: /jobs\n")


def test_a_group_for_everyone_is_not_a_naming():
    assert _allowed(_groups(("*", "Disallow: /"), ("NinshuburBot", "Allow: /jobs")) + "\nUser-agent: Ninshubur\nAllow: /\n")
