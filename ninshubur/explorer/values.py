# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One value out of a text written for a reader: ``6 berths``, ``12,5 kg``, ``640 cm (outside)``.

The strict reading of an order's fields (``reach/orders.py``) goes first and takes a value that stands alone. This is asked only for what
it left out. It never picks: a text with two numbers, a separator with two readings, a unit that is not the field's or a word that changes
what the value means gives nothing, with the reason. The words are short closed lists in the languages the labels are checked in (English,
German, French, Spanish, Italian, Dutch, Swedish, Danish, Norwegian, Polish, Serbian, Russian), so a word in another language that changes
a number can get through where a remark may stand."""
from __future__ import annotations

import re
import unicodedata
from fractions import Fraction

LONGEST = 64   # characters: a longer text says more than one value

SEVERAL = "several numbers"
TWO_WAYS = "a number that reads as thousands and as decimals"
OTHER_UNIT = "a unit the field's name does not ask for"
ANOTHER = "a word beside it that may make it the number of something else"
NOT_WHOLE = "it is no whole number, or none in the field's unit"

_WORD = re.compile(r"[^\W\d_]+")


def _names(table: str) -> dict[str, str]:
    """``key: name name ...`` a line, as each name with its key."""
    out = {}
    for line in table.strip().splitlines():
        key, _, names = line.strip().partition(": ")
        out |= {n.replace("_", " "): key for n in names.split()}
    return out


# -- words ---------------------------------------------------------------------------------------------------------------------------
# Month names, in the form a day is written with too (5 марта, 5 marca). "Listopad" is left out: October in Croatian and November in Polish.
MONTHS = {name: int(key) for name, key in _names("""
    1: january jan januar jänner janvier janv enero ene gennaio gen januari stycznia styczeń januara января январь јануар јануара
    2: february feb februar février fevrier févr fevr febrero febbraio februari lutego luty februara февраля февраль фебруар фебруара
    3: march mar märz maerz mär mars marzo maart mrt marts marca marzec mart marta марта март
    4: april apr avril avr abril abr aprile kwietnia kwiecień aprila апреля апрель април априла
    5: may mai mayo maggio mag mei maj maja мая май мај маја
    6: june jun juni juin junio giugno giu czerwca czerwiec juna июня июнь јун јуна
    7: july jul juli juillet juil julio luglio lug lipca lipiec jula июля июль јул јула
    8: august aug août aout agosto ago augustus augusti sierpnia sierpień avgust avgusta августа август
    9: september sep sept septembre septiembre setiembre settembre set września wrzesień septembar septembra сентября сентябрь септембар септембра
    10: october oct oktober okt octobre octubre ottobre ott października październik oktobar oktobra октября октябрь октобар октобра
    11: november nov novembre noviembre novembar novembra ноября ноябрь новембар новембра
    12: december dec dezember dez décembre décembre déc diciembre dic dicembre grudnia grudzień decembar decembra декабря декабрь децембар децембра
""").items()}
_AT_MOST = frozenset("up to at max maximum most maximal höchstens bis zu jusqu à hasta fino tot til do до".split())
_AT_LEAST = frozenset("from min at minimum least mindestens ab à partir de desde da od od vanaf från fra от".split())
# Any of these beside a number changes what it says, unless the field's own name has the word.
_CHANGES = frozenset("""
    not no never none without except minus less was were formerly previously originally instead cancelled sold
    nicht kein keine keinen nie ohne statt früher ehemals pas non sans sauf sin menos antes senza meno prima niet geen zonder ikke inte ej uten uden utan
    bez нет не без кроме раньше
    over under above below least most more minimum maximum min max than up from until till to and or plus of
    mindestens höchstens maximal minimal über unter mehr weniger als ab bis und oder von plus moins jusqu ou et partir más mas hasta o y e u più fino ed
    meer minder tot vanaf of en mer mindre än enn end eller och og från fra til od do lub i oraz ili od до от или и более менее больше меньше свыше
    about approx approximately around roughly nearly almost maybe circa ca c etwa ungefähr rund fast vielleicht environ aproximadamente unos casi quasi
    presque cirka ongeveer oko otprilike około около примерно приблизительно почти
    per pro each every je jede jeder par chaque por cada ogni voor elk na po za на за каждый
    half halb halbe demi demie media medio mezzo mezza halv pół pola пол половина
    hundred thousand million billion dozen k m mio mrd tsd hundert tausend millionen dutzend cent cents mille millions douzaine cien mil millones
    docena cento mila milioni dozzina duizend miljoen tusen tusind tysiąc tysięcy hiljada тыс тысяч млн хиљада
    two three four five six seven eight nine ten eleven twelve twenty zwei drei vier fünf sechs sieben acht neun zehn elf zwölf
    deux trois quatre cinq sept huit neuf dix onze douze dos tres cuatro cinco seis siete ocho nueve diez due tre quattro cinque sei sette otto nove dieci
    twee drie zes zeven negen tien två fyra fem sex sju åtta nio tio fire seks syv otte ni ti dwa trzy cztery pięć sześć siedem osiem dziewięć dziesięć
    dva tri četiri pet šest sedam osam devet deset два две три четыре пять шесть семь восемь девять десять
    am pm uhr noon midnight clock heures klokken
    order ref reference tel telephone telefon téléphone teléfono phone
    call mobile fax whatsapp code sku id nr num number nummer numéro número numero тел телефон номер
    euro euros eur dollar dollars usd gbp chf franc francs franken kr kronor kroner złoty złotych zł zl pln dinar dinara din rsd руб рублей рубля динара
