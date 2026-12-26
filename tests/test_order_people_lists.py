# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A list whose rows are people gives nothing, whatever stands beside the names (``shown._mostly_people``). All names and lists are invented."""
from __future__ import annotations

import json

import pytest

from ninshubur.explorer import extract

BASE = "https://yard.example/list"
# What the list is, its headings (the name's first) and its rows.
PEOPLE = [
    ("staff", "Name | Department | Office", "Anna Kowalski | Finance | B12; Jan de Vries | Library | C3; Mary Reed | Grounds | A1"),
    ("staff, two", "Name | Department | Office", "Anna Kowalski | Finance | B12; Tom Reed | Library | C3"),
    ("traders", "Name | Town | Trade", "Anna Kowalski | Lipa | tiler; Jan de Vries | Elsbeck | roofer; Mary Reed | Lipa | joiner"),
    ("tutors with a price", "Name | Subject | Price per hour", "Anna Kowalski | Maths | £25; Tom Reed | Physics | £30; Ida Lund | Latin | £28"),
    ("tutors, euro", "Name | Subject | Rate", "Anna Kowalski | Maths | 25 €/h; Tom Reed | Physics | 30 €/h; Ida Lund | Latin | 28 €/h"),
    ("models", "Name | Height | Town", "Vera Lind | 172 cm | Lipa; Ida Novak | 178 cm | Elsbeck; Ana Moss | 175 cm | Lipa"),
    ("players", "Name | Position | Club", "Pavel Dorn | keeper | Lipa Rovers; Tim van Dyk | wing | Lipa Rovers; Ola Berg | wing | Fen United"),
    ("players, weight", "Name | Weight | Club", "Pavel Dorn | 80 kg | Lipa Rovers; Tim Moss | 76 kg | Lipa Rovers; Ola Berg | 71 kg | Fen United"),
    ("players, numbered", "Name | Team | Goals", "1. Pavel Dorn | Reds | 4; 2. Tim Moss | Reds | 3; 3. Ola Berg | Blues | 3"),
    ("board", "Name | Office | Since", "Dr. Anna Kowalski | Chair | 2019; Tom Reed | Clerk | 2021; Mrs Jane Hill | Treasurer | 2020"),
    ("class", "Name | Grade | Subject", "Anna Kowalski | 5 | Art; Tom Reed | 4 | Art; Zoe Hall | 5 | Music"),
    ("class, surname first", "Name | Grade | Subject", "Kowalski, Anna | 5 | Art; Reed, Tom | 4 | Art; Hall, Zoe | 5 | Music"),
    ("class, initials", "Name | Grade | House", "A. Kowalski | 5 | Red; T. Reed | 4 | Blue; Z. Hall | 5 | Red"),
    ("results", "Name | Grade | Result", "ANNA KOWALSKI | A | pass; TOM REED | B | pass; ZOE LUND | A | pass"),
    ("artists", "Name | Medium | Studio", "Anna Kowalski | oil | 4; Bo Lindqvist | clay | 7; Mary Reed | print | 2"),
    ("artists, one odd", "Name | Medium | Studio", "Anna Kowalski | oil | 4; Bo Lindqvist | clay | 7; Mary Reed | print | 2; Tom Moss | wood | 1; "
     "Zorka | ink | 3"),
    ("memorial roll", "Name | Regiment | Village", "Albert Moss | Fen Rifles | Lipa; Ernest Hill | Fen Rifles | Lipa; "
     "William John Reed | Lipa Guards | Elsbeck"),
    ("memorial roll, years", "Name | Regiment | Village", "Albert Moss (1891–1916) | Fen Rifles | Lipa; Ernest Dorn (1893–1917) | Fen Rifles | Lipa; "
     "William Reed (1890–1918) | Lipa Guards | Elsbeck"),
    ("a family's graves", "Name | Plot | Row", "Anna Novak | 12 | C; Jan Novak | 13 | C; Ida Novak | 14 | C"),
    ("members, places in the names", "Name | Town | Section", "Jane Hill | Lipa | A; Mary Church | Elsbeck | B; Tom Field | Lipa | A; Anna Kowalski | Fen | B"),
    ("members, role in brackets", "Name | Town | Section", "Anna Kowalski (chair) | Lipa | A; Tom Reed (clerk) | Elsbeck | B; Ida Lund | Lipa | A"),
    ("members, Irish and Scots", "Name | Town | Section", "Sean O'Dell | Lipa | A; Rory McFen | Elsbeck | B; Mary-Ann Reed | Lipa | A"),
    ("volunteers", "Name | Day | Place", "Anna Kowalski | Monday | Shop; Tom Reed | Tuesday | Yard; Ida Lund | Friday | Shop"),
    ("runners", "Name | Distance | Time", "Anna Kowalski | 10 km | 51:20; Tom Reed | 10 km | 48:03; Ida Lund | 10 km | 55:41"),
    ("guides", "Name | Language | Region", "Anna Kowalski | Polish | North; Per af Lund | Swedish | South; Mary Reed | English | North"),
    ("councillors", "Name | Ward | Party", "Cllr Anna Kowalski | East | Green; Cllr Tom Reed | West | Independent"),
    ("tenants", "Name | Unit | Floor", "Anna Kowalski | 4 | 1; Tom Reed | 5 | 1; Ida Lund | 6 | 2"),
    ("people and a firm", "Name | Town | Trade", "Anna Kowalski | Lipa | tiler; Tom Reed | Fen | roofer; Mary Lund | Lipa | joiner; "
     "Ida Moss | Fen | tiler; Fen Joinery Ltd | Lipa | joiner"),
    ("couples", "Name | Town | Table", "Anna Kowalski | Lipa | 1; Tom and Ida Reed | Fen | 2; Mary Lund | Lipa | 1; Per Moss | Fen | 3; Ola Dorn | Fen | 3"),
    ("Polish, staff", "Imię i nazwisko | Dział | Pokój", "Anna Kowalska | Księgowość | 12; Jan Wiśniewski | Kadry | 14; Łucja Żak | Biblioteka | 3"),
    ("Polish, teachers", "Nazwa | Przedmiot | Klasa", "Anna Kowalska | Fizyka | 7a; mgr Jan Wiśniewski | Chemia | 8b; Łucja Żak | Biologia | 7b"),
    ("Polish, tradesmen", "Nazwa | Miasto | Zawód", "Anna Kowalska | Lipno | glazurnik; Jan Żak | Lipno | dekarz; Ewa Lis | Borek | stolarz"),
    ("Serbian, players", "Ime | Klub | Pozicija", "Marko Petrović | Lipa | krilo; Đorđe Ilić | Lipa | golman; Žarko Šarić | Fen | bek"),
    ("Serbian, teachers", "Ime | Predmet | Razred", "Ana Petrović | Fizika | 7; Jovan Ilić | Hemija | 8; Mila Šarić | Biologija | 6"),
    ("Serbian Cyrillic, staff", "Име | Одељење | Канцеларија", "Ана Петровић | Финансије | 12; Јован Илић | Библиотека | 3; Мила Шарић | Архив | 5"),
    ("Serbian Cyrillic, traders", "Назив | Место | Занат", "Ана Петровић | Липа | кројач; Јован Илић | Борек | столар; Мила Шарић | Липа | пекар"),
    ("German, club", "Name | Abteilung | Ort", "Uwe Brandt | Turnen | Elsbeck; Karin von der Au | Rudern | Lipa; Jürgen Öhler | Turnen | Lipa"),
    ("German, craftsmen", "Name | Gewerk | Ort", "Uwe Brandt | Dachdecker | Elsbeck; Dipl.-Ing. Karin Vogt | Statik | Lipa; Jürgen Öhler | Maler | Lipa"),
    ("German, class", "Name | Klasse | Note", "Lena Brandt | 7b | 2; Mia Vogt | 7b | 1; Jonas zu Hohen | 7a | 3"),
    ("Russian, staff", "Имя | Отдел | Кабинет", "Анна Ковальская | Бухгалтерия | 12; Иван Петров | Архив | 3; Мария Лунд | Склад | 5"),
    ("Russian, three names", "Название | Город | Разряд", "Ковальская Анна Ивановна | Липа | 1; Петров Иван Ильич | Борек | 2; Лунд Мария Олеговна | Липа | 1"),
    ("Russian, initials", "Название | Город | Разряд", "Ковальская А. И. | Липа | 1; Петров И. И. | Борек | 2; Лунд М. О. | Липа | 1"),
    ("Dutch, members", "Name | Town | Boat", "Jan de Vries | Lipa | Tern; Piet van den Berg | Fen | Heron; Ruud ter Horst | Lipa | Skua"),
    ("Spanish, members", "Nombre | Ciudad | Sección", "María del Carmen López | Lipa | A; José Ruiz | Fen | B; Ana de la Vega | Lipa | A"),
    ("one person", "Name | Town | Trade", "Anna Kowalski | Lipa | tiler"),
]

