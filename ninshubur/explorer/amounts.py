# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One price out of a text written for a reader: ``25 euro``, ``450 € VB``, ``£45 per night`` for a field ``price_per_night``.

The strict reading (``money.read``) goes first and decides every number and currency here too; this only takes off a remark that leaves the
amount what it was, from a closed list, or one that says what the field's own name says already. Every other word stays, so the strict
reading refuses the rest: a price per night, plus tax, a deposit, "from" and "members only" fill no field that does not ask for them. A
second sum is left out only in brackets, with words that say it is for something more or for other people ("(with lunch: 40 €)"). An
amount is never made from "free", as nothing says its currency."""
from __future__ import annotations

import re

from .. import money
from .values import _WRITTEN, _names


def _any(*words: str) -> str:
    """The words as one pattern, each whole and in brackets or not, longest first. An underscore is a space, a point may be left out."""
    names = sorted({w.replace("_", " ") for line in words for w in line.split()}, key=len, reverse=True)
    return "|".join(re.escape(n).replace(r"\ ", r"\s+").replace(r"\.", r"\.?") for n in names)


def _remark(pattern: str) -> re.Pattern:
    return re.compile(rf"\s*[,;:]?\s*(?<![^\W\d_])(?:\((?:{pattern})\)|(?:{pattern}))(?![^\W\d_])", re.I)


# Words for a currency that one country's money has. "Rubles", "dinars" and "francs" are left out: several countries' money is called that.
_CURRENCY_WORDS = [(re.compile(rf"(?<![^\W\d_])(?:{words})(?![^\W\d_])", re.I), code) for words, code in (
    ("euros?|eur|evra|evri|eura|евро|евра", "EUR"), ("złotych|złote|złoty|zloty|zlotych|zł|zl", "PLN"), ("franken", "CHF"), ("dollars?", "$"))]
_ROUND = re.compile(r"(?<=[0-9])[.,]\s?[-–—]{1,2}(?![0-9])")   # 25,- and 25.–

_PLAIN = _remark(_any("""
    only just nur seulement uniquement solo sólo solamente slechts endast kun tylko samo само только
    cash cash_only in_cash in_bar barzahlung espèces en_espèces en_efectivo in_contanti contant kontant gotówką gotovina наличными
    fixed_price price_fixed firm festpreis fp prix_ferme precio_fijo prezzo_fisso vaste_prijs fast_pris fast_prijs cena_stała fiksna_cena фиксированная_цена
    negotiable price_negotiable vb vhb verhandlungsbasis verhandelbar à_débattre négociable negociable trattabile trattabili bespreekbaar do_negocjacji
    po_dogovoru торг"""))
_TAX_WORDS = "vat tax taxes gst sales_tax mwst. mehrwertsteuer ust. moms btw iva i.v.a. tva t.v.a. pdv пдв ндс"
_WITH_TAX = _remark(
    rf"(?:incl\.?|including|inclusive\s+of|includes|inc\.?|inkl\.?|inklusive|einschl\.?|inklusiv|z|с|sa|са)\s+(?:{_any(_TAX_WORDS)})"
    rf"|(?:{_any(_TAX_WORDS)})\s+(?:incl\.?|included|inc\.?|inkl\.?|incluse?|inclusa|incluido|incluida|inbegrepen|inbegriffen|compris)"
    r"|t\.?t\.?c\.?|toutes\s+taxes\s+comprises")
_TAX_FIRST = re.compile(rf"(?:{_any(_TAX_WORDS)})(?![^\W\d_])", re.I)   # "VAT incl. £8" is the tax
_TOTAL = _remark(_any("total in_total altogether gesamt insgesamt au_total en_total in_totale totaal totalt razem łącznie ukupno укупно итого"))

# What a price can be per. The units of values.py, and three that are none there.
_UNIT_NAMES = _WRITTEN | _names("""
    night: night nights nacht nächte nuit noche notte natt nat noc noć ноћ ночь ночи сутки nightly
    person: person persons people head adult guest personne persona persoon osoba osobę osobu особа особи человека человек
    item: piece item stück pièce pieza pezzo stuk sztuka sztukę komad штука штуку шт each
    day: daily täglich
    week: weekly wöchentlich
    month: monthly monatlich mensuel mensual mensile
    seat: seat place ticket entry participant sitz sitzplatz platz karte ticket teilnehmer teilnehmerin billet entrée participant participante entrada
    seat: plaza biglietto posto partecipante deelnemer kaartje biljett deltagare billett billet deltaker deltager bilet miejsce uczestnik karta mesto
    seat: место билет участник
    year: yearly annual annually jährlich annuel anual annuo
    h: hourly