""".split())
# A field for money has the type for it, which keeps the currency; beside a plain number a remark says more than this list knows.
_PRICES = frozenset("price cost fee rent deposit pay pays salary wage stipend charge fare amount budget donation preis miete prix loyer precio prezzo "
                    "costo prijs huur pris cena cijena".split())
_YEARS = frozenset("year built vintage founded established jahr baujahr annee anno".split())
_A_YEAR = re.compile(r"(?:1[5-9]|20)[0-9]{2}")

# -- units ---------------------------------------------------------------------------------------------------------------------------
# Unit: its kind and how many of the kind's first unit it is. Kinds with one unit are never converted: which horsepower, gallon, ton or
# gigabyte is meant differs from country to country.
_UNIT = {"mm": ("length", "1/1000"), "cm": ("length", "1/100"), "dm": ("length", "1/10"), "m": ("length", "1"), "km": ("length", "1000"),
         "in": ("length", "0.0254"), "ft": ("length", "0.3048"), "yd": ("length", "0.9144"), "mi": ("length", "1609.344"),
         "mg": ("mass", "1/1000000"), "g": ("mass", "1/1000"), "kg": ("mass", "1"), "t": ("mass", "1000"), "lb": ("mass", "0.45359237"),
         "oz": ("mass", "0.028349523125"), "ton": ("ton", "1"),
         "mm2": ("area", "1/1000000"), "cm2": ("area", "1/10000"), "m2": ("area", "1"), "km2": ("area", "1000000"), "ha": ("area", "10000"),
         "ft2": ("area", "0.09290304"), "acre": ("area", "4046.8564224"),
         "ml": ("volume", "1/1000"), "cl": ("volume", "1/100"), "dl": ("volume", "1/10"), "l": ("volume", "1"), "m3": ("volume", "1000"),
         "gal": ("gallon", "1"),
         "sec": ("time", "1"), "min": ("time", "60"), "h": ("time", "3600"), "day": ("time", "86400"), "week": ("time", "604800"),
         "month": ("months", "1"), "year": ("months", "12"),
         "kmh": ("speed", "1"), "mph": ("speed", "1.609344"), "ms": ("speed", "3.6"), "knot": ("speed", "1.852"),
         "w": ("power", "1"), "kw": ("power", "1000"), "mw": ("power", "1000000"), "hp": ("horsepower", "1"), "ps": ("metric horsepower", "1"),
         "v": ("voltage", "1"), "kv": ("voltage", "1000"), "mah": ("charge", "1/1000"), "ah": ("charge", "1"), "wh": ("energy", "1"), "kwh": ("energy", "1000"),
         "hz": ("frequency", "1"), "khz": ("frequency", "1000"), "mhz": ("frequency", "1000000"), "ghz": ("frequency", "1000000000"),
         "kb": ("kb", "1"), "mb": ("mb", "1"), "gb": ("gb", "1"), "tb": ("tb", "1"), "kcal": ("kcal", "1"), "percent": ("percent", "1"),
         "c": ("celsius", "1"), "f": ("fahrenheit", "1")}
_UNITS = {unit: (kind, Fraction(size)) for unit, (kind, size) in _UNIT.items()}
# How pages write each unit. An underscore is a space.
_WRITTEN = _names("""
    mm: mm millimetre millimetres millimeter millimeters мм
    cm: cm centimetre centimetres centimeter centimeters centimètre centimètres centímetro centímetros centimetro centimetri zentimeter см
    dm: dm дм
    m: m metre metres meter meters mètre mètres metro metros metri metrów м метр метра метров
    km: km kms kilometre kilometres kilometer kilometers kilomètre kilomètres kilómetro kilómetros chilometro chilometri kilometrów км
    in: in inch inches " ″ ” '' ′′ zoll pouce pouces pulgada pulgadas pollice pollici tum дюйм дюйма дюймов
    ft: ft foot feet ' ′ ’ fuß pied pieds фут фута футов
    yd: yd yds yard yards
    mi: mi mile miles meile meilen milla millas miglia
    mg: mg мг
    g: g gr gram grams gramm gramme grammes gramo gramos grammi г
    kg: kg kgs kilo kilos kilogram kilograms kilogramm kilogramme kilogrammes kilogramo kilogramos chilogrammi кг
    t: t tonne tonnes tonnen т
    ton: ton tons
    lb: lb lbs pound pounds
    oz: oz ounce ounces
    mm2: mm² mm2
    cm2: cm² cm2 sq_cm
    m2: m² m2 sqm sq_m sq._m qm square_metres square_meters square_metre square_meter quadratmeter mètres_carrés metros_cuadrados kvm м² м2 кв._м
    km2: km² km2 sq_km км²
    ha: ha hectare hectares hektar hectárea hectáreas ettari hektarów га
    ft2: ft² ft2 sqft sq_ft sq._ft. sq._ft square_feet square_foot
    acre: acre acres
    ml: ml millilitre millilitres milliliter milliliters мл
    cl: cl
    dl: dl
    l: l L litre litres liter liters litro litros litri litrów л литр литра литров
    m3: m³ m3 cubic_metres cubic_meters kubikmeter м³
    gal: gal gallon gallons
    sec: s sec secs second seconds sekunde sekunden seconde secondes segundos secondi сек
    min: min mins minute minutes minuten minuto minutos minuti minuter minutter minut minuta мин минут минуты
    h: h hr hrs hour hours std stunde stunden heure heures hora horas ora ore uur timmar timer tim godzin godziny godz sati ч час часа часов
    day: day days tag tage tagen jour jours día días dia dias giorno giorni dag dagen dagar dage dni dana дней дня
    week: week weeks wk wks woche wochen semaine semaines semana semanas settimana settimane weken veckor uger uker tygodni tyg nedelja недель недели нед
    month: month months mth mths mo mos monat monate monaten mois mes meses mese mesi maand maanden mnd månader mån måneder mdr miesiąc miesiące
    month: miesięcy mies meseci месяц месяца месяцев мес
    year: year years yr yrs jahr jahre jahren an ans année années año años jaar jaren år lat lata godina лет год года
    kmh: km/h kmh kph км/ч
    mph: mph
    ms: m/s
    knot: kn kt kts knot knots
    w: W watt watts
    kw: kw kilowatt kilowatts
    mw: MW
    hp: hp bhp horsepower
    ps: ps cv pk
    v: V volt volts
    kv: kv
    mah: mah
    ah: ah
    wh: wh
    kwh: kwh
    hz: hz
    khz: khz
    mhz: mhz
    ghz: ghz
    kb: kb
    mb: mb
    gb: gb go
    tb: tb
    kcal: kcal ккал
    percent: % percent per_cent prozent pour_cent por_ciento per_cento procent процентов
    c: °c ° °_c ℃ celsius
    f: °f °_f ℉ fahrenheit
