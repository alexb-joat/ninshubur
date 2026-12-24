# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One day out of a text written for a reader: ``Friday, 12 March 2027 at 19:00``, ``12 de marzo de 2027``, ``5–9 March 2027``.

The strict reading (``schemas.written_day``) goes first; this is asked only for what it left out. The text must name one day in full, with
its month in words or in ISO order: ``05/01/2027`` is May in one country and January in the next. A span of days fills only a field whose
name asks for its first or its last day. A word that changes which day is meant ("postponed", "or", "from" in a field for a last day), a
second date and a weekday that is another day's give nothing, with the reason. The words are the closed lists of ``values.py`` and the
ones here, in the same languages."""
from __future__ import annotations

import re
import unicodedata
from datetime import date

from .values import _CHANGES, LONGEST, MONTHS, _names, _words

SPAN = "a span of days"
SEVERAL = "more than one date"
OTHER_WEEKDAY = "its weekday is another day's"
CHANGED = "a word beside it changes which day is meant"

WEEKDAYS = {name: int(key) for name, key in _names("""
    0: monday mon montag lundi lunes lunedì maandag måndag mandag poniedziałek ponedeljak понедельник понедељак
    1: tuesday tue tues dienstag mardi martes martedì dinsdag tisdag tirsdag wtorek utorak вторник уторак
    2: wednesday wed mittwoch mercredi miércoles mercoledì woensdag onsdag środa środę sreda среда среду
    3: thursday thu thur thurs donnerstag jeudi jueves giovedì donderdag torsdag czwartek četvrtak четверг четвртак
    4: friday fri freitag vendredi viernes venerdì vrijdag fredag piątek petak пятница пятницу петак
    5: saturday sat samstag sonnabend samedi sábado sabato zaterdag lördag lørdag sobota sobotę subota суббота субботу субота
    6: sunday sun sonntag dimanche domingo domenica zondag söndag søndag niedziela niedzielę nedelja воскресенье недеља
""").items()}
_SHORT = dict(zip(("mo", "di", "mi", "do", "fr", "sa", "so"), range(7), strict=True))   # German; with its point or comma only, as "do" is "until" in Polish

# Words that may stand before a day and say nothing about it.
_BEFORE = frozenset("""
    on the at a date day datum dag dato data fecha jour le la el il lo den der dem am an um em op på w we dnia dana d kl klo klokken noon midnight o clock
    uhr alle ore ora las les à дата в во
""".split())
# Words that make the day the first or the last of a time. They may stand before it only where the field asks for that day.
_FROM = frozenset("from since starting beginning starts start begins opens opening open ab vom von seit beginn beginnt "
                  "dès partir du del début desde partire dal dall inizio inicio vanaf från fra od с со от начало начиная".split())
_UNTIL = frozenset("until till by through to ends end ending closes closing close deadline due latest bis zum spätestens endet ende jusqu jusque au fin hasta "
                   "fino entro al fine tot til do до по конец".split())
_FIRST = frozenset("start starts begin begins beginning from opens opening von beginn anfang ab début debut inicio inizio od".split())
_LAST = frozenset("end ends ending until till to closes closing expires expiry bis ende fin fine do".split())
_ITS_END = frozenset("deadline due by closes closing".split())   # one day, not a span: "until" is said of it, "5-9 March" is not
_CALLS = frozenset("apply applications application submissions entries bewerbungen bewerbung candidatures candidaturas candidature заявки".split())
_NIGHTS = {"day", "date", "night"}
# Beside a day these change it, with those that change a number. The clock's own words do not.
_MOVES = (_CHANGES - frozenset("am pm uhr noon midnight clock heures klokken of".split())) | frozenset("""
    canceled postponed moved rescheduled changed extended provisional provisionally tentative tentatively tbc tba tbd expected planned earliest latest
    onwards onward later after before last previous past updated modified edited posted published weekly monthly yearly daily annually except
    other further another
    abgesagt verschoben verlegt verlängert vorläufig voraussichtlich geplant frühestens spätestens nach vor letzte letzter jeden jährlich wöchentlich monatlich
    annulé annulée reporté reportée prolongé provisoire prévu après avant dernier dernière cancelado cancelada aplazado aplazada pospuesto
    prorrogado previsto prevista después antes annullato annullata rinviato rinviata prorogato dopo geannuleerd afgelast uitgesteld verplaatst verlengd
    verwacht na voor aflyst udsat avlyst utsatt forlænget inställd inställt uppskjuten framflyttad förlängt efter etter före før odwołane odwołany
    przełożone przełożony przedłużony przed planowany otkazano otkazan odloženo odložen produžen posle pre отменен отменён отменено отменена перенесен
    перенесён перенесено перенесена продлен продлён продлено после ориентировочно предварительно планируется отказано одложено после пре
