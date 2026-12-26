"""Короткая презентация для собственников «Энерго-бот: как начать» (7 слайдов, 1920×1080).

Запуск: python scripts/make_start_slides.py
Результат: demo/start/slide-01.png … slide-07.png и demo/start/contact-sheet.png
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.services.requisites import qr_png_bytes  # noqa: E402
from app.services.settings_service import DEFAULT_SETTINGS  # noqa: E402

from scripts.make_presentation_slides import (  # noqa: E402
    AMBER,
    DIM,
    GOLD,
    GOLD_LIGHT,
    GREEN,
    INFO,
    MUTED,
    NAVY,
    TEAL,
    TEAL_DARK,
    TEAL_SOFT,
    WHITE,
    add_avatar,
    add_glow,
    add_soft_shadow,
    avatar_circle,
    card,
    chat_bubble,
    chat_button,
    chat_button_row,
    chat_file_bubble,
    chat_system,
    draw_decor,
    draw_paragraph,
    draw_receipt_thumb,
    fit_font,
    font,
    footer,
    header,
    icon_badge,
    make_bg,
    phone_frame,
    phone_header,
    phone_input,
    pill,
    sparkle,
    wrap_lines,
)

TOTAL = 7
OUT_DIR = ROOT / "demo" / "start"
QR_PAYLOAD = (
    "ST00012|"
    f"Name={DEFAULT_SETTINGS['req_recipient']}|"
    f"PersonalAcc={DEFAULT_SETTINGS['req_account']}|"
    f"BankName={DEFAULT_SETTINGS['req_bank']}|"
    f"BIC={DEFAULT_SETTINGS['req_bic']}|"
    f"CorrespAcc={DEFAULT_SETTINGS['req_corr_account']}|"
    f"PayeeINN={DEFAULT_SETTINGS['req_inn']}|"
    f"KPP={DEFAULT_SETTINGS['req_kpp']}|"
    f"Purpose=Оплата электроэнергии по договору {DEFAULT_SETTINGS['req_contract']}. "
    f"Номер счётчика {DEFAULT_SETTINGS['req_meter_number']}"
)


def _qr_image(size: int) -> Image.Image:
    # Берём настоящий постоянный QR из реквизитов приложения (без суммы).
    req = {
        "recipient": DEFAULT_SETTINGS["req_recipient"],
        "inn": DEFAULT_SETTINGS["req_inn"],
        "kpp": DEFAULT_SETTINGS["req_kpp"],
        "account": DEFAULT_SETTINGS["req_account"],
        "bank_name": DEFAULT_SETTINGS["req_bank"],
        "bic": DEFAULT_SETTINGS["req_bic"],
        "corr_account": DEFAULT_SETTINGS["req_corr_account"],
        "contract": DEFAULT_SETTINGS["req_contract"],
        "payer_name": DEFAULT_SETTINGS["req_payer_name"],
        "payer_address": DEFAULT_SETTINGS["req_payer_address"],
        "meter_number": DEFAULT_SETTINGS["req_meter_number"],
    }
    data = qr_png_bytes(req)
    img = Image.open(io.BytesIO(data)).convert("RGB")
    return img.resize((size, size), Image.Resampling.NEAREST)


def _footer(img: Image.Image, n: int) -> None:
    footer(img, n, TOTAL)


def _step_card(
    img: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    num: str,
    title: str,
    desc: str,
    *,
    num_size: int = 34,
    title_size: int = 29,
    desc_size: int = 22,
    accent=GOLD,
    desc_width: int | None = None,
) -> None:
    card(img, (x, y, x + w, y + h), 24, fill=(255, 255, 255, 11), outline=(255, 255, 255, 30))
    d = ImageDraw.Draw(img, "RGBA")
    r = num_size + 6
    cy = y + 54
    d.ellipse((x + 28, cy - r, x + 28 + 2 * r, cy + r), fill=(*accent[:3], 28), outline=(*accent[:3], 170), width=2)
    d.text((x + 28 + r, cy), num, font=font(num_size, "bold"), fill=accent, anchor="mm")
    tx = x + 28 + 2 * r + 22
    d.text((tx, y + 22), title, font=font(title_size, "bold"), fill=WHITE)
    draw_paragraph(d, tx, y + 66, desc, font(desc_size), desc_width or (w - (tx - x) - 28), fill=MUTED, line_mult=1.26)


def _warn_card(
    img: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    title: str,
    desc: str,
    *,
    fg=GOLD_LIGHT,
    bg=(251, 191, 36, 16),
    outline=(251, 191, 36, 100),
    icon="lock",
    icon_color=GOLD,
    desc_color=(236, 227, 196, 255),
) -> None:
    card(img, (x, y, x + w, y + h), 24, fill=bg, outline=outline)
    d = ImageDraw.Draw(img, "RGBA")
    cy = y + h // 2
    icon_badge(img, x + 56, cy, 30, icon, color=icon_color, bg=(*icon_color[:3], 26), border=(*icon_color[:3], 90))
    d = ImageDraw.Draw(img, "RGBA")
    d.text((x + 104, y + 22), title, font=font(27, "bold"), fill=fg)
    draw_paragraph(d, x + 104, y + 64, desc, font(22), w - 134, fill=desc_color, line_mult=1.26)


# ---------------------------------------------------------------------------
# Слайды
# ---------------------------------------------------------------------------

def slide_01() -> Image.Image:
    img = make_bg("#051624", "#0B5C5A")
    add_glow(img, 1490, 450, 520, 500, (45, 212, 191), 76, 170)
    add_glow(img, 1580, 790, 320, 260, (251, 191, 36), 42, 150)
    add_glow(img, 240, 880, 380, 300, (56, 189, 248), 24, 160)
    d = draw_decor(img, ring_center=(1500, 460), ring_r=352)
    d.ellipse((1200, 160, 1800, 760), outline=(255, 255, 255, 18), width=2)
    sparkle(d, 1160, 260, 26, (253, 230, 138, 200))
    sparkle(d, 1840, 360, 20, (153, 246, 228, 170))
    sparkle(d, 1240, 750, 18, (153, 246, 228, 150))
    d.ellipse((1780, 760, 1804, 784), fill=(251, 191, 36, 190))

    add_avatar(img, 1500, 460, 430, ring=True, shadow=True, double_ring=True)

    # Карточка под аватаром
    card(img, (1280, 770, 1800, 930), 26, fill=(8, 26, 42, 228), outline=(125, 238, 220, 80), shadow=True)
    d = ImageDraw.Draw(img, "RGBA")
    d.text((1312, 796), "КОРОТКАЯ ПАМЯТКА", font=font(18, "bold"), fill=TEAL_SOFT)
    d.text((1312, 830), "Как начать и оплатить", font=font(29, "bold"), fill=WHITE)
    d.text((1312, 874), "1. Ссылка  2. Реквизиты и QR", font=font(18), fill=MUTED)
    d.text((1312, 902), "3. Оплата в банке  4. Чек и показания", font=font(18), fill=MUTED)

    pill(
        img, 96, 104,
        "ПАМЯТКА ДЛЯ СОБСТВЕННИКОВ",
        f=font(22, "bold"), fg=GOLD_LIGHT, bg=(251, 191, 36, 18), outline=(251, 191, 36, 80), dot=GOLD,
    )
    d = ImageDraw.Draw(img, "RGBA")
    d.text((96, 180), "Энерго-бот:", font=font(84, "bold"), fill=WHITE)
    d.text((96, 276), "как начать", font=font(90, "bold"), fill=GOLD)
    draw_paragraph(
        d,
        100, 410,
        "Короткая инструкция: получите персональную ссылку, посмотрите реквизиты и постоянный QR, оплатите электроэнергию и отправьте боту чек с показаниями.",
        font(29), 820, fill=MUTED, line_mult=1.35,
    )

    chips = [
        ("1 · Ссылка от администратора", 398),
        ("2 · Реквизиты и QR", 300),
        ("3 · Оплата в банке", 286),
        ("4 · Чек и показания в боте", 380),
    ]
    x0, y0 = 96, 686
    x = x0
    for text, w in chips:
        if x + w > 950:
            x = x0
            y0 += 62
        pill(img, x, y0, text, f=font(21, "semibold"), fg=WHITE, bg=(255, 255, 255, 14), outline=(255, 255, 255, 46), pad_x=18, pad_y=12, dot=TEAL)
        x += w + 12

    d = ImageDraw.Draw(img, "RGBA")
    d.text((100, 888), "Пример оплаты за январь 2027 · 4 шага в MAX", font=font(22), fill=DIM)
    _footer(img, 1)
    return img


def slide_02() -> Image.Image:
    img = make_bg()
    add_glow(img, 1510, 520, 500, 480, (45, 212, 191), 52, 170)
    add_glow(img, 360, 900, 320, 240, (251, 191, 36), 22, 150)
    draw_decor(img, ring_center=(1420, 560), ring_r=420)
    header(img, "Старт", "Получите персональную ссылку")

    steps = [
        ("1", "Получите ссылку лично", "Администратор пришлёт вам персональную ссылку на бота в MAX. Не пересылайте её другим."),
        ("2", "Откройте и нажмите «Начать»", "Бот запомнит ваш аккаунт MAX и привяжет его к вашей карточке."),
        ("3", "В меню появится всё нужное", "«Реквизиты» — чтобы посмотреть QR и реквизиты; «Сдать чек и показания» — чтобы отчитаться."),
    ]
    for i, (num, title, desc) in enumerate(steps):
        y = 286 + i * 150
        _step_card(img, 96, y, 900, 134, num, title, desc, title_size=29, desc_size=21)

    # Пример ссылки
    link_y = 752
    card(img, (96, link_y, 996, link_y + 160), 24, fill=(251, 191, 36, 14), outline=(251, 191, 36, 95))
    d = ImageDraw.Draw(img, "RGBA")
    d.text((124, link_y + 20), "Пример персональной ссылки", font=font(24, "bold"), fill=GOLD_LIGHT)
    d.rounded_rectangle((124, link_y + 60, 968, link_y + 112), radius=14, fill=(5, 16, 27, 210), outline=(255, 255, 255, 26), width=1)
    d.text((144, link_y + 86), "https://max.ru/se1000018863_bot?start=ВАШ_КОД", font=font(21, "semibold"), fill=TEAL_SOFT, anchor="lm")
    d.text((124, link_y + 124), "Код у каждого свой. Старая ссылка после привязки больше не работает.", font=font(18), fill=(236, 227, 196, 235))

    # Телефон с меню бота
    px, py, pw, ph = 1150, 150, 580, 770
    screen = phone_frame(img, px, py, pw, ph)
    cx1, cy1, cx2, cy2 = phone_header(img, screen)
    cw = cx2 - cx1
    y = cy1 + 4
    y = chat_system(img, cx1, y, cw, "Вы привязаны к боту") + 12
    y = chat_bubble(
        img, cx1, y, cw,
        "Здравствуйте! Это бот учёта оплаты электроэнергии. Здесь можно посмотреть реквизиты, сдать чек и показания, проверить свои платежи.",
        "bot", fsize=20,
    ) + 14
    y = chat_button(img, cx1, y, cw, "Сдать чек и показания", primary=True, fsize=20) + 10
    y = chat_button_row(img, cx1, y, cw, ["Данные о платежах", "Реквизиты"], fsize=18) + 10
    y = chat_button_row(img, cx1, y, cw, ["Общая сводка", "Помощь"], fsize=18) + 12
    phone_input(img, screen)
    pill(img, px + 92, py + ph + 18, "Сначала — персональная ссылка и «Начать»", f=font(20, "semibold"), fg=TEAL_SOFT, bg=(45, 212, 191, 18), outline=(94, 234, 212, 70), dot=TEAL)
    _footer(img, 2)
    return img


def slide_03() -> Image.Image:
    img = make_bg()
    add_glow(img, 1520, 520, 500, 480, (45, 212, 191), 46, 170)
    add_glow(img, 300, 900, 320, 240, (251, 191, 36), 18, 150)
    draw_decor(img, ring_center=(1490, 560), ring_r=430)
    header(img, "Реквизиты", "Нажмите «Реквизиты» — бот пришлёт QR")

    items = [
        ("1", "Где нажать", "В меню бота — кнопка «Реквизиты» или команда /requisites."),
        ("2", "Что приходит", "Полные реквизиты, постоянный QR-картинка и ссылка на страницу QR."),
        ("3", "Суммы в QR нет", "QR постоянный, без суммы. Сумму банк попросит ввести вручную."),
    ]
    for i, (num, title, desc) in enumerate(items):
        y = 280 + i * 154
        _step_card(img, 96, y, 930, 138, num, title, desc, title_size=29, desc_size=22)

    _warn_card(
        img, 96, 752, 930, 166,
        "Постоянный QR можно сохранить или распечатать",
        "Он не меняется от месяца к месяцу. Сумма зависит от показаний: в январе минимум 400 ₽ (МОП), плюс расход × 15,95 ₽/кВт·ч.",
        icon="shield", icon_color=TEAL_SOFT, fg=TEAL_SOFT,
        bg=(45, 212, 191, 14), outline=(45, 212, 191, 95), desc_color=(206, 242, 238, 245),
    )

    # Правая карточка с настоящим QR и ключевыми реквизитами
    qx, qy, qw, qh = 1088, 228, 736, 688
    card(img, (qx, qy, qx + qw, qy + qh), 32, fill=(248, 250, 252, 255), outline=(255, 255, 255, 120), shadow=True)
    qr = _qr_image(290)
    img.paste(qr, (qx + (qw - 290) // 2, qy + 24))
    d = ImageDraw.Draw(img, "RGBA")
    d.text((qx + qw // 2, qy + 342), "Постоянный QR · без суммы", font=font(24, "bold"), fill=(7, 40, 56, 255), anchor="mm")
    d.line((qx + 36, qy + 372, qx + qw - 36, qy + 372), fill=(203, 213, 225, 255), width=2)
    rows = [
        ("Получатель", "Самарское отделение ПАО «Самараэнерго»"),
        ("ИНН / КПП", "6315222985 · 631645001"),
        ("Счёт", "40702810454110106335"),
        ("Банк", "ПОВОЛЖСКИЙ БАНК ПАО СБЕРБАНК"),
        ("БИК / к/с", "043601607 · 30101810200000000607"),
        ("Договор / счётчик", "20-8920Э · 35410868"),
    ]
    d = ImageDraw.Draw(img, "RGBA")
    ry = qy + 392
    for label, value in rows:
        d.text((qx + 38, ry), label, font=font(15, "semibold"), fill=(71, 85, 105, 255))
        d.text((qx + 38, ry + 21), value, font=font(20, "bold"), fill=(15, 23, 42, 255))
        ry += 47
    _footer(img, 3)
    return img


def slide_04() -> Image.Image:
    img = make_bg()
    add_glow(img, 1460, 520, 520, 480, (45, 212, 191), 46, 170)
    add_glow(img, 320, 880, 320, 230, (251, 191, 36), 18, 150)
    draw_decor(img, ring_center=(1430, 550), ring_r=430)
    header(img, "Оплата", "Пример оплаты по QR")

    steps = [
        ("1", "Откройте банк → «Оплата по QR»", "Отсканируйте постоянный QR из бота или введите реквизиты вручную."),
        (
            "2",
            "Введите сумму вручную",
            "Пример за январь: показание 6245 − 6228 = 17 кВт·ч; 17 × 15,95 + 400 = 671,15\u00a0₽. Если расход 0 — только МОП 400\u00a0₽.",
        ),
        ("3", "Оплатите и сохраните чек", "Фото или PDF чека понадобится боту на первом шаге."),
    ]
    heights = [138, 176, 138]
    y = 278
    for (num, title, desc), h in zip(steps, heights):
        _step_card(img, 96, y, 940, h, num, title, desc, title_size=29, desc_size=21)
        y += h + 12

    _warn_card(
        img, 96, 806, 940, 122,
        "В QR нет суммы — введите её в банке сами",
        "Перед оплатой сверьте получателя: Самарское отделение ПАО «Самараэнерго».",
        icon="receipt", icon_color=GOLD,
    )

    # Телефон: экран банка
    px, py, pw, ph = 1120, 140, 610, 830
    screen = phone_frame(img, px, py, pw, ph)
    sx1, sy1, sx2, sy2 = screen
    d = ImageDraw.Draw(img, "RGBA")
    # Светлый экран банка
    bx1, by1, bx2, by2 = sx1 + 12, sy1 + 18, sx2 - 12, sy2 - 18
    d.rounded_rectangle((bx1, by1, bx2, by2), radius=36, fill=(248, 250, 252, 255), outline=(226, 232, 240, 255), width=2)
    d.text((bx1 + 34, by1 + 42), "Оплата по QR", font=font(27, "bold"), fill=(15, 23, 42, 255))
    d.text((bx1 + 34, by1 + 80), "MAX Банк · пример экрана", font=font(16), fill=(100, 116, 139, 255))

    # Мини-QR справа сверху
    mini_qr = _qr_image(110)
    d.rounded_rectangle((bx2 - 144, by1 + 28, bx2 - 24, by1 + 148), radius=14, fill=WHITE, outline=(226, 232, 240, 255), width=2)
    img.paste(mini_qr, (bx2 - 140, by1 + 32))
    d = ImageDraw.Draw(img, "RGBA")

    # Реквизиты
    rx1, ry1, rx2, ry2 = bx1 + 28, by1 + 176, bx2 - 28, by1 + 388
    d.rounded_rectangle((rx1, ry1, rx2, ry2), radius=20, fill=(241, 245, 249, 255), outline=(226, 232, 240, 255), width=2)
    tx = rx1 + 24
    d.text((tx, ry1 + 20), "Получатель", font=font(15, "semibold"), fill=(100, 116, 139, 255))
    d.text((tx, ry1 + 42), "Самарское отделение ПАО «Самараэнерго»", font=font(20, "bold"), fill=(15, 23, 42, 255))
    d.text((tx, ry1 + 84), "Счёт", font=font(15, "semibold"), fill=(100, 116, 139, 255))
    d.text((tx, ry1 + 106), "40702810454110106335", font=font(21, "bold"), fill=(15, 23, 42, 255))
    d.text((tx, ry1 + 148), "Договор 20-8920Э · счётчик 35410868", font=font(18), fill=(71, 85, 105, 255))

    # Сумма
    ax1, ay1, ax2, ay2 = bx1 + 28, ry2 + 44, bx2 - 28, ry2 + 218
    d.rounded_rectangle((ax1, ay1, ax2, ay2), radius=22, fill=(255, 251, 235, 255), outline=(251, 191, 36, 180), width=2)
    d.text((ax1 + 26, ay1 + 22), "Сумма платежа — вводится вручную", font=font(18, "semibold"), fill=(146, 64, 14, 255))
    d.text((ax1 + 26, ay1 + 62), "671,15 ₽", font=font(58, "bold"), fill=(15, 23, 42, 255))
    d.text((ax1 + 26, ay1 + 142), "в QR суммы нет", font=font(17), fill=(146, 64, 14, 255))

    # Кнопка
    btn_y = ay2 + 30
    d.rounded_rectangle((bx1 + 28, btn_y, bx2 - 28, btn_y + 70), radius=22, fill=(13, 110, 104, 255))
    d.text(((bx1 + bx2) // 2, btn_y + 35), "Оплатить 671,15 ₽", font=font(26, "bold"), fill=WHITE, anchor="mm")
    d.text(((bx1 + bx2) // 2, btn_y + 104), "После оплаты сохраните чек → он понадобится боту", font=font(17), fill=(71, 85, 105, 255), anchor="mm")

    _footer(img, 4)
    return img


def slide_05() -> Image.Image:
    img = make_bg()
    add_glow(img, 1500, 520, 520, 480, (45, 212, 191), 50, 170)
    add_glow(img, 320, 880, 320, 230, (251, 191, 36), 20, 150)
    draw_decor(img, ring_center=(1470, 560), ring_r=430)
    header(img, "Шаги 1–2 из 4", "Чек и фото показаний")

    _step_card(
        img, 96, 286, 940, 170, "1", "Пришлите чек",
        "Фото или PDF чека об оплате. В примере — чек на 671,15 ₽. Бот попросит именно чек и сохранит его в карточке.",
        title_size=31, desc_size=23,
    )
    _step_card(
        img, 96, 476, 940, 170, "2", "Пришлите фото показаний счётчика",
        "Сфотографируйте табло целиком, чтобы цифры были хорошо видны. В примере — счётчик «41.7».",
        title_size=31, desc_size=23,
    )
    _warn_card(
        img, 96, 668, 940, 180,
        "Подсказка",
        "Чек и фото можно присылать двумя сообщениями подряд. Бот сам подскажет следующий шаг и попросит именно тот файл, который ещё нужен.",
        icon="chat", icon_color=TEAL_SOFT, fg=TEAL_SOFT,
        bg=(45, 212, 191, 14), outline=(45, 212, 191, 95), desc_color=(206, 242, 238, 245),
    )

    px, py, pw, ph = 1190, 140, 560, 780
    screen = phone_frame(img, px, py, pw, ph)
    cx1, cy1, cx2, cy2 = phone_header(img, screen)
    cw = cx2 - cx1
    y = cy1 - 2
    y = chat_bubble(
        img, cx1, y, cw,
        "Оплата за Январь 2027.\nШаг 1 из 4: пришлите чек (фото или PDF).",
        "bot", fsize=19,
    ) + 10
    y = chat_file_bubble(img, cx2, y, "Чек · PDF", "receipt", width=266) + 12
    y = chat_bubble(
        img, cx1, y, cw,
        "Чек получен.\nШаг 2 из 4: пришлите фото показаний счётчика.",
        "bot", fsize=19,
    ) + 10
    y = chat_file_bubble(img, cx2, y, "Фото счётчика", "meter", width=266) + 12
    y = chat_bubble(
        img, cx1, y, cw,
        "Фото получено.\nШаг 3 из 4: введите показание счётчика «41.7».",
        "bot", fsize=19,
    ) + 8
    phone_input(img, screen)

    pill(img, px + 92, py + ph + 18, "Оба файла сохраняются в карточке платежа", f=font(20, "semibold"), fg=TEAL_SOFT, bg=(45, 212, 191, 18), outline=(94, 234, 212, 70), dot=TEAL)
    _footer(img, 5)
    return img


def slide_06() -> Image.Image:
    img = make_bg()
    add_glow(img, 1500, 520, 520, 480, (45, 212, 191), 50, 170)
    add_glow(img, 320, 880, 320, 230, (251, 191, 36), 20, 150)
    draw_decor(img, ring_center=(1470, 560), ring_r=430)
    header(img, "Шаги 3–4 из 4", "Показание и сумма → проверка")

    _step_card(
        img, 96, 286, 940, 156, "3", "Введите показание числом",
        "Только цифры с табло. В примере: 6245 (предыдущее показание — 6228).",
        title_size=31, desc_size=23,
    )
    _step_card(
        img, 96, 456, 940, 156, "4", "Введите сумму из чека",
        "Вручную, например 671,15. Бот сверит её с начислением: 17 × 15,95 + 400 = 671,15 ₽.",
        title_size=31, desc_size=23,
    )
    # Итог/правила
    card(img, (96, 626, 1036, 936), 24, fill=(255, 255, 255, 11), outline=(255, 255, 255, 30))
    icon_badge(img, 150, 684, 30, "check", color=GREEN, bg=(52, 211, 153, 24), border=(52, 211, 153, 90))
    d = ImageDraw.Draw(img, "RGBA")
    d.text((198, 664), "Автопроверка после шага 4", font=font(28, "bold"), fill=WHITE)
    rules = [
        ("Подтверждено", "сумма совпала или разница в пределах допуска max(15 ₽, 1%)", GREEN),
        ("Недоплата", "сумма меньше начисления больше допуска — бот напишет один раз", GOLD),
        ("На проверке", "показание ниже предыдущего или резко выросло — проверит администратор", INFO),
    ]
    ry = 732
    for name, desc, color in rules:
        d.ellipse((126, ry + 10, 140, ry + 24), fill=color)
        d.text((156, ry), name, font=font(21, "bold"), fill=color)
        d.text((156 + int(d.textlength(name, font=font(21, "bold"))) + 16, ry + 1), desc, font=font(19), fill=MUTED)
        ry += 54

    px, py, pw, ph = 1130, 136, 650, 820
    screen = phone_frame(img, px, py, pw, ph)
    cx1, cy1, cx2, cy2 = phone_header(img, screen)
    cw = cx2 - cx1
    y = cy1 - 2
    y = chat_bubble(
        img, cx1, y, cw,
        "Шаг 3 из 4: введите показание счётчика «41.7».\nПредыдущее показание: 6228.",
        "bot", fsize=19,
    ) + 10
    y = chat_bubble(img, cx1, y, cw, "6245", "user", fsize=22, weight="semibold") + 10
    y = chat_bubble(
        img, cx1, y, cw,
        "Показания приняты: расход 17 кВт·ч.\nНачислено: 17 × 15,95 + 400 = 671,15 ₽.\nШаг 4 из 4: введите сумму из чека.",
        "bot", fsize=19,
    ) + 10
    y = chat_bubble(img, cx1, y, cw, "671,15", "user", fsize=22, weight="semibold") + 10
    y = chat_bubble(
        img, cx1, y, cw,
        "Оплата за Январь 2027 подтверждена.\nНачислено 671,15 ₽ · оплачено 671,15 ₽ · баланс 0 ₽.",
        "bot", fsize=19, bg=(15, 78, 72, 255), outline=(52, 211, 153, 130),
    ) + 8
    phone_input(img, screen)
    _footer(img, 6)
    return img


def slide_07() -> Image.Image:
    img = make_bg()
    add_glow(img, 1520, 500, 520, 450, (45, 212, 191), 40, 170)
    add_glow(img, 280, 860, 320, 220, (251, 191, 36), 14, 150)
    draw_decor(img, ring_center=(1540, 520), ring_r=440)
    header(img, "Результат", "Так оплата видна в панели администратора")

    # Светлая панель администратора
    x, y, w, h = 96, 248, 1728, 600
    add_soft_shadow(img, (x, y, x + w, y + h), 28, dy=18, blur=30, alpha=110)
    d = ImageDraw.Draw(img, "RGBA")
    # Тёмная шапка панели
    d.rounded_rectangle((x, y, x + w, y + 58), radius=26, fill=(15, 42, 58, 255))
    d.rectangle((x, y + 30, x + w, y + 58), fill=(15, 42, 58, 255))
    # Светлая область
    d.rounded_rectangle((x, y + 52, x + w, y + h), radius=26, fill=(248, 250, 252, 255), outline=(203, 213, 225, 255), width=2)
    d.rectangle((x + 2, y + 52, x + w - 2, y + 74), fill=(248, 250, 252, 255))
    # Шапка: логотип и навигация
    av = avatar_circle(30)
    img.paste(av, (x + 22, y + 14))
    d = ImageDraw.Draw(img, "RGBA")
    d.text((x + 62, y + 29), "Учёт оплаты", font=font(20, "bold"), fill=WHITE, anchor="lm")
    nav = ["Сводка", "Собственники", "Периоды", "Проверка", "История", "Импорт", "Реквизиты"]
    nx = x + 250
    for i, label in enumerate(nav):
        if i == 0:
            d.rounded_rectangle((nx - 10, y + 12, nx + int(d.textlength(label, font=font(16, "semibold"))) + 12, y + 46), radius=8, fill=(255, 255, 255, 28))
        d.text((nx, y + 29), label, font=font(16, "semibold" if i == 0 else "regular"), fill=WHITE if i == 0 else (203, 213, 225, 255), anchor="lm")
        nx += int(d.textlength(label, font=font(16, "semibold"))) + 34
    d.text((x + w - 26, y + 29), "администратор", font=font(15), fill=(203, 213, 225, 255), anchor="rm")

    # Левая часть — сводка и таблица
    lx = x + 32
    ly = y + 78
    d.text((lx, ly), "Сводка по оплате", font=font(28, "bold"), fill=(15, 23, 42, 255))
    d.text((lx, ly + 38), "Январь 2027 (за декабрь 2026) · срок до 15.01.2027 · период открыт", font=font(16), fill=(100, 116, 139, 255))
    # Тариф и МОП
    d.rounded_rectangle((lx, ly + 74, lx + 560, ly + 126), radius=14, fill=(230, 247, 245, 255), outline=(94, 234, 212, 255), width=2)
    d.text((lx + 18, ly + 100), "Тариф и МОП:  15,95 ₽/кВт·ч  ·  МОП 400 ₽", font=font(19, "bold"), fill=(12, 74, 72, 255), anchor="lm")
    d.text((lx + 1050, ly + 100), "Оплачено: 671,15 ₽ · ждут сдачи: 14", font=font(16), fill=(100, 116, 139, 255), anchor="rm")

    # Таблица
    tx = lx + 2
    ty = ly + 154
    table_w = 1054
    cols = [
        ("Собственник", 0, 172),
        ("Статус", 172, 122),
        ("Показание / расход", 294, 162),
        ("Начислено", 456, 108),
        ("Оплачено", 564, 106),
        ("Баланс", 670, 108),
        ("Сдано", 778, 116),
        ("Действия", 894, 160),
    ]
    d.rounded_rectangle((tx - 2, ty, tx + table_w, ty + 44), radius=10, fill=(241, 245, 249, 255))
    for label, dx, cw in cols:
        d.text((tx + dx + 12, ty + 22), label, font=font(14, "bold"), fill=(71, 85, 105, 255), anchor="lm")
    # Строка Гульназ
    ry = ty + 54
    row_h = 82
    d.rounded_rectangle((tx, ry, tx + table_w, ry + row_h), radius=12, fill=(236, 253, 245, 255), outline=(52, 211, 153, 190), width=2)
    d.text((tx + 12, ry + 24), "Гульназ", font=font(20, "bold"), fill=(15, 23, 42, 255))
    d.text((tx + 12, ry + 53), "41.7 · плательщик", font=font(13), fill=(100, 116, 139, 255))
    # статус
    sx = tx + 172 + 7
    pill_w = 108
    d.rounded_rectangle((sx, ry + 25, sx + pill_w, ry + 57), radius=16, fill=(22, 163, 74, 255))
    d.text((sx + pill_w // 2, ry + 41), "Подтверждено", font=font(13, "bold"), fill=WHITE, anchor="mm")
    d.text((tx + 294 + 10, ry + 24), "6245", font=font(20, "bold"), fill=(15, 23, 42, 255))
    d.text((tx + 294 + 66, ry + 27), "· 17 кВт·ч", font=font(15), fill=(51, 65, 85, 255))
    d.text((tx + 294 + 10, ry + 53), "было 6228", font=font(13), fill=(100, 116, 139, 255))
    for text_value, dx in (("671,15 ₽", 456), ("671,15 ₽", 564), ("0 ₽", 670)):
        d.text((tx + dx + 12, ry + 41), text_value, font=font(18, "bold"), fill=(15, 23, 42, 255), anchor="lm")
    d.text((tx + 778 + 12, ry + 30), "26.12.2026", font=font(15), fill=(51, 65, 85, 255))
    d.text((tx + 778 + 12, ry + 53), "только что", font=font(13), fill=(100, 116, 139, 255))
    # Кнопка «Показания» для каждого пользователя
    bx = tx + 894 + 10
    d.rounded_rectangle((bx, ry + 22, bx + 132, ry + 60), radius=12, fill=(255, 255, 255, 255), outline=(13, 110, 104, 200), width=2)
    d.text((bx + 66, ry + 41), "Показания", font=font(15, "bold"), fill=(13, 110, 104, 255), anchor="mm")

    # Вторая строка (для контекста)
    ry2 = ry + row_h + 10
    d.rounded_rectangle((tx, ry2, tx + table_w, ry2 + 64), radius=12, fill=(255, 255, 255, 255), outline=(226, 232, 240, 255), width=1)
    d.text((tx + 12, ry2 + 32), "Иван", font=font(18), fill=(51, 65, 85, 255), anchor="lm")
    d.text((tx + 172 + 12, ry2 + 32), "Не сдал", font=font(16), fill=(185, 28, 28, 255), anchor="lm")
    d.text((tx + 294 + 10, ry2 + 32), "—", font=font(17), fill=(100, 116, 139, 255), anchor="lm")
    d.text((tx + 456 + 10, ry2 + 32), "400,00 ₽", font=font(17), fill=(51, 65, 85, 255), anchor="lm")
    d.text((tx + 564 + 12, ry2 + 32), "—", font=font(17), fill=(100, 116, 139, 255), anchor="lm")
    d.text((tx + 670 + 10, ry2 + 32), "долг 400 ₽", font=font(16), fill=(185, 28, 28, 255), anchor="lm")
    d.text((tx + 778 + 12, ry2 + 32), "—", font=font(17), fill=(100, 116, 139, 255), anchor="lm")
    d.rounded_rectangle((tx + 894 + 10, ry2 + 15, tx + 894 + 142, ry2 + 51), radius=12, fill=WHITE, outline=(203, 213, 225, 255), width=2)
    d.text((tx + 894 + 76, ry2 + 33), "Показания", font=font(15, "bold"), fill=(51, 65, 85, 255), anchor="mm")

    d.text((tx + 2, ry2 + 90), "Строка «Гульназ» обновилась сразу после ответа бота: статус, показание, начисление, оплата и баланс.", font=font(17), fill=(100, 116, 139, 255))
    d.text((tx + 2, ry2 + 120), "Кнопка «Показания» у каждого пользователя открывает все сданные показания (справочно).", font=font(17, "semibold"), fill=(13, 110, 104, 255))

    # Правая карточка — детали платежа
    cx = x + 1118
    cy = y + 78
    cw = w - 1118 - 30
    d.rounded_rectangle((cx, cy, cx + cw, y + h - 24), radius=18, fill=WHITE, outline=(203, 213, 225, 255), width=2)
    d.text((cx + 24, cy + 22), "Карточка платежа", font=font(23, "bold"), fill=(15, 23, 42, 255))
    d.text((cx + 24, cy + 54), "Гульназ · Январь 2027", font=font(16), fill=(100, 116, 139, 255))
    lines = [
        ("Показание", "6228 → 6245 · 17 кВт·ч"),
        ("Начислено", "17 × 15,95 + МОП 400 = 671,15 ₽"),
        ("К оплате", "671,15 ₽ · допуск 15,00 ₽"),
        ("Оплачено", "671,15 ₽ по чеку"),
        ("Баланс", "0 ₽"),
    ]
    yy = cy + 90
    for label, value in lines:
        d.text((cx + 24, yy), label, font=font(14, "semibold"), fill=(100, 116, 139, 255))
        d.text((cx + 24, yy + 19), value, font=font(17, "bold"), fill=(15, 23, 42, 255))
        yy += 47
    d.line((cx + 24, yy + 4, cx + cw - 24, yy + 4), fill=(226, 232, 240, 255), width=2)
    d.text((cx + 24, yy + 18), "Попытки сдачи (версии)", font=font(17, "bold"), fill=(13, 110, 104, 255))
    d.text((cx + 24, yy + 46), "Версия №1 · Подтверждено", font=font(17, "bold"), fill=(15, 23, 42, 255))
    d.text((cx + 24, yy + 72), "Чек + фото показаний · сумма 671,15 ₽", font=font(15), fill=(71, 85, 105, 255))
    # Мини-иконки файлов
    iy = yy + 100
    d.rounded_rectangle((cx + 24, iy, cx + 132, iy + 42), radius=10, fill=(236, 253, 245, 255), outline=(52, 211, 153, 190), width=1)
    d.text((cx + 78, iy + 21), "Чек PDF", font=font(15, "semibold"), fill=(6, 95, 70, 255), anchor="mm")
    d.rounded_rectangle((cx + 144, iy, cx + 306, iy + 42), radius=10, fill=(236, 253, 245, 255), outline=(52, 211, 153, 190), width=1)
    d.text((cx + 225, iy + 21), "Фото показаний", font=font(15, "semibold"), fill=(6, 95, 70, 255), anchor="mm")

    # Нижние подсказки
    pill(
        img, 96, 876,
        "Панель: energo.aillix.ru/admin  →  Сводка  →  период «Январь 2027»  →  строка «Гульназ»",
        f=font(21, "semibold"), fg=WHITE, bg=(255, 255, 255, 14), outline=(255, 255, 255, 48), pad_x=20, pad_y=12, dot=TEAL,
    )
    pill(
        img, 96, 932,
        "Статус «Подтверждено» ставится автоматически после сверки; при расхождении — «Недоплата» или «На проверке»",
        f=font(19), fg=TEAL_SOFT, bg=(45, 212, 191, 14), outline=(45, 212, 191, 70), pad_x=18, pad_y=10, dot=GREEN,
    )
    _footer(img, 7)
    return img


def make_contact_sheet(paths: list[Path], out_path: Path) -> None:
    thumbs = [Image.open(p).convert("RGB").resize((640, 360), Image.Resampling.LANCZOS) for p in paths]
    cols = 2
    rows = (len(thumbs) + cols - 1) // cols
    pad = 20
    sheet = Image.new("RGB", (cols * 640 + (cols + 1) * pad, rows * 360 + (rows + 1) * pad), (6, 24, 39))
    for i, thumb in enumerate(thumbs):
        x = pad + (i % cols) * (640 + pad)
        y = pad + (i // cols) * (360 + pad)
        sheet.paste(thumb, (x, y))
    sheet.save(out_path)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    builders = [slide_01, slide_02, slide_03, slide_04, slide_05, slide_06, slide_07]
    paths: list[Path] = []
    for i, builder in enumerate(builders, start=1):
        img = builder()
        path = OUT_DIR / f"slide-{i:02d}.png"
        img.save(path)
        paths.append(path)
        print("Saved", path.relative_to(ROOT))
    make_contact_sheet(paths, OUT_DIR / "contact-sheet.png")
    print("Saved", (OUT_DIR / "contact-sheet.png").relative_to(ROOT))


if __name__ == "__main__":
    main()
