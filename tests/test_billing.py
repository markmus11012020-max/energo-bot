from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import openpyxl
from sqlalchemy import func, select

from app.config import Settings
from app.constants import STATUS_CONFIRMED, STATUS_DATA_RECEIVED, STATUS_PENDING, STATUS_UNDERPAID, SUB_KIND_SUBMISSION
from app.db import dispose_db, init_db, new_session
from app.models import (
    AdminUser,
    HistoryEntry,
    HistoryMonth,
    ImportIssue,
    Meter,
    MeterReading,
    Owner,
    Payment,
    Period,
    Submission,
)
from app.security import hash_password
from app.services import admin_actions, billing, calc
from app.services.periods import create_period, ensure_periods
from app.services.settings_service import ensure_default_settings, set_setting
from conftest import prepare_db


def test_group_gross_charge_ignores_embedded_balance_transfers():
    from app.services.excel_import import RawEntry, RawGroup, group_gross_charge

    # Февраль 2026, Гульназ: в Excel «Итого» = 70×15,65+500−615 = 980,50 (зачёт январской переплаты).
    # Для баланса берём начисление по показаниям 1595,50, иначе переплата 615 задвоится.
    group = RawGroup(
        row=42,
        number=11,
        name="Елена WebWellness",
        phone="89061254234",
        entries=[
            RawEntry(
                row=42,
                premise=41.7,
                prev=5893,
                now=5963,
                consumption=70,
                tariff=15.65,
                mop=500,
                total=980.5,
                paid=977,
                phone="89061254234",
                paid_date=None,
                note="переплата января 615 руб. (учтено)",
                extra=None,
            )
        ],
    )
    assert group_gross_charge(group) == Decimal("1595.50")

    # Февраль 2026, Сергей М.: в «Итого» добавлен долг января 1580 — начисление по показаниям 1798,95.
    group2 = RawGroup(
        row=52,
        number=17,
        name="Сергей М.",
        phone="89879897393",
        entries=[
            RawEntry(
                row=52,
                premise="окна",
                prev=5140,
                now=5223,
                consumption=83,
                tariff=15.65,
                mop=500,
                total=3378.95,
                paid=3350,
                phone="89879897393",
                paid_date=None,
                note="доплата с января 1580 руб.(учтено)",
                extra=None,
            )
        ],
    )
    assert group_gross_charge(group2) == Decimal("1798.95")


