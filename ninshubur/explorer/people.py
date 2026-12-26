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

# More given names, which count only as a name's first word: they tell "Kerry Hill" from "Alder Hill". Also the commonest Chinese and Korean family
# names, which stand first. A word here that starts many places' names costs those lists, so a word that is mostly something else is left out.
_GIVEN_FIRST = frozenset("""
    aaron abigail aidan aiden aisling alex alexandra alexis alice alison amanda amber amelia angela angus aoife arthur ashley ava avery
    becky ben beth bethan bill bob bonnie brad bradley brandon brenda brian bronwen bruce bryan cain caitlin callum cameron carl carly carol carys
    casey cassie cathal cathy ceri chad chelsea cheryl chloe chris cian ciara ciaran claire clare clive colette colin connor conor cormac courtney
    craig dafydd dale damian dan danielle darren dave dawn dean debbie declan deirdre denise dennis dermot derrick dewi dominic donna doreen dorian
    douglas duncan dylan eamon ed eddie eileen elaine eleri elin elliot ellie eoin erin ethan euan eve evan fergus ffion finlay finn fiona florence
    frances francis frank fraser freya gail gareth gary gavin gemma geoff geraint gerard gerry gethin gill glen glenn gordon grace graeme grant greg
    gwen hamish harper harriet harry hayley hazel heather hector helena hilary holly howard huw hywel ian idris ieuan imogen iona iris isaac isla ivy
    jack jackie jade jake jamie janice jasmine jason jay jean jeff jeffrey jenna jennie jeremy jill jim jo joanne jodie jody joe joel joey joleen
    jordan josie jude justin kaitlin katie kay kayla keeley keira kelly ken kerry kevin kieran kim kirsten kirsty kyle lachlan lara lauren lawrence
    leah lee leigh leo leon lesley lewis libby lily lisa logan lorna lorraine louis lowri luke lynda lynn lynne mackenzie madeleine maeve mandy marc
    marcus margery marian marion marjorie mark marshall martha martyn mason maureen mavis max maxine meg megan mel melanie melissa mervyn mia mick
    mike miles millie mitchell molly mona morgan moira muriel nadine nancy naomi nathan neil nell nerys nesta nia niall niamh nick nicky nicole nigel
    nina noah noel norah norma norman nuala oisin orla orlaith owain owen paddy paige pat paula pauline peggy penny perry phil philippa phoebe phyllis
    poppy priscilla rachael ralph ray raymond reece reg rhian rhiannon rhodri rhona rhys ricky rita rob robbie robin rodney rory rosa rose rosemary
    rosie ross rowan roy ruairi rupert russell ryan sadie sally sam samantha sandy sara sasha scott seamus sebastian shane shannon sharon shaun
    shauna shawn sheila shelley shirley shona sian simone sinead siobhan sonia sophia stacey stacy stan stanley stella steve stewart stuart sue
    suzanne sybil tabitha tamsin tanya tara tegan teresa terence terry theo theresa tina toby todd toni tracey trevor tricia tristan troy tyler una
    valerie vanessa vaughan vicki vicky victor victoria vincent violet vivian warren wayne wendy wesley wilfred will winifred yvonne zachary zak zara

    aarav aditi aditya ajay akash amit amitabh ananya anil anita anjali ankit anuj arjun arun aruna asha ashok deepa deepak dev dinesh divya gaurav
    geeta gopal harish isha ishaan jyoti kamal karan kartik kavita kavya kiran krishna lakshmi lata mahesh manish manoj meena meera mohan mukesh
    nandini naveen neelam neha nikhil nisha nitin pallavi pankaj pooja prakash pranav prashant praveen preeti priya rahul raj rajesh rakesh ramesh
    ravi reena rekha ritu rohan rohit sachin sandeep sangeeta sanjay sapna seema shilpa shreya shweta sneha sonal sunil sunita suresh swati tanvi
    uma usha varun vijay vikas vikram vinod vishal vivek yash

    abdul abdullah abu aisha amal amina amir ayesha bilal bushra dalia farah farid faisal hadi hakim halima hamza hana hanan hasan hussain hussein
    ibrahim imran iman jamal jamila kamal karim khadija khalid layla leila lina mahmoud mariam maryam marwan mona munir nabil nadia nasser nour noor
    rana rania rashid reem rima salma salim sami samir samira sana tariq waleed yasmin yasser youssef zahra zainab zaid ziad

    abimbola abiola adaeze adebayo adeola akosua ama amara ayodele babajide bola bongani chiamaka chidi chinedu chinonso chisom dayo ebere emeka
    enitan esi femi folake funmilayo ifeanyi ifeoma kayode kehinde kofi kwabena kwame kwasi lerato lindiwe mandla mbali nandi ngozi nkechi nnamdi
    nomsa obinna olamide olumide oluwaseun olusola precious sibusiso sipho tafari taiwo temitope thabo thandeka thandiwe themba tunde uchenna wanjiru
    yaa yaw yetunde zanele zodwa zola

    ahmet aylin ayşe burak büşra cem deniz ebru elif emine emre esra fatma furkan gizem hakan hatice hüseyin ibrahim kemal kerem mehmet merve
    murat mustafa nur oğuz okan onur orhan özge ozan pınar selin serkan sibel tolga tuğba uğur yasemin yiğit zehra zeynep

    akira aiko asuka ayaka daiki haruka haruto hayato hina hiroshi kaito kaori kazuki keiko kenji kenta mai megumi misaki naoki natsuki ren riko
    ryo sakura satoshi shota sora takashi takumi tomoko tsubasa yamato yoko yui yuka yuki yuma yuto
    wei fang xiu hao ming jing lei yan juan xin yu li wang zhang liu chen yang huang zhao wu zhou xu sun zhu hu guo gao lin luo liang zheng
    kim lee choi jung kang cho yoon jang lim
    anh binh chau dung duc giang hai hanh hieu hoa huong khanh linh mai minh nam ngoc nhung phong phuong quang quynh son tam thanh thao thu thuy
    trang trung tuan tung vy

    ines inés marta hugo lucía lucia sofía sofia martina paula julia valeria daniela alba noa carla sergio álvaro alvaro diego iván ivan adrián adrian
    javier mario pablo david daniel joão joao beatriz tiago inês matilde leonor rui nuno gonçalo duarte catarina mariana rita vasco filipe bruno
    léa lea chloé chloe manon camille emma jade louise inès lucas enzo nathan théo theo gabriel raphaël raphael arthur louis jules adèle
    lukas lea finn jonas leon felix maximilian paul ben emil anton hannah mia lina emilia marie clara
    giulia matteo sara aurora ginevra alice leonardo francesco tommaso edoardo riccardo davide simone federica elisa ilaria silvia
    sofija ana luka filip uroš vuk lazar mihajlo teodora anđela katarina tamara maja dunja nikolina
    jakub szymon kacper zuzanna julia maja hanna petr jiří hana tomáš tereza lucie veronika jakub ondřej vojtěch
    bence balázs eszter zsófia zsofia ferenc gábor istván zoltán katalin
    ieva jānis līga kristīne mārtiņš andris inga rasa jonas mantas rūta kristina
    björk jón sigrún guðrún ólafur ingibjörg freja ebba elsa alva saga nils sofie mathilde frida
    andrei mihai ioana andreea elena gheorghe ionuț
    oleg taras marina oksana yuliya iryna dmitri dmitry sergei natalia tatiana olga
    aroha tane ngaio wiremu moana
""".split())
# A word that ends a place's, an event's or a firm's name and hardly ever a surname: "George Square", "Harvest Gala".
_NEVER_A_SURNAME = frozenset("""square station terminal airport theatre theater museum gallery library college school university hotel room suite
    cinema stadium ballroom avenue boulevard crescent terrace centre center cottage trail path walk
    festival gala marathon regatta championship championships conference symposium expo exhibition concert carnival parade tournament
    bahnhof hauptbahnhof gare estación stazione dworzec museo musée teatro théâtre вокзал театр музей""".split())
