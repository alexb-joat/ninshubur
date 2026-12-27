# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The words an order doesn't want: ``leave_out: {status: [sold, reserved]}`` keeps a row with such a word in that field out of the table.

The rule, for each field of an order's ``leave_out`` (``found``):

* a word counts when it stands in the cell as a whole word, a phrase when its words stand there in a row. Capitals, accents and
  punctuation don't matter: ``sold out`` is in "SOLD-OUT", ``sold`` is not in "Unsold". Nothing in a word is a pattern;
* ``+`` and ``#`` straight after a letter belong to the word, as in "C++" and "C#";
* it doesn't count straight after a word for "not" (``_NOT``), or with one of ``_BETWEEN`` between them: "not sold", "no longer sold". One
  "not" holds for both sides of an "or" or a slash ("not sold or reserved"), and a "no" may be the answer to the word ("Sold: no").
  "No. 5 sold", "no reserve, sold" and "Sold: no reserve" say nothing of the kind. Where it could be read both ways, the row stays;
* scripts that write without spaces (Chinese, Japanese, Thai and the like) have no edge to look for, so there a word counts wherever its
  letters stand together; a run of katakana is one word;
* an empty cell never counts, and a word looks only at its own field.

It is about the table only: the records stay stored, nothing here reads a page or writes, and every row that is left out is kept beside the
table with the words that did it."""
from __future__ import annotations

import functools
import re
import unicodedata
from typing import Any

FIELD_TYPES = ("str", "list_str", "enum")   # the fields that hold words
MAX_WORDS = 20           # for one field
MAX_LEN = 60             # characters of one word or phrase
MIN_LETTERS = 2          # letters or digits it needs: one letter alone would hit by chance

# Words for "not" that stand before the word they deny, as ``_plain`` writes them (no accents). English n't is seen by its ending.
_NOT = ("not", "no", "non", "never", "nicht", "nie", "pas", "jamais", "nao", "nunca", "mai", "niet", "nooit", "inte", "ikke", "ej", "не", "ні",
        "ne", "nije", "nisu", "није", "нису", "neni", "nem", "δεν", "μη", "غير", "لم", "ليس", "לא", "नहीं", "未", "不", "没", "沒", "非", "ไม่",
        "neither", "nor", "without", "kein", "keine", "keinen", "keinem", "keiner", "keines", "keinerlei", "ohne",
        "ei", "nu", "nincs", "chua", "khong",   # Finnish, Romanian ("now" in Dutch and Swedish), Hungarian, Vietnamese
        # without
        "sans", "senza", "sin", "sem", "zonder", "uten", "uden", "utan", "без", "bez", "fara", "χωρίς",
        # no, before a noun
        "geen", "ingen", "inga", "inget", "intet", "aucun", "aucune", "nessun", "nessuna", "ningun", "ninguna", "nenhum", "nenhuma",
        # neither
        "weder", "ni", "ни", "varken", "hverken", "verken")
_BETWEEN = ("yet", "been", "any", "encore", "ancora", "todavia", "aun", "ainda", "jos", "још", "ще", "еще", "viela", "enaa",
            "longer", "mehr", "piu", "meer", "langre", "lenger", "længere", "vise", "више",
            "esta", "es", "ha", "sido", "foi", "e", "stato", "stata", "este", "ole", "jest", "был", "была", "было")   # "não está", "non è stato"
_OR = ("or", "oder", "ou", "o", "of", "eller", "или", "або", "ili", "sau", "tai", "hoac", "noch")   # "noch" alone is "still": it needs its "weder"
_OR_REACH = 3            # how many words before the "or" the "not" may be about: "not on hold or sold"
_ANSWER = ("no", "nein", "non", "nej", "nee", "nie", "nao", "нет", "ні", "не", "ne", "nem", "ei", "nu", "khong", "hayir")   # "Sold: no"
_HYPHENS = ("-", "\u2010", "\u2011")
_OUT = ("except", "excluding", "excl", "exception", "outside")   # words that shut out what follows (``set_apart``)
_OUT_REACH = 6            # how many words before the word they may stand: "all except Russia, Belarus and Serbia"
_STOP = re.compile(r"[.;!?|\n\r]")
_MARKS = re.compile(r"[+#]{1,2}(?![+#])")   # C++, C#; more of them are decoration: +++SOLD+++
_PREFIX = ("un", "non")  # with a hyphen after it: "un-sold" (alone, "un" is an article: "un fourgon")
_SPACELESS = re.compile("[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3005-\u3007\u3040-\u309f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]")
_KATAKANA = re.compile("[\u30a0-\u30fa\u30fc-\u30ff]")
_OTHER_LETTERS = str.maketrans({"ı": "i", "ł": "l", "ø": "o", "đ": "d"})   # an accent that Unicode keeps as a part of the letter


def _plain(text: str) -> str:
    """``text`` in small letters without accents: of Latin and Greek letters all, of Cyrillic the stress marks and the dots of ё, of Arabic
    and Hebrew the vowel points. In other scripts a mark is a part of the letter and stays (Hindi, Thai, Japanese)."""
    if text.isascii():
        return text.lower()
    out, base = [], ""
    for ch in unicodedata.normalize("NFD", unicodedata.normalize("NFKC", text).casefold()):
        kind = unicodedata.category(ch)
        if ch == "\u200c":            # Persian writes it, or a space, between the parts of a word
            out.append(" ")
        elif kind == "Cf" or ch == "\u0640" or "\u064b" <= ch <= "\u0652" or ch == "\u0670" or "\u0591" <= ch <= "\u05c7" and kind == "Mn":
            continue
        elif kind == "Mn" and (base < "\u0400" or "\u1e00" <= base <= "\u1fff"
                               or "\u0400" <= base <= "\u052f" and (ch in "\u0300\u0301" or base == "е" and ch == "\u0308")):
            continue
        else:
            out.append(ch)
            base = base if kind[0] == "M" else ch
    return unicodedata.normalize("NFC", "".join(out)).translate(_OTHER_LETTERS)


class _Drop(dict):
    """For ``str.translate``: every mark and hidden character goes, each letter as ``_OTHER_LETTERS`` has it. Filled as letters come."""

    def __missing__(self, code: int) -> str | int | None:
        gone = code == 0x640 or unicodedata.category(chr(code)) in ("Mn", "Cf")
        self[code] = got = None if gone else _OTHER_LETTERS.get(code, code)
        return got


_DROP = _Drop()


def _bare(text: str) -> str:
    """``text`` without any mark, quicker than ``_plain`` and coarser: a word that stands in a text has its letters in the text's ``_bare``
    ones, so a text without them needs no closer look."""
    if text.isascii():
        return text.lower()
    return unicodedata.normalize("NFD", unicodedata.normalize("NFKC", text).casefold()).translate(_DROP)


@functools.lru_cache(maxsize=4096)
def _tokens(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The words of ``text`` in ``_plain`` letters, and what stands before each of them."""
    s = _plain(text)
    words: list[str] = []
    gaps: list[str] = []
    gap, last = "", ""        # last: the kind of the word that is being read, "" when none is
    upto = 0                  # the text before this place is read
    for i, ch in enumerate(s):
        if i < upto:
            continue
        kind = unicodedata.category(ch)[0]
        if last == "word" and ch in "+#" and s[i - 1].isalpha() and gaps[-1][-1:] not in ("+", "#") and (m := _MARKS.match(s, i)) \
                and (len(m[0]) == 2 or not s[m.end():m.end() + 1].isalnum()):   # "blue+white" and "sold#12" are two words
            words[-1] += m[0]
            upto, last = m.end(), ""
        elif last and kind == "M":
            words[-1] += ch
        elif last == "word" and ch in "'’" and s[i - 1] == "n" and s[i + 1:i + 2] == "t" and not s[i + 2:i + 3].isalnum():   # isn't
            words[-1] += "'"
        elif kind not in "LN":
            gap, last = gap + ch, ""
        else:
            now = "one" if _SPACELESS.match(ch) else "katakana" if _KATAKANA.match(ch) else "word"
            if now == last != "one":
                words[-1] += ch
            else:
                words.append(ch)
                gaps.append(gap)
            gap, last = "", now
    return tuple(words), tuple(gaps)