def test_calc_core_tolerance_mop_balance_and_reconcile():
    # Допуск max(15 ₽, 1%)
    assert calc.tolerance(Decimal("1000.00")) == Decimal("15.00")
    assert calc.tolerance(Decimal("1500.00")) == Decimal("15.00")
    assert calc.tolerance(Decimal("1995.00")) == Decimal("19.95")
    assert calc.tolerance(Decimal("2000.00")) == Decimal("20.00")

    # МОП 400 один раз за период, даже при нулевом расходе и без показаний
    assert calc.period_charge(Decimal("0"), Decimal("15.95"), Decimal("400")) == Decimal("400.00")
    assert calc.period_charge(None, Decimal("15.95"), Decimal("400")) == Decimal("400.00")
    assert calc.period_charge(Decimal("75"), Decimal("15.95"), Decimal("400")) == Decimal("1596.25")
    # Два пропущенных периода = 800 ₽ МОП (по 400 за каждый период)
    assert calc.period_charge(0, Decimal("15.95"), Decimal("400")) * 2 == Decimal("800.00")

    # Входящий баланс: плюс — переплата, минус — долг
    assert calc.due_amount(Decimal("1995.00"), Decimal("0")) == Decimal("1995.00")
    assert calc.due_amount(Decimal("1995.00"), Decimal("500.00")) == Decimal("1495.00")
    assert calc.due_amount(Decimal("400.00"), Decimal("1683.93")) == Decimal("0.00")
    assert calc.due_amount(Decimal("400.00"), Decimal("-63.06")) == Decimal("463.06")
    assert calc.closing_balance(Decimal("0"), Decimal("1995.00"), Decimal("1995.00")) == Decimal("0.00")
    assert calc.closing_balance(Decimal("0"), Decimal("1975.05"), Decimal("1995.00")) == Decimal("-19.95")
    assert calc.closing_balance(Decimal("-63.06"), Decimal("463.06"), Decimal("400.00")) == Decimal("0.00")

    # Сверка с допуском
    assert calc.reconcile(Decimal("1995.00"), Decimal("1975.05"), calc.tolerance(Decimal("1995.00"))) == (
        "confirmed",
        Decimal("0.00"),
    )
    status, shortfall = calc.reconcile(Decimal("1995.00"), Decimal("1975.04"), calc.tolerance(Decimal("1995.00")))
    assert status == "underpaid" and shortfall == Decimal("19.96")
    assert calc.reconcile(Decimal("1995.00"), Decimal("2500.00"), Decimal("19.95")) == ("confirmed", Decimal("0.00"))
    # Нулевая сумма к оплате (переплата покрывает период) подтверждается без платежа
    assert calc.reconcile(Decimal("0.00"), Decimal("0.00"), calc.tolerance(Decimal("0.00"))) == (
        "confirmed",
        Decimal("0.00"),
    )

    # Проверка показаний
    assert calc.check_reading(Decimal("1000"), Decimal("1100"), Decimal("100"))[0] == "ok"
    assert calc.check_reading(Decimal("1000"), Decimal("900"), Decimal("100"))[0] == "below_previous"
    assert calc.check_reading(None, Decimal("1100"), Decimal("100"))[0] == "no_previous"
    jump_status, jump_kwh, _note = calc.check_reading(
        Decimal("1000"), Decimal("1500"), Decimal("100"), jump_ratio=Decimal("3"), jump_min_kwh=Decimal("100")
    )
    assert jump_status == "jump" and jump_kwh == Decimal("500.00")
    # Скачок меньше минимального порога не считается резким
    assert calc.check_reading(
        Decimal("1000"), Decimal("1080"), Decimal("10"), jump_ratio=Decimal("3"), jump_min_kwh=Decimal("100")
    )[0] == "ok"

    assert calc.parse_reading("6304,5") == Decimal("6304.50")
    assert calc.parse_reading("abc") is None and calc.parse_reading("-1") is None
    assert calc.parse_money("1 596,25 ₽") == Decimal("1596.25")
    assert calc.parse_money("12.345") is None


def _add_full_submission(
    db,
    payment: Payment,
    *,
    reading: str,
    amount: str,
    made_current: bool = True,
) -> Submission:
    owner = db.get(Owner, payment.owner_id)
    meter = db.scalar(select(Meter).where(Meter.owner_id == owner.id).order_by(Meter.id))
    attempt = len(payment.submissions) + 1
    sub = Submission(
        payment_id=payment.id,
        attempt_no=attempt,
        kind=SUB_KIND_SUBMISSION,
        status="received",
        is_current=made_current,
        amount_declared=Decimal(amount),
        submitted_at=datetime(2026, 12, 26),
    )
    db.add(sub)
    db.flush()
    db.add(
        MeterReading(
            submission_id=sub.id,
            payment_id=payment.id,
            meter_id=meter.id,
            previous_reading=meter.base_reading,
            current_reading=Decimal(reading),
        )
    )
    db.commit()
    return sub


