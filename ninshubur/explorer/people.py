# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Whether the names of a list are people's, by the way they are written: ``shown`` gives no rows from such a list.

Nothing on a page tells "Anna Kowalski" from "Tenor Bell" for sure, not a price (a tutor's) nor a size (a player's). So a name counts as a
person's when it may be one, and a list of things written that way is lost: a missing row is better than a private person's. The words here are
lists, so some people's names get through. It runs inside the parser sandbox."""
from __future__ import annotations

import re
import unicodedata

from .parts import _PLACE

# A title before a name. One word with a capital after it is a name too: "Dr Reed".
_TITLES = frozenset("""mr mrs ms miss dr prof professor rev sir dame lord lady cllr herr frau pan pani mgr sra sr mme mlle
    gospodin gospođa др проф г-н г-жа""".split())
# What else may stand in a person's name or with its titles, and is none of its words.
_IN_NAMES = _TITLES | frozenset("""de del della di da do dos das du la le las los der den dem ten ter te zu zum zur van von vom af av al el bin ben ibn y e i
    und et and en och don doña inż ing dipl med phil hab habil sc sci lek jur rer nat prim mr née geb geborene ur t
    doc docent ks mjr kpt płk inz univ ван фон де дер ди аль эль бен ибн""".split())
# A title cut short, in small letters ("dott.", "med.", "к.") or as a capital's word before the name ("Doç."). One letter in capitals is an initial.
_SHORT = re.compile(r"[^\W\d_]{1,7}\.")
_IN_T = re.compile(r"\b(?:in|op) (?=['’]t\s)", re.I)   # "Fenna in 't Hout"
_DEGREES = frozenset("phd msc bsc ma ba mba md bs ms llb llm jr snr esq ii iii iv".split())   # after a name
# A name with one of these is a firm's (a sole trader's too: "Tom Reed Plumbing"), a club's, a fund's, a camp site's or a programme's. Surnames ("Grant",
# "Bell") can't be here; the two that may be one are in _SURNAMES_TOO.
_NOBODY = frozenset("""ltd limited llc llp inc plc gmbh mbh ag ohg bv srl sarl sas doo ооо fc afc fk sv tsv bank trust fund foundation stiftung fondation
    fondazione fundación fundacja council association society verein festival grants
    camping campings campsite campsites campground caravan caravans motorhome bunkhouse hostel camperplaats kampeerhof kampeerterrein
    natuurkampeerterrein campingplatz
    residency residencies fellowship fellowships scholarship scholarships bursary bursaries retreat retreats studios workshop workshops
    residenz stipendium résidence résidences residencia residencias residenza rezydencja stypendium rezidencija stipendija резиденция стипендия
    service services sons daughter daughters bros brothers plumbing heating roofing joinery carpentry electrical electrics tiling plastering decorating
    landscaping gardening builders removals cleaning catering consulting usługi usluge услуги""".split())
_SURNAMES_TOO = frozenset({"bank", "trust"})
# A place's word that is no surname: with one of these first a name is a place's ("Old Mill"), while "Lane Smith" may be a person.
_NO_SURNAME = frozenset("""old new upper lower great little north south east west northern southern eastern western central saint st san santa sankt sveti sveta
    nord süd ost sud est ouest norte sur oeste""".split())