_DENY = tuple(_tokens(w)[0] for w in _NOT)


def _joined(gap: str) -> bool:
    """Whether nothing but spaces and hyphens stands between two words."""
    return not gap.strip(" -\u2010\u2011")


def _denied(words: tuple[str, ...], gaps: tuple[str, ...], at: int) -> bool:
    """Whether a word for "not" stands straight before the word ``at``, with no other punctuation than a hyphen on the way."""
    if not at or not _joined(gaps[at]):
        return False
    before = words[at - 1]
    if before in _PREFIX and gaps[at] in _HYPHENS:
        return True
    if before == "no" and words[at][0].isdigit():   # number 5
        return False
    if before == "plus" and at > 2 and words[at - 3] in ("n", "ne"):   # "n'est plus réservé", and not "le plus vendu"
        return True
    if before.endswith("n't") or any(words[max(0, at - len(d)):at] == d for d in _DENY):
        return True
    return before in _BETWEEN and _denied(words, gaps, at - 1)


def _shared(words: tuple[str, ...], gaps: tuple[str, ...], at: int) -> bool:
    """Whether the word ``at`` is the second of two after one "not": "not sold or reserved", "not sold/reserved"."""
    if at and words[at - 1] in _OR and _joined(gaps[at]) and _joined(gaps[at - 1]):
        first = at - 2
    elif at and gaps[at].strip(" ") == "/":
        first = at - 1
    else:
        return False
    for j in range(first, max(-1, first - _OR_REACH), -1):
        if _denied(words, gaps, j):
            return True
        if not _joined(gaps[j]):
            return False
    return False


