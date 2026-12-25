# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What a page shows with a label beside it, for the fields of an order: ``Condition | Good`` in a table, ``Deadline: 1 March`` in a list.

About half of web pages carry no structured data, and many that do give only a name, a link and a price there. This reads the rest where the
page itself says what a value is. A label counts for a field only when it has the field's own words (``matches``); a few words that mean the
same on any page (``where`` and ``place``) count as one. An order can also name a site's own label for a field (``named``), which is matched
whole. Nothing is guessed: a label with two different values on one page gives none.

A label counts only where it surely speaks of the thing: on a page about one thing, what follows a heading such as "Delivery" or "You may
also like", or a link to another page, is not read. An empty cell is better than another thing's value.

A person's details are left out where a known pattern finds them: labels for a person (seller, owner, contact), values with an e-mail address,
a phone number or a street, and whole rows or blocks that show an e-mail address or a phone number. The words are mostly English, so some get
through. It runs inside the parser sandbox, on the parsed page. The walks and the matching of labels to fields share
one budget. Hidden parts, menus, side boxes and footers are not read."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from datetime import date
from functools import lru_cache

from ..money import about_amounts, holds_a_number, under
from ..money import head as without_currency
from ..parse.htmltree import Doc, Node, in_page_order
from ..redact import redact
from .parts import _PLACE, _SMALL, Named, _may_be_a_person, both_ends, cut
from .people import _IN_NAMES, WORK_CODE, like_a_person, mostly_people, other_script
from .values import _NO, _YES

VISITS = 200_000       # nodes one page's labels may visit, all walks together; matching a label to a field counts as a visit
MAX_ROWS = 50          # extract.MAX_RECORDS (a test keeps the two equal)
MAX_VALUE = 500        # extract.MAPPED_CAPS["value"] (a test keeps the two equal)
MAX_LABEL = 40
MAX_NAMED = 5          # labels an order may name for one field
MAX_TOWN = 60
MAX_COLUMNS = 100
MAX_HEADINGS = 500     # a page with more headings of one level is not read as cards
_WS = re.compile(r"\s+")
_WORD = re.compile(r"[^\W_]+")
_HIDING_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
_FILLER = re.compile(r"[-–—?]*|n/a|null|undefined", re.I)
_ASIDE = frozenset({"nav", "aside", "footer", "select", "button", "template", "noscript", "script", "style", "head"})
_STRUCK = frozenset({"s", "del", "strike"})   # what the page takes back
_BLOCKS = frozenset({"p", "div", "li", "ul", "ol", "dl", "dt", "dd", "table", "tbody", "thead", "tr", "td", "th", "section", "article",
                     "h1", "h2", "h3", "h4", "h5", "h6", "form", "main", "header"})
_LINES = frozenset({"li", "p", "div", "span", "dd", "td"})   # where a "Label: value" line may stand
_LOOSE = "#line"   # the tag of a line that stands between blocks, in none of its own (``_with_loose``)
_HOLDERS = frozenset({"#document", "html", "body", "main", "section", "article", "div", "td", "dd", "li", "form", "header", "blockquote"})
_ENDS = _BLOCKS | _ASIDE | {"hr", "img", "input", "textarea", "fieldset", "figure", "figcaption", "blockquote", "pre", "address", "center", "details", "label"}
_STOP = frozenset({"a", "an", "the", "of", "or", "and", "in", "for", "to", "on", "by", "is"})
_GENERAL = frozenset({"date", "number", "type", "time", "total", "name"})   # alone, such a label does not say which one it means
_VAGUE = _GENERAL | {"application", "item", "asking", "current"}   # a label may leave these words of a field's name out, and no others
_EXTRA = frozenset({"asking", "current", "date"})                           # "asking price" is the price, "closing date" the deadline
_PHRASES = (("apply by", "deadline"), ("closing date", "deadline"), ("due date", "deadline"))
_SAME = {w: g[0] for g in (("place", "location", "where", "town", "city", "venue"), ("price", "cost"), ("deadline", "closes"),
                           ("licence", "license"), ("length", "duration"), ("colour", "color")) for w in g}
_NAMES = frozenset({"name", "title", "item"})
# A list with a label like these is a list of people, or of things and whom to ask: it is not read.
_REACH = re.compile(r"e?mail\w*|e?mejl|epost|courriel|correo|(tele)?phone\w*|t[eé]l[eé](f|ph)\w*|tel|tlf|tél|mob|mobile?|móvil|gsm|cell|cellphone|"
                    r"handy|handynummer|fax|sms|whats\s?app|viber|telegram|[ck]onta[ck]t\w*|contatt\w*|role|surname|birthday|"
                    r"телефон\w*|тел|почта|контакт\w*")
# No field is filled from a label that names a person or an address: an order's person fields are off, and main takes nothing of a Person.
_PERSONAL = frozenset({"seller", "vendor", "owner", "keeper", "breeder", "landlord", "landlady", "agent", "person", "member", "author", "creator",
                       "artist", "designer", "designerin", "gestalter", "gestalterin", "diseñador", "diseñadora",
                       "performer", "host", "organiser", "organizer", "employee", "advertiser",
                       "instructor", "teacher", "tutor", "speaker", "founder", "guardian", "dealer", "manager", "proprietor",
                       "address", "street", "postcode", "zip",
                       "verkäufer", "verkäuferin", "verkaeufer", "händler", "besitzer", "eigentümer", "ansprechpartner", "vendeur", "vendeuse",
                       "propriétaire", "vendedor", "vendedora", "propietario", "venditore", "proprietario", "verkoper", "eigenaar", "säljare",
                       "sælger", "selger", "sprzedawca", "sprzedający", "właściciel", "prodavac", "prodavač", "vlasnik", "продавец", "владелец",
                       "продавац", "власник"})
_WHERE = frozenset({"address", "street", "postcode", "zip"})
_SELLERS = _PERSONAL & {"seller", "vendor", "owner", "keeper", "breeder", "landlord", "landlady", "agent", "advertiser", "dealer", "verkäufer",
                        "verkäuferin", "verkaeufer", "händler", "besitzer", "eigentümer", "vendeur", "vendeuse", "propriétaire", "vendedor",
                        "vendedora", "propietario", "venditore", "proprietario", "verkoper", "eigenaar", "säljare", "sælger", "selger",
                        "sprzedawca", "sprzedający", "właściciel", "prodavac", "prodavač", "vlasnik", "продавец", "владелец", "продавац", "власник"}
_SOLD_BY = re.compile(r"\b(?:posted|listed|sold|advertised|offered|submitted|uploaded|written|designed|design|created) by\b", re.I)
# An order may name a label for a field itself (``how.structured.labels``). These are refused there too, as no word of the field's name vouches
# for them. The first are asked beside "name": "First name", "Full name".
_NAME_PARTS = frozenset({"first", "given", "last", "middle", "family", "maiden", "full"})
_HALF_NAMES = frozenset({"vorname", "nachname", "familienname", "forename", "firstname", "surname", "lastname", "prénom", "apellido", "cognome", "voornaam",
                         "achternaam", "imię", "nazwisko", "prezime", "имя", "фамилия", "отчество", "презиме"})   # beside a column of names: people's
_PERSONAL_TOO = frozenset({"forename", "firstname", "lastname", "fullname", "actor", "attendee", "composer", "contributor", "director", "editor",
                           "translator", "illustrator", "photographer", "trainer", "handler", "adopter", "foster", "fosterer", "carer", "curator",
                           "staff", "recruiter", "recruiting", "recruitment", "coach", "interviewer", "supervisor", "mentor", "lecturer", "leader", "writer",
                           "narrator", "reviewer", "hirer", "headhunter", "ansprechpartnerin", "autor", "autorin", "trainerin", "auteur", "autora",
                           "reclutador", "reclutadora", "recruteur", "recruteuse", "контакт", "автор", "тренер"})
# Words for a birth, in a label, a field's name or a property of structured data. A few are taken only as they stand in such a label ("Nato il").
_BIRTH = re.compile(r"(?<![^\W_])(?:born|birth(?!ing|stone)\w*|dob|d\. ?o\. ?b|geboren\w*|geburts?(?:tag|datum|ort|jahr|name)?|geb(?=\.? am|\.?$)|geboorte\w*|"
                    r"verjaardag|née?|naissance|nacid[oa]|nació|nacimiento|cumpleaños|nat[oa](?= il| a |$)|nascita|compleanno|nascid[oa]|nascimento|"
                    r"urodz(?:on|en|in)\w*|ur(?=\.)|ro[đd]en(?:a|dan)?|ro[đd]enj[ae]|rodjen\w*|рођен\w*|рођењ\w*|роди(?:лся|лась)|рожден\w*|народи(?:вся|лася)|"
                    r"народжен\w*|född|födelse\w*|född\w*|født|fødsels?\w*|geb[. -]{0,3}dat(?:um)?|b['’]?day|д\. ?р|syntym\w*|syntynyt)(?![^\W_])", re.I)