""")
_LONGEST_FIRST = "|".join(re.escape(n) for n in sorted(_WRITTEN, key=len, reverse=True))
# "3 in stock": the short word for inches is one only where nothing or a word for a measure follows.
_AFTER = re.compile(rf"\s?-?\(?({_LONGEST_FIRST})(?![\w²³/])\)?\.?", re.IGNORECASE)
_IN_STOCK = re.compile(r"\s+(?!wide|high|tall|long|deep|thick|across|diameter|\()\w", re.IGNORECASE)
# A field's name says its unit with one of these words (width_cm, age_months, miles). The singular of a time does not: a "day" is a date.
_ASKED = {**{n: u for n, u in _WRITTEN.items() if n.isascii() and n.isalnum() and len(n) > 1 and n not in {
    "in", "min", "an", "go", "gr", "ton", "tons", "gal", "kn", "kt", "pk", "cv", "ora", "ore", "lat", "tum", "mes", "std", "sec", "kilo", "metro", "meter",
    "foot", "pied", "second",
    "minute", "hour", "stunde", "heure", "hora", "day", "tag", "jour", "dia", "dag", "week", "woche", "semaine", "semana", "month", "monat",
    "mois", "maand", "year", "jahr", "jaar", "minuta", "minut", "timer", "tim", "tyg", "mth", "mo", "mos", "mies", "uur", "dni", "pound", "mile", "inch",
    "acre", "yard", "volt", "watt"}},
    "inch": "in", "mois": "month"}
_LAST_ONLY = {"m": "m", "g": "g", "l": "l", "h": "h", "t": "t", "min": "min", "sec": "sec", "w": "w", "v": "v"}   # width_m, but not m_type or min_age
_MEASURED = {word: frozenset(kinds.split()) for kinds, line in {
    "length": "width wide height tall depth deep thickness diameter distance span range mileage elevation altitude draught draft beam wingspan bore reach "
              "breite hoehe tiefe dicke largeur hauteur profondeur ancho altura largo larghezza altezza breedte hoogte diepte bredd hojd dybde bredde "
              "szerokosc wysokosc sirina visina duzina",
    "length time": "length long laenge longueur longitud lunghezza lengte langd laengde dlugosc",
    "mass": "weight weighs mass load payload gewicht poids peso vikt vaegt vekt waga tezina",
    "area": "area surface acreage floor_area flaeche superficie oppervlakte povrsina",
    "length area volume mb gb tb": "size groesse taille storlek",
    "volume gallon mass energy charge": "capacity volume tank displacement",
    "time months": "duration runtime playtime warranty dauer duree duracion durata age alter edad eta",
    "celsius fahrenheit": "temperature temp", "speed": "speed", "power horsepower": "power", "voltage": "voltage",
    "energy charge": "battery", "frequency": "frequency", "kb mb gb tb": "memory storage ram", "percent": "share humidity alcohol abv discount",
}.items() for word in line.split()}
_HORSES = {"metric horsepower": "horsepower"}
_CONTRADICTS = ""   # what ``asked`` gives for a name that asks for a unit this module does not convert to (kg_per_m2)


def _unit_of_labels(labels: tuple[str, ...]) -> str | None:
    """The one unit that labels without a bracket ask for (``Weeks``, ``Length in weeks``), when their other words only say that something is
    measured or counted. "Weeks off" and "Two weeks" have none, nor have "Nights" and "Days" together."""
    found = set()
    for label in labels:
        said = _words(label)
        if any(w not in ("in", "of") and w not in _MEASURED and w not in _NO_NOUN for w in said[:-1]) or not said:
            return None
        if said[-1] in _ASKED:
            found.add(_ASKED[said[-1]])
        elif said[-1] not in _MEASURED:
            return None
    return found.pop() if len(found) == 1 else None


def asked(field: str, labels: tuple[str, ...] = ()) -> str | None:
    """The unit a field is to be in: the one its name says (``width_cm``), else the one the order's own labels for it say in brackets
    (``Width (cm)``). None when neither does; "" when the name asks for a unit made of two
    (``price_per_kg``) or names two."""
    name = field.casefold().replace("sq_ft", "ft2").replace("sq_m", "m2").replace("km_h", "kmh")
    parts = name.split("_")
    if {"per", "pro", "par", "por"} & set(parts):
        return _CONTRADICTS
    found = {_ASKED[p] for p in parts if p in _ASKED}
    if len(parts) > 1 and parts[-1] in _LAST_ONLY:
        found.add(_LAST_ONLY[parts[-1]])
    if len(parts) > 1 and parts[-1] == "in" and "length" in _MEASURED.get(parts[-2], ()):
        found.add("in")
    if len(parts) > 1 and parts[-1] in "cf" and parts[-2].startswith("temp"):
        found.add(parts[-1])
    if not found:
        said = [m[1].strip() for label in labels if (m := re.search(r"[(\[]([^)\]]*)[)\]]\s*$", label))]
        found = {u for s in said if (u := _WRITTEN.get(s) or _WRITTEN.get(s.casefold()))}
    return None if not found else found.pop() if len(found) == 1 else _CONTRADICTS


def _converted(n: Fraction, have: str, want: str) -> Fraction | None:
    if have == want:
        return n
    if (have, want) == ("f", "c"):
        return (n - 32) * 5 / 9
    if (have, want) == ("c", "f"):
        return n * 9 / 5 + 32
    (kind, size), (other, unit) = _UNITS[have], _UNITS[want]
    return n * size / unit if kind == other else None


# -- the words after a value -------------------------------------------------------------------------------------------------------------
# What a remark may say is open, so after a number or a day only words known to change nothing may stand. A place is none of them: "in Aussicht"
# is written as "in Kassel" is, and a cancelled row can say so in its cell for the place too.
# "Score 7" is a score of seven, where "Module 7" is the seventh of them.
_GRADES = frozenset("score rating grade level points note".split())
_NO_NOUN = frozenset("max maximum most limit min minimum least count number total overall no anzahl nombre numero número antal aantal liczba broj".split())
_JOINED_BY = frozenset("in at on for of to from with by per and or im am an auf für fuer von mit und de du des en au aux à a pour par avec et del della "
                       "di da con e y para por i och og med på til van voor met w na z dla do u "
                       "za sa в на для с и".split())
_COUNTED = frozenset("total altogether overall all gesamt insgesamt totale totaal totalt razem łącznie ukupno укупно всего in au".split())
_OUTSIDE = frozenset(
    "outside external externally exterior overall außen extérieur exterior esterno buiten utvändigt utvendig udvendig zewnątrz спаружи снаружи".split())
# What a word speaks of, and the words of a field's name that ask for it: "640 cm wide" is no length.
_SIDES = [(frozenset(a.split()), frozenset(b.split())) for a, b in (
    ("long lang largo lungo longueur länge lengte", "length long loa länge longueur"),
    ("wide across breit ancho largeur breite breedte broad", "width wide beam breadth breite largeur"),
    ("high tall hoch hauteur höhe alto hoogte", "height high tall höhe hauteur"),
    ("deep tief profondeur tiefe diep", "depth deep draught draft tiefe profondeur"),
    ("thick dick", "thickness thick"), ("diameter durchmesser", "diameter"), ("old alt", "age"),
    ("people persons guests personen personnes personas persone osób человек", "capacity people persons guests visitors"),
    ("p pp s pages seiten", "pages"), ("stars sterne étoiles estrellas stelle", "rating score stars"))]


def _same(a: str, b: str) -> bool:
    """One word in the singular and the plural, where only the ending differs: cabin and cabins."""
    a, b = sorted(("".join(c for c in unicodedata.normalize("NFKD", w) if not unicodedata.combining(c)) for w in (a, b)), key=len)
    return a == b or len(a) >= 3 and b.startswith(a) and (b[len(a):] in ("s", "es") or b[len(a):] == "n" and a.endswith("e"))


# "85 kg net" fills a field for a weight whose name says nothing else of it, and "gross" only one that says so.
_NET, _GROSS = frozenset("net nett netto нетто".split()), frozenset("gross brutto lordo bruto брутто".split())
_A_WEIGHT = frozenset("weight gewicht mass masse poids peso vikt vaegt vekt waga tezina".split())
# "4 bedrooms (one on the ground floor)": a bracket that says of some of them where they are or what kind, and nothing else.
_SOME_OF_THEM = {w: n for n, words in enumerate(("one ein eine eins einer eines un une uno una een en ett jeden jedna",
                                                 "two zwei deux dos due twee två to dwa dwie",
                                                 "three drei trois tres tre drie trzy", "four vier quatre cuatro quattro fyra fire cztery"), 1)
                 for w in words.split()}
_ROOM_WORDS = frozenset("""
    on in at the floor ground first second third top upper lower level basement attic loft downstairs upstairs en suite ensuite double single twin
    im am erdgeschoss obergeschoss dachgeschoss untergeschoss keller ersten zweiten stock etage unten oben doppelzimmer einzelzimmer
    au à la rez de chaussée premier étage sous sol double simple bas haut
    planta baja primera arriba abajo piano terra primo secondo