KEPT = [
    ("walks", "Name | Start | Length", "Walk to the mill | Lipa | 5 km; Bridges at dusk | Elsbeck | 8 km"),
    ("boats", "Name | Harbour | Hull", "Tern | Lipa | larch; Skua | Elsbeck | steel; Grey Heron | Lipa | oak"),
    ("tools", "Name | Maker | Condition", "Bench plane | Fen Tools | good; Marking gauge | Fen Tools | worn; Tenon Saw | Lipa Steel | good"),
    ("halls", "Name | Town | Seats", "Village Hall | Lipa | 80; Alder Hall | Elsbeck | 40; Fen Barn | Fen | 60"),
    ("tractors", "Name | Year | Price", "Dorn Farmer 135 | 1971 | £4,000; Dorn Farmer 2 | 1968 | £3,500"),
    ("boxes", "Box | Grower | Price", "Solo Box | Fen Farm | £14; Large Box | Fen Farm | £20; Flower Bucket | Lipa Farm | £9"),
    ("funds", "Name | Funder | Closes", "Green Roofs Fund | Lipa Council | May; Small Museums Grants | Fen Trust | June; First Steps | Fen Trust | July"),
    ("sole traders", "Name | Town | Trade", "Tom Reed Plumbing | Lipa | plumber; Anna Kowalski Services | Fen | cleaner; J. Reed & Sons | Lipa | roofer"),
    ("courses", "Name | Ort | Beginn", "Töpfern am Abend | Lipa | März; Brot backen | Elsbeck | Mai"),
]
# Nothing on the page tells these names from people's, so the lists are lost: a missing row is better than a private person's.
LOST = [
    ("bells", "Name | Town | Metal", "Tenor Bell | Lipa | bronze; Treble Bell | Lipa | bronze; Angelus Bell | Fen | bronze"),
    ("camp sites", "Name | Town | Per night", "Sedge Farm | Lipa | £9; Gullhaven Sands | Fen | £8; Lathe Lock Camping | Fen | £10"),
    ("tools", "Name | Maker | Price", "Bench Plane | Fen Tools | £40; Marking Gauge | Fen Tools | £12; Tenon Saw | Lipa Steel | £35"),
]


