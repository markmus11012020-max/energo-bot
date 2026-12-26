from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from sqlalchemy import select

from .config import Settings
from .db import init_db, new_session
from .models import AdminUser
from .security import hash_password
from .services.backups import backup_database, backup_files_archive, ensure_storage_dirs
from .services.bootstrap import seed_initial_data
from .services.excel_import import import_workbook
from .services.max_bootstrap import bootstrap_max
from .services.max_client import build_max_client
from .services.periods import all_periods, period_label
from .services.payments import summary_for_period
from .services.settings_service import now_local
from .services.worker import process_pending_updates


def _prepare(settings: Settings) -> None:
    init_db(settings.database_url)
    ensure_storage_dirs(settings)
    db = new_session()
    try:
        seed_initial_data(db, settings)
    finally:
        db.close()


def cmd_bootstrap_max(settings: Settings) -> int:
    _prepare(settings)
    db = new_session()
    try:
        result = bootstrap_max(db, settings)
        print("OK" if result.ok else "FAILED")
        for step in result.steps:
            print(" -", step)
        if result.error:
            print("Ошибка:", result.error)
        return 0 if result.ok else 1
    finally:
        db.close()


def cmd_set_admin_password(settings: Settings, username: str, password: str | None) -> int:
    _prepare(settings)
    if not password:
        password = getpass.getpass("Новый пароль администратора: ")
        if password != getpass.getpass("Повторите пароль: "):
            print("Пароли не совпадают.")
            return 1
    if len(password) < 8:
        print("Пароль должен быть не короче 8 символов.")
        return 1
    db = new_session()
    try:
        admin = db.scalar(select(AdminUser).where(AdminUser.username == username))
        if admin is None:
            db.add(AdminUser(username=username, password_hash=hash_password(password)))
            print(f"Создан администратор {username}.")
        else:
            admin.password_hash = hash_password(password)
            print(f"Пароль администратора {username} обновлён.")
        db.commit()
        return 0
    finally:
        db.close()


def cmd_backup(settings: Settings) -> int:
    _prepare(settings)
    db = new_session()
    try:
        today = now_local(db).date()
        db_path = backup_database(db, settings, today)
        files_path = backup_files_archive(settings, today)
        print("База:", db_path or "не создавалась (уже есть или не SQLite)")
        print("Файлы:", files_path or "не создавались (нет файлов или уже есть)")
        return 0
    finally:
        db.close()


def cmd_process_updates(settings: Settings) -> int:
    _prepare(settings)
    client = build_max_client(settings)
    try:
        count = process_pending_updates(settings, client)
        print(f"Обработано событий: {count}")
        return 0
    finally:
        if client is not None:
            client.close()


def cmd_import_excel(settings: Settings, file_path: str) -> int:
    path = Path(file_path)
    if not path.exists():
        print("Файл не найден:", path)
        return 1
    _prepare(settings)
    db = new_session()
    try:
        summary = import_workbook(db, path.read_bytes(), actor="cli")
        print("Импорт Excel выполнен.")
        print("Плательщиков:", summary["owners"])
        print("Месяцев истории:", summary["months"])
        print("Записей истории:", summary["entries"])
        print("Групп с ошибками:", summary["errors"])
        print("Открытых замечаний:", summary["open_issues"])
        print("Справочные расчётные балансы на 01.01.2027 (не влияют на начисления с 2027 года; только для сверки в панели):")
        for name, balance in summary["owner_balances"].items():
            print(f"  {name}: {balance}")
        return 0
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        print("Ошибка импорта:", exc)
        return 1
    finally:
        db.close()


def cmd_summary(settings: Settings) -> int:
    _prepare(settings)
    db = new_session()
    try:
        for period in all_periods(db):
            s = summary_for_period(db, period.id)
            print(f"{period_label(period)} [{period.status}]: сдали {s.submitted} из {s.total_due}, "
                  f"подтверждено {s.confirmed}, на проверке {s.on_review}, не сдали {s.not_submitted}")
        return 0
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Служебные команды Energo Bot")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("bootstrap-max", help="Получить данные бота, команды и зарегистрировать вебхук")
    p_pwd = sub.add_parser("set-admin-password", help="Задать пароль администратора веб-панели")
    p_pwd.add_argument("--username", default=None)
    p_pwd.add_argument("--password", default=None, help="Пароль (если не указан — будет запрошен)")
    sub.add_parser("backup", help="Сделать резервную копию базы и архив фото")
    sub.add_parser("process-updates", help="Обработать накопленные события MAX")
    sub.add_parser("summary", help="Показать сводку по периодам")
    p_import = sub.add_parser("import-excel", help="Импортировать историю 2024–2026 из Excel и пересчитать платежи")
    p_import.add_argument("--file", required=True, help="Путь к файлу .xlsx")
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    if args.command == "bootstrap-max":
        return cmd_bootstrap_max(settings)
    if args.command == "set-admin-password":
        return cmd_set_admin_password(settings, args.username or settings.admin_username, args.password)
    if args.command == "backup":
        return cmd_backup(settings)
    if args.command == "process-updates":
        return cmd_process_updates(settings)
    if args.command == "summary":
        return cmd_summary(settings)
    if args.command == "import-excel":
        return cmd_import_excel(settings, args.file)
    return 1


if __name__ == "__main__":
    sys.exit(main())