""".split())
_ITS_ROOMS = re.compile(r"\s*[^\W\d_]+(?: [^\W\d_]+)?\s*(\(([^\W\d_]+)((?:[ -][^\W\d_]+)+)\))\.?")
_IS_A_ROOM = frozenset("bedroom bedrooms bathroom bathrooms room rooms shower showers toilet toilets schlafzimmer badezimmer zimmer chambre chambres "
                       "habitación habitaciones dormitorio dormitorios camera camere".split())


def _without_its_rooms(after: str, n: str) -> str:
    """The words after a number of rooms, without a bracket that says where one of them is or what kind it is."""
    m = _ITS_ROOMS.fullmatch(after.casefold())
    if not m or not set(_words(after[:m.start(1)])) & _IS_A_ROOM or not n.isdecimal() or not _SOME_OF_THEM.get(m[2], 99) < int(n):
        return after
    return after[:m.start(1)] if set(_words(m[3])) <= _ROOM_WORDS else after


def _of_the_weight(words: list[str], own: list[str], labels: tuple[str, ...]) -> frozenset[str]:
    """Net or gross, the word that says of a weight what the field asks for."""
    if set(own) - _A_WEIGHT - _NET - _GROSS - _ASKED.keys() - _LAST_ONLY.keys() or not set(own) & (_A_WEIGHT | _NET | _GROSS):
        return frozenset()
    told = set(own).union(*map(_words, labels))
    return (_NET if not told & _GROSS else _GROSS if not told & _NET else frozenset()) if len(words) == 1 else frozenset()


def _noun(field: str) -> str:
    """The word of a field's name that says what is counted or measured, or "" when that is not plain. With a word such as "in" or "of" it is
    the one before it (``students_in_class``); else the last one, if it is a measure or a plural after a word that is none (``guest_rooms``).
    Italian and French put it first (``camere_hotel``), so such a name has none. A unit and a word for a count are left out."""
    words = field.casefold().split("_")
    while len(words) > 1 and words[0] in _NO_NOUN | _JOINED_BY:
        words = words[1:]
    words = words[:next((i for i, w in enumerate(words) if i and w in _JOINED_BY), len(words))]
    while len(words) > 1 and (words[-1] in _NO_NOUN or words[-1] in _ASKED or words[-1] in _LAST_ONLY):
        words = words[:-1]
    if len(words) == 1 or words[-1] in _MEASURED or words[-1] == "people" or words[-1].endswith("s") and not words[-2].endswith("s"):
        return words[-1]
    return ""


# Words that count people or places in general, beside a name or a label that asks for people taking part, for a group's size or for how many
# fit. The name or the label holds nothing else but a word such as "max", so "female riders" and "guest rooms" get none of them.
_PEOPLE = frozenset("people persons person pax pers personen personnes personas persone personer osób osoba osobe osoby os человек человека людей људи".split())
_TAKING_PART = frozenset("""
    participants riders passengers guests visitors attendees students pupils players walkers hikers runners swimmers climbers divers dancers
    teilnehmer teilnehmende teilnehmerinnen gäste gaeste fahrgäste schüler participantes partecipanti deelnemers deltagare deltagere deltakere
    uczestnicy uczestników uczestnikow učesnici učesnika ucesnika учесника участники участников
""".split())
_FITTING = frozenset("capacity kapazität kapazitaet capacité capacite capacidad capacità capacita capaciteit kapacitet kapasitet pojemność вместимость "
                     "капацитет".split())
_SEATS = frozenset("seats sitzplätze sitzplaetze asientos zitplaatsen sittplatser siddepladser sitteplasser".split())
_PLACES = frozenset("places spots plätze plaetze plazas posti plaatsen platser pladser plasser miejsc miejsca mesta места мест место".split())
_GROUP_SIZE = frozenset(frozenset(name.split("_")) for name in """
    group_size party_size team_size class_size gruppengröße gruppengroesse taille_groupe tamaño_grupo dimensione_gruppo groepsgrootte gruppstorlek
    gruppestørrelse wielkość_grupy veličina_grupe размер_группы
""".split())


def _names_things(field: str) -> bool:
    """Whether a field's own name counts things in a plural with "s" (``tables``), so that no label makes it a number of people or places."""
    noun = _noun(field)
    return noun.endswith("s") and noun not in _TAKING_PART | _PEOPLE | _PLACES | _SEATS


