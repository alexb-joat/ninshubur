# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``forget person`` over many spellings: the same person is deleted or at least listed, another person is never deleted.
Initials that look like a title ("MS", "MR") are not a title. Every name here is invented."""
from __future__ import annotations

import pytest

from ninshubur import erase
from ninshubur.db import connect

NOW = 1_800_000_000.0


def _find(home, typed, stored):
    conn = connect(home)
    with conn:
        conn.execute("INSERT INTO entities(type, key, name, source, legal_basis, fetched_at)"
                     " VALUES ('person', ?, ?, 'test', 'public_business_info', ?)", (f"person:{stored}", stored, NOW))
    return conn, erase.find(conn, "person", typed)


@pytest.mark.parametrize("typed,stored", [
    ("MS Vellaturi Rao", "Vellaturi Rao"), ("Vellaturi Rao", "MS Vellaturi Rao"), ("MS VELLATURI RAO", "Vellaturi Rao"),
    ("MR Krishnan Iyer", "Krishnan Iyer"), ("DR Kaprekar Joshi", "Kaprekar Joshi"), ("SR Ananda Perera", "Ananda Perera"),
    ("Ananda Perera", "MGR Ananda Perera"), ("MS. Vellaturi Rao", "Vellaturi Rao"), ("Dame Ndiaye Sarr", "Ndiaye Sarr"),
    ("Sig Arne Lundqvist", "Arne Lundqvist"),
])
def test_initials_and_names_that_read_as_a_title_are_only_listed(home, typed, stored):
    conn, t = _find(home, typed, stored)
    assert t.entities == [] and t.near == [stored]
    erase.forget(conn, t, NOW)
    assert erase.find(conn, "person", stored).entities, "another person was deleted"


@pytest.mark.parametrize("typed,stored", [
    ("Uwe Kranz", "Prof. Dr.-Ing. habil. Uwe Kranz"), ("Klaus Berger", "Dr.-Ing. Klaus Berger"),
    ("Helga Brunnquell", "Frau Dipl.-Ing. Helga Brunnquell"), ("Ines Valtorra", "Sig.ra Ines Valtorra"),
    ("Ines Valtorra", "Dott.ssa Ines Valtorra"), ("Priya Vellaturi", "Priya Vellaturi (she/her)"),
    ("Dilnoza Ergash", "Dilnoza Ergash (they/them)"), ("Ruben Ockhuizen", "Ruben Ockhuizen (hij/hem)"),
    ("Max Weberling", "Dr. MAX Weberling"), ("Max Weberling", "DR. MAX WEBERLING"), ("Max Weberling", "Dr Max Weberling"),
])
def test_more_titles_and_a_pronoun_bracket_are_the_same_person(home, typed, stored):
    _, t = _find(home, typed, stored)
    assert [e["name"] for e in t.entities] == [stored]


@pytest.mark.parametrize("typed,stored", [
    ("Soren Kjaergaard", "Søren Kjærgaard"), ("Sara Benhaim", "Sara Ben-Haim"), ("Maria Garcia", "Maria García López"),
    ("Ramesh Venkatagiri", "Venkatagiri R"), ("Joanne Pellworth", "JK Pellworth"), ("Kim Ha-neul", "Haneul Kim"),
    ("Park Jisoo", "Ji-soo Park"), ("Иван Сидорчук", "Сидорчук И.П."), ("Сидорчук Иван Петрович", "И. П. Сидорчук"),
    ("Ilker Yildizoglu", "İlker Yıldızoğlu"), ("Hakon Vesteraas", "Håkon Vesterås"), ("Djordje Djukanovic", "Đorđe Đukanović"),
    ("Thorunn Aedisdottir", "Þórunn Ædisdóttir"), ("Francois Lecoeur", "François Lecœur"),
    ("Siobhan OFarrelly", "Siobhan O'Farrelly"), ("Annemarie Delacombe", "Anne-Marie Delacombe"),
    ("Pieter Vandersloot", "Pieter van der Sloot"), ("Omar Alkhazraji", "Omar Al-Khazraji"),
    ("Aisulu Nurbekova", "Aisulu Nurbekova | Head of Data"), ("Aisulu Nurbekova", "Aisulu Nurbekova, Head of Data"),
    ("Priyanka Deshmane", "Priyanka Deshmane (Speaker)"), ("高橋健太郎", "高橋健太郎さん"), ("高橋健太郎", "高橋 健太郎"),
    ("欧阳晓明", "欧阳晓明先生"), ("Sakura Morimoto", "Morimoto-san Sakura"), ("MS Vellaturi Rao", "M. S. Vellaturi Rao"),
])
def test_a_near_miss_is_listed_at_least(home, typed, stored):
    _, t = _find(home, typed, stored)
    assert t.entities or t.near == [stored]


@pytest.mark.parametrize("typed,stored", [
    ("R. Venkatagiri", "Suresh Venkatagiri"), ("Ramesh Venkatagiri", "Venkatagiri S"), ("Carlos Ibarrola", "Carmen Ibarrola"),
    ("Carmen Ibarrola", "Carmen Quintanilla"), ("Max Pellworth", "Max Pellworthy"), ("Li Wei", "Li Weimin"),
    ("Kim Ha-neul", "Kim Ha-eun"), ("高橋健太郎", "高橋健次郎"), ("प्रिया शर्मा", "प्रिया वर्मा"),
])
def test_another_person_is_not_even_listed(home, typed, stored):
    _, t = _find(home, typed, stored)
    assert t.entities == [] and t.near == []


@pytest.mark.parametrize("forgotten,met", [
    ("Vellaturi Rao", "MS Vellaturi Rao"), ("Max Weberling", "DR MAX WEBERLING"), ("Max Weberling", "DR Max Weberling"),
])
def test_the_block_on_collecting_again_takes_capitals_as_a_title_too(home, forgotten, met):
    conn = connect(home)
    erase.forget(conn, erase.find(conn, "person", forgotten), NOW)
    assert erase.Forgotten(conn).has("person", name=met)


def test_forgetting_initials_does_not_block_the_name_without_them(home):
    conn = connect(home)
    erase.forget(conn, erase.find(conn, "person", "MS Vellaturi Rao"), NOW)
    assert not erase.Forgotten(conn).has("person", name="Vellaturi Rao")
