# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A yes or no that a cell says by its meaning: ``Required``, ``Not allowed``, ``Included``, ``Yes, 20 spaces``.

Three readings, in this order. The order's own words for the field (``means_yes``, ``means_no``). A yes or a no at the start
(``values.answer``), also before a count of places, a clock time or "staff only". A few plain words of meaning that fit what the field's
name or labels say it asks: is it required, allowed, included. A plain thing (``parking``) is
read only as available, not available or none. A word counts only as the whole cell, the cell after the
field's own words ("Booking required"), or before a mark and one of a few remarks that leave it as it is. A field that asks the opposite
(``fee_free``, ``no_dogs``, ``closed``) is given none of the built-in words of meaning. Nothing is read from a sentence, and no
negation is turned round: each "not ..." is listed. The languages are those of ``values``.

Three shapes are read as they stand: the length of a warranty (or "No - sold as seen"), a yes with its price ("Yes, £1 a charge"), and a
tick or a cross alone or before the yes or no it stands for (``✓``, ``✗ No``)."""
from __future__ import annotations

import re
import unicodedata

from . import values

KEYS = ("means_yes", "means_no")   # an order's own words for a bool field
MAX_PHRASES, MAX_PHRASE = 20, 60

# -- words of meaning -------------------------------------------------------------------------------------------------------------------
_SAYS, _NONE = values.SAYS, values.NONE   # the words stand there, as the page reader asks for them too (``parts``)

# -- what a field asks, by the words of its name and labels ---------------------------------------------------------------------------
_ASKS = {kind: frozenset(text.split()) for kind, text in {
    "required": """require required requires requirement needed needs necessary mandatory compulsory obligatory erforderlich benötigt
        nötig notwendig obligatoire requis requise obligatorio obligatoria requerido requerida necesario necesaria obbligatorio obbligatoria
        richiesto richiesta necessario verplicht vereist nodig obligatorisk obligatoriskt krävs kræves kreves påkrævet påkrevd wymagane
        wymagany wymagana obowiązkowe obowiązkowy potrzebne obavezno obavezna obavezan potrebno potrebna potreban обязательно обязательна
        обязателен обязательный обязательная требуется нужен нужна нужно обавезно потребно""",
    "allowed": """allowed permitted welcome ok erlaubt gestattet willkommen autorisé autorisée autorisés autorisées autorises acceptés
        permitido permitida permitidos permitidas consentito consentiti ammesso ammessa ammessi ammesse toegestaan welkom tillåtet tillåten
        tillåtna tilladt tilladte tillatt tillatte dozwolone dozwolony dozvoljeno dozvoljen dozvoljena dozvoljeni разрешено разрешены
        разрешен разрешён разрешена можно дозвољено""",
    "included": """include included includes incl inclusive inbegriffen inklusive enthalten inclus incluse compris comprise incluido
        incluida incluso inclusa compreso compresa inbegrepen inclusief ingår inkluderat inkluderet inkludert wliczone uključeno uključen
        ukljucen ukljuceno включено включен включён включена входит укључено""",
    "available": """available availability verfügbar vorhanden disponible disponibilidad disponibilité disponibile disponibilità
        beschikbaar tillgänglig tilgængelig tilgjengelig dostępne dostupno доступно доступен наличие""",
}.items()}
# A field's name is written without accents (``hund_tillatet``), so each asking word counts without them too.
_ASKS = {kind: words | {"".join(c for c in unicodedata.normalize("NFD", w) if not unicodedata.combining(c)) for w in words}
         for kind, words in _ASKS.items()}
# A name or a label with a word of a ban, of an absence, of "not" or of "free of" asks the opposite, or turns an answer round: no built-in
# word of meaning is read for it. Whole words first, then the beginnings, the parts and the ends of compounds.
_OPPOSITE = frozenset("""no not non never without free ban bans banned banning restricted excluded exclude excludes exempt exemption optional
    extra closed closure unavailable sold booked taken full occupied rented reserved missing discontinued cancelled unnecessary refused
    absence lack nil nicht kein keine keinen ohne frei befreit untersagt gesperrt ausverkauft ausgebucht ausschluss ne pas sans aucun aucune
    défense défendu défendus gratuit sin ningún ningun ninguna ausencia vedado vedada gratis senza nessun nessuna assenza chiuso geen niet
    zonder vrij vrijgesteld ej inte ingen inga utan fri fritt befriad stängt ikke uden uten lukket stengt nie bez brak wolne wolny zamknięte
    nije nema zatvoreno besplatno без не нет нема закрыто нельзя optionnel facultatif opcional facoltativo optioneel""".split())
_OPPOSITE_START = tuple("""prohib proib interdi vietat diviet forbid disallow nonsmok nosmok zakaz zabron zabran esclus exclu exent exonér
    забран запрет запрещ отсутств освобож некур беспл""".split())
_OPPOSITE_PART = ("verbot", "verbod", "verbied", "förbud", "förbjud", "forbud", "forbod")
_OPPOSITE_END = ("free", "frei", "less", "los", "vrij", "fri", "fritt")
# A field about money, or about limits: "Included" beside "fee" can mean that there is none, and "Allowed" beside "restrictions" says
# nothing, so only "none" is read.
_COSTS = frozenset("""fee fees charge charges surcharge deposit cost costs price prices tax payment admission tuition rent toll fare dues
    subscription supplement kaution eintritt kurtaxe frais tarif prix caution loyer péage redevance supplément cotisation taxe coste costo
    cuota precio tasa alquiler fianza peaje tarifa suplemento matrícula prezzo tariffa tassa quota canone affitto cauzione pedaggio
    supplemento retta huur borg tol leje husleje leie husleie hyra hyran kaucja czynsz cena wpisowe czesne myto naknada cijena taksa kirija
    depozit članarina плата взнос залог цена сбор стоимость пошлина тариф налог доплата такса накнада кирија депозит чланарина""".split())
_COSTS_START = ("opłat", "dopłat", "оплат", "аренд", "стоимост")
_COSTS_END = ("gebühr", "gebühren", "kosten", "geld", "preis", "preise", "beitrag", "steuer", "miete", "avgift", "avgiften", "gebyr", "prijs",
              "pris")
_LIMITS = frozenset("""restriction restrictions limitation limitations einschränkung einschränkungen beschränkungen restricciones
    restrizioni beperkingen begränsningar begrænsninger begrensninger ograniczenia ograničenja ограничения ограничење""".split())

# -- a warranty or guarantee: its length is a yes, "sold as seen" after a no is a no -------------------------------------------------
_WARRANTY = frozenset("""warranty warranties guarantee guarantees garantía garantia garanzia garantie garanties garanti gwarancja rękojmia garancija
    гарантия гаранција gewährleistung herstellergarantie händlergarantie werksgarantie fabrieksgarantie""".split())
# Every other word of the name and the labels has to be one of these: "lifetime", "out of", "paid", "extension", "expired" or a word nobody
# thought of may turn the answer round, so the length then says nothing.
_BESIDE_WARRANTY = frozenset("""has have with is there a an the and any of for under on by s cover covered coverage comes given offered provided
    included includes include parts labour labor manufacturer manufacturers dealer dealers seller sellers shop store maker makers length duration
    period term months years mit hat avec con med met z ze sa с са und et y e en i og och и""".split())
_SPANS_OF_TIME = """months month mths mth mos mo years year yrs yr weeks week wks wk days day monate monaten monat jahre jahren jahr wochen tage tagen
    mois ans an semaines jours meses mes años año días mesi mese anni anno giorni maanden maand jaar weken dagen månader månad måneder måned år
    veckor dagar dager dage miesięcy miesiące miesiąc lata lat rok dni meseci meseca mesec godina godine godinu dana месяцев месяца месяц лет года
    год дней дня месеци месеца месец година године дана""".split()
_LENGTH = re.compile(rf"[1-9]\d{{0,2}}(?: ?-)? ?(?:{'|'.join(_SPANS_OF_TIME)})['’]?"
                     r"(?: (?:parts (?:&|and) labou?r|manufacturer['’]?s?|dealer))?(?: (?:warranty|guarantee|garantie))?")
_AS_SEEN = re.compile(
    rf"(?:{'|'.join(values._NO)}|none|keine|aucune|ninguna|nessuna|geen|ingen|brak) ?[,:(–—-] ?"
    "(?:sold as seen|sold as is|bought as seen|gekauft wie gesehen|verkauft wie gesehen|vendu en l['’]état|vendu tel quel|vendido tal cual|"
    "visto e piaciuto|verkocht in de huidige staat|säljes i befintligt skick|selges som den er|stan jak widać|viđeno kupljeno|продается как есть|"
    r"продаётся как есть)\)?")

# -- "Yes, £1 a charge": a yes with what it costs, unless the field asks whether it costs nothing --------------------------------------
_SUM = r"(?:[€£$] ?\d{1,4}(?:[.,]\d{1,2})?|\d{1,4}(?:[.,]\d{1,2})? ?(?:€|£|\$|eur|euros?|zł|kr|chf))"
_PRICED = re.compile(rf"([^\W\d_]+) ?[,:–—-] ?{_SUM} (?:a|an|per|pro|je|par|por|al|za|po|за) ([^\W\d_]+)")
_NO_THING = frozenset("extra only less more off discount fine penalty".split())
_NO_PRICE = ("free", "zero", "gratis", "gratuit", "kostenlos", "kostenfrei", "umsonst", "complimentary", "includ", "inclus", "inklus",
             "bezpłat", "darmow", "besplat", "бесплат", "offert", "omaggio", "uračunat", "uracunat", "waive")
# "In the price" asks the same; a fee or a charge does not ("parking fee: yes, £1 a day").
_IN_THE_PRICE = frozenset("""price prices preis preise prix precio precios prezzo prezzi prijs pris priset prisen cena cenie ceni cenu cijena cijeni
    cijenu цена цене цену цени""".split())

# -- a tick or a cross ----------------------------------------------------------------------------------------------------------------------
# No letter is one: a cell is read without its column here, and a "Y", an "N" or an "x" alone may be a grade, a size or a mark for the other
# answer. A dash says nothing, "×" marks a yes in some tables, and a dot may be what is left of a list.
_SIGNS = {"✓": True, "✔": True, "✗": False, "✘": False}

# -- remarks --------------------------------------------------------------------------------------------------------------------------
_PLACES = ("spaces|space|places|place|bays|bay|spots|spot|rooms|room|seats|seat|beds|bed|berths|berth|plätze|platz|stellplätze|parkplätze|"
           "plazas|posti|plaatsen|platser|pladser|plasser|miejsc|miejsca|mjesta|mesta|мест|места|место")
_PEOPLE = "staff|residents|members|guests|customers|students|employees|visitors|patrons|tenants"
_CLOCK = r"(?:[01]?\d|2[0-3])[:.h][0-5]\d"
_COUNT = re.compile(rf"(?!0+\s)\d{{1,4}} (?:{_PLACES})")
_HOURS = re.compile(rf"(?:(?:until|till|from|bis|ab|à partir de|jusqu'à|hasta|desde|fino alle|dalle|tot|vanaf|till|från|indtil|do|od|до|с) )?"
                    rf"{_CLOCK}(?: ?[-–—] ?{_CLOCK})?")
_ONLY = re.compile(rf"(?:{_PEOPLE}) only")
# The only other remarks a word of meaning, built in or the order's, stands before: any other may narrow it ("Allowed, in the garden").
_PLAIN = re.compile(r"sorry|all year(?: round)?|all day|year[- ]round|at (?:the )?(?:desk|reception|entrance)")
_LEAD = re.compile(r"on (?:a )?(?:lead|leash)|on leads")   # after a yes only: "not available, on a lead" is no plain no
_LEADING = re.compile(r"([^\W\d_]+)(?: ?[,:] ?| ?\( ?| ?[–—] ?| - )(.+)")
_MARK = re.compile(r" ?[,(;] ?| ?[–—] ?| - |[.!] ")   # not a colon: what follows one is often a list ("Allowed: guide dogs")


def plain(text: str) -> str:
    """A cell or a phrase as it is compared: one form of each letter, small letters, single spaces, no full stop at the end."""
    return " ".join(unicodedata.normalize("NFC", text).casefold().split()).rstrip(" .!")


def order_words(spec: dict) -> tuple[dict[str, list[str]], str]:
    """A field's ``means_yes`` and ``means_no`` as an order names them and "", or nothing and why the order is refused."""
    out: dict[str, list[str]] = {}
    for key in KEYS:
        if key not in spec:
            continue
        words = spec[key]
        if spec.get("type") != "bool":
            return {}, f"{key} belongs to type bool only"
        if any(isinstance(w, bool) for w in (words if isinstance(words, list) else [words])):
            return {}, f"{key}: YAML reads an unquoted On, Off, Yes or No as true or false; put quotes around it"
        if not isinstance(words, list) or not 1 <= len(words) <= MAX_PHRASES:
            return {}, f"{key} must list 1 to {MAX_PHRASES} words or short phrases as the page writes them, such as [Garage]"
        for w in words:
            if not isinstance(w, str) or not w.strip().isprintable() or len(w.strip()) > MAX_PHRASE or not values._WORD.search(w):
                return {}, f"{key}: {w!r} must be words of 1 to {MAX_PHRASE} characters on one line; put quotes around it"
        out[key] = [w.strip() for w in words]
    yes, no = ({plain(w) for w in out.get(key, ())} for key in KEYS)
    if both := sorted(yes & no):
        return {}, f"{both[0]!r} is in both means_yes and means_no"
    return out, ""


