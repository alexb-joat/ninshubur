# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Which spellings of a person's name ``forget person`` takes as one person, and which it only lists.

Two different strengths, on purpose. ``without_address`` is used to delete and to block: it takes off a title or form of
address and nothing else. ``likeness`` is used to show: it is loose, and nothing is ever deleted by it."""
from __future__ import annotations

import re
import unicodedata

# Written before a name. Left out on purpose, because each is also a name or part of one: lady, lord, don, dona, pan, pani,
# doc, ing, and the single "M." (an initial). Those are only listed (``_ALSO_BEFORE``).
_MALE = frozenset("mr herr monsieur sr señor signor sir gospodin г-н господин".split())
_FEMALE = frozenset("mrs ms miss frau mme mlle madame sra señora señorita signora signorina dame gospođa gospođica г-жа госпожа".split())
_TITLES = _MALE | _FEMALE | frozenset("mx dr dra prof professor dott dottore dottoressa mgr inż dipl sig др проф".split())
_ALSO_BEFORE = frozenset("m lady lord don dona pan pani doc ing rev fr cllr".split())
# Degrees count only after a comma: "Jack Ma" and "Max Ba" are names.
_DEGREES_AFTER_COMMA = frozenset("phd msc bsc mba llm esq".split())
_AFTER = _DEGREES_AFTER_COMMA | frozenset("jr snr sr ii iii iv md ma ba bs ms".split())


def _words(name: object) -> list[str]:
    s = unicodedata.normalize("NFKC", str(name or ""))
    return re.sub(r"\.(?=\w)", ". ", s).split()


def _bare_word(word: str) -> str:
    return word.casefold().strip(".,()").replace(".", "")


def _split(name: object) -> tuple[list[str], set[str]]:
    """(the name's words without titles before it and degrees after a comma, the titles taken off)."""
    words, titles = _words(name), set()
    while words and _bare_word(words[0]) in _TITLES:
        titles.add(_bare_word(words.pop(0)))
    for i, w in enumerate(words):
        if i >= 1 and w.endswith(",") and words[i + 1:] and all(_bare_word(x) in _DEGREES_AFTER_COMMA for x in words[i + 1:]):
            words = words[:i] + [w.rstrip(",")]
            break
    return words, titles


def without_address(name: object) -> str | None:
    """The name without its titles, or None when fewer than two words of two letters or more are left: a title beside one
    word ("Mr Weber", "Mrs Weber") can tell two people apart."""
    words, _ = _split(name)
    rest = " ".join(words)
    return rest if sum(len(_bare_word(w)) > 1 for w in words) >= 2 else None


def differ(a: object, b: object) -> bool:
    """A man's form of address on one name and a woman's on the other: not one person."""
    x, y = _split(a)[1], _split(b)[1]
    return bool((x & _MALE and y & _FEMALE) or (x & _FEMALE and y & _MALE))


def _fold(word: str) -> str:
    s = unicodedata.normalize("NFKD", word.casefold()).translate(str.maketrans("łøđ", "lod"))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.replace("ae", "a").replace("oe", "o").replace("ue", "u")      # Müller, Mueller and Muller


def _loose(name: object) -> list[str]:
    s = str(name or "")
    if s.count(",") == 1:      # "Weber, Max" is Max Weber
        last, first = s.split(",")
        if first.strip() and _bare_word(first.strip()) not in _AFTER:
            s = f"{first} {last}"
    words = _words(s)
    while len(words) > 1 and _bare_word(words[0]) in _TITLES | _ALSO_BEFORE:
        words.pop(0)
    while len(words) > 1 and _bare_word(words[-1]) in _AFTER:
        words.pop()
    return [p for w in words for p in re.split(r"[\W_]+", _fold(w)) if p]


def likeness(a: object, b: object) -> bool:
    """Whether two names might be one person's: titles, accents, initials, middle names and word order aside."""
    x, y = _loose(a), _loose(b)
    if not x or not y:
        return False
    if len(x) == 1 or len(y) == 1:      # one word alone: the other name has it
        one_word, other = (x[0], y) if len(x) == 1 else (y[0], x)
        return len(one_word) > 1 and one_word in other
    long_x, long_y = [w for w in x if len(w) > 1], [w for w in y if len(w) > 1]
    if sorted(long_x) == sorted(long_y) and long_x:
        return True
    if x[-1] != y[-1]:
        return False
    first_x, first_y = x[0], y[0]
    return first_x == first_y or (min(len(first_x), len(first_y)) == 1 and first_x[0] == first_y[0])