def _counting(field: str, labels: tuple[str, ...]) -> frozenset[str]:
    """The general words for people and places, and the words for people taking part, that count what a field's name or one of its labels asks."""
    out: frozenset[str] = frozenset()
    for name in (field.casefold().split("_"), *(map(_words, labels) if not _names_things(field) else ())):
        most, asks = bool({"max", "maximum"} & set(name)), frozenset(name) - _NO_NOUN - _JOINED_BY
        if asks in _GROUP_SIZE:
            out |= _PEOPLE | _TAKING_PART
        elif len(asks) == 1 and asks <= _TAKING_PART:
            out |= _PEOPLE | (_PLACES | _SEATS if most else frozenset())
        elif len(asks) == 1 and asks <= _FITTING:
            out |= _PEOPLE | _TAKING_PART | _PLACES | _SEATS
        elif len(asks) == 1 and asks <= _PLACES | _SEATS:
            out |= _PLACES | _SEATS
    return out


def _said_of(said: set[str], field: str, labels: tuple[str, ...]) -> set[str]:
    """The words of a remark that a field's name or its labels cover: the noun of one in the singular or the plural, so "12 guests" is no number
    of ``guest_rooms`` and "12 riders" one under "Max riders", and a name or a label of several words where the text has them all."""
    nouns = [n for n in (_noun(field), *(_noun("_".join(_words(label))) for label in labels if not _names_things(field))) if n]
    out = {w for w in said if any(_same(w, n) for n in nouns)}
    for name in (field.casefold().split("_"), *filter(None, map(_words, labels))):
        if all(any(_same(w, n) for w in said) for n in name):
            out |= {w for w in said if any(_same(w, n) for n in name)}
    return out


# "10 k" is ten kilometres where a name or a label asks for a distance and nothing else. Only the two lengths that
# races are called by: "45 k" may be what a car has driven, in thousands.
_A_DISTANCE = frozenset("distance distances distanz distancia distanza afstand avstånd avstand dystans udaljenost дистанция расстояние удаљеност".split())
_IN_K = re.compile(r"(5|10)\s?k", re.I)


def _in_km(field: str, text: str, labels: tuple[str, ...]) -> str:
    """The text with ``km`` for its short ``k``, where that can be nothing else."""
    if not (m := _IN_K.fullmatch(text)) or asked(field, labels) not in (None, "km", "m"):
        return text
    names = [set(name) - _NO_NOUN - {"km", "m"} for name in (field.casefold().split("_"), *map(_words, labels))]
    says = [name for name in names if name & _A_DISTANCE]
    return f"{m[1]} km" if says and all(name <= _A_DISTANCE for name in says) else text


# -- numbers -------------------------------------------------------------------------------------------------------------------------
_NUMBER = re.compile(r"[0-9](?:[0-9.,'’ ]*[0-9])?")
_WHOLE = re.compile(r"0|[1-9][0-9]*")
_GROUPED = re.compile(r"[1-9][0-9]{0,2}(?:([.,'’ ])[0-9]{3})(?:\1[0-9]{3})*")
_DECIMAL = re.compile(r"(0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:([.,'’ ])[0-9]{3})(?:\2[0-9]{3})*)([.,])([0-9]{1,9})")


def _spelt(text: str, kind: str, unit: bool) -> tuple[Fraction | None, bool, str]:
    """The one number ``text`` is, whether it is written whole, and why it is none. A mark before exactly three digits has two readings
    (``1,649`` is a thousand and more in one country, one and more in the next), so it is no number. In an ``int`` field a comma marks
    thousands there, as such a field holds no decimals. A space parts thousands only with a unit after them, as it also parts two numbers."""
    if _WHOLE.fullmatch(text):
        return Fraction(text), True, ""
    if m := _GROUPED.fullmatch(text):
        marks = sum(not c.isdigit() for c in text)
        if m[1] == " " and not unit:
            return None, True, SEVERAL
        if m[1] in ".," and marks == 1 and not (m[1] == "," and kind == "int"):
            return None, True, TWO_WAYS
        return Fraction(re.sub(r"\D", "", text)), True, ""
    if (m := _DECIMAL.fullmatch(text)) and m[2] != m[3]:
        if len(m[4]) == 3 and m[1] != "0" and not m[2]:
            return None, False, TWO_WAYS
        return Fraction(f"{re.sub(r'[^0-9]', '', m[1])}.{m[4]}"), False, ""
    return None, False, SEVERAL if re.search(r"[.,'’]? ", text) else "not one number"


# What a mark before three digits means on one page. A decimal counts as a sign only with a unit, as "rooms 4,5" is a list.
_BESIDE = r"\s?(?:km²?|[cm]?m[²2]?|kg|g|t|l|ml|ha|%|°C|ft|lbs?|mi|miles)(?![^\W\d_])"
_A_SUM = r"\s?(?:€|£|\$|eur|euros?|kr|zł|kč|ft|lei|лв|₽|руб)(?![^\W\d_])"
# Languages whose numbers have a point before the decimals. A page in any other is taken to write them with a comma.
_POINT_DECIMALS = frozenset("en zh ja ko he hi th ms ta bn ur ga cy mt sw".split())
_ONE_COMMA = re.compile(r"(?<![\w.,])([1-9][0-9]{0,2}),([0-9]{3})(?![0-9]|[.,][0-9])")
_ONE_GROUP = re.compile(r"(?<![\w.,])([1-9][0-9]{0,2})([.,])([0-9]{3})(?=\s?[^\W\d_])")


def groups_with(lang: str, shown: str, text: str) -> str:
    """The mark a page puts before each three digits of a whole number, or "" when that is not clear. Another number on it says so, with a
    unit and one or two decimals (``12,5 km`` leaves the point), as long as none has the other mark there. No language says it alone, and no
    price does. Only a length (``text``) is settled, no weight, area or volume: a shop's own number for 1¼ kg is ``1.250 kg`` in every country."""
    m = _ONE_GROUP.search(text)
    u = m and _UNIT_THERE.match(text[m.end():])
    if not u or _UNITS[_WRITTEN.get(u[1]) or _WRITTEN[u[1].casefold()]][0] != "length":
        return ""
    english = _main(lang) == "en"
    if not english and _decimals(",", shown, _BESIDE) and not _decimals(".", shown):
        return "."
    return "," if english and _decimals(".", shown, _BESIDE, _A_SUM) and not _decimals(",", shown) else ""


