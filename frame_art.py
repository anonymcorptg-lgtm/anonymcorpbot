"""Render a Telegram message as a baroque gold-framed picture."""
from __future__ import annotations

import io
import math
import os
from datetime import datetime
from PIL import Image, ImageDraw, ImageFont, ImageOps

W, H = 1600, 1120


def _font(size: int, bold: bool = False):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def _gold_frame(im: Image.Image) -> None:
    d = ImageDraw.Draw(im)
    # Deep shadow and layered gilded moulding.
    d.rectangle((18, 18, W-18, H-18), fill=(48, 28, 8))
    layers = [
        (28, (255, 226, 133), 13), (43, (133, 78, 20), 12),
        (57, (250, 207, 91), 14), (73, (111, 64, 17), 9),
        (85, (255, 236, 160), 7), (97, (157, 100, 30), 12),
        (111, (255, 218, 110), 5),
    ]
    for inset, color, width in layers:
        d.rectangle((inset, inset, W-inset, H-inset), outline=color, width=width)
    # Repeated beading along the inner and outer rails.
    for inset, step, radius, color in [(51, 30, 5, (255, 225, 132)), (104, 25, 3, (255, 242, 185))]:
        for x in range(inset+10, W-inset-5, step):
            for y in (inset, H-inset):
                d.ellipse((x-radius, y-radius, x+radius, y+radius), fill=color, outline=(112, 66, 18))
        for y in range(inset+10, H-inset-5, step):
            for x in (inset, W-inset):
                d.ellipse((x-radius, y-radius, x+radius, y+radius), fill=color, outline=(112, 66, 18))
    # Corner rosettes and leaf-like flourishes.
    corners = [(90, 90, 1, 1), (W-90, 90, -1, 1), (90, H-90, 1, -1), (W-90, H-90, -1, -1)]
    for cx, cy, sx, sy in corners:
        d.ellipse((cx-48, cy-48, cx+48, cy+48), fill=(205, 151, 48), outline=(255, 229, 139), width=9)
        d.ellipse((cx-25, cy-25, cx+25, cy+25), fill=(255, 226, 131), outline=(119, 70, 16), width=6)
        for a in range(0, 360, 45):
            rad = math.radians(a)
            px, py = cx + math.cos(rad)*68, cy + math.sin(rad)*68
            d.ellipse((px-13, py-25, px+13, py+25), fill=(235, 185, 76), outline=(116, 67, 15), width=4)
        # Small curls radiating toward the frame edges.
        for direction in (-1, 1):
            x0 = cx + sx*42
            y0 = cy + sy*direction*15
            d.arc((x0-58, y0-42, x0+58, y0+42), start=190 if sx > 0 else 350, end=330 if sx > 0 else 130, fill=(255, 229, 143), width=8)
    # Decorative central ornaments on each side.
    for x, y, horizontal in [(W//2, 52, True), (W//2, H-52, True), (52, H//2, False), (W-52, H//2, False)]:
        d.ellipse((x-31, y-20, x+31, y+20), fill=(245, 199, 94), outline=(111, 66, 17), width=5)
        d.ellipse((x-10, y-10, x+10, y+10), fill=(255, 241, 183), outline=(145, 88, 20), width=3)


def _wrap(draw, text, font, max_width):
    words = (text or "[сообщение без текста]").split()
    lines, line = [], ""
    for word in words:
        candidate = f"{line} {word}".strip()
        if draw.textbbox((0, 0), candidate, font=font)[2] <= max_width:
            line = candidate
        else:
            if line:
                lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines or [""]


def render_message_frame(name: str, text: str, time_text: str, avatar_bytes: bytes | None = None) -> bytes:
    im = Image.new("RGB", (W, H), (37, 24, 10))
    _gold_frame(im)
    d = ImageDraw.Draw(im)
    # Inner white mat and subtle shadow.
    d.rounded_rectangle((139, 142, 1467, 978), radius=12, fill=(25, 16, 7))
    d.rectangle((151, 151, 1449, 963), fill=(255, 255, 255), outline=(225, 220, 208), width=3)

    # Avatar.
    avatar_box = (225, 250, 405, 430)
    avatar = None
    if avatar_bytes:
        try:
            avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
            avatar = ImageOps.fit(avatar, (180, 180))
        except Exception:
            avatar = None
    if avatar is None:
        avatar = Image.new("RGB", (180, 180), (69, 105, 210))
        ad = ImageDraw.Draw(avatar)
        initial = (name or "?").strip()[:1].upper() or "?"
        f = _font(88, True)
        bb = ad.textbbox((0, 0), initial, font=f)
        ad.text(((180-(bb[2]-bb[0]))/2, (180-(bb[3]-bb[1]))/2-8), initial, font=f, fill="white")
    mask = Image.new("L", (180, 180), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, 179, 179), fill=255)
    im.paste(avatar, (225, 250), mask)

    name_font = _font(43, True)
    body_font = _font(48, True)
    time_font = _font(31)
    d = ImageDraw.Draw(im)
    safe_name = (name or "Пользователь")[:48]
    d.text((455, 260), safe_name, font=name_font, fill=(116, 116, 116))

    body = (text or "[медиа-сообщение]").strip()
    max_w = 900
    lines = _wrap(d, body, body_font, max_w)
    while len(lines) > 7 and body_font.size > 31:
        body_font = _font(body_font.size - 2, True)
        lines = _wrap(d, body, body_font, max_w)
    y = 345
    line_h = body_font.size + 18
    for line in lines[:8]:
        d.text((455, y), line, font=body_font, fill=(28, 28, 28))
        y += line_h
    if len(lines) > 8:
        d.text((455, y), "…", font=body_font, fill=(28, 28, 28))

    tb = d.textbbox((0, 0), time_text, font=time_font)
    d.text((1390-(tb[2]-tb[0]), 865), time_text, font=time_font, fill=(160, 160, 160))
    out = io.BytesIO()
    im.save(out, format="PNG", optimize=True)
    return out.getvalue()
