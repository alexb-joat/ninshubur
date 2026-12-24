# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A yes or no that a cell says by its meaning: ``Required``, ``Not allowed``, ``Included``, ``Yes, 20 spaces``.

Three readings, in this order. The order's own words for the field (``means_yes``, ``means_no``). A yes or a no at the start
(``values.answer``), also before a count of places, a clock time or "staff only". A few plain words of meaning that fit what the field's
name or labels say it asks: is it required, allowed, included, available. A word counts only as the whole cell, the cell after the
field's own words ("Booking required"), or before a mark and one of a few remarks that leave it as it is. A field that asks the opposite
(``fee_free``, ``no_dogs``, ``closed``) is given none of the built-in words of meaning. Nothing is read from a sentence, and no
negation is turned round: each "not ..." is listed. The languages are those of ``values``."""
from __future__ import annotations

import re
import unicodedata

from . import values

KEYS = ("means_yes", "means_no")   # an order's own words for a bool field
MAX_PHRASES, MAX_PHRASE = 20, 60

# -- words of meaning -------------------------------------------------------------------------------------------------------------------
# kind: (what says yes, what says no). Phrases are separated by "|".
_SAYS = {kind: tuple(frozenset(p.strip() for p in side.split("|")) for side in pair) for kind, pair in {
    "required": (
        """required|compulsory|mandatory|obligatory|erforderlich|pflicht|verpflichtend|obligatoire|requis|requise|obligatorio|obligatoria|
        obbligatorio|obbligatoria|verplicht|obligatorisk|obligatoriskt|krävs|påkrævet|påkrevd|wymagane|wymagany|wymagana|obowiązkowe|
        obowiązkowy|obowiązkowa|obavezno|obavezan|obavezna|обязательно|обязательна|обязателен|требуется""",
        """not required|not needed|not necessary|not compulsory|not mandatory|not obligatory|optional|nicht erforderlich|nicht nötig|
        nicht notwendig|keine pflicht|freiwillig|non obligatoire|pas obligatoire|non requis|non requise|facultatif|facultative|
        no obligatorio|no obligatoria|no es obligatorio|no es obligatoria|no requerido|no necesario|opcional|non obbligatorio|
        non obbligatoria|non richiesto|non necessario|facoltativo|facoltativa|niet verplicht|niet nodig|optioneel|inte obligatoriskt|
        inte obligatorisk|krävs inte|frivilligt|frivillig|ikke påkrævet|ikke påkrevd|ikke obligatorisk|ikke nødvendigt|ikke nødvendig|
        valgfrit|valgfritt|nie wymagane|nie wymagany|nie wymagana|nieobowiązkowe|opcjonalnie|nije obavezno|nije potrebno|opciono|
        не обязательно|не обязательна|не обязателен|необязательно|не требуется|по желанию|није обавезно|није потребно"""),
    "allowed": (
        """allowed|permitted|erlaubt|gestattet|autorisé|autorisée|autorisés|autorisées|permis|permitido|permitida|permitidos|permitidas|
        permesso|consentito|ammesso|ammessa|ammessi|ammesse|toegestaan|tillåtet|tillåten|tillåtna|tilladt|tilladte|tillatt|tillatte|
        dozwolone|dozwolony|dozwolona|dozvoljeno|dozvoljen|dozvoljena|dozvoljeni|разрешено|разрешены|разрешен|разрешён|дозвољено""",
        """not allowed|not permitted|forbidden|prohibited|nicht erlaubt|nicht gestattet|verboten|interdit|interdite|interdits|interdites|
        non autorisé|non autorisés|no permitido|no permitida|no permitidos|no se permite|no se permiten|prohibido|prohibida|prohibidos|
        non ammesso|non ammessi|non consentito|non permesso|vietato|niet toegestaan|verboden|inte tillåtet|inte tillåtna|ej tillåtet|
        förbjudet|ikke tilladt|forbudt|ikke tillatt|niedozwolone|zabronione|zakazane|nije dozvoljeno|zabranjeno|не разрешено|
        не разрешены|запрещено|запрещены|није дозвољено|забрањено"""),
    "included": (
        """included|inbegriffen|inklusive|enthalten|inclus|incluse|compris|comprise|incluido|incluida|incluso|inclusa|compreso|compresa|
        inbegrepen|inclusief|ingår|inkluderat|inkluderad|inkluderet|inkluderet i prisen|inkludert|wliczone|wliczony|wliczona|w cenie|
        uključeno|uključen|uključena|включено|включен|включён|включена|укључено""",
        """not included|excluded|extra|nicht inbegriffen|nicht inklusive|nicht enthalten|non inclus|non incluse|non compris|no incluido|
        no incluida|non incluso|non inclusa|non compreso|niet inbegrepen|niet inclusief|ingår ej|ingår inte|inte inkluderat|
        ikke inkluderet|ikke inkludert|niewliczone|nie wliczone|nije uključeno|не включено|не включён|не включен|није укључено"""),
    "available": (
        """available|verfügbar|vorhanden|disponible|disponibles|disponibile|disponibili|beschikbaar|tillgänglig|tillgängligt|
        tilgængelig|tilgængeligt|tilgjengelig|dostępne|dostępny|dostępna|dostupno|dostupan|dostupna|доступно|доступен|доступна|
        имеется|доступно""",
        """not available|unavailable|nicht verfügbar|nicht vorhanden|non disponible|pas disponible|indisponible|no disponible|
        non disponibile|niet beschikbaar|inte tillgänglig|inte tillgängligt|ej tillgänglig|ikke tilgængelig|ikke tilgjengelig|
        niedostępne|niedostępny|niedostępna|nie dostępne|nije dostupno|nedostupno|недоступно|недоступен|недоступна|не доступно|
        није доступно"""),
}.items()}
_NONE = frozenset("none|keine|keiner|keines|aucun|aucune|ninguno|ninguna|nessuno|nessuna|geen|ingen|inga|brak|nema|отсутствует|нема".split("|"))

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
# A name with one of these asks the opposite, or the word turns an answer round: no built-in word is read for it.
_OPPOSITE = frozenset("""no not non never without free forbidden prohibited prohibition banned ban restricted excluded exclude excludes
    exempt exemption optional extra closed closure unavailable sold booked taken full occupied rented reserved missing discontinued
    cancelled unnecessary nicht kein keine ohne frei gesperrt ausverkauft ausgebucht sans interdit gratuit sin prohibido gratis senza
    vietato geen niet verboden ikke inte förbjudet forbudt bez zabronione zabranjeno besplatno без не нет запрещено бесплатно
    бесплатный бесплатная бесплатен optionnel facultatif opcional facoltativo optioneel""".split())
_OPPOSITE_END = ("verbot", "free", "frei", "less", "los")
# A field about money: "Included" beside "fee" can mean that there is none, so only "none" is read.
_COSTS = frozenset("""fee fees charge charges surcharge deposit cost costs price prices tax payment gebühr gebühren kosten preis kaution
    frais tarif caution coste costo cuota avgift gebyr opłata kaucja naknada cijena cena плата взнос залог цена""".split())

# -- remarks --------------------------------------------------------------------------------------------------------------------------
# A remark behind a word of meaning that has one of these takes it back or narrows it. ``values.answer`` refuses more.
_NARROWS = frozenset("""not nor or except excluding excluded optional required mandatory forbidden prohibited allowed included available
    none booked full fully closed suspended removed ended coming leash""".split())
_PLACES = ("spaces|space|places|place|bays|bay|spots|spot|rooms|room|seats|seat|beds|bed|berths|berth|plätze|platz|stellplätze|parkplätze|"
           "plazas|posti|plaatsen|platser|pladser|plasser|miejsc|miejsca|mjesta|mesta|мест|места|место")
_PEOPLE = "staff|residents|members|guests|customers|students|employees|visitors|patrons|tenants"
_CLOCK = r"(?:[01]?\d|2[0-3])[:.h][0-5]\d"
_COUNT = re.compile(rf"(?!0+\s)\d{{1,4}} (?:{_PLACES})")
_HOURS = re.compile(rf"(?:(?:until|till|from|bis|ab|à partir de|jusqu'à|hasta|desde|fino alle|dalle|tot|vanaf|till|från|indtil|do|od|до|с) )?"
                    rf"{_CLOCK}(?: ?[-–—] ?{_CLOCK})?")
_ONLY = re.compile(rf"(?:{_PEOPLE}) only")
# The only other remarks a built-in word of meaning stands before: any other may narrow it ("Allowed, in the garden").
_PLAIN = re.compile(r"sorry|all year(?: round)?|all day|year[- ]round|at (?:the )?(?:desk|reception|entrance)|on (?:a )?(?:lead|leash)|on leads")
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


def _harmless(remark: str, also: frozenset[str] = frozenset()) -> bool:
    words = set(values._WORD.findall(remark))
    return not words & (_NARROWS | also) and values.answer(f"yes, {remark}")[0] is True


def _remark(cell: str, phrase: str) -> str | None:
    """"" when the cell is the phrase, the remark when a mark and a remark follow it, else None."""
    if cell == phrase:
        return ""
    if not cell.startswith(phrase) or not (m := _MARK.match(cell, len(phrase))):
        return None
    rest = cell[m.end():]
    return rest[:-1] if "(" in m[0] and rest.endswith(")") else rest


def _fits(remark: str, said: bool, also: frozenset[str] = frozenset()) -> bool:
    """Whether what follows a mark leaves the answer ``said`` as it is: nothing, a count of places for a yes, "staff only" for a no, or a
    remark that adds no condition."""
    return not remark or bool((_COUNT if said else _ONLY).fullmatch(remark)) or _harmless(remark, also)


def _own(cell: str, yes: list[str], no: list[str]) -> tuple[bool | None, str] | None:
    """The answer of the order's own words, or None when the cell starts with none of them. The longest phrase that fits counts."""
    theirs = [(plain(p), True) for p in yes] + [(plain(p), False) for p in no]
    for phrase, said in sorted(theirs, key=lambda t: -len(t[0])):
        if (remark := _remark(cell, phrase)) is None:
            continue
        other = frozenset(w for p, s in theirs if s is not said for w in values._WORD.findall(p))
        return (said, "") if _fits(remark, said, other) else (None, values.DEPENDS)
    return None


