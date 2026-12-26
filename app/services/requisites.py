from __future__ import annotations

"""Реквизиты получателя и постоянный платёжный QR (СТ QR / ГОСТ Р 56042-2014)."""

import hashlib
import io
import re
from functools import lru_cache

import qrcode
from qrcode.constants import ERROR_CORRECT_M
from sqlalchemy.orm import Session

from .settings_service import DEFAULT_SETTINGS, get_setting, set_setting

REQUISITE_FIELDS: list[tuple[str, str, str]] = [
    ("recipient", "req_recipient", "Получатель (наименование)"),
    ("inn", "req_inn", "ИНН получателя"),
    ("kpp", "req_kpp", "КПП получателя"),
    ("account", "req_account", "Расчётный счёт получателя"),
    ("bank_name", "req_bank", "Банк получателя"),
    ("bic", "req_bic", "БИК"),
    ("corr_account", "req_corr_account", "Корреспондентский счёт"),
    ("contract", "req_contract", "Номер договора"),
    ("payer_name", "req_payer_name", "Плательщик (ФИО)"),
    ("payer_address", "req_payer_address", "Адрес плательщика"),
    ("meter_number", "req_meter_number", "Номер счётчика"),
]

REQUIRED_KEYS = {
    "recipient",
    "inn",
    "kpp",
    "account",
    "bank_name",
    "bic",
    "corr_account",
    "contract",
    "payer_name",
    "payer_address",
    "meter_number",
}


def get_requisites(db: Session) -> dict[str, str]:
    data: dict[str, str] = {}
    for key, setting_key, _label in REQUISITE_FIELDS:
        default = DEFAULT_SETTINGS.get(setting_key, "")
        data[key] = (get_setting(db, setting_key, default) or default).strip()
    return data


def _clean(value: str | None) -> str:
    return re.sub(r"\s+", " ", (value or "").replace("\r", " ").replace("\n", " ")).strip()


def validate_requisites(req: dict[str, str]) -> list[str]:
    errors: list[str] = []
    for key in REQUIRED_KEYS:
        if not req.get(key, "").strip():
            label = next(label for k, _s, label in REQUISITE_FIELDS if k == key)
            errors.append(f"Заполните поле «{label}».")
        if "|" in req.get(key, ""):
            errors.append("В реквизитах недопустим символ «|» (разделитель полей QR).")
            break

    digits_only = lambda value: re.sub(r"\D", "", value or "")  # noqa: E731
    if req.get("inn") and not re.fullmatch(r"\d{10}|\d{12}", digits_only(req["inn"])):
        errors.append("ИНН должен содержать 10 или 12 цифр.")
    if req.get("kpp") and not re.fullmatch(r"\d{4}\d{2}\d{3}", digits_only(req["kpp"])):
        errors.append("КПП должен содержать 9 цифр.")
    if req.get("account") and not re.fullmatch(r"\d{20}", digits_only(req["account"])):
        errors.append("Расчётный счёт должен содержать 20 цифр.")
    if req.get("bic") and not re.fullmatch(r"\d{9}", digits_only(req["bic"])):
        errors.append("БИК должен содержать 9 цифр.")
    if req.get("corr_account") and not re.fullmatch(r"\d{20}", digits_only(req["corr_account"])):
        errors.append("Корреспондентский счёт должен содержать 20 цифр.")
    if req.get("contract") and len(req["contract"]) > 80:
        errors.append("Номер договора слишком длинный.")
    if req.get("meter_number") and len(req["meter_number"]) > 40:
        errors.append("Номер счётчика слишком длинный.")
    if req.get("payer_address") and len(req["payer_address"]) > 230:
        errors.append("Адрес плательщика слишком длинный (максимум 230 символов).")
    return errors


def save_requisites(db: Session, form: dict[str, str]) -> tuple[bool, str]:
    req: dict[str, str] = {}
    for key, _setting_key, _label in REQUISITE_FIELDS:
        value = _clean(form.get(key, ""))
        if key in ("inn", "kpp", "account", "bic", "corr_account"):
            value = value.replace(" ", "")
        req[key] = value
    errors = validate_requisites(req)
    if errors:
        return False, " ".join(errors[:4])
    for key, setting_key, _label in REQUISITE_FIELDS:
        set_setting(db, setting_key, req[key])
    return True, "Реквизиты сохранены. Постоянный QR пересобран из новых данных."