""")
_SHORT_RATES = {"pcm": "month", "p.c.m.": "month", "pw": "week", "p.w.": "week", "pp": "person", "p.p.": "person", "p.a.": "year",
                "ea": "item", "ea.": "item", "p.p": "person"}
_PER = """
    per pro par por je each every jede jeden jeder chaque cada ogni voor elk na za po в за a an à la al alla all'uma i på im om the
""".split()
_PER_WORDS = _any(" ".join(_PER))
_UNIT_WORDS = "|".join(re.escape(n).replace(r"\ ", r"\s+") for n in sorted(filter(lambda n: n[0].isalpha(), _UNIT_NAMES), key=len, reverse=True))
_RATE = re.compile(
    rf"\s*[,;]?\s*\(?(?:(?:/|(?<![^\W\d_])(?:{_PER_WORDS})(?![^\W\d_]))\s*(?:(?:{_PER_WORDS})\s+)?(?P<unit>{_UNIT_WORDS})"
    rf"|(?<![^\W\d_])(?P<short>{'|'.join(re.escape(s) for s in sorted(_SHORT_RATES, key=len, reverse=True))}"
    r"|each|nightly|daily|weekly|monthly|yearly|annually|hourly|monatlich|täglich|wöchentlich|jährlich))(?![^\W\d_])\)?", re.I)

# "£12 per person" is the sum one visitor pays where the field asks for a fee to take part; for a price it may be a share of a cabin's.
_FEES = frozenset("entry entrance admission course class workshop tuition participation registration eintritt teilnahme".split())
_RENTS = frozenset("rent miete loyer alquiler affitto huur hyra husleie czynsz".split())
# What is in the sum already ("including breakfast"), to the end.
_HOLDS = re.compile(
    r"\s*[,;]?\s*\(?(?<![^\W\d_])(?:(?:incl?\.?|including|includes|inkl\.?|inklusive|y\s+compris|incluyendo|inclusief|включая)\s+(?P<a>[^0-9()+/]{2,40})"
    r"|(?P<b>(?:[^\W\d_]+\s+){1,3})(?:is\s+|are\s+)?(?:included|inbegriffen|inklusive|compris|incluido|incluso|inbegrepen))\)?$", re.I)
# The things that may be: something to eat, to use or to be shown. A tax, a fee, a deposit, an insurance or a word for a person is none, and a
# word that is not here leaves the field empty.
_EXTRAS = frozenset("""
    breakfast lunch dinner supper brunch meal meals food snack snacks drink drinks coffee tea cake wine water refreshments buffet
    material materials equipment tools towels towel linen bedding wifi guide guiding tour audio audioguide programme booklet
    frühstück mittagessen abendessen essen imbiss getränk getränke kaffee tee kuchen wein wasser verpflegung material materialien leihgerät
    leihgeräte ausrüstung handtücher bettwäsche führung programmheft
    petit déjeuner déjeuner dîner repas goûter boisson boissons café thé gâteau vin matériel équipement serviettes draps visite guidée
    desayuno almuerzo comida cena merienda bebida bebidas té vino agua materiales equipo toallas sábanas visita guiada
    colazione pranzo pasto pasti bevanda bevande caffè tè acqua materiale materiali attrezzatura asciugamani lenzuola guidata
    ontbijt diner maaltijd drankje drankjes koffie thee materiaal handdoeken rondleiding
    frukost middag fika kaffe morgenmad frokost middagsmad aftensmad måltid drikke guidning
    śniadanie śniadaniem obiad obiadem kolacja kolacją posiłek posiłkiem kawa kawą materiały materiałami
    doručak doručkom ručak ručkom večera večerom доручак доручком ручак ручком завтрак завтраком обед обедом ужин ужином