def _remark(cell: str, phrase: str) -> str | None:
    """"" when the cell is the phrase, the remark when a mark and a remark follow it, else None."""
    if cell == phrase:
        return ""
    if not cell.startswith(phrase) or not (m := _MARK.match(cell, len(phrase))):
        return None
    rest = cell[m.end():]
    return rest[:-1] if "(" in m[0] and rest.endswith(")") else rest


def _fits(remark: str, said: bool) -> bool:
    """Whether what follows a mark leaves the answer ``said`` as it is: nothing, a count of places for a yes, or one of a few remarks."""
    return not remark or said and bool(_COUNT.fullmatch(remark) or _LEAD.fullmatch(remark)) or bool(_PLAIN.fullmatch(remark))


def _own(cell: str, yes: list[str], no: list[str]) -> tuple[bool | None, str] | None:
    """The answer of the order's own words, or None when the cell starts with none of them. The longest phrase that fits counts."""
    theirs = [(plain(p), True) for p in yes] + [(plain(p), False) for p in no]
    for phrase, said in sorted(theirs, key=lambda t: -len(t[0])):
        if (remark := _remark(cell, phrase)) is None:
            continue
        return (said, "") if _fits(remark, said) else (None, values.DEPENDS)
    return None


def _leading(cell: str) -> bool | None:
    """A yes or a no before a remark that says how many places, at what time or for whom, which ``values.answer`` leaves."""
    if len(cell) > values.LONGEST or not (m := _LEADING.fullmatch(cell)) or m[1] not in values._YES | values._NO:
        return None
    remark = m[2].removesuffix(")").strip()
    if m[1] in values._YES:
        return True if _COUNT.fullmatch(remark) or _HOURS.fullmatch(remark) else None
    return False if _ONLY.fullmatch(remark) else None