""".split()) | (_FROM | _UNTIL) - {"a", "at", "open", "au", "du", "del", "la", "al"}


def _any(names) -> str:
    return "|".join(sorted(names, key=len, reverse=True))


_MONTH = rf"(?:{_any(MONTHS)})(?![^\W\d_])\.?"
_DAY = r"[0-9]{1,2}(?![0-9])(?:(?:st|nd|rd|th|er|:?e|º|ª)(?!\w)|\.)?"
_OF = r"(?:(?:de|of|di)\s+|d['’]\s?)?"
_YEAR = r",?[\s/-]*(?:del?\s+)?(?P<@y>[12][0-9]{3})(?=$|\W|[гr]\b)"
_WEEKDAY = rf"(?:(?P<@w>{_any(WEEKDAYS)}|(?:{_any(_SHORT)})(?=[.,]))[.,]*\s+(?:(?:the|den|dem|le|el|dnia)\s+)?)?"
_DAY_MONTH = rf"(?P<@d>{_DAY})[\s/-]*{_OF}(?P<@m>{_MONTH})"
_MONTH_DAY = rf"(?P<@m>{_MONTH})\s+(?P<@d>{_DAY})"
_ISO = r"(?P<@y>[12][0-9]{3})(?P<@s>[-/.])(?P<@m>[0-9]{1,2})(?P=@s)(?P<@d>[0-9]{1,2})(?![0-9])"
_START = r"(?<![\w.,:/-])"
_TO = (r"\s*,?\s*(?:[-–—]|(?:to|until|till|through|bis(?:\s+zum)?|jusqu['’]au|au|al|a|hasta\s+el|fino\s+al|tot(?:\s+en\s+met)?|t/m|til|do|po|до|по)(?!\w))\s*"
       r"(?:(?:the|den|le|el)\s+)?")


def _form(*parts: str, tag: str) -> str:
    """The parts as one pattern, its groups named for the half of a span they are in (``ad``, ``bd``)."""
    return "".join(parts).replace("@", tag)


_FULL = [re.compile(_START + _form(_WEEKDAY, *form, tag="b")) for form in ((_DAY_MONTH, _YEAR), (_MONTH_DAY, _YEAR), (_ISO,))]
_SPANS = [re.compile(_START + _form(_WEEKDAY, *a, tag="a") + _TO + _form(_WEEKDAY, *b, tag="b")) for a, b in (
    ((_DAY_MONTH, _YEAR), (_DAY_MONTH, _YEAR)), ((_MONTH_DAY, _YEAR), (_MONTH_DAY, _YEAR)), ((_ISO,), (_ISO,)),
    ((_DAY_MONTH,), (_DAY_MONTH, _YEAR)), ((_MONTH_DAY,), (_MONTH_DAY, _YEAR)),
    ((rf"(?P<@d>{_DAY})",), (_DAY_MONTH, _YEAR)), ((_MONTH_DAY,), (rf"(?P<@d>{_DAY})", _YEAR)))]
# A time of day, or two. With a point only beside a word for the hour, as "14.04" is also a day.
_HOUR = r"(?:[ap]\.?m\b\.?|uhr\b|hrs?\b|h\b|o['’]clock\b|ч\b)"
_ONE_TIME = r"[0-2]?[0-9]:[0-5][0-9](?::[0-5][0-9])?"
_AT = rf"(?:{_ONE_TIME}(?:\s*{_HOUR})?|[0-2]?[0-9](?:\.[0-5][0-9])?\s*{_HOUR}|[0-2]?[0-9]h[0-5][0-9])"
_BARE = r"[0-2]?[0-9](?:[.:][0-5][0-9])?"
_CLOCK = re.compile(
    rf"(?:(?:(?<=[0-9]{{4}}\s)|(?<=[0-9]{{4}},\s))(?:from|until|till|by|ab|von|bis|de|dès|dalle|från|fra|vanaf|od|do|с|до)\s+|@\s*)?(?<![\w.,:/-])"
    rf"(?:(?:{_AT}|{_BARE})\s*(?:[-–—]|to|until|till|bis|til|tot|do|до|à|a|alle)\s*{_AT}|{_AT}|kl(?:\.|okken)?\s*{_BARE})(?![0-9:])"
    r"|\b(?:utc|gmt)\s*[+-]\s*[0-9]{1,2}(?::?[0-9]{2})?\b")
_SAYS_MORE = re.compile(r"[/+*@#&=<>~≈?]|://|www\.")


def _number(text: str) -> int:
    return int(re.match(r"[0-9]+", text)[0])


def _day(m: re.Match, tag: str, year: int | None = None, month: int | None = None) -> date | None:
    """The day of one half of a match, or None when the calendar has none."""
    has = m.groupdict()
    said = has.get(tag + "m") or ""
    month = month if not said else int(said) if said.isdecimal() else MONTHS[said.rstrip(".")]
    try:
        return date(int(has.get(tag + "y") or year), month, _number(m[tag + "d"]))
    except ValueError:
        return None


def _agrees(m: re.Match, tag: str, day: date) -> bool:
    word = m[tag + "w"]
    return not word or WEEKDAYS.get(word, _SHORT.get(word)) == day.weekday()


def _span(m: re.Match) -> tuple[date | None, date | None]:
    """The first and the last day of a span. The first takes the year of the last, or the one before when its month is a later one."""
    has = m.groupdict()
    last = _day(m, "b", month=MONTHS[has["am"].rstrip(".")] if not has.get("bm") else None)
    if last is None:
        return None, None
    first = _day(m, "a", last.year, last.month)
    if first and not has.get("ay") and first.month > last.month:
        first = _day(m, "a", last.year - 1)
    return (first, last) if first and first < last else (None, None)


def asked(field: str) -> str:
    """Which day of a span a field's name asks for: "first", "last", or "" when it says neither or both."""
    own = set(field.casefold().split("_"))
    first = bool(own & _FIRST) or "first" in own and own <= _NIGHTS | {"first"}
    last = bool(own & _LAST) or "last" in own and own <= _NIGHTS | {"last"}
    return "" if first == last else "first" if first else "last"