def test_recalc_tolerance_debt_carryover_and_two_missed_periods(settings):
    data = prepare_db(settings, owners=("Иванов",))
    owner_id = data["owner_ids"][0]
    db = new_session()
    try:
        period = db.get(Period, data["period_id"])
        period.tariff = Decimal("15.95")
        period.mop = Decimal("400.00")
        db.commit()
        payment = db.scalar(select(Payment).where(Payment.owner_id == owner_id, Payment.period_id == period.id))
        # Начисление 100 × 15,95 + 400 = 1995; чек 1975,05 — в пределах допуска 19,95.
        _add_full_submission(db, payment, reading="1100", amount="1975.05")
        result = billing.recalc_payment(db, payment.id, commit=True)
        assert result.status == STATUS_CONFIRMED
        assert result.charge == Decimal("1995.00")
        assert result.due_total == Decimal("1995.00")
        assert result.tolerance == Decimal("19.95")
        assert result.balance_out == Decimal("-19.95")  # разница в пределах допуска ушла в долг

        # Второй и третий периоды без сдачи: МОП 400 за каждый, долг переносится.
        feb = create_period(db, 2027, 2)
        mar = create_period(db, 2027, 3)
        # create_period uses default tariff/mop settings (15.95/400)
        db.commit()
        billing.recalc_all_payments(db)
        db.commit()
        feb_payment = db.scalar(select(Payment).where(Payment.owner_id == owner_id, Payment.period_id == feb.id))
        mar_payment = db.scalar(select(Payment).where(Payment.owner_id == owner_id, Payment.period_id == mar.id))
        assert feb_payment.status == STATUS_PENDING
        assert feb_payment.charge == Decimal("400.00")
        assert feb_payment.balance_in == Decimal("-19.95")
        assert feb_payment.due_total == Decimal("419.95")
        assert mar_payment.charge == Decimal("400.00")
        assert mar_payment.balance_in == Decimal("-419.95")
        assert mar_payment.due_total == Decimal("819.95")  # два пропущенных периода = 800 МОП + 19,95
    finally:
        db.close()


def test_reference_opening_balances_do_not_affect_2027_charges_and_tariff_change(settings):
    data = prepare_db(settings, owners=("Иванов", "Петров"))
    owner1, owner2 = data["owner_ids"]
    period_id = data["period_id"]
    db = new_session()
    try:
        period = db.get(Period, period_id)
        period.tariff = Decimal("15.95")
        period.mop = Decimal("400.00")
        owner = db.get(Owner, owner1)
        owner.opening_balance = Decimal("1000.00")  # справочно: переплата на 01.01.2027
        owner2_obj = db.get(Owner, owner2)
        owner2_obj.opening_balance = Decimal("-200.00")  # справочно: долг на 01.01.2027
        db.commit()

        # С 01.01.2027 — чистый лист: справочные балансы в расчёт не входят.
        p1 = db.scalar(select(Payment).where(Payment.owner_id == owner1, Payment.period_id == period_id))
        p2 = db.scalar(select(Payment).where(Payment.owner_id == owner2, Payment.period_id == period_id))
        billing.recalc_all_payments(db, commit=True)
        db.expire_all()
        p1 = db.get(Payment, p1.id)
        p2 = db.get(Payment, p2.id)
        assert p1.balance_in == Decimal("0.00") and p2.balance_in == Decimal("0.00")
        assert p1.due_total == Decimal("400.00") and p2.due_total == Decimal("400.00")
        assert db.get(Owner, owner1).opening_balance == Decimal("1000.00")  # справочная сумма сохранена
        assert db.get(Owner, owner2).opening_balance == Decimal("-200.00")

        _add_full_submission(db, p1, reading="1100", amount="1995.00")
        result1 = billing.recalc_payment(db, p1.id, commit=True)
        assert result1.status == STATUS_CONFIRMED
        assert result1.balance_in == Decimal("0.00")
        assert result1.due_total == Decimal("1995.00")
        assert result1.balance_out == Decimal("0.00")

        db.refresh(p2)
        _add_full_submission(db, p2, reading="1100", amount="1995.00")
        result2 = billing.recalc_payment(db, p2.id, commit=True)
        assert result2.status == STATUS_CONFIRMED
        assert result2.balance_in == Decimal("0.00")
        assert result2.due_total == Decimal("1995.00")
        assert result2.balance_out == Decimal("0.00")
        assert db.get(Owner, owner1).opening_balance == Decimal("1000.00")
        assert db.get(Owner, owner2).opening_balance == Decimal("-200.00")

        # Меняем тариф и МОП периода: пересчитываются все платежи.
        ok, message = admin_actions.save_period_tariff(db, period_id, "20", "500", actor="test")
        assert ok, message
        db.expire_all()
        p2_after = db.get(Payment, p2.id)
        assert p2_after.charge == Decimal("2500.00")  # 100 × 20 + 500
        assert p2_after.due_total == Decimal("2500.00")
        assert p2_after.status == STATUS_UNDERPAID  # 1995 < 2500 - 25
    finally:
        db.close()


