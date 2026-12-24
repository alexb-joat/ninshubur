# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Relevance of an item to a profile. Phase 1 is lexical + recency + source reputation.

When embeddings are unavailable the weights renormalise so a strong lexical match can still
clear the threshold: lexical 0.70, recency 0.20, reputation 0.10. With embeddings (Phase 2):
0.35 / 0.35 / 0.20 / 0.10 as in the plan.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

from ..profiles import MARKS, Profile

HALF_LIFE_DAYS = {"service_request": 7, "social": 7, "thread": 7, "pain": 14, "news": 14, "hiring": 21,
                  "tooling": 30, "discovery": 30, "event": 45, "incident": 1, "status_component": 1}


@dataclass(frozen=True)
class Relevance:
    score: float
    lexical: float
    recency: float
    reputation: float
    embedding: float | None
    matched: tuple[str, ...]
    negatives: tuple[str, ...]

    def parts(self) -> dict:
        return {"lexical": round(self.lexical, 3), "recency": round(self.recency, 3), "reputation": round(self.reputation, 3),
                "embedding": None if self.embedding is None else round(self.embedding, 3),
                "matched": list(self.matched), "negatives": list(self.negatives)}


# Scripts that put no space between words: Thai, Lao, Myanmar, Khmer, kana and Han. The letter beside a word there says nothing.
_NO_SPACES = ("\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3005-\u3007\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf"
              "\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f\U00020000-\U0003ffff")
# Scripts that write articles, particles or the next noun onto a word: Hebrew, Arabic and Korean.
_ATTACHED = "\u0590-\u06ff\u0750-\u077f\u1100-\u11ff\uac00-\ud7af"
# Half a syllable is no word: no vowel sign or tone mark may follow (Hebrew and Arabic ones are optional in writing, so they may),
# and no Thai or Lao vowel written before its consonant, or joiner of a Khmer or Myanmar cluster, may stand in front.
_WHOLE_BEFORE = "(?<![\u0e40-\u0e44\u0ec0-\u0ec4\u1039\u17d2])"
_WHOLE_AFTER = f"(?!(?![\u0590-\u06ff])[{MARKS}\u0e30\u0e32\u0e33\u0e45\u0eb0\u0eb2\u0eb3])"
# What a title of four to six letters may end in and still be the same title: plural, feminine and case endings of European
# languages and Turkish. "Cookie", "Internal" and "Nursery" are other words.
_ENDING = "(?:e?s|e|e?n|in|innen|er|a|as|ka|[iıuü]|s[iıuü]|l[ae]r[iı]?|[\u0400-\u04ff]{1,3})?"


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text.lower())


def _before(first: str, joined: str) -> str:
    """What has to stand in front of a word that starts with ``first``: no other letter, unless it is of a ``joined`` script."""
    if re.match(f"[{joined}]", first):
        return _WHOLE_BEFORE
    return rf"(?<![^\W{joined}])(?:(?<![{MARKS}])|(?<=[{joined}\u0590-\u06ff]))"


def _after(last: str, joined: str) -> str:
    """The same for what follows a word that ends with ``last``."""
    return _WHOLE_AFTER if re.match(f"[{joined}]", last) else rf"(?![^\W{joined}])" + _WHOLE_AFTER


@lru_cache(maxsize=4096)
def _term_re(term: str) -> re.Pattern:
    """A keyword as a whole word of the folded text; next to a script without spaces its edges can't be checked further."""
    term = _fold(term)
    before = _before(term[0], _NO_SPACES) if re.match(r"\w", term) else r"(?<!\w)"
    after = _after(term[-1], _NO_SPACES) if re.search(rf"[\w{MARKS}]\Z", term) else r"(?!\w)"
    return re.compile(before + re.escape(term) + after)


@lru_cache(maxsize=4096)
def _title_re(title: str) -> re.Pattern:
    title = _fold(title)
    before = after = ""  # no rule beside a sign: ".NET" is in "ASP.NET", "C++" in "C++20"
    if first := re.match(rf"[\w{MARKS}]+", title):
        before = _before(title[0], _NO_SPACES + _ATTACHED)
        if len(first[0]) >= 4:  # the end of a compound ("Vertriebsleiter", "Cofounder"), but not "Director" for "Rector"
            before = rf"(?:{before}|(?<=[a-z\u00df-\u052f]{{3}})|(?<=\bco))"
    if last := re.search(rf"[\w{MARKS}]+\Z", title):
        if len(last[0]) >= 7:  # long enough to start a compound: "Vertrieb" in "Vertriebsleiter", "Engineer" in "Engineering"
            after = _WHOLE_AFTER
        else:
            after = (_ENDING if len(last[0]) >= 4 else "s?") + _after(title[-1], _NO_SPACES + _ATTACHED)
    return re.compile(before + re.escape(title) + after)


def title_in(title: str, text: str) -> bool:
    """Whether a job title of a profile is in ``text`` as a word: also in the plural, with another ending, or as part of a
    compound, but a short one never inside another word ("CTO" is not in "Director")."""
    return bool(_title_re(title).search(_fold(text)))


def lexical(text: str, profile: Profile) -> tuple[float, tuple[str, ...], tuple[str, ...]]:
    low = _fold(text or "")
    if not low:
        return 0.0, (), ()
    matched = tuple(t for t in dict.fromkeys(profile.all_terms()) if _term_re(t).search(low))
    negatives = tuple(t for t in profile.negative_keywords if _term_re(t).search(low))
    if not matched:
        score = 0.0
    else:
        score = min(1.0, 0.45 + 0.2 * (len(matched) - 1))
    score = max(0.0, score - 0.3 * len(negatives))
    return score, matched, negatives


def recency(published_at: float | None, kind: str, now: float) -> float:
    if published_at is None:
        return 0.5
    age_days = max(0.0, (now - published_at) / 86400)
    hl = HALF_LIFE_DAYS.get(kind, 14)
    return math.pow(0.5, age_days / hl)


def score(text: str, kind: str, published_at: float | None, reputation: float, profile: Profile, now: float,
          embedding: float | None = None) -> Relevance:
    lex, matched, negatives = lexical(text, profile)
    rec = recency(published_at, kind, now)
    rep = max(0.0, min(1.0, reputation))
    if embedding is None:
        s = 0.70 * lex + 0.20 * rec + 0.10 * rep
    else:
        s = 0.35 * lex + 0.35 * embedding + 0.20 * rec + 0.10 * rep
    return Relevance(round(min(1.0, s), 4), lex, rec, rep, embedding, matched, negatives)
