"""Локальная генерация вариантов аватарки бота (500x500 PNG) без внешних сервисов.

Запуск:
    python scripts/make_avatars.py
Результат: assets/avatar/option-*.png и assets/avatar/preview.png
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

S = 2000  # рабочее разрешение с запасом для сглаживания
FINAL = 500
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "avatar"


def rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def mix(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))  # type: ignore[return-value]


def background(top: str, bottom: str, glows: list[tuple[int, int, int, str, int, int]]) -> Image.Image:
    top_c, bottom_c = rgb(top), rgb(bottom)
    img = Image.new("RGBA", (S, S))
    d = ImageDraw.Draw(img)
    for y in range(S):
        d.line([(0, y), (S, y)], fill=(*mix(top_c, bottom_c, y / (S - 1)), 255))
    for cx, cy, radius, color, alpha, blur in glows:
        layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        ld.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=(*rgb(color), alpha))
        layer = layer.filter(ImageFilter.GaussianBlur(blur))
        img = Image.alpha_composite(img, layer)
    return img


def rounded_mask(points: list[tuple[int, int]], radius: int = 0) -> Image.Image:
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).polygon(points, fill=255)
    if radius > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(radius * 0.55)).point(
            lambda p: 255 if p >= 118 else 0
        )
    return mask


def rect_mask(box: tuple[int, int, int, int], radius: int) -> Image.Image:
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=radius, fill=255)
    return mask


def circle_mask(cx: int, cy: int, radius: int) -> Image.Image:
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=255)
    return mask


def union_masks(*masks: Image.Image) -> Image.Image:
    result = masks[0]
    for mask in masks[1:]:
        result = ImageChops.lighter(result, mask)
    return result


def vertical_fill(top: str, bottom: str) -> Image.Image:
    top_c, bottom_c = rgb(top), rgb(bottom)
    grad = Image.new("RGBA", (S, S))
    d = ImageDraw.Draw(grad)
    for y in range(S):
        d.line([(0, y), (S, y)], fill=(*mix(top_c, bottom_c, y / (S - 1)), 255))
    return grad


def add_shadow(img: Image.Image, mask: Image.Image, dx: int = 0, dy: int = 36, blur: int = 34, alpha: int = 105) -> Image.Image:
    shifted = ImageChops.offset(mask, dx, dy)
    blurred = shifted.filter(ImageFilter.GaussianBlur(blur))
    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    layer.putalpha(blurred.point(lambda p: p * alpha // 255))
    layer = Image.composite(Image.new("RGBA", (S, S), (3, 12, 20, 255)), Image.new("RGBA", (S, S), (0, 0, 0, 0)), layer.getchannel("A"))
    return Image.alpha_composite(img, layer)


def paste_shape(
    img: Image.Image,
    mask: Image.Image,
    top: str,
    bottom: str,
    *,
    shadow: bool = True,
    shadow_dy: int = 36,
    shadow_blur: int = 34,
    shadow_alpha: int = 105,
    outline: str | None = None,
    outline_width: int = 0,
) -> Image.Image:
    if shadow:
        img = add_shadow(img, mask, dy=shadow_dy, blur=shadow_blur, alpha=shadow_alpha)
    if outline and outline_width > 0:
        outlined = mask.filter(ImageFilter.MaxFilter(outline_width * 2 + 1))
        img.paste(Image.new("RGBA", (S, S), (*rgb(outline), 255)), (0, 0), outlined)
    gradient = vertical_fill(top, bottom)
    img.paste(gradient, (0, 0), mask)
    return img


def layer_draw(img: Image.Image) -> tuple[ImageDraw.ImageDraw, Image.Image]:
    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    return ImageDraw.Draw(layer, "RGBA"), layer


def round_line(draw: ImageDraw.ImageDraw, p1: tuple[int, int], p2: tuple[int, int], width: int, color: tuple[int, int, int, int]) -> None:
    draw.line([p1, p2], fill=color, width=width)
    r = width // 2
    for x, y in (p1, p2):
        draw.ellipse((x - r, y - r, x + r, y + r), fill=color)


def sparkle(draw: ImageDraw.ImageDraw, cx: int, cy: int, size: int, color: tuple[int, int, int, int]) -> None:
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


def option_house() -> Image.Image:
    img = background(
        "#081C2C",
        "#0B6664",
        [(1000, 1040, 620, "#2DD4BF", 76, 170), (1000, 720, 430, "#99F6E4", 34, 170)],
    )
    draw, layer = layer_draw(img)
    draw.ellipse((330, 300, 1670, 1640), fill=(255, 255, 255, 10), outline=(255, 255, 255, 30), width=8)
    img = Image.alpha_composite(img, layer)

    roof = rounded_mask([(1000, 390), (1755, 990), (250, 990)], 12)
    body = rect_mask((510, 930, 1490, 1555), 58)
    chimney = rect_mask((1270, 545, 1405, 860), 26)
    house = union_masks(roof, body, chimney)
    img = paste_shape(
        img,
        house,
        "#FFFFFF",
        "#E2F3F0",
        shadow_dy=42,
        shadow_blur=42,
        shadow_alpha=120,
    )

    # Лёгкая тень под крышей для объёма.
    draw, layer = layer_draw(img)
    draw.polygon([(1000, 405), (1740, 985), (1660, 995), (1000, 530), (340, 995), (260, 985)], fill=(15, 118, 110, 24))
    img = Image.alpha_composite(img, layer)

    bolt_pts = [(1095, 955), (850, 1245), (990, 1245), (905, 1495), (1150, 1185), (1010, 1185)]
    bolt = rounded_mask(bolt_pts, 12)
    img = paste_shape(
        img,
        bolt,
        "#FEF08A",
        "#F59E0B",
        shadow=True,
        shadow_dy=12,
        shadow_blur=14,
        shadow_alpha=90,
        outline="#D97706",
        outline_width=9,
    )

    draw, layer = layer_draw(img)
    sparkle(draw, 470, 520, 40, (253, 230, 138, 190))
    sparkle(draw, 1550, 640, 30, (153, 246, 228, 170))
    sparkle(draw, 420, 1350, 24, (153, 246, 228, 140))
    draw.ellipse((1540, 1280, 1572, 1312), fill=(253, 230, 138, 190))
    img = Image.alpha_composite(img, layer)
    return img


def option_bulb() -> Image.Image:
    img = background(
        "#071A32",
        "#0B687F",
        [(1000, 830, 620, "#FDE68A", 66, 190), (1000, 1080, 420, "#22D3EE", 38, 170)],
    )
    cx, cy, glass_r = 1000, 830, 355

    draw, layer = layer_draw(img)
    for angle in (-152, -124, -90, -56, -28):
        import math

        rad = math.radians(angle)
        p1 = (round(cx + math.cos(rad) * 500), round(cy + math.sin(rad) * 500))
        p2 = (round(cx + math.cos(rad) * 605), round(cy + math.sin(rad) * 605))
        round_line(draw, p1, p2, 26, (253, 230, 138, 185))
    img = Image.alpha_composite(img, layer)

    neck_pts = [(905, 1110), (1095, 1110), (1160, 1285), (840, 1285)]
    neck = rounded_mask(neck_pts, 24)
    base1 = rect_mask((855, 1260, 1145, 1372), 42)
    base2 = rect_mask((880, 1382, 1120, 1462), 34)
    base3 = rect_mask((915, 1472, 1085, 1545), 28)
    glass = circle_mask(cx, cy, glass_r)
    union_masks(glass, neck, base1, base2, base3)
    bulb_all = union_masks(glass, neck, base1, base2, base3)
    img = add_shadow(img, bulb_all, dy=40, blur=44, alpha=120)

    img = paste_shape(img, neck, "#FDE68A", "#F59E0B", shadow=False)
    img = paste_shape(img, base1, "#F8FAFC", "#CBD5E1", shadow=False)
    img = paste_shape(img, base2, "#E2E8F0", "#94A3B8", shadow=False)
    img = paste_shape(img, base3, "#CBD5E1", "#64748B", shadow=False)
    img = paste_shape(img, glass, "#FEF9C3", "#FBBF24", shadow=False)

    draw, layer = layer_draw(img)
    draw.ellipse((cx - glass_r, cy - glass_r, cx + glass_r, cy + glass_r), outline=(254, 249, 195, 210), width=18)
    # Блик на стекле.
    draw.arc((cx - 255, cy - 265, cx + 255, cy + 245), start=198, end=252, fill=(255, 255, 255, 175), width=28)
    img = Image.alpha_composite(img, layer)

    # Тёмная молния-нить внутри лампы.
    bolt_pts = [(1055, 590), (850, 890), (980, 890), (905, 1120), (1145, 800), (1015, 800)]
    bolt = rounded_mask(bolt_pts, 14)
    img = paste_shape(
        img,
        bolt,
        "#12304A",
        "#071A2E",
        shadow=True,
        shadow_dy=10,
        shadow_blur=12,
        shadow_alpha=65,
    )
    return img


def option_mascot() -> Image.Image:
    img = background(
        "#081B2C",
        "#0C7168",
        [(1000, 980, 640, "#FDE047", 50, 210), (1000, 500, 360, "#5EEAD4", 36, 180)],
    )
    draw, layer = layer_draw(img)
    sparkle(draw, 470, 520, 42, (253, 230, 138, 185))
    sparkle(draw, 1570, 560, 30, (153, 246, 228, 175))
    sparkle(draw, 380, 1300, 26, (153, 246, 228, 140))
    sparkle(draw, 1620, 1090, 22, (253, 230, 138, 170))
    draw.ellipse((1560, 830, 1592, 862), fill=(153, 246, 228, 150))
    draw.ellipse((420, 890, 448, 918), fill=(253, 230, 138, 160))
    img = Image.alpha_composite(img, layer)

    bolt_pts = [(1080, 380), (660, 970), (890, 970), (850, 1620), (1390, 870), (1100, 870)]
    bolt = rounded_mask(bolt_pts, 34)
    img = paste_shape(
        img,
        bolt,
        "#FEF08A",
        "#F59E0B",
        shadow=True,
        shadow_dy=42,
        shadow_blur=38,
        shadow_alpha=120,
        outline="#B45309",
        outline_width=12,
    )

    draw, layer = layer_draw(img)
    # Глаза.
    for eye_x in (930, 1040):
        draw.ellipse((eye_x - 46, 770 - 46, eye_x + 46, 770 + 46), fill=(255, 255, 255, 255))
        draw.ellipse((eye_x - 15, 776 - 24, eye_x + 29, 776 + 24), fill=(11, 37, 53, 255))
        draw.ellipse((eye_x + 5, 766, eye_x + 19, 780), fill=(255, 255, 255, 235))
    # Улыбка.
    draw.arc((935, 782, 1035, 882), start=22, end=158, fill=(11, 37, 53, 255), width=17)
    img = Image.alpha_composite(img, layer)

    badge = circle_mask(1470, 1435, 145)
    img = paste_shape(
        img,
        badge,
        "#FFFFFF",
        "#E2F8F0",
        shadow=True,
        shadow_dy=26,
        shadow_blur=30,
        shadow_alpha=110,
    )
    draw, layer = layer_draw(img)
    draw.line([(1402, 1440), (1455, 1492), (1544, 1388)], fill=(15, 118, 110, 255), width=38, joint="curve")
    for px, py in ((1402, 1440), (1544, 1388)):
        draw.ellipse((px - 19, py - 19, px + 19, py + 19), fill=(15, 118, 110, 255))
    img = Image.alpha_composite(img, layer)
    return img


def option_shield() -> Image.Image:
    img = background(
        "#071A2B",
        "#0B4A5E",
        [(1000, 980, 640, "#34D399", 56, 190), (1000, 600, 380, "#67E8F9", 32, 180)],
    )
    draw, layer = layer_draw(img)
    draw.ellipse((330, 290, 1670, 1670), outline=(255, 255, 255, 28), width=8)
    img = Image.alpha_composite(img, layer)

    shield_pts = [
        (1000, 325),
        (1490, 500),
        (1490, 930),
        (1458, 1085),
        (1368, 1255),
        (1208, 1445),
        (1000, 1665),
        (792, 1445),
        (632, 1255),
        (542, 1085),
        (510, 930),
        (510, 500),
    ]
    shield = rounded_mask(shield_pts, 34)
    img = paste_shape(
        img,
        shield,
        "#FFFFFF",
        "#DDF5EE",
        shadow=True,
        shadow_dy=44,
        shadow_blur=44,
        shadow_alpha=125,
    )

    draw, layer = layer_draw(img)
    # Внутренний контур щита.
    cx, cy = 1000, 1000
    inner = [(round(cx + (x - cx) * 0.86), round(cy + (y - cy) * 0.85)) for x, y in shield_pts]
    draw.line(inner + [inner[0]], fill=(15, 118, 110, 48), width=14, joint="curve")
    img = Image.alpha_composite(img, layer)

    bolt_pts = [(1065, 555), (790, 990), (950, 990), (865, 1305), (1195, 875), (1020, 875)]
    bolt = rounded_mask(bolt_pts, 14)
    img = paste_shape(
        img,
        bolt,
        "#FEF08A",
        "#F59E0B",
        shadow=True,
        shadow_dy=12,
        shadow_blur=16,
        shadow_alpha=90,
        outline="#D97706",
        outline_width=9,
    )

    badge = circle_mask(1435, 1350, 152)
    img = paste_shape(
        img,
        badge,
        "#34D399",
        "#059669",
        shadow=True,
        shadow_dy=24,
        shadow_blur=28,
        shadow_alpha=110,
    )
    draw, layer = layer_draw(img)
    draw.ellipse((1435 - 152, 1350 - 152, 1435 + 152, 1350 + 152), outline=(248, 250, 252, 235), width=20)
    draw.line([(1367, 1352), (1417, 1402), (1503, 1305)], fill=(255, 255, 255, 255), width=38, joint="curve")
    for px, py in ((1367, 1352), (1503, 1305)):
        draw.ellipse((px - 19, py - 19, px + 19, py + 19), fill=(255, 255, 255, 255))
    img = Image.alpha_composite(img, layer)
    return img


def load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "C:/Windows/Fonts/segoeuib.ttf" if bold else "C:/Windows/Fonts/segoeui.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def make_preview(options: list[tuple[str, str, Image.Image]], path: Path) -> None:
    card_w, card_h = 500, 590
    margin, gap = 40, 28
    width = margin * 2 + card_w * 2 + gap
    title_h = 100
    height = title_h + card_h * 2 + gap + margin
    sheet = Image.new("RGB", (width, height), rgb("#EEF2F6"))
    d = ImageDraw.Draw(sheet)
    d.text((margin, 28), "Варианты аватарки бота MAX", font=load_font(38, True), fill=rgb("#0F1F2E"))
    d.text((margin, 74), "Квадрат 500×500 PNG · проверим, как смотрится в круге и в уменьшенном виде", font=load_font(21), fill=rgb("#64748B"))
    for idx, (title, subtitle, image) in enumerate(options):
        col, row = idx % 2, idx // 2
        x = margin + col * (card_w + gap)
        y = title_h + row * (card_h + gap)
        d.rounded_rectangle((x, y, x + card_w, y + card_h), radius=24, fill=(255, 255, 255))
        avatar = image.convert("RGB").resize((450, 450), Image.Resampling.LANCZOS)
        sheet.paste(avatar, (x + 25, y + 22))
        # Круглая миниатюра 64 px для проверки читаемости.
        mini = avatar.resize((64, 64), Image.Resampling.LANCZOS)
        mask = Image.new("L", (64, 64), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, 63, 63), fill=255)
        sheet.paste(mini, (x + 412, y + 500), mask)
        d.text((x + 28, y + 490), title, font=load_font(26, True), fill=rgb("#0F1F2E"))
        d.text((x + 28, y + 526), subtitle, font=load_font(19), fill=rgb("#64748B"))
    sheet.save(path, "PNG", optimize=True)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    builders = [
        ("option-1-house-bolt", "1 · Дом и молния", "Классика: оплата дома, электроэнергия. Самый универсальный.", option_house),
        ("option-2-bulb", "2 · Лампочка с молнией", "Тепло и дружелюбно, меньше про «оплату», больше про свет.", option_bulb),
        ("option-3-mascot", "3 · Маскот-молния", "Живой персонаж с галочкой: подходит разговорному боту.", option_mascot),
        ("option-4-shield", "4 · Щит и галочка", "Надёжность и подтверждённая оплата; чуть строже.", option_shield),
    ]
    options: list[tuple[str, str, Image.Image]] = []
    for filename, title, subtitle, builder in builders:
        image = builder().convert("RGB")
        final = image.resize((FINAL, FINAL), Image.Resampling.LANCZOS)
        final.save(OUT / f"{filename}.png", "PNG", optimize=True)
        options.append((title, subtitle, final))
        print(f"Saved {filename}.png")
    make_preview(options, OUT / "preview.png")
    print("Saved preview.png")


if __name__ == "__main__":
    main()