def _opposite(word: str) -> bool:
    return (word in _OPPOSITE or word.startswith(_OPPOSITE_START) or any(p in word for p in _OPPOSITE_PART)
            or any(word.endswith(e) and word != e for e in _OPPOSITE_END))


def _price(word: str) -> bool:
    return word in _COSTS or word.startswith(_COSTS_START) or word.endswith(_COSTS_END)


def _not_denied(name: str, labels: tuple[str, ...]) -> frozenset[str]:
    """Which of "none" and "not available" do not deny the field ``name`` under ``labels``. "Fee: none" or "Cancellation: not available"
    under a thing's field speaks of something else. A field about a price keeps both. Another keeps them where the labels add no word to
    its name; where a label shares the thing's word with the name it also keeps "not available" ("Bike parking"), and "none" only if
    the name asks its question itself ("permit_required", "Permit needed"), since "Parking suspension: none" says that there is parking."""
    own = set(values._WORD.findall(plain(name.replace("_", " "))))
    said = [set(values._WORD.findall(plain(t))) for t in labels]
    if any(map(_price, own)) or all(words <= own for words in said):
        return frozenset()
    asks = frozenset().union(*_ASKS.values())
    if any(map(_price, frozenset().union(*said))) or not all(words & (own - asks) for words in said):
        return _NONE | _SAYS["available"][1]
    return frozenset() if own & asks else _NONE


