# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The words an order doesn't want: ``leave_out: {status: [sold, reserved]}`` keeps a row with such a word in that field out of the table.

The rule, for each field of an order's ``leave_out`` (``found``):

* a word counts when it stands in the cell as a whole word, a phrase when its words stand there in a row. Capitals, accents and
  punctuation don't matter: ``sold out`` is in "SOLD-OUT", ``sold`` is not in "Unsold". Nothing in a word is a pattern;
* it doesn't count straight after a word for "not" (``_NOT``), or with one of ``_BETWEEN`` between them: "not sold", "not yet sold";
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
        "ne", "nije", "nisu", "није", "нису", "neni", "nem", "δεν", "μη", "غير", "لم", "ليس", "לא", "नहीं", "未", "不", "没", "沒", "非", "ไม่")
_BETWEEN = ("yet", "been", "encore", "ancora", "todavia", "aun", "ainda", "jos", "још", "ще", "еще")
_PREFIX = ("un", "non")  # with a hyphen after it: "un-sold" (alone, "un" is an article: "un fourgon")
_SPACELESS = re.compile("[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3005-\u3007\u3040-\u309f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]")
_KATAKANA = re.compile("[\u30a0-\u30fa\u30fc-\u30ff]")
_OTHER_LETTERS = str.maketrans({"ı": "i", "ł": "l", "ø": "o", "đ": "d"})   # an accent that Unicode keeps as a part of the letter


def _plain(text: str) -> str:
    """``text`` in small letters without accents: of Latin and Greek letters all, of Cyrillic the stress marks and the dots of ё, of Arabic
    and Hebrew the vowel points. In other scripts a mark is a part of the letter and stays (Hindi, Thai, Japanese)."""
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


@functools.lru_cache(maxsize=4096)
def _tokens(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The words of ``text`` in ``_plain`` letters, and what stands before each of them."""
    s = _plain(text)
    words: list[str] = []
    gaps: list[str] = []
    gap, last = "", ""        # last: the kind of the word that is being read, "" when none is
    for i, ch in enumerate(s):
        kind = unicodedata.category(ch)[0]
        if last and kind == "M":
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


def _denied(words: tuple[str, ...], gaps: tuple[str, ...], at: int) -> bool:
    """Whether a word for "not" stands straight before the word ``at``, with no other punctuation than a hyphen on the way."""
    if not at or gaps[at].strip(" -\u2010\u2011"):
        return False
    before = words[at - 1]
    if before in _PREFIX and gaps[at] in ("-", "\u2010", "\u2011"):
        return True
    if before.endswith("n't") or any(words[max(0, at - len(d)):at] == d for d in _DENY):
        return True
    return before in _BETWEEN and _denied(words, gaps, at - 1)


def stands_in(word: str, text: str) -> bool:
    """Whether ``word`` counts in ``text`` by the rule above."""
    want, _ = _tokens(word)
    words, gaps = _tokens(text)
    n = len(want)
    return bool(n) and any(words[i:i + n] == want and not _denied(words, gaps, i) for i in range(len(words) - n + 1))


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
    if sum(unicodedata.category(c)[0] in "LN" for c in word) < MIN_LETTERS:
        return f"{word!r} needs at least two letters or digits, because punctuation is not compared and one letter would hit by chance"
    return ""


def found(leave_out: dict[str, list[str]], fields: dict[str, Any]) -> list[dict[str, str]]:
    """The words of ``leave_out`` that count in a row's ``fields``, each as ``{"field", "word"}``; [] when the row stays. The items of a
    list are read one by one."""
    out = []
    for name, words in leave_out.items():
        cell = fields.get(name)
        texts = [t for t in (cell if isinstance(cell, list) else [cell]) if isinstance(t, str)]
        out += [{"field": name, "word": w} for w in words if any(stands_in(w, t) for t in texts)]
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
