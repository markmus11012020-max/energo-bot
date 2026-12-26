from __future__ import annotations

"""Импорт истории 2024–2026 из Excel «Электроэнергия Тухачевского 80.xlsx».

Правила:
- 15 действующих плательщиков — из последнего блока листа 2026 (декабрь 2026);
- история всех месяцев сохраняется в history_months / history_entries;
- ошибки `?` и `#VALUE!` не ломают импорт, а попадают в очередь администратора (import_issues);
- базовые показания и обычный расход для проверки скачков берутся из последних валидных значений;
- долги и переплаты (оплачено − начислено) переносятся на 01.01.2027 в opening_balance;
- служебная карточка «Администратор» объединяется с карточкой 9 (Гульназ — создатель бота);
"""

import io
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import openpyxl
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..constants import (
    utcnow,
)
from ..models import (
    AuditLog,
    DialogState,
    HistoryEntry,
    HistoryMonth,
    ImportIssue,
    Meter,
    Owner,
    Payment,
    Period,
    StoredFile,
    Submission,
)
from . import billing, calc
from .invites import new_invite_token
from .periods import add_missing_payments_for_period, ensure_periods, month_key, MONTHS_NOM
from .settings_service import set_setting

logger = logging.getLogger(__name__)

FINAL_SLOT = 14  # карточка Юренкова (плательщик по QR)
ADMIN_SLOT = 9  # Гульназ — создатель бота и администратор
FINAL_OWNER_OVERRIDE = "Юренков Денис Викторович"
SHEET_ORDER = ["2024", "2025", "2026"]

MONTHS_RU = {
    "январь": 1,
    "февраль": 2,
    "март": 3,
    "апрель": 4,
    "май": 5,
    "июнь": 6,
    "июль": 7,
    "август": 8,
    "сентябрь": 9,
    "октябрь": 10,
    "ноябрь": 11,
    "декабрь": 12,
}

# Стабильное сопоставление телефонов/помещений из истории с 15 действующими плательщиками.
PHONE_TO_SLOT = {
    "89272090320": 1,
    "89093432225": 1,
    "89272055151": 2,
    "89063414441": 3,
    "89879445418": 4,
    "89867807950": 5,
    "89874392728": 6,
    "89023353326": 7,
    "89277630907": 7,
    "89033014161": 8,
    "89626090001": 9,
    "89061254234": 9,
    "89277004512": 10,
    "89021538262": 11,
    "89023724172": 12,
    "89276970720": 13,
    "89171033757": 14,
    "89879897393": 15,
}

PREMISE_TO_SLOT = {
    "samaravideo": 1,
    "в zone красоты": 2,
    "6.5": 3,
    "шоу рум": 4,
    "12": 6,
    "36.3": 7,
    "41.7": 9,
    "26.5": 14,
    "33": 14,
    "38": 14,
    "29.6": 14,
    "окна": 15,
}

FIELD_LABELS = {
    "prev": "Показание «было»",
    "now": "Показание «стало»",
    "consumption": "Потребление",
    "tariff": "Тариф",
    "mop": "МОП",
    "total": "Итого",
    "paid": "Фактически оплачено",
}
ERROR_FIELDS = ("prev", "now", "consumption", "tariff", "mop", "total", "paid")


