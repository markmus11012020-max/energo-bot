"""Сборка слайдов демо-презентации «Энерго-бот» (1920x1080 PNG).

Запуск: python scripts/make_presentation_slides.py
Результат: demo/slides/slide-01.png … slide-10.png и demo/slides/contact-sheet.png
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets" / "avatar"
OUT_DIR = ROOT / "demo" / "slides"
AVATAR_SOURCE = ASSETS / "option-3-mascot.png"

W, H = 1920, 1080
FONT_DIR = Path("C:/Windows/Fonts")
_FONT_FILES = {
    "regular": "segoeui.ttf",
    "bold": "segoeuib.ttf",
    "semibold": "seguisb.ttf",
    "light": "segoeuil.ttf",
    "italic": "segoeuii.ttf",
    "symbol": "seguisym.ttf",
}
_font_cache: dict[tuple[int, str], ImageFont.FreeTypeFont] = {}
_avatar_cache: dict[int, Image.Image] = {}

# Палитра
WHITE = (248, 250, 252, 255)
MUTED = (173, 198, 214, 255)
DIM = (126, 155, 174, 255)
TEAL = (45, 212, 191, 255)
TEAL_SOFT = (125, 238, 220, 255)
TEAL_DARK = (13, 110, 104, 255)
GOLD = (251, 191, 36, 255)
GOLD_LIGHT = (253, 230, 138, 255)
NAVY = (8, 26, 42, 255)
INFO = (56, 189, 248, 255)
RED = (248, 113, 113, 255)
GREEN = (52, 211, 153, 255)
AMBER = (251, 191, 36, 255)


def rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def mix(a, b, t: float):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def font(size: int, weight: str = "regular") -> ImageFont.FreeTypeFont:
    key = (size, weight)
    if key in _font_cache:
        return _font_cache[key]
    path = FONT_DIR / _FONT_FILES.get(weight, "segoeui.ttf")
    if not path.exists():
        path = FONT_DIR / "segoeui.ttf"
    f = ImageFont.truetype(str(path), size)
    _font_cache[key] = f
    return f


def fit_font(draw: ImageDraw.ImageDraw, text: str, max_width: int, max_size: int, weight: str = "bold", min_size: int = 28) -> ImageFont.FreeTypeFont:
    size = max_size
    while size > min_size:
        f = font(size, weight)
        if draw.textlength(text, font=f) <= max_width:
            return f
        size -= 2
    return font(min_size, weight)


def avatar_circle(diameter: int) -> Image.Image:
    if diameter in _avatar_cache:
        return _avatar_cache[diameter]
    src = Image.open(AVATAR_SOURCE).convert("RGBA").resize((diameter, diameter), Image.Resampling.LANCZOS)
    mask = Image.new("L", (diameter, diameter), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, diameter - 1, diameter - 1), fill=255)
    src.putalpha(mask)
    _avatar_cache[diameter] = src
    return src


def make_bg(top: str = "#061827", bottom: str = "#0A4B58") -> Image.Image:
    top_c, bottom_c = rgb(top), rgb(bottom)
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):
        d.line([(0, y), (W, y)], fill=mix(top_c, bottom_c, y / (H - 1)))
    return img


def add_glow(img: Image.Image, cx: int, cy: int, rx: int, ry: int, color: tuple[int, int, int], alpha: int, blur: int) -> None:
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=alpha)
    mask = mask.filter(ImageFilter.GaussianBlur(blur))
    img.paste(Image.new("RGB", (W, H), color), (0, 0), mask)


def add_soft_shadow(img: Image.Image, box: tuple[int, int, int, int], radius: int, dy: int = 18, blur: int = 26, alpha: int = 120) -> None:
    mask = Image.new("L", (W, H), 0)
    x1, y1, x2, y2 = box
    ImageDraw.Draw(mask).rounded_rectangle((x1, y1 + dy, x2, y2 + dy), radius=radius, fill=alpha)
    mask = mask.filter(ImageFilter.GaussianBlur(blur))
    img.paste((0, 5, 10), (0, 0), mask)


def add_avatar(img: Image.Image, cx: int, cy: int, diameter: int, *, ring: bool = True, shadow: bool = True, ring_color=TEAL_SOFT, double_ring: bool = True) -> None:
    if shadow:
        r = diameter // 2
        mask = Image.new("L", (W, H), 0)
        ImageDraw.Draw(mask).ellipse((cx - r, cy - r + 16, cx + r, cy + r + 16), fill=150)
        mask = mask.filter(ImageFilter.GaussianBlur(max(16, diameter // 14)))
        img.paste((0, 5, 10), (0, 0), mask)
    if ring:
        d = ImageDraw.Draw(img, "RGBA")
        rr = diameter // 2 + 10
        d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=(*ring_color[:3], 150), width=max(3, diameter // 110))
        if double_ring:
            rr2 = diameter // 2 + 24
            d.ellipse((cx - rr2, cy - rr2, cx + rr2, cy + rr2), outline=(255, 255, 255, 38), width=2)
    av = avatar_circle(diameter)
    img.paste(av, (cx - diameter // 2, cy - diameter // 2), av)


def sparkle(draw: ImageDraw.ImageDraw, cx: int, cy: int, size: int, color) -> None:
    pts = [
        (cx, cy - size),
        (cx + size * 0.28, cy - size * 0.28),
        (cx + size, cy),
        (cx + size * 0.28, cy + size * 0.28),
        (cx, cy + size),
        (cx - size * 0.28, cy + size * 0.28),
        (cx - size, cy),
        (cx - size * 0.28, cy - size * 0.28),
    ]
    draw.polygon(pts, fill=color)


def draw_decor(img: Image.Image, *, ring_center: tuple[int, int] = (1710, 130), ring_r: int = 300) -> ImageDraw.ImageDraw:
    d = ImageDraw.Draw(img, "RGBA")
    cx, cy = ring_center
    d.ellipse((cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r), outline=(255, 255, 255, 20), width=2)
    d.ellipse((cx - ring_r + 26, cy - ring_r + 26, cx + ring_r - 26, cy + ring_r - 26), outline=(255, 255, 255, 12), width=2)
    return d


def wrap_lines(draw: ImageDraw.ImageDraw, text: str, f: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    lines: list[str] = []
    for paragraph in str(text).split("\n"):
        if not paragraph:
            lines.append("")
            continue
        words = paragraph.split(" ")
        current = ""
        for word in words:
            candidate = word if not current else current + " " + word
            if draw.textlength(candidate, font=f) <= max_width:
                current = candidate
            else:
                if current:
                    lines.append(current)
                current = word
        if current:
            lines.append(current)
    return lines


def draw_paragraph(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    f: ImageFont.FreeTypeFont,
    max_width: int,
    fill=WHITE,
    line_mult: float = 1.32,
    align: str = "left",
) -> int:
    lines = wrap_lines(draw, text, f, max_width)
    lh = int(f.size * line_mult)
    for i, line in enumerate(lines):
        if align == "center":
            draw.text((x + max_width / 2, y + i * lh), line, font=f, fill=fill, anchor="ma")
        elif align == "right":
            draw.text((x + max_width, y + i * lh), line, font=f, fill=fill, anchor="ra")
        else:
            draw.text((x, y + i * lh), line, font=f, fill=fill)
    return y + len(lines) * lh


def paragraph_height(draw: ImageDraw.ImageDraw, text: str, f: ImageFont.FreeTypeFont, max_width: int, line_mult: float = 1.32) -> int:
    return len(wrap_lines(draw, text, f, max_width)) * int(f.size * line_mult)


def pill(
    img: Image.Image,
    x: int,
    y: int,
    text: str,
    *,
    f: ImageFont.FreeTypeFont,
    fg=WHITE,
    bg=(255, 255, 255, 18),
    outline=None,
    pad_x: int = 20,
    pad_y: int = 10,
    dot: tuple[int, int, int, int] | None = None,
) -> tuple[int, int]:
    d = ImageDraw.Draw(img, "RGBA")
    tw = int(d.textlength(text, font=f))
    extra = 22 if dot else 0
    w = tw + pad_x * 2 + extra
    h = f.size + pad_y * 2 + 2
    d.rounded_rectangle((x, y, x + w, y + h), radius=h // 2, fill=bg, outline=outline, width=2 if outline else 1)
    tx = x + pad_x
    if dot:
        d.ellipse((x + pad_x, y + h // 2 - 5, x + pad_x + 10, y + h // 2 + 5), fill=dot)
        tx += 20
    d.text((tx, y + h // 2), text, font=f, fill=fg, anchor="lm")
    return w, h


def header(img: Image.Image, kicker: str, title: str, subtitle: str | None = None) -> int:
    d = ImageDraw.Draw(img, "RGBA")
    kf = font(21, "bold")
    kw = int(d.textlength(kicker.upper(), font=kf)) + 62
    d.rounded_rectangle((96, 64, 96 + kw, 110), radius=23, fill=(45, 212, 191, 18), outline=(94, 234, 212, 80), width=2)
    d.ellipse((116, 82, 128, 94), fill=GOLD)
    d.text((144, 87), kicker.upper(), font=kf, fill=TEAL_SOFT, anchor="lm")
    tf = fit_font(d, title, 1700, 64, "bold", 48)
    d.text((96, 132), title, font=tf, fill=WHITE)
    y = 132 + tf.size + 16
    if subtitle:
        d.text((96, y), subtitle, font=font(27), fill=MUTED)
        y += 42
    return y


def footer(img: Image.Image, number: int) -> None:
    d = ImageDraw.Draw(img, "RGBA")
    d.line((96, 990, 1824, 990), fill=(255, 255, 255, 26), width=2)
    av = avatar_circle(34)
    img.paste(av, (96, 1005), av)
    d.text((144, 1022), "Энерго-бот · оплата электроэнергии в MAX", font=font(20), fill=(173, 198, 214, 225), anchor="lm")
    d.text((1824, 1022), f"{number:02d} / 10", font=font(20, "semibold"), fill=(173, 198, 214, 225), anchor="rm")


def card(img: Image.Image, box: tuple[int, int, int, int], radius: int = 28, fill=(255, 255, 255, 12), outline=(255, 255, 255, 36), width: int = 2, shadow: bool = False) -> None:
    if shadow:
        add_soft_shadow(img, box, radius)
    d = ImageDraw.Draw(img, "RGBA")
    d.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


# ---------------------------------------------------------------------------
# Иконки
# ---------------------------------------------------------------------------

def icon_badge(img: Image.Image, cx: int, cy: int, r: int, kind: str, color=GOLD, bg=(251, 191, 36, 28), border=None, badge: bool = True) -> None:
    d = ImageDraw.Draw(img, "RGBA")
    if badge:
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=bg, outline=border, width=2 if border else 1)
    lw = max(3, int(r * 0.15))
    c = color
    s = r
    if kind == "check":
        pts = [(cx - s * 0.42, cy + s * 0.02), (cx - s * 0.10, cy + s * 0.34), (cx + s * 0.46, cy - s * 0.34)]
        d.line(pts, fill=c, width=lw, joint="curve")
        for px, py in (pts[0], pts[-1]):
            d.ellipse((px - lw / 2, py - lw / 2, px + lw / 2, py + lw / 2), fill=c)
    elif kind == "cross":
        q = s * 0.33
        d.line([(cx - q, cy - q), (cx + q, cy + q)], fill=c, width=lw)
        d.line([(cx - q, cy + q), (cx + q, cy - q)], fill=c, width=lw)
    elif kind == "calendar":
        x1, y1, x2, y2 = cx - s * 0.42, cy - s * 0.34, cx + s * 0.42, cy + s * 0.42
        d.rounded_rectangle((x1, y1, x2, y2), radius=s * 0.12, outline=c, width=lw)
        d.line([(x1 + 2, y1 + s * 0.25), (x2 - 2, y1 + s * 0.25)], fill=c, width=lw)
        for rx in (cx - s * 0.2, cx + s * 0.2):
            d.line([(rx, y1 - s * 0.14), (rx, y1 + s * 0.08)], fill=c, width=lw)
        d.ellipse((cx - s * 0.06, cy + s * 0.06, cx + s * 0.06, cy + s * 0.18), fill=c)
    elif kind == "bell":
        top = cy - s * 0.4
        d.arc((cx - s * 0.34, top, cx + s * 0.34, top + s * 0.62), start=180, end=360, fill=c, width=lw)
        d.line([(cx - s * 0.34, top + s * 0.31), (cx - s * 0.34, cy + s * 0.22)], fill=c, width=lw)
        d.line([(cx + s * 0.34, top + s * 0.31), (cx + s * 0.34, cy + s * 0.22)], fill=c, width=lw)
        d.line([(cx - s * 0.46, cy + s * 0.22), (cx + s * 0.46, cy + s * 0.22)], fill=c, width=lw)
        d.ellipse((cx - s * 0.09, cy + s * 0.30, cx + s * 0.09, cy + s * 0.48), fill=c)
        d.ellipse((cx - s * 0.07, top - s * 0.08, cx + s * 0.07, top + s * 0.06), outline=c, width=max(2, lw - 2))
    elif kind == "chat":
        x1, y1, x2, y2 = cx - s * 0.44, cy - s * 0.38, cx + s * 0.44, cy + s * 0.24
        d.rounded_rectangle((x1, y1, x2, y2), radius=s * 0.18, outline=c, width=lw)
        d.polygon([(cx - s * 0.2, y2 - 2), (cx - s * 0.34, y2 + s * 0.22), (cx + s * 0.02, y2 - 2)], fill=c)
        for dx in (-0.2, 0, 0.2):
            d.ellipse((cx + s * dx - s * 0.06, cy - s * 0.13, cx + s * dx + s * 0.06, cy - s * 0.01), fill=c)
    elif kind == "lock":
        bx1, by1, bx2, by2 = cx - s * 0.36, cy - s * 0.04, cx + s * 0.36, cy + s * 0.44
        d.rounded_rectangle((bx1, by1, bx2, by2), radius=s * 0.1, outline=c, width=lw)
        d.arc((cx - s * 0.25, cy - s * 0.48, cx + s * 0.25, cy + s * 0.05), start=180, end=360, fill=c, width=lw)
        d.line([(cx - s * 0.25, cy - s * 0.22), (cx - s * 0.25, cy - s * 0.02)], fill=c, width=lw)
        d.line([(cx + s * 0.25, cy - s * 0.22), (cx + s * 0.25, cy - s * 0.02)], fill=c, width=lw)
        d.ellipse((cx - s * 0.08, cy + s * 0.12, cx + s * 0.08, cy + s * 0.28), fill=c)
        d.line([(cx, cy + s * 0.24), (cx, cy + s * 0.34)], fill=c, width=lw)
    elif kind == "shield":
        pts = [(cx, cy - s * 0.46), (cx + s * 0.4, cy - s * 0.28), (cx + s * 0.38, cy + s * 0.14), (cx, cy + s * 0.48), (cx - s * 0.38, cy + s * 0.14), (cx - s * 0.4, cy - s * 0.28)]
        d.line(pts + [pts[0]], fill=c, width=lw, joint="curve")
        d.line([(cx - s * 0.17, cy + s * 0.0), (cx - s * 0.03, cy + s * 0.16), (cx + s * 0.2, cy - s * 0.13)], fill=c, width=lw, joint="curve")
    elif kind == "receipt":
        x1, y1, x2, y2 = cx - s * 0.3, cy - s * 0.44, cx + s * 0.3, cy + s * 0.44
        d.rounded_rectangle((x1, y1, x2, y2), radius=s * 0.08, outline=c, width=lw)
        for i, frac in enumerate((0.12, 0.3, 0.48)):
            wf = 0.35 if i == 0 else 0.26
            d.line([(cx - s * wf, cy - s * 0.3 + s * frac), (cx + s * wf, cy - s * 0.3 + s * frac)], fill=c, width=lw)
        d.line([(cx - s * 0.22, cy + s * 0.25), (cx - s * 0.08, cy + s * 0.36), (cx + s * 0.24, cy + s * 0.05)], fill=c, width=lw, joint="curve")
    elif kind == "chart":
        base = cy + s * 0.36
        for dx, hfrac in ((-0.26, 0.32), (0.0, 0.62), (0.26, 0.46)):
            d.rounded_rectangle((cx + s * dx - s * 0.08, base - s * hfrac, cx + s * dx + s * 0.08, base), radius=s * 0.05, fill=c)
        d.line([(cx - s * 0.42, base + 1), (cx + s * 0.42, base + 1)], fill=c, width=lw)
    elif kind == "server":
        for i, dy in enumerate((-0.28, 0.06, 0.4)):
            d.rounded_rectangle((cx - s * 0.4, cy + s * dy - s * 0.14, cx + s * 0.4, cy + s * dy + s * 0.14), radius=s * 0.08, outline=c, width=lw)
            d.ellipse((cx + s * 0.2, cy + s * dy - s * 0.05, cx + s * 0.3, cy + s * dy + s * 0.05), fill=c)
    elif kind == "clock":
        d.ellipse((cx - s * 0.42, cy - s * 0.42, cx + s * 0.42, cy + s * 0.42), outline=c, width=lw)
        d.line([(cx, cy - s * 0.24), (cx, cy), (cx + s * 0.18, cy + s * 0.12)], fill=c, width=lw, joint="curve")
    elif kind == "play":
        d.rounded_rectangle((cx - s * 0.44, cy - s * 0.44, cx + s * 0.44, cy + s * 0.44), radius=s * 0.2, outline=c, width=lw)
        d.polygon([(cx - s * 0.14, cy - s * 0.2), (cx - s * 0.14, cy + s * 0.2), (cx + s * 0.22, cy)], fill=c)
    elif kind == "refresh":
        d.arc((cx - s * 0.4, cy - s * 0.4, cx + s * 0.4, cy + s * 0.4), start=40, end=320, fill=c, width=lw)
        ax, ay = cx + s * 0.33, cy - s * 0.27
        d.line([(ax - s * 0.02, ay - s * 0.22), (ax, ay + s * 0.02), (ax + s * 0.24, ay + s * 0.02)], fill=c, width=lw, joint="curve")
    elif kind == "bolt":
        pts = [(cx + s * 0.1, cy - s * 0.46), (cx - s * 0.3, cy + s * 0.06), (cx - s * 0.04, cy + s * 0.06), (cx - s * 0.14, cy + s * 0.46), (cx + s * 0.32, cy - s * 0.08), (cx + s * 0.06, cy - s * 0.08)]
        d.polygon(pts, fill=c)
    elif kind == "user":
        d.ellipse((cx - s * 0.18, cy - s * 0.4, cx + s * 0.18, cy - s * 0.04), outline=c, width=lw)
        d.arc((cx - s * 0.38, cy + s * 0.04, cx + s * 0.38, cy + s * 0.7), start=190, end=350, fill=c, width=lw)


# ---------------------------------------------------------------------------
# Телефон и чат
# ---------------------------------------------------------------------------

def phone_frame(img: Image.Image, x: int, y: int, w: int, h: int) -> tuple[int, int, int, int]:
    add_soft_shadow(img, (x, y, x + w, y + h), 58, dy=26, blur=38, alpha=160)
    d = ImageDraw.Draw(img, "RGBA")
    d.rounded_rectangle((x, y, x + w, y + h), radius=58, fill=(5, 14, 24, 255), outline=(255, 255, 255, 58), width=5)
    d.rounded_rectangle((x + 7, y + 7, x + w - 7, y + h - 7), radius=52, fill=(12, 29, 44, 255), outline=(255, 255, 255, 14), width=2)
    sx1, sy1, sx2, sy2 = x + 16, y + 16, x + w - 16, y + h - 16
    d.rounded_rectangle((sx1, sy1, sx2, sy2), radius=44, fill=(9, 24, 38, 255))
    # Динамик
    d.rounded_rectangle((x + w // 2 - 42, y + 23, x + w // 2 + 42, y + 30), radius=4, fill=(3, 10, 17, 255))
    return sx1, sy1, sx2, sy2


def phone_header(img: Image.Image, screen: tuple[int, int, int, int], subtitle: str = "учёт оплаты электроэнергии") -> tuple[int, int, int, int]:
    sx1, sy1, sx2, sy2 = screen
    d = ImageDraw.Draw(img, "RGBA")
    cy = sy1 + 62
    av = avatar_circle(46)
    img.paste(av, (sx1 + 22, cy - 23), av)
    d.ellipse((sx1 + 56, cy + 12, sx1 + 70, cy + 26), fill=GREEN, outline=(9, 24, 38, 255), width=3)
    d.text((sx1 + 82, cy - 14), "Энерго-бот", font=font(24, "bold"), fill=WHITE)
    d.text((sx1 + 82, cy + 14), subtitle, font=font(15), fill=MUTED)
    d.text((sx2 - 22, cy), "MAX", font=font(16, "bold"), fill=(125, 238, 220, 180), anchor="rm")
    d.line((sx1 + 18, sy1 + 98, sx2 - 18, sy1 + 98), fill=(255, 255, 255, 22), width=2)
    return sx1 + 20, sy1 + 114, sx2 - 20, sy2 - 74


def phone_input(img: Image.Image, screen: tuple[int, int, int, int]) -> None:
    sx1, sy1, sx2, sy2 = screen
    d = ImageDraw.Draw(img, "RGBA")
    y = sy2 - 58
    d.rounded_rectangle((sx1 + 18, y, sx2 - 18, y + 40), radius=20, fill=(16, 37, 54, 255), outline=(255, 255, 255, 24), width=1)
    d.text((sx1 + 36, y + 20), "Сообщение…", font=font(17), fill=(122, 148, 166, 255), anchor="lm")
    d.ellipse((sx2 - 56, y + 6, sx2 - 28, y + 34), fill=(13, 110, 104, 255))
    d.line([(sx2 - 47, y + 20), (sx2 - 37, y + 20)], fill=WHITE, width=2)
    d.line([(sx2 - 41, y + 15), (sx2 - 36, y + 20), (sx2 - 41, y + 25)], fill=WHITE, width=2, joint="curve")


def chat_bubble(
    img: Image.Image,
    x: int,
    y: int,
    max_w: int,
    text: str,
    side: str = "bot",
    *,
    fsize: int = 21,
    weight: str = "regular",
    bg=None,
    fg=WHITE,
    outline=(255, 255, 255, 24),
    pad_x: int = 17,
    pad_y: int = 11,
    line_mult: float = 1.28,
) -> int:
    d = ImageDraw.Draw(img, "RGBA")
    f = font(fsize, weight)
    lines = wrap_lines(d, text, f, max_w - pad_x * 2)
    lh = int(fsize * line_mult)
    text_w = max((d.textlength(line, font=f) for line in lines), default=20)
    bw = int(min(max_w, text_w + pad_x * 2 + 2))
    bh = len(lines) * lh + pad_y * 2 - int(fsize * 0.14)
    bx = x if side == "bot" else x + max_w - bw
    if bg is None:
        bg = (24, 48, 67, 255) if side == "bot" else TEAL_DARK
    d.rounded_rectangle((bx, y, bx + bw, y + bh), radius=22, fill=bg, outline=outline, width=1)
    for i, line in enumerate(lines):
        d.text((bx + pad_x, y + pad_y + i * lh), line, font=f, fill=fg)
    return y + bh


def chat_system(img: Image.Image, x: int, y: int, max_w: int, text: str) -> int:
    d = ImageDraw.Draw(img, "RGBA")
    f = font(16, "semibold")
    tw = int(d.textlength(text, font=f))
    w = tw + 30
    cx = x + max_w // 2
    d.rounded_rectangle((cx - w // 2, y, cx + w // 2, y + 32), radius=16, fill=(255, 255, 255, 14), outline=(255, 255, 255, 22), width=1)
    d.text((cx, y + 16), text, font=f, fill=MUTED, anchor="mm")
    return y + 32


def chat_button(img: Image.Image, x: int, y: int, w: int, text: str, *, primary: bool = False, h: int = 50, fsize: int = 20) -> int:
    d = ImageDraw.Draw(img, "RGBA")
    if primary:
        d.rounded_rectangle((x, y, x + w, y + h), radius=17, fill=GOLD)
        d.text((x + w // 2, y + h // 2), text, font=font(fsize, "bold"), fill=(8, 26, 42, 255), anchor="mm")
    else:
        d.rounded_rectangle((x, y, x + w, y + h), radius=17, fill=(14, 42, 58, 255), outline=(94, 234, 212, 105), width=2)
        d.text((x + w // 2, y + h // 2), text, font=font(fsize, "semibold"), fill=WHITE, anchor="mm")
    return y + h


def chat_button_row(img: Image.Image, x: int, y: int, w: int, labels: list[str], gap: int = 10, h: int = 48, fsize: int = 19) -> int:
    d = ImageDraw.Draw(img, "RGBA")
    bw = (w - gap * (len(labels) - 1)) // len(labels)
    for i, label in enumerate(labels):
        bx = x + i * (bw + gap)
        d.rounded_rectangle((bx, y, bx + bw, y + h), radius=16, fill=(14, 42, 58, 255), outline=(94, 234, 212, 95), width=2)
        f = font(fsize, "semibold")
        if d.textlength(label, font=f) > bw - 16:
            f = font(fsize - 2, "semibold")
        d.text((bx + bw // 2, y + h // 2), label, font=f, fill=WHITE, anchor="mm")
    return y + h


def draw_receipt_thumb(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int]) -> None:
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    draw.rounded_rectangle(box, radius=6, fill=(248, 250, 252, 255))
    draw.text((x1 + w // 2, y1 + h * 0.17), "ЧЕК", font=font(max(11, int(h * 0.14)), "bold"), fill=(15, 31, 46, 255), anchor="mm")
    for i, frac in enumerate((0.33, 0.43, 0.53)):
        lw = 0.55 if i != 1 else 0.4
        draw.line([(x1 + w * (0.5 - lw / 2), y1 + h * frac), (x1 + w * (0.5 + lw / 2), y1 + h * frac)], fill=(148, 163, 184, 255), width=max(2, int(h * 0.025)))
    draw.text((x1 + w // 2, y1 + h * 0.69), "1 250 ₽", font=font(max(12, int(h * 0.14)), "bold"), fill=(15, 118, 110, 255), anchor="mm")
    draw.ellipse((x1 + w // 2 - h * 0.09, y1 + h * 0.79, x1 + w // 2 + h * 0.09, y1 + h * 0.97), fill=(220, 252, 231, 255))
    draw.line([(x1 + w // 2 - h * 0.04, y1 + h * 0.88), (x1 + w // 2 - h * 0.005, y1 + h * 0.915), (x1 + w // 2 + h * 0.05, y1 + h * 0.845)], fill=(22, 163, 74, 255), width=max(2, int(h * 0.03)), joint="curve")


def draw_meter_thumb(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int]) -> None:
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    draw.rounded_rectangle(box, radius=int(w * 0.14), fill=(226, 232, 240, 255), outline=(148, 163, 184, 255), width=2)
    draw.rounded_rectangle((x1 + w * 0.11, y1 + h * 0.17, x2 - w * 0.11, y1 + h * 0.55), radius=4, fill=(10, 30, 45, 255))
    draw.text((x1 + w * 0.5, y1 + h * 0.35), "12 480", font=font(max(11, int(h * 0.15)), "bold"), fill=(125, 238, 220, 255), anchor="mm")
    draw.text((x1 + w * 0.5, y1 + h * 0.64), "кВт·ч", font=font(max(9, int(h * 0.105))), fill=(71, 85, 105, 255), anchor="mm")
    for cx_frac in (0.28, 0.5, 0.72):
        draw.ellipse((x1 + w * cx_frac - w * 0.07, y1 + h * 0.77 - w * 0.07, x1 + w * cx_frac + w * 0.07, y1 + h * 0.77 + w * 0.07), fill=(148, 163, 184, 255))


def chat_file_bubble(img: Image.Image, right_x: int, y: int, label: str, kind: str, width: int = 270) -> int:
    d = ImageDraw.Draw(img, "RGBA")
    h = 100
    x1 = right_x - width
    d.rounded_rectangle((x1, y, right_x, y + h), radius=22, fill=TEAL_DARK, outline=(255, 255, 255, 24), width=1)
    tb = (x1 + 14, y + 10, x1 + 76, y + h - 10)
    if kind == "receipt":
        draw_receipt_thumb(d, tb)
    else:
        draw_meter_thumb(d, tb)
    d.text((x1 + 92, y + 32), label, font=font(21, "bold"), fill=WHITE)
    d.text((x1 + 92, y + 62), "нажмите, чтобы увеличить" if False else "фото прикреплено", font=font(16), fill=(206, 242, 238, 220))
    return y + h


def timeline_chip(draw: ImageDraw.ImageDraw, x: int, y: int, text: str, color=TEAL_SOFT, bg=(45, 212, 191, 24)) -> int:
    f = font(21, "bold")
    w = int(draw.textlength(text, font=f)) + 28
    draw.rounded_rectangle((x, y, x + w, y + 38), radius=19, fill=bg, outline=(*color[:3], 90), width=2)
    draw.text((x + w // 2, y + 19), text, font=f, fill=color, anchor="mm")
    return w


# ---------------------------------------------------------------------------
# Слайды
# ---------------------------------------------------------------------------

def slide_01() -> Image.Image:
    img = make_bg("#051624", "#0B5C5A")
    add_glow(img, 1490, 460, 520, 520, (45, 212, 191), 78, 170)
    add_glow(img, 1590, 770, 320, 260, (251, 191, 36), 46, 150)
    add_glow(img, 260, 860, 380, 300, (56, 189, 248), 26, 160)
    d = draw_decor(img, ring_center=(1500, 470), ring_r=352)
    # Декоративные окружности и искры
    d.ellipse((1200, 170, 1800, 770), outline=(255, 255, 255, 18), width=2)
    sparkle(d, 1160, 270, 26, (253, 230, 138, 200))
    sparkle(d, 1840, 360, 20, (153, 246, 228, 170))
    sparkle(d, 1240, 760, 18, (153, 246, 228, 150))
    d.ellipse((1780, 760, 1804, 784), fill=(251, 191, 36, 190))

    add_avatar(img, 1500, 470, 440, ring=True, shadow=True, double_ring=True)

    # Карточка общей сводки под аватаром
    card(img, (1310, 786, 1760, 918), 26, fill=(8, 26, 42, 225), outline=(125, 238, 220, 80), shadow=True)
    d = ImageDraw.Draw(img, "RGBA")
    d.text((1340, 812), "ОБЩАЯ СВОДКА", font=font(18, "bold"), fill=TEAL_SOFT)
    d.text((1340, 842), "Сдали данные", font=font(22), fill=MUTED)
    d.text((1732, 832), "10 из 16", font=font(32, "bold"), fill=WHITE, anchor="ra")
    d.rounded_rectangle((1340, 882, 1732, 894), radius=6, fill=(255, 255, 255, 26))
    d.rounded_rectangle((1340, 882, 1340 + int(392 * 0.625), 894), radius=6, fill=GOLD)

    # Кикер
    pill(img, 96, 104, "ДЕМО-ПРЕЗЕНТАЦИЯ · ДЛЯ СОБСТВЕННИКОВ", f=font(22, "bold"), fg=GOLD_LIGHT, bg=(251, 191, 36, 18), outline=(251, 191, 36, 80), dot=GOLD)
    d = ImageDraw.Draw(img, "RGBA")
    d.text((96, 182), "Оплата", font=font(86, "bold"), fill=WHITE)
    d.text((96, 278), "электроэнергии —", font=font(72, "semibold"), fill=WHITE)
    d.text((96, 356), "просто,", font=font(88, "bold"), fill=GOLD)
    d.text((96 + int(d.textlength("просто, ", font=font(88, "bold"))), 356), "в MAX", font=font(88, "bold"), fill=WHITE)

    draw_paragraph(
        d,
        100,
        492,
        "Энерго-бот принимает чеки и показания счётчика, напоминает об оплате и показывает общую сводку — без лишних сообщений в общем чате.",
        font(29),
        790,
        fill=MUTED,
        line_mult=1.35,
    )

    chips = [
        ("Личный диалог в MAX", 374, 0),
        ("Чек и показания за 2 шага", 420, 0),
        ("Общая сводка без имён", 356, 1),
    ]
    x0, y0 = 96, 690
    x = x0
    for text, w, row in chips:
        if row == 1:
            x = x0
            y0 = 752
        pill(img, x, y0, text, f=font(22, "semibold"), fg=WHITE, bg=(255, 255, 255, 14), outline=(255, 255, 255, 48), pad_x=20, pad_y=12, dot=TEAL)
        x += w + 14

    d = ImageDraw.Draw(img, "RGBA")
    d.text((100, 862), "Голос: Светлана  ·  декабрь 2026", font=font(22), fill=DIM)
    footer(img, 1)
    return img


def slide_02() -> Image.Image:
    img = make_bg()
    add_glow(img, 1640, 120, 480, 320, (45, 212, 191), 42, 150)
    add_glow(img, 320, 920, 380, 260, (56, 189, 248), 22, 150)
    draw_decor(img)
    header(img, "Что изменилось", "Было хлопотно — стало просто")

    left_box = (96, 286, 918, 920)
    right_box = (988, 286, 1824, 920)
    card(img, left_box, 30, fill=(255, 255, 255, 9), outline=(248, 113, 113, 52), shadow=True)
    card(img, right_box, 30, fill=(255, 255, 255, 13), outline=(94, 234, 212, 80), shadow=True)
    d = ImageDraw.Draw(img, "RGBA")

    # Заголовки колонок
    pill(img, 128, 316, "РАНЬШЕ", f=font(20, "bold"), fg=(254, 202, 202, 255), bg=(248, 113, 113, 22), outline=(248, 113, 113, 80), dot=RED)
    pill(img, 1020, 316, "ТЕПЕРЬ", f=font(20, "bold"), fg=GOLD_LIGHT, bg=(251, 191, 36, 22), outline=(251, 191, 36, 90), dot=GOLD)
    d = ImageDraw.Draw(img, "RGBA")
    d.text((128, 374), "Чеки и напоминания вручную", font=font(31, "bold"), fill=WHITE)
    d.text((1020, 374), "Один бот для всей оплаты", font=font(31, "bold"), fill=WHITE)

    old_items = [
        ("Чеки и фото счётчика теряются в общем чате", "Непонятно, что уже отправлено, а что нет"),
        ("Непонятно, кто уже сдал данные", "Приходится сверять сообщения и списки вручную"),
        ("Напоминания нужно рассылать вручную", "Легко забыть или напомнить не тем"),
        ("Лишние сообщения и вопросы в общем чате", "Полезная информация смешивается с обсуждениями"),
    ]
    new_items = [
        ("Чек и показания — по шагам в личном диалоге", "Бот сам попросит сначала чек, потом фото счётчика"),
        ("Бот ведёт учёт и показывает статусы", "Видно, что уже сдано, подтверждено или отклонено"),
        ("Напоминания — 5 и 10 числа, затем должникам", "Тем, кто уже сдал, лишние сообщения не приходят"),
        ("Общая сводка — только цифры", "Без имён, сумм и фотографий в общем доступе"),
    ]
    for i, (item, sub) in enumerate(old_items):
        y = 462 + i * 110
        icon_badge(img, 170, y + 30, 24, "cross", color=RED, bg=(248, 113, 113, 26), border=(248, 113, 113, 70))
        d = ImageDraw.Draw(img, "RGBA")
        d.text((212, y + 2), item, font=font(26, "semibold"), fill=WHITE)
        d.text((212, y + 40), sub, font=font(21), fill=MUTED)
        if i < 3:
            d.line((128, y + 92, 886, y + 92), fill=(255, 255, 255, 18), width=1)
    for i, (item, sub) in enumerate(new_items):
        y = 462 + i * 110
        icon_badge(img, 1062, y + 30, 24, "check", color=TEAL, bg=(45, 212, 191, 26), border=(94, 234, 212, 80))
        d = ImageDraw.Draw(img, "RGBA")
        d.text((1104, y + 2), item, font=font(26, "semibold"), fill=WHITE)
        d.text((1104, y + 40), sub, font=font(21), fill=MUTED)
        if i < 3:
            d.line((1020, y + 92, 1792, y + 92), fill=(255, 255, 255, 18), width=1)

    # Стрелка между колонками
    add_soft_shadow(img, (916, 566, 990, 640), 37, dy=10, blur=16, alpha=110)
    d = ImageDraw.Draw(img, "RGBA")
    d.ellipse((916, 566, 990, 640), fill=(8, 26, 42, 255), outline=(251, 191, 36, 200), width=3)
    d.line([(937, 603), (969, 603)], fill=GOLD, width=5)
    d.line([(955, 588), (970, 603), (955, 618)], fill=GOLD, width=5, joint="curve")
    footer(img, 2)
    return img


def slide_03() -> Image.Image:
    img = make_bg()
    add_glow(img, 1510, 520, 500, 480, (45, 212, 191), 52, 170)
    add_glow(img, 360, 900, 320, 240, (251, 191, 36), 22, 150)
    draw_decor(img, ring_center=(1420, 560), ring_r=420)
    header(img, "Старт", "Как начать: персональная ссылка")

    steps = [
        ("1", "Получите ссылку", "Администратор пришлёт вам персональную ссылку на бота в MAX."),
        ("2", "Откройте и нажмите «Начать»", "Бот запомнит ваш аккаунт MAX и привяжет к вашей карточке."),
        ("3", "Пользуйтесь ботом", "В диалоге появятся кнопки: сдать данные, платежи, сводка и помощь."),
    ]
    for i, (num, title, desc) in enumerate(steps):
        y = 286 + i * 156
        box = (96, y, 990, y + 134)
        card(img, box, 24, fill=(255, 255, 255, 11), outline=(255, 255, 255, 30))
        d = ImageDraw.Draw(img, "RGBA")
        d.ellipse((124, y + 31, 196, y + 103), fill=(251, 191, 36, 28), outline=(251, 191, 36, 170), width=2)
        d.text((160, y + 67), num, font=font(38, "bold"), fill=GOLD, anchor="mm")
        d.text((222, y + 26), title, font=font(31, "bold"), fill=WHITE)
        draw_paragraph(d, 222, y + 72, desc, font(23), 735, fill=MUTED, line_mult=1.28)

    warn = (96, 772, 990, 934)
    card(img, warn, 24, fill=(251, 191, 36, 16), outline=(251, 191, 36, 110))
    d = ImageDraw.Draw(img, "RGBA")
    icon_badge(img, 152, 836, 30, "lock", color=GOLD, bg=(251, 191, 36, 28), border=(251, 191, 36, 90))
    d = ImageDraw.Draw(img, "RGBA")
    d.text((200, 798), "Ссылка персональная — не пересылайте её", font=font(27, "bold"), fill=GOLD_LIGHT)
    draw_paragraph(
        d,
        200,
        840,
        "Она сработает только для первого аккаунта MAX. Если ссылка уже использована — попросите новую у администратора.",
        font(22),
        750,
        fill=(236, 227, 196, 255),
        line_mult=1.28,
    )

    # Телефон с меню бота
    px, py, pw, ph = 1230, 150, 530, 770
    screen = phone_frame(img, px, py, pw, ph)
    cx1, cy1, cx2, cy2 = phone_header(img, screen)
    cw = cx2 - cx1
    y = cy1 + 4
    y = chat_system(img, cx1, y, cw, "Вы привязаны к боту") + 12
    y = chat_bubble(
        img, cx1, y, cw,
        "Здравствуйте, Анна! Это бот учёта оплаты электроэнергии. Здесь можно сдать чек и фото показаний, посмотреть свои платежи и общую сводку.",
        "bot", fsize=20,
    ) + 14
    y = chat_button(img, cx1, y, cw, "Сдать чек и показания", primary=True, fsize=20) + 10
    y = chat_button_row(img, cx1, y, cw, ["Данные о платежах", "Общая сводка"], fsize=18) + 10
    y = chat_button_row(img, cx1, y, cw, ["Помощь"], fsize=19) + 12
    phone_input(img, screen)
    # Подпись под телефоном
    d = ImageDraw.Draw(img, "RGBA")
    pill(img, px + 85, py + ph + 18, "Одно нажатие «Начать» — и бот готов", f=font(20, "semibold"), fg=TEAL_SOFT, bg=(45, 212, 191, 18), outline=(94, 234, 212, 70), dot=TEAL)
    footer(img, 3)
    return img


def slide_04() -> Image.Image:
    img = make_bg()
    add_glow(img, 1500, 520, 520, 480, (45, 212, 191), 52, 170)
    add_glow(img, 320, 860, 340, 250, (251, 191, 36), 20, 150)
    draw_decor(img, ring_center=(1480, 560), ring_r=430)
    header(img, "Сдача данных", "Сдать чек и показания — три шага")

    steps = [
        ("1", "Нажмите «Сдать чек и показания»", "Бот предложит выбрать период. Например: «Январь 2027 — оплата за декабрь 2026»."),
        ("2", "Пришлите чек", "Фото или PDF. Бот попросит именно чек и сохранит его в вашей карточке."),
        ("3", "Пришлите фото показаний счётчика", "Сфотографируйте табло так, чтобы цифры были хорошо видны."),
    ]
    for i, (num, title, desc) in enumerate(steps):
        y = 278 + i * 166
        card(img, (96, y, 1010, y + 144), 24, fill=(255, 255, 255, 11), outline=(255, 255, 255, 30))
        d = ImageDraw.Draw(img, "RGBA")
        d.ellipse((124, y + 34, 188, y + 98), fill=(251, 191, 36, 28), outline=(251, 191, 36, 170), width=2)
        d.text((156, y + 66), num, font=font(34, "bold"), fill=GOLD, anchor="mm")
        d.text((214, y + 24), title, font=font(30, "bold"), fill=WHITE)
        draw_paragraph(d, 214, y + 72, desc, font(23), 760, fill=MUTED, line_mult=1.28)

    # Итог
    card(img, (96, 792, 1010, 930), 24, fill=(52, 211, 153, 14), outline=(52, 211, 153, 100))
    icon_badge(img, 154, 860, 30, "check", color=GREEN, bg=(52, 211, 153, 24), border=(52, 211, 153, 90))
    d = ImageDraw.Draw(img, "RGBA")
    d.text((204, 812), "Готово — статус «Данные получены»", font=font(29, "bold"), fill=WHITE)
    draw_paragraph(
        d, 204, 856,
        "Напоминания остановятся. Администратор проверит оплату; если что-то не так — бот напишет причину и позволит сдать заново.",
        font(22), 770, fill=MUTED, line_mult=1.28,
    )

    # Телефон с диалогом
    px, py, pw, ph = 1200, 148, 540, 824
    screen = phone_frame(img, px, py, pw, ph)
    cx1, cy1, cx2, cy2 = phone_header(img, screen)
    cw = cx2 - cx1
    y = cy1 - 6
    y = chat_bubble(img, cx1, y, cw, "Оплата за декабрь 2026 — Январь 2027.\nШаг 1 из 2: пришлите чек (фото или PDF).", "bot", fsize=19) + 10
    y = chat_file_bubble(img, cx2, y, "Чек · PDF", "receipt", width=272) + 10
    y = chat_bubble(img, cx1, y, cw, "Чек получен.\nШаг 2 из 2: пришлите фото показаний счётчика.", "bot", fsize=19) + 10
    y = chat_file_bubble(img, cx2, y, "Показания счётчика", "meter", width=272) + 10
    y = chat_bubble(img, cx1, y, cw, "Данные за Январь 2027 получены. Спасибо! Администратор проверит оплату.", "bot", fsize=19) + 10
    phone_input(img, screen)
    footer(img, 4)
    return img


def slide_05() -> Image.Image:
    img = make_bg()
    add_glow(img, 1540, 500, 500, 480, (45, 212, 191), 46, 170)
    add_glow(img, 250, 930, 320, 230, (251, 191, 36), 18, 150)
    draw_decor(img, ring_center=(1510, 550), ring_r=410)
    header(img, "Возможности", "Что вы видите в боте")

    features = [
        ("receipt", "«Данные о платежах»", "Только ваша история: статус, сумма, дата и комментарий администратора. Чужие платежи не видны.", GOLD),
        ("chart", "«Общая сводка»", "Только цифры по дому: сдали 10 из 16, подтверждено, на проверке. Без имён, сумм и фотографий.", TEAL),
        ("chat", "«Помощь»", "Короткая инструкция и связь с администратором, если что-то непонятно.", INFO),
    ]
    for i, (icon_kind, title, desc, color) in enumerate(features):
        y = 286 + i * 162
        card(img, (96, y, 884, y + 142), 24, fill=(255, 255, 255, 11), outline=(255, 255, 255, 30))
        icon_badge(img, 154, y + 56, 30, icon_kind, color=color, bg=(*color[:3], 26), border=(*color[:3], 85))
        d = ImageDraw.Draw(img, "RGBA")
        d.text((204, y + 24), title, font=font(29, "bold"), fill=WHITE)
        draw_paragraph(d, 204, y + 70, desc, font(22), 646, fill=MUTED, line_mult=1.27)

    d = ImageDraw.Draw(img, "RGBA")
    d.text((100, 812), "Личные данные — только у вас и администратора", font=font(22, "semibold"), fill=TEAL_SOFT)
    d.text((100, 848), "Другие собственники видят только обезличенные цифры общей сводки.", font=font(21), fill=MUTED)

    # Карточка «Общая сводка»
    sx, sy, sw, sh = 910, 320, 350, 392
    card(img, (sx, sy, sx + sw, sy + sh), 28, fill=(8, 26, 42, 238), outline=(125, 238, 220, 85), shadow=True)
    d = ImageDraw.Draw(img, "RGBA")
    d.text((sx + 28, sy + 28), "ОБЩАЯ СВОДКА", font=font(18, "bold"), fill=TEAL_SOFT)
    d.text((sx + 28, sy + 58), "Январь 2027", font=font(27, "bold"), fill=WHITE)
    d.text((sx + 28, sy + 94), "оплата за декабрь 2026", font=font(18), fill=MUTED)
    d.line((sx + 28, sy + 128, sx + sw - 28, sy + 128), fill=(255, 255, 255, 26), width=1)
    d.text((sx + 28, sy + 148), "Сдали данные", font=font(22), fill=MUTED)
    d.text((sx + 28, sy + 178), "10", font=font(66, "bold"), fill=WHITE)
    d.text((sx + 120, sy + 204), "из 16", font=font(30, "semibold"), fill=(203, 222, 233, 255))
    d.rounded_rectangle((sx + 28, sy + 264, sx + sw - 28, sy + 278), radius=7, fill=(255, 255, 255, 28))
    d.rounded_rectangle((sx + 28, sy + 264, sx + 28 + int((sw - 56) * 0.625), sy + 278), radius=7, fill=GOLD)
    d.text((sx + 28, sy + 294), "Подтверждено 8 · На проверке 2", font=font(18), fill=MUTED)
    d.text((sx + 28, sy + 324), "Не сдали 6", font=font(20, "semibold"), fill=(254, 202, 202, 255))
    d.text((sx + 28, sy + 356), "Без имён · сумм · фото", font=font(17, "semibold"), fill=TEAL_SOFT)

    # Телефон «Данные о платежах»
    px, py, pw, ph = 1300, 165, 520, 802
    screen = phone_frame(img, px, py, pw, ph)
    cx1, cy1, cx2, cy2 = phone_header(img, screen)
    cw = cx2 - cx1
    y = chat_bubble(img, cx1, cy1 - 4, cw, "Данные о платежах", "user", fsize=20) + 10
    # Карточка истории платежей
    card_img = ImageDraw.Draw(img, "RGBA")
    box = (cx1, y, cx1 + cw, y + 250)
    card_img.rounded_rectangle(box, radius=22, fill=(24, 48, 67, 255), outline=(255, 255, 255, 24), width=1)
    card_img.text((cx1 + 18, y + 15), "Ваши платежи", font=font(21, "bold"), fill=WHITE)
    rows = [
        ("Январь 2027 (за декабрь 2026)", "не сдал", AMBER, "—"),
        ("Декабрь 2026 (за ноябрь 2026)", "подтверждено", GREEN, "1 250 ₽"),
        ("Ноябрь 2026 (за октябрь 2026)", "отклонено", RED, "—"),
    ]
    ry = y + 52
    for label, status, color, amount in rows:
        card_img.ellipse((cx1 + 18, ry + 9, cx1 + 28, ry + 19), fill=color)
        card_img.text((cx1 + 38, ry), label, font=font(17, "semibold"), fill=WHITE)
        card_img.text((cx1 + 38, ry + 24), status, font=font(16), fill=color)
        card_img.text((cx1 + cw - 18, ry + 10), amount, font=font(18, "bold"), fill=WHITE, anchor="ra")
        ry += 58
        if ry < y + 225:
            card_img.line((cx1 + 18, ry - 8, cx1 + cw - 18, ry - 8), fill=(255, 255, 255, 18), width=1)
    y = box[3] + 12
    y = chat_button(img, cx1, y, cw, "Сдать чек и показания", primary=True, fsize=20) + 10
    y = chat_button_row(img, cx1, y, cw, ["Общая сводка", "В меню"], fsize=18)
    phone_input(img, screen)
    footer(img, 5)
    return img


def slide_06() -> Image.Image:
    img = make_bg()
    add_glow(img, 960, 240, 700, 280, (45, 212, 191), 34, 170)
    add_glow(img, 1620, 820, 360, 260, (251, 191, 36), 20, 160)
    draw_decor(img)
    header(img, "Расписание", "Напоминания — вовремя и без лишнего шума")

    cards = [
        ("5 и 10 числа", "10:00 МСК", "Общее напоминание", "Тем, кто ещё не сдал данные за текущий период. Кто уже сдал — не получает.", "bell", GOLD, (251, 191, 36, 18), (251, 191, 36, 95)),
        ("15 число", "срок оплаты", "Последний день", "Нужно оплатить электроэнергию за предыдущий месяц и отправить чек с показаниями.", "calendar", TEAL, (45, 212, 191, 16), (94, 234, 212, 85)),
        ("16, 19, 22…", "каждые 3 дня", "Личные напоминания должникам", "Пока данные не сданы. В одном сообщении — все просроченные периоды.", "chat", INFO, (56, 189, 248, 16), (56, 189, 248, 85)),
    ]
    xs = [96, 680, 1264]
    cw, cy, ch = 560, 286, 350
    for (kicker, sub, title, desc, icon, color, bg_col, border_col), x in zip(cards, xs):
        card(img, (x, cy, x + cw, cy + ch), 28, fill=(255, 255, 255, 11), outline=(255, 255, 255, 32), shadow=True)
        d = ImageDraw.Draw(img, "RGBA")
        # Верхняя цветная полоса-акцент
        d.rounded_rectangle((x + 28, cy + 28, x + 28 + int(d.textlength(kicker, font=font(22, "bold"))) + 36, cy + 70), radius=21, fill=(*color[:3], 24), outline=(*color[:3], 95), width=2)
        d.text((x + 46, cy + 49), kicker, font=font(22, "bold"), fill=color, anchor="lm")
        icon_badge(img, x + cw - 58, cy + 58, 30, icon, color=color, bg=(*color[:3], 24), border=(*color[:3], 85))
        d = ImageDraw.Draw(img, "RGBA")
        d.text((x + 30, cy + 94), sub, font=font(20, "semibold"), fill=MUTED)
        draw_paragraph(d, x + 30, cy + 132, title, font(29, "bold"), cw - 60, fill=WHITE, line_mult=1.18)
        draw_paragraph(d, x + 30, cy + 214, desc, font(22), cw - 60, fill=MUTED, line_mult=1.3)

    # Нижние пояснения
    info = [
        ("check", "Напоминания прекращаются", "после статуса «Данные получены», «Подтверждено» или «Освобождён».", GREEN, (52, 211, 153, 14), (52, 211, 153, 90)),
        ("refresh", "Если данные отклонили", "бот напишет причину в ЛС и возобновит напоминания, пока данные не сданы заново.", GOLD, (251, 191, 36, 14), (251, 191, 36, 90)),
    ]
    for i, (icon, title, desc, color, bg_col, border_col) in enumerate(info):
        x = 96 + i * 878
        card(img, (x, 676, x + 850, 912), 26, fill=bg_col, outline=border_col)
        icon_badge(img, x + 62, 720, 28, icon, color=color, bg=(*color[:3], 24), border=(*color[:3], 85))
        d = ImageDraw.Draw(img, "RGBA")
        d.text((x + 108, 696), title, font=font(28, "bold"), fill=WHITE)
        draw_paragraph(d, x + 108, 742, desc, font(23), 704, fill=MUTED, line_mult=1.32)

    footer(img, 6)
    return img


def slide_07() -> Image.Image:
    img = make_bg()
    add_glow(img, 1540, 200, 520, 300, (45, 212, 191), 36, 160)
    add_glow(img, 260, 900, 360, 240, (56, 189, 248), 20, 150)
    draw_decor(img)
    header(img, "Статусы", "Понятные статусы оплаты")

    statuses = [
        ("Не сдал", "Данные ещё не поступили. Напоминания идут по графику.", "clock", RED, (248, 113, 113, 14), (248, 113, 113, 90)),
        ("Данные получены", "Чек и показания приняты. Напоминания остановлены.", "receipt", INFO, (56, 189, 248, 14), (56, 189, 248, 90)),
        ("Подтверждено", "Администратор проверил оплату. Всё готово.", "check", GREEN, (52, 211, 153, 14), (52, 211, 153, 90)),
        ("Отклонено", "Нужно исправить. Бот написал причину в личном сообщении.", "refresh", GOLD, (251, 191, 36, 14), (251, 191, 36, 100)),
    ]
    x0, y0, cw, ch, gap = 96, 286, 402, 314, 32
    for i, (title, desc, icon, color, bg_col, border_col) in enumerate(statuses):
        x = x0 + i * (cw + gap)
        card(img, (x, y0, x + cw, y0 + ch), 28, fill=bg_col, outline=border_col, shadow=True)
        icon_badge(img, x + 66, y0 + 66, 34, icon, color=color, bg=(*color[:3], 26), border=(*color[:3], 95))
        d = ImageDraw.Draw(img, "RGBA")
        d.text((x + 34, y0 + 122), title, font=font(31, "bold"), fill=WHITE)
        draw_paragraph(d, x + 34, y0 + 172, desc, font(23), cw - 68, fill=MUTED, line_mult=1.32)
        if i < 3:
            d.line([(x + cw + 4, y0 + ch // 2), (x + cw + 20, y0 + ch // 2)], fill=(255, 255, 255, 110), width=4)
            d.line([(x + cw + 13, y0 + ch // 2 - 8), (x + cw + 21, y0 + ch // 2), (x + cw + 13, y0 + ch // 2 + 8)], fill=(255, 255, 255, 110), width=4, joint="curve")

    # Пояснения
    card(img, (96, 646, 1824, 922), 30, fill=(255, 255, 255, 10), outline=(255, 255, 255, 32), shadow=True)
    d = ImageDraw.Draw(img, "RGBA")
    d.text((136, 682), "Как это работает", font=font(31, "bold"), fill=WHITE)
    cols = [
        ("Проверка администратором", "Администратор сверяет чек, сумму и показания в защищённой панели. Это занимает немного времени."),
        ("Если данные отклонили", "Бот пришлёт причину в личном сообщении и кнопку «Сдать заново». Напоминания возобновятся, пока данные не примут."),
        ("Освобождён", "Если оплата за период не требуется, администратор ставит статус «Освобождён» — напоминания не приходят."),
    ]
    for i, (title, desc) in enumerate(cols):
        x = 136 + i * 562
        d.ellipse((x, 746, x + 12, 758), fill=TEAL)
        d.text((x + 24, 738), title, font=font(24, "bold"), fill=TEAL_SOFT)
        draw_paragraph(d, x, 780, desc, font(21), 508, fill=MUTED, line_mult=1.3)
    footer(img, 7)
    return img


def slide_08() -> Image.Image:
    img = make_bg()
    add_glow(img, 1500, 560, 480, 460, (45, 212, 191), 40, 170)
    add_glow(img, 300, 860, 360, 250, (56, 189, 248), 20, 160)
    draw_decor(img)
    header(img, "Безопасность", "Приватность и надёжность")

    cards_data = [
        ("chat", "Только личные сообщения", "Бот работает в личном диалоге. Он не добавлен в общий чат и не читает переписку соседей.", TEAL),
        ("lock", "Чужие данные недоступны", "Чеки, суммы и комментарии видите только вы и администратор. Другим они не показываются.", GOLD),
        ("chart", "Обезличенная сводка", "Другие видят только цифры: «Сдали 10 из 16». Без имён, сумм и фотографий.", INFO),
        ("server", "Свой сервер и бэкапы", "Данные хранятся на нашем сервере в России. Резервные копии базы создаются ежедневно.", GREEN),
    ]
    cw, ch, gap = 498, 304, 24
    for i, (icon, title, desc, color) in enumerate(cards_data):
        col, row = i % 2, i // 2
        x = 96 + col * (cw + gap)
        y = 286 + row * (ch + gap)
        card(img, (x, y, x + cw, y + ch), 28, fill=(255, 255, 255, 11), outline=(255, 255, 255, 32), shadow=True)
        icon_badge(img, x + 58, y + 56, 30, icon, color=color, bg=(*color[:3], 24), border=(*color[:3], 85))
        d = ImageDraw.Draw(img, "RGBA")
        draw_paragraph(d, x + 34, y + 104, title, font(28, "bold"), cw - 68, fill=WHITE, line_mult=1.18)
        draw_paragraph(d, x + 34, y + 158, desc, font(22), cw - 68, fill=MUTED, line_mult=1.32)

    # Правая панель «Кто что видит»
    px, py, pw, ph = 1140, 286, 684, 634
    card(img, (px, py, px + pw, py + ph), 30, fill=(8, 26, 42, 225), outline=(125, 238, 220, 75), shadow=True)
    add_avatar(img, px + pw // 2, py + 96, 122, ring=True, shadow=False, double_ring=True)
    d = ImageDraw.Draw(img, "RGBA")
    d.text((px + pw // 2, py + 182), "Кто что видит", font=font(31, "bold"), fill=WHITE, anchor="ma")
    rows = [
        ("user", "Вы и администратор", "чек, сумма, статус, комментарий", GREEN),
        ("chart", "Другие собственники", "только общая цифра «10 из 16»", TEAL),
        ("cross", "Общий чат MAX", "ничего не публикуется", GOLD),
    ]
    ry = py + 252
    for icon, who, what, color in rows:
        d.rounded_rectangle((px + 30, ry, px + pw - 30, ry + 94), radius=22, fill=(255, 255, 255, 10), outline=(255, 255, 255, 26), width=1)
        icon_badge(img, px + 82, ry + 47, 25, icon, color=color, bg=(*color[:3], 24), border=(*color[:3], 85))
        d = ImageDraw.Draw(img, "RGBA")
        d.text((px + 128, ry + 20), who, font=font(24, "bold"), fill=WHITE)
        d.text((px + 128, ry + 52), what, font=font(21), fill=MUTED)
        ry += 110
    footer(img, 8)
    return img


def slide_09() -> Image.Image:
    img = make_bg()
    add_glow(img, 1600, 250, 480, 280, (45, 212, 191), 40, 160)
    add_glow(img, 260, 930, 380, 260, (251, 191, 36), 22, 150)
    draw_decor(img)
    header(img, "Старт первого периода", "Сроки и первые шаги")

    # Плашка периода
    d = ImageDraw.Draw(img, "RGBA")
    pill(img, 96, 274, "Первый период — январь 2027  ·  оплата за декабрь 2026", f=font(23, "bold"), fg=GOLD_LIGHT, bg=(251, 191, 36, 18), outline=(251, 191, 36, 90), dot=GOLD)

    steps = [
        ("1", "до 5 января", "Запустите бота", "Откройте персональную ссылку от администратора и нажмите «Начать».", "play", GOLD),
        ("2", "5 и 10 января", "Общие напоминания", "В 10:00 МСК бот напомнит тем, кто ещё не сдал данные за период.", "bell", TEAL),
        ("3", "до 15 января", "Оплатите и сдайте", "Оплатите электроэнергию за декабрь и отправьте боту чек и показания счётчика.", "receipt", GOLD),
        ("4", "с 16 января", "Личные напоминания", "Должникам — каждые 3 дня, пока данные не сданы. В одном сообщении — все долги.", "chat", INFO),
    ]
    x0, y0, cw, ch, gap = 96, 358, 414, 354, 24
    for i, (num, date_txt, title, desc, icon, color) in enumerate(steps):
        x = x0 + i * (cw + gap)
        card(img, (x, y0, x + cw, y0 + ch), 28, fill=(255, 255, 255, 11), outline=(255, 255, 255, 32), shadow=True)
        d = ImageDraw.Draw(img, "RGBA")
        d.ellipse((x + 28, y0 + 28, x + 72, y0 + 72), fill=(*color[:3], 26), outline=(*color[:3], 170), width=2)
        d.text((x + 50, y0 + 50), num, font=font(23, "bold"), fill=color, anchor="mm")
        d.text((x + 86, y0 + 50), date_txt, font=font(23, "bold"), fill=color, anchor="lm")
        icon_badge(img, x + cw - 52, y0 + 54, 25, icon, color=color, bg=(*color[:3], 22), border=(*color[:3], 80))
        d = ImageDraw.Draw(img, "RGBA")
        draw_paragraph(d, x + 30, y0 + 104, title, font(29, "bold"), cw - 60, fill=WHITE, line_mult=1.18)
        draw_paragraph(d, x + 30, y0 + 160, desc, font(22), cw - 60, fill=MUTED, line_mult=1.32)

    # CTA-баннер
    cta = (96, 772, 1824, 936)
    add_soft_shadow(img, cta, 30, dy=18, blur=30, alpha=130)
    d = ImageDraw.Draw(img, "RGBA")
    d.rounded_rectangle(cta, radius=30, fill=GOLD)
    # мини-аватар на баннере
    av = avatar_circle(98)
    img.paste(av, (126, 806), av)
    d = ImageDraw.Draw(img, "RGBA")
    d.text((252, 800), "Начните уже сегодня", font=font(36, "bold"), fill=(8, 26, 42, 255))
    d.text((252, 852), "Откройте персональную ссылку от администратора и нажмите «Начать».", font=font(25, "semibold"), fill=(30, 52, 62, 255))
    pill(img, 1462, 828, "Займёт меньше минуты", f=font(21, "bold"), fg=(8, 26, 42, 255), bg=(8, 26, 42, 26), outline=None, dot=(8, 26, 42, 255))
    footer(img, 9)
    return img


def slide_10() -> Image.Image:
    img = make_bg("#051624", "#0B5C5A")
    add_glow(img, 480, 540, 540, 520, (45, 212, 191), 72, 170)
    add_glow(img, 430, 830, 320, 240, (251, 191, 36), 46, 150)
    d = ImageDraw.Draw(img, "RGBA")
    d.ellipse((130, 170, 830, 870), outline=(255, 255, 255, 22), width=2)
    d.ellipse((94, 134, 866, 906), outline=(255, 255, 255, 14), width=2)
    sparkle(d, 170, 250, 26, (253, 230, 138, 200))
    sparkle(d, 840, 360, 20, (153, 246, 228, 180))
    sparkle(d, 790, 800, 18, (153, 246, 228, 160))
    add_avatar(img, 480, 520, 440, ring=True, shadow=True, double_ring=True)

    pill(img, 1000, 160, "ВОПРОСЫ И ПОМОЩЬ", f=font(22, "bold"), fg=GOLD_LIGHT, bg=(251, 191, 36, 18), outline=(251, 191, 36, 85), dot=GOLD)
    d = ImageDraw.Draw(img, "RGBA")
    d.text((1000, 232), "Спасибо", font=font(84, "bold"), fill=WHITE)
    d.text((1000, 328), "за внимание!", font=font(84, "bold"), fill=WHITE)
    draw_paragraph(
        d, 1004, 464,
        "Если остались вопросы — напишите администратору. Персональная ссылка уже ждёт вас в MAX: откройте её и нажмите «Начать».",
        font(30), 760, fill=MUTED, line_mult=1.35,
    )
    chips = [
        ("Личный диалог", TEAL),
        ("Без общих чатов", GOLD),
        ("Данные под защитой", INFO),
    ]
    y = 650
    x = 1004
    # Раскладываем чипы в два ряда, чтобы не выходить за поля
    pill(img, x, y, "Личный диалог", f=font(23, "semibold"), fg=WHITE, bg=(255, 255, 255, 14), outline=(255, 255, 255, 48), dot=TEAL)
    pill(img, x + 236, y, "Без общих чатов", f=font(23, "semibold"), fg=WHITE, bg=(255, 255, 255, 14), outline=(255, 255, 255, 48), dot=GOLD)
    pill(img, x, y + 62, "Данные под защитой", f=font(23, "semibold"), fg=WHITE, bg=(255, 255, 255, 14), outline=(255, 255, 255, 48), dot=INFO)
    d = ImageDraw.Draw(img, "RGBA")
    d.text((1004, 830), "Энерго-бот · оплата электроэнергии в MAX", font=font(24, "semibold"), fill=TEAL_SOFT)
    d.text((1004, 868), "Голос: Светлана", font=font(22), fill=DIM)
    footer(img, 10)
    return img


BUILDERS = [slide_01, slide_02, slide_03, slide_04, slide_05, slide_06, slide_07, slide_08, slide_09, slide_10]


def make_contact_sheet(paths: list[Path], out_path: Path) -> None:
    thumb_w, thumb_h = 768, 432
    gap, margin = 24, 32
    cols, rows = 2, 5
    sheet = Image.new("RGB", (margin * 2 + cols * thumb_w + (cols - 1) * gap, margin * 2 + rows * thumb_h + (rows - 1) * gap), (238, 242, 246))
    for i, path in enumerate(paths):
        im = Image.open(path).convert("RGB").resize((thumb_w, thumb_h), Image.Resampling.LANCZOS)
        col, row = i % cols, i // cols
        x = margin + col * (thumb_w + gap)
        y = margin + row * (thumb_h + gap)
        sheet.paste(im, (x, y))
    sheet.save(out_path, "PNG", optimize=True)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    paths = []
    for i, builder in enumerate(BUILDERS, start=1):
        img = builder().convert("RGB")
        path = OUT_DIR / f"slide-{i:02d}.png"
        img.save(path, "PNG", optimize=True)
        paths.append(path)
        print("Saved", path.name)
    make_contact_sheet(paths, OUT_DIR / "contact-sheet.png")
    print("Saved contact-sheet.png")


if __name__ == "__main__":
    main()