def _part(words: list[str], of: list[str]) -> bool:
    """Whether ``words`` stand in ``of`` and are not all of it."""
    return len(words) < len(of) and any(of[i:i + len(words)] == words for i in range(len(of) - len(words) + 1))


def _meaning(name: str, labels: tuple[str, ...], cell: str) -> tuple[bool | None, str]:
    said = [w for text in (name.replace("_", " "), *labels) for w in values._WORD.findall(plain(text))]
    if any(map(_opposite, said)):
        return None, ""
    kinds = {kind for kind, words in _ASKS.items() for w in said if w in words or kind == "required" and w.endswith("pflicht")}
    if len(kinds) > 1:
        return None, ""
    if kinds:
        yes, no = _SAYS[next(iter(kinds))]
        if kinds != {"allowed"}:
            no = no | _NONE
    elif any(map(_price, said)):
        yes, no = frozenset(), _NONE
    elif set(said) & _LIMITS:
        yes, no = frozenset(), _NONE
    else:   # a plain thing: is it there? "Included", "allowed" or "required" beside it may speak of a price or a ban in words no list has
        yes = _SAYS["available"][0]
        no = _SAYS["available"][1] | _NONE
    no = no - _not_denied(name, labels)
    # the whole name or a whole label may stand before the word of meaning ("Booking required", "Dogs not allowed", "Parking available"),
    # never a part of one, which names another thing ("Baby allowed" says nothing of a baby cot)
    asks = frozenset().union(*_ASKS.values())
    things = [[w for w in values._WORD.findall(plain(t)) if w not in asks] for t in (name.replace("_", " "), *labels)]
    whole = [" ".join(t) for t in things if t and not any(_part(t, other) for other in things)]
    for text in [cell, *(cell[len(t) + 1:] for t in whole if cell.startswith(f"{t} "))]:
        for phrase, answer_ in [(p, True) for p in yes] + [(p, False) for p in no]:
            if (remark := _remark(text, phrase)) is None:
                continue
            return (answer_, "") if _fits(remark, answer_) else (None, values.DEPENDS)
    return None, ""