# What a point before three digits means in a euro price. Another euro price says it, with a comma and two decimals or with two points.
_EURO = r"(?:€|eur(?:os?)?(?![^\W\d_]))"
_EURO_DOT = re.compile(rf"(?:{_EURO}\s?)([1-9][0-9]{{0,2}})\.([0-9]{{3}})(?![0-9]|[.,][0-9])|(?<![\w.,])([1-9][0-9]{{0,2}})\.([0-9]{{3}})(?=\s?{_EURO})", re.I)
_SAYS_COMMA = r"(?:[0-9]{1,3}(?:\.[0-9]{3})+|[0-9]+),[0-9]{2}|[0-9]{1,3}(?:\.[0-9]{3}){2,}"
_EURO_COMMA = re.compile(rf"{_EURO}\s?(?:{_SAYS_COMMA})(?![0-9]|[.,][0-9])|(?<![\w.,])(?:{_SAYS_COMMA})\s?{_EURO}", re.I)
_EURO_THREE = re.compile(rf"{_EURO}\s?[0-9]+,[0-9]{{3}}(?![0-9])|(?<![\w.,])[0-9]+,[0-9]{{3}}\s?{_EURO}", re.I)
# A comma before three digits in a euro price, for a page in English.
_EURO_ONE_COMMA = re.compile(r"€\s?([1-9][0-9]{0,2}),([0-9]{3})(?![0-9]|[.,][0-9])|(?<![\w.,])([1-9][0-9]{0,2}),([0-9]{3})(?=\s?€)")
# Small units, whose prices have three decimals (1.649 € a litre).
_SMALL = r"(?:l|lt|ltr|lit(?:er|re|res|ro|ros|ri|r|ra)|kg|kilos?|kilogram(?:s|m|mes|mos?|y|i)?|g|gr?|ml|kwh|kw|m³|m3|cbm|min)"
_PER_SMALL = re.compile(rf"(?:/|(?<![^\W\d_])(?:per|pro|par|por|je|al|a|à|za|pr\.?|el|le|the)\s)\s?(?:100?0?\s?)?{_SMALL}(?![^\W\d_]|\s?/)|literpreis", re.I)
_SMALL_FIELD = re.compile(rf"(?:^|_){_SMALL}s?(?:_|$)", re.I)


def euros_ungrouped(lang: str, shown: str, field: str, text: str) -> str:
    """A text whose one number is a euro price with a point before its last three digits (``7.350 €``), without the point where the page
    shows that it marks thousands: another euro price there has a comma before its cents or two points (``12,50 €``, ``€ 1.250.000``). Else
    the text as it came, as ``1.649 €`` may be a litre of petrol: when a number there has a decimal point, a euro price has a comma before three digits,
    a price is for a litre, a kilo or the like. Under four euros it stays on any page: no list of words for fuel is ever complete. The language
    alone says nothing.

    On a page that declares English a comma there is taken out too (``€46,000``), with the € beside it, unless a number on the page has a
    comma for its decimals (``12,50``, ``€12,-``) or a euro price has a point for its thousands. The same limits hold."""
    english = _main(lang) == "en"
    m = (_EURO_ONE_COMMA if english else _EURO_DOT).search(text)
    if not m or len(_NUMBER.findall(text)) != 1 or "/" in text or _SMALL_FIELD.search(field) or _PER_SMALL.search(shown):
        return text
    if english:
        if (_decimals(",", shown) or _decimals(",", shown, _BESIDE, _A_SUM) or _EURO_COMMA.search(shown) or _EURO_DOT.search(shown)
                or re.search(r"[0-9],[-–—]", shown)):
            return text
    elif not _EURO_COMMA.search(shown) or _decimals(".", shown) or _EURO_THREE.search(shown):
        return text
    whole, rest = (m[1], m[2]) if m[1] else (m[3], m[4])
    if len(whole) == 1 and whole < "4":
        return text
    return text.replace(f"{whole}{',' if english else '.'}{rest}", whole + rest)


def comma_decimals(lang: str, shown: str) -> bool:
    """Whether a page writes decimals with a comma, by its numbers or by its language, so that ``3,418 m`` on it may be under four metres."""
    return _decimals(",", shown, _BESIDE, _A_SUM) or bool(lang.strip()) and _main(lang) not in _POINT_DECIMALS


def _main(lang: str) -> str:
    """The language without its country; South African English apart, as it writes decimals with a comma."""
    code = lang.strip().casefold().replace("_", "-")
    return code if code == "en-za" else code.partition("-")[0]


def _decimals(mark: str, shown: str, *beside: str) -> bool:
    """Whether a text has a number with ``mark`` before one or two decimals; with ``beside``, one that has such a unit after it."""
    n = rf"[0-9]+{re.escape(mark)}[0-9]{{1,2}}"
    if beside:
        before = rf"|[€£$]\s?{n}(?![0-9]|[.,][0-9])" if _A_SUM in beside else ""
        return bool(re.search(rf"(?<![\w.,]){n}(?:{'|'.join(beside)}){before}", shown, re.I))
    return bool(re.search(rf"(?<![0-9.,/:-]){n}(?![0-9]|[.,/:-][0-9])|(?<![0-9.,])0{re.escape(mark)}[0-9]", shown))


def ungrouped(text: str, mark: str) -> str:
    """A text whose one number is a whole one with one ``mark`` before its last three digits and a word after it, without the mark."""
    found = _NUMBER.findall(text)
    m = _ONE_GROUP.search(text) if len(found) == 1 and mark else None
    return f"{text[:m.start()]}{m[1]}{m[3]}{text[m.end():]}" if m and m[2] == mark else text


def doubted(text: str) -> str:
    """A text with a point for the comma of each number that has one before its last three digits, so that no field reads thousands there. A
    text that is only such a number gets a question mark instead, as ``1.649`` alone would be read by a ``float`` field."""
    bare = text.strip().removeprefix("-")
    if _NUMBER.fullmatch(bare):
        return f"{text.strip()} ?" if _ONE_COMMA.fullmatch(bare) else text
    return _ONE_COMMA.sub(r"\1.\2", text)


def _words(text: str) -> list[str]:
    return _WORD.findall(text.casefold())


def _plain(n: Fraction) -> float:
    """A converted number: exact when it ends within six decimals, else to six digits (100 km are 62.1371 miles)."""
    return float(n) if (n * 10 ** 6).denominator == 1 else float(f"{float(n):.6g}")


