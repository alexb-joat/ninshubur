# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Which spellings of a person's name ``forget person`` takes as one person, and which it only lists.

Two different strengths, on purpose. ``without_address`` is used to delete and to block: it takes off a title or form of
address (and a bracket of pronouns) and nothing else. ``likeness`` is used to show: it is loose, and nothing is ever
deleted by it."""
from __future__ import annotations

import re
import unicodedata

# Written before a name. Left out on purpose, because each is also a name or part of one: lady, lord, dame, sig, don, dona,
# pan, pani, doc, ing, and the single "M." (an initial). Those are only listed (``_ALSO_BEFORE``).
_MALE = frozenset("mr herr monsieur sr señor signor sir gospodin г-н господин".split())
_FEMALE = frozenset(("mrs ms miss frau mme mlle madame sra señora señorita signora signorina sigra signa drssa dottssa profssa "
                     "gospođa gospođica г-жа госпожа").split())
_TITLES = _MALE | _FEMALE | frozenset("mx dr dra prof professor dott dottore dottoressa mgr inż dipl dr-ing dipl-ing habil др проф".split())
_ALSO_BEFORE = frozenset("m lady lord dame sig don dona pan pani doc ing rev fr cllr".split())
# Degrees count only after a comma: "Jack Ma" and "Max Ba" are names.
_DEGREES_AFTER_COMMA = frozenset("phd msc bsc mba llm esq".split())
_AFTER = _DEGREES_AFTER_COMMA | frozenset("jr snr sr ii iii iv md ma ba bs ms".split())
# A bracket of pronouns, as speaker pages write it after a name, is no part of it. Any other bracket stays.
_PRONOUN = "(?:she|her|hers|he|him|his|they|them|theirs|sie|ihr|er|ihm|elle|il|lui|él|ella|hij|hem|zij|haar|он|его|она|её|ее)"
_PRONOUNS = re.compile(rf"[(\[]\s*{_PRONOUN}(?:\s*/\s*{_PRONOUN})+\s*[)\]]", re.IGNORECASE)
_DOTTED_TITLE = re.compile(r"\b(sig|dott|prof|dr)\.(ra|na|ssa)\b", re.IGNORECASE)      # "Sig.ra" is one word


def _words(name: object) -> list[str]:
    s = _PRONOUNS.sub(" ", unicodedata.normalize("NFKC", str(name or "")))
    return re.sub(r"\.(?=\w)", ". ", _DOTTED_TITLE.sub(r"\1\2", s)).split()


def _bare_word(word: str) -> str:
    return word.casefold().strip(".,()").replace(".", "")


def _initials(word: str, rest: list[str]) -> bool:
    """"MS Subba Rao" is M. S. Subba Rao, not Ms Subba Rao: two or three capitals may be a person's initials. Written with a
    full stop in a name that is all capitals ("DR. MAX WEBER"), it is the title."""
    letters = word.strip(".,()").replace(".", "")
    return 2 <= len(letters) <= 3 and letters.isupper() and ("." not in word or any(c.islower() for w in rest for c in w))


def _split(name: object, capitals: bool = False) -> tuple[list[str], set[str]]:
    """(the name's words without titles before it and degrees after a comma, the titles taken off). A title in capitals
    that may be initials stays, unless ``capitals``."""
    words, titles = _words(name), set()
    while words and _bare_word(words[0]) in _TITLES and (capitals or not _initials(words[0], words[1:])):
        titles.add(_bare_word(words.pop(0)))
    for i, w in enumerate(words):
        if i >= 1 and w.endswith(",") and words[i + 1:] and all(_bare_word(x) in _DEGREES_AFTER_COMMA for x in words[i + 1:]):
            words = words[:i] + [w.rstrip(",")]
            break
    return words, titles


def without_address(name: object, capitals: bool = False) -> str | None:
    """The name without its titles, or None when fewer than two words of two letters or more are left: a title beside one
    word ("Mr Weber", "Mrs Weber") can tell two people apart. With ``capitals``, "MS" counts as a title too: for the block
    on collecting again, never for deleting."""
    words, _ = _split(name, capitals)
    rest = " ".join(words)
    return rest if sum(len(_bare_word(w)) > 1 for w in words) >= 2 else None


def differ(a: object, b: object) -> bool:
    """A man's form of address on one name and a woman's on the other: not one person."""
    x, y = _split(a)[1], _split(b)[1]
    return bool((x & _MALE and y & _FEMALE) or (x & _FEMALE and y & _MALE))


_LETTERS = str.maketrans({"ł": "l", "ø": "o", "đ": "d", "æ": "ae", "œ": "oe", "ð": "d", "þ": "th", "ħ": "h", "ŧ": "t", "ı": "i"})


def _fold(word: str) -> str:
    s = unicodedata.normalize("NFKD", word.casefold()).translate(_LETTERS)
    s = "".join(c for c in s if not unicodedata.combining(c))
    # Müller, Mueller and Muller; Håkon and Haakon; Đorđe and Djordje.
    return s.replace("ae", "a").replace("oe", "o").replace("ue", "u").replace("aa", "a").replace("dj", "d")


def _parts(word: str) -> list[str]:
    """The word cut at punctuation and symbols only, so that a vowel sign (a mark, in many scripts) cuts nothing."""
    return "".join(" " if unicodedata.category(c)[0] in "PSZC" else c for c in _fold(word)).split()


def _loose(name: object) -> tuple[list[str], list[str]]:
    """The name's words twice: cut at hyphens and apostrophes ("Ji-soo" is two), and with them closed up (one)."""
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
    cut = [_parts(w) for w in words]
    return [p for c in cut for p in c], ["".join(c) for c in cut if c]


def _initial(word: str) -> bool:
    return len(word) == 1 and word.upper() != word      # a letter of a script with capitals; "王" is a whole name


def _short(word: str) -> bool:
    """An initial, or initials run together ("JK")."""
    return _initial(word) or (len(word) <= 3 and word.upper() != word and not set(word) & set("aeiouyаеиоуыэюя"))


def _alike(x: list[str], y: list[str]) -> bool:
    long_x, long_y = [w for w in x if not _initial(w)], [w for w in y if not _initial(w)]
    if long_x and sorted(long_x) == sorted(long_y):
        return True
    fewer, more = sorted((set(long_x), set(long_y)), key=len)
    if len(fewer) >= 2 and fewer <= more:      # a second surname, a job or a company written on one side only
        return True
    shared = set(long_x) & set(long_y)
    if not shared:
        return False
    rest_x, rest_y = [w for w in x if w not in shared], [w for w in y if w not in shared]
    return any(a and all(map(_short, a)) and any(w[0] == v[0] for w in a for v in b)      # "Weber M" is Max Weber
               for a, b in ((rest_x, rest_y), (rest_y, rest_x)))


def _unspaced(s: str) -> bool:
    """Written in a script that puts no space between a name and a word of address (Chinese, Japanese, Korean, Thai)."""
    return all("\u0e00" <= c <= "\u0e7f" or "\u3040" <= c <= "\u30ff" or "\u3400" <= c <= "\u9fff" or "\uac00" <= c <= "\ud7a3"
               or "\u1100" <= c <= "\u11ff" for c in s)


def likeness(a: object, b: object) -> bool:
    """Whether two names might be one person's: titles, accents, hyphens, initials, extra words and word order aside."""
    (x, whole_x), (y, whole_y) = _loose(a), _loose(b)
    if not x or not y:
        return False
    short, long = sorted(("".join(x), "".join(y)), key=len)
    if short == long or sorted(whole_x) == sorted(whole_y):
        return True
    if len(short) >= 2 and short in long and _unspaced(short):
        return True
    if len(x) == 1 or len(y) == 1:      # one word alone: the other name has it
        one_word, other = (x[0], y + whole_y) if len(x) == 1 else (y[0], x + whole_x)
        return len(one_word) > 1 and one_word in other
    if any(_alike(p, q) for p in (x, whole_x) for q in (y, whole_y)):
        return True
    if x[-1] != y[-1]:
        return False
    first_x, first_y = x[0], y[0]
    return first_x == first_y or (min(len(first_x), len(first_y)) == 1 and first_x[0] == first_y[0])