def day(field: str, text: str, labels: tuple[str, ...] = ()) -> tuple[str | None, str]:
    """The one day a text gives a ``date`` field, as ``YYYY-MM-DD``, and "", or None and why. Before it may stand a weekday, an article,
    the field's own words or the label the order gives for it; after it a time or a remark that does not move it."""
    s = _CLOCK.sub(" ", " ".join(unicodedata.normalize("NFC", text).casefold().replace("−", "-").split()))
    if len(text) > LONGEST or not s.strip():
        return None, ""
    which, spans, m = asked(field), True, None
    for form in _SPANS:
        if m := form.search(s):
            break
    else:
        spans = False
        for form in _FULL:
            if m := form.search(s):
                break
    if not m:
        return None, ""
    lead, after = re.sub(r"\bnot? later than\b", "by", s[:m.start()]), s[m.end():]
    if any(c.isnumeric() for c in lead + after):
        return None, SEVERAL if any(f.search(s, m.end()) for f in _FULL) else ""
    if any(unicodedata.category(c) == "Sc" for c in s) or _SAYS_MORE.search(lead + after) or re.search(r"[-–—]\s*$", lead):
        return None, ""

    own = set(field.casefold().split("_"))
    if spans:
        first, last = _span(m)
        if first is None:
            return None, ""
        if not which:
            return None, SPAN
        if not _agrees(m, "a", first) or not _agrees(m, "b", last):
            return None, OTHER_WEEKDAY
        got, free = first if which == "first" else last, _FROM
    else:
        got = _day(m, "b")
        if got is None:
            return None, ""
        if not _agrees(m, "b", got):
            return None, OTHER_WEEKDAY
        free = _FROM if which == "first" else _UNTIL if which == "last" else _UNTIL | _CALLS if own & _ITS_END else frozenset()
    if any(w not in _BEFORE | own | free | WEEKDAYS.keys() and w not in _words(" ".join(labels)) for w in _words(lead)):
        return None, CHANGED if set(_words(lead)) & _MOVES else ""
    if re.match(r"\s*,?\s*[-–—]\s*$", after) and (spans or which != "first"):
        return None, CHANGED
    said = set(_words(after))
    if said & _MOVES - (free if not spans else frozenset()) or said & MONTHS.keys():
        return None, CHANGED
    if any(WEEKDAYS[w] != got.weekday() for w in said & WEEKDAYS.keys()):
        return None, OTHER_WEEKDAY
    return got.isoformat(), ""


