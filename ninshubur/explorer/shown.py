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
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import date
from functools import lru_cache
from urllib.parse import urlsplit

from ..parse.htmltree import Doc, Node, in_page_order
from ..redact import redact

VISITS = 200_000       # nodes one page's labels may visit, all walks together; matching a label to a field counts as a visit
MAX_ROWS = 50          # extract.MAX_RECORDS (a test keeps the two equal)
MAX_VALUE = 500        # extract.MAPPED_CAPS["value"] (a test keeps the two equal)
MAX_LABEL = 40
MAX_NAMED = 5          # labels an order may name for one field
MAX_TOWN = 60
MAX_COLUMNS = 100
MAX_NAME = 120         # a longer text in a column that isn't called a name is a description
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
_SELLERS = _PERSONAL & {"seller", "vendor", "owner", "keeper", "breeder", "landlord", "landlady", "agent", "advertiser", "dealer", "verkäufer",
                        "verkäuferin", "verkaeufer", "händler", "besitzer", "eigentümer", "vendeur", "vendeuse", "propriétaire", "vendedor",
                        "vendedora", "propietario", "venditore", "proprietario", "verkoper", "eigenaar", "säljare", "sælger", "selger",
                        "sprzedawca", "sprzedający", "właściciel", "prodavac", "prodavač", "vlasnik", "продавец", "владелец", "продавац", "власник"}
_SOLD_BY = re.compile(r"\b(?:posted|listed|sold|advertised|offered|submitted|uploaded|written|designed|design|created) by\b", re.I)
# An order may name a label for a field itself (``how.structured.labels``). These are refused there too, as no word of the field's name vouches
# for them. The first are asked beside "name": "First name", "Full name".
_NAME_PARTS = frozenset({"first", "given", "last", "middle", "family", "maiden", "full"})
_PERSONAL_TOO = frozenset({"forename", "firstname", "lastname", "fullname", "actor", "attendee", "composer", "contributor", "director", "editor",
                           "translator", "illustrator", "photographer", "trainer", "handler", "adopter", "foster", "fosterer", "carer", "curator",
                           "staff"})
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
# A label for what only a person has: under a heading that could be a name the page is of a person.
_LIFE = frozenset({"born", "occupation", "profession", "nationality", "citizenship", "education", "qualification", "pronoun", "hobby", "hobbie",
                   "experience", "position", "beruf", "geboren", "ausbildung", "profesión", "nacido", "nacida", "métier", "né", "née", "zanimanje",
                   "rođen", "rođena", "профессия", "родился", "родилась"})
# Columns that stand beside the things' names, and columns that tell sizes or options of one thing apart: neither gives a name.
_BESIDE_A_NAME = frozenset({"ref", "reference", "no", "nr", "number", "num", "id", "sku", "code", "lot", "rank", "row", "pos", "photo", "picture", "image",
                            "bild", "foto", "slika", "imagen", "category", "type", "kind", "group", "section", "kategorie", "art", "typ", "tip", "tipo",
                            "categoría", "catégorie", "kategorija", "status", "state", "note", "comment", "remark", "description", "link", "website",
                            "web", "download", "file", "map", "place", "country", "region", "county", "date", "year", "when", "ort", "land", "jahr", "datum",
                            "mesto", "lugar", "fecha", "lieu", "pays", "ville", "годиште", "год", "место", "maker", "brand", "manufacturer", "hersteller"})
_TELLS_APART = frozenset({"size", "colour", "weight", "length", "width", "height", "material", "finish", "option", "variant", "version", "package", "plan",
                          "ticket", "admission", "season", "period", "month", "day", "week", "quantity", "unit", "service", "level", "grade", "condition",
                          "größe", "farbe", "gewicht", "leistung", "tarif", "saison", "talla", "color", "temporada", "servicio", "taille", "couleur",
                          "veličina", "boja", "usluga", "sezona", "размер", "цвет", "услуга", "label", "field", "detail", "feature"})
_PEOPLE = frozenset({"player", "student", "pupil", "musician", "singer", "captain", "winner", "volunteer", "candidate", "coach", "who", "tenant", "resident",
                     "patient", "client", "customer", "colleague", "doctor", "nurse", "driver", "pilot", "champion", "runner", "rider", "athlete", "judge",
                     "chair", "chairman", "secretary", "treasurer", "president", "spieler", "spielerin", "mitglied", "lehrer", "lehrerin", "schüler",
                     "trainerin", "wer", "jugador", "alumno", "profesor", "profesora", "miembro", "joueur", "élève", "professeur", "membre", "igrač",
                     "učenik", "nastavnik", "član", "ko", "игрок", "ученик", "учитель", "член", "кто"})
# A page's heading made of these words, or of the ones above, names a part of a site and no thing.
_PARTS = frozenset({"visit", "visiting", "find", "faq", "help", "support", "home", "welcome", "term", "condition", "price", "pricing", "fee", "menu", "new",
                    "blog", "press", "job", "career", "sale", "how", "it", "work", "imprint", "impressum", "kontakt", "contacto", "contatti", "über", "uns",
                    "preise", "tarif", "precio", "prezzi", "nou", "propo", "equipo", "équipe", "agb", "datenschutz", "aktuell", "aktuelle", "news",
                    "get", "touch", "booking", "book", "where", "place", "map", "direction", "login", "account", "search", "result", "error"})
_MANY = frozenset({"our", "all", "list", "catalogue", "catalog", "index", "overview", "unsere", "unser", "alle", "übersicht", "nos", "tou", "toute", "liste",
                   "nuestro", "nuestra", "todo", "toda", "lista", "nostri", "nostre", "naši", "naše", "svi", "sve", "наши", "все", "список"})
_SIDE = frozenset({"related", "recommended", "recommendations", "similar", "upsell", "upsells", "cookie", "cookies", "consent", "review", "reviews",
                   "newsletter", "delivery", "shipping"})   # a block whose class has one of these words is no part of what the page is about
