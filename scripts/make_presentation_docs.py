"""Сборка PDF, PPTX и текста сценария из готовых слайдов."""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.util import Inches

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.presentation_data import SLIDES, TTS_PITCH, TTS_RATE, VOICE  # noqa: E402

DEMO = ROOT / "demo"
SLIDES_DIR = DEMO / "slides"
PDF_PATH = DEMO / "Энерго-бот_презентация.pdf"
PPTX_PATH = DEMO / "Энерго-бот_презентация.pptx"
SCRIPT_PATH = DEMO / "script.md"


def build_pdf(paths: list[Path]) -> None:
    images = [Image.open(path).convert("RGB") for path in paths]
    images[0].save(
        PDF_PATH,
        "PDF",
        resolution=150.0,
        save_all=True,
        append_images=images[1:],
    )


def build_pptx(paths: list[Path]) -> None:
    prs = Presentation()
    prs.slide_width = Inches(13.333333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]
    for slide_data, path in zip(SLIDES, paths):
        slide = prs.slides.add_slide(blank)
        slide.shapes.add_picture(str(path), 0, 0, width=prs.slide_width, height=prs.slide_height)
        notes = slide.notes_slide.notes_text_frame
        notes.text = slide_data["narration"]
    prs.core_properties.title = "Энерго-бот: оплата электроэнергии в MAX"
    prs.core_properties.subject = "Демо-презентация для собственников"
    prs.core_properties.author = "Энерго-бот"
    prs.save(PPTX_PATH)


def build_script() -> None:
    lines = [
        "# Энерго-бот — демо-презентация для собственников",
        "",
        f"- **Голос:** Светлана (`{VOICE}`)",
        f"- **Темп:** `{TTS_RATE}`, тон: `{TTS_PITCH}`",
        "- **Слайдов:** 10",
        "",
        "## Текст озвучки",
        "",
    ]
    for i, slide in enumerate(SLIDES, start=1):
        lines.append(f"### Слайд {i}. {slide['title']}")
        lines.append("")
        lines.append(f"_{slide['narration']}_")
        lines.append("")
    SCRIPT_PATH.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    paths = [SLIDES_DIR / f"slide-{i:02d}.png" for i in range(1, 11)]
    missing = [p for p in paths if not p.exists()]
    if missing:
        raise SystemExit(f"Сначала соберите слайды. Нет файлов: {missing}")
    build_pdf(paths)
    build_pptx(paths)
    build_script()
    print("Saved", PDF_PATH.name, PDF_PATH.stat().st_size)
    print("Saved", PPTX_PATH.name, PPTX_PATH.stat().st_size)
    print("Saved", SCRIPT_PATH.name, SCRIPT_PATH.stat().st_size)


if __name__ == "__main__":
    main()
