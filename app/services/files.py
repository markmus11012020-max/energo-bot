from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from ..config import Settings
from ..models import Owner, Payment, StoredFile, Submission

MAX_FILE_BYTES = 20 * 1024 * 1024
ALLOWED_MIME_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/pjpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/heic": ".heic",
    "image/heif": ".heif",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
    "application/pdf": ".pdf",
}


class FileValidationError(Exception):
    pass


@dataclass
class AttachmentRef:
    url: str
    filename: str
    declared_mime: str = ""
    declared_size: int | None = None
    kind_hint: str = "file"  # image | file


def sniff_mime(data: bytes, declared: str = "", filename: str = "") -> str:
    declared = (declared or "").lower().split(";")[0].strip()
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[0:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"BM"):
        return "image/bmp"
    if data.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"):
            return "image/heic"
    if declared in ALLOWED_MIME_EXT:
        return "image/jpeg" if declared == "image/jpg" else declared
    ext = Path(filename or "").suffix.lower()
    for mime, known_ext in ALLOWED_MIME_EXT.items():
        if ext == known_ext:
            return "image/jpeg" if mime == "image/jpg" else mime
    raise FileValidationError("Поддерживаются только фото (JPG, PNG, WEBP, GIF, HEIC) и PDF")


def extract_attachment_refs(attachments: list[dict[str, Any]] | None) -> list[AttachmentRef]:
    refs: list[AttachmentRef] = []
    for att in attachments or []:
        if not isinstance(att, dict):
            continue
        att_type = att.get("type")
        payload = att.get("payload") or {}
        if att_type == "image":
            url = payload.get("url")
            if not url:
                continue
            photo_id = payload.get("photo_id", uuid.uuid4().hex[:8])
            refs.append(
                AttachmentRef(
                    url=str(url),
                    filename=f"photo_{photo_id}.jpg",
                    declared_mime="image/jpeg",
                    kind_hint="image",
                )
            )
        elif att_type == "file":
            url = payload.get("url")
            if not url:
                continue
            size_raw = att.get("size")
            try:
                declared_size = int(size_raw) if size_raw is not None else None
            except (TypeError, ValueError):
                declared_size = None
            refs.append(
                AttachmentRef(
                    url=str(url),
                    filename=str(att.get("filename") or "file"),
                    declared_mime=str(payload.get("mime") or att.get("mime") or ""),
                    declared_size=declared_size,
                    kind_hint="file",
                )
            )
    return refs


def safe_original_name(name: str) -> str:
    base = Path(name or "file").name
    base = re.sub(r"[\x00-\x1f\x7f]+", "", base).strip()
    return (base or "file")[:200]


def store_bytes(settings: Settings, owner_id: int, data: bytes) -> tuple[str, str, int, str]:
    """Сохраняет принятый файл, возвращает (stored_name, mime, size, sha256)."""
    if not data:
        raise FileValidationError("Пустой файл")
    if len(data) > MAX_FILE_BYTES:
        raise FileValidationError("Файл больше 20 МБ")
    mime = sniff_mime(data)
    ext = ALLOWED_MIME_EXT.get(mime, ".bin")
    rel_dir = Path(str(owner_id))
    abs_dir = settings.files_dir / rel_dir
    abs_dir.mkdir(parents=True, exist_ok=True)
    stored_name_rel = str(rel_dir / f"{uuid.uuid4().hex}{ext}").replace("\\", "/")
    target = settings.files_dir / stored_name_rel
    tmp = target.with_suffix(target.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(target)
    digest = hashlib.sha256(data).hexdigest()
    return stored_name_rel, mime, len(data), digest


def save_submission_file(
    db: Session,
    settings: Settings,
    *,
    owner: Owner,
    payment: Payment,
    submission: Submission,
    kind: str,
    data: bytes,
    original_name: str,
) -> StoredFile:
    stored_name, mime, size, digest = store_bytes(settings, owner.id, data)
    file = StoredFile(
        owner_id=owner.id,
        payment_id=payment.id,
        submission_id=submission.id,
        kind=kind,
        original_name=safe_original_name(original_name),
        stored_name=stored_name,
        mime=mime,
        size=size,
        sha256=digest,
    )
    db.add(file)
    db.flush()
    return file


def resolve_file_path(settings: Settings, file: StoredFile) -> Path:
    base = settings.files_dir.resolve()
    candidate = (base / file.stored_name).resolve()
    try:
        candidate.relative_to(base)
    except ValueError:
        raise FileNotFoundError("Некорректный путь к файлу") from None
    return candidate


def is_image_mime(mime: str) -> bool:
    return (mime or "").lower().startswith("image/")


def is_pdf_mime(mime: str) -> bool:
    return (mime or "").lower() == "application/pdf"


def file_kind_label(kind: str) -> str:
    return "Чек" if kind == "receipt" else "Показания счётчика"
