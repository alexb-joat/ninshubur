# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A ``money`` value: one amount with the currency it is in, kept together as ``{"amount": "1400", "currency": "EUR"}``.

``read`` turns a page's text into one, or says why it can't. Nothing is guessed: the text must be one number and its currency and
nothing else but an ending that means "or nearest offer" (``_OFFER``), and the number's separators must leave one reading (``1.250`` is
a thousand and a quarter in one country and one and a quarter in the next, so it is left out; pounds with a comma, ``£1,250``, are the
one exception here, see ``POUNDS``; the page reader may settle ``1.250 €`` before, ``values.euros_ungrouped``).
``problem`` is the hand-off's check of a value (G57), which reads and changes nothing.

* **amount**: a decimal text, so no amount is rounded. One number has one spelling, or the same price read twice would be two: no
  separators, no leading zeros, whole when it is whole, else at least two decimals (``1400``, ``49.90``, ``0.0025``).
* **currency**: the ISO 4217 code when the page gives it, or a sign that only one currency has (``€``). A sign several currencies share
  (``$``, ``£``, ``kr``) says which currency only to someone who knows the country, so it is stored as that sign.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

# ISO 4217's codes in use (the list of Debian's iso-codes, Dec 2026), without those that are no money a price is in: metals, bond units,
# drawing rights, test and "no currency". Then codes no longer in use that old pages still show.
CODES = frozenset("""
AED AFN ALL AMD AOA ARS AUD AWG AZN BAM BBD BDT BHD BIF BMD BND BOB BOV BRL BSD BTN BWP BYN BZD CAD CDF CHE CHF CHW CLF CLP CNY COP COU CRC CUP CVE CZK
DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD
KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR
RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD USN UYI UYU UYW UZS VED VES
VND VUV WST XAF XCD XCG XOF XPF YER ZAR ZMW ZWG
ANG BGN CUC HRK SLL ZWL ATS BEF CYP DEM EEK ESP FIM FRF GRD IEP ITL LTL LUF LVL MTL NLG PTE SIT SKK
""".split())
# Signs and which currency has them, from Unicode's CLDR data (every code's symbol in 35 locales, Dec 2026).
SIGNS = {"€": "EUR", "₹": "INR", "₽": "RUB", "₺": "TRY", "₴": "UAH", "₪": "ILS", "₫": "VND", "₸": "KZT", "₾": "GEL", "₦": "NGN", "₲": "PYG", "₡": "CRC",
         "₮": "MNT", "₭": "LAK", "₼": "AZN", "₵": "GHS", "฿": "THB", "৳": "BDT", "៛": "KHR", "֏": "AMD", "zł": "PLN", "Kč": "CZK", "Ft": "HUF",
         "US$": "USD", "CA$": "CAD", "AU$": "AUD", "A$": "AUD", "NZ$": "NZD", "HK$": "HKD", "NT$": "TWD", "MX$": "MXN", "R$": "BRL"}
SHARED = {"$": frozenset("ARS AUD BBD BMD BND BSD BZD CAD CLP COP CUP DOP FJD GYD HKD JMD KYD LRD MXN NAD NZD SBD SGD SRD TTD TWD USD UYU XCD".split()),
          "£": frozenset("EGP FKP GBP GIP SHP SSP SYP".split()), "¥": frozenset({"CNY", "JPY"}), "₩": frozenset({"KPW", "KRW"}),
          "₱": frozenset({"CUP", "PHP"}), "kr": frozenset("DKK ISK NOK SEK".split()), "Rs": frozenset("INR LKR MUR NPR PKR SCR".split())}
_ALSO = {"kr.": "kr", "Kr": "kr", "Kr.": "kr", "Rs.": "Rs", "￥": "¥"}   # other spellings of a shared sign

# In these a comma before exactly three digits marks thousands (£13,650). Only pounds: petrol is priced at "1,649 €" a litre and "$ 2,752" a gallon,
# so euros and dollars have two readings there. Known risk: a page that writes decimals with a comma and quotes pounds to three of them.
POUNDS = frozenset({"£", "GBP"})

LONGEST = 64                 # characters: a longer text says more than a price
WHOLE, DECIMALS = 15, 6      # the most digits of an amount before and after its point
KEYS = ("amount", "currency")
WORST = {"amount": "9" * WHOLE + "." + "9" * DECIMALS, "currency": "EUR"}   # the value that takes the most bytes in a hand-off line

NO_AMOUNT = "no amount in it"
NO_CURRENCY = "an amount without a currency"
TWO_CURRENCIES = "it names two currencies"
TWO_WAYS = "a number that reads as thousands and as decimals"
MORE = 'not one plain amount with a currency it knows (a range, a word such as "from", a unit)'

