"""Рендер баннера «Цепочка близости» для команды .friendlist.

render_friendlist(...) -> PNG-байты. Все размеры ниже — «логические» пиксели;
рисуется в SCALE раз крупнее и сжимается LANCZOS (гладкие края и текст).
"""
from __future__ import annotations

import io
import math
import re
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from friendlist import CAT_TITLES, Chain, Link, Person

SCALE = 2
W = 1400
MARGIN = 44
HEADER_H = 196
ROW_H = 104
PITCH = 116
FOOTER_H = 112
LINK_TITLE_H = 84
LINK_H = 150
LINK_GAP = 16
CARD_X0, CARD_X1 = MARGIN, MARGIN + 330
CARD_H = 656
HUB_X = 436
PILL_X0, PILL_X1 = 504, W - MARGIN

BG_TOP = (13, 17, 33)
BG_BOT = (7, 9, 19)
CARD_BG = (19, 26, 47)
PILL_BG = (21, 29, 51)
TEXT = (240, 244, 255)
MUTED = (138, 149, 178)
GOLD = (255, 200, 87)
TRACK = (35, 45, 74)

GENDER_RGB = {"f": (255, 126, 182), "m": (94, 168, 255), "": (160, 170, 196)}
GENDER_GLYPH = {"f": "\u2640", "m": "\u2642"}
CAT_RGB = {
    "love": (255, 92, 138),
    "family": (255, 176, 32),
    "bestie": (167, 139, 250),
    "friend": (52, 211, 153),
    "known": (148, 163, 184),
}

_EMOJI_RE = re.compile(
    "[\U00010000-\U0010FFFF\u2190-\u2BFF\uFE00-\uFE0F\u200b-\u200f\u202a-\u202e\u2060-\u2064]"
)
_FONT_CACHE: dict = {}
_FONT_FILES = {False: ("DejaVuSans.ttf", "NotoSans-Regular.ttf", "LiberationSans-Regular.ttf", "arial.ttf"),
               True: ("DejaVuSans-Bold.ttf", "NotoSans-Bold.ttf", "LiberationSans-Bold.ttf", "arialbd.ttf")}


def _font_dirs():
    here = Path(__file__).resolve().parent
    return [
        here / "fonts", here,
        Path("/usr/share/fonts/truetype/dejavu"), Path("/usr/share/fonts/dejavu"), Path("/usr/share/fonts/TTF"),
        Path("/usr/share/fonts/truetype/liberation"), Path("/usr/share/fonts/truetype/noto"),
        Path("C:/Windows/Fonts"), Path("/Library/Fonts"), Path("/System/Library/Fonts/Supplemental"),
    ]


