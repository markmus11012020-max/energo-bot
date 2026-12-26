"""Сборка PDF, PPTX и краткого текста к презентации «Энерго-бот: как начать»."""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.util import Inches

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEMO = ROOT / "demo"
SLIDES_DIR = DEMO / "start"
PDF_PATH = DEMO / "Энерго-бот_как_начать.pdf"
PPTX_PATH = DEMO / "Энерго-бот_как_начать.pptx"
SCRIPT_PATH = DEMO / "как_начать.md"

SLIDES = [
    "Энерго-бот: как начать. Короткая памятка для собственников: ссылка, реквизиты и QR, оплата и 4 шага в боте.",
    "Получите персональную ссылку у администратора, откройте её в MAX и нажмите «Начать». Ссылка личная — не пересылайте её другим.",
    "В меню бота нажмите «Реквизиты» (или отправьте /requisites): придут полные реквизиты и постоянный QR-код без суммы.",
    "Оплатите по QR или реквизитам в банке, введя сумму вручную. Пример за январь: показание 6245 − 6228 = 17 кВт·ч; 17 × 15,95 + 400 = 671,15 ₽. Сохраните чек.",
    "В боте нажмите «Сдать чек и показания». Шаг 1 — пришлите чек (фото или PDF). Шаг 2 — пришлите фото показаний счётчика.",
    "Шаг 3 — введите показание числом (в примере 6245). Шаг 4 — введите сумму из чека (671,15). Бот сверит расчёт и покажет статус.",
    "В панели администратора оплата сразу отражается в сводке и карточке платежа: статус «Подтверждено», показание и расход, начисление, оплата, баланс, чек и фото. У каждого пользователя есть кнопка «Показания» — последние сданные показания справочно.",
]


def build_pdf(paths: list[Path]) -> None:
    images = [Image.open(path).convert("RGB") for path in paths]
    images[0].save(PDF_PATH, "PDF", resolution=150.0, save_all=True, append_images=images[1:])


def build_pptx(paths: list[Path]) -> None:
    prs = Presentation()
    prs.slide_width = Inches(13.333333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]
    for note, path in zip(SLIDES, paths):
        slide = prs.slides.add_slide(blank)
        slide.shapes.add_picture(str(path), 0, 0, width=prs.slide_width, height=prs.slide_height)
        slide.notes_slide.notes_text_frame.text = note
    prs.core_properties.title = "Энерго-бот: как начать"
    prs.core_properties.subject = "Короткая памятка для собственников"
    prs.core_properties.author = "Энерго-бот"
    prs.save(PPTX_PATH)


def build_script() -> None:
    lines = [
        "# Энерго-бот: как начать — короткая презентация для собственников",
        "",
        "- **Слайдов:** 7",
        "- **Формат:** 16:9, 1920×1080",
        "- **Слайды:** `demo/start/slide-01.png` … `slide-07.png`",
        "",
        "## Кратко по слайдам",
        "",
    ]
    for i, note in enumerate(SLIDES, start=1):
        lines.extend([f"{i}. {note}", ""])
    SCRIPT_PATH.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    paths = [SLIDES_DIR / f"slide-{i:02d}.png" for i in range(1, len(SLIDES) + 1)]
    missing = [p for p in paths if not p.exists()]
    if missing:
        raise SystemExit(f"Сначала соберите слайды: {missing}")
    build_pdf(paths)
    build_pptx(paths)
    build_script()
    for path in (PDF_PATH, PPTX_PATH, SCRIPT_PATH):
        print("Saved", path.relative_to(ROOT), path.stat().st_size)


if __name__ == "__main__":
    main()