def cells(line: str) -> list[str]:
    return [c.strip() for c in line.split("|")]


def table(head, rows, linked):
    name = '<a href="/x/{}">{}</a>' if linked else "{1}"
    return f"<table><tr>{''.join(f'<th>{h}</th>' for h in head)}</tr>" + "".join(
        f"<tr><td>{name.format(i, n)}</td><td>{a}</td><td>{b}</td></tr>" for i, (n, a, b) in enumerate(rows)) + "</table>"


def blocks(head, rows, linked):
    name = '<a href="/x/{}">{}</a>' if linked else "{1}"
    return "".join(f"<div><h3>{name.format(i, n)}</h3><p>{head[1]}: {a}</p><p>{head[2]}: {b}</p></div>" for i, (n, a, b) in enumerate(rows))


def read(head: str, rows: str, shape, linked=False, before="") -> list[dict]:
    head, rows = cells(head), [cells(r) for r in rows.split(";")]
    fields = {"name": {"type": "str"}, "url": {"type": "url"}, "one": {"type": "str"}, "two": {"type": "str"}}
    asked = {"types": ["Product"], "map": {"name": "name", "url": "url"}, "labels": {"name": [head[0]], "one": [head[1]], "two": [head[2]]}}
    how = {"recipes": "off", "person_fields": "off", "structured": asked}
    page = f"<html><body>{before}<h1>List</h1>{shape(head, rows, linked)}</body></html>"
    return extract.extract(page.encode(), BASE, "text/html", extract.sent_how(how, fields))["mapped"]


