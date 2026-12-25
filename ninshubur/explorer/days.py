# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One day out of a text written for a reader: ``Friday, 12 March 2027 at 19:00``, ``12 de marzo de 2027``, ``5–9 March 2027``.

The strict reading (``schemas.written_day``) goes first; this is asked only for what it left out. The text must name one day in full, with
its month in words or in ISO order: ``05/01/2027`` is May in one country and January in the next. A span of days fills only a field whose
name asks for its first or its last day. A second date, a weekday that is another day's and a word
that is not known to leave the day alone ("postponed", "or", "results") give nothing, with the reason. The words are the closed lists of ``values.py`` and the
ones here, in the same languages."""
from __future__ import annotations

import re
import unicodedata
from datetime import date

from .values import _CHANGES, LONGEST, MONTHS, _names, _words

SPAN = "a span of days"
SEVERAL = "more than one date"
OTHER_WEEKDAY = "its weekday is another day's"
CHANGED = "a word beside it that may change which day is meant"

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
# After a day only these may stand, a time or a weekday. A remark may say anything, in any
# language: that the day is off, that it is another thing's. So a word not known to leave the day alone leaves the field empty.
_AFTER = frozenset("""
    am pm noon midnight clock uhr heures klokken h kl at um à alle às o the local time ortszeit gmt utc cet cest bst est edt cst cdt pst pdt msk uk
    morning afternoon evening night matinee matinée vormittags mittags nachmittags abends matin après-midi soir mañana tarde noche mattina sera ochtend
    middag avond morgen förmiddag eftermiddag kväll formiddag ettermiddag aften kveld rano wieczorem ujutru uveče утра дня вечера
    in the a las alle godz godzina godzinie uur u в во
    sold out ausverkauft complet agotado esaurito uitverkocht
    doors open online zoom town city village hall library museum church main
    г года году год r roku god godine года године
""".split())
# Words before a day that say why it is none, for the reason only.
_MOVES = _CHANGES | _FROM | _UNTIL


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
_HOUR = r"(?:[ap]\.?m\b\.?|uhr\b|uur\b|hrs?\b|h\b|o['’]clock\b|ч\b)"
_ONE_TIME = r"[0-2]?[0-9]:[0-5][0-9](?::[0-5][0-9])?"
_AT = rf"(?:{_ONE_TIME}(?:\s*{_HOUR})?|[0-2]?[0-9](?:\.[0-5][0-9])?\s*{_HOUR}|[0-2]?[0-9]h[0-5][0-9])"
_BARE = r"[0-2]?[0-9](?:[.:][0-5][0-9])?"
_CLOCK = re.compile(
    rf"(?:(?:(?<=[0-9]{{4}}\s)|(?<=[0-9]{{4}},\s)|(?<=-[0-9]{{2}}\s)|(?<=-[0-9]{{2}},\s))(?:from|until|till|by|ab|von|bis|de|dès|dalle|från|fra|vanaf|od|do|с|до)\s+|@\s*)?(?<![\w.,:/-])"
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


# Feasts that move with Easter, by the days after Easter Sunday, in the western calendar. No Russian, Serbian or Greek names: the Orthodox
# churches keep these on other days.
_FEASTS = {name: int(key) for name, key in _names("""
    -2: good_friday karfreitag vendredi_saint viernes_santo venerdì_santo goede_vrijdag långfredagen langfredag wielki_piątek
    0: easter_sunday ostersonntag dimanche_de_pâques domingo_de_resurrección domenica_di_pasqua eerste_paasdag
    1: easter_monday ostermontag lundi_de_pâques lunedì_di_pasqua tweede_paasdag annandag_påsk poniedziałek_wielkanocny
    39: ascension_day christi_himmelfahrt jeudi_de_l'ascension hemelvaartsdag
    49: whit_sunday pfingstsonntag dimanche_de_pentecôte eerste_pinksterdag
    50: whit_monday pfingstmontag lundi_de_pentecôte tweede_pinksterdag
