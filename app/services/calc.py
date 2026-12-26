from __future__ import annotations

"""Детерминированное ядро расчётов.

Все функции чистые: получают числа и правила, возвращают результат, не трогая БД.
Денежные значения округляются до копеек ROUND_HALF_UP, тариф — до 4 знаков.
"""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

MONEY = Decimal("0.01")
TARIFF = Decimal("0.0001")
TOLERANCE_MIN = Decimal("15.00")
TOLERANCE_RATE = Decimal("0.01")

READING_OK = "ok"
READING_NO_PREVIOUS = "no_previous"
READING_BELOW_PREVIOUS = "below_previous"
READING_JUMP = "jump"


def to_decimal(value) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    text = str(value).strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    if not text:
        return None
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return None


def q2(value: Decimal | int | float | str) -> Decimal:
    return Decimal(value).quantize(MONEY, rounding=ROUND_HALF_UP)


def q4(value: Decimal | int | float | str) -> Decimal:
    return Decimal(value).quantize(TARIFF, rounding=ROUND_HALF_UP)


def parse_reading(raw: str | None) -> Decimal | None:
    """Показание счётчика: неотрицательное число, до 2 знаков после запятой."""
    text = (raw or "").strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    if not text or not all(ch.isdigit() or ch == "." for ch in text):
        return None
    if text.count(".") > 1:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    if value < 0 or value > Decimal("999999999.99"):
        return None
    if value.as_tuple().exponent < -2:
        return None
    return q2(value)


def parse_money(raw: str | None) -> Decimal | None:
    """Сумма чека: неотрицательное число, до 2 знаков после запятой."""
    text = (raw or "").strip()
    for token in ("\u00a0", " ", "₽", "руб.", "руб", "Р", "р."):
        text = text.replace(token, "")
    text = text.replace(",", ".")
    if not text or not all(ch.isdigit() or ch == "." for ch in text):
        return None
    if text.count(".") > 1:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    if value < 0 or value > Decimal("99999999.99"):
        return None
    if value.as_tuple().exponent < -2:
        return None
    return q2(value)


def tolerance(amount_due: Decimal) -> Decimal:
    """Допуск при сверке: max(15 ₽, 1% от суммы к оплате)."""
    due = max(Decimal("0"), q2(amount_due))
    return max(TOLERANCE_MIN, q2(due * TOLERANCE_RATE))


def period_charge(consumption: Decimal | None, tariff: Decimal, mop: Decimal | None) -> Decimal:
    """Начисление за период: кВт·ч × тариф + МОП (МОП начисляется один раз за период).

    При нулевом расходе и даже без переданных показаний МОП всё равно начисляется.
    Отрицательный расход не уменьшает начисление.
    """
    kwh = Decimal("0") if consumption is None else max(Decimal("0"), Decimal(consumption))
    price = q4(tariff)
    result = q2(kwh * price) + q2(mop or Decimal("0"))
    return q2(result)


def due_amount(charge: Decimal, balance_in: Decimal | None) -> Decimal:
    """Сумма к оплате с учётом входящего баланса.

    balance_in > 0 — переплата (уменьшает счёт), balance_in < 0 — долг (увеличивает).
    """
    bal = Decimal("0") if balance_in is None else Decimal(balance_in)
    return max(Decimal("0.00"), q2(Decimal(charge) - bal))


def closing_balance(balance_in: Decimal | None, paid: Decimal | None, charge: Decimal) -> Decimal:
    """Баланс после периода: >0 — переплата, <0 — долг. Переносится в следующий период."""
    bal = Decimal("0") if balance_in is None else Decimal(balance_in)
    paid_value = Decimal("0") if paid is None else Decimal(paid)
    return q2(bal + paid_value - Decimal(charge))


def reconcile(amount_due: Decimal, paid_total: Decimal, tol: Decimal) -> tuple[str, Decimal]:
    """Сверка суммы чека с начислением.

    Возвращает ('confirmed' | 'underpaid', shortfall).
    Недоплата в пределах допуска → confirmed (разница уходит в баланс).
    """
    due = max(Decimal("0.00"), q2(amount_due))
    paid = max(Decimal("0.00"), q2(paid_total))
    if paid >= q2(due - tol):
        return "confirmed", Decimal("0.00")
    return "underpaid", q2(due - paid)


def check_reading(
    previous: Decimal | None,
    current: Decimal | None,
    baseline: Decimal | None = None,
    *,
    jump_ratio: Decimal = Decimal("3"),
    jump_min_kwh: Decimal = Decimal("100"),
) -> tuple[str, Decimal | None, str]:
    """Проверка показания счётчика.

    Возвращает (статус, расход, пояснение).
    - нет предыдущего показания → no_previous;
    - показание ниже предыдущего → below_previous;
    - сильное расхождение с обычным расходом → jump (расход считается, но уходит на проверку).
    """
    if previous is None or current is None:
        return READING_NO_PREVIOUS, None, "Нет предыдущего показания для расчёта"
    kwh = q2(current - previous)
    if kwh < 0:
        return (
            READING_BELOW_PREVIOUS,
            None,
            f"Показание ниже предыдущего на {abs(kwh)} кВт·ч",
        )
    if baseline is not None and baseline > 0:
        threshold = max(q2(baseline * jump_ratio), q2(baseline + jump_min_kwh))
        if kwh > threshold:
            return (
                READING_JUMP,
                kwh,
                f"Расход {kwh} кВт·ч резко больше обычного ({q2(baseline)} кВт·ч)",
            )
    elif baseline is not None and baseline == 0 and kwh > jump_min_kwh:
        return READING_JUMP, kwh, f"Расход {kwh} кВт·ч резко больше обычного (0 кВт·ч)"
    return READING_OK, kwh, ""


def format_money_ru(value: Decimal | int | float | str | None, with_sign: bool = False) -> str:
    if value is None:
        return "—"
    try:
        amount = q2(Decimal(str(value)))
    except Exception:  # noqa: BLE001
        return "—"
    sign = ""
    if amount < 0:
        sign = "−"
        amount = -amount
    elif with_sign and amount > 0:
        sign = "+"
    whole = int(amount)
    frac = int((amount - whole) * 100)
    grouped = f"{whole:,}".replace(",", " ")
    if frac:
        return f"{sign}{grouped},{frac:02d} ₽"
    return f"{sign}{grouped} ₽"