# Common given names. They only add to what the capitals tell: names in small letters, with a place's word, a number or more than four words.
_GIVEN = frozenset("""
    adam alan albert alexander alice amy andrew anna anne ann anthony arthur barbara benjamin brian carol catherine charles charlotte christine christopher
    claire colin daniel david deborah derek diana donald dorothy edward eleanor elizabeth emily emma eric fiona george gillian graham hannah harry helen henry
    ian isabel jacob james jane janet jennifer jessica joan john jonathan joseph joshua judith julia julie karen kate katherine keith kenneth kevin laura
    liam linda louise lucy margaret maria marie martin mary matthew megan michael michelle nancy natalie neil nicholas nicola nigel oliver olivia oscar pamela
    patricia patrick paul peter philip rachel rebecca richard robert roger ronald ruth samuel sandra sarah sean simon sophie stephen steven stuart susan
    thomas timothy tom tony tracy vera walter wendy william zoe
    agnieszka aleksandra andrzej beata ewa grażyna grzegorz jan janusz joanna katarzyna krystyna krzysztof łucja łukasz maciej magdalena małgorzata marcin
    marek michał monika paweł piotr stanisław tomasz wojciech zofia żaneta
    aleksandar ana bojan branko dejan dragan đorđe goran ivan ivana jelena jovan jovana ljiljana marija marko milan milica mina miloš nemanja nenad nikola
    petar slobodan snežana srđan stefan svetlana vesna vladimir zoran žarko
    ана бојан горан драган ђорђе јелена јован јована марија марко милан милица милош никола петар снежана
    александр алексей анастасия андрей анна борис вера виктор владимир дмитрий екатерина елена иван ирина константин людмила мария михаил наталья
    николай ольга павел пётр светлана сергей татьяна юлия юрий
    andreas anja birgit dieter elke erika franz friedrich fritz gabriele gerhard hans heike heinrich helga helmut ingrid jens johann johannes jonas jörg jürgen
    karin karl katharina klaus lena lukas manfred markus matthias mia monika niklas petra rainer renate sabine sebastian stefan stefanie susanne sven tobias
    ulrich ursula ute uwe wolfgang
    alain camille céline claude elena françois françoise guillaume isabelle jacques jean jérôme laurent luc mathieu nathalie olivier philippe pierre sylvie
    thierry véronique yves
    alejandro antonio carlos carmen francisco javier jorge josé juan luis manuel miguel pablo pedro pilar rafael ramón raúl teresa
    alessandro andrea chiara francesca francesco giovanni giulia giuseppe lorenzo luca marco matteo paola paolo roberto stefano
    anders astrid björn erik gunnar henrik ida ingrid johan karl kerstin lars magnus mats mikael nils ola olof per piet pieter ruud els sven
    omar ahmed ali fatima hassan huda mohamed mohammed muhammad mustafa yusuf""".split())

WORK_CODE = re.compile(r"\((?:[mfwdhx]|gn)(?:\s*[/|]\s*(?:[mfwdhx]|gn))+\)", re.I)   # "(m/w/d)", "(h/f)": a job's
_WORD = re.compile(r"[^\W\d_]+")
_VACANT = re.compile(r"\W*(?:(?:post |position |seat )?(?:currently )?vacan(?:t|cy|te)|t\.?b\.?[acd]\.?|to be (?:confirmed|announced|decided|appointed)|"
                     r"n\.?/?a\.?|none|nobody|unbesetzt|vakant|nicht besetzt|n\.?\s?n\.?|wakat|nieobsadzon\w*|upražnjeno|упражњено|вакан\w*)"
                     r"(?:\s+(?:post|position|seat))?\W*", re.I)
_BEFORE = re.compile(r"^\W*(?:(?:no|nr)\.?\s?)?\d{1,3}[.):]?\s+", re.I)   # "1. ", "#7 ", "No. 9 "
_AFTER = re.compile(r"(?:\s+#\d+|\W*\b\d{4}\s?[–—-]\s?\d{4}|\s*(?:[*†]|\b(?:b|d|r|born|died|geb|ur|rođ)\b\.?)\s*(?:\d{1,2}\.\s?\d{1,2}\.\s?)?\d{4})\s*$", re.I)
_PART = re.compile(r"\s+[–—-]+\s+|\s*[/;|•·:]\s*")   # "Anna Kowalski – Chair", "Anna Kowalski / Tom Reed"
_ARTICLE = re.compile(r"^(?:al|el|ad|as|ar|an|d|l|dell|dall|['’]t)[-'’](?=\w)", re.I)   # "al-Rashid", "d'Angelo"
_KOREAN = re.compile(r"[^\W\d_]{2,6}-(?!(?:in|on|up|off|out|to|by)$)[^\W\d_]{2,6}")   # "Ji-sung"
_EDGES = ".,&'’‘\"“”„«»†*#!?–—-"


def other_script(text: str) -> bool:
    """Whether at least half of a text's letters are neither Latin nor Cyrillic. Nothing here can judge such a name."""
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and 2 * sum(not unicodedata.name(c, "").startswith(("LATIN ", "CYRILLIC ")) for c in letters) >= len(letters)