_AMOUNT = re.compile(rf"(?:0|[1-9][0-9]{{0,{WHOLE - 1}}})(?:\.(?!00\Z)[0-9]{{2}}|\.[0-9]{{2,{DECIMALS - 1}}}[1-9])?")
_TEXT = re.compile(r"([^0-9]*)([0-9](?:[0-9.,'’ ]*[0-9])?)([^0-9]*)")
_PARTS = re.compile(r"[.,'’ ]")
# "or nearest offer" and its short forms after the number: the amount is what the seller asks. A closed list, in English only.
_OFFER_WORDS = r"(?:ono\.?|o\.n\.o\.?|obo\.?|o\.b\.o\.?|ovno\.?|o\.v\.n\.o\.?|or (?:nearest|near|very near|best) offer)"
_OFFER = re.compile(rf",? ?(?<![^\W\d_])(?:{_OFFER_WORDS}|\({_OFFER_WORDS}\))(?![^\W\d_])", re.IGNORECASE)

# A currency in the head of a column or in a label: "Price (£)", "Fee in EUR", "Price £". A code counts only from this list, as others are words
# in a head written in capitals ("PRICE (ALL)", "TOP", "TRY"); "pounds" is left out, as it is also a weight.
_HEAD_CODES = "EUR GBP USD CHF PLN SEK NOK DKK CZK HUF RSD RUB UAH ISK CAD AUD NZD SGD HKD JPY CNY INR ZAR BRL MXN".split()
_HEAD_WORDS = {"euro": "EUR", "euros": "EUR", "Euro": "EUR", "Euros": "EUR"}
_HEAD_MARK = "|".join(re.escape(m) for m in sorted([*_HEAD_CODES, *_HEAD_WORDS, *SIGNS, *SHARED, *_ALSO], key=len, reverse=True))
_HEAD = re.compile(rf"(?P<rest>.*?[^\W\d_][.)]?)(?:\s*[(\[]\s*(?:(?:in|en|i|w|u|в)\s+)?(?P<a>{_HEAD_MARK})\s*[)\]]"
                   rf"|,?\s+(?:in|en|i|w|u|в)\s+(?P<b>{_HEAD_MARK})|,?\s+(?P<c>{_HEAD_MARK}))\s*:?")
# Every other word of such a head has to be one of these. A word that is not may be a scale ("Mrd.", "K", "lakh") or a part of the currency
# ("pence", "øre"), and no list of those is ever complete.
_HEAD_SAYS = frozenset("""
    price prices cost costs fee fees rate charge fare rent hire rental ticket tickets entry admission entrance tuition deposit asking sale retail regular
    normal full total per a an the of for each night day week month year hour person adult adults child children seat piece item course lesson session
    preis preise kosten gebühr miete eintritt kaution pro je nacht tag woche monat jahr stunde stück erwachsene kinder gesamt
    prix coût tarif tarifs loyer entrée billet caution par nuit jour semaine mois heure personne adulte enfant
    precio precios coste costo tarifa alquiler entrada fianza por noche día semana mes hora persona adulto niño
    prezzo prezzi costi tariffa affitto ingresso biglietto cauzione al notte giorno settimana mese ora bambino
    prijs prijzen kostprijs tarief huur toegang borg nacht dag maand uur persoon volwassene kind
    pris priser kostnad avgift hyra entré biljett depositum gebyr leie leje husleie husleje billett natt nat dygn vecka månad timme uke uge måned time vuxen
    barn
    cena ceny koszt opłata czynsz bilet kaucja za noc dzień dobę tydzień miesiąc godzinę osobę
    cijena cijene cene trošak naknada kirija najam ulaznica depozit po noć noćenje dan nedelju mesec sat osobi osoba
    цена цены стоимость плата аренда билет залог за в ночь день сутки неделю месяц час человека цене цијена накнада кирија карта по ноћ дан сат особи
""".split())
_PLAIN_CELL = re.compile(r"[0-9]+(?:[.,'’ ][0-9]+)*(?:[.,][-–—]{1,2})?")


def problem(value: Any) -> str:
    """Why ``value`` is not a money value in its one spelling ("" when it is). Nothing is read, cut or changed."""
    if not isinstance(value, dict) or set(value) != set(KEYS) or not all(isinstance(value[k], str) for k in KEYS):
        return "not an amount and a currency"
    if not _AMOUNT.fullmatch(value["amount"]):
        return "not a plain amount"
    return "" if value["currency"] in CODES or value["currency"] in SHARED else "not a currency"


def text(value: Any) -> str:
    """A money value as a person reads it: the amount, then the currency (``1400 EUR``, ``25 $``). Anything else as its own text."""
    return f"{value['amount']} {value['currency']}" if not problem(value) else str(value)


def same(a: Any, b: Any) -> dict | None:
    """Two money values that say one price, as the one that says more: equal, or the same amount once with a code and once with a sign that
    currency has (``1400 GBP`` and ``£1,400.00``). Else None."""
    if problem(a) or problem(b) or a["amount"] != b["amount"]:
        return None
    if a["currency"] == b["currency"] or a["currency"] in SHARED.get(b["currency"], ()):
        return a
    return b if b["currency"] in SHARED.get(a["currency"], ()) else None