""").items()}
_FEAST = re.compile(rf"(?<!\w)({'|'.join(sorted(map(re.escape, _FEASTS), key=len, reverse=True))}),? (20[0-9]{{2}})(?![0-9])")


def easter(year: int) -> date:
    """Easter Sunday of a year in the Gregorian calendar (the anonymous algorithm of 1876)."""
    a, (b, c) = year % 19, divmod(year, 100)
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    e = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    month, day_ = divmod(h + e - 7 * ((a + 11 * h + 22 * e) // 451) + 114, 31)
    return date(year, month, day_ + 1)


def _feast(m: re.Match) -> str:
    return date.fromordinal(easter(int(m[2])).toordinal() + _FEASTS[m[1]]).isoformat()


def asked(field: str, labels: tuple[str, ...] = ()) -> str:
    """Which day of a span a field's name asks for: "first", "last", or "" when it says neither or both. Where the name says neither, its
    labels may, all the same; a label that says the other end leaves none."""
    if labels:
        name, said = asked(field), {asked("_".join(_words(label))) for label in labels}
        if name:
            return name if said <= {name, ""} else ""
        return said.pop() if len(said) == 1 else ""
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
    s = _FEAST.sub(_feast, s)
    which, spans, m = asked(field, labels), True, None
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
        got, free, fit = first if which == "first" else last, _FROM, {first.weekday(), last.weekday()}
    else:
        got = _day(m, "b")
        if got is None:
            return None, ""
        if not _agrees(m, "b", got):
            return None, OTHER_WEEKDAY
        fit = {got.weekday()}
        free = _FROM if which == "first" else _UNTIL if which == "last" else _UNTIL | _CALLS if own & _ITS_END else frozenset()
    if any(w not in _BEFORE | own | free | WEEKDAYS.keys() and w not in _words(" ".join(labels)) for w in _words(lead)):
        return None, CHANGED if set(_words(lead)) & _MOVES else ""
    if re.match(r"\s*,?\s*[-–—]\s*$", after) and (spans or which != "first"):
        return None, CHANGED
    said = set(_words(after))
    if said - _AFTER - own - WEEKDAYS.keys():
        return None, CHANGED
    if any(WEEKDAYS[w] not in fit for w in said.union(_words(lead)) & WEEKDAYS.keys()):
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


def finished(field: str, text: str, year: int) -> str:
    """A date field's text that lacks only the year as ``YYYY-MM-DD`` in the heading's ``year``, when it has a weekday and that is the day's
    in this year; every other text as it came. Without a weekday nothing says that the year is right: scholarships for 2027 open in October
    2026, and a New Year concert of 2027 may be on 31 December. In the year before or after, the day is on another weekday."""
    if (found := _yearless(text)) is None:
        return text
    s, m = found
    has = m.groupdict()
    back = has.get("am") and has.get("bm") and MONTHS[has["am"].rstrip(".")] > MONTHS[has["bm"].rstrip(".")]
    if back or not (has.get("aw") or has.get("bw") or set(_words(s)) & WEEKDAYS.keys()):
        return text
    return day(field, f"{s[:m.end()]} {year}{s[m.end():]}")[0] or text


# -- days in figures ------------------------------------------------------------------------------------------------------------------
_FIGURES = re.compile(r"(?<![\w.,:/-])([0-9]{1,2})([/-]|\. ?)([0-9]{1,2})\2([0-9]{4}|[0-9]{2})(?![\w/:-]|[.,][0-9])")
# Languages whose writers all put the day first. "en" and "en-US" are left out: many a site's template says so wherever the site is. So are
# languages of countries with two customs (fr-CA, es-US) and those that write the year first (sv, hu, lt).
_DAY_FIRST = frozenset("de fr es it nl da nb nn no pl sr hr bs sl cs sk ru uk pt ro bg fi el tr".split())
_DAY_FIRST_THERE = frozenset("en-gb en-ie en-au en-nz en-in".split())
_NOT_THERE = frozenset("us ca pr pa ph za".split())


def day_first(lang: str, shown: str) -> bool | None:
    """Whether a page writes the day before the month in figures: its other dates say it (``24/12/2026``), else its declared language. None
    when neither does, when its dates are written both ways, or when they and the language differ."""
    code, _, rest = lang.strip().casefold().replace("_", "-").partition("-")
    custom = f"{code}-{rest}" in _DAY_FIRST_THERE or code in _DAY_FIRST and not _NOT_THERE & set(rest.split("-"))
    full = [(int(m[1]), int(m[3])) for m in _FIGURES.finditer(shown) if len(m[4]) == 4]
    first, second = any(a > 12 >= b for a, b in full), any(b > 12 >= a for a, b in full)
    if second and (first or custom):
        return None
    return True if first or custom else False if second else None


def in_figures(field: str, text: str, first: bool | None, shown: str = "", labels: tuple[str, ...] = ()) -> str:
    """A date field's text with its day in figures as ``YYYY-MM-DD``, when it can be one day only: the calendar or the weekday leaves one
    reading, or the page's order (``day_first``) does. Every other text as it came. A year of two figures counts only with that order, and
    when the page writes the same year in full and no year of the 1900s."""
    found = list(_FIGURES.finditer(text))
    if not found or len(text) > LONGEST:
        return text
    short = {m[4] for m in found if len(m[4]) == 2}
    years = set(re.findall(r"(?<![0-9])[0-9]{4}(?![0-9])", shown))
    if short and (first is None or not {"20" + y for y in short} <= years or any(y.startswith("19") for y in years)):
        return text
    got = set()
    for before in (True, False) if first is None else (first,):
        d, month = (1, 3) if before else (3, 1)
        iso = _FIGURES.sub(lambda m, d=d, month=month: f"{'20' * (len(m[4]) == 2)}{m[4]}-{m[month]:0>2}-{m[d]:0>2}", text)
        got.add(day(field, iso, labels)[0])
    got.discard(None)
    return got.pop() if len(got) == 1 else text