_LEADS = re.compile(r"[^:]{0,40}\b(?:(?:also|might|may) (?:like|love|buy|bought|view|viewed|be interested)|recently viewed|bought together)\b", re.I)
_NOT_ITS_PAGE = re.compile(r"contact|enquir|inquir|report|share|log-?in|cart|basket|checkout|"
                           r"book(?:ing)?\b(?!/)|apply|review|seller|vendor|profile|/users?/|author|"
                           r"agent|member|maps?\b|kontakt|anfrage|warenkorb|bewert|contacto|avis|panier|melden|kaufen", re.I)
# Where one "Label: value" ends and the next begins in a line: a mark, then a word or a few and a colon.
_BEFORE_A_LABEL = re.compile(r"\s*(?:[;,|•·/]|\.)\s+(?=[^\W\d_][^.:;,|•·/]{0,38}:\s)")
_GOES_ON = re.compile(r"(?:is|are|was|and|or|for|with|your|our|to|the|of|in|on|by|at|you|we|it|ist|und|oder|für|mit|y|de|es|et|est|je|i|u)\b"
                      r"|[,.;!?)]", re.I)
_STAYS = re.compile(r"#|(?:mailto|tel|sms|javascript|data):|[^?#]*\.(?:jpe?g|png|gif|webp|avif|svg)(?:[?#]|$)", re.I)