def _answered_no(words: tuple[str, ...], gaps: tuple[str, ...], end: int) -> bool:
    """Whether "no" is the answer to the word that ends before ``end``: "Sold: no", and not "Sold: no reserve" or "Sold: No. 5"."""
    if end >= len(words) or words[end] not in _ANSWER or gaps[end].strip() not in (":", "?", "=", "?:"):
        return False
    if end + 1 == len(words):
        return True
    after = gaps[end + 1]
    number = after.strip(" ") in (".", "\u00b0", "#") and words[end + 1][0].isdigit()
    return bool(after.strip(" ")) and after not in _HYPHENS and not number


def stands_in(word: str, text: str) -> bool:
    """Whether ``word`` counts in ``text`` by the rule above."""
    want, _ = _tokens(word)
    words, gaps = _tokens(text)
    n = len(want)
    return bool(n) and any(words[i:i + n] == want and not _denied(words, gaps, i) and not _shared(words, gaps, i)
                           and not _answered_no(words, gaps, i + n) for i in range(len(words) - n + 1))


def set_apart(word: str, text: str) -> bool:
    """Whether every place where ``word`` stands in ``text`` may be shutting it out: "outside Serbia", "all except Serbia", "Serbia
    excluded", "not in Serbia". English only, and on the side of doubt: a condition answers "unclear" for it, so the row stays, marked.
    ``leave_out`` does not use it."""
    want, _ = _tokens(word)
    words, gaps = _tokens(text)
    n = len(want)
    places = [i for i in range(len(words) - n + 1) if words[i:i + n] == want]
    return bool(n and places) and all(_shut_out(words, gaps, want, i) for i in places)