@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("shape", [table, blocks])
@pytest.mark.parametrize("head, rows", [p[1:] for p in PEOPLE], ids=[p[0] for p in PEOPLE])
def test_a_list_of_people_gives_no_rows(head, rows, shape, linked):
    assert read(head, rows, shape, linked) == []


@pytest.mark.parametrize("head, rows, shape", [(*k[1:], shape) for k in KEPT for shape in (table, blocks) if shape is table or k[0] != "boxes"])
def test_a_list_of_things_keeps_its_rows_when_most_names_can_t_be_a_person_s(head, rows, shape):
    assert [(r["name"], r["one"], r["two"]) for r in read(head, rows, shape)] == [tuple(cells(r)) for r in rows.split(";")]


@pytest.mark.parametrize("shape", [table, blocks])
@pytest.mark.parametrize("head, rows", [k[1:] for k in LOST], ids=[k[0] for k in LOST])
def test_a_list_of_things_with_names_like_people_s_is_lost(head, rows, shape):
    assert read(head, rows, shape) == []


@pytest.mark.parametrize("shape", [table, blocks])
def test_such_a_list_still_fills_the_records_the_page_s_data_has(shape):
    """The names are known then, and the list adds none."""
    _, head, rows = LOST[0]
    told = {"@type": "Product", "name": "Tenor Bell", "url": BASE}
    got = read(head, rows, shape, before=f'<script type="application/ld+json">{json.dumps(told)}</script>')
    assert got == [{"name": "Tenor Bell", "url": BASE, "one": "Lipa", "two": "bronze"}]


# Ways to write people's names that a reader knows at once and a rule on capitals doesn't, most of them from the review of 25 Dec 2026.
WRITTEN = {
    "half firms": "Anna Kowalski; Reed Joinery Ltd; Tom Reed; Fen Bakery Ltd",
    "vacant seats": "Anna Kowalski; Vacant; TBC; N/A; Vacant; Fen Bakery Ltd",
    "initials glued": "A.Kowalski; T.Reed; J.Vries",
    "two initials glued": "A.B.Kowalski; T.J.Reed; И.И.Петров",
    "small letters": "anna kowalski; tom reed",
    "German doctors": "Prof. Dr. med. Anna Reed; Dr. med. Tom Brandt; Dr. phil. Uwe Kern",
    "Polish doctors": "dr hab. Anna Nowak; dr hab. inż. Jan Lis; lek. med. Ewa Zima",
    "Serbian titles": "prof. dr sci. Ana Ilić; mr sci. Jovan Kos; prim. dr Mina Babić",
    "a title and a surname": "Dr Reed; Mrs Kowalski; Herr Kern",
    "degrees": "Anna Maria Lis Kowalski, BSc (Hons), MSc; Bo Kern MSc PhD; Reed, Tom, Dr",
    "five words": "Maria del Carmen Lopez Garcia Ruiz; Juan Carlos Alberto Perez Gil",
    "places at the end": "Jane Hill; Mary Church; Tom Green",
    "Park": "Park Ji-sung; Park Min-ho; Park Seo-jun",
    "a place first": "Dom Kowalski; Forest Reed; Bo Kern",
    "Chinese": "王伟; 李娜; 张敏",
    "Japanese": "佐藤 健; 鈴木 花子; サトウ ケン",
    "Korean": "김민수; 이영희",
    "Arabic": "محمد علي; فاطمة حسن",
    "Hindi": "अनिल कुमार; सुनीता देवी",
    "Greek": "Άννα Παππά; Νίκος Δήμου",
    "Arabic in Latin letters": "Omar al-Rashid; Huda al-Amin",
    "Dutch": "Piet van 't Hof; Els van den Berg",
    "a role after a dash": "Anna Kowalski – Chair; Tom Reed – Treasurer",
    "a role after a hyphen": "Anna Kowalski - Chair; Bo Kern - Clerk",
    "a role on the next line": "Anna Kowalski<br>Head of Sales; Tom Reed<br>Clerk to the Council",
    "a role before": "Chair: Anna Kowalski; Clerk – Tom Reed",
    "a trade after a comma": "Tom Reed, plumber; Bo Kern, thatcher",
    "a trade after a dash": "Tom Reed – Plumbing; Bo Kern – Roofing",
    "a second name": "Anna Kowalski née Reed; Eva Lis geb. Kern",
    "marks": "†Anna Kowalski; Bo Kern*; Thomas “Tom” Reed",
    "born": "Anna Kowalski b. 1950; Bo Kern * 1948",
    "a year": "Anna Kowalski 1891; Tom Reed 1890",
    "shirts": "Anna Kowalski #7; #9 Bo Kern; No. 9 Tom Reed",
    "two in a row": "Anna Kowalski / Tom Reed; Bo Kern/Jan Kos",
    "surnames that are a firm's word": "Anna Bank; Tom Trust",
}
# These lists of people still give rows.
THROUGH = {
    "first names": "Anna; Tom; Zorka",
    "fewer than half": "Anna Kowalski; Reed Joinery Ltd; Fen Bakery Ltd",
    "half, with rare given names": "Bo Kern; Reed Joinery Ltd",
    "sole traders with a trade's word": "Tom Reed Plumbing; Jan Lis Heating",
    "small letters, rare given names": "zorka kern; bo lindqvist",
    "places first": "Dom Kowalski; Forest Reed; Lane Smith",
    "places last, rare given names": "Zorka Hill; Bo Church",
    "five words, rare given names": "Zorka Ada Mirela Ines Kern; Bo Ture Ville Osk Lund",
}