def test_recalc_underpaid_and_last_paid_info_next_period(settings):
    data = prepare_db(settings, owners=("Иванов",))
    owner_id = data["owner_ids"][0]
    db = new_session()
    try:
        jan = db.get(Period, data["period_id"])
        jan.tariff = Decimal("15.95")
        jan.mop = Decimal("400.00")
        db.commit()
        p1 = db.scalar(select(Payment).where(Payment.owner_id == owner_id, Payment.period_id == jan.id))
        _add_full_submission(db, p1, reading="1100", amount="1000.00")
        r1 = billing.recalc_payment(db, p1.id, commit=True)
        assert r1.status == STATUS_UNDERPAID
        assert r1.charge == Decimal("1995.00")
        assert r1.paid_total == Decimal("1000.00")
        assert r1.balance_out == Decimal("-995.00")

        # Второй период: предыдущее показание = 1100, долг 995; last_paid_info пока не подтверждён.
        feb = create_period(db, 2027, 2)
        db.commit()
        p2 = db.scalar(select(Payment).where(Payment.owner_id == owner_id, Payment.period_id == feb.id))
        info = billing.last_paid_info(db, p2)
        assert info["source"] == "base" or info["source"] == "period"
        assert info["reading"] is not None

        # Подтверждаем январь вручную (без изменения суммы) — теперь это последнее оплаченное показание.
        p1.manual_status = STATUS_CONFIRMED
        billing.recalc_payment(db, p1.id, recalc_subsequent=True, commit=True)
        info2 = billing.last_paid_info(db, p2)
        assert info2["source"] == "period"
        assert info2["period"].id == jan.id
        assert info2["reading"] == Decimal("1100.00")
        assert info2["kwh"] == Decimal("100.00")
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Импорт Excel (синтетическая книга, без персональных данных)
# ---------------------------------------------------------------------------

def _phone_by_slot(slot: int) -> str:
    return {
        1: "89093432225",
        2: "89272055151",
        3: "89063414441",
        4: "89879445418",
        5: "89867807950",
        6: "89874392728",
        7: "89277630907",
        8: "89033014161",
        9: "89626090001",
        10: "89277004512",
        11: "89021538262",
        12: "89023724172",
        13: "89276970720",
        14: "89171033757",
        15: "89879897393",
    }[slot]


