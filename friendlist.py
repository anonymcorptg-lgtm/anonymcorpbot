"""Цепочка близости по подписям к подаркам (команда .friendlist).

Модуль не зависит от Telegram: на вход получает простые GiftRecord,
на выходе — Chain (отсортированный список людей с типом связи и «близостью»).
Рисованием занимается friendlist_art.py.

Главная идея — различать ПОЛ. Подпись «люблю тебя» от Лены и от Димы
означает разные роли (Девушка / Парень), а от подруги к подруге — это
«близкая подруга», а не пара. Поэтому подпись анализируется вместе с:

  * полом отправителя  — по имени / фамилии и по грамматике его подписей
                         («я скучала», «рад», «твоя», ...);
  * полом получателя   — по имени и по обращениям в подписях
                         («брату», «сестрёнке», «бро», «маме», ...).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

# ============================================================
# ВХОД / ВЫХОД
# ============================================================


@dataclass
class GiftRecord:
    """Один подарок, полученный целью. sender_id=None — отправитель скрыт."""

    sender_id: Optional[int]
    sender_first: str = ""
    sender_last: str = ""
    sender_username: str = ""
    text: str = ""
    stars: int = 0
    unique: bool = False


@dataclass
class Read:
    """Результат разбора одной подписи."""

    kind: str = "none"           # partner | family | bestie | romance | dear | friend | greet | other | none
    role: str = ""               # mother/father/son/daughter/brother/sister/... для family; spouse для partner
    direction: str = "to"        # to — подпись обращена к цели; from — так назвал себя отправитель
    explicit: bool = False       # явное слово пары (муж, жена, девушке, парню ...)
    slang: str = ""              # bro / sis — для красивой метки
    target_gender: str = ""      # m / f — что подпись говорит о ПОЛУЧАТЕЛЕ
    sender_gender: str = ""      # m / f — что подпись говорит об ОТПРАВИТЕЛЕ
    text: str = ""
    emoji: list = field(default_factory=list)   # названия эмодзи из подписи (только показ, роль не определяют)


@dataclass
class Person:
    user_id: Optional[int]
    first_name: str = ""
    last_name: str = ""
    username: str = ""
    hidden: bool = False
    gifts: int = 0
    unique: int = 0
    stars: int = 0
    captions: list = field(default_factory=list)
    reads: list = field(default_factory=list)
    gender: str = ""             # m / f / ""
    gender_src: str = ""         # name / text / ""
    hidden_count: int = 0        # для «скрытых»: сколько отправителей объединено (неизвестно -> 0)
    label: str = ""
    category: str = "known"      # love | family | bestie | friend | known
    score: float = 0.0
    best_caption: str = ""
    best_emoji: list = field(default_factory=list)
    signed: int = 0


@dataclass
class Chain:
    target_id: int
    target_gender: str
    target_gender_src: str
    people: list
    total_gifts: int
    signed_gifts: int
    unique_gifts: int
    senders: int
    shown: int
    links: list = field(default_factory=list)   # второе звено: list[Link]


@dataclass
class Link:
    """Второе звено цепочки: кто дарил человеку из первого звена."""

    owner: Person
    people: list = field(default_factory=list)  # Person[]: отправители подарков owner'у
    total_gifts: int = 0
    note: str = ""                              # «подарки скрыты» / «подарков нет»


# ============================================================
# ИМЕНА -> ПОЛ
# ============================================================

_MALE_RU = """
александр алексей андрей антон артем артемий артур аркадий арсений борис богдан вадим валентин валерий валера
василий виктор виталий владимир владислав всеволод вячеслав геннадий георгий герман глеб григорий давид даниил
данил данила денис дмитрий егор иван игорь илья иннокентий кирилл константин леонид лев макар максим марк матвей
михаил никита николай олег павел петр роман ростислав руслан святослав семен сергей станислав степан тимофей
тимур тихон федор филипп эдуард эмиль юрий яков ян ярослав захар лука кузьма фома савва ильяс рустам марат ренат
айрат тагир ильдар ильнур арман азат амир али ахмад мухаммад магомед расул самир ашот армен гор нико зураб леван
алеша леша леха саня андрюха андрюша тоха антоха тема артемка ваня ванек ванька вова вовка володя вован дима
димка димон митя коля колян колька вася васек петя петька витя витек виталик витька гоша гога жора жорик игорек
илюха илюша кирюха кеша костя костян лева леня макс максик миша мишка миха михей олежа паша пашка паха рома
ромка ромчик ромыч руся русик сеня сенька сережа серега серый стас стасик степа тимоха тима федя фил филя эд эдик
юра юрик юрка яша ярик славик даня дэн ден денчик гена геша гриша гришка егорка тёма тёха санек сашок никитос
олексий андрий микола мирослав тарас остап юрий сергий дмитро иван василь віктор володимир назар петро данило євген
дэнчик дениска вадик вадя лёха лёша лёва лёня лёнька толя толик тольян ваха вано гарик гоша
глебка богданчик ванечка димочка костик костян мирон мирослав елисей назарий прохор ефим ермак добрыня
"""
_FEMALE_RU = """
александра алена алина алиса алла алевтина анастасия анжела анжелика анна антонина арина валентина валерия варвара
василиса вера вероника виктория виолетта галина дарья диана ева евгения екатерина елена елизавета жанна злата инга
инна ирина карина кира кристина ксения лада лариса лидия лилия лиля любовь людмила маргарита марина мария марья
милана мирослава надежда наталья наталия нелли ника нина оксана олеся ольга полина раиса регина римма светлана
софия софья тамара татьяна ульяна фатима эвелина элина эльвира эмма юлия яна ярослава аня анька анюта ася алинка
алиска настя настюша стася ната наташа наташка таня танька танюша катя катька катюша кэт лена ленка леночка лиза
лизка лизонька маша машка машенька маруся марьяна оля олька олечка даша дашка дашуля дарина ира ирка юля юлька
юлечка вика викуля ксюша ксюха света светка лера лерка лерочка варя варька верочка зоя зина зинаида люда люба
любаша лара надя надюша нинка рита ритка поля соня сонька софа сонечка снежана тома томочка эля эльза эльмира элла
янка яся мила миланка мирра марго маргоша мира майя мая лолита лана лина лика лия ляля лея лилу малика милена
мадина амина амира алия алима айгуль айгерим айше аиша гулия гульнара гульназ динара диля дилара зарина зарема
земфира камила карима лейла ляйсан лейсан рузана рената розалия сабина салима самира сафина фарида хадижа
эльнара юлдуз ясмина олена ірина наталія тетяна юлія катерина світлана вікторія соломія ярина кристи
диана дианка анжелика настенька танечка леночка ксюшенька полинка полиночка алёна аленка
алёнка василина дарьяна евдокия федора фаина лиана ангелина милена амелия
"""
_AMBIGUOUS_RU = """
саша сашка женя жека валя шура слава никки ники алекс ally дэни вали жэка
"""
_MALE_LAT_EXTRA = """
james john robert michael william david richard joseph thomas charles chris christopher daniel matthew anthony mark
paul steven andrew kevin brian george edward ryan jacob nick nicholas jack tom tim ben josh joshua jake max oliver
henry harry leo lucas liam noah ethan mason logan jason eric adam dan dave mike mikhail dmitry dmitri sergey sergei
andrey andrei alexey aleksey vlad vladimir vladislav pavel timur oleg igor kirill maxim denis artem artyom stas
yaroslav gleb ivan roman anton egor yegor yuri yury danil daniil nikita ilya
"""
_FEMALE_LAT_EXTRA = """
mary patricia jennifer linda elizabeth barbara susan jessica sarah karen nancy lisa betty margaret sandra ashley
kimberly emily donna michelle carol amanda melissa deborah stephanie rebecca laura sharon cynthia kathleen amy angela
anna emma olivia sophia sofia isabella mia charlotte amelia harper evelyn abigail ella scarlett grace chloe victoria
madison luna lily zoe nora riley hannah natalie alice kate katie kat katherine catherine julia julie jane jenny maria
marie helen elena ellen eva eve diana angelina karina kristina christina veronika alina alisa arina milana liza
yulia yana ksenia kseniya olga oksana irina natasha tanya nadya vera vika sonya sonia polina masha nastya
anastasia dasha daria darya lena
"""

_TR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
    "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
    "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ы": "y", "э": "e",
    "ю": "yu", "я": "ya", "ь": "", "ъ": "",
}


def _translit_variants(word: str) -> set:
    base = "".join(_TR.get(ch, ch) for ch in word)
    alt = (
        base.replace("ya", "ia").replace("yu", "iu").replace("kh", "h").replace("ts", "c").replace("zh", "j")
    )
    alt2 = base.replace("ya", "ja").replace("yu", "ju").replace("kh", "h")
    alt3 = base.replace("iy", "y")
    return {base, alt, alt2, alt3}


def _wordset(raw: str) -> set:
    return {w.replace("ё", "е") for w in raw.split()}


_M_RU = _wordset(_MALE_RU)
_F_RU = _wordset(_FEMALE_RU)
_AMB = set(_AMBIGUOUS_RU.split())

_M_LAT = set(_MALE_LAT_EXTRA.split())
_F_LAT = set(_FEMALE_LAT_EXTRA.split())
for _w in list(_M_RU):
    _M_LAT |= _translit_variants(_w)
for _w in list(_F_RU):
    _F_LAT |= _translit_variants(_w)
# двусмысленные и в латинице — без пола
_AMB_LAT = set()
for _w in _AMB:
    _AMB_LAT |= _translit_variants(_w)
_both = _M_LAT & _F_LAT  # слово попало в оба списка — считаем двусмысленным
_M_LAT -= _AMB_LAT | _both
_F_LAT -= _AMB_LAT | _both

_EMOJI_RE = re.compile(
    "[\U00010000-\U0010FFFF\u2190-\u2BFF\uFE00-\uFE0F\u200b-\u200f\u202a-\u202e\u2060-\u2064]"
)


def _first_tokens(first: str, last: str):
    def tok(s):
        s = _EMOJI_RE.sub(" ", s or "")
        s = re.sub(r"[^A-Za-zА-Яа-яЁёІіЇїЄєҐґ' ]", " ", s.replace("-", " "))
        return [t.strip("'").lower().replace("ё", "е") for t in s.split() if t.strip("'")]

    return tok(first), tok(last)


def guess_name_gender(first: str, last: str = "") -> tuple:
    """(gender, confidence). gender: 'm' | 'f' | ''."""
    ft, lt = _first_tokens(first, last)
    word = ft[0] if ft else ""

    if word:
        if word in _AMB or word in _AMB_LAT:
            word_res = ("", 0.0)
        elif word in _F_RU or word in _F_LAT:
            word_res = ("f", 0.95)
        elif word in _M_RU or word in _M_LAT:
            word_res = ("m", 0.95)
        elif re.fullmatch(r"[а-яіїєґ]+", word):
            word_res = _cyr_rule(word)
        elif re.fullmatch(r"[a-z]+", word):
            word_res = _lat_rule(word)
        else:
            word_res = ("", 0.0)
    else:
        word_res = ("", 0.0)

    if word_res[1] >= 0.8:
        return word_res

    # фамилия: Иванова / Иванов
    sur = lt[-1] if lt else (ft[-1] if len(ft) > 1 else "")
    sur_res = ("", 0.0)
    if sur and re.fullmatch(r"[а-яіїєґ]+", sur):
        if re.search(r"(ова|ева|ина|ына|ская|цкая)$", sur):
            sur_res = ("f", 0.8)
        elif re.search(r"(ов|ев|ин|ын|ский|цкий)$", sur) and len(sur) > 3:
            sur_res = ("m", 0.75)
    elif sur and re.fullmatch(r"[a-z]+", sur):
        if re.search(r"(ova|eva|ina|skaya)$", sur):
            sur_res = ("f", 0.8)
        elif re.search(r"(ov|ev|sky|skiy)$", sur) and len(sur) > 3:
            sur_res = ("m", 0.75)

    return max([word_res, sur_res], key=lambda x: x[1])


def _cyr_rule(w: str) -> tuple:
    if len(w) < 3:
        return ("", 0.0)
    if w.endswith(("а", "я")):
        return ("f", 0.62)
    if w.endswith(("ий", "ей", "ай", "ой", "ый")):
        return ("m", 0.7)
    if w.endswith(("ик", "ек", "ок")):
        return ("m", 0.6)
    if w[-1] in "бвгджзклмнпрстфхцчшщ":
        return ("m", 0.7)
    if w.endswith("ь"):
        return ("", 0.0)
    return ("", 0.0)


def _lat_rule(w: str) -> tuple:
    if len(w) < 4:
        return ("", 0.0)
    if w.endswith(("ia", "ya", "ina", "ella", "etta", "ine", "elle")):
        return ("f", 0.6)
    if w.endswith("a") and not w.endswith(("ka", "ta", "sha")):
        return ("f", 0.5)
    return ("", 0.0)


# ============================================================
# ПОДПИСИ -> СВЯЗЬ
# ============================================================


def _norm(text: str) -> str:
    t = (text or "").lower().replace("ё", "е")
    t = re.sub(r"(.)\1{2,}", r"\1\1", t)  # «любллюю» -> два повтора максимум
    return re.sub(r"\s+", " ", t).strip()


def _w(p: str) -> str:
    """Слово целиком (кириллица/латиница/цифры)."""
    return rf"(?<![\w]){p}(?![\w])"


def _rx(*parts: str):
    return re.compile("|".join(_w(p) for p in parts), re.I)


# ---- семья: (роль, пол цели-в-этой-роли, regex) — обращение «кому» ----
_FAMILY_TO = [
    ("mother", "f", _rx(r"мам(?:а|е|у|ы|ой|очк\w*|уль\w*|ул\w*|ик\w*|к[аеиу])", r"мати", r"mom(?:my)?", r"mum(?:my)?", r"мамі")),
    ("father", "m", _rx(r"пап(?:а|е|у|ы|ой|очк\w*|уль\w*|ул\w*)", r"бат(?:я|е|ю|ей)", r"отц(?:у|а|е|ом)", r"dad(?:dy)?", r"татов[иі]", r"тату?лик")),
    ("daughter", "f", _rx(r"доч(?:ь|ери|ку|ен\w*|ур\w*|к\w*)", r"daughter", r"доньц\w*")),
    ("son", "m", _rx(r"сын(?:у|ок|ку|уле|очк\w*|ишк\w*|а)?", r"сынул\w*", r"сыночк\w*", r"сину", r"son")),
    ("brother", "m", _rx(r"брат(?:у|ик\w*|ишк\w*|ец|ок)?", r"братуш\w*", r"брателл\w*", r"brother")),
    ("sister", "f", _rx(r"сестр(?:е|а|у|ичк\w*|енк\w*|ен\w*|ице|уш\w*)", r"сеструх\w*", r"сестрен\w*", r"систер", r"sister")),
    ("grandma", "f", _rx(r"бабушк\w*", r"бабуль\w*", r"баб(?:а|е|у)")),
    ("grandpa", "m", _rx(r"дедушк\w*", r"дедуль\w*", r"деду(?:ля|шке|ле)")),
    ("aunt", "f", _rx(r"тет(?:я|е|ю|ь)", r"тетк\w*", r"тётя")),
    ("uncle", "m", _rx(r"дяд(?:я|е|ю|ь)", r"дядьк\w*")),
]
# «бро» / «братан» вынесены в _BRO: это не обязательно родной брат

# Именительный падеж («мама», «брат») — это просто слово: «мама ама криминал» не обращение к маме.
# Такое слово считается родством только как обращение: «Мама, ...», «моя мама», «..., мама».
# Косвенные формы («маме», «брату», «сестре») — уже адресат и принимаются всегда.
_FAMILY_NOM = re.compile(
    r"мам(?:а|очка|уля|улька|ка|ик|уська)|мать|mom(?:my)?|mum(?:my)?|"
    r"пап(?:а|очка|уля|улька)|батя|отец|dad(?:dy)?|тату?лик?|"
    r"доч(?:ь|ка|енька|ура)|daughter|сын(?:ок|очек|ишка|уля)?|son|"
    r"брат(?:ик|ишка|ец|ок|уха|ан)?|brother|"
    r"сестр(?:а|ичка|енка|уха|ица|енька)|sister|систер|"
    r"бабушка|бабуля|баба|дедушка|дедуля|дед|тетя|тетка|дядя|дядька",
    re.I,
)
_ANY_EMOJI = re.compile("[\U0001F000-\U0010FFFF\u2190-\u2BFF\u2600-\u27BF\uFE00-\uFE0F\u200d]")
_POSSESSIVE_BEFORE = re.compile(
    r"(?:мо(?:я|й|ей|ему|ю|его)|твоя|твой|любим\w+|дорог\w+|родн\w+|лучш\w+|самая|самый)\s*$"
)


def _family_match(rx, t: str):
    """Совпадение роли, только если слово — адресат, а не просто слово в тексте."""
    for m in rx.finditer(t):
        word = m.group(0)
        if not _FAMILY_NOM.fullmatch(word):
            return m
        before = t[: m.start()]
        after = _ANY_EMOJI.sub("", t[m.end():]).strip()
        if _POSSESSIVE_BEFORE.search(before):
            return m
        if not _ANY_EMOJI.sub("", before).strip() and (not after or re.match(r"[,!.:;—–\-]", after)):
            return m
        if not after.strip(" !.?") and re.search(r"[,—–\-]\s*$", before):
            return m
    return None

# ---- «папик» — это НЕ отец, а спонсор/партнёр (сленг) ----
_PAPIK = _rx(r"папик\w*", r"sugar\s*daddy", r"sugardaddy", r"спонсор\w*")

# ---- так называет себя отправитель: «твоя мама», «от сестры» ----
_FAMILY_FROM = [
    ("mother", "f", re.compile(r"(?:от|твоя|твоей|твоей от)\s+(?:любимой\s+|родной\s+)?мам[аыи]\b|\bтвоя\s+мам[аыи]\b", re.I)),
    ("father", "m", re.compile(r"(?:от|твой|твоего)\s+(?:любимого\s+|родного\s+)?(?:пап[аы]|бат[яи])\b|\bтвой\s+пап[аы]\b", re.I)),
    ("sister", "f", re.compile(r"(?:от|твоя|твоей)\s+(?:любимой\s+|родной\s+|младшей\s+|старшей\s+)?сестр\w*", re.I)),
    ("brother", "m", re.compile(r"(?:от|твой|твоего)\s+(?:любимого\s+|родного\s+|младшего\s+|старшего\s+)?брат\w*", re.I)),
    ("daughter", "f", re.compile(r"(?:от|твоя|твоей)\s+(?:любимой\s+)?доч\w*", re.I)),
    ("son", "m", re.compile(r"(?:от|твой|твоего)\s+(?:любимого\s+)?сын\w*", re.I)),
]

# ---- пара ----
_PARTNER_STRONG = [
    # (роль, пол отправителя, если подпись «от него/неё»; regex)
    ("wife", "f", _rx(r"жен(?:а|е|ушк\w*|у|ой)", r"wife", r"wifey", r"жинк\w*")),
    ("husband", "m", _rx(r"муж(?:у|а|ем)?", r"husband", r"hubby")),
    # «девушке/парню» как обращение к незнакомым — не пара; нужно «моей/любимой/единственной ...»
    ("girlfriend", "f", re.compile(
        _w(r"(?:мо(?:ей|я)|любим\w+|единственн\w+|свое(?:й|я))\s+(?:\w+\s+)?девушк\w*")
        + "|" + _w(r"girlfriend") + "|" + _w(r"gf"), re.I)),
    ("boyfriend", "m", re.compile(
        _w(r"(?:мо(?:ему|й)|любим\w+|единственн\w+|свое(?:му|й))\s+(?:\w+\s+)?(?:парн(?:ю|я|ем)|парень)")
        + "|" + _w(r"boyfriend") + "|" + _w(r"bf"), re.I)),
    ("fiance", "", _rx(r"жених\w*", r"невест\w*", r"fianc\w*")),
    ("half", "", _rx(r"половинк\w*", r"втор\w+ половин\w*", r"soulmate", r"любимой женщин\w*", r"любимому мужчин\w*", r"годовщин\w*", r"мес(?:яц|яца|яцев)\s+вместе", r"с\s+14\s+февраля", r"валентинк\w*", r"валентинов\w*", r"день\s+святого\s+валентина")),
]
_PARTNER_SELF = re.compile(
    r"(?:от\s+(?:твоего|твоей)\s+(?:мужа|жены|парня|девушки))|(?:твоя\s+(?:жена|девушка|любимая))|(?:твой\s+(?:муж|парень|любимый))", re.I
)

# ---- друзья ----
_BESTIE_STRONG = re.compile(
    _w(r"лучш\w*\s+(?:\w+\s+)?(?:друг|подруг|человек|бро|сис|сестр|брат)\w*")
    + "|" + _w(r"bestie") + "|" + _w(r"bestfriend") + "|" + _w(r"best friend") + "|" + _w(r"bff")
    + "|" + _w(r"самому близк\w*") + "|" + _w(r"самой близк\w*"),
    re.I,
)
_BRO = _rx(r"бро+", r"bro", r"бруда", r"bruh", r"братан\w*", r"братиш\w*", r"бротиш\w*")
_SIS = _rx(r"сис", r"sis", r"сестрен\w*", r"сестренк\w*", r"сисси")
# только формы-обращения (дательный/звательный): «другу», «подруге», а не «сын маминой подруги»
_FRIEND_M = _rx(r"друг(?:у|ом|е)", r"друж\w*", r"дружище", r"дружок", r"дружбан\w*", r"friend", r"приятел\w*")
_FRIEND_F = _rx(r"подруг(?:е|ой|у)", r"подружк(?:е|ой|у|а)")

# ---- нежность: сильные слова пары vs мягкие (мягкие говорят и друзьям, и семье) ----
_ROMANCE_STRONG = re.compile(
    "|".join(
        [
            _w(r"люблю\w*"), _w(r"любим(?:ая|ый|ой|ую|ому|ка|ки|ок|ку)"), _w(r"любов\w*"),
            _w(r"кохаю"), _w(r"кохан\w*"), _w(r"love\w*"), _w(r"babe"), _w(r"bae"),
            _w(r"мо[яйюе]\s+(?:любим\w+|сладк\w+|жизн\w+)"), _w(r"мой человек"), _w(r"моя вселенная"),
            _w(r"ты мо[яй]"), _w(r"обожаю\s+тебя"),
        ]
    ),
    re.I,
)
_ROMANCE_SOFT = re.compile(
    "|".join(
        [
            _w(r"обожаю\w*"), _w(r"скуча\w*"), _w(r"соскуч\w*"), _w(r"целую\w*"), _w(r"цем\w*"), _w(r"чмок\w*"), _w(r"мур+\w*"),
            _w(r"baby"),
            _w(r"зай(?:ка|ке|ку|ки|ц|чик\w*|чонок)"), _w(r"заюш\w*"), _w(r"зай"),
            _w(r"кот(?:ик|ику|ика|ёнок|енок|еночек|ям)"), _w(r"кошечк\w*"), _w(r"кисуль\w*"), _w(r"киска\w*"),
            _w(r"солнышк\w*"), _w(r"солнце"), _w(r"малыш\w*"),
            _w(r"лапуль\w*"), _w(r"лапочк\w*"), _w(r"лапушк\w*"), _w(r"лапшк\w*"), _w(r"лапш[аеиу]"), _w(r"лпшк\w*"), _w(r"лапс\w*"),
            _w(r"пупс\w*"), _w(r"детка"), _w(r"деточк\w*"), _w(r"принцесс\w*"), _w(r"красотк\w*"),
            _w(r"сердечк\w*"), _w(r"сердце"),
            _w(r"радост\w*"), _w(r"навсегда"), _w(r"навеки"),
            _w(r"с тобой"),
        ]
    ),
    re.I,
)
_CONGRATS_EMOJI = re.compile("[🎂🎉🎊🥳🎈🍾🥂]")

# Названия эмодзи — только чтобы ПОКАЗАТЬ, какое эмодзи стояло. Роль они не определяют.
_EMOJI_NAMES = {
    "❤": "красное сердце", "♥": "сердце", "🧡": "оранжевое сердце", "💛": "жёлтое сердце", "💚": "зелёное сердце",
    "💙": "синее сердце", "💜": "фиолетовое сердце", "🖤": "чёрное сердце", "🤍": "белое сердце", "🤎": "коричневое сердце",
    "🩷": "розовое сердце", "🩵": "голубое сердце", "🩶": "серое сердце", "💕": "два сердца", "💞": "вращающиеся сердца",
    "💓": "бьющееся сердце", "💗": "растущее сердце", "💖": "блестящее сердце", "💘": "сердце со стрелой",
    "💝": "сердце с бантом", "💟": "сердце-украшение", "❣": "сердечный восклицательный знак", "💌": "любовное письмо",
    "🥰": "влюблённый смайл", "😍": "глаза-сердечки", "😘": "воздушный поцелуй", "😻": "кот с сердечками", "🥺": "умоляющий смайл",
    "🫶": "руки-сердечко", "💋": "поцелуй", "💍": "кольцо", "💑": "пара с сердцем", "💏": "поцелуй пары",
    "🤝": "рукопожатие", "🔥": "огонь", "💪": "сила", "🫂": "объятия", "🎂": "торт", "🎉": "праздник", "🎊": "конфетти",
    "🥳": "праздничный смайл", "🎈": "шарик", "🍾": "шампанское", "🥂": "бокалы", "🎁": "подарок", "🌹": "роза",
    "💐": "букет", "🎄": "ёлка", "☃": "снеговик", "⛄": "снеговик", "❄": "снежинка", "⭐": "звезда", "✨": "искры",
    "😂": "смех до слёз", "😊": "улыбка", "😁": "широкая улыбка", "🙏": "спасибо", "👍": "класс", "👑": "корона",
    "🐻": "мишка", "🧸": "плюшевый мишка", "🦋": "бабочка", "🌸": "цветок", "😎": "крутой смайл", "😈": "чертёнок",
}
_VARIATION = re.compile("[\uFE0E\uFE0F\u200d]")


def describe_emojis(text: str, limit: int = 3) -> list:
    """Названия эмодзи из текста (без повторов, не больше limit)."""
    seen: list = []
    for ch in _VARIATION.sub("", text or ""):
        name = _EMOJI_NAMES.get(ch)
        if name and name not in seen:
            seen.append(name)
        elif not name and _ANY_EMOJI.match(ch) and "эмодзи" not in seen and not seen:
            seen.append("эмодзи")
        if len(seen) >= limit:
            break
    return seen


_DEAR_WORDS = re.compile(
    "|".join(
        [
            _w(r"родн(?:ой|ая|ому|ую|ым|ое)"), _w(r"дорог(?:ой|ая|ому|ую)"), _w(r"ценю\w*"), _w(r"близк\w*"),
            _w(r"спасибо что ты есть"), _w(r"благодар\w*"), _w(r"уважаю\w*"), _w(r"счастья\s+тебе"),
            _w(r"моя\s+опора"), _w(r"мой\s+(?:самый|лучший)"), _w(r"крестн\w*"),
        ]
    ),
    re.I,
)
_GREET_WORDS = re.compile(
    "|".join(
        [
            _w(r"с\s+(?:днем|днём|др|днюх\w*|днюш\w*)"), _w(r"с\s+д\.?р\.?"), _w(r"поздравля\w*"), _w(r"happy\s+birthday"), _w(r"hbd"), _w(r"хбд"),
            _w(r"с\s+праздник\w*"), _w(r"с\s+нов\w+\s+год\w*"), _w(r"с\s+н\.?г\.?"), _w(r"с\s+ng"), _w(r"с\s+рождеств\w*"), _w(r"merry\s+christmas"), _w(r"happy\s+new\s+year"), _w(r"с\s+рожд\w*"), _w(r"с\s+8\s+март\w*"), _w(r"с\s+23\s+феврал\w*"),
            _w(r"с\s+юбиле\w*"), _w(r"спасибо"), _w(r"thanks?"), _w(r"thank\s+you"), _w(r"удачи"), _w(r"ура+"), _w(r"з\s+днем\s+народження"),
            _w(r"здоровья"), _w(r"счастья"), _w(r"успехов"), _w(r"с\s+победой"), _w(r"молодец"),
        ]
    ),
    re.I,
)

# ---- «я скучала / я рад» -> пол отправителя ----
_SELF_F = re.compile(
    r"(?<![\w])я(?:\s+[\w]+){0,2}\s+(?:[\w]+(?:ла|лась)|рада|готова|благодарна|влюблена|должна|уверена|счастлива)(?![\w])", re.I
)
_SELF_M = re.compile(
    r"(?<![\w])я(?:\s+[\w]+){0,2}\s+(?:[\w]+(?:л|лся)|рад|готов|благодарен|влюблен|должен|уверен|счастлив)(?![\w])", re.I
)
_SIGN_F = re.compile(r"(?<![\w])твоя(?:\s+(?:навсегда|навеки|[а-я]+))?\W*$", re.I)
_SIGN_M = re.compile(r"(?<![\w])твой(?:\s+(?:навсегда|навеки|[а-я]+))?\W*$", re.I)
_FEM_ADJ_SELF = re.compile(_w(r"любящая") + "|" + _w(r"твоя\s+навсегда"), re.I)
_MASC_ADJ_SELF = re.compile(_w(r"любящий") + "|" + _w(r"твой\s+навсегда"), re.I)

# обращения, выдающие пол ПОЛУЧАТЕЛЯ (без роли)
_TARGET_F = re.compile(
    "|".join(
        [
            _w(r"принцесс\w*"), _w(r"красотк\w*"), _w(r"малышк\w*"), _w(r"зайк[аеу]"), _w(r"кисуль\w*"), _w(r"кошечк\w*"),
            _w(r"любим(?:ой|ая|ую)"), _w(r"родн(?:ой|ая|ую)\s+(?:моя)?"), _w(r"дорог(?:ой|ая|ую)\s+(?:подруг\w+|сестр\w+|мам\w+)"),
            _w(r"лучшей"), _w(r"прекрасной"), _w(r"девочк\w*"), _w(r"девушк\w*"), _w(r"сис"), _w(r"sis"), _w(r"королев\w*"),
        ]
    ),
    re.I,
)
_TARGET_M = re.compile(
    "|".join(
        [
            _w(r"красавчик\w*"), _w(r"малыш(?:у)"), _w(r"котик\w*"), _w(r"зайц\w*"), _w(r"заю"), _w(r"любим(?:ому|ый)"),
            _w(r"родному"), _w(r"дорогому"), _w(r"лучшему"), _w(r"мужик\w*"), _w(r"парн(?:ю|я)"), _w(r"бро+"), _w(r"bro"), _w(r"братан\w*"),
            _w(r"король"), _w(r"мальчик\w*"), _w(r"бруда"), _w(r"дружище"),
        ]
    ),
    re.I,
)


def read_caption(raw: str) -> Read:
    """Разбирает одну подпись."""
    text = (raw or "").strip()
    out = Read(text=text)
    if not text:
        return out
    t = _norm(text)

    # пол отправителя по грамматике
    sg = ""
    if _SELF_F.search(t) or _FEM_ADJ_SELF.search(t) or _SIGN_F.search(t):
        sg = "f"
    elif _SELF_M.search(t) or _MASC_ADJ_SELF.search(t) or _SIGN_M.search(t):
        sg = "m"
    out.sender_gender = sg

    # пол получателя по обращениям
    tg_f = len(_TARGET_F.findall(t))
    tg_m = len(_TARGET_M.findall(t))

    kind = "other"
    role = ""
    explicit = False
    direction = "to"
    slang = ""

    # 1) явная пара
    for r, sgender, rx in _PARTNER_STRONG:
        if rx.search(t):
            kind, role, explicit = "partner", r, True
            # «жене» -> цель = жена, отправитель = муж (и наоборот)
            if r == "wife":
                tg_f += 3
            elif r == "husband":
                tg_m += 3
            elif r == "girlfriend":
                tg_f += 3
            elif r == "boyfriend":
                tg_m += 3
            break
    if kind != "partner" and _PARTNER_SELF.search(t):
        kind, role, explicit, direction = "partner", "half", True, "from"
    # «моему папику» — получатель папик (мужчина), отправитель — не дочь!
    if kind != "partner" and _PAPIK.search(t):
        kind, role, explicit = "partner", "papik", True
        tg_m += 3

    # 2) семья
    if kind not in ("partner",):
        fam = None
        for r, g, rx in _FAMILY_FROM:
            if rx.search(t):
                fam = (r, g, "from")
                break
        if fam is None:
            for r, g, rx in _FAMILY_TO:
                if _family_match(rx, t):
                    fam = (r, g, "to")
                    break
        if fam:
            kind, role, direction = "family", fam[0], fam[2]
            if fam[2] == "to":
                if fam[1] == "f":
                    tg_f += 3
                else:
                    tg_m += 3
            else:
                out.sender_gender = out.sender_gender or fam[1]

    # 3) друзья
    if kind not in ("partner", "family"):
        has_bestie = bool(_BESTIE_STRONG.search(t))
        has_friend_f = bool(_FRIEND_F.search(t))
        has_friend_m = bool(_FRIEND_M.search(t))
        bro = bool(_BRO.search(t))
        sis = bool(_SIS.search(t))
        if has_friend_f:
            tg_f += 3
        if has_friend_m and not has_friend_f:
            tg_m += 2
        if has_bestie or bro or sis:
            kind = "bestie"
        elif has_friend_f or has_friend_m:
            kind = "friend"
        if bro:
            slang = "bro"
            tg_m += 2
        elif sis:
            slang = "sis"
            tg_f += 2

    # 4) нежность (только слова! эмодзи роль не определяют)
    if kind in ("other",):
        has_letters = bool(re.search(r"[a-zа-я0-9]", t))
        if _ROMANCE_STRONG.search(t):
            kind = "romance"
        elif _DEAR_WORDS.search(t) or _ROMANCE_SOFT.search(t):
            kind = "dear"
        elif _GREET_WORDS.search(t):
            kind = "greet"
        elif not has_letters:
            # только эмодзи/символы: показываем, какое именно, но близость не выдумываем
            kind = "emoji" if _ANY_EMOJI.search(text) else "other"
        elif _CONGRATS_EMOJI.search(text):
            kind = "greet"

    out.emoji = describe_emojis(text)
    out.kind, out.role, out.explicit, out.direction, out.slang = kind, role, explicit, direction, slang
    if tg_f != tg_m:
        out.target_gender = "f" if tg_f > tg_m else "m"
    return out


# ============================================================
# ПОЛ / ОЦЕНКА
# ============================================================


def _decide(votes: dict) -> tuple:
    m, f = votes.get("m", 0.0), votes.get("f", 0.0)
    if max(m, f) < 0.5 or abs(m - f) < 0.25:
        return ""
    return "m" if m > f else "f"


def decide_sender_gender(first: str, last: str, reads: Iterable[Read]) -> tuple:
    """(gender, source): source = name | text. Грамматика подписей сильнее неуверенного имени."""
    name_g, name_c = guess_name_gender(first, last)
    text_votes = {"m": 0.0, "f": 0.0}
    for r in reads:
        if r.sender_gender:
            text_votes[r.sender_gender] += 0.8
    votes = {"m": min(text_votes["m"], 1.6), "f": min(text_votes["f"], 1.6)}
    if name_g:
        votes[name_g] += name_c
    g = _decide(votes)
    if not g:
        return "", ""
    if name_g == g and (name_c >= 0.8 or text_votes[g] == 0):
        return g, "name"
    return g, "text"


def decide_target_gender(first: str, last: str, all_reads: Iterable[Read]) -> tuple:
    name_g, name_c = guess_name_gender(first, last)
    votes = {"m": 0.0, "f": 0.0}
    if name_g:
        votes[name_g] += name_c
    cap_votes = {"m": 0.0, "f": 0.0}
    for r in all_reads:
        if r.target_gender:
            cap_votes[r.target_gender] += 0.7
    votes["m"] += min(cap_votes["m"], 2.1)
    votes["f"] += min(cap_votes["f"], 2.1)
    g = _decide(votes)
    if not g:
        return "", ""
    if name_g == g and name_c >= 0.8:
        return g, "name"
    return g, ("text" if cap_votes[g] > 0 else "name")


# базовая «близость» по типу связи
_BASE = {
    "partner": 94, "family": 88, "romance": 86, "bestie": 80, "dear": 70,
    "friend": 66, "greet": 42, "emoji": 36, "other": 34, "none": 26,
}


def _opposite(g: str) -> str:
    return {"m": "f", "f": "m"}.get(g, "")


def effective_kind(read: Read, sg: str, tg: str) -> str:
    """Пара бывает только разнополой: у девушки не может быть девушки, у парня — парня.

    Если пол обоих известен и совпадает, «пара» превращается в близкую дружбу.
    """
    if read.kind in ("romance", "partner") and sg and tg and sg == tg:
        return "dear"
    # Пол отправителя неизвестен — пару по мягкой нежности («любимой», «люблю») не выдумываем:
    # такое пишут и подругам, и родным. Явные слова пары («жене», «моему парню») остаются.
    if read.kind == "romance" and not sg:
        return "dear"
    return read.kind


def _pick_best(reads: list, sg: str, tg: str) -> tuple:
    best, best_base = None, -1
    for r in reads:
        k = effective_kind(r, sg, tg)
        base = _BASE.get(k, 0)
        # явная пара чуть выше мягкой
        if k == "partner" and r.explicit:
            base += 2
        if base > best_base:
            best, best_base = r, base
    return best, best_base


# ============================================================
# МЕТКИ (по полу отправителя!)
# ============================================================

CAT_TITLES = {
    "love": "Любовь",
    "family": "Семья",
    "bestie": "Близкие",
    "friend": "Друзья",
    "known": "Знакомые",
}


def _soften(raw: float) -> float:
    """Плавное насыщение к 99%, чтобы сильные связи не слипались в «99% / 99% / 99%»."""
    if raw <= 80:
        return max(1.0, raw)
    return min(99.0, 80 + 19 * (1 - math.exp(-(raw - 80) / 30)))


def make_label(read: Optional[Read], sg: str, tg: str) -> tuple:
    """(подпись роли, категория) — формулировка зависит от пола отправителя."""

    def by(m, f, n):
        return m if sg == "m" else f if sg == "f" else n

    if read is None or read.kind in ("none", "other"):
        return by("Знакомый", "Знакомая", "Знакомый"), "known"

    if read.kind == "emoji":
        return "Эмодзи", "known"   # какое именно — видно в строке подписи

    kind = effective_kind(read, sg, tg)

    if kind == "partner":
        if read.role == "papik":
            return by("Малыш", "Малышка", "Партнёр"), "love"
        if read.role in ("wife", "husband"):
            if sg:
                return by("Муж", "Жена", ""), "love"
            return ("Жена" if read.role == "husband" else "Муж"), "love"
        if read.role == "fiance":
            return by("Жених", "Невеста", "Партнёр"), "love"
        if sg:
            return by("Парень", "Девушка", ""), "love"
        if read.role in ("girlfriend", "boyfriend") and read.direction == "to":
            return ("Парень" if read.role == "girlfriend" else "Девушка"), "love"
        return "Партнёр", "love"

    if kind == "family":
        role, d = read.role, read.direction
        if d == "from":
            names = {
                "mother": "Мама", "father": "Папа", "sister": "Сестра", "brother": "Брат",
                "daughter": "Дочь", "son": "Сын",
            }
            return names.get(role, "Родственник"), "family"
        if role in ("mother", "father"):
            return by("Сын", "Дочь", "Ребёнок"), "family"
        if role in ("son", "daughter"):
            return by("Папа", "Мама", "Родитель"), "family"
        if role in ("brother", "sister"):
            return by("Брат", "Сестра", "Брат / сестра"), "family"
        if role in ("grandma", "grandpa"):
            return by("Внук", "Внучка", "Внук / внучка"), "family"
        if role in ("aunt", "uncle"):
            return by("Племянник", "Племянница", "Племянник"), "family"
        return "Родственник", "family"

    if kind == "bestie":
        if read.slang == "bro" and sg == "m":
            return "Бро", "bestie"
        if read.slang == "sis" and sg == "f":
            return "Сис", "bestie"
        return by("Лучший друг", "Лучшая подруга", "Близкий человек"), "bestie"

    if kind == "romance":
        if sg:
            return by("Парень", "Девушка", ""), "love"
        return "Партнёр", "love"

    if kind == "dear":
        return by("Близкий друг", "Близкая подруга", "Близкий человек"), "bestie"

    if kind == "friend":
        return by("Друг", "Подруга", "Приятель"), "friend"

    return by("Знакомый", "Знакомая", "Знакомый"), "known"


# ============================================================
# СБОРКА ЦЕПОЧКИ
# ============================================================


def build_chain(
    target_id: int,
    target_first: str,
    target_last: str,
    gifts: list,
    max_people: int = 8,
) -> Chain:
    """Главная функция: GiftRecord[] -> Chain."""
    by_sender: dict = {}
    hidden = Person(user_id=None, hidden=True)
    all_reads = []
    unique_total = 0
    signed_total = 0

    for g in gifts:
        text = (g.text or "").strip()
        rd = read_caption(text) if text else Read(kind="none")
        if text:
            signed_total += 1
            all_reads.append(rd)
        if g.unique:
            unique_total += 1

        if g.sender_id is None:
            p = hidden
        else:
            p = by_sender.get(g.sender_id)
            if p is None:
                p = Person(
                    user_id=g.sender_id,
                    first_name=g.sender_first or "",
                    last_name=g.sender_last or "",
                    username=g.sender_username or "",
                )
                by_sender[g.sender_id] = p
        p.gifts += 1
        p.stars += int(g.stars or 0)
        if g.unique:
            p.unique += 1
        if text:
            p.signed += 1
            p.captions.append(text)
        p.reads.append(rd)

    tg, tg_src = decide_target_gender(target_first, target_last, all_reads)

    people = list(by_sender.values())
    if hidden.gifts:
        people.append(hidden)

    for p in people:
        if p.hidden:
            p.gender, p.gender_src = "", ""
        else:
            p.gender, p.gender_src = decide_sender_gender(p.first_name, p.last_name, p.reads)
        best, base = _pick_best(p.reads, p.gender, tg)
        p.label, p.category = make_label(best, p.gender, tg)
        if p.hidden and not p.captions:
            p.label, p.category = "Аноним", "known"
        score = max(base, 0) if base >= 0 else _BASE["none"]
        score += min(10.0, 4.0 * math.log1p(max(p.gifts - 1, 0)))
        score += min(6.0, p.signed * 1.2)
        score += min(6.0, p.stars / 300.0)
        score += min(4.0, p.unique * 2.0)
        p.score = _soften(score)
        # подпись, которая определила роль
        if best is not None and best.text:
            p.best_caption = best.text
            p.best_emoji = list(best.emoji)
        elif p.captions:
            p.best_caption = p.captions[0]
            first = next((r for r in p.reads if r.text), None)
            p.best_emoji = list(first.emoji) if first else []

    people.sort(key=lambda x: (-x.score, -x.gifts, x.user_id or 0))

    return Chain(
        target_id=target_id,
        target_gender=tg,
        target_gender_src=tg_src,
        people=people[: max(1, max_people)],
        total_gifts=len(gifts),
        signed_gifts=signed_total,
        unique_gifts=unique_total,
        senders=len(by_sender) + (1 if hidden.gifts else 0),
        shown=min(len(people), max(1, max_people)),
    )


def build_links(chain: Chain, sub_records: dict, max_people: int = 3) -> list:
    """Второе звено. sub_records: {user_id: list[GiftRecord] | None}.

    None — подарки этого человека недоступны (скрыты / ошибка API).
    Для каждого человека первого звена строится своя мини-цепочка:
    кто дарил ему и кем он ему приходится.
    """
    links = []
    for owner in chain.people:
        if owner.hidden or owner.user_id not in sub_records:
            continue
        records = sub_records[owner.user_id]
        if records is None:
            links.append(Link(owner=owner, note="подарки скрыты"))
            continue
        if not records:
            links.append(Link(owner=owner, note="подарков нет"))
            continue
        sub = build_chain(owner.user_id, owner.first_name, owner.last_name, records, max_people)
        links.append(Link(owner=owner, people=sub.people, total_gifts=sub.total_gifts))
    chain.links = links
    return links


# ============================================================
# АДАПТЕР Telegram OwnedGift -> GiftRecord
# ============================================================


def records_from_owned(owned_gifts: Iterable) -> list:
    """Преобразует объекты python-telegram-bot (OwnedGiftRegular / OwnedGiftUnique)."""
    out = []
    for og in owned_gifts:
        gift = getattr(og, "gift", None)
        sender = getattr(og, "sender_user", None)
        gtype = getattr(og, "type", "") or ""
        text = (getattr(og, "text", None) or "").strip()
        stars = 0
        if gtype != "unique":
            stars = int(getattr(gift, "star_count", 0) or 0)
        out.append(
            GiftRecord(
                sender_id=getattr(sender, "id", None) if sender else None,
                sender_first=(getattr(sender, "first_name", "") or "") if sender else "",
                sender_last=(getattr(sender, "last_name", "") or "") if sender else "",
                sender_username=(getattr(sender, "username", "") or "") if sender else "",
                text=text,
                stars=stars,
                unique=(gtype == "unique"),
            )
        )
    return out