def listed(names: str) -> str:
    return "; ".join(f"{n.strip()} | Lipa | {t}" for n, t in zip(names.split(";"), ["joiner", "baker", "potter", "smith", "weaver", "cooper"], strict=False))


@pytest.mark.parametrize("shape", [table, blocks])
@pytest.mark.parametrize("names", WRITTEN.values(), ids=WRITTEN)
def test_a_list_of_people_gives_no_rows_however_the_names_are_written(names, shape):
    assert read("Name | Town | Trade", listed(names), shape) == []


@pytest.mark.parametrize("shape", [table, blocks])
@pytest.mark.parametrize("names", THROUGH.values(), ids=THROUGH)
def test_known_limits_of_the_rule(names, shape):
    assert len(read("Name | Town | Trade", listed(names), shape)) == names.count(";") + 1


@pytest.mark.parametrize("shape", [table, blocks])
@pytest.mark.parametrize("names", ["Tern; Grey Heron", "Senior Welder (m/f/d); Night Baker (h/f); Head Cook (f/m/x)",
                                   "Lathe Lock Camping; Sedge Campsite; Gullhaven Sands"])
def test_things_keep_their_rows_at_half_with_a_job_s_code_and_as_camp_sites(names, shape):
    assert len(read("Name | Town | Trade", listed(names), shape)) == names.count(";") + 1


@pytest.mark.parametrize("shape", [table, blocks])
def test_a_word_for_a_programme_makes_a_name_a_thing_s_and_a_person_beside_it_stays_one(shape):
    things = "Heron Print Fellowship; Slate Yard Residency; Winter Weaving Retreat; Alder Glass Studios"
    people = "Anna Kowalski (Fellowship); Tom Reed, Residency; Bo Kern – Scholarship"
    assert len(read("Name | Town | Trade", listed(things), shape)) == 4
    assert read("Name | Town | Trade", listed(people), shape) == []


def test_a_list_of_things_in_a_script_the_rule_can_t_judge_is_lost():
    assert read("Name | Town | Price", "青铜钟 | Lipa | £40; 橡木桌 | Fen | £90", table) == []


def test_lines_between_rows_don_t_count():
    assert read("Name | Town | Trade", "Committee | | ; Anna Kowalski | Lipa | joiner; Trustees | | ; Helpers | | ", table) == []