def _cut_titles(raw: list[str]) -> set[int]:
    """Which words are titles cut short: all in small letters with a full stop, and those with a capital that lead the name. None when no other
    word has a capital ("anna k.")."""
    short = [bool(_SHORT.fullmatch(t)) and t[:-1].casefold() not in _NO_SURNAME for t in raw]
    cut = {i for i, t in enumerate(raw) if short[i] and t[0].islower()}
    for i, t in enumerate(raw):
        if not short[i] and t.casefold() not in _IN_NAMES:
            break
        if short[i] and len(t) > 2:
            cut.add(i)
    return cut if any(t[0].isupper() for i, t in enumerate(raw) if i not in cut) else set()


def _score(text: str) -> int:
    """``like_a_person`` for one part of a name, without what stands before or after it."""
    raw = re.sub(r"\.(?=[^\W\d_])", ". ", _IN_T.sub("", text)).split()   # "A.Kowalski" too
    cut = _cut_titles(raw)
    said = [_ARTICLE.sub("", t.strip(".,\"“”„«»†*#")).strip(_EDGES) for t in raw]
    low = [w.casefold() for w in said]
    titled = any(w in _TITLES for w in low[:-1]) or 0 in cut
    said = [w for i, (w, x) in enumerate(zip(said, low, strict=True)) if w and i not in cut and (x not in _IN_NAMES or len(w) == 1 and w.isupper())]
    while len(said) > 2 and said[-1].casefold() in _DEGREES:
        said.pop()
    low = [w.casefold() for w in said]
    given = [w in _GIVEN for w in low]
    if any(w in _NOBODY for w in low) and not (len(low) == 2 and given[0] and low[1] in _SURNAMES_TOO):
        return 0
    if any(given):
        words = [w for w in said if not any(map(str.isdigit, w))]
        small = [w for w in words if w[0].islower()]
        if 2 <= len(words) <= 7 and (not small or len(small) == len(words) <= 3 and given[0]):
            return 3
    if any(not w[0].isalpha() or w[0].islower() or any(map(str.isdigit, w)) for w in said):
        return 0
    if len(said) == 1:
        return 2 if titled and low[0] not in _PLACE else 0
    if not 2 <= len(said) <= 4:
        return 0
    places = [w in _PLACE for w in low]
    if all(places) or any(places[1:-1]) or low[0] in _NO_SURNAME:
        return 0
    return 1 if any(places) and not any(map(_KOREAN.fullmatch, said)) else 2


def like_a_person(name: str) -> int:
    """How much a name in a list looks like a person's: 0 not, 1 with a place's word first or last ("Jane Hill", "Alder Hall"), 2 with none,
    3 with a common given name. Two to four words with a capital each, but for titles, small words of names ("Jan de Vries") and what stands
    beside a name: a number, years, a bracket, and a role after a dash, a slash or a comma. A name in a script this can't judge is a 2. A job's
    code in a bracket makes a 0 ("Senior Welder (m/f/d)"), unless a common given name comes first."""
    if other_script(name):
        return 2
    if WORK_CODE.search(name) and next((w for w in _WORD.findall(name.casefold()) if w not in _IN_NAMES), "") not in _GIVEN:
        return 0
    first, *others = _PART.split(_AFTER.sub("", _BEFORE.sub("", re.sub(r"\([^()]*\)|\[[^\[\]]*\]", " ", name))).strip())
    before, comma, rest = first.partition(",")
    if comma and len([w for w in before.split() if w.casefold().strip(".") not in _IN_NAMES]) == 1:
        first = f"{rest.partition(',')[0]} {before}"   # "Hill, Jane", else "Tom Reed, plumber"
    else:
        first = before
    return max(_score(first), 3 if any(_score(part) == 3 for part in others) else 0)   # "Chair: Anna Kowalski"


def mostly_people(names: list[str], *, sure: bool = False) -> bool:
    """Whether more than half of a list's names look like people's, and one of them without a place's word. Exactly half is enough when one of
    them has a common given name. Rows that name nobody (``Vacant``) don't count. ``sure``: only names with a common given name count, and
    they must be more than half."""
    like = [like_a_person(name) for name in names if name and not _VACANT.fullmatch(name)]
    if sure:
        return 2 * like.count(3) > len(like)
    return bool(like) and max(like) > 1 and 2 * sum(map(bool, like)) + (max(like) == 3) > len(like)