# A job's, a thing's for sale or a firm's last word, some of them a surname too ("Adam Driver"): after a given name it makes no thing.
_JOB_OR_THING = frozenset("""engineer manager developer analyst assistant officer specialist coordinator technician consultant designer administrator
    supervisor representative receptionist accountant electrician teacher nurse driver operator operative intern apprentice director
    arena club studio building market gym lounge cafe café bakery brewery chair table sofa shelf desk stool lamp mug kettle jacket
    boots backpack tent bike headphones keyboard
    group holdings systems solutions technologies logistics motors industries software labs""".split())
# How a street's name starts, where the word for it stands first.
_STREET_FIRST = frozenset("rue via viale calle avenida rua piazza strada ulica ul улица ulitsa".split())
# The same in scripts whose names nothing here reads: a word of its own, or for Chinese, Japanese and Korean the end of the text.
_PLACE_ELSEWHERE = frozenset("""
    οδός πλατεία λεωφόρος μουσείο θέατρο ξενοδοχείο λιμάνι εταιρεία φεστιβάλ πάρκο κινηματογράφος شارع ساحة متحف مسرح فندق سوق
    مسجد حديقة مهرجان شركة مطار محطة جامعة مدرسة مكتبة قاعة مركز רחוב כיכר מוזיאון מלון תיאטרון פארק पार्क संग्रहालय होटल मैदान
    सड़क मंदिर विद्यालय महोत्सव अस्पताल स्टेशन
""".casefold().split())
# Common family names that stand first: Japanese ones, then Chinese and Korean ones of one letter.
_FAMILY_LONG = tuple("""
    佐藤 鈴木 高橋 田中 伊藤 渡辺 渡邊 山本 中村 小林 加藤 吉田 山田 佐々木 山口 松本 井上 木村 清水 山崎 斎藤 斉藤 阿部 池田 橋本
""".split())
_FAMILY_SHORT = tuple(
    "王李张張刘劉陈陳杨楊黄黃赵趙吴吳周徐孙孫朱马馬胡郭林何高梁郑鄭罗羅宋谢謝唐韩韓曹许許邓鄧冯馮曾程蔡彭潘袁董余苏蘇叶葉吕呂"
    "魏蒋蔣杜丁沈姜范傅卢盧汪戴崔陆陸廖姚方邱谭譚贾賈邹鄒김이박최정강조윤장임한오서신권황안송류전홍")
