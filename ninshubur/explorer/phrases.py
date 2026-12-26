# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The words a page uses to say it holds nothing, by cause. English only.

Source: written for this repository from the failure pages of its own checks of 25 Dec 2026 and the common wording of
challenge, sign-in, consent and error pages; no third-party list is copied. Each pattern here can hide a good page, so it
is narrow: ``HEADS`` must be a whole part of the title or first heading (parts are split at ``|``, ``-`` and dots between
words), ``BODIES`` may appear anywhere in the text of a short page only."""
from __future__ import annotations

import re

_REST = r"[\s.!…:]*"  # a whole part: nothing but punctuation may follow


def _heads(p: str) -> re.Pattern:
    return re.compile(rf"(?:{p}){_REST}", re.I)


# In the order asked: the first cause that matches names the page.
HEADS = (
    ("page_bot_check", _heads(r"just a moment|client challenge|checking your browser|(please )?verify(ing)? (that )?(you are|you're|your)"
                              r"( a)? (human|browser)|are you (a )?(human|robot)|security check|access denied"
                              r"|making sure you('re| are) not a (ro)?bot")),
    ("page_login_wall", _heads(r"(please )?(sign|log)[ -]?in( (to|with) [\w .'&-]{1,30}| to continue)?|login( required)?")),
    ("page_consent_wall", _heads(r"before you continue( to [\w .'-]{1,30})?")),
    ("page_not_found", _heads(r"((oops|sorry|whoops)[!,.]*\s+)?"
                              r"((error )?404( error)?|(404[ :–-]*)?(page |file )?not found|(sorry, )?(we (can't|cannot|couldn't) find"
                              r" (that|this|the) page|"
                              r"we (can(’|'|no)t|couldn't) find that|(that|this) page (can't|cannot|could not) be found|page (does not|doesn't) exist))")),
    ("page_maintenance", _heads(r"(we(’|'| a)re )?(down|closed) for (scheduled )?maintenance|(we('ll| will) )?be (right )?back soon"
                                r"|back soon|((site|service) (is )?)?temporarily unavailable")),
)
BODIES = (
    ("page_bot_check", re.compile(r"checking your browser before|complete the (security check|challenge|captcha) (below )?to "
                                  r"(continue|access)|verify(ing)? (that )?you are (a )?human", re.I)),
    ("page_login_wall", re.compile(r"you (must|have to|need to) (be logged in|log in|sign in) to (view|see|access|continue)|"
                                   r"please (log|sign) ?in to (view|see|access|continue)", re.I)),
    ("page_login_wall", re.compile(r"^you (have|need|must) (to )?be logged in", re.I)),
    ("page_consent_wall", re.compile(r"(agree|accept)( all)? and continue( reading)? with (advertising|ads|cookies)", re.I)),
    ("page_not_found", re.compile(r"^no such (item|page)\.?$", re.I)),
    ("page_not_found", re.compile(r"page you (asked for|requested|are looking for|were looking for|.re looking for)"
                                  r"[^.]{0,60}(does not|doesn.t|no longer) exists?|page you[^.]{0,40}(could not|cannot|can.t) be found",
                                  re.I)),
    ("page_closed", re.compile(r"no longer accepting applications|(this )?(position|role|vacancy) has (now )?been filled(?! +(by|after)\b)|"
                               r"(this )?job (posting |advert )?(is|has been) (now )?closed|applications (are|have) (now )?closed|"
                               r"this (job|position) is no longer (available|open)", re.I)),
)