# -- the year a page's heading gives ---------------------------------------------------------------------------------------------------
_PLAIN_YEAR = re.compile(r"(?<![\w.,/£$€-])(?:19|20)[0-9]{2}(?!\w|[.,/–—-]\s?[0-9])")
_ANY_YEAR = re.compile(r"(?<![0-9])(?:1[5-9]|20)[0-9]{2}(?![0-9])")
# Beside a year these say that it is not the year of what the page lists, or that the list runs over New Year.
_NOT_THIS_YEAR = frozenset("since founded established est from until to before after copyright seit gegründet ab bis depuis fondé fondée desde fundado "
                           "dal fondato "
                           "sinds opgericht sedan grundat "
                           "siden grundlagt stiftet od założony osnovan с основан winter hiver invierno inverno vinter zima зима "
                           "season saison temporada stagione seizoen säsong sæson sesong sezon sezona сезон".split())
_CLOSES = _ITS_END | {"apply", "applications", "entry", "entries", "submission", "submissions", "expires", "expiry", "register", "registration"}
_YEARLESS = [re.compile(_START + _form(_WEEKDAY, *a, tag="a") + (_TO + _form(_WEEKDAY, *b, tag="b") if b else "") + r"(?![\w:])") for a, b in (
    ((_DAY_MONTH,), (_DAY_MONTH,)), ((_MONTH_DAY,), (_MONTH_DAY,)), ((rf"(?P<@d>{_DAY})",), (_DAY_MONTH,)),
    ((_MONTH_DAY,), (rf"(?P<@d>{_DAY})",)), ((_DAY_MONTH,), None), ((_MONTH_DAY,), None))]


def year_of(heading: str) -> int | None:
    """The one year a page's heading gives ("Concerts 2027"), or None: two years, a season ("2026/27", "Winter 2027") and "since 1998" say
    no year for the days below."""
    years = _ANY_YEAR.findall(heading)
    if len(years) != 1 or not _PLAIN_YEAR.search(heading) or set(_words(heading)) & _NOT_THIS_YEAR:
        return None
    return int(years[0])


def _yearless(text: str) -> tuple[str, re.Match] | None:
    s = " ".join(unicodedata.normalize("NFC", text).casefold().split())
    if len(text) > LONGEST or _ANY_YEAR.search(s):
        return None
    return next(((s, m) for form in _YEARLESS if (m := form.search(s))), None)


def _month(m: re.Match) -> int:
    return MONTHS[m["am"].rstrip(".")] if m.groupdict().get("am") else MONTHS[m["bm"].rstrip(".")]


def finished(field: str, texts: list[str], year: int, named: list[bool]) -> list[str]:
    """The texts one list gives a date field, those that lack only the year as ``YYYY-MM-DD`` in the heading's ``year``; every other text as
    it came. A weekday in the text must be that day's. Without a weekday the year is not taken where it may be another one: for a deadline
    (a grant for 2027 closes in 2026), where the heading is the record's own name (``named``), and in a list that has a day of
    another year or runs over New Year."""
    found = [_yearless(t) for t in texts]
    months = [_month(f[1]) for f in found if f]
    over = any(a >= 10 and b <= 3 or a <= 3 and b >= 10 for a, b in zip(months, months[1:], strict=False)) or any(
        int(y) != year for t in texts for y in _ANY_YEAR.findall(t))
    careful = over or bool(set(field.casefold().split("_")) & _CLOSES)
    out = []
    for text, f, own in zip(texts, found, named, strict=True):
        got = None
        if f:
            s, m = f
            has = m.groupdict()
            if (has.get("aw") or has.get("bw") or not careful and not own) and not (
                    has.get("am") and has.get("bm") and MONTHS[has["am"].rstrip(".")] > MONTHS[has["bm"].rstrip(".")]):
                got = day(field, f"{s[:m.end()]} {year}{s[m.end():]}")[0]
        out.append(got or text)
    return out