Named = Mapping[str, frozenset[tuple[str, ...]]]   # the labels an order names for its fields, each as its ``words``
NONE: Named = {}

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
def words(label: str) -> tuple[str, ...]:
    """The words that say what a label means, in order: small letters, one form for words that mean the same, no filler words."""
    text = " ".join(_WORD.findall(label.casefold()))
    for phrase, word in _PHRASES:
        text = re.sub(rf"\b{phrase}\b", word, text)
    out = []
    for w in text.split():
        if w not in _STOP:
            w = _SAME.get(w, w)
            out.append(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
    return tuple(out)


# These lists are compared with ``words``, so each is kept as it writes them.
_PARTS, _MANY, _LIFE, _BESIDE_A_NAME, _TELLS_APART, _PEOPLE = (
    frozenset(said for w in told for said in words(w)) for told in (_PARTS, _MANY, _LIFE, _BESIDE_A_NAME, _TELLS_APART, _PEOPLE))


def _reaches(labels: tuple[str, ...]) -> bool:
    return any(_REACH.fullmatch(w) for w in labels)


def about_a_person(label: str) -> bool:
    """Whether a label, or a field's name, is for a person, an address or a way to reach someone."""
    said = words(label)
    return bool(_SOLD_BY.search(label) or _PERSONAL & set(said) or _reaches(said))


def refused(label: str) -> bool:
    """Whether an order may not name this label for a field (``about_a_person`` and a few words more)."""
    said = set(words(label))
    return about_a_person(label) or bool(said & _PERSONAL_TOO or "name" in said and said & _NAME_PARTS)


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
    if not f or not said or about_a_person(label) or about_a_person(field.replace("_", " ")):
        return False
    if said in named.get(field, ()):
        return True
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


def _as_a_place(field: str, named: Named) -> str:
    """A field's name with the labels named for it, so a value read under "Location" has the checks for a place in a field of any name."""
    return " ".join((field, *(w for label in sorted(named.get(field, ())) for w in label)))


def _hides(n: Node) -> bool:
    a = n.attrs
    return "hidden" in a or a.get("aria-hidden", "").strip().lower() == "true" or bool(_HIDING_STYLE.search(a.get("style", "")))


def _walk(root: Node, budget: list[int]) -> Iterator[Node]:
    """The nodes a reader sees below ``root``, in page order, without menus, side boxes and footers."""
    stack = list(reversed(root.children))
    while stack and budget[0] > 0:
        n = stack.pop()
        budget[0] -= 1
        if n.tag in _ASIDE or _hides(n) or _SIDE & set(_WORD.findall(n.attrs.get("class", "").casefold())):
            continue
        yield n
        stack.extend(reversed(n.children))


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


def text_of(node: Node, budget: list[int]) -> str:
    """The node's visible text as one value; "" when it is a filler or too long for a value (a cut value would be a wrong one)."""
    text = " ".join(_lines(node, budget))
    return "" if len(text) > MAX_VALUE or _FILLER.fullmatch(text) else text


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


_GOES_ON_AFTER = re.compile(r"[,:;&/(–—-]$|\b(?:and|of|the|or|for|with|in|und|der|die|das|von|mit|y|de|del|la|el|i|et|du)$", re.I)
_COLON = re.compile(r"(?<!\d):|(?<=\d\d\d):|:(?!\d\d(?!\d))")   # none of a clock time
_ALONE = frozenset({"p", "div", "li", "span", "b", "strong", "em", "small", "i"})
_NUMBER_AND_WORD = re.compile(r"\(?(\d{1,3}(?:[.,]\d{1,3}){0,2}|\d{1,7})\s?([^\W\d_]{1,30})\)?")
_UNITS = frozenset({"mm", "cm", "m", "km", "ft", "in", "g", "kg", "t", "lb", "ml", "l", "ha", "min", "h", "kw", "kwh", "w", "v", "kmh", "mph"})
_AFTER_A_NAME = re.compile(r"^\s*[–—,;|·•-]+\s*")
_COUNTS = re.compile(r"(\d{1,3})\s?[.)]\s+(?=[^\W\d_])")


def _pairs(nodes: list[Node], budget: list[int], names: Iterable[str] = (), named: Named = NONE) -> list[tuple[str, str, Node]]:
    """Each label with its value, and the node it stands in: ``dt`` and ``dd``, a row of one ``th`` and one ``td`` (or of
    several such pairs), a "Label: value" line, several of these in one line, and with ``names`` the shapes ``_shaped`` knows."""
    out = []
    for n in nodes:
        if budget[0] <= 0:
            break
        if n.tag in ("dl", "div"):
            for dt, dd, more in zip(n.children, n.children[1:], [*n.children[2:], None], strict=False):
                if dt.tag == "dt" and dd.tag == "dd" and (more is None or more.tag != "dd") and not _hides(dt) and not _hides(dd):
                    out.append((text_of(dt, budget), text_of(dd, budget), dt))
        if n.tag == "tr":
            cells = _cells(n)
            if cells and [c.tag for c in cells] == ["th", "td"] * (len(cells) // 2):
                out += [(text_of(th, budget), text_of(td, budget), n) for th, td in zip(cells[::2], cells[1::2], strict=True)]
        elif n.tag in _LINES and not any(c.tag in _BLOCKS for c in n.children):
            if n.tag == "span" and n.parent is not None and n.parent.tag in _LINES:
                continue   # read with the line it is a part of
            for line in _lines(n, budget):
                for part in _one_by_one(line):
                    label, colon, value = _at_the_colon(part)
                    value = value.strip()
                    if colon and 0 < len(label) <= MAX_LABEL and value and len(value) <= MAX_VALUE and not value.startswith("//"):
                        out.append((label, "" if _FILLER.fullmatch(value) else value, n))
    out += _shaped(nodes, {id(n) for _, _, n in out}, list(names), budget, named)
    out += _numbers(nodes, [label for label, _, _ in out], list(names), budget, named)
    return [(label.rstrip(" :?"), value, n) for label, value, n in out if 0 < len(label) <= MAX_LABEL + 2]


def _numbers(nodes: list[Node], labels: list[str], names: list[str], budget: list[int], named: Named) -> list[tuple[str, str, Node]]:
    """A number that stands alone in its element with the word a field is called by (``36 seats``) or with the unit in its name (``940 m`` for
    ``height_m``): once in all, not in a table or in running text, not after a text that may say what it is, and not where a label gives the
    field. The word must be written as in the field's name, so ``3 boats`` is no ``boat``."""
    parts = {f: f.casefold().split("_") for f in names}
    units = [p[-1] for p in parts.values() if len(p) > 1 and p[-1] in _UNITS]
    found: dict[str, list[tuple[str, str, Node]]] = {}
    read: set[int] = set()
    for n in nodes if names else []:
        if n.parent is not None and id(n.parent) in read:
            read.add(id(n))
            continue
        if budget[0] <= 0 or n.tag not in _ALONE or len(n.children) > 2:
            continue
        text = text_of(n, budget)
        if len(text) > MAX_LABEL or not (m := _NUMBER_AND_WORD.fullmatch(text)):
            continue
        read.add(id(n))
        number, word = m[1], m[2].casefold()
        budget[0] -= len(names)
        for f, own in parts.items():
            unit = len(own) > 1 and own[-1] == word and units.count(word) == 1
            if not unit and (word not in own or word in _UNITS or number == "1" or not matches(f, word, named)):
                continue
            before = _before(n, budget)
            if before is None or set(words(before)) & set(words(word)) or unit and before and not any(c.isdigit() for c in before):
                found.setdefault(f, []).append(("", "", n))   # not surely the field's, and then another one isn't either
            else:
                found.setdefault(f, []).append((f.replace("_", " "), f"{number} {m[2]}" if unit else number, n))
    out = [one for told in found.values() if len(told) == 1 for one in told if one[0]]
    budget[0] -= len(out) * len(labels)
    return [one for one in out if budget[0] > 0 and not any(matches(one[0].replace(" ", "_"), label.rstrip(" :?"), named) for label in labels)]


def _before(n: Node, budget: list[int]) -> str | None:
    """The text just before an element in its block, "" after a heading or at the start; None when it stands in running text or in a table."""
    while n.parent is not None:
        if n.parent.tag in ("td", "th", "table", "tr", "dl", "dd"):
            return None
        kids = in_page_order(n.parent)
        if len(kids) > MAX_HEADINGS or any(isinstance(k, str) and any(c.isalnum() for c in k) for k in kids):
            return None
        budget[0] -= len(kids)
        at = next(i for i, k in enumerate(kids) if k is n)
        for k in reversed(kids[:at]):
            if not isinstance(k, str) and (text := text_of(k, budget)):
                return "" if k.tag in _HEADINGS else text
        if len(kids) > 1 or n.parent.tag not in _LINES:
            return ""
        n = n.parent
    return ""


def _one_by_one(line: str) -> list[str]:
    """The "Label: value" parts of a line: it is cut only before a label, at a full stop, a comma or another mark. [] when two labels stand
    in one part, as where the first value ends is not said then."""
    if ":" not in line or len(line) > 4 * MAX_VALUE:
        return []
    parts = _BEFORE_A_LABEL.split(line)
    if len(parts) > 1:
        parts = [part.rstrip(" .") for part in parts]
    return [] if any(re.search(r"\w:(\s|$)", _at_the_colon(part)[2]) for part in parts) else parts


def _at_the_colon(line: str) -> tuple[str, str, str]:
    """A line before and after its first colon that is not a clock time's (``10:30``)."""
    at = next((m.start() for m in _COLON.finditer(line)), len(line))
    return line[:at], line[at:at + 1], line[at + 1:]


def _shaped(nodes: list[Node], read: set[int], names: list[str], budget: list[int], named: Named) -> list[tuple[str, str, Node]]:
    """Labels and values told apart by nothing but their place, where one block holds two or more pairs of one shape: rows of two elements
    (``<div><span>Metal</span><span>bronze</span></div>``), elements in turn, a bold start of a line, a dash, table rows of two plain cells. The
    first is the label, unless only the second ones are fields. Such a block is read when a label fits a field; one of lines or of plain cells
    when two do."""
    if not names:
        return []
    here = {id(n) for n in nodes}
    out: list[tuple[str, str, Node]] = []

    def fits(labels: Iterable[str]) -> int:
        told = {label.rstrip(" :?") for label in labels if len(label) <= MAX_LABEL + 2}
        budget[0] -= len(told) * len(names)
        return sum(any(matches(n, label, named) for n in names) for label in told)

    for n in {id(c.parent): c.parent for c in nodes if c.parent is not None}.values():
        kids = [c for c in n.children if id(c) in here]
        if budget[0] <= 0 or len(n.children) > MAX_HEADINGS:
            continue
        groups: dict[tuple, list[tuple[Node, Node, Node]]] = {}
        for c in kids:
            two = [x for x in c.children if x.tag not in ("br", "img") and not _hides(x)]
            if (len(two) == 2 and id(c) not in read and c.tag in (*_LINES, "tr", "section") and not any(t.strip() for t in c.texts)
                    and not any(x.tag in ("dt", "dd", "th", "a", *_HEADINGS) or any(k.tag in _BLOCKS for k in x.children) for x in two)):
                groups.setdefault((c.tag, two[0].key, two[1].key), []).append((two[0], two[1], c))
        if (len(kids) >= 4 and len(kids) % 2 == 0 and len(kids) == len(n.children) and id(n) not in read and not any(t.strip() for t in n.texts)
                and kids[0].key != kids[1].key and all(c.key == kids[i % 2].key for i, c in enumerate(kids))
                and not any(c.tag in ("dt", "dd", "br", "td", "th", *_HEADINGS) or any(k.tag in _BLOCKS for k in c.children)
                            for c in kids)):
            groups[("in turn",)] = [(a, b, n) for a, b in zip(kids[::2], kids[1::2], strict=True)]
        for shape, found in groups.items():
            if len(found) < 2 or shape[0] == "tr" and any(len(_cells(c)) != 2 for c in kids if c.tag == "tr"):
                continue
            first, second = ([text_of(x[k], budget) for x in found] for k in (0, 1))
            one, other = fits(first), fits(second)
            if one and other or one + other < (min(2, len(names)) if shape[0] == "tr" else 1) or other and shape[0] == "tr":
                continue   # a row of headings, or nothing the order asks for
            labels, values = (first, second) if one else (second, first)
            out += [(label, value, c) for label, value, (_, _, c) in zip(labels, values, found, strict=True) if label]
        lines = [x for c in kids if id(c) not in read and c.tag in _LINES and not any(k.tag in _BLOCKS for k in c.children)
                 for x in _started(c, budget)]
        if len(lines) >= 2 and fits(label for label, _, _ in lines) >= min(2, len(names)):
            out += lines
        marked = [x for c in kids if c.tag in _LINES and not any(k.tag in _BLOCKS for k in c.children) for x in _marked(c, budget)]
        marked = [x for x in marked if fits([x[0]])]
        out += [x for x in marked if len(marked) >= 2 or any(c.isdigit() for c in x[1])]
    return out


def _marked(c: Node, budget: list[int]) -> list[tuple[str, str, Node]]:
    """The lines of a block that are a text and then one marked-up value, with nothing after it (``Entry <strong>12 €</strong>``)."""
    out, line = [], []
    for x in [*in_page_order(c), None]:
        if x is not None and (isinstance(x, str) or x.tag != "br"):
            line.append(x)
            continue
        if line and isinstance(line[-1], str) and not line[-1].strip(" .\n"):
            line.pop()
        if len(line) == 2 and isinstance(line[0], str) and not isinstance(line[1], str) and line[1].tag in ("b", "strong", "em"):
            label, value = _WS.sub(" ", line[0]).strip(), text_of(line[1], budget)
            if label and ":" not in label and value and len(value) <= MAX_NAME and not _FILLER.fullmatch(value):
                out.append((label, value, c))
        line = []
    return out


def _started(c: Node, budget: list[int]) -> list[tuple[str, str, Node]]:
    """The lines of a block that start with a bold label without a colon, or with a label and a dash."""
    out, line = [], []
    for x in [*in_page_order(c), None]:
        if x is not None and (isinstance(x, str) or x.tag != "br"):
            line.append(x)
            continue
        if len(line) >= 2 and not isinstance(line[0], str) and line[0].tag in ("b", "strong"):
            label = text_of(line[0], budget)
            value = _WS.sub(" ", " ".join(x if isinstance(x, str) else text_of(x, budget) for x in line[1:])).strip()
        else:
            label, _, value = _WS.sub(" ", " ".join(x if isinstance(x, str) else text_of(x, budget) for x in line)).strip().partition(" – ")
        value = value.strip().removeprefix("– ").removeprefix("- ")
        if label and value and not _COLON.search(f"{label} {value}") and len(value) <= MAX_NAME and not _GOES_ON.match(value) and not _FILLER.fullmatch(value):
            out.append((label, value, c))
        line = []
    return out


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
        fits = [label for label in said if matches(name, label, named)]
        full = [label for label in fits if _said_in_full(name, label, named)]
        found = set().union(*(said[label] for label in full or fits))
        if len(found) == 1:
            [out[name]] = found
    return out


def _of_people(labels: list[str]) -> bool:
    return any(_reaches(tuple(_WORD.findall(label.casefold()))) for label in labels)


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


def _stands_in(doc: Doc, nodes: list[Node], budget: list[int]) -> Node | None:
    """The ``h2`` that names what a page without an ``h1`` is about: the only one that names no part of the page, when the title has it too."""
    if any(n.tag == "h1" for n in nodes):
        return None
    heads = [n for n in nodes if n.tag == "h2"][:MAX_HEADINGS]
    heads = [n for n in heads if not _section(text := text_of(n, budget)) and not _of_facts(text, set())]
    said = f" {' '.join(words(' '.join(n.own_text() for n in doc.find_all('title')[:1])[:MAX_VALUE]))} "
    name = " ".join(words(text_of(heads[0], budget))) if len(heads) == 1 else ""
    return heads[0] if name and f" {name} " in said else None


def _about_the_thing(nodes: list[Node], budget: list[int], main: Node | None = None) -> list[Node]:
    """The nodes that surely speak of the thing a page is about: those after its ``h1`` (or ``main``), up to the first heading that is not one for facts,
    the first line that names another part of the page or the first link to another page, and none in a block with such a link."""
    start = next((i for i, n in enumerate(nodes) if (n is main if main else n.tag == "h1")), None)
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
    return out


def _clear(rec: dict[str, str], named: Named) -> dict[str, str]:
    """The values without those that tell how to reach a person, or a street."""
    return {n: v for n, v in rec.items() if not reaches_a_person(v, _as_a_place(n, named)) and not _gives_a_street(v, _as_a_place(n, named))}


def beside(doc: Doc, names: list[str], budget: list[int], dated: list[str], named: Named = NONE) -> dict[str, str]:
    """The fields a page about one thing shows with their labels. A label counts only where it surely speaks of that thing
    (``_about_the_thing``); one that is there more than twice is a list's. A value that tells how to reach a person, or a street, is
    left out."""
    pairs = _pairs(_about_the_thing(list(_walk(doc.root, budget)), budget), budget, names, named)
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


def _may_be_a_name(text: str) -> bool:
    """Whether a heading could be a person's name: one to four words of letters, each with a capital, or none of them."""
    said = re.split(r"[,(|–—-]", text)[0].replace(".", " ").split()
    return 1 <= len(said) <= 4 and all(re.fullmatch(r"[^\W\d_][^\W\d_'’]*", w) for w in said) and len({w[0].isupper() for w in said}) == 1


def thing(doc: Doc, names: list[str], budget: list[int], dated: list[str], named: Named = NONE) -> tuple[str, dict[str, str]] | None:
    """The one thing a page without structured data is about: its heading and the facts beside labels under it (``beside``). None for a
    heading that names a part of a site (``Contact``, ``Our boats``) or gives a way to reach someone, with too few facts, when a label has two
    values (then more than one thing may stand there), and when the heading could be a person's name and the page tells how to reach someone or
    what they do."""
    nodes = list(_walk(doc.root, budget))
    main = _stands_in(doc, nodes, budget)
    heads = [main] if main else [n for n in nodes if n.tag == "h1"]
    if len(heads) != 1 or any(n.tag in _STRUCK for n in _walk(heads[0], budget)):
        return None
    name = text_of(heads[0], budget)
    said = words(name)
    if not said or set(said) <= _SECTIONS | _PARTS or {said[0], said[-1]} & _MANY or reaches_a_person(name) or _gives_a_street(name, ""):
        return None
    pairs = [(label, v) for label, v, _ in _pairs(_about_the_thing(nodes, budget, main), budget, names, named)]
    if _may_be_a_name(name) and (_of_people([label for label, _ in pairs]) or any(
            reaches_a_person(v, label) or _LIFE & set(words(label)) for label, v in pairs)):
        return None
    values: dict[tuple[str, ...], set[str]] = {}
    for label, v in pairs:
        if v:
            values.setdefault(words(label), set()).add(v)
    budget[0] -= len(values) * len(names)
    if budget[0] <= 0 or any(len(vs) > 1 and any(matches(n, " ".join(label), named) for n in names) for label, vs in values.items()):
        return None
    rec = _beside(pairs, names, budget, dated, named)
    asked = len(_counted(names, dated))
    return (name, rec) if len(rec) >= min(2, asked) and 3 * len(rec) >= asked and rec else None


def speaks_of(doc: Doc, names: list[str], budget: list[int], named: Named = NONE) -> set[str]:
    """The fields a page has a label for anywhere a reader sees, with a value or not, one that is read or not: a heading, a cell or a line
    that is the label alone, or a "Label: value" line. All of them when the page has a label for who offers a thing (``Seller``), as such a
    page may be a market, or when the budget does not reach for the whole page."""
    said: set[str] = set()
    for n in _walk(doc.root, budget):
        if n.tag != "a" and (not n.children or _heads(n)):
            said.add(text_of(n, budget))
        if n.tag in _LINES and not any(c.tag in _BLOCKS for c in n.children):
            said.update(line.partition(":")[0] for line in _lines(n, budget) if ":" in line)
    said = {label for label in said if len(label) <= MAX_LABEL + 2}
    budget[0] -= len(said) * len(names)
    if budget[0] <= 0 or any(_SOLD_BY.search(label) or _SELLERS & set(words(label)) for label in said):
        return set(names)
    return {n for n in names if any(matches(n, label, named) for label in said)}


def is_a_town(value: str) -> bool:
    """Whether a value can stand as a town's name: short, without a number, a street or a way to reach a person."""
    return 0 < len(value) <= MAX_TOWN and not (any(c.isdigit() for c in value) or reaches_a_person(value) or _gives_a_street(value, "place"))


def _href(nodes: list[Node], link: Callable[[str], str | None]) -> str | None:
    """The one address the links in these nodes give; None when there is none or several."""
    found = {u for n in nodes if n.tag == "a" and n.attrs.get("href") and (u := link(n.attrs["href"]))}
    return found.pop() if len(found) == 1 else None


def _counted(names: list[str], dated: list[str]) -> list[str]:
    """The fields that count for what a page should show. The field for a date's words (``Order.words_beside``) does not: few pages have a label
    for it."""
    return [n for n in names if n.removesuffix("_text") == n or n.removesuffix("_text") not in dated]


def _own_links(of: list[list[Node]], link: Callable[[str], str | None], budget: list[int]) -> list[str | None]:
    """For each row or block, given as its nodes, the one address on this site its links give; all None when two of them share one, as such an
    address is not a thing's own. A link to write, to order or to who offers it doesn't count."""
    root = urlsplit(link("/") or "").netloc
    here = link("")
    out: list[str | None] = []
    for nodes in of:
        links = [n for n in nodes if n.tag == "a" and not _NOT_ITS_PAGE.search(f"{text_of(n, budget)} {n.attrs.get('href', '')}")]
        to = _href(links, link)
        out.append(to if to and to != here and urlsplit(to).netloc == root else None)
    found = [u for u in out if u]
    return out if len(set(found)) == len(found) >= 2 else [None] * len(of)


def _first_line(node: Node, budget: list[int]) -> str:
    """The name in a cell or a heading: its first line, when that line is marked up by itself and another kind of line follows; else all of it."""
    whole, parts = text_of(node, budget), in_page_order(node)
    for _ in range(20):
        parts = [p for p in parts if isinstance(p, str) or p.tag == "br" or text_of(p, budget)]
        if len(parts) != 1 or isinstance(parts[0], str):
            break
        parts = in_page_order(parts[0])
    if len(parts) < 2 or isinstance(parts[0], str) or parts[0].tag not in _BLOCKS | {"a", "b", "strong"}:
        return whole
    first, then = parts[0], parts[1]
    ends = first.tag in _BLOCKS or not isinstance(then, str) and (then.tag == "br" or then.tag in _BLOCKS)
    name = text_of(first, budget)
    if not ends or _GOES_ON_AFTER.search(name) or any(not isinstance(p, str) and p.key == first.key for p in parts[1:]):
        return whole
    return name


def _names_of(wholes: list[str], firsts: list[str]) -> list[str]:
    """The names of a list's things: the first lines when these tell as many things apart as the whole texts do, and without the numbers a
    list counts its things with (``1. Bora``, ``2. Jugo``)."""
    out = firsts if len(set(firsts)) == len(set(wholes)) else wholes
    counted = [m for n in out if (m := _COUNTS.match(n))]
    at = [int(m[1]) for m in counted]
    if len(at) == len(out) >= 2 and max(at) - min(at) < 2 * len(at) and at in (sorted(set(at)), sorted(set(at), reverse=True)):
        return [n[m.end():] for n, m in zip(out, counted, strict=True)]
    return out


def _enough(rec: dict[str, str], names: list[str], dated: list[str]) -> bool:
    """At least half of the fields."""
    return bool(rec) and 2 * len(rec) >= len(_counted(names, dated))


def _called(labels: list[str], heads: frozenset[tuple[str, ...]]) -> list[int]:
    """The columns that hold the things' names: ``Name``, ``Item`` or ``Title``, and one the order names (``heads``). With a named one, none
    when another column holds a part of a person's name, as beside "First name" a column "Family" is of people."""
    said = [words(label) for label in labels]
    if any(w in heads for w in said) and any(set(w) & _PERSONAL_TOO or "name" in w and set(w) & _NAME_PARTS for w in said):
        return []
    return [i for i, w in enumerate(said) if w and (set(w) <= _NAMES or w in heads)]


def _named_by(labels: list[str], claimed: set[int], rows: list[list[Node]], link, budget: list[int]) -> int | None:
    """The column that holds the things' names when none is called so: often it is called after the kind of thing (``Bell``). It is the first
    column before those the order's fields claim whose cells are all different and mostly letters; one with a number, a picture or a kind is
    passed over. None when that column is for a person or tells the things of one table apart in another way (``Size``), or when another free
    column has the links to the things' pages and this one has none, as it isn't sure then which of the two is the name."""
    said = [set(words(label)) for label in labels]
    if len(rows) < 2 or any(w & (_PEOPLE | _LIFE | _PERSONAL_TOO) or "name" in w and w & _NAME_PARTS for w in said):
        return None
    good = []
    for i in range(len(labels)):
        if i in claimed or said[i] & _BESIDE_A_NAME:
            continue
        texts = [text_of(row[i], budget) for row in rows if i < len(row)]
        texts = [t for t in texts if t]
        letters = all(len(t) <= MAX_NAME and 2 * sum(c.isalpha() for c in t) > sum(not c.isspace() for c in t) for t in texts)
        if len(texts) < 2 or not letters or len({t.casefold() for t in texts}) != len(texts) or any(_DAY_MONTH.fullmatch(t.casefold()) for t in texts):
            continue
        to = [_href(list(_walk(row[i], budget)), link) for row in rows if i < len(row)]
        good.append((i, len(to) - to.count(None) > len(to) // 2 and len(set(to) - {None}) == len(to) - to.count(None)))
        if budget[0] <= 0:
            return None
    if not good:
        return None
    linked = [i for i, links in good if links]
    i, links = good[0]
    if said[i] & _TELLS_APART or about_a_person(labels[i]) or any(about_a_person(labels[k]) for k in linked):
        return None
    if links or not linked:
        return i if links and len(linked) == 1 or said[i] and i < min(claimed, default=0) else None
    return None


def _heads_a_table(head: list[Node], labels: list[str], rows: list[list[Node]], names: list[str], budget: list[int], named: Named,
                   heads: frozenset[tuple[str, ...]]) -> bool:
    """Whether a first row is a row of headings: all of it is marked up so (an empty corner may be a plain cell), or its plain cells are short
    words, at least two of them the name's or a field's, and no cell below says a field's name in the same column."""
    if all(c.tag == "th" or not label for c, label in zip(head, labels, strict=True)) and any(c.tag == "th" for c in head):
        return True
    if labels.count("") > 1 or any(len(label) > MAX_LABEL or any(c.isdigit() for c in label) for label in labels):
        return False
    fits = [i for i, label in enumerate(labels) if i in _called(labels, heads) or any(matches(n, label, named) for n in names)]
    budget[0] -= sum(map(len, rows)) * len(names)
    return len(fits) >= 2 and budget[0] > 0 and not any(
        i < len(row) and (text := text_of(row[i], budget)) and len(text) <= MAX_LABEL
        and (text.casefold() == labels[i].casefold() or any(matches(n, text, named) for n in names)) for row in rows for i in fits)


def _table(rows: list[Node], names: list[str], link, budget: list[int], named: Named,
           heads: frozenset[tuple[str, ...]], dated: list[str], sure: bool = False) -> list[tuple[str, str | None, dict[str, str]]]:
    while rows and len(_cells(rows[0])) == 1:   # the table's own title over its headings
        rows = rows[1:]
    head = _cells(rows[0]) if rows else []
    budget[0] -= len(head) * len(names)
    if not 2 <= len(head) <= MAX_COLUMNS or budget[0] <= 0 or any(c.attrs.get("colspan") for c in head):
        return []
    labels = [text_of(c, budget) for c in head]
    body = [cells for row in rows[1:MAX_ROWS * 4] if len(cells := _cells(row)) == len(head)]
    if _of_people(labels) or not _heads_a_table(head, labels, body, names, budget, named, heads):
        return []
    called = _called(labels, heads)
    at: dict[str, int] = {}
    claimed: set[int] = set()
    for name in names:
        exact = [i for i, label in enumerate(labels) if _said_in_full(name, label, named)]
        some = [i for i, label in enumerate(labels) if matches(name, label, named)]
        claimed.update(some)
        if len(found := exact or some) == 1:
            at[name] = found[0]
    if not _enough(dict.fromkeys(at, ""), names, dated):
        return []
    if not called and not sure and (i := _named_by(labels, claimed, body, link, budget)) is not None:
        called = [i]
    if len(called) != 1:
        return []
    out: list[tuple[str, str | None, dict[str, str]]] = []
    firsts: list[str] = []
    others: list[list[Node]] = []
    for row in rows[1:]:
        cells = _cells(row)
        if budget[0] <= 0 or len(out) >= MAX_ROWS:
            break
        if len(cells) != len(head) or any(c.attrs.get("colspan") or c.attrs.get("rowspan") for c in cells):
            continue   # which column a cell belongs to is not sure
        if [text_of(c, budget) for c in cells] == labels:
            continue   # the headings once more
        cell = cells[called[0]]
        name = "" if any(n.tag in _STRUCK for n in _walk(cell, budget)) else text_of(cell, budget)
        texts = [text_of(c, budget) for c in cells]
        if name and not any(reaches_a_person(t, label) for t, label in zip(texts, labels, strict=True)):
            rec = {f: texts[i] for f, i in at.items() if texts[i] and not _gives_a_street(texts[i], _as_a_place(f, named))}
            out.append((name, _href(list(_walk(cell, budget)), link), rec))
            firsts.append(_first_line(cell, budget))
            others.append([n for i, c in enumerate(cells) if i != called[0] and not about_a_person(labels[i]) and not set(words(labels[i])) & _BESIDE_A_NAME
                           for n in _walk(c, budget)])
    return _linked(out, firsts, others, link, budget)


def _linked(out: list[tuple[str, str | None, dict[str, str]]], firsts: list[str], others: list[list[Node]], link,
            budget: list[int]) -> list[tuple[str, str | None, dict[str, str]]]:
    """The things by their names alone (``_names_of``), with the links beside these when no name has one."""
    out = [(name, url, rec) for name, (_, url, rec) in zip(_names_of([n for n, _, _ in out], firsts), out, strict=True)]
    if any(url for _, url, _ in out):
        return out
    return [(name, url, rec) for (name, _, rec), url in zip(out, _own_links(others, link, budget), strict=True)]


def _cards(nodes: list[Node], level: str, names: list[str], link, budget: list[int],
           named: Named, dated: list[str], sure: bool = False) -> list[tuple[str, str | None, dict[str, str]]]:
    """Blocks with one heading of this level each: the heading is the name, the labels in the block give the values."""
    heads = [n for n in nodes if n.tag == level]
    if not 2 <= len(heads) <= MAX_HEADINGS:
        return []
    holds: dict[int, int] = {}
    for h in heads:
        for a in h.ancestors():
            holds[id(a)] = holds.get(id(a), 0) + 1
    blocks: list[tuple[Node, list[Node]]] = []
    for h in heads:
        card = h
        while card.parent is not None and holds[id(card.parent)] == 1:
            card = card.parent
        if card is h or budget[0] <= 0:
            continue
        inner = list(_walk(card, budget))
        cut = next((i for i, n in enumerate(inner) if n is not h and _heads(n) and not _of_facts(text_of(n, budget), set())), len(inner))
        blocks.append((h, inner[:cut]))
    return _blocks(blocks or ([] if sure else _under(heads, budget)), names, link, budget, named, dated)


def _blocks(blocks: list[tuple[Node, list[Node]]], names: list[str], link, budget: list[int],
            named: Named, dated: list[str]) -> list[tuple[str, str | None, dict[str, str]]]:
    """A thing for each node with a name and the nodes that speak of it, when these have enough of the order's fields and reach no person."""
    out: list[tuple[str, str | None, dict[str, str]]] = []
    firsts: list[str] = []
    others: list[list[Node]] = []
    for h, inner in blocks:
        if budget[0] <= 0 or len(out) >= MAX_ROWS:
            break
        pairs = [(label, v) for label, v, _ in _pairs(inner, budget, names, named)]
        name = "" if any(n.tag in _STRUCK for n in _walk(h, budget)) else text_of(h, budget)
        rec = _taken(pairs, names, budget, named)
        if (name and not _section(name) and _enough(rec, names, dated) and not _of_people([label for label, _ in pairs])
                and not any(reaches_a_person(v, label) for label, v in (("", name), *pairs))):
            rec = {f: v for f, v in rec.items() if not _gives_a_street(v, _as_a_place(f, named))}
            around = [a for a in (h, *h.ancestors()) if a.tag == "a"][:1]
            out.append((name, _href([*around, *_walk(h, budget)], link), rec))
            firsts.append(_first_line(h, budget))
            others.append(inner)
    return _linked(out, firsts, others, link, budget) if len(out) >= 2 else []


def _block_of(like: Node, parts: list[Node | str], budget: list[int]) -> list[Node]:
    """A block with copies of these parts of the page, as if they had one of their own; its nodes."""
    block = Node("div", {}, None, like.depth)
    todo: list[tuple[Node, list[Node | str]]] = [(block, parts)]
    while todo and budget[0] > 0:
        at, inside = todo.pop()
        for part in inside:
            if isinstance(part, str):
                at.texts.append(part)
                at.text_at.append(len(at.children))
            else:
                budget[0] -= 1
                at.children.append(Node(part.tag, part.attrs, at, at.depth + 1))
                todo.append((at.children[-1], in_page_order(part)))
    return [block, *_walk(block, budget)]


def _under(heads: list[Node], budget: list[int]) -> list[tuple[Node, list[Node]]]:
    """Headings that stand in one block with what is said under each: every one has the parts up to the next heading, or a rule. Where the last
    one's end isn't marked, it takes no more parts, and no other kind of part, than the others have."""
    parent = heads[0].parent
    if parent is None or any(h.parent is not parent for h in heads):
        return []
    own, found = {id(h) for h in heads}, []
    budget[0] -= len(parent.children)
    for part in in_page_order(parent):
        if not isinstance(part, str) and id(part) in own:
            found.append((part, []))
            ended = False
        elif found and not ended:
            if not isinstance(part, str):
                ended = part.tag == "hr" or _heads(part) or any(n.tag in _HEADINGS for n in _walk(part, budget)) or _section(text_of(part, budget))
            if not ended:
                found[-1][1].append(part)
    before = [parts for _, parts in found[:-1]]
    kinds, most = {p.tag for parts in before for p in parts if not isinstance(p, str)}, max(map(len, before), default=0)
    last = found[-1][1]
    end = next((i for i, p in enumerate(last) if i >= most or not isinstance(p, str) and p.tag not in kinds), len(last))
    del last[end:]
    return [(h, _block_of(h, parts, budget)) for h, parts in found if parts]


def _entries(nodes: list[Node], names: list[str], budget: list[int], named: Named) -> list[tuple[Node, list[Node]]]:
    """The entries of a list that each start with a bold or a linked name, where no heading names them; each with what follows the name. A
    start that is one of the order's fields is a label."""
    lists: dict[tuple[int, str], list[tuple[Node, Node, list[Node | str]]]] = {}
    holders: set[int] = set()
    aside = False
    for n in nodes:
        if n.tag in _HEADINGS:
            text = text_of(n, budget)
            aside = _section(text) or bool(_LEADS.match(text))
        if aside or n.tag not in ("li", "p", "div", "article", "section") or n.parent is None or budget[0] <= 0:
            continue
        parts, after = [n], []
        while len(parts) and not isinstance(parts[0], str) and parts[0].tag in ("li", "p", "div", "article", "section", "span") and len(after) < 50:
            after[:0] = parts[1:]
            budget[0] -= len(parts[0].children)
            parts = [p for p in in_page_order(parts[0]) if isinstance(p, str) or p.children or p.texts or p.tag == "br"]
        if not parts or isinstance(parts[0], str) or parts[0].tag not in ("b", "strong", "a"):
            continue
        after[:0] = parts[1:]
        name = text_of(parts[0], budget)
        budget[0] -= len(names)
        if (not name or len(name) > MAX_NAME or not after or name.endswith(":") or isinstance(after[0], str) and after[0].lstrip().startswith(":")
                or any(matches(f, name, named) for f in names)):
            continue
        if isinstance(after[0], str):
            after[0] = _AFTER_A_NAME.sub("", after[0])
        lists.setdefault((id(n.parent), n.key), []).append((n, parts[0], after))
        holders.update(id(a) for a in n.ancestors())
    out = [(name, _block_of(n, after, budget)) for found in lists.values() if 2 <= len(found) <= MAX_HEADINGS
           for n, name, after in found if id(n) not in holders]
    return [(name, inner) for name, inner in out if not (
        _may_be_a_name(text_of(name, budget)) and any(_LIFE & set(words(label)) for label, _, _ in _pairs(inner, budget)))]


def rows(doc: Doc, names: list[str], link: Callable[[str], str | None], budget: list[int],
         dated: list[str], named: Named = NONE, heads: frozenset[tuple[str, ...]] = frozenset(),
         sure: bool = False) -> list[tuple[str, str | None, dict[str, str]]]:
    """The things a page lists with labels, each with its name, its link (None when its name has none) and the fields read. First the tables
    with a row of headings, then blocks with a heading each. Only a list that has a name and at least half of the order's fields.
    ``heads`` are the labels the order names for the column of names. ``sure`` is for an order that waits for a site's recipe: only a list
    whose names are marked as such, by a column called a name or a heading in each block."""
    nodes = list(_walk(doc.root, budget))
    out, aside = [], False
    for t in nodes:
        if _heads(t):
            aside = _section(text_of(t, budget))
        elif t.tag == "table" and not aside and not any(c.tag == "caption" and _section(text_of(c, budget)) for c in t.children):
            found = _table(_rows(t, budget), names, link, budget, named, heads, dated, sure)
            _dated([rec for _, _, rec in found], dated)
            out += found
    for level in ("h2", "h3", "h4"):
        if not out:
            out = _cards(nodes, level, names, link, budget, named, dated, sure)
            _dated([rec for _, _, rec in out], dated)
    if not out and not sure:
        out = _blocks(_entries(nodes, names, budget, named), names, link, budget, named, dated)
        _dated([rec for _, _, rec in out], dated)
    return out[:MAX_ROWS] if budget[0] > 0 else []