""".split())
_JOINS = frozenset("and und et y e en og och i и a an the all le la les el los las il lo gli der die das".split())
_PAID = _remark(_any("payable_on_arrival payable_in_advance payable_in_cash cash_or_card card_or_cash one-off one-time einmalig pauschal"))
_PARTS_OF_IT = re.compile(
    r"\s*[,;]?\s*\(?(?:for\s+)?[0-9]{1,2}\s+(?:monthly\s+)?(?:payments|instalments|installments|months|raten|monate|mensualités|cuotas|rate)\)?$", re.I)
# A second sum in brackets is for something more, for other people, or an older one.
_WITH = frozenset("with mit avec con met med z с".split())
_OTHERS = frozenset("""
    members member concessions concession reduced_rate children child kids students student seniors mitglieder ermässigt kinder studenten adhérents
    tarif réduit enfants étudiants socios reducida niños estudiantes soci ridotto bambini studenti leden kinderen medlemmar barn was previously
""".split())


def _only_extras(words: set[str]) -> bool:
    return bool(words & _EXTRAS) and words <= _EXTRAS | _JOINS


def _without_the_second(s: str, named: set[str]) -> str:
    """The text without a second sum in brackets behind it, when the words there say that it is not the first one's rival."""
    m = re.fullmatch(r"([^()]*[^\s()])\s*\(([^()]*)\)", s)
    if not m or len(re.findall(r"[0-9][0-9.,]*", m[2])) != 1:
        return s
    words = set(_parts(m[2])) - {"eur", "gbp", "usd", "chf", "pln", "sek", "nok", "dkk"}
    fits = words and words <= _OTHERS or words & _WITH and _only_extras(words - _WITH)
    return m[1] if fits and not words & named else s


# Words of a field's name that say only that it is a price.
_GENERIC = frozenset("price prices cost costs fee fees amount "
                     "rate charge rent total preis miete prix loyer precio prezzo costo prijs huur pris cena cijena ticket "
                     "цена стоимость eur gbp usd money value per the of in and".split())
_NOT_TAXED = frozenset("ex excl excluding exclusive net netto before without vat tax ht hors non not".split())
_NEGATED = frozenset("non not no without ex excl excluding except nicht ohne sans sin senza zonder bez без".split())
_LOW, _HIGH = (frozenset(w.split()) for w in ("min minimum from lowest least starting ab von desde od от",
                                                  "max maximum to highest most upto until bis hasta do до"))
_SAYS_LOW = re.compile(r"^(?:from|min\.?|minimum|starting\s+(?:from|at)|starts?\s+at|ab|von|à\s+partir\s+de|dès|desde|a\s+partire\s+da|vanaf"
                       r"|från|fra|od|от)\s+(?=\S*\s?[0-9])",
                       re.I)
_SAYS_HIGH = re.compile(r"^(?:up\s+to|max\.?|maximum|bis(?:\s+zu)?|jusqu['’]à|hasta|fino\s+a|tot|upp\s+till|op\s+til|do|до)\s+(?=\S*\s?[0-9])",
                        re.I)
_BETWEEN = re.compile(r"\s*[-–—]\s*|\s+(?:to|bis|à|a|al|tot|till|til|do|до)\s+", re.I)
_A_YEAR = re.compile(r"(?:19|20)[0-9]{2}")


def _parts(name: str) -> list[str]:
    return re.findall(r"[^\W\d_]+", name.casefold())


