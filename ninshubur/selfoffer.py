# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Which Hacker News comments are stored: a company's job ad and a request to hire (``sort_comment``), nothing else.

``is_self_offer`` is the rule for comments already stored: does the comment offer its writer's own work (a person, or
their team or agency)? It never names one that the gate would store. Ones stored before are removed only by a person: ``ninshubur sweep``
or ``forget person``; the hourly sweep leaves them. Dropping is chosen over redacting because nothing here reads them, and
no pattern finds a name or a home address in running text. The rest of this text is about ``is_self_offer``.

The patterns are English and follow the threads' own habits: the "SEEKING WORK" header, the "Who wants to be hired?" form,
and first-person phrases. Then, only in a text without a word of someone who hires, wider wordings, and the writer's own
address or number in a comment that says no "we" (this can drop a harmless reply that gives an address: missing a person is
the worse mistake). It misses a self-offer worded another way, or in another language without an address. A company's post
that only mentions the words
("no SEEKING WORK replies") is not one, and a post shaped "Company | Role | ..." is judged by the
"SEEKING WORK" header and, when it has no hiring words, by "I am ..." phrases.
"""
from __future__ import annotations

import re

# A request for freelancers: demand, whatever it says further on.
_WANTED = re.compile(r"^(?:[^|]{0,60}\|)?[\W_]*seeking\s*-?\s*freelancers?\b", re.IGNORECASE)
# "SEEKING WORK" opens the comment, or follows a separator near its start ("Remote | SEEKING WORK"). Elsewhere it is a mention.
_SEEKING = (r"seeking\s*-?\s*(?:(?:a|freelance|contract|remote|full[- ]time|part[- ]time)\s+){0,2}"
            r"(?:work|gigs|jobs?|projects|employment)(?![\w-])(?!\s+(?:authori[sz]ation|visa|permit|samples?))")
_HEADER = re.compile(r"^(?:[\W_]*|.{0,60}?[|/\-–—:\]).!?]\s*\**)" + _SEEKING, re.IGNORECASE)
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
    r"(?!\s+(?:manager|lead|owner|engineer|developer|designer|partner|samples?|descriptions?|done)|-life)",
    _I + r"(?:(?:a|an)\s+[\w /+-]{1,40}?\s+)?(?:looking\s+for|searching\s+for|seeking)\s+"
    r"(?:(?:a|an|my\s+next)\s+" + _FREE + r"{0,3}?(?:job|role|position)"
    r"|(?:remote|contract|freelance|full[- ]time|part[- ]time)\s+" + _FREE + r"{0,2}?(?:work|job|role|position))\b"
    r"(?!\s+(?:manager|lead|owner|engineer|developer|designer|partner|samples?|descriptions?|done)|-life)",
    _I + r"(?:available\s+(?:for\s+(?:hire|work|freelance|contract|projects|new\s+(?:projects|work|clients|contracts|roles))"
    r"|immediately(?!\s+for\s+(?:a\s+)?(?:calls?|chats?|questions|interviews?)\b))"
    r"|open\s+to\s+(?:new\s+)?(?:opportunit(?:y|ies)|work(?!\s+(?:permits?|visas?)\b)|roles|offers|positions))",
)
# Phrases that a company's post can hold without offering anyone: not applied to the "Company | Role" shape.
_LOOSE = (
    r"\bhire\s+me\b(?![-\w])",
    r"\bwe(?:['’]re|\s+are)\b[^.!?]{0,30}?\b(?:available\s+for\s+(?:new\s+)?(?:projects|work|clients|contracts|hire)"
    r"|taking\s+on\s+new\s+(?:clients|projects))",
)
_SINGULAR = re.compile("|".join(_PHRASES), re.IGNORECASE)      # "I am ...": a person speaking
_ANY = re.compile("|".join(_LOOSE), re.IGNORECASE)

# Words of someone who hires. Where one stands, none of the wider patterns below is tried: a company's post holds many of them.
_EMPLOYER = re.compile(
    r"\b(?:we|i)(?:['’]re|['’]m|\s+are|\s+am)?\s+(?:\w+\s+)?(?:hiring|need|recruiting)\b"
    r"|(?<!\banyone )(?<!\banybody )\bhiring\b(?!\s+(?:managers?|threads?))|\bbudget\b|\bsalary\b"
    r"|\b(?:your|include\s+an?)\s+(?:\w+\s+)?(?:cv|r[ée]sum[ée]|portfolio|rates?)\b|\b(?:cv|r[ée]sum[ée]|portfolio)\s+(?:to\b|required)"
    r"|\bthe\s+(?:application|team|post|company|form)\b|^role\s*:|\bpaid\b|\bwork\s+(?:to\s+be\s+)?done\b|\bwho\s+can\b|\b(?:is\s+)?any(?:one|body)\s+available\b"
    r"|\b(?:need|want|looking\s+for)\s+(?:some\s+)?(?:help|to\s+(?:bring\s+in|hire))\b|\bopenings?\s*:|\bgrowing\s+the\s+team\b"
    r"|\b(?:company|job|salary)\s*:|\b(?:jobs|careers|hiring|hr|talent|apply)@|/(?:careers|jobs)\b|\bapply\s*(?::|here\b|at\b|via\b)"
    r"|\b(?:looking\s+for|seeking|searching\s+for|needs?)\s+(?:an?|two|three|another|some|experienced)\s+(?:[\w+#./-]+\s+){0,4}?"
    r"(?:(?:developer|engineer|designer|writer|editor|marketer|contractor|freelancer|manager|analyst|intern|agency)s?\b"
    r"(?!\s+(?:job|role|position|internship|work|gig))|person\b)"
    r"|\b(?:someone|somebody|people)\s+(?:who|to|with|available|open)\b|\bjoin\s+(?:us|our)\b|\bopen\s+(?:roles|positions?)\b", re.IGNORECASE)
# Numbers that are no phone number. Each shape is kept narrow: a phone number taken for a date is stored with the comment.
_MONTH, _DAY, _YEAR = r"(?:1[0-2]|0?[1-9])", r"(?:3[01]|[12]\d|0?[1-9])", r"(?:19|20)\d\d"
_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_DASH = "[-\u2010-\u2015\u2212]"  # the hyphen, the longer dashes and the minus sign
_SEP = "[-./\u2010-\u2015\u2212]"
_TO = " ?" + _DASH + " ?"
_NOT_PHONE = "|".join((
    _YEAR + _TO + _MONTH + "(?:" + _TO + _DAY + r")?(?!\d|" + _DASH + r"\d)",      # 2026-11-03, 2026-11
    _DAY + _SEP + _DAY + _SEP + _YEAR + r"(?!\d|[.-]\d| \d{3})",                  # 03.11.2026, 11-03-2026, 03/11/2026
    _DAY + "/" + _DAY + r"(?!\d|(?:[ .-]\d\d){3})",                               # 11/29; 06/12 34 56 78 is a phone number
    r"(?:" + _MONTH + "/" + _YEAR + "|" + _YEAR + r"/(?:\d\d){1,2}|" + _YEAR + r"/\d)(?!\d)",  # 11/2026, 2026/11/03, 2025/26
    _YEAR + _TO + _YEAR + r"(?!\d|" + _DASH + r"\d)",                             # 2009 - 2014
    r"[1-9]\d\d0" + _TO + r"[1-9]\d{2,3}0(?!\d|" + _DASH + r"\d| \d{3})",          # 1200 - 1500
    r"[1-9]\d0" + _TO + r"[1-9]\d{1,3}0 ?(?:[€$£]|(?:a|per|eur|usd|euros?|dollars?)\b)",  # 800 - 1200 a month
    r"(?:[1-9]\d{0,2} )?000" + _TO + r"[1-9]\d{0,2} 000(?!\d|[ .-]\d)",           # 90 000 - 120 000
    r"[1-9]\d{0,3}(?: \d{3})? ?[\u2013\u2014] ?[1-9]\d{0,3}(?: \d{3})?(?!\d|[ ()./\u2010-\u2015-]\d)",  # pages 1234-1257 with a long dash
    r"(?!\d\d(?:\.\d\d){3})" + _OCTET + r"(?:\." + _OCTET + r"){3}(?!\.?\d)",      # 192.168.100.200; 01.61.49.60.00 and 55.50.10.71 are phone numbers
    r"97[89]-?(?:\d-?){9}\d(?!\d|-\d)",                                        # an ISBN of 13 digits
))
# A phone number: nine or more digits and separators, from the first digit of its group on ("Tel-555-010-0171" too).
# A small number just before a date or a range ("COVID-19 2020 - 2021") doesn't make it one. One slash may follow the area
# code ("0171/3920 417"): at least five digits come after it, seven when the code has neither a zero nor a plus in front.
_PHONE = (r"(?<!\w)(?<!\d[-.\u2010-\u2015\u2212])(?<!\d/\d/)(?<!\d/\d\d/)(?!\(?(?:\d{1,2} )?(?:" + _NOT_PHONE + r"))"
          r"(?:(?:\+\d|\(?\d)[\d ().\u2010-\u2015\u2212-]{7,18}\d"
          r"|(?:(?:\+\d[\d ()-]{1,9}|\(?0[\d ()]{1,9}) ?/ ?\d\d(?:[ .\u2010-\u2015\u2212-]{0,3}\d){3,9}"
          r"|\(?[1-9]\d{1,4}\)? ?/ ?\d\d(?:[ .\u2010-\u2015\u2212-]{0,3}\d){5,9}))")
# A way to reach the writer: an address, a phone number, a page of their work, "email in profile".
_CONTACT = re.compile(r"[\w.+-]{1,64}@[\w-]{1,64}\.\w|" + _PHONE + r"|\b(?:in|on)\s+(?:my\s+)?(?:profile|bio)\b"
                      r"|\b(?:dm|pm|e-?mail|message|contact|write(?:\s+to)?)\s+me\b"
                      r"|\b(?:portfolio|r[ée]sum[ée]|cv|samples|github|site|reel)\b[^.!?]{0,20}?[\w-]{1,64}\.\w{2,}|https?://", re.IGNORECASE)
# The writer's own address or number. In a comment that has one, no "we", nothing sought and no word of someone who hires, it is taken for an offer.
_OWN = re.compile(r"[\w.+-]{1,64}@[\w-]{1,64}\.\w+|" + _PHONE + r"|\b(?:e-?mail|contact)\s+(?:is\s+)?in\s+(?:my\s+)?(?:profile|bio)\b", re.IGNORECASE)
# Somebody else is sought: "Tamarisk Labs seeks a Go engineer", but not "seeks work as an engineer".
_SEEKS = (r"\bseeks\s+(?:(?!(?:to|as|for|in|with|at|on|work|jobs?|roles?|positions?|gigs?|contracts?)\b)[\w+#./-]{1,40}\s+){0,5}?"
          r"(?:developer|engineer|designer|writer|editor|marketer|contractor|freelancer|manager|analyst|intern)s?\b"
          r"(?!\s+(?:jobs?|roles?|positions?|internships?|work|gigs?|contracts?)\b)")
_NOT_OWN = re.compile(_SEEKS + r"|\b(?:we|our|us)\b|\b(?:looking|searching)\s+for\s+an?\s+(?!few\b|(?:[\w-]+\s+)?(?:team|company|startup)\b)", re.IGNORECASE)
# Where such a phrase starts: a sentence, a field, "I am", "and am".
_S = (r"(?:^|[.!?|:;,)\]*–—-]\s*|\bI(?:['’]m|\s+am)\s+|\b(?:and|but|now)\s+(?:I(?:['’]m|\s+am)\s+|am\s+)?)"
      r"(?:(?:currently|actively|now|also|still)\s+)?")
_JOB = (r"(?:(?!(?:for|to|who|in|on|with|of|at|and|or|you|your)\b)[\w+#/-]+\s+){0,5}?"
        r"(?:jobs?|roles?|positions?|work|gigs?|opportunit(?:y|ies)|internships?|employment|contracts?|challenge)\b"
        r"(?![-\w]|\s*\?|\s+(?:descriptions?|permits?|visas?|samples?|manager|lead|owner|engineer|developer|designer|partner|done|in\s+this\s+market|should|is|was|can)\b)")
_WHO = (r"\b(?:my|a)\s+(?:\w+\s+)?"
        r"(?:friend|brother|sister|wife|husband|partner|son|daughter|cousin|colleague|teammate|flatmate)\b")
# Wordings that say it by themselves.
_WIDE = re.compile("|".join((
    _S + r"(?:looking|searching|hunting|on\s+the\s+lookout|hoping)\s+for\s+" + _JOB,
    r"\bI(?:['’]m|\s+am)\s+an?\s+(?:[\w/+-]+\s+){1,4}?(?:looking|searching)\s+for\s+" + _JOB,
    _S + r"(?:(?!(?:people|those|anyone|everyone|folks|candidates|no|not|any|and|for)\b)[\w-]{1,40}\s+){0,3}seeking\s+" + _JOB,
    _S + r"(?:looking|hoping|keen)\s+to\s+(?:join|land|find|get|switch|move)\s+(?:an?|my|some|from|into)\b",
    _S + r"(?:interviewing\b|ready\s+to\s+(?:work|start)\b|would\s+like\s+(?:an?\s+)" + _JOB + ")",
    r"\bI(?:['’]d|\s+would)?\s+(?:love|like|want|hope)\s+to\s+(?:join|work\s+(?:with|for|at))\s+(?:an?|your)\b",
    r"\bI(?:['’]d|\s+would)?\s+(?:love|like|want|hope)\s+to\s+(?:find|land|get)\s+" + _JOB,
    r"\bI(?:['’]d|\s+would)?\s+(?:love|like|want)\s+to\s+apply\b|\bI(?:['’]d|\s+would)\s+be\s+an?\s+(?:great|good|perfect|strong)\s+fit\b",
    r"\bI(?:['’]m|\s+am)\s+(?:very\s+)?interested\s+in\s+(?:this|the|your)\s+(?:[\w-]+\s+){0,3}?(?:position|role|job)\b(?![^.!?]*\?)",
    _S + r"(?:open|available|free)\s+(?:to|for)\s+(?:(?:new|any|some)\s+)?(?:(?:full|part)[- ]time|contracts?|contracting|freelance|freelancing|consulting"
         r"|hire|work|projects|roles)\b(?!\s+(?:permits?|visas?|around))",
    _S + r"(?:available|free)\s+(?:now|immediately|from|starting)\b(?!\s*:|\s+for\s+(?:a\s+)?(?:calls?|chats?|questions|interviews?)\b)",
    r"\bI\s+(?:can|could)\s+take\s+on\b|" + _S + r"(?:accepting|taking(?:\s+on)?|booking)\s+(?:new\s+|more\s+)?(?:clients?|projects?|contracts?|work)\b",
    r"\bhire\s+me\b(?![-\w])",
    r"\bwe\s+have\s+(?:[\w-]+\s+){1,4}?(?:developers?|engineers?|designers?)\s+(?:available|free)\b",
    _WHO + r"(?:['’]s|\s+is|\s+needs)\b[^.!?|]{0,40}?\b(?:looking\s+for|seeking|available|a\s+job|work)\b",
    r"\bfor\s+a\s+friend\b[^|]{0,60}?\bneeds\s+(?:a\s+job|work)\b",
)), re.IGNORECASE)
# Wordings that are an offer only beside a way to reach the writer.
_PITCH = re.compile("|".join((
    r"\b(?:we|studio|agency|shop|consultancy|team)\b[^.!?|]{0,40}?\b(?:available\s+for|looking\s+for|taking\s+on|open\s+to)\s+"
    r"(?:(?:an?|our|new|more|next|web|other)\s+){1,3}(?:clients?|projects?|work)\b",
    r"\bI\s+(?:also\s+)?(?:do|build|make|write|design|develop|offer|freelance|consult|speciali[sz]e)\b",
    r"\bI(?:['’]ve|\s+have)\s+(?:been\s+)?[^.!?|]{0,40}?\b(?:years?|decade|spare\s+time|capacity|hours)\b",
    r"\b(?:I(?:['’]m|\s+am)\s+an?\s+|^)(?:[\w-]+\s+)?freelancer?\b",
    r"\b(?:my|here(?:['’]s|\s+is)\s+my)\s+(?:cv|r[ée]sum[ée]|portfolio|rates?|hourly\s+rate)\b",
    r"\bif\s+(?:you|any(?:one|body))\s+(?:needs?|have|has)\s+(?:a\s+hand|help|an?\s+|(?:contract|freelance)\b)",
    r"^need\b[^.!?]{0,60}\?\s*(?:I|we)\b", r"\bcontact\s+me\s+for\s+any\b",
    r"\b(?:unemployed|laid\s+off|let\s+go|between\s+jobs)\b",
)), re.IGNORECASE)
# The same, in two parts with any distance between them, but no "|". Apart, so that a long comment is read once and not once per word.
_FAR = tuple((re.compile(a, re.IGNORECASE), re.compile(b, re.IGNORECASE)) for a, b in (
    (r"\bI(?:['’]ve|\s+have)?\s+(?:just\s+)?applied\b", r"\b(?:name|phone|number)\b"),
    (r"\b(?:agency|consultancy|studio|dev\s+shop)\b", r"\bwe\s+(?:do|build|make|design)\b"),
    (r"\bwe\s+(?:do|build|make|design|help)\b", r"\b(?:for\s+(?:startups|clients)|if\s+you\s+have\s+a\s+project)\b"),
))
_FIELD = r"\b(?:%s)\s*(?:[:?]|\s-\s)"
_CV_FORM = tuple(re.compile(_FIELD % f, re.IGNORECASE) for f in (
    r"location|where|based\s+in", r"remote", r"(?:willing\s+to\s+)?relocat(?:e|ion)|r[ée]sum[ée](?:\s*/\s*cv)?|cv"))


def _far(text: str) -> str | None:
    for part in text.split("|"):
        for first, then in _FAR:
            if (a := first.search(part)) and (b := then.search(part, a.end())):
                return part[a.start():b.end()]
    return None


def _wide(text: str, company: bool) -> str | None:
    """The wider wordings, tried on a text without a hiring word. A "Company | Role | ..." post is not judged by its pitch."""
    if _EMPLOYER.search(text):
        return None
    if all(rx.search(text) for rx in _CV_FORM):
        return _CV_FORM[2].search(text).group(0)
    if m := _WIDE.search(text):
        return m.group(0)
    if company or not _CONTACT.search(text):
        return None
    if m := _PITCH.search(text):
        return m.group(0)
    if far := _far(text):
        return far
    m = None if _NOT_OWN.search(text) else _OWN.search(text)
    return m.group(0) if m else None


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
    from .adapters.hn import company_of
    if words := _wide(text, bool(company_of(text))):
        return " ".join(words.split()).strip(" |*.,;:!?-–—)]")
    return None


def is_self_offer(text: str | None) -> bool:
    """The one decision for both: what the gate stores (``sort_comment``) is no self-offer, so ``sweep`` never deletes it."""
    return offer_words(text) is not None and sort_comment(text) == "neither"


# --- which comments are stored at all ----------------------------------------------------------------------------------------
# Below, the question is turned round: a comment stays only when it is clearly a company's job ad or a request to hire.
_WORKBOX = (r"(?:jobs?|careers?|hiring|hr|rh|talento?|recruit\w{0,9}|recrut\w{0,9}|apply|people|team|work|bewerbung\w{0,2}|karriere"
            r"|empleo|vagas|praca|posao|lavoro|kariera|interns?|join)")
_TRADE = (r"(?:(?:engineer|developer|designer|programmer|artist|manager|analyst|technician|writer|tester|scientist|administrator|architect|editor"
          r"|recruiter|nurse|welder|plumber|accountant)s?\b(?!['’])|(?:entwickler|ingenieur|programmier|développeu|ingénieur|desarrollador|programador"
          r"|ingenier|desenvolvedor|engenheir|sviluppator|programmator|ontwikkelaar|разработчик|программист|инженер|тестировщик|розробник|програміст"
          r"|інженер|programist|inżynier|tester|inženjer|programer|програмер|инжењер)\w*)")
# The trade is what is sought: near the verb, with no comma and no "as" between ("we seek projects as designers", "we seek a team, two designers").
_SOUGHT = r"(?:(?!\b(?:as|als|como|comme|come|jako|kao|как|як|for|für|para|pour|per|для)\b)[^.!?|,:;]){0,50}?\b" + _TRADE
# What only somebody who hires writes: one of these is enough.
_AD = re.compile("|".join((
    r"\b" + _WORKBOX + r"@|/(?:careers|jobs|vacanc\w+|join|karriere|stellen)\b|\b(?:careers|jobs)\.",
    r"\b(?:we|[A-Z]\w+ (?:is|are))(?:['’]re)?(?: are| is)?(?: now| still| also| currently)? (?:hiring|recruiting)\b(?! managers?\b)|\bstill hiring\b",
    r"\b(?:we|[A-Z]\w+ (?:is|are))(?:['’]re)?(?: are| is)?(?: now| still| also| currently)? (?:looking for|seeking|searching for|need|want|seek)\b"
    + _SOUGHT,
    r"(?<!that )(?<!who )(?<!body )(?<!anyone )(?<!meone )(?<!you )\b(?:seeks|needs)\b" + _SOUGHT,
    r"\bhow to apply\b|\bapply (?:at|via)\b|\bapply:|\bclosing date\b",
    r"\(m/w/d\)|\bwir stellen\b.{0,40}\bein\b|\bnous (?:embauchons|recrutons)\b|\bcontratamos\b|\bempresa procura\b|\bassumiamo\b|\bvacature\b",
    r"\b(?:wir suchen|nous (?:cherchons|recherchons)|buscamos|procuramos|cerchiamo|wij zoeken|ищем|шукаємо|тражимо|tražimo|szukamy|poszukujemy)\b"
    + _SOUGHT,
    r"\bкомпания\b.{0,40}\bищет\b|\bоткликайтесь\b|\bкомпанія\b.{0,30}\bшукає\b",
    r"\bзапошљава\w*|\bzapošljava\w*|\bzatrudni\w+|\bCV na adres\b|招聘|诚聘|我们.{0,6}招",
)), re.IGNORECASE)
# What somebody who hires writes, and others too: two different ones are needed, or a company's line of fields.
_HINTS = tuple(re.compile(p, re.IGNORECASE) for p in (
    r"\b(?:we|[A-Z]\w+ (?:is|are))(?:['’]re)?(?: are| is)? (?:looking for|seeking|searching for)\b|\bwe (?:need|want|seek)\b",
    r"^hiring\b|\bnow hiring\b(?! managers?\b)|\bvacanc(?:y|ies)\b|\bopen (?:roles?|positions?)\b|\bjob openings?\b|\b" + _TRADE + r" wanted\b(?!\?)",
    r"\bjoin (?:us|our)\b|\bwork with us\b|\bour (?:team|company|startup)\b.{0,60}\bis growing\b", r"\bto apply\b|\bapply (?:by|here|before|on|through|now)\b",
    r"\b(?:send|submit|email|include) (?:us )?(?:your|a|an) (?:short )?(?:cv|r[ée]sum[ée]|letter|application|portfolio)\b", r"\bваканс[иі]я\b",
    r"\bvisa sponsorship (?:available|offered|possible)\b", r"\byou(?:['’]ll| will) (?:be|own|run|build|lead|work|join|design|help|maintain)\b",
    r"\bsalary\b[^.!?|]{0,20}\d", r"\b" + _TRADE + r" @ \w", r"\bhas (?:an?|two|three|several) (?:[\w-]+ ){0,3}(?:positions?|openings?|roles?|vacancy)\b",
    r"\b(?:wir suchen|nous (?:cherchons|recherchons)|buscamos|procuramos|cerchiamo|wij zoeken|ищем|шукаємо|тражимо|tražimo|szukamy|poszukujemy)\b",
    r"\bbewerbung(?:en)? (?:an|bis|per)\b|\bcandidaturas (?:a|para)\b|\benv[ií]a (?:tu|su)\b|\benvoyez\b.{0,20}\bcv\b|\binviare cv\b|\bрезюме на\b"
    r"|\bнадсилайте\b|\bprijave na\b",
))
# What a company's line of fields has and a person's rarely has. "Full-time" and "Remote" are in both, so they say nothing.
_POST = re.compile(r"\b(?:roles|interns?(?:hip)?|visa(?! (?:needed|required))|sponsor\w*|equity|salary"
                   r"|multiple roles|we|our|on-?site|hybrid|YC [WSF]\d\d|series [a-e]|\d+ people|CDI|somos|мы|ми)\b"
                   r"|[$€£]\s?\d|\d\s?k\b|\b(?:EUR|USD|GBP|CHF|NOK)\b", re.IGNORECASE)
_CVISH = re.compile(r"\b\d+\+? ?(?:years|yrs)\b(?! of exp\w* (?:needed|required))|\b(?:eur|usd|gbp|[$€£])\s?/\s?(?:h|d)"
                    r"|(?:\d|[$€£]|\b(?:eur|usd|gbp)) ?(?:(?:p ?)?/ ?(?:h|d|std|ч)\b|p\.?h\b|hourly\b|daily\b)"
                    r"|(?:\bper|\ban?|/) ?(?:hour|hr|day)\b|github\.com/|^(?:freelance|contractor)|\bfrom [$€£]?\d+ ?(?:eur|usd|gbp|[$€£])"
                    r"|\b(?:r[ée]sum[ée]|portfolio|cv)\s*:", re.IGNORECASE)
# One person may write this and still speak for a company.
_WE_HIRE = re.compile(r"\bwe(?:['’]re| are)(?: now| still| also| currently)? hiring\b(?! managers?\b)", re.IGNORECASE)
_TO_ME = re.compile(r"\b(?:e-?mail|mail|reach|contact|write(?: to)?|ping|message|dm|ask)(?: out to)? me\b", re.IGNORECASE)
_WE = re.compile(r"\b(?:we|our)\b", re.IGNORECASE)
# The writer speaks as one person.
_FIRST = re.compile(r"\b(?:i['’]m|i am|i have|i can|i do|i['’]ve|i['’]d|me|my|mine|ich|mir|je|mon|ma|mes|yo|soy|busco|mi|eu|sou|я|мне|мой|моя"
                    r"|мене|мені|jestem|sam|мој|moj|suche|cherche|procuro|cerco|ищу|шукаю|szukam|tražim|тражим)\b|我(?!们)", re.IGNORECASE)
_WORKWORD = (r"(?:trabajo|empleo|trabalho|emprego|vaga|est[áa]gio|pr[áa]cticas|travail|emploi|poste|stage|job|stelle|arbeit|anstellung"
             r"|praktikum|auftr[aä]g\w*|работ\w*|подработк\w*|вакансию|роботу|підробіток|posao|posla|посао|посла|prac[yęa]|zlece\w*"
             r"|lavoro|impiego|werk|baan)\b")
# Work, a team or a client is sought, or work was lost, by one person or by several. "We" doesn't make that an ad.
_NEEDS_WORK = re.compile("|".join((
    r"\b(?:needs?|wants?|seeks?|seeking|find|(?:looking|searching|hunting) for)\s+" + _FREE + r"{0,4}?"
    r"(?:work|jobs?|gigs?|employment|roles?|positions?|internships?|clients?|customers|projects?|contracts?)\b(?![-/\w])"
    r"(?!\s+(?:permits?|visas?|models?|[\w-]{1,30}(?:er|or|ist|ant|ian|lead)s?)\b)",
    r"\b(?:looking|searching|hunting) for (?:an?|my|our|the) (?:[\w-]{1,30} ){0,3}?(?:team|company|startup|employer|challenge|workplace|home)\b",
    r"\b(?:was|were|got|been|am|are|is|just) (?:just |recently |all )?(?:cut|let go|made redundant|axed|sacked|unemployed|out of work)\b|\blaid off\b",
    r"\bhir(?:e|ing) (?:me|us|nobody|no one)\b|\bnot hiring\b|\bfor hire\b|\bstay together\b|\bbetween jobs\b",
    r"\bopen to (?:work|offers|opportunit\w+)\b|\bnotice period\b|\bour rates\b|\bwe take on\b",
    r"\b(?:suchen?|busc(?:o|amos)|procur(?:o|amos)|cherch(?:e|ons)|cerc(?:o|hiamo)|zoek(?:en)?|brauchen?|necesit(?:o|amos)|precis(?:o|amos) de"
    r"|ищ(?:у|ем)|шука(?:ю|ємо)|нуж(?:ен|на|но|ны)|потріб(?:ен|на|но)|szuka(?:m|my)|potrzebuj\w{1,3}|traži(?:m|mo)|тражи(?:м|мо)|treba (?:mi|nam))"
    r"\s+(?:\w+\s+){0,2}?(?:" + _WORKWORD + r"|(?:kunden|clientes|clienti|clients|klient|klanten|клиент|клієнт|заказ|замовлен|проект)\w*)|找工作|求职|接外包",
)), re.IGNORECASE)
_WORK = r"(?:(?:new|more|better|good|steady) )?(?:work|jobs?|clients?|customers|projects?|roles?|gigs?)\b"
# The same words about the reader or a company's customers. They are left out only where the rest of the text is a clear ad.
_NOT_OURS = re.compile("|".join((
    r"\b(?:are you )?(?:looking|searching|hunting) for (?:an?|your|the) (?:(?:new|next|fresh|better) )?(?:challenge|role|job|position|opportunity|team)\?",
    r"\bif you(?:['’]re| are)? (?:want|need|seek|seeking|looking for|searching for) (?:an?|your) (?:[\w-]{1,30} ){0,3}?(?:role|job|position|challenge)\b",
    r"\bour (?:users|customers|clients|members|candidates) are [^.!?|,;:]{0,30}?\b(?:who|that) (?:need|want|seek) " + _WORK,
    r"\bwe help (?!us\b|me\b|ourselves\b)(?:[\w-]{1,30} ){1,3}?(?:(?:who|that) (?:need|want|seek)|(?:to )?find) " + _WORK,
    r"\bnot hiring (?:juniors?|interns?|freelancers|contractors|agencies|(?:through|via) (?:agencies|recruiters))\b",
)), re.IGNORECASE)
# Clear is: a company's first line, a sign that only somebody who hires writes, and one of a post's terms.
_TERMS = re.compile(r"\b(?:full|part)[- ]?time\b|\bon-?site\b|\bhybrid\b|\bequity\b|\bsalary\b|[$€£]\s?\d|\d\s?k\b", re.IGNORECASE)
# Even then not where somebody may be selling their own hands.
_SELLS = re.compile(r"\bfreelanc\w*|\b(?:duo|trio|pair|couple|founders)\b|\bbe hired\b|\bhire (?:us|me)\b|\b(?:two|three) of us\b"
                    r"|\b(?:available|free) (?:from|in|now|immediately)\b|\bsame here\b|\bso (?:are|do) we\b", re.IGNORECASE)
_NO_JOB = r"(?!.{0,30}\b(?:job|role|position|work|gig|internship|opportunity|mentor|seat|team|company|startup|boss|manager|employer)\b|.{0,30}['’]s\b)"
_REQUEST = re.compile("|".join((
    r"\bseeking\s+freelancers?\b",
    r"\b(?:i|we)(?:['’]m|['’]re| am| are)? (?:need|want to hire|looking for|searching for|seeking|after) (?:an?|some|someone|somebody)\b" + _NO_JOB,
    r"^(?:looking for|seeking|need|wanted:?|searching for) (?:an?|some\w*) " + _NO_JOB,
    r"\b(?:recommend|know|is there) (?:an?|some|any)\w* (?:person|freelancer|agency|developer|designer|firm|company|one|body)\b",
    r"\bbudget\b(?![ -]friendly).{0,20}\d|\bpaid per\b|\bwe(?:['’]d| would| will|['’]ll) pay\b|\bfixed price please\b",
    r"\bich brauche\b|\bje cherche un (?:développeur|graphiste|freelance)\b|\bnecesito (?:un|una|a)\b|\bpreciso de\b|\bнужен\b|\bпотрібен\b",
    r"\btreba (?:mi|nam)\b|\bpotrzebuj\w+\b|\bpresupuesto\b|找人|预算.{0,6}\d",
)), re.IGNORECASE)
# "Need a site? I build them": the question of somebody who offers, and the words that go with one.
_HAND = re.compile(r"^(?:need|looking for|want)\b[^.?]{0,60}\?|\?\s*(?:i|we|that is|that['’]s)\b.{0,40}\b(?:do|can|am|have)\b"
                   r"|\bif (?:you|any\w*|your team)\b", re.IGNORECASE)
_BOAST = re.compile(r"\bmy (?:cv|r[ée]sum[ée]|portfolio|rates?|github|services?|reel|background|skills)\b|\bcv:|\brates\b"
                    r"|\bavailable (?:from|now|immediately)\b|\b\d+\+? (?:years|yrs)\b(?! old)"
                    r"|\bi (?:can (?:start|help|build|do|work|take)|offer|speciali[sz]e|build|make|design|translate|consult|fix)\b", re.IGNORECASE)


# The labels of comments that are dropped before storage: a person offering their work; neither an ad nor a request.
NOT_STORED = frozenset({"SEEKING_WORK", "UNCLEAR"})


def sort_comment(text: str | None) -> str:
    """``ad`` (a company's job ad), ``request`` (somebody wants to hire) or ``neither``. Only the first two are stored, and a
    comment that leaves a doubt is ``neither``: a wrong drop loses a post that is still public, a wrong keep stores a person."""
    from .adapters.hn import company_of

    text = (text or "").strip()
    if not text:
        return "neither"
    if _WANTED.match(text):
        return "request"
    hints = sum(bool(rx.search(text)) for rx in _HINTS)
    ad = _AD.search(text) or hints > 1
    one_person = _FIRST.search(_TO_ME.sub("", text) if _WE.search(text) else text) and not _WE_HIRE.search(text)
    offer = offer_words(text)
    if offer and not (ad and not one_person and _OWN.fullmatch(offer)):  # a bare address says nothing against a clear ad
        return "neither"
    company = company_of(text)
    if _NEEDS_WORK.search(text):
        rest = _NOT_OURS.sub(" ", text)
        clear = company and not one_person and _AD.search(rest) and _TERMS.search(rest)
        if not clear or _NEEDS_WORK.search(rest) or _SELLS.search(text) or _CVISH.search(text):
            return "neither"
    if ad and not one_person:
        return "ad"
    # A company's name comes again in its own post ("Quoin | Developer | Quoin makes ..."); a person's doesn't.
    again = company and re.search(r"\s" + re.escape(company) + r"\s[a-z]", text[text.index("|"):])
    if company and (ad or not one_person and (hints or again or _POST.search(text))) and not _CVISH.search(text):
        return "ad"
    if _REQUEST.search(text) and not _HAND.search(text) and not _BOAST.search(text):
        return "request"
    return "neither"


# --- phone numbers in what is stored -----------------------------------------------------------------------------------------
# A link stays as it is (a posting's id looks like a phone number), unless it is one that dials.
_LINK = re.compile(r"\b(?:https?://)?(?:www\.)?(?:wa\.me/|api\.whatsapp\.com/send/?\?phone=)\+?\d[\d-]{6,20}"
                   r"|https?://\S+|(?<![\w.@-])(?:[\w-]{1,63}\.){1,5}[a-z]{2,24}/\S*", re.IGNORECASE)
_DIALLED = re.compile(_PHONE)
_DIALS = re.compile(r"wa\.me/|whatsapp\.com/send", re.IGNORECASE)
_MORE = re.compile(r"(?:(?:[ ()\u2010-\u2015\u2212-]|\.(?=\d)){0,4}+\d++)++")  # what follows the 20 characters that ``_PHONE`` reads
_ENDS = re.compile(r"\d\.\s")  # "... 900123. 3 seats": the number ends with its sentence
_CALL = re.compile(r"\b(?:tel|phone|call|text|mobile|cell|whats-?app|signal|sms|ring)\b[^\w+(]{0,3}(?:(?:me|us|on|at|is)\b[^\w+(]{0,2}){0,2}$",
                   re.IGNORECASE)
# A word that names another kind of number, just before it.
_NAMED = re.compile(r"\b(?:order|case|tag|ticket|ref(?:erence)?|req(?:uisition)?|job|id|issue|pr|build|version|invoice|isbn|issn|doi|arxiv|patent"
                    r"|commit|serial|iso|iec|rfc|cve|sha|ein|vat|zip|grant|pages?|posting|windows)\b"
                    r"[^\w+(]{0,3}(?:(?:id|no|number)\b[^\w+(]{0,3})?$", re.IGNORECASE)
_MONEY = re.compile(r" ?(?:[€$£]|(?:eur|usd|gbp|chf|pln|nok|sek|dkk|czk|rsd|euros?|dollars?|k|users|rows|records|events|customers)\b)", re.IGNORECASE)
_CLOCK = r"(?:[01]?\d|2[0-3])\.[0-5]\d"
_NUMBER = re.compile("|".join((
    r"\d{16,}|1[4-9]\d{8}(?:\d{3})?",                                         # a long id; a time in seconds or milliseconds
    r"[1-9]\d{0,2}(?:[ .]\d{3})*[ .]000(?:" + _TO + r"[1-9]\d{0,2}(?:[ .]\d{3})*[ .]000)?",  # 100 000 000; 12 500 000 - 15 000 000
    r"[1-9]\d{0,2}[ .]?\d{2}0" + _TO + r"[1-9]\d{0,2}[ .]?\d{2}0",            # 120000 - 150000, 12 500 - 15 000
    r"\d{1,3}\.\d{4,6} -?\d{1,3}\.\d{4,6}",                                   # 40.7128 -74.0060
    r"\d{1,2}\.\d{7,}",                                                       # 3.14159265
    r"\(" + _YEAR + r"\) [1-9]\d{0,2}(?: \d{3})* 000",                       # (2024) 45 000 000
    _CLOCK + _TO + _CLOCK, _YEAR + _DASH + _MONTH + _DASH + _DAY + " " + _CLOCK,
    _YEAR + r"(?:[ -]{1,3}" + _YEAR + ")+",                                   # 2019 2020 2021
    r"\d{1,4}\.\d{1,4}\.\d(?:\.\d+)+|\d{1,4}\.\d\.\d+\.\d+",                  # 10.0.19045.3803
)))


def _hide(m: re.Match) -> str:
    text, start, number = m.string, m.start(), m.group(0)
    before = text[max(0, start - 30):start]
    if number[0] == "+" or _CALL.search(before):
        return "[phone]"
    if _NUMBER.fullmatch(number):
        return number
    other = number[0] not in "(0" and (before.endswith(("$", "€", "£")) or _NAMED.search(before) or _MONEY.match(text, m.end()))
    return number if other else "[phone]"


def _hide_in(part: str) -> str:
    out, at = [], 0
    for m in _DIALLED.finditer(part):
        if m.start() < at:
            continue
        shown, end = _hide(m), m.end()
        if shown == "[phone]":
            if (stop := _ENDS.search(m.group(0))) and sum(map(str.isdigit, m.group(0)[:stop.start() + 1])) >= 9:
                end = m.start() + stop.start() + 1
            elif len(m.group(0)) > 18 and (more := _MORE.match(part, end)):
                end = more.end()
        out += [part[at:m.start()], shown if shown == "[phone]" else part[m.start():end]]
        at = end
    return "".join((*out, part[at:]))


def hide_phones(text: str) -> str:
    """``text`` with "[phone]" for each phone number. Links, addresses, dates, amounts, versions and named ids stay. A number
    written another way (in words, seven digits and fewer) is not seen."""
    out, at = [], 0
    for m in _LINK.finditer(text):
        out += [_hide_in(text[at:m.start()]), "[phone]" if _DIALS.search(m.group(0)) and m.group(0)[-1].isdigit() else m.group(0)]
        at = m.end()
    return "".join((*out, _hide_in(text[at:])))


# --- small talk, stored only with ``keep_talk`` ------------------------------------------------------------------------------
# Any way to reach a person, and any word of offering oneself. Wide on purpose: one of them is enough to drop the comment.
_REACH = re.compile("|".join((
    r"[\w.+-]{1,64}@[\w-]{1,64}\.\w|[\w.+-]{1,64}\s?[\[({]?\s?\bat\b\s?[\])}]?\s?[\w-]{1,64}\s?[\[({]?\s?\bdot\b", _PHONE,
    r"(?<![\w@/.])@[A-Za-z]\w{2,}|\b(?:telegram|whats-?app|signal|discord|skype|wechat|viber|messenger|matrix|threema|insta(?:gram)?|ig"
    r"|linkedin|mastodon|keybase)\b|\bt\.me\b|телеграм|тг\b|вотсап|вайбер|вибер|微信|电话|邮箱",
    r"\b(?:dm|pm|ping|call|text|ring|phone|e-?mail|mail|message|contact|write(?: to)?|reach|find|tell) (?:me|us)\b|\breach (?:out|me)\b",
    r"\bget in touch\b|\bdrop me\b|\bsay (?:hello|hi)\b|\b(?:in|on|see|via|check) (?:my |the )?(?:profile|bio|page|site|website)\b",
    r"\bmy (?:number|e-?mail|mail|phone|mobile|site|website|page|calendar)\b|\bличк\w+|\bпишите\b|\bпишіть\b|\bзвоните\b|\bнапиш\w+",
    r"\bjavite\b|\bpišite\b|\bјавите\b|\bschreib\w*|\bmeldet\b|\bescr[ií]b\w+|\bappelez\b|\bécri\w+|\bfalem comigo\b|\bkontakt\b|\bdzwoni\w+|\bpiszcie\b",
)), re.IGNORECASE)
_OFFERING = re.compile("|".join((
    r"\b(?:open to (?:contracts?|roles?|new)|available (?:for|part|full|in|to)|between things|on the (?:job )?market|unemployed"
    r"|commissions? open|freelancer?\b(?! thread))",
    r"\bmy (?:contract ends|brother|sister|wife|husband|partner|son|daughter|cousin|friend)\b|\bfriend of mine\b|\b(?:technologies|r[ée]sum[ée](?:/cv)?):",
    r"\bi(?:['’]d| would) (?:love|like|be|take|appreciate|consider)\b|\bi do (?:contract|freelance|technical|\w+ work)\b|\b(?:i am|i['’]m) an? \w+",
    r"\bhappy to (?:help|chat|talk)\b|\b(?:ten|five|six|eight|twelve|fifteen|twenty|thirty) years\b|\b(?:looking|hoping|searching|hunting) (?:for|to)\b",
    r"\bseek(?:s|ing)\b|\bwe (?:build|do|make|design|help|take|have (?:capacity|room|a gap|a free))\b|\bour (?:agency|studio|shop)\b|\bcapacity\b",
    r"\bich (?:suche|bin|biete|habe wieder)\b|\bfreiberuf\w+|\bwir (?:sind|nehmen)\b|\bbin (?:gerade )?frei\b|\bje (?:cherche|recherche|suis|propose)\b",
    r"\bdisponible\b|\bbusco\b|\bsoy\b|\bme ofrezco\b|\bme (?:acaban|han) de?\b|\bprocuro\b|\bsou\b|\bdisponível\b|\bcerco\b|\bsono una?\b|\bik (?:zoek|ben)\b",
    r"\bищу\b|\bищет место\b|\bделаю\b|\bвозьму\b|\bсократили\b|\bмогу\b|\bопыт\b|\bна заказ\b|\bшукаю\b|\bмаю\b|\bвізьму\b|\bроблю\b|\bдосвід\b",
    r"\btražim\b|\bradim\b|\bslobod(?:an|na) sam\b|\bтражим\b|\bрадим\b|\bслобод(?:ан|на)\b|\bszukam\b|\bjestem\b|\bprzyjmę\b|我(?:会|是|有)",
)), re.IGNORECASE)


def small_talk(text: str) -> bool:
    """Whether a comment that is ``neither`` holds no way to reach a person and no word of offering oneself."""
    return not (is_self_offer(text) or any(rx.search(text) for rx in (_REACH, _NEEDS_WORK, _BOAST, _OFFERING)))