def make_test_workbook_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "2026"
    headers = [
        "п/п",
        "Собственник/Арендатор",
        "Помещение",
        "Показание счетчика было",
        "Показание счетчика стало",
        "Потребл-я эл. за период",
        "Тариф",
        "оплата эл. коридор ",
        "Итого",
        "фактически оплачено",
        "контактный тел.",
        "дата перечисления",
        "недоплата по тарифу",
    ]
    # --- ноябрь 2026 ---
    ws.cell(1, 2).value = date(2026, 11, 1)
    for c, h in enumerate(headers, start=1):
        ws.cell(2, c).value = h
    # слот 1: начислено 1197.50, оплачено 1200 → переплата 2.50
    ws.append([None])  # placeholder never used; row index via explicit writes below
    row = 3
    values = [1, "Иван", "samaravideo", 950, 1000, 50, 15.95, 400, 1197.5, 1200, _phone_by_slot(1), date(2026, 11, 25), None]
    for c, v in enumerate(values, start=1):
        ws.cell(row, c).value = v
    ws.cell(row + 1, 1).value = "Итого"
    ws.cell(row + 1, 10).value = 1200
    ws.cell(row + 3, 2).value = date(2026, 12, 1)
    header2 = row + 4
    for c, h in enumerate(headers, start=1):
        ws.cell(header2, c).value = h
    # --- декабрь 2026: 15 плательщиков ---
    r = header2 + 1
    premises = {
        1: "samaravideo",
        2: "в Zone красоты",
        3: "6.5",
        4: "шоу рум",
        5: "",
        6: "12",
        7: "36.3",
        8: "",
        9: "41.7",
        10: "",
        11: "",
        12: "",
        13: "",
        15: "окна",
    }
    for slot in range(1, 16):
        name = "Денис Ю. (собств.)" if slot == 14 else f"Плательщик {slot}"
        if slot == 14:
            # Два счётчика в одной карточке: 50 и 20 кВт·ч, начислено 1197.50 + 319 = 1516.50, оплачено 2000
            vals = [slot, name, "26.5", 1000, 1050, 50, 15.95, 400, 1197.5, 2000, _phone_by_slot(slot), date(2026, 12, 25), None]
            for c, v in enumerate(vals, start=1):
                ws.cell(r, c).value = v
            r += 1
            vals = [None, None, "33", 500, 520, 20, 15.95, None, 319, None, None, None, None]
            for c, v in enumerate(vals, start=1):
                ws.cell(r, c).value = v
            r += 1
            continue
        if slot == 9:
            # ошибка в показании и итоге — в очередь администратора
            vals = [slot, name, premises[slot], 6000, "?", "=E-D", "#VALUE!", 400, "#VALUE!", None, _phone_by_slot(slot), None, None]
        else:
            prev = 1000
            now = 1100
            cons = 100
            total = 100 * 15.95 + 400  # 1995
            paid = 1995
            vals = [slot, name, premises[slot], prev, now, cons, 15.95, 400, total, paid, _phone_by_slot(slot), date(2026, 12, 25), None]
        for c, v in enumerate(vals, start=1):
            ws.cell(r, c).value = v
        r += 1
    ws.cell(r, 1).value = "Итого"
    ws.cell(r, 10).value = 1995 * 13 + 2000
    wb.create_sheet("2025")
    import io

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_excel_import_creates_15_owners_merges_admin_and_queues_errors(tmp_path: Path, settings: Settings):
    from dataclasses import replace

    local_settings = replace(
        settings,
        database_url=f"sqlite:///{(tmp_path / 'import.db').as_posix()}",
        data_dir=tmp_path / "data",
        backup_dir=tmp_path / "backups",
    )
    init_db(local_settings.database_url)
    db = new_session()
    try:
        ensure_default_settings(db)
        set_setting(db, "initial_seed_done", "1")
        set_setting(db, "first_period", "2027-01")
        db.add(AdminUser(username="admin", password_hash=hash_password("testpass123")))
        legacy_admin = Owner(
            full_name="Администратор",
            is_payer=False,
            is_admin=True,
            invite_token="legacy-admin-invite",
            max_user_id=7777,
            linked_at=datetime(2026, 12, 1),
        )
        placeholder = Owner(
            full_name="Собственник 1",
            is_payer=True,
            notes="Заполните ФИО и объект",
            invite_token="placeholder-invite",
        )
        db.add_all([legacy_admin, placeholder])
        db.flush()
        create_period(db, 2027, 1)
        db.commit()

        data = make_test_workbook_bytes()
        summary = __import__("app.services.excel_import", fromlist=["import_workbook"]).import_workbook(db, data, actor="test")
        assert summary["owners"] == 15
        assert summary["months"] == 2
        assert summary["errors"] >= 1
        db.expire_all()

        owners = list(db.scalars(select(Owner).order_by(Owner.id)).all())
        assert len(owners) == 15
        names = {o.full_name for o in owners}
        assert "Администратор" not in names and "Собственник 1" not in names
        by_slot = {o.source_key: o for o in owners}
        admin_owner = by_slot["final:9"]
        assert admin_owner.is_admin and admin_owner.is_payer
        assert admin_owner.max_user_id == 7777
        assert admin_owner.linked_at == datetime(2026, 12, 1)
        # Юренков (слот 14) — плательщик по QR, но не администратор.
        yurenkov = by_slot["final:14"]
        assert yurenkov.full_name == "Юренков Денис Викторович"
        assert not yurenkov.is_admin and yurenkov.max_user_id is None
        # 15 строк оплат за январь 2027 и тариф/МОП по умолчанию
        period = db.scalar(select(Period).where(Period.code == "2027-01"))
        assert period.tariff == Decimal("15.9500") and period.mop == Decimal("400.00")
        assert db.scalar(select(func.count(Payment.id)).where(Payment.period_id == period.id)) == 15

        # История и переплата/долг: Иван +2.50 (ноябрь), счётчики 14-го — два.
        owner1 = by_slot["final:1"]
        assert owner1.opening_balance == Decimal("2.50")
        owner14 = by_slot["final:14"]
        assert owner14.opening_balance == Decimal("483.50")
        meters14 = list(db.scalars(select(Meter).where(Meter.owner_id == owner14.id).order_by(Meter.sort_order)).all())
        assert [m.name for m in meters14] == ["26.5", "33"]
        assert [m.base_reading for m in meters14] == [Decimal("1050.00"), Decimal("520.00")]

        owner9 = by_slot["final:9"]
        meters9 = list(db.scalars(select(Meter).where(Meter.owner_id == owner9.id)).all())
        assert meters9 and meters9[0].base_reading is None

        # Очередь: ошибка ячейки, отсутствие базового показания, предварительный баланс.
        issues = list(db.scalars(select(ImportIssue).where(ImportIssue.status == "open")).all())
        types = {i.issue_type for i in issues}
        assert {"cell_error", "base_reading", "opening_balance"} <= types
        error_issue = next(i for i in issues if i.issue_type == "cell_error")
        assert error_issue.owner_id == owner9.id
        assert "?" in error_issue.message and "#VALUE!" in error_issue.message

        # Повторный импорт идемпотентен, ручной баланс сохраняется.
        admin_actions.update_owner(
            db,
            owner1.id,
            full_name=owner1.full_name,
            unit=owner1.unit,
            share=owner1.share,
            is_payer=True,
            is_admin=False,
            opening_balance="-100",
            actor="test",
        )
        summary2 = __import__("app.services.excel_import", fromlist=["import_workbook"]).import_workbook(db, data, actor="test")
        assert summary2["owners"] == 15
        db.expire_all()
        assert len(list(db.scalars(select(Owner)).all())) == 15
        assert len(list(db.scalars(select(HistoryMonth)).all())) == 2
        assert db.get(Owner, owner1.id).opening_balance == Decimal("-100.00")
        assert db.get(Owner, owner1.id).opening_balance_manual is True
        payments = list(db.scalars(select(Payment).join(Payment.period).where(Period.code == "2027-01")).all())
        # Справочные балансы не влияют на январь: у всех к оплате только МОП 400 ₽.
        assert len(payments) == 15
        assert all(p.charge == Decimal("400.00") for p in payments)
        assert all(p.balance_in == Decimal("0.00") for p in payments)
        assert all(p.due_total == Decimal("400.00") for p in payments)
        assert all(p.balance_out == Decimal("-400.00") for p in payments)
        p1 = next(p for p in payments if p.owner_id == owner1.id)
        db.refresh(p1)
        assert p1.balance_in == Decimal("0.00")
        assert p1.due_total == Decimal("400.00")  # справочный долг 100 ₽ не переносится в начисление
        owner1_after = db.get(Owner, owner1.id)
        assert owner1_after.opening_balance == Decimal("-100.00")  # справочная сумма сохранена
        assert owner1_after.opening_balance_manual is True
    finally:
        db.close()
        dispose_db()