def split_fio(full_name: str) -> tuple[str, str, str]:
    parts = (full_name or "").split()
    if not parts:
        return "", "", ""
    if len(parts) == 1:
        return parts[0], "", ""
    if len(parts) == 2:
        return parts[0], parts[1], ""
    return parts[0], parts[1], " ".join(parts[2:])


def purpose_text(req: dict[str, str]) -> str:
    return (
        f"Оплата электроэнергии по договору {req['contract']}. "
        f"Номер счётчика {req['meter_number']}"
    )


def qr_payload(req: dict[str, str]) -> str:
    """Постоянный QR по реквизитам, без суммы и периода."""
    last, first, middle = split_fio(req.get("payer_name", ""))
    fields: list[tuple[str, str]] = [
        ("Name", req.get("recipient", "")),
        ("PersonalAcc", re.sub(r"\D", "", req.get("account", ""))),
        ("BankName", req.get("bank_name", "")),
        ("BIC", re.sub(r"\D", "", req.get("bic", ""))),
        ("CorrespAcc", re.sub(r"\D", "", req.get("corr_account", ""))),
        ("PayeeINN", re.sub(r"\D", "", req.get("inn", ""))),
        ("KPP", re.sub(r"\D", "", req.get("kpp", ""))),
        ("Purpose", purpose_text(req)),
    ]
    if last:
        fields.append(("LastName", last))
    if first:
        fields.append(("FirstName", first))
    if middle:
        fields.append(("MiddleName", middle))
    if req.get("payer_address"):
        fields.append(("PayerAddress", req["payer_address"]))
    payload = "ST00012|" + "|".join(f"{name}={value}" for name, value in fields if value)
    if "|" in "".join(req.values()):
        raise ValueError("Недопустимый символ в реквизитах")
    return payload


@lru_cache(maxsize=8)
def qr_png_bytes_for_payload(payload: str) -> bytes:
    qr = qrcode.QRCode(
        version=None,
        error_correction=ERROR_CORRECT_M,
        box_size=10,
        border=4,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return buffer.getvalue()


def qr_png_bytes(req: dict[str, str]) -> bytes:
    return qr_png_bytes_for_payload(qr_payload(req))


def qr_version(req: dict[str, str]) -> str:
    return hashlib.sha1(qr_payload(req).encode("utf-8")).hexdigest()[:10]


def qr_public_url(base_url: str, req: dict[str, str]) -> str:
    return f"{base_url.rstrip('/')}/qr.png?v={qr_version(req)}"


def qr_page_url(base_url: str, req: dict[str, str]) -> str:
    return f"{base_url.rstrip('/')}/qr?v={qr_version(req)}"


def requisites_text(req: dict[str, str]) -> str:
    last, first, middle = split_fio(req.get("payer_name", ""))
    fio = " ".join(part for part in (last, first, middle) if part)
    return (
        "Реквизиты для оплаты электроэнергии\n\n"
        f"Получатель: {req['recipient']}\n"
        f"ИНН {req['inn']} · КПП {req['kpp']}\n"
        f"Р/с {req['account']}\n"
        f"Банк: {req['bank_name']}\n"
        f"БИК {req['bic']} · к/с {req['corr_account']}\n"
        f"Договор: {req['contract']}\n"
        f"Назначение платежа: {purpose_text(req)}\n\n"
        f"Плательщик: {fio}\n"
        f"Адрес: {req['payer_address']}\n"
        f"Номер счётчика: {req['meter_number']}\n\n"
        "Постоянный QR-код (без суммы) — на прикреплённом изображении и на странице QR. "
        "Сумма к оплате за текущий период указана в разделе «Данные о платежах»."
    )


def statement_note(req: dict[str, str]) -> str:
    return (
        f"Получатель: {req['recipient']}, ИНН {req['inn']}, КПП {req['kpp']}, "
        f"р/с {req['account']} в {req['bank_name']}, БИК {req['bic']}, "
        f"к/с {req['corr_account']}"
    )