def _ends(s: str) -> tuple[dict, dict] | None:
    """The two amounts of a range in one currency, the lower first; the currency may stand at one of them."""
    sides = _BETWEEN.split(_SAYS_LOW.sub("", s))
    if len(sides) != 2 or any(_A_YEAR.fullmatch(x.strip()) for x in sides):
        return None
    read = [money.read(x)[0] for x in sides]
    for i, j in ((0, 1), (1, 0)):
        if read[i] is None and read[j] is not None and re.fullmatch(r"\s*[0-9][0-9.,'’ ]*", sides[i]):
            read[i] = money.read(f"{sides[i]} {read[j]['currency']}")[0]
    if None in read or read[0]["currency"] != read[1]["currency"] or float(read[0]["amount"]) >= float(read[1]["amount"]):
        return None
    return read[0], read[1]


def amount(field: str, text: str, labels: tuple[str, ...] = ()) -> dict | None:
    """The one amount a text with a remark gives a ``money`` field, or None. ``money.read`` has said why by then."""
    s = " ".join(text.split())
    if len(s) > money.LONGEST or not re.search(r"[0-9]", s) or re.search(r"^[-–—−]|[^.,][-–—]$", s):   # "-£5" is taken off, "£45–" is a start
        return None
    own = set(_parts(field))
    for label in labels:   # the label itself in front of the price: "Hire fee: £40"
        if s.casefold().startswith(label.casefold()) and not s[len(label):][:1].isalpha():
            s = s[len(label):].lstrip(" :–-")
            break
    named = own.union(*map(_parts, labels))
    s = _ROUND.sub("", s)
    for pattern, code in _CURRENCY_WORDS:
        s = pattern.sub(f" {code} ", s)

    if own <= _GENERIC and not own & (_LOW | _HIGH):
        s = _without_the_second(s, named)
    asked = {_UNIT_NAMES[w] for w in named if len(w) > 1 and w in _UNIT_NAMES} - {"in", "seat"}
    rates = [" ".join((m["unit"] or m["short"]).casefold().split()) for m in _RATE.finditer(s)]
    found = {_SHORT_RATES.get(r) or _UNIT_NAMES.get(r) for r in rates}
    seats = all(w in _GENERIC or _UNIT_NAMES.get(w) == "seat" for w in own)
    alone = found == {"seat"} and seats or found == {"person"} and bool(own & _FEES) or found == {"month"} and own <= _RENTS
    if found and found != asked and (asked or not alone):
        return None
    if "month" in found:
        s = _PARTS_OF_IT.sub("", s)
    s = _RATE.sub(" ", s)

    s = _PLAIN.sub(" ", _PAID.sub(" ", s))
    if not named & _NOT_TAXED and not _TAX_FIRST.match(s):
        s = _WITH_TAX.sub(" ", s)
    if (m := _HOLDS.search(s)) and _only_extras(set(_parts(m["a"] or m["b"]))):
        s = s[:m.start()]
    if not asked and own <= _GENERIC:
        s = _TOTAL.sub(" ", s)
    says = own - _GENERIC - _LOW - _HIGH
    words = set(_parts(s))
    if own & _GENERIC:
        words_for_it = own & _GENERIC | {"price"} - own
        s = re.sub(rf"^(?:{'|'.join(words_for_it)})\b\s*:?\s*", "", s, flags=re.I)
    if says and says <= words | {w.rstrip("s") for w in words} and (own & _NEGATED) <= words:
        s = re.sub(rf"(?<![^\W\d_])(?:{'|'.join(re.escape(w) for w in own)})s?(?![^\W\d_])[:.]?", " ", s, flags=re.I)

    s = re.sub(r"\(\s*\)", " ", " ".join(s.split())).strip(" ,;:!–-")
    s = " ".join((s[:-1] if s.endswith(".") else s).split())
    low, high = bool(own & _LOW), bool(own & _HIGH)
    if low != high:
        s = (_SAYS_LOW if low else _SAYS_HIGH).sub("", s)
        s = s.removesuffix("+").rstrip() if low else s
    if value := money.read(s)[0]:
        return value
    ends = _ends(s) if low != high else None
    return ends and ends[0 if low else 1]
