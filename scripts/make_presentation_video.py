"""Сборка озвученного MP4 (1920x1080) из слайдов и аудио Светланы.

Требует готовые demo/slides/slide-XX.png и demo/audio/slide-XX.mp3.
Запуск: python scripts/make_presentation_video.py
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import wave
from pathlib import Path

import imageio_ffmpeg

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.presentation_data import (  # noqa: E402
    POST_ROLL,
    PRE_ROLL,
    SLIDE_FADE,
    SLIDES,
)

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
DEMO = ROOT / "demo"
SLIDES_DIR = DEMO / "slides"
AUDIO_DIR = DEMO / "audio"
PADDED_DIR = AUDIO_DIR / "padded"
PARTS_DIR = DEMO / "video_parts"
FINAL_MP4 = DEMO / "Энерго-бот_демо_для_собственников.mp4"
VOICEOVER_MP3 = AUDIO_DIR / "voiceover-full.mp3"
FPS = 30


def run(cmd: list[str], *, quiet: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        raise RuntimeError(
            "Команда завершилась с ошибкой:\n" + " ".join(cmd) + "\n" + result.stderr.decode("utf-8", "replace")[-3000:]
        )
    return result


def wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())


def make_padded_wav(slide_id: str) -> float:
    src = AUDIO_DIR / f"slide-{slide_id}.mp3"
    if not src.exists():
        raise FileNotFoundError(f"Нет аудио {src}. Сначала запустите make_presentation_audio.py")
    PADDED_DIR.mkdir(parents=True, exist_ok=True)
    dst = PADDED_DIR / f"slide-{slide_id}.wav"
    delay_ms = int(round(PRE_ROLL * 1000))
    af = f"adelay={delay_ms}:all=1,apad=pad_dur={POST_ROLL}"
    run(
        [
            FFMPEG,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(src),
            "-af",
            af,
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(dst),
        ]
    )
    return wav_duration(dst)


def build_segment(slide_id: str, slide_png: Path, wav_path: Path, duration: float) -> Path:
    PARTS_DIR.mkdir(parents=True, exist_ok=True)
    out = PARTS_DIR / f"part-{slide_id}.mp4"
    fade_out = max(0.0, duration - SLIDE_FADE)
    vf = (
        f"fade=t=in:st=0:d={SLIDE_FADE:.2f}:color=0x061827,"
        f"fade=t=out:st={fade_out:.3f}:d={SLIDE_FADE:.2f}:color=0x061827,"
        "format=yuv420p"
    )
    run(
        [
            FFMPEG,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-loop",
            "1",
            "-framerate",
            str(FPS),
            "-i",
            str(slide_png),
            "-i",
            str(wav_path),
            "-filter_complex",
            f"[0:v]{vf}[v]",
            "-map",
            "[v]",
            "-map",
            "1:a",
            "-t",
            f"{duration:.4f}",
            "-r",
            str(FPS),
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "18",
            "-tune",
            "stillimage",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            str(out),
        ]
    )
    return out


def concat_video(parts: list[Path], final_path: Path) -> None:
    list_file = PARTS_DIR / "concat.txt"
    lines = []
    for part in parts:
        safe = str(part.resolve()).replace("\\", "/").replace("'", "'\\''")
        lines.append(f"file '{safe}'")
    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    run(
        [
            FFMPEG,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_file),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(final_path),
        ]
    )


def make_voiceover_mp3(wavs: list[Path]) -> None:
    list_file = PADDED_DIR / "concat.txt"
    lines = []
    for wav in wavs:
        safe = str(wav.resolve()).replace("\\", "/").replace("'", "'\\''")
        lines.append(f"file '{safe}'")
    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        run(
            [
                FFMPEG,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_file),
                "-c:a",
                "libmp3lame",
                "-b:a",
                "192k",
                "-ar",
                "48000",
                "-ac",
                "2",
                str(VOICEOVER_MP3),
            ]
        )
    except RuntimeError as exc:
        print("Не удалось собрать отдельный MP3 (не критично):", str(exc)[:200])


def probe_duration(path: Path) -> float | None:
    result = subprocess.run([FFMPEG, "-hide_banner", "-i", str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    text = result.stderr.decode("utf-8", "replace")
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def probe_volume(path: Path) -> tuple[float | None, float | None]:
    result = subprocess.run(
        [FFMPEG, "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    text = result.stderr.decode("utf-8", "replace")
    mean = re.search(r"mean_volume:\s*(-?[\d.]+)\s*dB", text)
    peak = re.search(r"max_volume:\s*(-?[\d.]+)\s*dB", text)
    return (float(mean.group(1)) if mean else None, float(peak.group(1)) if peak else None)


def main() -> None:
    wavs: list[Path] = []
    parts: list[Path] = []
    total = 0.0
    print("Слайд |  Аудио  |  Пауза  |  Всего")
    for slide in SLIDES:
        slide_id = slide["id"]
        slide_png = SLIDES_DIR / f"slide-{slide_id}.png"
        if not slide_png.exists():
            raise FileNotFoundError(f"Нет слайда {slide_png}")
        wav = PADDED_DIR / f"slide-{slide_id}.wav"
        duration = make_padded_wav(slide_id)
        wavs.append(wav)
        part = build_segment(slide_id, slide_png, wav, duration)
        parts.append(part)
        total += duration
        print(f"  {slide_id}  | {duration - PRE_ROLL - POST_ROLL:6.1f}с | {PRE_ROLL + POST_ROLL:5.1f}с | {duration:6.1f}с")
    concat_video(parts, FINAL_MP4)
    make_voiceover_mp3(wavs)
    video_duration = probe_duration(FINAL_MP4)
    mean, peak = probe_volume(FINAL_MP4)
    print(f"Итог: {len(parts)} слайдов, расчётная длительность {total:.1f} с; в файле {video_duration} с")
    print(f"MP4: {FINAL_MP4} ({FINAL_MP4.stat().st_size / 1024 / 1024:.1f} МБ)")
    if VOICEOVER_MP3.exists():
        print(f"Озвучка: {VOICEOVER_MP3} ({VOICEOVER_MP3.stat().st_size / 1024 / 1024:.1f} МБ)")
    print(f"Громкость: средняя {mean} dB, пик {peak} dB")
    # Проверка целостности декодирования
    run([FFMPEG, "-v", "error", "-i", str(FINAL_MP4), "-f", "null", "-"])
    print("Проверка декодирования MP4: OK")


if __name__ == "__main__":
    main()