def head(label: str) -> tuple[str, str]:
    """A label without the one currency it ends with, and that currency as it is written; the label and "" when it has none, or any other
    word than those of a plain price (``_HEAD_SAYS``)."""
    m = _HEAD.fullmatch(" ".join(label.split())) if len(label) <= LONGEST else None
    if not m or re.search(r"[^\w .,:/()-]|[\d_]", m["rest"]) or not set(re.findall(r"\w+", m["rest"].casefold())) <= _HEAD_SAYS:
        return label, ""
    mark = m["a"] or m["b"] or m["c"]
    return m["rest"], _HEAD_WORDS.get(mark, mark)


_NAMES_MONEY = re.compile(rf"(?<![^\W\d_])(?:{'|'.join([*_HEAD_CODES, *map(re.escape, SHARED), *map(re.escape, SIGNS)])})(?![^\W\d_])")


def about_amounts(text: str) -> bool:
    """Whether a text without a sum of its own speaks of amounts: a cell that may say what the numbers below it are in."""
    said = set(re.findall(r"[^\W\d_]+", text.casefold()))
    return bool(_NAMES_MONEY.search(text) or any(unicodedata.category(c) == "Sc" for c in text) or said & {"euro", "euros"})


def under(label: str, cell: str) -> str:
    """A cell that is a plain number, with the currency of the label or the column head it stands under. Any other cell as it came: it may
    have a currency of its own, or a word that changes the amount."""
    number = " ".join(cell.split())
    mark = head(label)[1] if _PLAIN_CELL.fullmatch(number) else ""
    return f"{number} {mark}" if mark else cell


def _marks(part: str) -> list[str] | None:
    """The codes and signs in the text on one side of a number, or None when there is anything else in it."""
    out = []
    for word in [part.replace(" ", "")] if part.replace(" ", "") in SIGNS else part.split():   # "US $" is one sign
        word = _ALSO.get(word, word)
        if word not in CODES and word not in SIGNS and word not in SHARED:
            return None
        out.append(SIGNS.get(word, word))
    return out


def _currency(marks: list[str]) -> str | None:
    """The one currency the marks name, or None when they name two. A code settles a sign its currency has (``$25 CAD``)."""
    codes, signs = {x for x in marks if x in CODES}, {x for x in marks if x in SHARED}
    if len(codes) == 1:
        [code] = codes
        return code if all(code in SHARED[s] for s in signs) else None
    return signs.pop() if not codes and len(signs) == 1 else None


def _spelt(whole: str, decimals: str) -> str | None:
    decimals = decimals.rstrip("0")
    if len(whole) > WHOLE or len(decimals) > DECIMALS:
        return None
    return whole + ("." + decimals.ljust(2, "0") if decimals else "")


def _readings(number: str) -> set[str]:
    """Every amount the number can be, whatever its currency, as each country writes it: its last point or comma as the decimal mark, and all its separators as
    thousands. A group of thousands has three digits (or, with commas, India's groups of two before the last three)."""
    parts, seps = _PARTS.split(number), _PARTS.findall(number)

    def grouped(groups: list[str], marks: list[str]) -> str | None:
        first, rest = groups[0], groups[1:]
        if len(first) > 1 and first[0] == "0" or len(set(marks)) > 1:
            return None
        if not rest:
            return first
        thousands = len(first) <= 3 and all(len(g) == 3 for g in rest)
        lakhs = marks[0] == "," and len(rest) > 1 and len(first) <= 2 and len(rest[-1]) == 3 and all(len(g) == 2 for g in rest[:-1])
        return first + "".join(rest) if first[0] != "0" and (thousands or lakhs) else None

    out = set()
    if (whole := grouped(parts, seps)) is not None:
        out.add(_spelt(whole, ""))
    if seps and seps[-1] in ".," and seps[-1] not in seps[:-1] and (whole := grouped(parts[:-1], seps[:-1])) is not None:
        out.add(_spelt(whole, parts[-1]))
    return out - {None}


def read(value: Any) -> tuple[dict | None, str]:
    """The money value a page's text gives, and "" — or None, and why not, in words that hold nothing of the page."""
    s = " ".join(value.split()) if isinstance(value, str) else ""
    if not any(c.isdigit() for c in s):
        return None, NO_AMOUNT
    m = _TEXT.fullmatch(s) if len(s) <= LONGEST else None
    before, after = (_marks(m[1]), _marks(_OFFER.sub("", m[3], count=1))) if m else (None, None)
    if m is None or before is None or after is None:
        return None, MORE
    amounts = _readings(m[2])
    if not amounts:
        return None, MORE
    if not before + after:
        return None, NO_CURRENCY
    if (currency := _currency(before + after)) is None:
        return None, TWO_CURRENCIES
    if len(amounts) > 1 and currency in POUNDS and "," in m[2]:   # two readings are left only by one mark before three digits
        amounts = {m[2].replace(",", "")}
    if len(amounts) > 1:
        return None, TWO_WAYS
    return {"amount": amounts.pop(), "currency": currency}, ""