def _is_error(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text:
        return False
    if text == "?" or "?" in text:
        return True
    if text.startswith("#") and text.upper() in {
        "#VALUE!",
        "#DIV/0!",
        "#N/A",
        "#REF!",
        "#NAME?",
        "#NUM!",
        "#NULL!",
    }:
        return True
    return False


def _number(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            return Decimal(str(value))
        except InvalidOperation:
            return None
    if isinstance(value, str):
        text = value.strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
        if not text or _is_error(text):
            return None
        try:
            return Decimal(text)
        except InvalidOperation:
            return None
    return None


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, Decimal):
        return str(value)
    return str(value)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d")
    return str(value).strip()


def _phones(value: Any) -> list[str]:
    raw = _text(value)
    return re.findall(r"\d{10,11}", raw)


def _norm_premise(value: Any) -> str:
    return re.sub(r"\s+", " ", _text(value)).strip().lower()


@dataclass
class RawEntry:
    row: int
    premise: Any
    prev: Any
    now: Any
    consumption: Any
    tariff: Any
    mop: Any
    total: Any
    paid: Any
    phone: Any
    paid_date: Any
    note: Any
    extra: Any

    def as_dict(self) -> dict[str, Any]:
        return {
            "row": self.row,
            "premise": _text(self.premise),
            "prev": _text(self.prev),
            "now": _text(self.now),
            "consumption": _text(self.consumption),
            "tariff": _text(self.tariff),
            "mop": _text(self.mop),
            "total": _text(self.total),
            "paid": _text(self.paid),
            "paid_date": _text(self.paid_date),
            "note": _text(self.note),
            "extra": _text(self.extra),
        }

    def raw(self, field_name: str) -> Any:
        return getattr(self, field_name)


@dataclass
class RawGroup:
    row: int
    number: int
    name: str
    phone: Any
    entries: list[RawEntry] = field(default_factory=list)


@dataclass
class RawBlock:
    sheet: str
    header_row: int
    year: int
    month: int
    code: str
    groups: list[RawGroup] = field(default_factory=list)
    total_paid: Decimal | None = None
    total_billed: Decimal | None = None
    debt_note: str = ""
    tariff: Decimal | None = None


@dataclass
class RawWorkbook:
    blocks: list[RawBlock]
    sheets: list[str]


def _detect_month(ws: Worksheet, header_row: int, sheet_year: int) -> tuple[int, int] | None:
    for r in range(header_row - 1, max(0, header_row - 12), -1):
        for c in range(1, 5):
            value = ws.cell(r, c).value
            if isinstance(value, datetime):
                return value.year, value.month
            if isinstance(value, date):
                return value.year, value.month
            if isinstance(value, str):
                word = value.strip().lower().rstrip(".")
                if word in MONTHS_RU:
                    return sheet_year, MONTHS_RU[word]
    return None


def _parse_block(ws: Worksheet, sheet: str, header_row: int, end_row: int, year: int, month: int) -> RawBlock:
    block = RawBlock(sheet=sheet, header_row=header_row, year=year, month=month, code=month_key(year, month))
    current: RawGroup | None = None
    stop_groups = False
    for r in range(header_row + 1, end_row):
        vals = [ws.cell(r, c).value for c in range(1, 15)]
        a = vals[0]
        b = vals[1]
        a_text = _text(a)
        if a_text.startswith(("Итого", "итого")):
            stop_groups = True
            if block.total_paid is None:
                block.total_paid = _number(vals[9])
            continue
        if a_text.startswith("Выставлен"):
            stop_groups = True
            num = _number(vals[4])
            if block.total_billed is None:
                block.total_billed = num
            continue
        if a_text.startswith("Фактически"):
            stop_groups = True
            continue
        if a_text.startswith("Долг"):
            stop_groups = True
            block.debt_note = f"{a_text} — {_text(vals[4])}"
            continue
        if stop_groups:
            # После итогов в блоке могут идти только служебные строки/даты.
            continue

        # Новая группа собственника: номер в A и имя в B.
        if isinstance(a, (int, float)) and not isinstance(a, bool) and _text(b):
            current = RawGroup(
                row=r,
                number=int(a),
                name=_text(b),
                phone=vals[10],
            )
            block.groups.append(current)

        if current is None:
            continue
        # Строка с данными счётчика (первая строка группы входит всегда).
        if r == current.row or any(v not in (None, "") for v in vals[2:10]):
            entry = RawEntry(
                row=r,
                premise=vals[2],
                prev=vals[3],
                now=vals[4],
                consumption=vals[5],
                tariff=vals[6],
                mop=vals[7],
                total=vals[8],
                paid=vals[9],
                phone=vals[10],
                paid_date=vals[11],
                note=vals[12] if len(vals) > 12 else None,
                extra=vals[13] if len(vals) > 13 else None,
            )
            current.entries.append(entry)

    # Тариф блока — самый частый числовой тариф среди строк.
    tariffs = [t for g in block.groups for e in g.entries if (t := _number(e.tariff)) is not None]
    if tariffs:
        block.tariff = tariffs[0]
    return block


def parse_workbook(source: bytes | str | io.BytesIO) -> RawWorkbook:
    if isinstance(source, (bytes, bytearray)):
        source = io.BytesIO(source)
    wb = openpyxl.load_workbook(source, data_only=True, read_only=False)
    available = wb.sheetnames
    blocks: list[RawBlock] = []
    for sheet in SHEET_ORDER:
        if sheet not in available:
            if sheet == "2026":
                raise ValueError("В файле нет листа «2026» — не удалось определить действующих плательщиков.")
            continue
        ws = wb[sheet]
        try:
            sheet_year = int(sheet)
        except ValueError:
            sheet_year = 2026
        header_rows: list[int] = []
        for r in range(1, ws.max_row + 1):
            v = ws.cell(r, 1).value
            if isinstance(v, str) and v.strip() == "п/п":
                header_rows.append(r)
        for idx, hr in enumerate(header_rows):
            end = header_rows[idx + 1] if idx + 1 < len(header_rows) else ws.max_row + 1
            detected = _detect_month(ws, hr, sheet_year)
            if detected is None:
                # Пропускаем блок без месяца, чтобы не плодить догадки.
                continue
            year, month = detected
            blocks.append(_parse_block(ws, sheet, hr, end, year, month))
    blocks.sort(key=lambda b: (b.year, b.month))
    return RawWorkbook(blocks=blocks, sheets=list(available))


def group_gross_charge(group: RawGroup) -> Decimal | None:
    """Начисление за месяц по показаниям, без переносов долга/переплаты внутри ячейки «Итого».

    В Excel в колонке «Итого» встречаются ручные корректировки:
    `=F*G+H-615` (зачёт январской переплаты) и `=F*G+H+1580` (добавлен долг января),
    а также опечатки. Для честного баланса «оплачено − начислено» считаем начисление
    заново по потреблению, тарифу и МОП; переносы прошлых периодов не должны учитываться дважды.
    """
    total = Decimal("0")
    for entry in group.entries:
        if any(_is_error(entry.raw(k)) for k in ERROR_FIELDS):
            return None
        cons = _number(entry.consumption)
        tariff = _number(entry.tariff)
        mop_value = _number(entry.mop)
        total_cell = _number(entry.total)
        if cons is not None and tariff is not None:
            total += calc.q2(cons * tariff + (mop_value or Decimal("0")))
            continue
        if cons is not None and tariff is None:
            if total_cell is not None:
                total += calc.q2(total_cell)
                continue
            return None
        # Нулевое/отсутствующее потребление: начисление только МОП (или итог из Excel).
        if mop_value is not None and (total_cell is None or abs(total_cell - mop_value) < Decimal("0.01")):
            total += calc.q2(mop_value)
        elif total_cell is not None:
            total += calc.q2(total_cell)
        elif cons == 0 and mop_value is None and tariff is not None:
            continue
        elif all(_text(entry.raw(k)) == "" for k in ("prev", "now", "consumption", "total", "paid")):
            continue
        else:
            return None
    return calc.q2(total)


def _final_block(workbook: RawWorkbook) -> RawBlock:
    blocks_2026 = [b for b in workbook.blocks if b.sheet == "2026"]
    if not blocks_2026:
        raise ValueError("Не найдены месячные блоки на листе «2026».")
    blocks_2026.sort(key=lambda b: (b.year, b.month, b.header_row))
    return blocks_2026[-1]


def _slot_from_phones(phone_raw: Any) -> int | None:
    for phone in _phones(phone_raw):
        if phone in PHONE_TO_SLOT:
            return PHONE_TO_SLOT[phone]
    return None


def _slot_from_premises(group: RawGroup) -> int | None:
    for entry in group.entries:
        key = _norm_premise(entry.premise)
        if key and key in PREMISE_TO_SLOT:
            return PREMISE_TO_SLOT[key]
    return None


def _match_slot(group: RawGroup) -> int | None:
    slot = _slot_from_phones(group.phone)
    if slot is not None:
        return slot
    # Телефон могли указать в строке-подстроке (редко), проверяем все.
    for entry in group.entries:
        slot = _slot_from_phones(entry.phone)
        if slot is not None:
            return slot
    return _slot_from_premises(group)


def _clean_owner_name(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip())


def _final_label(raw_premise: Any, *, multi: bool) -> str:
    text = _text(raw_premise)
    if text:
        return text
    return "б/н" if multi else "основной"


def _final_meter_labels(group: RawGroup) -> list[str]:
    distinct_premises = {_norm_premise(e.premise) for e in group.entries}
    multi = len(group.entries) > 1 or len(distinct_premises) > 1
    labels: list[str] = []
    for entry in group.entries:
        label = _final_label(entry.premise, multi=multi)
        if label not in labels:
            labels.append(label)
    if not labels:
        labels = ["основной"]
    return labels


def _meter_label_for_entry(slot: int, entry: RawEntry, owner_labels: list[str]) -> str:
    if len(owner_labels) == 1:
        return owner_labels[0]
    premise = _text(entry.premise)
    if premise and premise in owner_labels:
        return premise
    key = _norm_premise(entry.premise)
    for label in owner_labels:
        if _norm_premise(label) == key:
            return label
    if not premise:
        for label in owner_labels:
            if label == "б/н":
                return label
    return owner_labels[0] if owner_labels else "основной"


def _owner_has_history(db: Session, owner_id: int) -> bool:
    if db.scalar(select(StoredFile.id).where(StoredFile.owner_id == owner_id).limit(1)) is not None:
        return True
    if (
        db.scalar(
            select(Submission.id)
            .join(Submission.payment)
            .where(Payment.owner_id == owner_id)
            .limit(1)
        )
        is not None
    ):
        return True
    return False


def _delete_owner_card(db: Session, owner: Owner, *, only_if_no_history: bool = True) -> bool:
    if only_if_no_history and _owner_has_history(db, owner.id):
        return False
    payments = list(db.scalars(select(Payment).where(Payment.owner_id == owner.id)).all())
    for payment in payments:
        # У служебной/заглушечной карточки не должно быть файлов; подчищаем пустые строки оплат.
        for sub in list(db.scalars(select(Submission).where(Submission.payment_id == payment.id)).all()):
            for f in list(db.scalars(select(StoredFile).where(StoredFile.submission_id == sub.id)).all()):
                db.delete(f)
            db.delete(sub)
        db.flush()
        db.delete(payment)
    state = db.get(DialogState, owner.id)
    if state is not None:
        db.delete(state)
    db.flush()
    db.delete(owner)
    db.flush()
    return True


def _extract_owner_defaults(group: RawGroup, slot: int) -> dict[str, Any]:
    labels = _final_meter_labels(group)
    phones = _phones(group.phone) or _phones(group.entries[0].phone if group.entries else "")
    phone = phones[0] if phones else ""
    name = _clean_owner_name(group.name)
    if slot == FINAL_SLOT:
        name = FINAL_OWNER_OVERRIDE
    return {
        "full_name": name,
        "phone": phone,
        "unit": ", ".join(labels) if len(labels) > 1 else ("" if labels == ["основной"] else labels[0]),
        "labels": labels,
    }


def _parse_all_entries(workbook: RawWorkbook) -> list[tuple[RawBlock, RawGroup, int | None]]:
    rows: list[tuple[RawBlock, RawGroup, int | None]] = []
    for block in workbook.blocks:
        for group in block.groups:
            rows.append((block, group, _match_slot(group)))
    return rows


def import_workbook(
    db: Session,
    source: bytes | str,
    *,
    actor: str = "admin",
) -> dict[str, Any]:
    """Полный идемпотентный импорт книги Excel. Пересчитывает платежи и коммитит сессию."""
    try:
        workbook = parse_workbook(source)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Не удалось прочитать Excel: {exc}") from exc

    final_block = _final_block(workbook)
    if not final_block.groups:
        raise ValueError("В последнем блоке листа «2026» не найдены плательщики.")

    # 1. Очищаем прошлую историю и замечания импорта (идемпотентность).
    db.execute(delete(HistoryEntry))
    db.execute(delete(HistoryMonth))
    db.execute(delete(ImportIssue).where(ImportIssue.source == "excel"))

    # 2. Карточки 15 плательщиков и их счётчики по последнему блоку.
    final_groups: list[tuple[RawGroup, int]] = []
    used_slots: set[int] = set()
    for index, group in enumerate(final_block.groups, start=1):
        slot = int(group.number) if isinstance(group.number, int) and group.number > 0 else index
        if slot in used_slots:
            slot = index
        used_slots.add(slot)
        final_groups.append((group, slot))

    owners_by_slot: dict[int, Owner] = {}
    owner_labels: dict[int, list[str]] = {}
    owner_group_row: dict[int, int] = {}
    # Прежние администраторы (служебная карточка «Администратор» или ошибочно назначенный
    # Юренков): снимок делаем до обновления флажков is_admin, чтобы перенести привязку MAX.
    previous_admins = list(db.scalars(select(Owner).where(Owner.is_admin.is_(True))).all())
    for group, slot in final_groups:
        defaults = _extract_owner_defaults(group, slot)
        owner = db.scalar(select(Owner).where(Owner.source_key == f"final:{slot}"))
        if owner is None:
            owner = Owner(
                full_name=defaults["full_name"],
                unit=defaults["unit"],
                phone=defaults["phone"],
                is_payer=True,
                is_admin=(slot == ADMIN_SLOT),
                invite_token=new_invite_token(),
                source_key=f"final:{slot}",
                notes="Импортировано из Excel (декабрь 2026)",
            )
            db.add(owner)
            db.flush()
        else:
            owner.full_name = defaults["full_name"]
            owner.unit = defaults["unit"]
            owner.phone = defaults["phone"]
            owner.is_payer = True
            owner.is_admin = (slot == ADMIN_SLOT)
        owner_labels[slot] = defaults["labels"]
        owners_by_slot[slot] = owner
        owner_group_row[slot] = group.row

        for order, label in enumerate(defaults["labels"]):
            meter = db.scalar(select(Meter).where(Meter.owner_id == owner.id, Meter.name == label))
            if meter is None:
                db.add(Meter(owner_id=owner.id, name=label, sort_order=order, is_active=True))
            else:
                meter.sort_order = order
                meter.is_active = True
        db.flush()

    # 3. Администратор — Гульназ (слот 9, создатель бота). Переносим MAX-привязку
    # с прежней служебной карточки или с ошибочно назначенного Юренкова (слот 14).
    target_admin = owners_by_slot.get(ADMIN_SLOT)
    if target_admin is not None:
        for legacy in previous_admins:
            if legacy.id == target_admin.id:
                continue
            if legacy.max_user_id is not None and target_admin.max_user_id is None:
                legacy_max = legacy.max_user_id
                legacy.max_user_id = None
                db.flush()
                target_admin.max_user_id = legacy_max
                target_admin.linked_at = legacy.linked_at
                target_admin.last_seen_at = legacy.last_seen_at
                target_admin.dm_unavailable = legacy.dm_unavailable
                target_admin.dm_error = legacy.dm_error
            if not legacy.is_payer and _delete_owner_card(db, legacy, only_if_no_history=True):
                continue
            legacy.is_admin = False
        target_admin.is_admin = True
        db.flush()

    # 4. Убираем старые заглушки «Собственник N» без истории.
    placeholders = list(db.scalars(select(Owner).where(Owner.is_payer.is_(True))).all())
    current_ids = {o.id for o in owners_by_slot.values()}
    for owner in placeholders:
        if owner.id in current_ids:
            continue
        if re.fullmatch(r"Собственник\s+\d+", owner.full_name or "") and "Заполните ФИО" in (owner.notes or ""):
            _delete_owner_card(db, owner, only_if_no_history=True)

    # 5. История: месяцы и записи.
    matched_entries: list[tuple[str, int, RawEntry, list[str]]] = []
    error_groups: list[dict[str, Any]] = []
    provisional_reasons: dict[int, list[str]] = {}
    all_parsed = _parse_all_entries(workbook)
    for block, group, slot in all_parsed:
        # На всякий случай не сопоставляем будущие/битые блоки без даты.
        if not block.code:
            continue
        month = db.scalar(select(HistoryMonth).where(HistoryMonth.code == block.code))
        if month is None:
            month = HistoryMonth(
                code=block.code,
                year=block.year,
                month=block.month,
                title=f"{MONTHS_NOM[block.month - 1]} {block.year}",
                sheet_name=block.sheet,
                block_row=block.header_row,
                tariff=block.tariff,
                total_billed=calc.q2(block.total_billed) if block.total_billed is not None else None,
                total_paid=calc.q2(block.total_paid) if block.total_paid is not None else None,
                note=block.debt_note,
            )
            db.add(month)
            db.flush()

        detail_dicts = [e.as_dict() for e in group.entries]
        bad_cells: list[tuple[str, Any, int]] = []
        for entry in group.entries:
            for field_name in ERROR_FIELDS:
                raw_value = entry.raw(field_name)
                if _is_error(raw_value):
                    bad_cells.append((field_name, raw_value, entry.row))
        # Также ошибка, если показание/итог пустые там, где должна быть формула? Нет: пустые допустимы.
        has_error = bool(bad_cells)

        totals = [_number(e.total) for e in group.entries]
        numeric_totals = [t for t in totals if t is not None]
        excel_total = calc.q2(sum(numeric_totals, Decimal("0"))) if numeric_totals else None
        gross_charge = group_gross_charge(group) if not has_error else None
        charged: Decimal | None = None
        if not has_error:
            # Начисление по показаниям, чтобы не задваивать переносы переплаты/долга из Excel.
            charged = gross_charge if gross_charge is not None else (excel_total if excel_total is not None else Decimal("0.00"))
        paid_values = [p for e in group.entries if (p := _number(e.paid)) is not None]
        paid = calc.q2(sum(paid_values, Decimal("0"))) if paid_values else None

        notes: list[str] = []
        for entry in group.entries:
            for n in (entry.note, entry.extra):
                txt = _text(n)
                if txt and txt not in notes:
                    notes.append(txt)

        owner = owners_by_slot.get(slot) if slot is not None else None
        mismatch_note = ""
        if (
            not has_error
            and gross_charge is not None
            and excel_total is not None
            and abs(gross_charge - excel_total) >= Decimal("0.01")
        ):
            mismatch_note = (
                f"В Excel «Итого» {calc.format_money_ru(excel_total)} — расхождение с начислением "
                f"по показаниям {calc.format_money_ru(gross_charge)}; для баланса взято начисление по показаниям"
            )
            notes.append(mismatch_note)
        if owner is not None:
            month_name = month_title(block.year, block.month)
            if has_error:
                provisional_reasons.setdefault(owner.id, []).append(f"{month_name}: ошибки в данных Excel")
            elif mismatch_note and not any("учтено" in n.lower() for n in notes):
                provisional_reasons.setdefault(owner.id, []).append(
                    f"{month_name}: расхождение «Итого» и начисления по показаниям"
                )
            if any("излишне перечислен" in n.lower() for n in notes):
                provisional_reasons.setdefault(owner.id, []).append(
                    f"{month_name}: примечание об излишне перечисленных суммах"
                )
        entry = HistoryEntry(
            month_id=month.id,
            owner_id=owner.id if owner is not None else None,
            slot=slot,
            source_row=group.row,
            owner_label=group.name,
            phone=_text(group.phone),
            total_rows=len(group.entries),
            charged=charged,
            paid=paid,
            has_error=has_error,
            matched=owner is not None,
            note="; ".join(notes),
            details_json=json.dumps(detail_dicts, ensure_ascii=False, default=_json_default),
        )
        db.add(entry)
        month.entries_count = (month.entries_count or 0) + 1
        if has_error:
            month.issues_count = (month.issues_count or 0) + 1
        db.flush()

        if owner is not None and slot is not None:
            labels = owner_labels.get(slot, ["основной"])
            for raw in group.entries:
                matched_entries.append((block.code, slot, raw, labels))

        if has_error:
            error_groups.append(
                {
                    "block": block,
                    "group": group,
                    "slot": slot,
                    "owner": owner,
                    "bad_cells": bad_cells,
                }
            )

    # 6. Базовые показания, обычный расход и замечания по ошибкам.
    base_now: dict[tuple[int, str], tuple[Decimal, str]] = {}
    consumptions: dict[tuple[int, str], list[tuple[str, Decimal]]] = {}
    for code, slot, raw, labels in sorted(matched_entries, key=lambda x: (x[0], x[2].row)):
        owner = owners_by_slot.get(slot)
        if owner is None:
            continue
        label = _meter_label_for_entry(slot, raw, labels)
        now_value = _number(raw.now)
        if now_value is not None:
            base_now[(slot, label)] = (calc.q2(now_value), code)
        consumption_value = _number(raw.consumption)
        if consumption_value is not None and consumption_value >= 0:
            consumptions.setdefault((slot, label), []).append((code, calc.q2(consumption_value)))

    for slot, owner in owners_by_slot.items():
        labels = owner_labels.get(slot, ["основной"])
        for order, label in enumerate(labels):
            meter = db.scalar(select(Meter).where(Meter.owner_id == owner.id, Meter.name == label))
            if meter is None:
                meter = Meter(owner_id=owner.id, name=label, sort_order=order, is_active=True)
                db.add(meter)
                db.flush()
            if meter.base_note.startswith("Базовое показание изменено администратором"):
                # Ручную правку базового показания/расхода повторный импорт не перезаписывает.
                db.flush()
                continue
            if (slot, label) in base_now:
                value, code = base_now[(slot, label)]
                meter.base_reading = value
                meter.base_note = f"Последнее валидное показание из Excel ({code})"
            else:
                meter.base_reading = None
                meter.base_note = "Не удалось определить из Excel — укажите вручную"
            vals = [v for _code, v in consumptions.get((slot, label), [])][-3:]
            meter.base_consumption = calc.q2(sum(vals, Decimal("0")) / len(vals)) if vals else None
        db.flush()

    # Ошибки ячеек — в очередь администратора.
    for problem in error_groups:
        block: RawBlock = problem["block"]
        group: RawGroup = problem["group"]
        owner: Owner | None = problem["owner"]
        bad_cells = problem["bad_cells"]
        parts = [
            f"{FIELD_LABELS.get(name, name)}={_text(raw)!r} (строка {row})"
            for name, raw, row in bad_cells
        ]
        msg = (
            f"Ошибка в данных за {month_title(block.year, block.month)}: "
            + "; ".join(parts)
            + ". Месяц не учтён в балансе на 01.01.2027 — проверьте и при необходимости поправьте баланс/показания."
        )
        db.add(
            ImportIssue(
                source="excel",
                issue_type="cell_error",
                period_code=block.code,
                owner_id=owner.id if owner is not None else None,
                owner_label=group.name,
                premise=", ".join(_text(e.premise) for e in group.entries if _text(e.premise)),
                source_sheet=block.sheet,
                source_row=group.row,
                field=",".join(sorted({n for n, _r, _row in bad_cells})),
                raw_value=json.dumps([_text(r) for _n, r, _row in bad_cells], ensure_ascii=False),
                message=msg,
            )
        )

    # База отсутствует — очередь.
    for slot, owner in owners_by_slot.items():
        for meter in db.scalars(
            select(Meter).where(Meter.owner_id == owner.id).order_by(Meter.sort_order, Meter.id)
        ).all():
            if meter.base_reading is None:
                db.add(
                    ImportIssue(
                        source="excel",
                        issue_type="base_reading",
                        period_code=final_block.code,
                        owner_id=owner.id,
                        owner_label=owner.full_name,
                        premise=meter.name,
                        source_sheet="2026",
                        source_row=owner_group_row.get(slot),
                        field="base_reading",
                        raw_value="",
                        message=(
                            f"Не удалось определить предыдущее показание счётчика «{meter.name}». "
                            "Укажите базовое показание в карточке собственника — иначе первые показания уйдут на проверку."
                        ),
                    )
                )

    # 7. Балансы на 01.01.2027 (оплачено − начислено) по валидным месяцам.
    valid_entries = list(
        db.scalars(select(HistoryEntry).where(HistoryEntry.owner_id.is_not(None))).all()
    )

    balance_by_owner: dict[int, Decimal] = {owner.id: Decimal("0.00") for owner in owners_by_slot.values()}
    for entry in valid_entries:
        if entry.owner_id is None or entry.has_error or entry.charged is None:
            continue
        paid = entry.paid if entry.paid is not None else Decimal("0.00")
        balance_by_owner[entry.owner_id] = calc.q2(balance_by_owner[entry.owner_id] + paid - entry.charged)

    owner_row_by_id: dict[int, int] = {owner.id: owner_group_row.get(slot, 0) for slot, owner in owners_by_slot.items()}
    for owner in owners_by_slot.values():
        if owner.opening_balance_manual:
            continue
        balance = balance_by_owner.get(owner.id, Decimal("0.00"))
        owner.opening_balance = balance
        reasons = list(provisional_reasons.get(owner.id, []))
        if any(m.base_reading is None for m in db.scalars(select(Meter).where(Meter.owner_id == owner.id)).all()):
            reasons.append("не задано базовое показание")
        reasons = list(dict.fromkeys(reasons))
        provisional = bool(reasons)
        owner.opening_balance_note = (
            "Справочно на 01.01.2027 (не влияет на начисления с 2027 года): "
            "оплачено − начислено по показаниям."
            + (f" Предварительно: {'; '.join(reasons)}." if provisional else "")
        )
        if provisional:
            db.add(
                ImportIssue(
                    source="excel",
                    issue_type="opening_balance",
                    period_code=final_block.code,
                    owner_id=owner.id,
                    owner_label=owner.full_name,
                    source_sheet="2026",
                    source_row=owner_row_by_id.get(owner.id),
                    field="opening_balance",
                    raw_value=str(balance),
                    message=(
                        f"Справочный расчётный баланс на 01.01.2027 ({calc.format_money_ru(balance)}) "
                        "рассчитан предварительно (не влияет на начисления с 2027 года): "
                        + "; ".join(reasons)
                        + ". Проверьте сумму в карточке собственника и при необходимости исправьте."
                    ),
                )
            )
    db.flush()

    # 8. Периоды, строки оплат и пересчёт.
    ensure_periods(db)
    for period in db.scalars(select(Period).order_by(Period.code)).all():
        add_missing_payments_for_period(db, period)
    db.flush()
    billing.recalc_all_payments(db)

    open_issues = len(
        list(db.scalars(select(ImportIssue).where(ImportIssue.source == "excel", ImportIssue.status == "open")).all())
    )
    summary = {
        "owners": len(owners_by_slot),
        "months": len(workbook.blocks),
        "entries": len(valid_entries),
        "open_issues": open_issues,
        "errors": len(error_groups),
        "final_month": final_block.code,
        "owner_balances": {
            owners_by_slot[slot].full_name: str(balance_by_owner.get(owners_by_slot[slot].id, Decimal("0.00")))
            for slot in sorted(owners_by_slot)
        },
    }
    set_setting(db, "last_excel_import_at", utcnow().isoformat(timespec="seconds"))
    set_setting(
        db,
        "last_excel_import_summary",
        f"Плательщиков: {summary['owners']}, месяцев: {summary['months']}, записей: {summary['entries']}, "
        f"открытых замечаний: {summary['open_issues']}",
    )
    db.add(
        AuditLog(
            actor=actor or "admin",
            action="excel_imported",
            entity_type="import",
            entity_id=final_block.code,
            details=json.dumps(summary, ensure_ascii=False, default=str)[:2000],
        )
    )
    db.commit()
    return summary


def month_title(year: int, month: int) -> str:
    return f"{MONTHS_NOM[month - 1]} {year}"