_RANGE = re.compile(r"([0-9][0-9.,'’]*)(\s*[^\W\d_]{1,12}(?:/h)?\.?)?(\s*[-–—]\s*|\s+(?:to|bis|à|a|al|tot|till|til|do|до)\s+)([0-9][0-9.,'’]*)(.*)")
_MOST, _LEAST = frozenset("max maximum maximal most highest upto".split()), frozenset("min minimum minimal least lowest".split())
_STEPS = {("h", "min"): 60, ("min", "sec"): 60, ("ft", "in"): 12, ("lb", "oz"): 16, ("kg", "g"): 1000, ("m", "cm"): 100}
_UNIT_THERE = re.compile(rf"\s?({_LONGEST_FIRST})(?![^\W\d_]|[²³]|/(?!\s?[0-9]))\.?", re.IGNORECASE)
_AND = re.compile(r"\s*(?:(?:and|und|et|y|e|en|og|och|i|и)\s+)?")


def _wants(name: str) -> str:
    """"most", "least" or "" for the name of a field or a label. "min" says it only in front, as it is also minutes (``duration_min``)."""
    said = _words(name.replace("_", " "))
    most, least = bool(_MOST & set(said)), bool((_LEAST - {"min"}) & set(said)) or said[:1] == ["min"]
    return "" if most == least else "most" if most else "least"


def _measure(s: str) -> tuple[Fraction, str, str] | None:
    """The number and the unit a text starts with, and what follows them."""
    if not (m := re.match(r"[0-9]+(?:[.,][0-9]+)?", s)) or not (u := _UNIT_THERE.match(s[m.end():])):
        return None
    unit = _WRITTEN.get(u[1]) or _WRITTEN.get(u[1].casefold())
    n = _spelt(m[0], "float", True)[0]
    return (n, unit, s[m.end():][u.end():]) if unit and n is not None else None


def _of_two(kind: str, field: str, s: str, labels: tuple[str, ...]) -> int | float | None:
    """The one of two numbers that the field's name or label asks for: an end of a range for "max" or "min", the unit it names where one
    size stands in two (``640 cm (21 ft)``), or the sum of one size said in two steps (``1 h 30 min``)."""
    if m := _RANGE.fullmatch(s):
        said = {_wants(label) for label in labels}
        end = _wants(field) or (said.pop() if len(said) == 1 else "")
        low, unit, dash, high, rest = m.groups()
        unit = (unit or "").strip()
        plain = not rest.strip() and (len(low) > 3 or len(high) > 3)   # a phone number
        if not end or plain or _A_YEAR.fullmatch(low) and _A_YEAR.fullmatch(high) or unit and unit.casefold() != rest.strip().casefold():
            return None
        rest = rest or " " + field.casefold().split("_")[-1]
        ends = [number(kind, field, n + rest, labels)[0] for n in (low, high)]
        return None if None in ends or ends[0] >= ends[1] else ends[end == "most"]
    want = asked(field, labels)
    if not want or not (one := _measure(s)):
        return None
    n, unit, rest = one
    if (m := re.match(r"\s*([(/=])\s*", rest)) and (two := _measure(rest[m.end():])):
        same = _converted(two[0], two[1], unit)
        if two[2].strip() != (")" if m[1] == "(" else "") or two[1] == unit or same is None or abs(same - n) > max(abs(n) * 3 / 100, unit in "cf"):
            return None
        total = n if unit == want else two[0] if two[1] == want else None
    elif (two := _measure(rest[_AND.match(rest).end():])) and not two[2].strip() and n.denominator == 1 and two[0] < _STEPS.get((unit, two[1]), 0):
        parts = _converted(n, unit, want), _converted(two[0], two[1], want)
        total = None if None in parts else sum(parts)
    else:
        return None
    if total is None or kind == "int" and total.denominator != 1:
        return None
    return int(total) if kind == "int" else _plain(total)


def number(kind: str, field: str, text: str, labels: tuple[str, ...] = ()) -> tuple[int | float | None, str]:
    """The one number a text gives the field (``_number``). What that leaves out is read again in the unit that the labels ask for by
    themselves, when the text has a unit: "9 wks" under "Weeks"."""
    value, why = _number(kind, field, text, labels)
    m = _NUMBER.search(text) if value is None and asked(field, labels) is None else None
    if m and (unit := _unit_of_labels(labels)) and _UNIT_THERE.match(text[m.end():]):
        again, _ = _number(kind, field, text, (*labels, f"({unit})"))
        return (again, "") if again is not None else (None, why)
    return value, why