# Who leads, runs, opens or signs a thing: mostly a private person's name. "Guide price" and "Signed copies" are something else.
_DONE_BY = re.compile(
    r"\b(?:led|run|opened|signed|hosted|guided|taught|presented|organi[sz]ed|chaired) by\b|\b(?:geleitet|geführt|eröffnet|signiert|moderiert) von\b"
    r"|\b(?:dirigé|animé|guidé|encadré|ouvert|présenté|signé)e?s? par\b|\b(?:dirigid|guiad|impartid|inaugurad|presentad|firmad)[oa]s? por\b"
    r"|\b(?:condott|guidat|tenut|apert|inaugurat|presentat|firmat|dirett)[oaie] da\b|\b(?:geleid|geopend|gesigneerd|gepresenteerd) door\b"
    r"|\b(?:prowadzon|otwart|podpisan)\w* przez\b|\b(?:ledd|ledet|öppnad|åbnet|åpnet|signerad|signert|signeret) (?:av|af)\b"
    r"|^(?:(?:tour|your|our|walk|course) )?(?:guides?|guía|guida|gids|przewodnik|vodič|водич|гид|signed|signiert|signé|firmado|firmato|"
    r"leitung|leiding|dirección)$"
    r"|\b(?:(?:kurs|tour|wander|reise)leit(?:ung|er|erin)|dozent(?:in)?|referent(?:in)?|docente?s?|insegnante|relatore|relatrice|animat(?:eur|rice)|"
    r"format(?:eur|rice)|intervenante?|conférenci(?:er|ère)|ponente|cursusleid(?:er|ing)|begeleid(?:er|ing)|kurs(?:us)?leder|kursledare|underviser|"
    r"prowadząc[ya]|prowadzi|wykładowca|predavač|voditelj|предавач|водитељ|преподаватель|ведущ(?:ий|ая)|экскурсовод|лектор)\b", re.I)
# How a number is dialled. Days, sizes and book numbers are taken out of the value first (``_undialled``).
_DAY = r"(?:[0-3]?\d([./-])[0-3]?\d\{0}(?:1[5-9]|20)\d\d|(?:1[5-9]|20)\d\d([./-])[01]?\d\{1}[0-3]?\d)"
_DAYS = re.compile(rf"(?<!\d)(?<!\d[./-]){_DAY.format(1, 2)}(?:\s?[-–/]\s?{_DAY.format(3, 4)})?(?!\d)(?![./-]\d)")
_SHORT_DAY = re.compile(r"(?<!\d)(?<!\d[./\s-])[0-3]?\d([./-])[0-3]?\d\1\d\d(?!\d)(?![./\s-]\d)")   # 06.12.34, but not 06.12.34.56.78
_SIZES = re.compile(r"(?<![\d+(])(?<!\d[\s./-])[1-9]\d{0,4}(?:[.,]\d+)?(?:\s?[\sx×*/–-]\s?[1-9]\d{0,4}(?:[.,]\d+)?){1,3}\s?(?:mm|cm|kg|km|inch(?:es)?)\b", re.I)
_NUMBER = re.compile(r"(?<![\w$€£+.,-])(?:\+\s?)?\(?\d[\d\s().-]{6,22}\d(?![\w%])")
_DIALLED = re.compile(r"(?:(?<!\w)|(?<=tel)|(?<=mob)|(?<=call))(?<!\d[.,])\(?0\d[\d\s()./-]{6,20}\d(?!\w)", re.I)   # a national number: 0777 123456
_BARE = re.compile(r"(?<![\w/=#.,$€£-])(?:\d{10,11}|\d{3}[ -]\d{7})(?![\w%/-]|[.,]\d|\s?(?:bytes?|[kmgt]?b|rows?|records?|views?|years?)\b)", re.I)
_RING = re.compile(r"\b(?:tel|telefon|phone|call|ring|mob|mobile|whatsapp|sms|anrufen|тел)\b\D{0,20}\d[\d\s()./-]{4,}\d", re.I)
_A_CODE = re.compile(r"\b(?:no|nr|number|id|ref|reference|sku|code|item|lot|model|serial|catalogue|catalog|stock|part|artikel\w*|réf)\b", re.I)
_EMAIL_AT = re.compile(r"[\w.+-]{1,64}\s?[\[({]\s?at\s?[\])}]\s?[\w-]{1,64}\s?[.\[({]", re.I)   # jane(at)mail.example
# Its digits stand in groups as a phone number's do. A whole word only: "Clean" and "Jean" have "ean" in them.
_ISBN = re.compile(r"(?<![^\W\d_])(?:[ep]?is[bs]n|ean|eancode|gtin|upc|barcode|barcodenummer|strichcode)s?(?![^\W\d_])", re.I)
_ITS_NUMBER = re.compile(r"(?<![\w+])\d[\d -]{6,20}[\dXx](?!\w)")
# A street is told by a house number beside a street word, in any field. The words are the common ones of a few languages, so some get through.
_NOT_A_ROAD = r"(?!(?:off|on|for|by|the|per|and|miles?|km|days?|weeks?|months?|hours?|years?|mm|cm|m|in|inch|speed)\b)"
_STREET = re.compile(
    rf"\b\d{{1,4}}[a-z]?,? (?:{_NOT_A_ROAD}[^\W\d_][\w'’.-]{{0,30}} ){{1,3}}(?:street|road|lane|avenue|boulevard|terrace|crescent|mews)\b"
    rf"|\b\d{{1,4}}[a-z]?,? (?:{_NOT_A_ROAD}[^\W\d_][\w'’.-]{{0,30}} ){{1,3}}(?:st|rd|ln|ave|blvd)\b\.?(?:,|$)"
    rf"|\b{_NOT_A_ROAD}[^\W\d_][\w'’-]{{1,30}} (?:street|road|lane|avenue|boulevard) \d{{1,4}}(?: ?[a-z])?\b"
    r"|\w{2,30}(?:straße|strasse|str\.|gasse|weg|platz|gatan|gata|vägen|gade|vej|straat|laan) ?\d{1,4}(?: ?[a-z])?\b"
    r"|\b(?:rue|calle|ulica|ul\.|avenida|rua|viale|piazza|улица|ул\.) (?:[^\W\d_][\w'’.-]{0,30},? ){1,4}\d{1,4}(?: ?[a-z])?\b"
    r"|\b\d{1,4},? (?:bis |ter )?(?:rue|avenue|boulevard|allée) \w", re.I)
_CLOSE = r"(?:Drive|Dr|Close|Court|Way|Place|Square|Row|Hill|Walk|Grove|Gardens|Parade)"
_STREET_TOO = re.compile(r"\b\d{1,4}[a-z]?,? (?!Wheel|[KMGT]B |Hard |Disk |Flash |USB |Belt )(?:[A-Z][\w'’.-]{0,30} ){1,3}"
                         rf"(?:(?<!Wheel )(?<!Hand ){_CLOSE}\b|(?:St|Rd|Ln|Ave|Blvd)\b)"
                         rf"|\b(?:at|from|near|to|see|visit) \d{{1,4}}[a-z]? (?:[^\W\d_][\w'’.-]{{0,30}} ){{1,2}}(?i:{_CLOSE})\b")
_MODEL_YEAR = re.compile(r"(?:19|20)\d\d\b")   # "1998 Buick Park Avenue": outside a field for a place such a number is no house's
_ASK = re.compile(r"\b(?i:ask|call|ring|contact|phone|e-?mail|message|speak to|talk to|write to|(?:sold|offered|listed|posted|advertised|owned) by)"
                  r"(?: for| to)? [^\W\d_a-zß-öø-ÿа-я][^\W\d_]+")
# In a field for a place a number beside a name is taken for a house number, unless the name is of a hall, a zone and the like.
_PLACES = frozenset({"place", "area", "region", "pickup", "collection", "site", "base", "based"})
_HOUSE = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]? ?\d[A-Z]{2}\b|\bc/o\b|\b(?:[Ff]lat|[Aa]partment|[Aa]pt\.?) \d|^\d{1,4}[a-z]?,? [^\W\d_a-z][\w'’-]*(?: |$)"
                    r"|\b(?!(?:Hall|Zone|District|Pier|Room|Building|Level|Region|Stand|Booth|Gate|Platform|Terminal|Studio)\b)"
                    r"[^\W\d_][\w'’.-]{1,30} (?:\d{1,4}[a-z]?(?:/\d{1,3}[a-z]?)?(?:,|$)|(?!(?:19|20)\d\d )\d{1,4}[a-z]?(?:/\d{1,3}[a-z]?)?,? [^\W\d_a-z])"
                    rf"|\b\d{{1,4}}[a-z]?,? (?:[^\W\d_][\w'’.-]{{0,30}} ){{1,3}}(?i:{_CLOSE})(?:,|$)")
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6", "summary", "legend", "caption"})
_FACTS = frozenset({"detail", "specification", "spec", "fact", "information", "info", "about", "overview", "feature", "characteristic", "summary",
                    "description", "glance"})
_FACTS_TOO = frozenset({"key", "quick", "technical", "at", "this", "product", "item", "full", "main"})
_SECTIONS = frozenset({"delivery", "shipping", "postage", "return", "review", "cookie", "related", "similar", "recommended", "recommendation", "payment",
                       "you", "may", "might", "also", "like", "more", "other", "our", "your", "u", "us", "we", "team", "staff", "member", "people",
                       "volunteer", "shop", "privacy", "newsletter", "contact", "seller", "customer", "testimonial", "opening", "hour", "policy",
                       "option", "item", "product", "from", "this", "information", "detail", "about"})
# Labels with what only a person has, or with a person behind them: two fields can't share one (``said_of_people``).
_LIFE = frozenset({"born", "occupation", "profession", "nationality", "citizenship", "education", "qualification", "pronoun", "hobby", "hobbie",
                   "experience", "position", "beruf", "geboren", "ausbildung", "profesión", "nacido", "nacida", "métier", "né", "née", "zanimanje",
                   "rođen", "rođena", "профессия", "родился", "родилась"})
# Beside names that may all be people's, a label like these, or one of ``_LIFE`` or ``_PEOPLE``, tells a list of people (``_all_people``).
_A_LIFE = frozenset({"age", "alter", "âge", "edad", "età", "leeftijd", "wiek", "возраст", "vorname", "nachname", "familienname", "prénom", "apellido",
                     "died", "funeral", "obituary", "spouse", "married", "joined", "user", "username",
                     "cognome", "voornaam", "achternaam", "imię", "nazwisko", "prezime", "имя", "фамилия", "отчество", "презиме"})