def _field_words(name: str, labels: tuple[str, ...]) -> list[str]:
    return [w for text in (name.replace("_", " "), *labels) for w in values._WORD.findall(plain(text))]


def _warranty(said: list[str], cell: str) -> bool | None:
    """What a warranty's or guarantee's cell says by its length or by "sold as seen", or None."""
    if not any(w in _WARRANTY for w in said) or not all(w in _WARRANTY or w in _BESIDE_WARRANTY for w in said):
        return None
    return True if _LENGTH.fullmatch(cell) else False if _AS_SEEN.fullmatch(cell) else None


def _priced(said: list[str], cell: str) -> bool | None:
    """True for a yes, a price and what it is for, unless the field asks for something free or included."""
    m = _PRICED.fullmatch(cell)
    if not m or m[1] not in values._YES or m[2] in _NO_THING:
        return None
    asks_free = any(_opposite(w) or w in _ASKS["included"] or w in _IN_THE_PRICE or w.startswith(_NO_PRICE) for w in said)
    return None if asks_free else True


def _signed(cell: str) -> bool | None:
    """What a tick or a cross says that stands alone, or before a plain yes or no that says the same."""
    cell = re.sub("[\ufe0e\ufe0f]", "", cell)   # which picture of the sign to show
    said, rest = _SIGNS.get(cell[:1]), cell[1:].strip()
    if said is None or not rest:
        return said
    return said if rest in (values._YES if said else values._NO) else None


def read(name: str, labels: tuple[str, ...], text: str, yes: list[str] = (), no: list[str] = ()) -> tuple[bool | None, str]:
    """True or False for what a cell says of the yes/no field ``name`` and "", or None and why."""
    cell = plain(text)
    if (yes or no) and (theirs := _own(cell, yes, no)) is not None:
        return theirs
    said = _field_words(name, labels)
    if len(cell) <= values.LONGEST and (got := _warranty(said, cell)) is not None:
        return got, ""
    if (got := _signed(cell)) is not None:
        return got, ""
    got, why = values.answer(text)
    if got is None:
        got = _leading(cell)
    if got is None and len(cell) <= values.LONGEST:
        got = _priced(said, cell)
    if got is None and len(cell) <= values.LONGEST:
        got, more = _meaning(name, labels, cell)
        why = why or more
    return got, "" if got is not None else why