def _number(kind: str, field: str, text: str, labels: tuple[str, ...]) -> tuple[int | float | None, str]:
    """The one number a text gives an ``int`` or ``float`` field and "", or None and why. Before it may stand the field's own words and a
    word for "at most" where they ask for that; after it a unit, or a remark that does not change it."""
    s = _in_km(field, " ".join(text.split()).replace("−", "-"), labels)
    own = field.casefold().split("_")
    if len(s) > LONGEST or _PRICES & set(own) or not (m := _NUMBER.search(s)) or m[0] == s:
        return None, ""
    if (value := _of_two(kind, field, s, labels)) is not None:
        return value, ""
    lead, rest = s[:m.start()], s[m.end():]
    minus = lead == "-"
    grown = set(own) | (_AT_MOST if {"max", "maximum", "most", "limit"} & set(own) else set())
    grown |= _AT_LEAST if {"min", "minimum", "least"} & set(own) else set()
    if not minus and (re.search(r"[^\s.:(\w'’]|[\w.]$", lead) or any(w not in grown for w in _words(lead))):
        return None, ""

    unit, after = None, rest
    if u := _AFTER.match(rest):
        name = u[1] if u[1] in _WRITTEN else u[1].casefold()
        if name not in _WRITTEN or name == "in" and _IN_STOCK.match(rest[u.end():]):
            name = ""
        unit, after = _WRITTEN.get(name), rest[u.end():] if name else rest
    if any(c.isnumeric() for c in lead + after):
        return None, SEVERAL if any(c.isdigit() for c in after) else ""
    if re.match(r"[^\W\d_]", after) or re.match(r"\.\s*\w|-[^\W\d_]{0,2}(?![^\W\d_])|\s*[-–—]\s*$", after) or re.search(r"[/+*×%@#&=<>°?~≈]|://|www\.", after):
        return None, ""
    if any(unicodedata.category(c) == "Sc" for c in s):
        return None, ""
    after = _without_its_rooms(after, m[0])
    said = _words(after)
    if unit and _UNITS[unit][0] == "mass" and set(said) <= _of_the_weight(said, own, labels):
        said, after = [], ""
    if set(said) & (_CHANGES | MONTHS.keys()) - grown:
        return None, ""
    a_year = bool(_YEARS & set(own))
    if a_year:
        about = grown.union(*map(_words, labels))
    else:
        about = _said_of({*said, *_words(lead)}, field, labels) | (grown - set(own))
        if any(w in own and w not in about | _AT_MOST | _AT_LEAST for w in _words(lead)):
            return None, ANOTHER
    known = _COUNTED | _OUTSIDE | frozenset().union(*(words for words, asks in _SIDES if _noun(field) in asks)) | _counting(field, labels)
    if any(w not in known and not any(_same(w, o) for o in about) for w in said):
        return None, ANOTHER
    if unit is None and lead.strip() and not lead.rstrip().endswith(":") and not minus and not a_year and any(
            w in own and not w.endswith("s") and own != [w] * (w in _GRADES) and w not in _MEASURED and w not in _AT_MOST | _AT_LEAST for w in _words(lead)):
        return None, ANOTHER   # "Module 7" is the seventh, not seven of them

    n, whole, why = _spelt(m[0], kind, unit is not None)
    if n is None:
        return None, why
    want = asked(field, labels)
    if a_year:
        ok = unit is None and _A_YEAR.fullmatch(m[0]) and not minus
        return (int(n), "") if ok and want is None else (None, "")
    if unit is None:
        digits = len(m[0])
        if want == _CONTRADICTS or want and re.match(r"\s?-?\w", after):
            return None, OTHER_UNIT
        if m[0].isdigit() and (digits > 6 or after and _A_YEAR.fullmatch(m[0])):   # a phone or an order number, a year
            return None, ""
    elif want is None:
        kinds = frozenset().union(*(_MEASURED.get(p, frozenset()) for p in own))
        of = _HORSES.get(_UNITS[unit][0], _UNITS[unit][0])
        if of not in kinds or of in ("time", "months") and not (unit == "year" and "age" in own):   # "2 weeks" as 2 says nothing
            return None, OTHER_UNIT
    elif want == _CONTRADICTS or (n := _converted(-n if minus else n, unit, want)) is None:
        return None, OTHER_UNIT
    else:
        minus = False
    n = -n if minus else n
    if kind == "int":
        if n.denominator != 1 or not whole and (unit == want or want is None):
            return None, NOT_WHOLE
        return (int(n), "") if abs(n) <= 2 ** 53 else (None, "")
    return (_plain(n), "") if abs(n) <= 10 ** 18 else (None, "")


# -- yes or no -----------------------------------------------------------------------------------------------------------------------
_YES = frozenset("yes ja oui sí si sì tak da да".split())
_NO = frozenset("no nein non nee nej nei nie ne não нет не".split())
_ANSWER = re.compile(r"([^\W\d_]+)(?:\s*[.!]?$|\s*[,;:.!(]|\s+[-–—]\s)")
# A remark with one of these makes the answer depend on something, or takes it back.
_IF = _CHANGES - _YES - frozenset("en na i a o e u y m k c um ni ti ca of at и о на".split()) | _NO | frozenset("""
    but if only when unless until though however except request requested arrangement arranged appointment ask enquire inquire depends depending subject
    sometimes occasionally usually mostly partly partially partial limited limit restricted some certain selected few small extra additional charge fee fees
    closed broken defective unusable defekt kaputt geschlossen gesperrt fermé fermée hors service cassé cerrado averiado roto chiuso guasto rotto
    gesloten kapot stängt trasig lukket ødelagt defekte zamknięte zepsute zatvoreno pokvareno закрыто сломано не_работает затворено покварено
    paid payant payante payantes pago платно platno surcharge deposit permission approval agreement prior notice advance with for by during while
    seasonal seasonally summer winter spring autumn
    weekends weekdays weekend soon planned future yet still anymore currently temporarily once first outside outdoors own please contact see check
    aber wenn falls nur sofern jedoch außer anfrage absprache vereinbarung rücksprache bedingt teilweise manchmal eingeschränkt begrenzt kleine gegen
    aufpreis gebühr mit für bei während sommer winter frühling herbst bald noch derzeit
    mais seulement uniquement demande accord selon parfois partiellement limité sous réserve condition conditions supplément avec pour pendant été hiver bientôt
    pero solo sólo petición consultar según veces parcialmente limitado con para durante verano invierno suplemento pronto cuando
    ma se soltanto richiesta secondo talvolta parzialmente per estate supplemento presto quando
    maar als alleen aanvraag overleg soms gedeeltelijk beperkt met tijdens zomer toeslag
    men om bara endast begäran förfrågan ibland delvis begränsat med för sommar vinter mot avgift hvis kun forespørsel forespørsel aftale avtale noen
    nogle gange begrænset begrenset sommer gebyr tillæg tillegg
    ale jeśli jeżeli tylko życzenie uzgodnieniu czasem częściowo ograniczone latem zimą dopłatą opłatą dla podczas z
    ali ako samo zahtev dogovor dogovoru ponekad delimično ograničeno leti zimi doplatu uz sa za
    но если только запросу запрос договорённости договоренности иногда частично ограничено летом зимой доплату с со при для кроме
    али ако само захтев договору понекад делимично лети зими уз са
""".split())
DEPENDS = "a yes or no with a condition, or with more than it says"


def answer(text: str) -> tuple[bool | None, str]:
    """True or False for a text that starts with a yes or a no and "", or None and why. The word stands alone or ends there with a mark
    ("Yes, on the ground floor"), so "No charge" is no "no"; the remark after it holds no condition, no number and no other yes or no."""
    s = " ".join(unicodedata.normalize("NFC", text).casefold().split())
    m = _ANSWER.match(s) if len(s) <= LONGEST else None
    if not m or m[1] not in _YES | _NO:
        return None, ""
    rest = s[m.end(1):]
    if set(_words(rest)) & (_IF | _YES) or any(c.isnumeric() or unicodedata.category(c) == "Sc" for c in rest) or re.search(r"[?*/+%@]", rest):
        return None, DEPENDS
    return m[1] in _YES, ""


# -- words of meaning, for a yes or no (``yesno``) and for what is no place (``parts``) -------------------------------------------------
# kind: (what says yes, what says no). Phrases are separated by "|".
SAYS = {kind: tuple(frozenset(p.strip() for p in side.split("|")) for side in pair) for kind, pair in {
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
NONE = frozenset("none|keine|keiner|keines|aucun|aucune|ninguno|ninguna|nessuno|nessuna|geen|ingen|inga|brak|nema|отсутствует|нема".split("|"))