def _leading(cell: str) -> bool | None:
    """A yes or a no before a remark that says how many places, at what time or for whom, which ``values.answer`` leaves."""
    if len(cell) > values.LONGEST or not (m := _LEADING.fullmatch(cell)) or m[1] not in values._YES | values._NO:
        return None
    remark = m[2].removesuffix(")").strip()
    if m[1] in values._YES:
        return True if _COUNT.fullmatch(remark) or _HOURS.fullmatch(remark) else None
    return False if _ONLY.fullmatch(remark) else None


def _meaning(name: str, labels: tuple[str, ...], cell: str) -> tuple[bool | None, str]:
    said = [w for text in (name.replace("_", " "), *labels) for w in values._WORD.findall(plain(text))]
    if any(w in _OPPOSITE or w.endswith(_OPPOSITE_END) for w in said):
        return None, ""
    kinds = {kind for kind, words in _ASKS.items() for w in said if w in words or kind == "required" and w.endswith("pflicht")}
    if len(kinds) > 1:
        return None, ""
    if kinds:
        yes, no = _SAYS[next(iter(kinds))]
        if kinds != {"allowed"}:
            no = no | _NONE
    elif set(said) & _COSTS:
        yes, no = frozenset(), _NONE
    else:   # a thing: it is there, or it is not; whether it "is required" says nothing, and "not included" may mean at a price
        yes = _SAYS["available"][0] | _SAYS["allowed"][0] | _SAYS["included"][0]
        no = _SAYS["available"][1] | _SAYS["allowed"][1] | _NONE
    # the field's own words may stand before the word of meaning: "Booking required", "Dogs not allowed", "Parking available"
    asks = frozenset().union(*_ASKS.values())
    own = {w for w in said if w not in asks}
    head, _, tail = cell.partition(" ")
    for text in (cell, tail) if head in own else (cell,):
        for phrase, answer_ in [(p, True) for p in yes] + [(p, False) for p in no]:
            if (remark := _remark(text, phrase)) is None:
                continue
            if not remark or (_COUNT if answer_ else _ONLY).fullmatch(remark) or answer_ and _HOURS.fullmatch(remark) or _PLAIN.fullmatch(remark):
                return answer_, ""
            return None, values.DEPENDS
    return None, ""


def read(name: str, labels: tuple[str, ...], text: str, yes: list[str] = (), no: list[str] = ()) -> tuple[bool | None, str]:
    """True or False for what a cell says of the yes/no field ``name`` and "", or None and why."""
    cell = plain(text)
    if (yes or no) and (theirs := _own(cell, yes, no)) is not None:
        return theirs
    got, why = values.answer(text)
    if got is None:
        got = _leading(cell)
    if got is None and len(cell) <= values.LONGEST:
        got, more = _meaning(name, labels, cell)
        why = why or more
    return got, "" if got is not None else why