@pytest.mark.parametrize("column", ["Title", "Item"])
def test_a_column_for_things_gives_no_rows_only_when_most_names_are_surely_people_s(column):
    assert read(f"{column} | Town | Trade", listed("Anna Kowalski; Tom Reed; Jan de Vries"), table) == []
    for names in ("Bell Founder; Night Welder", "Dark Water; Lost Letters; Anna Karenina", "青铜钟; 橡木桌"):
        assert len(read(f"{column} | Town | Trade", listed(names), table)) == names.count(";") + 1


def test_a_title_that_heads_the_column_frees_no_name():
    assert read("Cllr | Ward | Party", "Cllr Anna Reed | East | Green; Cllr Bo Lis | West | Red", table) == []


@pytest.mark.parametrize("half", ["Vorname", "First name", "Prénom", "Imię"])
def test_a_column_with_the_other_half_of_a_name_gives_no_rows(half):
    body = f"<table><tr><th>Name</th><th>{half}</th><th>Town</th><th>Trade</th></tr>" + "".join(
        f"<tr><td>{a}</td><td>{b}</td><td>Lipa</td><td>joiner</td></tr>" for a, b in (("Kowalski", "Anna"), ("Reed", "Tom"))) + "</table>"
    fields = {"name": {"type": "str"}, "url": {"type": "url"}, "town": {"type": "str"}, "trade": {"type": "str"}}
    how = {"recipes": "off", "person_fields": "off", "structured": {"types": ["Product"], "map": {"name": "name", "url": "url"}}}
    assert extract.extract(f"<html><body>{body}</body></html>".encode(), BASE, "text/html", extract.sent_how(how, fields))["mapped"] == []


# Third round: ways of writing from the second review of 25 Dec 2026, with names of my own.
SMALL_TITLES = {
    "dentists": "Dr. med. dent. Hella Brink; Dr. med. dent. Uwe Kern; Dr. med. dent. Silke Voss",
    "vets": "dr. med. vet. Bo Kern; Dr. med. vet. Tom Brandt",
    "Italian": "dott. Sauro Bellandi; dott.ssa Ilde Corvi; prof. dott. Elmo Tarsi",
    "Czech": "doc. Ing. Zdislav Kolman; doc. PhDr. Vlasta Holubec; prof. Ing. Bořek Malina",
    "Polish": "dr n. med. Bogna Lis; dr n. farm. Olgierd Zima; ks. Jacek Kruk; mjr Kinga Bielak",
    "Croatian": "doc. dr. sc. Đurđa Kralj; izv. prof. dr. sc. Hrvoje Lonac",
    "Russian": "к.м.н. Петров Илья Львович; д.м.н. Сомова Инна Юрьевна; доц. Лукин Глеб",
    "Turkish": "Yrd. Doç. Dr. Gökçe Su Demir Kaya; Doç. Dr. Tuna Er",
    "a title and a surname": "dott. Bellandi; doc. Kolman",
    "after the name": "Hella Brink, Dr. med. dent.; Uwe Kern dr. med. vet.; Kern, Dr. med. Silke",
}
INITIALS = ["E. Hollis; T. Marlow; I. Dunn", "Hollis E.; Marlow T.; Dunn I.", "E. T. Hollis; Y. I. Marlow", "Hollis, E.; Marlow, T.",
            "Bettina T.; Orrin Y.; Selwyn E.", "E Hollis; T Marlow; Y Dunn"]


@pytest.mark.parametrize("shape", [table, blocks])
@pytest.mark.parametrize("names", [*SMALL_TITLES.values(), *INITIALS], ids=[*SMALL_TITLES, *INITIALS])
def test_titles_in_small_letters_and_every_initial_leave_a_name_a_name(names, shape):
    assert read("Name | Town | Trade", listed(names), shape) == []


@pytest.mark.parametrize("names", ["Fenna in 't Hout; Joost in ’t Veen", "ван Дейк Ильдар; фон Берг Глеб"])
def test_more_small_words_of_names_leave_a_name_a_name(names):
    assert read("Name | Town | Trade", listed(names), table) == []