_PEOPLE = frozenset({"kapitän", "capitaine", "capitán", "capitano", "kapitein", "kapitan", "kapetan", "капитан",
                     "player", "student", "pupil", "musician", "singer", "captain", "winner", "volunteer", "candidate", "coach", "who", "tenant", "resident",
                     "patient", "client", "customer", "colleague", "doctor", "nurse", "driver", "pilot", "champion", "runner", "rider", "athlete", "judge",
                     "chair", "chairman", "secretary", "treasurer", "president", "spieler", "spielerin", "mitglied", "lehrer", "lehrerin", "schüler",
                     "trainerin", "wer", "jugador", "alumno", "profesor", "profesora", "miembro", "joueur", "élève", "professeur", "membre", "igrač",
                     "učenik", "nastavnik", "član", "ko", "игрок", "ученик", "учитель", "член", "кто"})
_LEADS_PEOPLE = frozenset({"name", "dj", "moderator", "facilitator", "team", "mentor", "panelist", "panellist", "narrator",
                           "guide", "leader", "presenter", "maker", "referee", "conductor", "cast", "crew", "lead", "guest", "soloist", "band", "von", "mit",
                           "par", "avec", "por", "con", "leitung", "leiter", "leiterin", "führung", "guía", "vodič", "ведущий", "гид", "мастер"})
# A page's heading made of these words, or of the ones above, names a part of a site and no thing.
_PARTS = frozenset({"visit", "visiting", "find", "faq", "help", "support", "home", "welcome", "term", "condition", "price", "pricing", "fee", "menu", "new",
                    "blog", "press", "job", "career", "sale", "how", "it", "work", "imprint", "impressum", "kontakt", "contacto", "contatti", "über", "uns",
                    "preise", "tarif", "precio", "prezzi", "nou", "propo", "equipo", "équipe", "agb", "datenschutz", "aktuell", "aktuelle", "news",
                    "get", "touch", "booking", "book", "where", "place", "nama", "нама", "радно",
                    "map", "direction", "profile", "profil", "perfil", "profilo", "basket", "cart",
                    "memory", "remembering", "her", "his", "login", "account", "search", "result", "error"})
_MANY = frozenset({"our", "all", "list", "catalogue", "catalog", "index", "overview", "unsere", "unser", "alle", "übersicht", "nos", "tou", "toute", "liste",
                   "nuestro", "nuestra", "todo", "toda", "lista", "nostri", "nostre", "naši", "naše", "svi", "sve", "наши", "все", "список"})
_SIDE = frozenset({"related", "recommended", "recommendations", "similar", "upsell", "upsells", "cookie", "cookies", "consent", "review", "reviews",
                   "newsletter", "delivery", "shipping"})   # a block whose class has one of these words is no part of what the page is about
_LEADS = re.compile(r"[^:]{0,40}\b(?:(?:also|might|may) (?:like|love|buy|bought|view|viewed|be interested)|recently viewed|bought together)\b", re.I)
_STAYS = re.compile(r"#|(?:mailto|tel|sms|javascript|data):|[^?#]*\.(?:jpe?g|png|gif|webp|avif|svg)(?:[?#]|$)", re.I)


NONE = Named()   # an order that names no labels

_MONTHS = {m[:n]: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
                                           "november", "december"), 1) for n in (3, len(m))} | {"sept": 9}
_NUMBERS = re.compile(r"([0-9]{1,2})([/.-])([0-9]{1,2})\2([0-9]{4})")
_DAY_MONTH = re.compile(r"([0-9]{1,2})(?:st|nd|rd|th)? ([a-z]+)\.?,? ([0-9]{4})")
_MONTH_DAY = re.compile(r"([a-z]+)\.? ([0-9]{1,2})(?:st|nd|rd|th)?,? ([0-9]{4})")


def _iso(year: str, month: int, day: str) -> str | None:
    try:
        return date(int(year), month, int(day)).isoformat()
    except ValueError:
        return None


def dates(texts: list[str]) -> list[str]:
    """The dates one list writes under one label, as year-month-day; a text that is no date stays as it is. ``5/1/2027`` is a day in January
    or in May: it is read only when another date of the same list shows which comes first (``14/1/2027``) and none says the other."""
    numbers = [m for t in texts if (m := _NUMBERS.fullmatch(t))]
    first, second = any(int(m[1]) > 12 for m in numbers), any(int(m[3]) > 12 for m in numbers)
    out = []
    for t in texts:
        got = None
        if (m := _NUMBERS.fullmatch(t)) and first != second:
            got = _iso(m[4], int(m[3]), m[1]) if first else _iso(m[4], int(m[1]), m[3])
        elif (m := _DAY_MONTH.fullmatch(t.casefold())) and m[2] in _MONTHS:
            got = _iso(m[3], _MONTHS[m[2]], m[1])
        elif (m := _MONTH_DAY.fullmatch(t.casefold())) and m[1] in _MONTHS:
            got = _iso(m[3], _MONTHS[m[1]], m[2])
        out.append(got or t)
    return out


def _dated(recs: list[dict[str, str]], names: list[str]) -> None:
    for name in names:
        of = [r for r in recs if name in r]
        for r, v in zip(of, dates([r[name] for r in of]), strict=True):
            r[name] = v


