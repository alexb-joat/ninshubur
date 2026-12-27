# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Does a Hacker News comment offer its writer's own work (a person, or their team or agency)?

Such a comment is not stored at all (``ingest``). Ones stored before are removed only by a person: ``ninshubur sweep`` or
``forget person``; the hourly sweep leaves them. Dropping
is chosen over redacting because nothing here reads them, and no pattern finds a name or a home address in running text.

The patterns are English and follow the threads' own habits: the "SEEKING WORK" header, the "Who wants to be hired?" form,
and a few first-person phrases. A self-offer worded another way is kept. A company's post that only mentions the words
("no SEEKING WORK replies") is not one, and a post shaped "Company | Role | ..." is judged by the
"SEEKING WORK" header and, when it has no hiring words, by "I am ..." phrases.
"""
from __future__ import annotations

import re

# A request for freelancers: demand, whatever it says further on.
_WANTED = re.compile(r"^[\W_]*seeking\s*-?\s*freelancers?\b", re.IGNORECASE)
# "SEEKING WORK" opens the comment, or follows a separator near its start ("Remote | SEEKING WORK"). Elsewhere it is a mention.
_SEEKING = r"seeking\s*-?\s*(?:(?:freelance|contract|remote|part[- ]time)\s+)?(?:work|gigs)(?![\w-])(?!\s+(?:authori[sz]ation|visa|permit|samples?))"
_HEADER = re.compile(r"^(?:[\W_]*|[^.!?]{0,60}?[|/\-–—:\])]\s*\**)" + _SEEKING, re.IGNORECASE)
# The header in capitals with its field separator, wherever it stands ("We are a small shop. SEEKING WORK | React").
_BAR = re.compile(r"\bSEEKING\s+WORK\s*\|")
# The two lines of the "Who wants to be hired?" form that a job post does not have.
_FORM = re.compile(r"\bwilling to relocate\s*:|\br[ée]sum[ée]\s*/\s*cv\s*:", re.IGNORECASE)
_I = r"\bI(?:['’]m|\s+am)\s+(?:(?:currently|actively|now|also)\s+)?"
# Words a company's post uses and a person offering themselves in the "Company | Role" shape does not.
_HIRING = re.compile(r"\bapply\b|\bwe(?:['’]re|\s+are)\s+(?:hiring|looking\s+for)\b|\b(?:jobs|careers|hiring|hr)@|/(?:careers|jobs)\b"
                     r"|\b(?:join\s+(?:us|our)|open\s+(?:roles|positions))\b", re.IGNORECASE)
# Up to a few free words before the noun ("a Senior Backend Engineer role"); a preposition ends the run ("a developer for this role").
_FREE = r"(?:(?!(?:for|to|who|in|on|with|of|at|and|or)\b)[\w+#./-]+\s+)"
_PHRASES = (
    # "I'm looking for a new role". The noun must be the thing sought: "a contract developer", "a project manager" are not.
    _I + r"(?:(?:a|an)\s+[\w /+-]{1,40}?\s+)?(?:looking\s+for|searching\s+for|seeking)\s+(?:(?:a|an|my\s+next)\s+)?"
    r"(?:(?:new|junior|senior|full[- ]time|part[- ]time|remote|contract|freelance|entry[- ]level)\s+)*"
    r"(?:job|role|position|work|opportunit(?:y|ies)|gigs?|projects?|clients|internship)\b"
    r"(?!\s+(?:manager|lead|owner|engineer|developer|designer|partner|samples?))",
    _I + r"(?:(?:a|an)\s+[\w /+-]{1,40}?\s+)?(?:looking\s+for|searching\s+for|seeking)\s+"
    r"(?:(?:a|an|my\s+next)\s+" + _FREE + r"{0,3}?(?:job|role|position)"
    r"|(?:remote|contract|freelance|full[- ]time|part[- ]time)\s+" + _FREE + r"{0,2}?(?:work|job|role|position))\b"
    r"(?!\s+(?:manager|lead|owner|engineer|developer|designer|partner|samples?))",
    _I + r"(?:available\s+(?:for\s+(?:hire|work|freelance|contract|projects|new\s+(?:projects|work|clients|contracts|roles))|immediately)"
    r"|open\s+to\s+(?:new\s+)?(?:opportunit(?:y|ies)|work|roles|offers|positions))",
)
# Phrases that a company's post can hold without offering anyone: not applied to the "Company | Role" shape.
_LOOSE = (
    r"\bhire\s+me\b(?![-\w])",
    r"\bwe(?:['’]re|\s+are)\b[^.!?]{0,30}?\b(?:available\s+for\s+(?:new\s+)?(?:projects|work|clients|contracts|hire)"
    r"|taking\s+on\s+new\s+(?:clients|projects))",
)
_SINGULAR = re.compile("|".join(_PHRASES), re.IGNORECASE)      # "I am ...": a person speaking
_ANY = re.compile("|".join(_LOOSE), re.IGNORECASE)


def _patterns(text: str) -> tuple[re.Pattern, ...]:
    """What makes ``text`` a self-offer. The hiring threads' "Company | Role | ..." post is judged by the "SEEKING WORK"
    header and, when it has no hiring words (a person can use that shape too), by "I am ..." phrases."""
    from .adapters.hn import company_of  # here: that module imports this one

    head = company_of(text)
    if not head or ":" in head or re.search(r"^(?:I\b|location\b|remote\b)|seeking", head, re.IGNORECASE):
        return (_HEADER, _BAR, _FORM, _SINGULAR, _ANY)
    return (_HEADER,) if _HIRING.search(text) else (_HEADER, _SINGULAR)


def offer_words(text: str | None) -> str | None:
    """The words of ``text`` that make it a self-offer, or None when it is none."""
    text = (text or "").strip()
    if not text or _WANTED.match(text):
        return None
    for rx in _patterns(text):
        if m := rx.search(text):
            return " ".join(m.group(0).split()).strip(" |*")
    return None


def is_self_offer(text: str | None) -> bool:
    return offer_words(text) is not None