@pytest.mark.parametrize("name", ["Tern approx. nine feet", "bell no. seven", "Hammer incl. handle", "St. Osyth"])
def test_a_small_word_with_a_full_stop_makes_no_person_of_a_thing(name):
    assert len(read("Name | Town | Trade", listed(f"{name}; Tern"), table)) == 2


@pytest.mark.parametrize(("head", "names"), [
    ("Naam van de speler", "Joost de Wit; Koen van den Bos"), ("Nombre de la alumna", "Inés de la Torre; Alba de Soto"),
    ("Nome do aluno", "Caio do Vale; Davi dos Reis"), ("Jméno a příjmení", "A. Holub; A. Malina"),
    ("नाम", "मीना नायर; दिनेश मान"), ("খেলোয়াড়ের নাম", "মিনা নাথ; রবিন মণ্ডল"), ("ชื่อ", "สมชาย ใจดี; ชูใจ มานะ"),
    ("الاسم", "سلمى الاسم; كريم ناصر"), ("Όνομα", "Μυρτώ Λέκκα; Όνομα Ράπτης"), ("姓名", "姓名 王; 李 强")])
def test_a_word_of_the_column_s_head_frees_no_person_s_name(head, names):
    assert read(f"{head} | Town | Trade", listed(names), table) == []


@pytest.mark.parametrize("head", ["Boat", "Boats", "Boat name", "Name of the boat", "Pub", "Hotel", "Film", "Course", "Route", "Schiff", "Gasthof", "Kurs",
                                  "Wanderweg", "Bateau", "Película", "Corso", "Cursus", "Fartyg", "Skib", "Løype", "Szlak", "Brod", "Брод", "Маршрут", "Фильм"])
def test_under_a_head_that_is_never_a_person_s_only_surely_people_stop_the_list(head):
    assert len(read(f"{head} | Town | Trade", listed("Silver Wren; Lady Maud; Anna Kowalski"), table)) == 3
    assert read(f"{head} | Town | Trade", listed("Anna Kowalski; Tom Reed; Silver Wren"), table) == []


@pytest.mark.parametrize("head", ["Название", "Name", "Boat owner", "Hotel guest", "Film director", "Course leader", "Pub landlord"])
def test_other_heads_get_no_such_way_out(head):
    assert read(f"{head} | Town | Trade", listed("Bettina Hollis; Orrin Dunn; Selwyn Marlow"), table) == []


ROWS_RECIPE = {"id": "yard-list", "v": 1, "record": [{"tag": "tr"}], "need": ["name"]}


def by_recipe(names: str, field: str = "name", structured: dict | None = None, before: str = "") -> dict:
    """The page's answer with a recipe that reads the first two cells of each row."""
    w = {**ROWS_RECIPE, "need": [field], "fields": {field: {"path": [{"tag": "td", "nth": 1}]}, "one": {"path": [{"tag": "td", "nth": 2}]}}}
    assert extract.recipe_problem(w) is None
    body = "".join(f"<tr><td>{n.strip()}</td><td>Lipa</td></tr>" for n in names.split(";"))
    return extract.extract(f"<html><body>{before}<table>{body}</table></body></html>".encode(), BASE, "text/html",
                           {"structured": structured, "recipes": "on", "person_fields": "off", "recipe": w})


ORDER = {"types": ["Product"], "map": {"name": "name"}}


@pytest.mark.parametrize("structured", [None, ORDER])
@pytest.mark.parametrize("names", ["Anna Kowalski; Tom Reed; Bo Kern", "Bo Kern; Silke Voss; Reed Joinery Ltd", "Bo Kern"])
def test_a_recipe_over_a_list_of_people_gives_no_rows(names, structured):
    answer = by_recipe(names, structured=structured)
    assert answer["mapped"] == []
    assert answer["recipe"]["used"] and answer["recipe"]["records"] == 0
    assert any("look like people's" in n for n in answer["mapped_notes"]) and "Kern" not in json.dumps(answer["mapped_notes"])


def test_a_recipe_asks_about_the_field_that_holds_the_name_whatever_it_is_called():
    assert by_recipe("Bo Kern; Silke Voss", "what", {"types": ["Product"], "map": {"what": "name"}})["mapped"] == []
    assert by_recipe("Anna Kowalski; Tom Reed", "title")["mapped"] == []


