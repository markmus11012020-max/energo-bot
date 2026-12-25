"""Озвучка слайдов голосом Светлана (Edge TTS, ru-RU-SvetlanaNeural).

Запуск: python scripts/make_presentation_audio.py
Результат: demo/audio/slide-01.mp3 … slide-10.mp3
"""
from __future__ import annotations

import asyncio
import hashlib
import sys
from pathlib import Path

import edge_tts

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.presentation_data import SLIDES, TTS_PITCH, TTS_RATE, VOICE  # noqa: E402

AUDIO_DIR = ROOT / "demo" / "audio"


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def synthesize(slide: dict) -> Path:
    mp3 = AUDIO_DIR / f"slide-{slide['id']}.mp3"
    meta = AUDIO_DIR / f"slide-{slide['id']}.sha256"
    digest = text_hash(slide["narration"])
    if mp3.exists() and mp3.stat().st_size > 2000 and meta.exists() and meta.read_text().strip() == digest:
        print(f"skip slide-{slide['id']} (already synthesized)")
        return mp3

    tmp = AUDIO_DIR / f"slide-{slide['id']}.part.mp3"
    last_error: Exception | None = None
    for attempt in range(1, 8):
        try:
            communicate = edge_tts.Communicate(
                slide["narration"],
                voice=VOICE,
                rate=TTS_RATE,
                pitch=TTS_PITCH,
                connect_timeout=15,
                receive_timeout=90,
            )
            await communicate.save(str(tmp))
            if tmp.exists() and tmp.stat().st_size > 2000:
                tmp.replace(mp3)
                meta.write_text(digest + "\n")
                print(f"ok slide-{slide['id']} ({mp3.stat().st_size} bytes, attempt {attempt})")
                return mp3
            raise RuntimeError("пустой аудиофайл")
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            print(f"retry slide-{slide['id']} attempt {attempt}: {type(exc).__name__}: {str(exc)[:160]}")
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            await asyncio.sleep(min(12, 2 * attempt))
    raise RuntimeError(f"Не удалось озвучить слайд {slide['id']}: {last_error}")


async def main() -> None:
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    for index, slide in enumerate(SLIDES, start=1):
        await synthesize(slide)
        if index < len(SLIDES):
            await asyncio.sleep(1.2)


if __name__ == "__main__":
    asyncio.run(main())