def _shut_out(words: tuple[str, ...], gaps: tuple[str, ...], want: tuple[str, ...], at: int) -> bool:
    end = at + len(want)
    after = end + 1 if end < len(words) and words[end] in ("is", "are", "being") else end
    if after < len(words) and words[after] == "not":
        after += 1
    shut = words[after:after + 1] in (("excluded",), ("excepted",), ("ineligible",)) or words[after - 1:after + 1] == ("not", "eligible")
    if shut and not any(_STOP.search(g) for g in gaps[end:after + 1]):
        return True
    near = words[max(0, at - 3):at - 1]
    if at and words[at - 1] in ("in", "to", "from", "for") and any(w == "not" or w.endswith("n't") for w in near) \
            and not ("only" in near or "just" in near):
        return True
    but = at - 2 if at > 1 and words[at - 1] == "in" else at - 1      # "anywhere but Serbia", not "remote, but Serbia only"
    if but > 0 and words[but] == "but" and _joined(gaps[but]):
        return True
    for j in range(at - 1, max(-1, at - 1 - _OUT_REACH), -1):
        if words[j:j + len(want)] == want or _STOP.search(gaps[j + 1]) and words[j] != "excl":   # another place of it, or another sentence
            return False
        if words[j] in _OUT or words[j:j + 2] == ("other", "than"):
            return True
    return False


def is_there(word: str, text: str) -> bool:
    """Whether the word stands in ``text`` at all, also where a "not" or a "no" speaks of it and ``stands_in`` does not count it."""
    want, words = _tokens(word)[0], _tokens(text)[0]
    return bool(want) and any(words[i:i + len(want)] == want for i in range(len(words) - len(want) + 1))


@functools.lru_cache(maxsize=4096)
def _letters(word: str) -> tuple[str, ...]:
    """What a text's ``_bare`` letters must hold before ``word`` can stand in it."""
    return tuple(_bare(w.partition("'")[0]) for w in _tokens(word)[0])


def same(word: str) -> tuple[str, ...]:
    """What the rule compares of a word: two words with the same are one."""
    return _tokens(word)[0]


def refusal(word: Any) -> str:
    """Why an order may not name ``word``, or ""."""
    if not isinstance(word, str):
        return f"{repr(word)[:MAX_LEN]} is not text; put quotes around it"
    if not word.strip() or len(word.strip()) > MAX_LEN or not all(c.isprintable() or c in "\u200c\u200d" for c in word.strip()):
        return f"{word[:MAX_LEN + 1]!r} must be text of 1 to {MAX_LEN} characters on one line"
    if "," in word:
        return f"{word!r} must be one word or phrase, without a comma"
    if sum(unicodedata.category(c)[0] in "LN" for c in word) < MIN_LETTERS and not any(w[-1] in "+#" for w in same(word)):   # C++, C#
        return f"{word!r} needs at least two letters or digits, because punctuation is not compared and one letter would hit by chance"
    return ""


def found(leave_out: dict[str, list[str]], fields: dict[str, Any]) -> list[dict[str, str]]:
    """The words of ``leave_out`` that count in a row's ``fields``, each as ``{"field", "word"}``; [] when the row stays. The items of a
    list are read one by one."""
    out = []
    for name, words in leave_out.items():
        cell = fields.get(name)
        texts = [t for t in (cell if isinstance(cell, list) else [cell]) if isinstance(t, str)]
        bare = [(t, _bare(t)) for t in texts]
        out += [{"field": name, "word": w} for w in words if any(all(x in b for x in _letters(w)) and stands_in(w, t) for t, b in bare)]
    return out


def split(leave_out: dict[str, list[str]], rows: list[dict]) -> tuple[list[dict], dict]:
    """(the rows that stay, ``{"line", "words", "rows"}``): each word with the number of rows it was found in, and the rows that go, each
    with the words that did it under ``by``."""
    stay, go = [], []
    for r in rows:
        by = found(leave_out, r["fields"])
        if by:
            go.append({**r, "by": by})
        else:
            stay.append(r)
    words = [{"field": n, "word": w, "rows": sum({"field": n, "word": w} in r["by"] for r in go)} for n, ws in leave_out.items() for w in ws]
    line = f"{len(go)} row{'' if len(go) == 1 else 's'} left out by the order's words: {counts(words)}"
    return stay, {"line": line + (" (some rows have more than one)" if any(len(r["by"]) > 1 for r in go) else ""), "words": words, "rows": go}


def named(by: dict) -> str:
    return f"{by['field']} “{by['word']}”"


def counts(words: list[dict]) -> str:
    return ", ".join(f"{named(w)} {w['rows']}" for w in words)
