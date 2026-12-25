# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Does a Hacker News comment offer its writer's own work (a person, or their team or agency)?

Such a comment is not stored at all (``ingest``), and the sweep and ``forget person`` remove the ones stored before. Dropping
is chosen over redacting because nothing here reads them, and no pattern finds a name or a home address in running text.

The patterns are English and follow the threads' own habits: the "SEEKING WORK" header, the "Who wants to be hired?" form,
and a few first-person phrases. A self-offer worded another way is kept. A company's post that only mentions the words
("no SEEKING WORK replies") is not one.
"""
from __future__ import annotations

import re

# A request for freelancers: demand, whatever it says further on.
_WANTED = re.compile(r"^[\W_]*seeking\s*-?\s*freelancers?\b", re.IGNORECASE)
# "SEEKING WORK" opens the comment, or follows a separator near its start ("Remote | SEEKING WORK"). Elsewhere it is a mention.
_SEEKING = r"seeking\s*-?\s*(?:(?:freelance|contract|remote|part[- ]time)\s+)?(?:work|gigs)(?![\w-])"
_HEADER = re.compile(r"^(?:[\W_]*|[^.!?]{0,60}?[|/\-–—:\])]\s*\**)" + _SEEKING, re.IGNORECASE)
# The header in capitals with its field separator, wherever it stands ("We are a small shop. SEEKING WORK | React").
_BAR = re.compile(r"\bSEEKING\s+WORK\s*\|")
# The two lines of the "Who wants to be hired?" form that a job post does not have.
_FORM = re.compile(r"\bwilling to relocate\s*:|\br[ée]sum[ée]\s*/\s*cv\s*:", re.IGNORECASE)
_I = r"\bI(?:['’]m|\s+am)\s+(?:(?:currently|actively|now|also)\s+)?"
_PHRASES = (
    # "I'm looking for a new role". The noun must be the thing sought: "a contract developer", "a project manager" are not.
    _I + r"(?:(?:a|an)\s+[\w /+-]{1,40}?\s+)?(?:looking\s+for|searching\s+for|seeking)\s+(?:(?:a|an|my\s+next)\s+)?"
    r"(?:(?:new|junior|senior|full[- ]time|part[- ]time|remote|contract|freelance|entry[- ]level)\s+)*"
    r"(?:job|role|position|work|opportunit(?:y|ies)|gigs?|projects?|clients|internship)\b"
    r"(?!\s+(?:manager|lead|owner|engineer|developer|designer|partner))",
    _I + r"(?:available\s+(?:for\s+(?:hire|work|freelance|contract|projects|new)|immediately)"
    r"|open\s+to\s+(?:new\s+)?(?:opportunit(?:y|ies)|work|roles|offers|positions))",
    r"\bhire\s+me\b",
    r"\bwe(?:['’]re|\s+are)\b[^.!?]{0,30}?\b(?:available\s+for\s+(?:new\s+)?(?:projects|work|clients|contracts|hire)"
    r"|taking\s+on\s+new\s+(?:clients|projects))",
)
_FIRST_PERSON = re.compile("|".join(_PHRASES), re.IGNORECASE)


def is_self_offer(text: str | None) -> bool:
    text = (text or "").strip()
    if not text or _WANTED.match(text):
        return False
    return bool(_HEADER.match(text) or _BAR.search(text) or _FORM.search(text) or _FIRST_PERSON.search(text))