_ARTICLES_ELSEWHERE = frozenset("ο η το οι τα ένα μια".casefold().split())
_PLACE_ENDS = tuple("""公园 公園 博物馆 博物館 美术馆 美術館 酒店 饭店 飯店 广场 廣場 大学 大學 市场 市場 公司 车站 車站 駅 ホテル 会社 ビル 神社 空港 劇場
    经理 經理 工程师 工程師 路 街 寺 馆 館 站 공원 역 박물관 호텔 회사 축제 대학교 공항 극장 시장""".split())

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
    given = [w in _GIVEN or not i and w in _GIVEN_FIRST for i, w in enumerate(low)]
    if len(low) > 1 and (low[-1] in _NEVER_A_SURNAME or low[0] in _STREET_FIRST or low[-1] in _JOB_OR_THING and not given[0]):
        return 0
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


def _other_script_score(name: str) -> int:
    """``like_a_person`` for a name this can't read by capitals: 0 with a word for a place, 3 when it is surely written as a person's name (a
    common family name first in Chinese, Japanese or Korean; two or three words in other scripts, none an article), else 2."""
    said = name.split()
    if any(w.strip(_EDGES).casefold() in _PLACE_ELSEWHERE for w in said) or len(name) > 2 and name.rstrip(_EDGES + "。 ").endswith(_PLACE_ENDS):
        return 0
    if any(map(str.isdigit, name)):
        return 2
    letters = sum(c.isalpha() for c in name)
    if any(unicodedata.name(c, "").startswith(("CJK ", "HIRAGANA ", "KATAKANA", "HANGUL ")) for c in name):
        return 3 if name.startswith(_FAMILY_LONG) and letters <= 6 or name.startswith(_FAMILY_SHORT) and letters <= 3 else 2
    return 3 if 2 <= len(said) <= 3 and said[0].casefold() not in _ARTICLES_ELSEWHERE else 2


def like_a_person(name: str) -> int:
    """How much a name in a list looks like a person's: 0 not, 1 with a place's word first or last ("Jane Hill", "Alder Hall"), 2 with none,
    3 with a given name. Two to four words with a capital each, but for titles, small words of names ("Jan de Vries") and what stands
    beside a name: a number, years, a bracket, and a role after a dash, a slash or a comma. A name in another script is read by its length
    and its words for places (``_other_script_score``). A job's
    code in a bracket makes a 0 ("Senior Welder (m/f/d)"), unless a common given name comes first."""
    if other_script(name):
        return _other_script_score(name)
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