def _font(size: float, bold: bool = False):
    key = (round(size * SCALE), bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    font = None
    for d in _font_dirs():
        for name in _FONT_FILES[bold]:
            fp = d / name
            if fp.is_file():
                try:
                    font = ImageFont.truetype(str(fp), key[0])
                    break
                except OSError:
                    continue
        if font:
            break
    if font is None:
        try:
            font = ImageFont.load_default(key[0])
        except TypeError:
            font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", _EMOJI_RE.sub("", text or "")).strip()


def mix(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def S(v):
    return int(round(v * SCALE))


class Ctx:
    def __init__(self, size):
        self.img = Image.new("RGBA", (S(size[0]), S(size[1])), (0, 0, 0, 255))
        self.d = ImageDraw.Draw(self.img)

    def width(self, text, size, bold=False):
        return self.d.textlength(text, font=_font(size, bold)) / SCALE

    def fit(self, text, size, bold, max_w):
        if self.width(text, size, bold) <= max_w:
            return text
        while text and self.width(text + "\u2026", size, bold) > max_w:
            text = text[:-1]
        return text.rstrip() + "\u2026"

    def text(self, x, y, text, size, fill, bold=False, anchor="la"):
        self.d.text((S(x), S(y)), text, font=_font(size, bold), fill=fill, anchor=anchor)

    def rrect(self, box, r, fill=None, outline=None, width=1):
        x0, y0, x1, y1 = box
        self.d.rounded_rectangle((S(x0), S(y0), S(x1), S(y1)), radius=S(r), fill=fill, outline=outline,
                                 width=max(1, S(width)) if outline else 0)

    def ellipse(self, cx, cy, r, fill=None, outline=None, width=1):
        self.d.ellipse((S(cx - r), S(cy - r), S(cx + r), S(cy + r)), fill=fill, outline=outline,
                       width=max(1, S(width)) if outline else 0)

    def paste(self, tile, x, y):
        self.img.alpha_composite(tile, (S(x), S(y)))


# ------------------------------------------------------------
# Фон
# ------------------------------------------------------------

def _background(ctx: Ctx, size, accent):
    w, h = S(size[0]), S(size[1])
    # вертикальный градиент
    col = Image.linear_gradient("L").resize((1, h))
    top = Image.new("RGB", (w, h), BG_TOP)
    bot = Image.new("RGB", (w, h), BG_BOT)
    base = Image.composite(bot, top, col.resize((w, h))).convert("RGBA")
    ctx.img.paste(base, (0, 0))

    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    # золотое свечение справа сверху и цветное — за карточкой цели
    gd.ellipse((w - S(620), -S(300), w + S(160), S(260)), fill=GOLD + (34,))
    cy = S(HEADER_H + (size[1] - HEADER_H - FOOTER_H) / 2)
    gd.ellipse((-S(220), cy - S(380), S(560), cy + S(380)), fill=accent + (38,))
    glow = glow.filter(ImageFilter.GaussianBlur(S(110)))
    ctx.img.alpha_composite(glow)

    # тонкая точечная сетка
    dots = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    dd = ImageDraw.Draw(dots)
    step = S(36)
    for x in range(step // 2, w, step):
        for y in range(step // 2, h, step):
            dd.ellipse((x - 1, y - 1, x + 1, y + 1), fill=(150, 165, 210, 26))
    ctx.img.alpha_composite(dots)
    ctx.d = ImageDraw.Draw(ctx.img)


# ------------------------------------------------------------
# Иконки (векторные — эмодзи шрифт не рисует)
# ------------------------------------------------------------

def icon(ctx: Ctx, kind: str, cx, cy, r, fill):
    d = ctx.d
    X, Y, R = S(cx), S(cy), S(r)
    if kind == "love":
        pts = []
        for i in range(90):
            t = i / 90 * 2 * math.pi
            x = 16 * math.sin(t) ** 3
            y = -(13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t))
            pts.append((X + x / 17 * R, Y + y / 17 * R + R * 0.06))
        d.polygon(pts, fill=fill)
    elif kind == "family":
        d.polygon([(X - R, Y - R * 0.05), (X, Y - R), (X + R, Y - R * 0.05)], fill=fill)
        d.rectangle((X - R * 0.7, Y - R * 0.05, X + R * 0.7, Y + R * 0.9), fill=fill)
        d.rectangle((X - R * 0.2, Y + R * 0.3, X + R * 0.2, Y + R * 0.9), fill=CARD_BG)
    elif kind == "bestie":
        pts = []
        for i in range(10):
            ang = -math.pi / 2 + i * math.pi / 5
            rad = R if i % 2 == 0 else R * 0.45
            pts.append((X + rad * math.cos(ang), Y + rad * math.sin(ang) + R * 0.05))
        d.polygon(pts, fill=fill)
    elif kind == "friend":
        for dx in (-0.45, 0.45):
            d.ellipse((X + dx * R - R * 0.42, Y - R * 0.85, X + dx * R + R * 0.42, Y - R * 0.01), fill=fill)
            d.pieslice((X + dx * R - R * 0.7, Y + R * 0.05, X + dx * R + R * 0.7, Y + R * 1.7), 180, 360, fill=fill)
    elif kind == "gift":
        d.rectangle((X - R * 0.8, Y - R * 0.15, X + R * 0.8, Y + R * 0.9), fill=fill)
        d.rectangle((X - R * 0.95, Y - R * 0.55, X + R * 0.95, Y - R * 0.05), fill=fill)
        d.rectangle((X - R * 0.12, Y - R * 0.55, X + R * 0.12, Y + R * 0.9), fill=CARD_BG)
        d.ellipse((X - R * 0.55, Y - R * 1.0, X - R * 0.02, Y - R * 0.5), outline=fill, width=max(1, S(1.6)))
        d.ellipse((X + R * 0.02, Y - R * 1.0, X + R * 0.55, Y - R * 0.5), outline=fill, width=max(1, S(1.6)))
    else:  # known / hidden — «пузырь» сообщения
        d.rounded_rectangle((X - R, Y - R * 0.8, X + R, Y + R * 0.45), radius=int(R * 0.4), fill=fill)
        d.polygon([(X - R * 0.45, Y + R * 0.3), (X - R * 0.5, Y + R * 0.95), (X + R * 0.1, Y + R * 0.3)], fill=fill)


# ------------------------------------------------------------
# Аватары
# ------------------------------------------------------------

def avatar_tile(avatar_bytes, size, ring_rgb, initial, gender_fill):
    """Круглый аватар с кольцом цвета пола. Возвращает RGBA (size+2*pad)*SCALE."""
    ss = 3
    resample = getattr(Image, "Resampling", Image).LANCZOS
    pad = 6
    total = (size + pad * 2) * SCALE
    big_total = total * ss
    big = Image.new("RGBA", (big_total, big_total), (0, 0, 0, 0))
    bd = ImageDraw.Draw(big)
    ring_w = 4 * SCALE * ss
    bd.ellipse((0, 0, big_total - 1, big_total - 1), fill=ring_rgb + (255,))
    inner = big_total - 2 * ring_w
    bd.ellipse((ring_w, ring_w, ring_w + inner - 1, ring_w + inner - 1), fill=(10, 13, 26, 255))
    gap = ring_w + 3 * SCALE * ss
    ph = big_total - 2 * gap

    photo = None
    if avatar_bytes:
        try:
            im = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
            w, h = im.size
            m = min(w, h)
            im = im.crop(((w - m) // 2, (h - m) // 2, (w - m) // 2 + m, (h - m) // 2 + m)).resize((ph, ph), resample)
            photo = im
        except Exception:
            photo = None
    if photo is None:
        photo = Image.new("RGB", (ph, ph), mix(ring_rgb, (10, 13, 26), 0.72))
        pd = ImageDraw.Draw(photo)
        f = ImageFont.truetype(_font(10, True).path, int(ph * 0.46)) if hasattr(_font(10, True), "path") else _font(30, True)
        pd.text((ph / 2, ph / 2), initial or "?", font=f, fill=mix(ring_rgb, (255, 255, 255), 0.35), anchor="mm")
    mask = Image.new("L", (ph, ph), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, ph - 1, ph - 1), fill=255)
    big.paste(photo, (gap, gap), mask)
    return big.resize((total, total), resample)


def _badge(ctx: Ctx, cx, cy, r, gender):
    if gender not in GENDER_GLYPH:
        return
    col = GENDER_RGB[gender]
    ctx.ellipse(cx, cy, r + 2.5, fill=(10, 13, 26))
    ctx.ellipse(cx, cy, r, fill=col)
    ctx.text(cx, cy + 0.5, GENDER_GLYPH[gender], r * 1.55, (12, 16, 32), bold=True, anchor="mm")


def _rank_badge(ctx: Ctx, cx, cy, r, n, rgb):
    ctx.ellipse(cx, cy, r + 2.5, fill=(10, 13, 26))
    ctx.ellipse(cx, cy, r, fill=rgb)
    ctx.text(cx, cy + 0.5, str(n), r * 1.15, (12, 16, 32), bold=True, anchor="mm")


# ------------------------------------------------------------
# Кривые
# ------------------------------------------------------------

def _bezier(p0, p1, p2, p3, n):
    pts = []
    for i in range(n + 1):
        t = i / n
        u = 1 - t
        x = u ** 3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t ** 3 * p3[0]
        y = u ** 3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t ** 3 * p3[1]
        pts.append((x, y))
    return pts


def _draw_curve(layer_draw, pts, w_start, w_end, c0, c1, alpha=255):
    n = len(pts)
    for i, (x, y) in enumerate(pts):
        t = i / (n - 1)
        col = mix(c0, c1, t) + (alpha,)
        r = (w_start + (w_end - w_start) * t) / 2
        layer_draw.ellipse((S(x - r), S(y - r), S(x + r), S(y + r)), fill=col)


# ------------------------------------------------------------
# Блоки
# ------------------------------------------------------------

def _person_name(p: Person) -> str:
    if p.hidden:
        return "Скрытые отправители"
    name = clean(" ".join(x for x in (p.first_name, p.last_name) if x))
    if name:
        return name
    return f"ID {p.user_id}"


def _initial(name: str) -> str:
    if re.match(r"^ID\s*\d+$", name or ""):
        return "#"
    for ch in name:
        if ch.isalnum():
            return ch.upper()
    return "?"


def _caption_text(p: Person):
    """(текст для строки, есть_подпись). Эмодзи показываются названием: какое именно стояло."""
    cap = clean(p.best_caption)
    emo = ", ".join(p.best_emoji or [])
    if cap and emo:
        return f"\u00ab{cap}\u00bb \u00b7 {emo}", True
    if cap:
        return f"\u00ab{cap}\u00bb", True
    if p.best_caption:
        return (f"эмодзи: {emo}" if emo else "только эмодзи"), True
    return "", False


def _draw_target_card(ctx: Ctx, y0, target, chain: Chain, t_avatar):
    x0, x1 = CARD_X0, CARD_X1
    cx = (x0 + x1) / 2
    ctx.rrect((x0, y0, x1, y0 + CARD_H), 34, fill=CARD_BG, outline=mix(GOLD, CARD_BG, 0.55), width=1.6)
    # золотая тонкая линия сверху
    ctx.rrect((x0 + 26, y0 + 1, x1 - 26, y0 + 5), 2, fill=GOLD)

    g = chain.target_gender
    ring = GENDER_RGB[g]
    name = clean(" ".join(x for x in (target.get("first_name", ""), target.get("last_name", "")) if x)) or f"ID {target['id']}"
    size = 168
    tile = avatar_tile(t_avatar, size, ring, _initial(name), ring)
    ax, ay = cx - size / 2 - 6, y0 + 34
    ctx.paste(tile, ax, ay)
    _badge(ctx, cx + size / 2 - 14, ay + 6 + size - 14, 17, g)

    y = ay + size + 40
    ctx.text(cx, y, ctx.fit(name, 34, True, 290), 34, TEXT, True, "ma")
    y += 46
    uname = target.get("username") or ""
    ctx.text(cx, y, f"@{uname}" if uname else "username не указан", 22, GOLD if uname else MUTED, False, "ma")
    y += 38

    idtxt = f"ID  {target['id']}"
    tw = ctx.width(idtxt, 20, True) + 34
    ctx.rrect((cx - tw / 2, y, cx + tw / 2, y + 36), 18, fill=mix(CARD_BG, (255, 255, 255), 0.07),
              outline=mix(MUTED, CARD_BG, 0.55), width=1)
    ctx.text(cx, y + 18.5, idtxt, 20, TEXT, True, "mm")
    y += 62

    # разделитель
    ctx.d.line((S(x0 + 32), S(y), S(x1 - 32), S(y)), fill=mix(MUTED, CARD_BG, 0.7), width=S(1.4))
    y += 18

    rows = [
        ("Подарков получено", str(chain.total_gifts)),
        ("С подписями", str(chain.signed_gifts)),
        ("Отправителей", str(chain.senders)),
        ("Уникальных", str(chain.unique_gifts)),
    ]
    for label, val in rows:
        ctx.text(x0 + 34, y, label, 20, MUTED, False, "la")
        ctx.text(x1 - 34, y - 1, val, 22, TEXT, True, "ra")
        y += 36
    y += 6
    ctx.d.line((S(x0 + 32), S(y), S(x1 - 32), S(y)), fill=mix(MUTED, CARD_BG, 0.7), width=S(1.4))
    y += 18

    glyph = GENDER_GLYPH.get(g, "")
    gtxt = {"f": "женский", "m": "мужской", "": "не определён"}[g]
    src = {"name": "определён по имени", "text": "определён по подписям", "": "имя и подписи не помогли"}.get(
        chain.target_gender_src, "")
    ctx.text(x0 + 34, y, "Пол", 20, MUTED, False, "la")
    ctx.text(x1 - 34, y - 1, gtxt, 22, TEXT, True, "ra")
    if glyph:
        ctx.text(x1 - 34 - ctx.width(gtxt, 22, True) - 10, y - 3, glyph, 26, ring, True, "ra")
    ctx.text(cx, y + 36, src, 17, MUTED, False, "ma")


def _draw_row(ctx: Ctx, y, rank, p: Person, avatar):
    rgb = CAT_RGB.get(p.category, CAT_RGB["known"])
    x0, x1 = PILL_X0, PILL_X1
    border = mix(rgb, PILL_BG, 0.55)
    ctx.rrect((x0, y, x1, y + ROW_H), 28, fill=PILL_BG, outline=border, width=1.6)
    ctx.rrect((x0 + 1, y + 20, x0 + 6, y + ROW_H - 20), 3, fill=rgb)

    name = _person_name(p)
    ring = GENDER_RGB[p.gender]
    size = 74
    ax = x0 + 26
    tile = avatar_tile(avatar, size, ring, _initial(name) if not p.hidden else "?", ring)
    ctx.paste(tile, ax - 6, y + (ROW_H - size) / 2 - 6)
    cy_av = y + ROW_H / 2
    _badge(ctx, ax + size - 8, cy_av + size / 2 - 8, 12.5, p.gender)
    _rank_badge(ctx, ax + 4, cy_av - size / 2 + 6, 13, rank, rgb)

    right_w = 300
    tx = ax + size + 26
    max_name_w = (x1 - 26 - right_w) - tx
    ctx.text(tx, y + 12, ctx.fit(name, 28, True, max_name_w), 28, TEXT, True, "la")

    if p.hidden:
        sub = "отправитель скрыт"
    else:
        uname = f"@{p.username}" if p.username else "без username"
        sub = f"{uname}   ·   ID {p.user_id}"
    ctx.text(tx, y + 49, ctx.fit(sub, 19, False, max_name_w), 19, MUTED, False, "la")

    cap_txt, has_cap = _caption_text(p)
    if has_cap:
        extra = f"  +{p.signed - 1}" if p.signed > 1 else ""
        extra_w = ctx.width(extra, 18, True) if extra else 0
        shown = ctx.fit(cap_txt, 20, False, max_name_w - extra_w)
        ctx.text(tx, y + 74, shown, 20, mix(rgb, (255, 255, 255), 0.45), False, "la")
        if extra:
            ctx.text(tx + ctx.width(shown, 20, False), y + 75, extra, 18, MUTED, True, "la")
    else:
        ctx.text(tx, y + 74, "без подписи", 20, mix(MUTED, PILL_BG, 0.25), False, "la")

    # правая часть: чип роли, шкала близости, число подарков
    rx1 = x1 - 26
    label = p.label
    lw = min(right_w, ctx.width(label, 22, True) + 28 + 34)
    label = ctx.fit(label, 22, True, lw - 28 - 34)
    cx0 = rx1 - lw
    ctx.rrect((cx0, y + 14, rx1, y + 54), 20, fill=mix(rgb, PILL_BG, 0.78), outline=rgb, width=1.4)
    icon(ctx, p.category if p.category in CAT_RGB else "known", cx0 + 24, y + 34, 8.5, rgb)
    ctx.text(cx0 + 42, y + 34.5, label, 22, mix(rgb, (255, 255, 255), 0.62), True, "lm")

    bar_w = right_w - 62
    bx0 = rx1 - right_w
    by = y + 66
    ctx.rrect((bx0, by, bx0 + bar_w, by + 10), 5, fill=TRACK)
    fw = max(10, bar_w * p.score / 100)
    ctx.rrect((bx0, by, bx0 + fw, by + 10), 5, fill=rgb)
    ctx.text(rx1, by + 5, f"{int(round(p.score))}%", 20, TEXT, True, "rm")

    gtxt = f"подарков: {p.gifts}"
    if p.stars:
        gtxt += f"   \u00b7   {p.stars}\u2605"
    ctx.text(rx1, y + 82, gtxt, 17, MUTED, False, "ra")


def links_section_h(links) -> int:
    if not links:
        return 0
    return LINK_TITLE_H + len(links) * LINK_H + (len(links) - 1) * LINK_GAP + 12


def _mini_pill(ctx: Ctx, x0, y, w, h, p: Person, avatar):
    rgb = CAT_RGB.get(p.category, CAT_RGB["known"])
    ctx.rrect((x0, y, x0 + w, y + h), 22, fill=mix(PILL_BG, (255, 255, 255), 0.03),
              outline=mix(rgb, PILL_BG, 0.6), width=1.4)
    ctx.rrect((x0 + 1, y + 16, x0 + 5, y + h - 16), 2, fill=rgb)
    name = _person_name(p)
    ring = GENDER_RGB[p.gender]
    size = 54
    ax = x0 + 18
    cy = y + h / 2
    tile = avatar_tile(avatar, size, ring, _initial(name) if not p.hidden else "?", ring)
    ctx.paste(tile, ax - 6, cy - size / 2 - 6)
    _badge(ctx, ax + size - 6, cy + size / 2 - 6, 9.5, p.gender)

    tx = ax + size + 16
    right = x0 + w - 14
    pct = f"{int(round(p.score))}%"
    pct_w = ctx.width(pct, 17, True)
    ctx.text(right, y + 14, pct, 17, MUTED, True, "ra")
    ctx.text(tx, y + 12, ctx.fit(name, 20, True, right - pct_w - 10 - tx), 20, TEXT, True, "la")

    label = ctx.fit(p.label, 17, True, right - tx - 28)
    lw = ctx.width(label, 17, True) + 28 + 14
    ctx.rrect((tx, y + 42, tx + lw, y + 68), 13, fill=mix(rgb, PILL_BG, 0.78), outline=rgb, width=1.1)
    icon(ctx, p.category if p.category in CAT_RGB else "known", tx + 15, y + 55, 6, rgb)
    ctx.text(tx + 27, y + 55.5, label, 17, mix(rgb, (255, 255, 255), 0.62), True, "lm")

    cap_txt, has_cap = _caption_text(p)
    shown = ctx.fit(cap_txt, 16, False, right - tx) if has_cap else "без подписи"
    ctx.text(tx, y + 78, shown, 16, mix(rgb, (255, 255, 255), 0.45) if has_cap else mix(MUTED, PILL_BG, 0.25), False, "la")


def _draw_link(ctx: Ctx, y, idx, link: Link, avatars):
    x0, x1 = MARGIN, W - MARGIN
    owner = link.owner
    rgb = CAT_RGB.get(owner.category, CAT_RGB["known"])
    ctx.rrect((x0, y, x1, y + LINK_H), 30, fill=CARD_BG, outline=mix(rgb, CARD_BG, 0.6), width=1.6)

    # левая часть: человек из первого звена
    name = _person_name(owner)
    ring = GENDER_RGB[owner.gender]
    size = 72
    ax = x0 + 30
    cy = y + LINK_H / 2
    tile = avatar_tile(avatars.get(owner.user_id), size, ring, _initial(name), ring)
    ctx.paste(tile, ax - 6, cy - size / 2 - 6)
    _badge(ctx, ax + size - 8, cy + size / 2 - 8, 12, owner.gender)
    _rank_badge(ctx, ax + 4, cy - size / 2 + 6, 13, idx, rgb)

    tx = ax + size + 22
    left_w = 330 - (tx - x0) + 10
    ctx.text(tx, y + 34, ctx.fit(name, 25, True, left_w + 60), 25, TEXT, True, "la")
    ctx.text(tx, y + 72, ctx.fit(owner.label, 19, True, left_w + 60), 19, mix(rgb, (255, 255, 255), 0.55), True, "la")
    sub = link.note or f"получил(а) подарков: {link.total_gifts}"
    ctx.text(tx, y + 102, ctx.fit(sub, 17, False, left_w + 60), 17, MUTED, False, "la")

    # стрелка-связка
    ax0 = x0 + 400
    ctx.d.line((S(ax0), S(cy), S(ax0 + 34), S(cy)), fill=GOLD, width=S(3))
    ctx.d.polygon([(S(ax0 + 22), S(cy - 8)), (S(ax0 - 2), S(cy)), (S(ax0 + 22), S(cy + 8))], fill=GOLD)
    ctx.text(ax0 + 17, cy + 22, "дарили", 15, MUTED, False, "ma")

    # правая часть: мини-плашки
    px0 = ax0 + 62
    area_w = x1 - 18 - px0
    people = link.people[:3]
    if not people:
        ctx.text(px0, cy, "Нет данных: " + (link.note or "подарков нет"), 21, MUTED, False, "lm")
        return
    gap = 14
    w = (area_w - gap * 2) / 3
    h = 110
    for i, p in enumerate(people):
        _mini_pill(ctx, px0 + i * (w + gap), y + (LINK_H - h) / 2, w, h, p,
                   avatars.get(p.user_id) if not p.hidden else None)


def _draw_links(ctx: Ctx, y0, links, avatars):
    if not links:
        return
    ctx.text(MARGIN, y0 + 6, "ЗВЕНО 2", 17, GOLD, True, "la")
    ctx.text(MARGIN, y0 + 30, "Кто дарил самым близким — и кем они им приходятся", 26, TEXT, True, "la")
    y = y0 + LINK_TITLE_H
    for i, link in enumerate(links, 1):
        _draw_link(ctx, y, i, link, avatars)
        y += LINK_H + LINK_GAP


def _header(ctx: Ctx, present_cats):
    ctx.text(MARGIN, 44, "A N O N   H E L P E R   P R E M I U M", 17, GOLD, True, "la")
    ctx.text(MARGIN, 72, "Цепочка близости", 58, TEXT, True, "la")
    ctx.text(MARGIN, 140, "1) кто дарил → кем является   2) кто дарил им → кем является", 24, MUTED, False, "la")

    # легенда категорий справа
    items = [c for c in ("love", "family", "bestie", "friend", "known") if c in present_cats]
    x = W - MARGIN
    for cat in reversed(items):
        title = CAT_TITLES[cat]
        tw = ctx.width(title, 20, True)
        chip_w = tw + 28 + 30
        ctx.rrect((x - chip_w, 86, x, 126), 20, fill=mix(CAT_RGB[cat], BG_TOP, 0.86), outline=mix(CAT_RGB[cat], BG_TOP, 0.4), width=1.2)
        icon(ctx, cat, x - chip_w + 22, 106, 7.5, CAT_RGB[cat])
        ctx.text(x - chip_w + 38, 106.5, title, 20, mix(CAT_RGB[cat], (255, 255, 255), 0.55), True, "lm")
        x -= chip_w + 10


def _footer(ctx: Ctx, H):
    y = H - FOOTER_H + 22
    x = MARGIN
    for g, txt in (("f", "девушка"), ("m", "парень"), ("", "пол не определён")):
        ctx.ellipse(x + 9, y + 11, 9, outline=GENDER_RGB[g], width=3)
        if g:
            ctx.text(x + 9, y + 11.5, GENDER_GLYPH[g], 12, GENDER_RGB[g], True, "mm")
        ctx.text(x + 26, y + 11, txt, 19, TEXT, False, "lm")
        x += 26 + ctx.width(txt, 19) + 34
    ctx.text(MARGIN, y + 42, "Роль определяется по подписи, имени и грамматике текста — это оценка, а не точный факт.", 16, MUTED, False, "la")
    ctx.text(MARGIN, y + 64, "Пара бывает только разнополой, а эмодзи роль не определяют \u2014 их название показано в строке подписи.", 16, MUTED, False, "la")
    ctx.text(W - MARGIN, y + 11, datetime.now().strftime("%d.%m.%Y  %H:%M"), 19, MUTED, False, "rm")


# ------------------------------------------------------------
# Публичная функция
# ------------------------------------------------------------

def render_friendlist(target: dict, chain: Chain, target_avatar, avatars: dict) -> bytes:
    """target: {id, first_name, last_name, username}. avatars: {user_id: bytes|None}."""
    people = chain.people
    n = max(1, len(people))
    rows_h = n * PITCH - (PITCH - ROW_H)
    body_h = max(rows_h, CARD_H)
    links = getattr(chain, "links", None) or []
    links_h = links_section_h(links)
    H = HEADER_H + body_h + links_h + FOOTER_H
    body_top = HEADER_H

    present = {p.category for p in people}
    accent = CAT_RGB[people[0].category] if people else GOLD

    ctx = Ctx((W, H))
    _background(ctx, (W, H), accent)

    card_y = body_top + (body_h - CARD_H) / 2
    rows_y0 = body_top + (body_h - rows_h) / 2
    hub_y = card_y + CARD_H / 2

    # --- кривые: ствол + ветви (свечение + чёткая линия) ---
    glow = Image.new("RGBA", ctx.img.size, (0, 0, 0, 0))
    crisp = Image.new("RGBA", ctx.img.size, (0, 0, 0, 0))
    gd, cd = ImageDraw.Draw(glow), ImageDraw.Draw(crisp)

    trunk = _bezier((CARD_X1 - 2, hub_y), (CARD_X1 + 30, hub_y), (HUB_X - 30, hub_y), (HUB_X, hub_y), 80)
    _draw_curve(gd, trunk, 22, 22, GOLD, GOLD, 90)
    _draw_curve(cd, trunk, 9, 9, mix(GOLD, (255, 255, 255), 0.3), GOLD, 255)

    for i, p in enumerate(people):
        y_row = rows_y0 + i * PITCH + ROW_H / 2
        rgb = CAT_RGB.get(p.category, CAT_RGB["known"])
        w = 3.2 + 7.5 * (p.score / 100) ** 1.4
        dx = PILL_X0 - HUB_X
        pts = _bezier((HUB_X, hub_y), (HUB_X + dx * 0.55, hub_y), (PILL_X0 - dx * 0.55, y_row), (PILL_X0 + 2, y_row), 420)
        _draw_curve(gd, pts, w * 2.6, w * 2.6, rgb, rgb, 85)
        _draw_curve(cd, pts, w * 1.15, w * 0.85, mix(rgb, (255, 255, 255), 0.35), rgb, 255)

    glow = glow.filter(ImageFilter.GaussianBlur(S(9)))
    ctx.img.alpha_composite(glow)
    ctx.img.alpha_composite(crisp)
    ctx.d = ImageDraw.Draw(ctx.img)

    # хаб
    ctx.ellipse(HUB_X, hub_y, 27, fill=(10, 13, 26))
    ctx.ellipse(HUB_X, hub_y, 23, fill=CARD_BG, outline=GOLD, width=2.6)
    ctx.text(HUB_X, hub_y + 1, str(len(people)), 22, GOLD, True, "mm")

    _draw_target_card(ctx, card_y, target, chain, target_avatar)

    for i, p in enumerate(people):
        _draw_row(ctx, rows_y0 + i * PITCH, i + 1, p, avatars.get(p.user_id) if not p.hidden else None)

    _draw_links(ctx, body_top + body_h + 18, links, avatars)

    _header(ctx, present)
    _footer(ctx, H)

    out = ctx.img.convert("RGB").resize((W, H), getattr(Image, "Resampling", Image).LANCZOS)
    buf = io.BytesIO()
    out.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# ------------------------------------------------------------
# Демо:  python friendlist_art.py [out.png] [m|f]
# ------------------------------------------------------------

def _fake_avatar(seed, letter):
    import random
    rnd = random.Random(seed)
    im = Image.new("RGB", (320, 320))
    px = im.load()
    c1 = tuple(rnd.randint(40, 230) for _ in range(3))
    c2 = tuple(rnd.randint(40, 230) for _ in range(3))
    for y in range(320):
        for x in range(320):
            t = (x + y) / 640
            px[x, y] = mix(c1, c2, t)
    d = ImageDraw.Draw(im)
    d.ellipse((110, 60, 210, 160), fill=(255, 255, 255))
    d.pieslice((60, 170, 260, 400), 180, 360, fill=(255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, "JPEG")
    return buf.getvalue()


if __name__ == "__main__":
    import sys
    from friendlist import GiftRecord, build_chain

    out_path = sys.argv[1] if len(sys.argv) > 1 else "friendlist_demo.png"
    mode = sys.argv[2] if len(sys.argv) > 2 else "m"

    def G(i, first, text="", n=1, stars=50, uname="", last="", unique=False):
        return [GiftRecord(i, first, last, uname, text, stars, unique) for _ in range(n)]

    if mode == "m":
        tgt = {"id": 5012345678, "first_name": "Артём", "last_name": "", "username": "artem_k"}
        gifts = (G(101, "Лена", "Лапшке", 3, 100, "lena_k") + G(101, "Лена", "люблю тебя \u2764", 4, 100, "lena_k")
                 + G(102, "Дима", "люблю тебя", 2, 50, "dimon") + G(103, "Даша", "Брату", 5, 50, "dasha_s")
                 + G(104, "Андрей", "Бро", 3, 50, "") + G(105, "Vera", "С днём рождения!", 1, 50, "vera")
                 + G(106, "23Lx47", "", 1, 15) + G(None, "", "Маме, люблю", 2, 50)
                 + G(107, "Мария", "Брат, ты лучший", 2, 25, "mary") + G(108, "Akin", "", 2, 25, "akin", unique=True))
    else:
        tgt = {"id": 5098765432, "first_name": "Sophia", "last_name": "", "username": ""}
        gifts = (G(201, "Даша", "люблю тебя", 6, 100, "dasha") + G(202, "Миша", "люблю тебя \u2764", 3, 100, "mishka")
                 + G(203, "Андрей", "Сестре", 4, 50, "andr") + G(204, "Лена", "Моей девушке \u2764", 2, 50, "lena")
                 + G(205, "Иван", "Лучшей подруге", 1, 50, "ivan") + G(206, "Саша", "я так скучала", 2, 25, "sash")
                 + G(207, "nela", "С др!", 1, 50, "nela_x"))

    ch = build_chain(tgt["id"], tgt["first_name"], tgt["last_name"], gifts, 8)
    from friendlist import build_links
    sub = {
        ch.people[0].user_id: G(301, "Макс", "моему папику", 2) + G(302, "Оля", "\u2764", 3) + G(303, "Вика", "Брату", 1),
        ch.people[1].user_id: None,
        ch.people[2].user_id: G(304, "Игорь", "Бро", 2) + G(None, "", "Маме, люблю", 1),
    }
    build_links(ch, sub, 3)
    ids = {p.user_id for p in ch.people if p.user_id} | {p.user_id for l in ch.links for p in l.people if p.user_id}
    avs = {i: _fake_avatar(i, "x") for i in ids}
    png = render_friendlist(tgt, ch, _fake_avatar(1, "t"), avs)
    Path(out_path).write_bytes(png)
    print("saved", out_path, len(png), "bytes")