def test_a_recipe_over_things_keeps_its_rows():
    assert len(by_recipe("Tenor bell; Oak table; Bo Kern")["mapped"]) == 3
    assert len(by_recipe("Bell Founder; Night Welder", "title")["mapped"]) == 2
    assert len(by_recipe("Silver Wren; Lady Maud", "boat", {"types": ["Product"], "map": {"boat": "name"}})["mapped"]) == 2


@pytest.mark.parametrize(("name", "kept"), [("Big Lamp", 1), ("Anna Kowalski", 0), ("Bo Kern", 1)])
def test_a_recipe_for_a_page_about_one_thing_stops_only_at_a_common_given_name(name, kept):
    """A known limit: a page of a person with a rarer given name still gives its record, as nothing tells it from a lamp's."""
    w = {**ROWS_RECIPE, "record": [], "fields": {"name": {"path": [{"tag": "h1"}]}}}
    how = {"structured": None, "recipes": "on", "person_fields": "off", "recipe": w}
    assert len(extract.extract(f"<html><body><h1>{name}</h1></body></html>".encode(), BASE, "text/html", how)["mapped"]) == kept


def test_known_limit_records_of_the_page_s_own_data_named_like_people_stay():
    data = json.dumps([{"@type": "Product", "name": "Bo Kern"}, {"@type": "Product", "name": "Silke Voss"}])
    answer = by_recipe("Tenor bell; Oak table", structured=ORDER, before=f'<script type="application/ld+json">{data}</script>')
    assert [r["name"] for r in answer["mapped"]] == ["Bo Kern", "Silke Voss"]


# Names whose last word is also a place's, told apart by a given name, and names in other scripts (helper's probe of 26 Dec 2026).
AMBIGUOUS = {
    "a place word last": "Kerry Hill; Rhys Wood; Callum Field; Nia Park",
    "a family name first": "Liu Hall; Chen Park; Kim Lake",
    "a given name from further off": "Mbali Hill; Themba Wood; Zanele Field",
}
ELSEWHERE_PEOPLE = {
    "Greek": "Άννα Παππά; Νίκος Δήμου; Ελένη Ρήγα",
    "Arabic": "محمد علي; فاطمة حسن; عمر سعيد",
    "Chinese": "王伟; 李娜; 张敏",
    "Hindi": "अनिल कुमार; सुनीता देवी",
}
THINGS_WITH_A_WORD_FOR_THEM = {
    "rooms": "Victoria Hall; Albert Room; George Room",
    "squares": "Grace Church; Florence Gallery; Charlotte Square",
    "events": "Harvest Gala; Winter Regatta; Spring Marathon",
    "jobs": "Senior Software Engineer; Marketing Manager; Data Analyst",
    "streets": "Rue de la Paix; Via del Corso; Calle Mayor",
    "Greek places": "Οδός Ερμού; Πλατεία Συντάγματος; Μουσείο Ακρόπολης",
    "Chinese places": "北京大学; 南京路步行街; 西湖公园",
}


@pytest.mark.parametrize("names", AMBIGUOUS.values(), ids=AMBIGUOUS)
def test_people_whose_family_name_is_also_a_place_s_give_no_rows(names):
    assert read("Entry | Town | Trade", listed(names), table) == []


@pytest.mark.parametrize("column", ["Title", "Item", "Boat"])
@pytest.mark.parametrize("names", ELSEWHERE_PEOPLE.values(), ids=ELSEWHERE_PEOPLE)
def test_people_in_other_scripts_give_no_rows_under_a_thing_s_head_either(names, column):
    assert read(f"{column} | Town | Trade", listed(names), table) == []


@pytest.mark.parametrize("names", THINGS_WITH_A_WORD_FOR_THEM.values(), ids=THINGS_WITH_A_WORD_FOR_THEM)
def test_a_list_of_things_with_a_word_for_what_they_are_keeps_its_rows(names):
    assert len(read("Entry | Town | Trade", listed(names), table)) == names.count(";") + 1