@lru_cache(maxsize=4096)
def words(label: str, one_form: bool = True) -> tuple[str, ...]:
    """The words that say what a label means, in order: small letters, one form for words that mean the same (unless ``one_form`` is off), no
    filler words."""
    text = " ".join(_WORD.findall(label.casefold()))
    for phrase, word in _PHRASES if one_form else ():
        text = re.sub(rf"\b{phrase}\b", word, text)
    out = []
    for w in text.split():
        if w not in _STOP:
            w = _SAME.get(w, w) if one_form else w
            out.append(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
    return tuple(out)


# These lists are compared with ``words``, so each is kept as it writes them.
_LIFE, _PEOPLE = (frozenset(said for w in told for said in words(w)) for told in (_LIFE, _PEOPLE))


def of_birth(label: str) -> bool:
    """Whether a label, a field's name or a property is for a birth: its day or its place."""
    return bool(_BIRTH.search(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", label).replace("_", " ").strip()))


def _reaches(labels: tuple[str, ...]) -> bool:
    return any(_REACH.fullmatch(w) for w in labels)


def about_a_person(label: str) -> bool:
    """Whether a label, or a field's name, is for a person, a birth, an address or a way to reach someone."""
    said = words(label)
    return bool(of_birth(label) or _SOLD_BY.search(label) or _PERSONAL & set(said) or _reaches(said))


def refused(label: str) -> bool:
    """Whether an order may not name this label for a field (``about_a_person`` and a few words more)."""
    said = set(words(label))
    return about_a_person(label) or bool(_DONE_BY.search(label) or said & _PERSONAL_TOO or "name" in said and said & _NAME_PARTS)


def for_a_person(field: str) -> bool:
    """Whether a field, or a property of structured data, holds a person, or a birth, by its name: ``recruiter``, ``author``, ``contactPoint``."""
    name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", field).replace("_", " ")
    said = set(words(name))
    return bool(of_birth(name) or _DONE_BY.search(name) or said & (_PERSONAL - _WHERE | _PERSONAL_TOO | {"contact"}))


def said_of_people(label: str) -> bool:
    """Whether a label mostly has a person's name behind it (``Led by``, ``With``, ``Coach``). Two fields can't share it, as cutting its value
    would leave the bare name."""
    said = set(words(label))
    return refused(label) or bool(said & (_PEOPLE | _LIFE | _LEADS_PEOPLE) or {"by", "with"} & set(_WORD.findall(label.casefold())))


def _checks(number: str) -> bool:
    """Whether a number has the check digit an ISBN, an ISSN or a bar code ends with. Of ten other numbers about nine have not."""
    digits = [10 if c in "Xx" else int(c) for c in number if c.isalnum()]
    if len(digits) in (8, 10) and sum(d * w for d, w in zip(digits, range(len(digits), 0, -1), strict=True)) % 11 == 0:
        return True
    return len(digits) in (8, 12, 13, 14) and 10 not in digits and sum(d * (3 if i % 2 else 1) for i, d in enumerate(reversed(digits))) % 10 == 0


def _undialled(value: str, label: str) -> str:
    """The value without the numbers nobody dials: days, sizes with their unit, and an ISBN or a bar code, when the label or the word before it
    says so and its check digit is right."""
    out = _SIZES.sub(" ; ", _SHORT_DAY.sub(" ; ", _DAYS.sub(" ; ", value)))
    if _ISBN.search(label):
        out = "" if _ITS_NUMBER.fullmatch(out.strip()) else _ITS_NUMBER.sub(lambda m: " ; " if _checks(m[0]) else m[0], out)
    for word in reversed(list(_ISBN.finditer(out))):
        m = _ITS_NUMBER.search(out, word.end(), word.end() + 40)
        if m and _checks(m[0]) and re.fullmatch(r"[\s:#.-]*(?:1[03][\s:#-]+)?", out[word.end():m.start()]):
            out = out[:m.start()] + " ; " + out[m.end():]
    return re.sub(r"(?<=[^\d\s])[.,](?=\(?\d)", " ", out)   # tel.0777 123456


def _dialled(value: str, label: str) -> bool:
    text = _undialled(value, label)
    if _RING.search(text) or any(9 <= sum(c.isdigit() for c in m[0]) <= 15 for m in _DIALLED.finditer(text)):
        return True
    for m in _NUMBER.finditer(text):
        if 9 <= sum(c.isdigit() for c in m[0]) <= 15 and (m[0].startswith("+") or len(re.findall(r"\d+", m[0])) >= 3):
            return True
    if _A_CODE.search(label.replace("_", " ")) or not any(c.isalpha() for c in text) and not re.search(r"\d-\d", text):
        return False   # a number alone, or one the page calls a number of something
    return any(not _A_CODE.search(text[max(0, m.start() - 15):m.start()]) for m in _BARE.finditer(text))


def reaches_a_person(value: str, label: str = "") -> bool:
    """Whether a value holds an e-mail address, a handle or a phone number, by the store's own patterns (``redact``) and a few more. A day, a
    size and a book's number are none (``_undialled``), but a phone number beside one is."""
    return bool(redact(value).counts.keys() & {"email", "handle"} or _EMAIL_AT.search(value)) or _dialled(value, label)


def _gives_a_street(value: str, label: str) -> bool:
    """Whether a value has a street with a house number, or a name after a word such as "ask"; for a place, also a post code or a number beside
    a name. The value is then left out whole: a cut one would not be what the page says."""
    if _PLACES & set(words(label.replace("_", " "))):
        return bool(_STREET.search(value) or _STREET_TOO.search(value) or _HOUSE.search(value) or _ASK.search(value))
    text = _MODEL_YEAR.sub("", value)
    return bool(_STREET.search(text) or _STREET_TOO.search(text) or _ASK.search(value))


def matches(field: str, label: str, named: Named = NONE) -> bool:
    """Whether a label on a page names an order's field: the same words in any order; or fewer of them, when they have the field's main
    word and leave out only a vague one: ``Deadline`` for ``application_deadline``, ``Rooms`` for ``number_of_rooms``, but not ``Cost`` for
    ``delivery_cost``; or any of the words in ``fee_or_stipend``; or a label the order names for the field, as a whole. None of these for a
    field or a label that is about a person."""
    parts = field.casefold().split("_")
    f, said = words(field.replace("_", " ")), words(label)
    if about_a_person(label) or about_a_person(field.replace("_", " ")):
        return False
    if words(label) in named.get(field, ()):
        return True
    if not f or not said:
        return False
    if set(said) == set(f) or set(f) < set(said) and set(said) - set(f) <= _EXTRA:
        return True
    if not set(said) < set(f) or set(said) <= _GENERAL:
        return False
    if "or" in parts:
        return True
    if not set(f) - set(said) <= (_VAGUE | {"length"} if "_of_" in field.casefold() else _VAGUE):   # "Stay" is length_of_stay
        return False
    mains = [words(part.replace("_", " ")) for part in field.casefold().split("_of_")]
    return any(m and m[-1] in said for m in mains)


def _said_in_full(field: str, label: str, named: Named = NONE) -> bool:
    return matches(field, label, named) and (words(label) in named.get(field, ()) or set(words(label)) == set(words(field.replace("_", " "))))


def _but_for_its_currency(field: str, label: str, named: Named) -> bool:
    """Whether a label names a price's field once the currency it ends with is taken off ("Fee in EUR"). Asked only when no label does as it is."""
    return field in named.prices and matches(field, without_currency(label)[0], named)


def _as_a_place(field: str, named: Named) -> str:
    """A field's name with the labels named for it, so a value read under "Location" has the checks for a place in a field of any name."""
    said = [w for label in sorted(named.get(field, ())) for w in label]
    return " ".join((field, *said))


def _own(field: str, label: str, value: str, named: Named, headed: bool = True) -> str:
    """What a value under a label gives one field: all of it, its part of a value two fields share (``parts``), or nothing: when it gives both
    ends of a way to one, and, of a shared one, when the whole tells how to reach a person or gives a street, or the label is said of people."""
    part = named.parts.get((field, words(label)))
    if part is None:
        return "" if both_ends(field, label, value) else under(label, value) if headed and field in named.prices else value
    place = _as_a_place(field, named) + (" place" if words(label)[0] == "at" else "")
    if not value or said_of_people(label) or reaches_a_person(value, place) or _gives_a_street(value, place):
        return ""
    return cut(value, field, *part)


def _hides(n: Node) -> bool:
    a = n.attrs
    return "hidden" in a or a.get("aria-hidden", "").strip().lower() == "true" or bool(_HIDING_STYLE.search(a.get("style", "")))


def _within(n: Node, budget: list[int]) -> Iterator[Node]:
    """Every node below this one, seen or not."""
    stack = list(n.children)
    while stack and budget[0] > 0:
        budget[0] -= 1
        c = stack.pop()
        yield c
        stack.extend(c.children)


def _with_loose(n: Node, budget: list[int]) -> list[Node]:
    """A node's children, and before the first part of each line that stands straight in the node, beside its blocks, one made for that line
    (``Hull: larch<br>Built: 1999<p>...``). A node without blocks that is read as lines anyway (``_LINES``) needs none."""
    if n.tag not in _HOLDERS or n.tag in _LINES and not any(c.tag in _BLOCKS for c in n.children):
        return n.children
    out: list[Node] = []
    line: list[Node | str] = []

    def end() -> None:
        if any(isinstance(c, str) for c in line) or len(line) > 1 or line and line[0].tag != "a":   # a link alone is no line of facts
            made = Node(_LOOSE, {}, n, n.depth + 1)
            for c in line:
                if isinstance(c, str):
                    made.texts.append(c)
                    made.text_at.append(len(made.children))
                else:
                    made.children.append(c)
            out.append(made)
        out.extend(c for c in line if not isinstance(c, str))
        line.clear()

    for c in in_page_order(n):
        if isinstance(c, str) or c.tag != "br" and c.tag not in _ENDS and not any(d.tag in _ENDS for d in _within(c, budget)):
            line.append(c)
        else:
            end()
            out.append(c)
    end()
    return out


def _walk(root: Node, budget: list[int], loose: bool = False) -> Iterator[Node]:
    """The nodes a reader sees below ``root``, in page order, without menus, side boxes and footers; with ``loose`` also a node for each line
    that stands in no block of its own."""
    stack = list(reversed(_with_loose(root, budget) if loose else root.children))
    while stack and budget[0] > 0:
        n = stack.pop()
        budget[0] -= 1
        if n.tag in _ASIDE or _hides(n) or _SIDE & set(_WORD.findall(n.attrs.get("class", "").casefold())):
            continue
        yield n
        if n.tag != _LOOSE:   # its parts come after it, as its parent's
            stack.extend(reversed(_with_loose(n, budget) if loose else n.children))


def _lines(node: Node, budget: list[int]) -> list[str]:
    """A node's visible text without what is struck through, a line for each ``br``."""
    parts: list[str] = []
    total, stack = 0, [node]
    while stack and total <= 8 * MAX_VALUE and budget[0] > 0:
        n = stack.pop()
        if isinstance(n, str):
            parts.append(_WS.sub(" ", n))
            total += len(n)
            continue
        budget[0] -= 1
        if n.tag == "br":
            parts.append("\n")
        elif n.tag not in _STRUCK and not _hides(n):
            stack.extend(reversed(in_page_order(n)))
    return [t for t in (_WS.sub(" ", line).strip() for line in " ".join(parts).split("\n")) if t]


_SIGN = re.compile(r"([✓✔✗✘])[\ufe0e\ufe0f]?\s*([^\W\d_]*)[.!]?")
# What a label or a title may say beside the plain yes or no without meaning anything else than the sign.
_SAYS_YES = _YES | set("included available tick ticked check checked checkmark".split()) | {"check mark", "tick mark"}
_SAYS_NO = _NO | set("excluded unavailable cross".split()) | {"not included", "not available", "cross mark"}
# Names of a class that say of a tick that it does not count, and of a cross that it is no "no". Whole names, so "no-wrap" says nothing.
_NO_TICK = "off no not none false disabled inactive unavailable excluded unchecked".split()
_NOT_A_YES = frozenset([*_NO_TICK, *(f"{a}-{b}" for a in ("is", "tick", "check", "icon") for b in _NO_TICK), "not-included", "not-available",
                        *"muted text-muted dimmed faded grey gray greyed grayed".split()])
_NOT_A_NO = frozenset("yes true included available disabled inactive muted is-disabled is-inactive text-muted".split())


def _sign_in_doubt(text: str, node: Node) -> bool:
    """Whether ``text`` is a tick or a cross and the code around it says something else: a name for screen readers, a title or a picture's text
    that does not say the same; a class such as "off"; a sign made pale; or a button or a link, whose cross takes something away."""
    m = _SIGN.fullmatch(text)
    if not m or m[2] and m[2].casefold() not in _YES | _NO:
        return False
    same, against = (_SAYS_YES, _NOT_A_YES) if m[1] in "✓✔" else (_SAYS_NO, _NOT_A_NO)
    stack, seen = [node], 0
    while stack and seen < 100:
        n = stack.pop()
        seen += 1
        said = {n.attrs[k].strip().casefold() for k in ("aria-label", "title", "alt") if n.attrs.get(k, "").strip()}
        if (said - same or n.tag in ("button", "a") or "opacity" in n.attrs.get("style", "").casefold()
                or against & set(re.sub("[-_]+", "-", n.attrs.get("class", "").casefold()).split())):
            return True
        stack.extend(n.children)
    return bool(stack)


def text_of(node: Node, budget: list[int]) -> str:
    """The node's visible text as one value; "" when it is a filler or too long for a value (a cut value would be a wrong one)."""
    text = " ".join(_lines(node, budget))
    return "" if len(text) > MAX_VALUE or _FILLER.fullmatch(text) or _sign_in_doubt(text, node) else text


def _cells(row: Node) -> list[Node]:
    return [c for c in row.children if c.tag in ("td", "th") and not _hides(c)]


def _rows(table: Node, budget: list[int]) -> list[Node]:
    """The table's rows; [] when it holds another table."""
    out = []
    for n in _walk(table, budget):
        if n.tag == "table":
            return []
        if n.tag == "tr":
            out.append(n)
    return out


_A_SUM = re.compile(r"[€£$]|(?:^|\d\s?)(?:eur|euros?|usd|gbp|chf|kr|zł|kč|ft|lei|лв|₽|руб)(?![^\W\d_])", re.I)


def _of_facts_alone(table: Node, asked: list[str], named: Named, budget: list[int]) -> bool:
    """Whether a table of plain cells (no ``th``) tells one thing's facts, a label and its value in each row, and is no list of things with a
    price or a colour each. Every row has two cells and no label is there twice. Either a colon stands behind every label, or two of the
    labels are the order's (``asked``), no heading of the order stands in the second cell of the first row and the values are not mostly sums.
    Never a table that tells how to reach someone or that has a label for a person's life."""
    pairs: list[tuple[str, str]] = []
    for row in _rows(table, budget):
        cells = _cells(row)
        if [c.tag for c in cells] != ["td", "td"] or len(pairs) >= MAX_COLUMNS or any(n.tag == "a" for n in _walk(cells[0], budget)):
            return False
        label, value = (text_of(c, budget) for c in cells)
        if label or value:
            pairs.append((label, value))
    labels, values = [label for label, _ in pairs], [value for _, value in pairs if value]
    said = [words(label) for label in labels]
    if len(pairs) < 2 or not all(said) or len(set(said)) < len(said) or max(map(len, labels)) > MAX_LABEL + 2:
        return False
    if _of_people(labels) or any((_LIFE | _PEOPLE) & set(w) for w in said) or any(reaches_a_person(v, label) for label, v in pairs):
        return False
    if len(values) > 1 and all(map(_may_be_a_person, values)):
        return False
    if all(label.endswith(":") for label in labels):
        return True
    budget[0] -= (len(labels) + 1) * len(asked)
    if budget[0] <= 0 or any(matches(name, pairs[0][1], named) for name in asked) or 2 * sum(bool(_A_SUM.search(v)) for v in values) > max(len(values), 2):
        return False
    return sum(any(matches(name, label, named) for name in asked) for label in labels) >= 2


_HOUR, _MINUTES = re.compile(r"(?<!\d)\d{1,2}$"), re.compile(r"\d\d(?!\d)")


def _pairs(nodes: list[Node], budget: list[int], asked: list[str] | None = None, named: Named = NONE) -> list[tuple[str, str, Node]]:
    """Each label with its value, and the node it stands in: ``dt`` and ``dd``, a row of one ``th`` and one ``td``, a "Label: value" line, and
    a row of two plain cells in a table of facts (``_of_facts_alone``), which is told by the fields the order has (``asked``)."""
    out = []
    told: dict[int, set[tuple[str, str]]] = {}   # what a loose line said, for each ``span`` in it, so that it is not said twice
    plain: dict[int, bool] = {}   # the tables of plain cells met so far, and whether they tell facts
    for n in nodes:
        if budget[0] <= 0:
            break
        if n.tag in ("dl", "div"):
            for dt, dd, more in zip(n.children, n.children[1:], [*n.children[2:], None], strict=False):
                if dt.tag == "dt" and dd.tag == "dd" and (more is None or more.tag != "dd") and not _hides(dt) and not _hides(dd):
                    out.append((text_of(dt, budget), text_of(dd, budget), dt))
        if n.tag == "tr":
            cells = _cells(n)
            if [c.tag for c in cells] == ["th", "td"]:
                out.append((text_of(cells[0], budget), text_of(cells[1], budget), n))
            elif [c.tag for c in cells] == ["td", "td"] and (table := next((a for a in n.ancestors() if a.tag == "table"), None)) is not None:
                if id(table) not in plain:
                    plain[id(table)] = _of_facts_alone(table, asked or [], named, budget)
                if plain[id(table)]:
                    out.append((text_of(cells[0], budget), text_of(cells[1], budget), n))
        elif n.tag == _LOOSE or n.tag in _LINES and not any(c.tag in _BLOCKS for c in n.children):
            if n.tag == "span" and n.parent is not None and n.parent.tag in _LINES:
                continue   # read with the line it is a part of
            before = len(out)
            for line in _lines(n, budget):
                label, colon, value = line.partition(":")
                if _HOUR.search(label) and _MINUTES.match(value):
                    continue   # the colon of a clock time: "Start 10:30"
                value = value.strip()
                if (colon and 0 < len(label) <= MAX_LABEL and value and len(value) <= MAX_VALUE and not value.startswith("//")
                        and not re.search(r"\w:(\s|$)", value)):   # two labels on one line: where the first value ends is not said
                    out.append((label, "" if _FILLER.fullmatch(value) or _sign_in_doubt(value, n) else value, n))
            if n.tag == _LOOSE:
                told.update((id(c), {(label, value) for label, value, _ in out[before:]}) for c in _within(n, budget) if c.tag == "span")
            elif id(n) in told:
                out[before:] = [p for p in out[before:] if p[:2] not in told[id(n)]]
    return [(label.rstrip(" :?"), value, n) for label, value, n in out if 0 < len(label) <= MAX_LABEL + 2]


def _taken(pairs: list[tuple[str, str]], names: list[str], budget: list[int], named: Named) -> dict[str, str]:
    """The value of each field whose label is there with one value only. The field's exact words, and the labels the order names for it, go
    before fewer of its words.
    Each different label is matched once; {} when the budget does not reach for all of them, as a second value may be among the rest."""
    said: dict[str, set[str]] = {}
    for label, v in pairs:
        if v:
            said.setdefault(label, set()).add(v)
    budget[0] -= len(said) * len(names)
    if budget[0] <= 0:
        return {}
    out: dict[str, str] = {}
    for name in names:
        fits = [label for label in said if matches(name, label, named)] or [label for label in said if _but_for_its_currency(name, label, named)]
        full = [label for label in fits if _said_in_full(name, label, named)]
        found = set().union(*(said[label] if len(said[label]) > 1 else {_own(name, label, v, named) for v in said[label]} - {""} for label in full or fits))
        if len(found) == 1:
            [out[name]] = found
    return out


def _of_people(labels: list[str]) -> bool:
    return any(of_birth(label) or _reaches(tuple(_WORD.findall(label.casefold()))) for label in labels)


def _all_people(names: list[str], labels: set[str]) -> bool:
    """Whether a list is one of people: each name may be a person's and a label beside them is one people have (``Occupation``, ``Age``,
    ``Captain``). Without such a label nothing tells "Anna Kowalski" from a thing's name in capitals."""
    return bool(names) and all(map(_may_be_a_person, names)) and any((_A_LIFE | _LIFE | _PEOPLE) & set(words(label)) for label in labels)


# Heads that are never a person's: boats, pubs, hotels, films, courses and routes, in the twelve languages of ``values``. A short closed list.
_THING_HEADS = frozenset(said for w in """boat ship vessel yacht pub inn hotel guesthouse film movie course route walk trail
    boot schiff kneipe gasthof gasthaus kurs route wanderweg bateau navire bistrot hôtel cours itinéraire sentier barco buque taberna película curso ruta
    sendero barca nave osteria albergo corso percorso sentiero schip kroeg café cursus wandeling båt fartyg krog hotell kurs vandringsled
    skib kro hotel kursus rute skip løype statek łódź karczma szlak trasa brod čamac kafana staza film tečaj
    корабль лодка паб гостиница отель фильм курс маршрут брод чамац кафана хотел филм стаза""".split() for said in words(w))


def _things(rows: list[tuple[str, str]], column: str = "", known: bool = False) -> bool:
    """Whether a list, each row a name and the first line of it, may give rows: not when its names look like people's (``mostly_people``), unless
    they are ``known``. In a column ``Title``, ``Item`` or ``Boat`` they must surely be people's. A name with the word its ``column`` is headed with is a
    thing's: "Solo Box" under "Box"."""
    head = set(words(column)) - _NAMES - _IN_NAMES
    kind = set() if other_script(column) else {w for w in head - _PERSONAL - _PERSONAL_TOO - _PEOPLE if len(w) > 2}
    names = ["" if not name else "1" if kind & set(words(name)) else line if like_a_person(line) > like_a_person(name) else name for name, line in rows]
    return known or not mostly_people(names, sure=words(column) in (("title",), ("item",)) or bool(head) and head <= _THING_HEADS)


def of_people(recs: list[dict[str, str]], field: str, whole: bool) -> bool:
    """Whether what a recipe read is people, by the ``field`` for the name; one called ``title`` is judged as a column ``Title``. ``whole``: the
    recipe reads a page as one record, which is no list, so only a common given name tells a person there."""
    names = [rec.get(field, "") for rec in recs]
    return mostly_people(names, sure=True) if whole else bool(names) and not _things([(n, n) for n in names], field.replace("_", " "))


def _heads(n: Node) -> bool:
    """Whether a node is a heading: by its tag, or a line that is bold as a whole."""
    if n.tag in _HEADINGS:
        return True
    if n.tag not in ("p", "div") or len(n.children) != 1 or n.children[0].tag not in ("b", "strong"):
        return False
    return not any(isinstance(c, str) and c.strip() for c in in_page_order(n))


def _section(text: str) -> bool:
    """Whether a heading or a line only names a part of a page (``Delivery``, ``You may also like``), not a thing."""
    said = words(text) if len(text) <= MAX_LABEL else []
    return bool(said) and set(said) <= _SECTIONS


def _of_facts(text: str, thing: set[str]) -> bool:
    """Whether a heading goes on about the page's thing: ``Details``, ``Key facts``, ``About the Skiff``."""
    said = set(words(text)) if len(text) <= MAX_VALUE else set()
    return bool(said & _FACTS) and said <= _FACTS | _FACTS_TOO | thing


def _leaves(n: Node) -> bool:
    """Whether a node is a link to another page (not to a place on this one, a picture's file or an address to write to)."""
    href = n.attrs.get("href", "").strip() if n.tag == "a" else ""
    return bool(href) and not _STAYS.match(href)


def _of_someone(line: str) -> bool:
    """Whether a line tells who offers a thing, how to reach someone or a person's own life."""
    label, colon, _ = line.partition(":")
    return bool(reaches_a_person(line) or _SOLD_BY.search(line) or _ASK.search(line)
                or colon and (about_a_person(label) or (_LIFE | _PEOPLE) & set(words(label))))


def _is_fact(line: str) -> bool:
    """Whether a line is a label and its value and no more, as ``_pairs`` reads one: ``Hull: larch``."""
    label, colon, value = line.partition(":")
    value = value.strip()
    return bool(colon and _WORD.search(label) and len(label) <= MAX_LABEL and value and len(value) <= MAX_VALUE
                and (_WORD.search(value) or _FILLER.fullmatch(value)) and not (_HOUR.search(label) and _MINUTES.match(value))
                and not value.startswith("//") and not re.search(r"\w:(\s|$)", value))


# A label that points to something else than the thing, in the languages of the label words: its value is another's.
_ELSEWHERE = re.compile(
    r"\W*(?:see|also|next|previous|related|similar|more|other|you (?:may|might)|recommended|siehe|auch|[äa]hnlich\w*|weitere\w*|n[äa]chste\w*|vorherige\w*|"
    r"voir|similaires?|suivante?s?|pr[ée]c[ée]dente?s?|autres?|v[ée]ase|ver tambi[ée]n|siguientes?|anterior(?:es)?|similares|relacionad\w*|otr[oa]s?|"
    r"vedi|successiv\w*|precedent\w*|simili|correlat\w*|altr[ie]|zie|volgende|vorige|vergelijkbaar|gerelateerd\w*|andere|meer|zobacz|nast[ęe]pn\w*|"
    r"poprzedni\w*|podobne|inne|wi[ęe]cej|vidi|pogledaj\w*|sl(?:j)?ede[ćc]\w*|prethodn\w*|sli[čc]n\w*|povezano|jo[šs]|см|смотри\w*|следующ\w*|"
    r"предыдущ\w*|похож\w*|другие|ещ[её])(?![^\W\d_])", re.I)


def _loose_of_the_thing(nodes: list[Node], budget: list[int]) -> list[Node]:
    """The nodes with the loose lines that can be read: all of them when each is a label and its value (``_is_fact``) and none points elsewhere,
    else none, as nothing says where another thing's lines begin. A line that tells of a person is kept whatever else stands there, so that a
    block with it is not read; after one, no further line is read, nor a place straight before it. One with a link to another page is not read."""
    said = {id(n): " ".join(_lines(n, budget)) for n in nodes if n.tag == _LOOSE}
    whole = all(not t or _is_fact(t) and not _ELSEWHERE.match(t) and not _LEADS.match(t) for t in said.values())
    out: list[Node] = []
    over, last = False, None   # the place in ``out`` of the loose line straight before
    for n in nodes:
        if n.tag != _LOOSE:
            last = None if n.tag in _BLOCKS else last
            out.append(n)
        elif _of_someone(said[id(n)]):
            if not over and last is not None and _PLACES & set(words(" ".join(_lines(out[last], budget)).partition(":")[0])):
                del out[last]
            over, last = True, None
            out.append(n)
        elif whole and not over and not any(_leaves(c) for c in _within(n, budget)):
            last = len(out)
            out.append(n)
    return out


def _about_the_thing(nodes: list[Node], budget: list[int], level: str = "h1") -> list[Node]:
    """The nodes that surely speak of the thing a page is about: those after its ``h1`` (or its one heading of another level), up to the first
    heading that is not one for facts, the first line that names another part of the page or the first link to another page, and none in a
    block with such a link."""
    start = next((i for i, n in enumerate(nodes) if n.tag == level), None)
    if start is None:
        return []
    h1 = nodes[start]
    own = {id(h1)} | {id(a) for a in h1.ancestors()}
    inside: set[int] = {id(h1)}   # the heading's own nodes
    thing = set(words(text_of(h1, budget)))
    linked: set[int] = set()
    for n in nodes[start + 1:]:
        if _leaves(n):
            for a in (n, *n.ancestors()):
                if id(a) in own or id(a) in linked:
                    break
                linked.add(id(a))
    out = []
    for n in nodes[start + 1:]:
        if n.parent is not None and id(n.parent) in inside:
            inside.add(id(n))
            continue
        if budget[0] <= 0 or _leaves(n):
            break
        if _heads(n):
            text = text_of(n, budget)
            if ":" not in text and not _of_facts(text, thing):
                break
        elif n.tag in _LINES and not n.children and ((text := text_of(n, budget)) and (_section(text) or _LEADS.match(text))):
            break
        if n.parent is not None and id(n.parent) in linked:
            linked.add(id(n))
        if id(n) not in linked:
            out.append(n)
    return _loose_of_the_thing(out, budget)


def _clear(rec: dict[str, str], named: Named) -> dict[str, str]:
    """The values without those that tell how to reach a person, or a street."""
    return {n: v for n, v in rec.items() if not reaches_a_person(v, _as_a_place(n, named)) and not _gives_a_street(v, _as_a_place(n, named))}


def beside(doc: Doc, names: list[str], budget: list[int], dated: list[str], named: Named = NONE,
           asked: list[str] | None = None) -> dict[str, str]:
    """The fields a page about one thing shows with their labels. A label counts only where it surely speaks of that thing
    (``_about_the_thing``); one that is there more than twice is a list's. A value that tells how to reach a person, or a street, is
    left out. ``asked`` are all fields of the order, also those that are filled already: their labels tell a table of facts from a list."""
    pairs = _pairs(_about_the_thing(list(_walk(doc.root, budget, loose=True)), budget), budget, asked or names, named)
    return _beside([(label, v) for label, v, _ in pairs], names, budget, dated, named)


def _beside(pairs: list[tuple[str, str]], names: list[str], budget: list[int], dated: list[str], named: Named) -> dict[str, str]:
    times: dict[str, int] = {}
    for label, _ in pairs:
        key = " ".join(words(label))
        times[key] = times.get(key, 0) + 1
    rec = _taken([(label, v) for label, v in pairs if times[" ".join(words(label))] <= 2], names, budget, named)
    if budget[0] <= 0:
        return {}
    rec = _clear(rec, named)
    _dated([rec], dated)
    return rec


_AFTER_A_NAME = re.compile(r"['’]s?(?:\s|$)|[?!,;:|@]|\s[–—-]\s|\b(?:not|nicht) (?:found|gefunden)\b|\b404\b|[^\W\d_]\.", re.I)
_A_HANDLE = re.compile(r"[^\W\d_]{4,}[\d_]+")          # tomreed81
_BY_SOMEONE = re.compile(r"[Bb]y [^\W\d_a-z]")
_WRITTEN_BY = frozenset({"byline", "author", "vcard", "card", "profile"})   # words of a class: "h-card" and "vcard" mark a person's card
_LONG = 200            # characters of a paragraph: with two such ones a page is an article or a story, and its facts may be of something else


def _surely_a_thing(name: str) -> bool:
    """Whether a page's heading can't well be a person's name, a sentence or a part of a site. A thing's name in small letters after the first
    word passes ("Tenor bell", "Oak desk 120"). A capital further on may start a person's name, so it passes only in a place's word ("Village
    Hall") or a short code. A first name with a word in small letters ("Anna sails") can't be told from a thing, so it passes too."""
    said, plain = name.split(), {*words(name), *_WORD.findall(name.casefold())}
    if not 2 <= len(said) <= 10 or len(name) > MAX_TOWN or not said[0][0].isupper() or _AFTER_A_NAME.search(name) or any(map(_A_HANDLE.fullmatch, said)):
        return False
    if plain & (_SECTIONS | _PARTS | _MANY) or _tells_of_a_person(name) or a_home(name) or reaches_a_person(name) or _gives_a_street(name, ""):
        return False
    if not any(w[0].islower() and w not in _SMALL for w in said) and not all(w.casefold() in _PLACE for w in said):
        return False
    return all(not w[0].isupper() or w.casefold() in _PLACE or len(w) <= 3 and w.isupper() for w in said[1:])


# How a heading begins that is about a person, in the languages of the label words.
_FOR_A_PERSON = re.compile(
    r"\W*(?:remembering|in (?:loving )?memory|in remembrance|rest in peace|r\.?i\.?p|widow(?:er)?|the late|mrs?|ms|miss|dr|prof|tribute to|farewell|"
    r"condolences|happy birthday|congratulations|meet|obituary|in gedenken|zum gedenken|in erinnerung|nachruf|witwer?|herr|frau|en m[ée]moire|"
    r"[àa] la m[ée]moire|hommage|veuve?|monsieur|madame|en memoria|viud[ao]|se[ñn]ora?|in memoria(?:m)?|in ricordo|vedov[ao]|signora?|"
    r"ter nagedachtenis|weduwe|meneer|mevrouw|pami[ęe]ci|[śs]\.\s?p|[śs]w\. pami[ęe]ci|wdow(?:a|iec)|pani|u spomen|u s(?:e|je)[ćc]anj[aeu]|"
    r"s(?:e|je)[ćc]anj[ea] na|poslj?ednji pozdrav|у спомен|у с(?:е|је)ћањ[аеу]|с(?:е|је)ћањ[ае] на|пос(?:ле|ље)дњи поздрав|udov(?:ica|ac)|"
    r"gospodin|gospo[đd]a|памяти|в память|вдова|вдовец|господин|госпожа|пам['’]яті|на згадку|вдівець)(?![^\W\d_])", re.I)


def _surely_a_title(name: str) -> bool:
    """Whether a name in a list, of a thing that has a title and no name, can't well be a person's: ``Senior welder``, ``Village Hall``. It starts
    with a capital, has a second word in small letters (or place words only) and no capital further on but a place's word or a short code, and
    no comma, dash, colon or initial. So one word is never enough, and a first name before a word in small letters ("Anna sails") passes.
    A job's code (``(m/w/d)``) or a second word ``im`` or ``für`` also tells a thing; a lead-in for a person (``_FOR_A_PERSON``) never does."""
    said, rest = name.split(), re.sub(r"\([^()]*\)", " ", name).split()
    if not said or _FOR_A_PERSON.match(name):
        return False
    if WORK_CODE.search(name):
        return True
    if not said[0][0].isupper() or _AFTER_A_NAME.search(name) or a_home(name):
        return False
    if len(said) > 2 and said[1] in ("im", "für"):
        return True
    if any(any(map(str.isupper, w)) and not (w.casefold() in _PLACE or len(w) <= 3 and w.isupper()) for w in said[1:]):
        return False
    return len(rest) >= 2 and (any(w[0].islower() and w not in _SMALL for w in rest[1:]) or all(w.casefold() in _PLACE for w in rest))


def _tells_of_a_person(label: str) -> bool:
    """Whether a label on a page says that a person is behind it or on it. "Name" alone doesn't, and an address is a thing's too."""
    said = set(words(label))
    return bool(said) and said != {"name"} and not said <= _WHERE and (said_of_people(label) or bool(said & _A_LIFE))


def one_thing(doc: Doc, names: list[str], needs: list[str], budget: list[int], dated: list[str],
              named: Named = NONE, asked: list[str] | None = None) -> tuple[str, dict[str, str]] | None:
    """The one thing a page without structured data and without a list is about: its heading and the facts with labels under it (``beside``).
    None unless the page has one ``h1``, or none and one ``h2``, whose text is surely a thing's (``_surely_a_thing``) and begins with no
    lead-in for a person; no label of a person, no author's line and no long story anywhere on it; no label of the order with two values;
    and all of ``needs`` with at least two fields. Loose lines and plain tables count on both sides, as facts and as what speaks
    against them. ``asked``: as for ``beside``."""
    nodes = list(_walk(doc.root, budget, loose=True))
    level = "h1" if any(not _hides(n) for n in doc.find_all("h1")) else "h2"
    heads = [n for n in nodes if n.tag == level]
    if len(heads) != 1 or level == "h1" and len(doc.find_all("h1")) != 1 or any(n.tag in _STRUCK for n in _walk(heads[0], budget)):
        return None
    name = text_of(heads[0], budget)
    if not _surely_a_thing(name) or _FOR_A_PERSON.match(name):
        return None
    long = 0
    for n in nodes:
        if _WRITTEN_BY & set(_WORD.findall(n.attrs.get("class", "").casefold().replace("h-card", "vcard").replace("_", " "))) - {"card"}:
            return None
        if n.children and n.tag not in _LINES | {"th", "dt", _LOOSE} and not _heads(n):
            continue
        if "author" in n.attrs.get("rel", "").casefold().split():
            return None
        for line in _lines(n, budget):
            if n.tag == "p":
                long += len(line) > _LONG
            if len(line) > MAX_LABEL + MAX_TOWN:
                continue
            if _SOLD_BY.search(line) or _BY_SOMEONE.match(line) or _ASK.search(line) or n.tag == _LOOSE and _of_someone(line):
                return None
            if (n.tag == _LOOSE or not n.children) and n is not heads[0] and _tells_of_a_person(line):
                return None
    pairs = _pairs(nodes, budget, asked or names, named)
    if long >= 2 or any(_tells_of_a_person(label) or words(label) == ("name",) and v.casefold() != name.casefold() for label, v, _ in pairs):
        return None
    said: dict[str, set[str]] = {}
    for label, v, _ in pairs:
        said.setdefault(label, set()).add(v)
    budget[0] -= len(said) * len(names)
    if budget[0] <= 0 or any(len(set().union(*(v for label, v in said.items() if matches(n, label, named)))) > 1 for n in names):
        return None
    facts = _pairs(_about_the_thing(nodes, budget, level), budget, asked or names, named)
    rests = {n for (n, _), (part, _) in named.parts.items() if part == "rest"}   # what a cut leaves may be a bare first name
    rec = {n: v for n, v in _beside([(label, v) for label, v, _ in facts], names, budget, dated, named).items()
           if n not in rests and not for_a_person(n) and not _may_be_a_person(v)}   # "Cast Iron" looks like a name too, and stays empty
    return (name, rec) if budget[0] > 0 and len(rec) >= 2 and all(n in rec for n in needs) else None


def speaks_of(doc: Doc, names: list[str], budget: list[int], named: Named = NONE) -> set[str]:
    """The fields a page has a label for anywhere a reader sees, with a value or not, one that is read or not: a heading, a cell or a line
    that is the label alone, or a "Label: value" line. All of them when the page has a label for who offers a thing (``Seller``), as such a
    page may be a market, or when the budget does not reach for the whole page."""
    said: set[str] = set()
    for n in _walk(doc.root, budget, loose=True):
        if n.tag != "a" and (not n.children or _heads(n)):
            said.add(text_of(n, budget))
        if n.tag == _LOOSE or n.tag in _LINES and not any(c.tag in _BLOCKS for c in n.children):
            said.update(line.partition(":")[0] for line in _lines(n, budget) if ":" in line)
    said = {label for label in said if len(label) <= MAX_LABEL + 2}
    budget[0] -= len(said) * len(names)
    if budget[0] <= 0 or any(_SOLD_BY.search(label) or _SELLERS & set(words(label)) for label in said):
        return set(names)
    return {n for n in names if any(matches(n, label, named) for label in said)}


_HOMELY = r"(?:home|house|flat|apartment|place|cottage|garden|studio|kitchen|living room|residence)"
_HOUSEHOLD = re.compile(
    rf"(?:chez|bei|c/o|u|у|hos|casa di|casa de)\s.+|.*[^\W\d_]['’]s?\s+{_HOMELY}|(?:at\s+)?(?:(?:a|the|my|our)\s+)?private\s+(?:{_HOMELY}|address|residence)"
    r"|(?:the\s+)?(?:family|familie|famille|familia|famiglia|rodzina|porodica|obitelj|породица|семья)\s+[^\W\d_][\w'’-]*"
    r"|(?:the\s+)?[^\W\d_][\w'’-]*\s+(?:family|household|residence)|privat(?:haus|wohnung|adresse)", re.I)
_ROAD = re.compile(r"\s(?:street|road|lane|avenue|boulevard|terrace|crescent|mews|drive|close|way|walk|grove|court|alley|st|rd|ln|ave|blvd)\.?$"
                   r"|\w{2,}(?:straße|strasse|gasse|gatan|vägen|gade|straat)$|\w{2,}str\.$"
                   r"|^(?:rue|calle|ulica|ul\.|avenida|rua|via|viale|улица|ул\.|allée|chemin|camino)\s", re.I)


def a_home(name: str) -> bool:
    """Whether a place, or who is behind a thing, is named after a private person or a household: ``At Ana Novak's home``, ``Family Novak``."""
    name = re.sub(r"^(?:at|home of|house of)\s+", "", _WS.sub(" ", name).strip(), flags=re.I)
    return bool(_HOUSEHOLD.fullmatch(name)) or _may_be_a_person(name)


def may_be_private(town: str) -> bool:
    """Whether what stands for a town may be a person's name, a home or a street. "Los Angeles" may be a name too, and stays empty."""
    return a_home(town) or bool(_ROAD.search(town))


def is_a_town(value: str) -> bool:
    """Whether a value can stand as a town's name: short, without a number, a street or a way to reach a person."""
    return 0 < len(value) <= MAX_TOWN and not (any(c.isdigit() for c in value) or reaches_a_person(value) or _gives_a_street(value, "place"))


def _href(nodes: list[Node], link: Callable[[str], str | None]) -> str | None:
    """The one address the links in these nodes give; None when there is none or several."""
    found = {u for n in nodes if n.tag == "a" and n.attrs.get("href") and (u := link(n.attrs["href"]))}
    return found.pop() if len(found) == 1 else None


def _enough(rec: dict[str, str], names: list[str], dated: list[str]) -> bool:
    """At least half of the fields. The field for a date's words (``Order.words_beside``) does not count: few pages have a label for it."""
    return bool(rec) and 2 * len(rec) >= len([n for n in names if n.removesuffix("_text") == n or n.removesuffix("_text") not in dated])


def _called(labels: list[str], heads: frozenset[tuple[str, ...]]) -> list[int]:
    """The columns that hold the things' names: ``Name``, ``Item`` or ``Title``, and one the order names (``heads``). With a named one, none
    when another column holds a part of a person's name, as beside "First name" a column "Family" is of people."""
    said = [words(label) for label in labels]
    if any(w in heads for w in said) and any(set(w) & _PERSONAL_TOO or "name" in w and set(w) & _NAME_PARTS for w in said):
        return []
    return [i for i, w in enumerate(said) if w and (set(w) <= _NAMES or w in heads)]


_FIGURES = re.compile(r"\d{1,3}(?:[., ]\d{3})+|\d+(?:[.,]\d+)?")


def _of_numbers(field: str, found: list[int], labels: list[str], rows: list[list[Node]], budget: list[int]) -> list[int]:
    """Of the columns whose labels fit a number field, the one of numbers ("Sites" beside "Site"): each of its cells is a number or empty, and
    most cells of the others have no figure in them. All of ``found`` when that leaves a doubt, also when it is not the column with the
    field's name to the letter."""
    cells = {i: [t for row in rows if (t := text_of(row[i], budget))] for i in found}
    of = [i for i in found if cells[i] and all(map(_FIGURES.fullmatch, cells[i]))]
    others = [i for i in found if i not in of]
    if len(of) != 1 or any(2 * sum(any(c.isdigit() for c in t) for t in cells[i]) >= len(cells[i]) for i in others):
        return found
    own = {field.casefold().replace("_", " "), field.casefold().split("_of_")[-1].replace("_", " ")}
    return found if any(labels[i].casefold() in own for i in others) else of


def _table(rows: list[Node], names: list[str], link, budget: list[int], named: Named,
           heads: frozenset[tuple[str, ...]], dated: list[str], titled: bool, numbers: list[str],
           known: bool) -> list[tuple[str, str | None, dict[str, str]]]:
    head = _cells(rows[0]) if rows else []
    budget[0] -= len(head) * len(names)
    if not 2 <= len(head) <= MAX_COLUMNS or any(c.tag != "th" for c in head) or budget[0] <= 0:
        return []
    labels = [text_of(c, budget) for c in head]
    if _of_people(labels):
        return []
    called = _called(labels, heads)
    at: dict[str, int] = {}
    for name in names:
        exact = [i for i, label in enumerate(labels) if _said_in_full(name, label, named)]
        found = exact or [i for i, label in enumerate(labels) if matches(name, label, named)]
        found = found or [i for i, label in enumerate(labels) if _but_for_its_currency(name, label, named)]
        if len(found) > 1 and name in numbers:
            found = _of_numbers(name, found, labels, [cells for row in rows[1:MAX_ROWS + 1] if len(cells := _cells(row)) == len(head)], budget)
        if len(found) == 1:
            at[name] = found[0]
    if len(called) != 1 or not _enough(dict.fromkeys(at, ""), names, dated):
        return []
    doubt = titled and words(labels[called[0]]) == ("name",)
    prices = {i for f, i in at.items() if f in named.prices and without_currency(labels[i])[1]}
    headed = bool(prices) and not any(_speaks_of_amounts([c], budget) for c in _captions(rows[0]))
    if any(set(w) & _HALF_NAMES or "name" in w and set(w) & _NAME_PARTS - {"full"} for i, label in enumerate(labels) if i != called[0] for w in [words(label)]):
        return []   # the other half of a person's name
    out, seen = [], []
    for row in rows[1:]:
        cells = _cells(row)
        if budget[0] <= 0 or len(out) >= MAX_ROWS:
            break
        if headed and cells:
            texts = [text_of(c, budget) for c in cells]
            headed = not _another_head(cells, texts, labels, called[0], prices, budget)
        if len(cells) != len(head) or any(c.attrs.get("colspan") or c.attrs.get("rowspan") for c in cells):
            continue   # which column a cell belongs to is not sure
        cell = cells[called[0]]
        name = "" if any(n.tag in _STRUCK for n in _walk(cell, budget)) else text_of(cell, budget)
        texts = [text_of(c, budget) for c in cells]
        person = titled and (_FOR_A_PERSON.match(name) or doubt and not _surely_a_title(name))
        if name and not person and not any(reaches_a_person(t, label) for t, label in zip(texts, labels, strict=True)):
            rec = {f: v for f, i in at.items()
                   if (v := _own(f, labels[i], texts[i], named, headed and not _noted(cells[i], budget)))
                   and not _gives_a_street(texts[i], _as_a_place(f, named))}
            out.append((name, _href(list(_walk(cell, budget)), link), rec))
            line = next(iter(_lines(cell, budget)), name)
            seen.append((name if rec or like_a_person(name) else "", line))   # a thing without a value is a line between rows
    return [] if _all_people([name for name, _, _ in out], set(labels)) or not _things(seen, labels[called[0]], known) else out


def _noted(cell: Node, budget: list[int]) -> bool:
    return any(n.tag == "sup" for n in _walk(cell, budget))


def _speaks_of_amounts(nodes: list[Node], budget: list[int]) -> bool:
    """Whether the text of these nodes may say what the numbers of a table are in. One too long to be read whole may."""
    said = " ".join(line for n in nodes for line in _lines(n, budget))
    return len(said) > MAX_VALUE or about_amounts(said)


def _captions(table: Node) -> list[Node]:
    """The captions a table stands under: its own, those of tables around it, and the ``figcaption`` of a figure around it."""
    out = []
    for a in table.ancestors():
        out += [c for c in a.children if c.tag == "caption"]
        if a.tag == "figure":
            out += [c for child in a.children for c in (child, *child.children) if c.tag == "figcaption"]
    return out


def _another_head(cells: list[Node], texts: list[str], labels: list[str], name: int, prices: set[int], budget: list[int]) -> bool:
    """Whether a row may say what the numbers below it are in, so that the head of the table no longer does. A row with a price: only by a currency
    in a cell without a number. Any other: by a head cell behind the name, a price column's own head again, or words about amounts anywhere."""
    whole = len(cells) == len(labels) and not any(c.attrs.get("colspan") or c.attrs.get("rowspan") for c in cells)
    if whole and texts[name] and any(holds_a_number(texts[i]) for i in prices):
        return any(len(t) > 1 and not any(c.isdigit() for c in t) and about_amounts(t) for i, t in enumerate(texts) if i != name)
    return (any(c.tag == "th" and t for i, (c, t) in enumerate(zip(cells, texts, strict=True)) if i and i != name)
            or whole and any(texts[i] and words(texts[i]) == words(labels[i]) for i in prices) or _speaks_of_amounts(
                [c for i, c in enumerate(cells) if not whole or i == name or i in prices or not holds_a_number(texts[i])], budget))


def _cards(nodes: list[Node], level: str, names: list[str], link, budget: list[int],
           named: Named, dated: list[str], titled: bool, known: bool) -> list[tuple[str, str | None, dict[str, str]]]:
    """Blocks with one heading of this level each: the heading is the name, the labels in the block give the values."""
    heads = [n for n in nodes if n.tag == level]
    if not 2 <= len(heads) <= MAX_HEADINGS:
        return []
    holds: dict[int, int] = {}
    for h in heads:
        for a in h.ancestors():
            holds[id(a)] = holds.get(id(a), 0) + 1
    out, seen, said = [], [], set()
    for h in heads:
        card = h
        while card.parent is not None and holds[id(card.parent)] == 1:
            card = card.parent
        if card is h or budget[0] <= 0 or len(out) >= MAX_ROWS:
            continue
        every = list(_walk(card, budget, loose=True))
        someone = any(_of_someone(" ".join(_lines(n, budget))) for n in every if n.tag == _LOOSE)   # wherever in the block it stands
        inner = _loose_of_the_thing(every, budget)
        cut = next((i for i, n in enumerate(inner) if n is not h and _heads(n) and not _of_facts(text_of(n, budget), set())), len(inner))
        pairs = [(label, v) for label, v, _ in _pairs(inner[:cut], budget, names, named)]
        name = "" if any(n.tag in _STRUCK for n in _walk(h, budget)) else text_of(h, budget)
        rec = _taken(pairs, names, budget, named)
        if (name and not someone and not _section(name) and not (titled and not _surely_a_title(name)) and _enough(rec, names, dated)
                and not _of_people([label for label, _ in pairs])
                and not any(reaches_a_person(v, label) for label, v in (("", name), *pairs))):
            rec = {f: v for f, v in rec.items() if not _gives_a_street(v, _as_a_place(f, named))}
            around = [a for a in h.ancestors() if a.tag == "a"][:1]
            out.append((name, _href([*around, *_walk(h, budget)], link), rec))
            seen.append((name, next(iter(_lines(h, budget)), name)))
            said.update(label for label, _ in pairs)
    return out if len(out) >= 2 and not _all_people([name for name, _, _ in out], said) and _things(seen, known=known) else []


def rows(doc: Doc, names: list[str], link: Callable[[str], str | None], budget: list[int],
         dated: list[str], named: Named = NONE, heads: frozenset[tuple[str, ...]] = frozenset(),
         titled: bool = False, numbers: Iterable[str] = (), known: bool = False) -> list[tuple[str, str | None, dict[str, str]]]:
    """The things a page lists with labels, each with its name, its link (None when its name has none) and the fields read. First the tables
    with a row of headings, then blocks with a heading each. Only a list that has a name and at least half of the order's fields.
    ``heads`` are the labels the order names for the column of names. ``titled`` is for an order whose things have a title and no name: what may
    be a person's name in a column "Name" or over a block is then left out. ``numbers`` are the fields of a
    number. A list whose names look like people's gives nothing (``_things``), unless they are ``known``: then the rows only fill records the
    page's own data has already."""
    nodes = list(_walk(doc.root, budget))
    out, aside = [], False
    for t in nodes:
        if _heads(t):
            aside = _section(text_of(t, budget))
        elif t.tag == "table" and not aside and not any(c.tag == "caption" and _section(text_of(c, budget)) for c in t.children):
            found = _table(_rows(t, budget), names, link, budget, named, heads, dated, titled, list(numbers), known)
            _dated([rec for _, _, rec in found], dated)
            out += found
    for level in ("h2", "h3", "h4"):
        if not out:
            out = _cards(nodes, level, names, link, budget, named, dated, titled, known)
            _dated([rec for _, _, rec in out], dated)
    return out[:MAX_ROWS] if budget[0] > 0 else []
