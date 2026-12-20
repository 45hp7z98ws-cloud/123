# ============================================================
# STAFF LOGGER
# Discord.py + Google Sheets + SQLite
# Python 3.11+
# ============================================================

import asyncio
import csv
import difflib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import zipfile

from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().with_name(".env"))

import discord
import gspread
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.service_account import Credentials


# ============================================================
# 1. НАСТРОЙКИ
# ============================================================

def read_token():
    token = os.getenv("DISCORD_TOKEN", "").strip()

    token_file = Path(__file__).resolve().with_name("token.txt")
    if not token and token_file.exists():
        token = token_file.read_text(encoding="utf-8").strip()

    return token


TOKEN = read_token()

NEWS_CHANNEL_ID = int(os.getenv(
    "NEWS_CHANNEL_ID",
    "1528123664766341200"
))
LEAVE_CHANNEL_ID = int(os.getenv("LEAVE_CHANNEL_ID", "1577015750844219433"))
APPLICATION_CHANNEL_ID = int(os.getenv("APPLICATION_CHANNEL_ID", "1576138916900249621"))
GUILD_ID = int(os.getenv("GUILD_ID", "0"))

# Укажите реальные ID этих ролей в переменных окружения.
# Нулевое значение означает, что роль не настроена.
TECH_DEVELOPER_ROLE_ID = int(os.getenv("TECH_DEVELOPER_ROLE_ID", "1530493986840645673"))
OWNER_ROLE_ID = int(os.getenv("OWNER_ROLE_ID", "0"))
TESTER_ROLE_ID = int(os.getenv("TESTER_ROLE_ID", "0"))

CREDS_FILE = Path(os.getenv(
    "GOOGLE_CREDENTIALS",
    str(Path(__file__).resolve().with_name("credentials.json"))
))

SPREADSHEET_ID = os.getenv(
    "SPREADSHEET_ID",
    ""
).strip()

SPREADSHEET_NAME = os.getenv(
    "SPREADSHEET_NAME",
    "Кадровый журнал"
)

APPOINTMENT_ROLE_ID = int(os.getenv("APPOINTMENT_ROLE_ID", "1579156779642654841"))

REMOVE_ROLE_IDS = {
    1527735426842890294,
    1527735427878883472,
    1492785190064361562,
    1579156779642654841,
}

PROTECTED_ROLE_IDS = {
    1530493986840645673,
    1567891277595283587,
    1510308831467671672,
}

ADMIN_ROLE_IDS = REMOVE_ROLE_IDS | PROTECTED_ROLE_IDS

ALLOWED_ROLE_IDS = {
    1530493986840645673,
    1510308831467671672,
    1567891277595283587,
}

# Добавляем настроенные специальные роли к распознаванию администрации.
for _special_role_id in (TECH_DEVELOPER_ROLE_ID, OWNER_ROLE_ID):
    if _special_role_id:
        ADMIN_ROLE_IDS.add(_special_role_id)

# Техразработчик и владелец могут публиковать кадровые действия; роль тестера не получает право выдачи.
for _issuer_role_id in (TECH_DEVELOPER_ROLE_ID, OWNER_ROLE_ID):
    if _issuer_role_id:
        ALLOWED_ROLE_IDS.add(_issuer_role_id)
if TESTER_ROLE_ID and TESTER_ROLE_ID not in {TECH_DEVELOPER_ROLE_ID, OWNER_ROLE_ID}:
    ALLOWED_ROLE_IDS.discard(TESTER_ROLE_ID)

TIMEZONE = os.getenv("TIMEZONE", "Europe/Moscow")

try:
    TZ = ZoneInfo(TIMEZONE)
except Exception:
    TZ = timezone(timedelta(hours=3))


DB_FILE = Path(os.getenv("DB_FILE", str(Path(__file__).resolve().with_name("staff_logger.sqlite3"))))
STATE_FILE = Path(os.getenv("SHEET_STATE_FILE", str(Path(__file__).resolve().with_name("sheet_state.json"))))

BACKUP_DIR = Path(os.getenv("BACKUP_DIR", str(Path(__file__).resolve().with_name("backups"))))
EXPORT_DIR = Path(os.getenv("EXPORT_DIR", str(Path(__file__).resolve().with_name("exports"))))

WARNING_DAYS = 1
REPRIMAND_DAYS = 3

CONFIRM_TIMEOUT = 120
THIRD_REPRIMAND_CONFIRM_TIMEOUT = 45

MAX_HISTORY_CELL = 40000
MAX_BACKUPS = 7

WORKSHEET = "Журнал"
SUMMARY = "Сводка"
LOGS = "Логи"
STATS = "Статистика администрации"
SYSTEM_LOGS = "Системные логи"
COMPOSITION = "Состав администрации"
RATING = "Рейтинг"
GRAPHS = "Графики"
ACTIVE_PENALTIES = "Активные наказания"
ARCHIVE = "Архив логов"
UNRECOGNIZED = "Нераспознанные сообщения"
LEAVE_REQUESTS = "Заявки на отпуск"
ADMIN_APPLICATIONS = "Заявки на администратора"
VERBAL_WARNINGS = "Устные предупреждения"
ACCESS_SHEET = "Доступ к таблице"

HEADERS = [
    "Дата",
    "Время",
    "Ник",
    "Discord ID",
    "Действие",
    "Причина",
    "Предупреждения",
    "Выговоры",
    "Выдал",
    "ID сообщения",
    "Ссылка",
    "ID наказания",
]

LOG_HEADERS = [
    "Имя / тег",
    "Полная история",
    "Discord ID",
]

STATS_HEADERS = [
    "Ник",
    "Discord ID",
    "Должность",
    "Сообщения",
    "Муты выдал",
    "Предупреждения выдал",
    "Выговоры выдал",
    "Повышения",
    "Понижения",
    "Назначения",
    "Снятия",
    "Дата назначения",
    "Последняя активность",
    "Действующие предупреждения",
    "Действующие выговоры",
    "Активность",
]

SYSTEM_HEADERS = [
    "Дата и время",
    "Уровень",
    "Событие",
    "Подробности",
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

log = logging.getLogger("staff_logger")


# ============================================================
# 2. ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ============================================================

def now():
    return datetime.now(TZ)


def now_text():
    return now().strftime("%d.%m.%Y %H:%M:%S")


def parse_time(value):
    return datetime.fromisoformat(value)


def rgb(color):
    return {
        "red": int(color[0:2], 16) / 255,
        "green": int(color[2:4], 16) / 255,
        "blue": int(color[4:6], 16) / 255,
    }


ACTION_COLORS = {
    "Выдан выговор": "F4CCCC",
    "Выдан выговор за 2 предупреждения": "F4CCCC",
    "Выдано предупреждение": "FFF2CC",
    "Снят выговор": "D9EAD3",
    "Снято предупреждение": "D9EAD3",
    "Повышен": "CFE2F3",
    "Понижен": "EAD1DC",
    "Назначен на пост администрации": "D9EAD3",
    "Снят с поста администрации": "F4CCCC",
    "Смена / перевод": "E6E0F3",
    "Автоматическое снятие": "F4CCCC",
}


# ============================================================
# 3. SQLITE — БАЗА ДАННЫХ
# ============================================================

class Database:

    def __init__(self):
        self.lock = threading.RLock()
        self.init()

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(
            DB_FILE,
            timeout=30
        )

        connection.row_factory = sqlite3.Row

        try:
            connection.execute("PRAGMA busy_timeout=30000")
            yield connection
            connection.commit()

        except Exception:
            connection.rollback()
            raise

        finally:
            connection.close()

    def init(self):

        with self.connect() as db:

            # WAL позволяет боту и веб-панели безопаснее работать с одним SQLite-файлом.
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")

            db.execute("""
                CREATE TABLE IF NOT EXISTS people (
                    user_id TEXT PRIMARY KEY,
                    name TEXT DEFAULT '',
                    messages INTEGER DEFAULT 0,
                    mutes_given INTEGER DEFAULT 0,
                    warns_given INTEGER DEFAULT 0,
                    reprimands_given INTEGER DEFAULT 0,
                    promotions INTEGER DEFAULT 0,
                    demotions INTEGER DEFAULT 0,
                    appointments INTEGER DEFAULT 0,
                    removals INTEGER DEFAULT 0,
                    active_warns INTEGER DEFAULT 0,
                    active_reprimands INTEGER DEFAULT 0,
                    joined_at TEXT DEFAULT '',
                    last_activity TEXT DEFAULT '',
                    position TEXT DEFAULT ''
                )
            """)

            migrations = {
                "name": "TEXT DEFAULT ''",
                "messages": "INTEGER DEFAULT 0",
                "mutes_given": "INTEGER DEFAULT 0",
                "warns_given": "INTEGER DEFAULT 0",
                "reprimands_given": "INTEGER DEFAULT 0",
                "promotions": "INTEGER DEFAULT 0",
                "demotions": "INTEGER DEFAULT 0",
                "appointments": "INTEGER DEFAULT 0",
                "removals": "INTEGER DEFAULT 0",
                "active_warns": "INTEGER DEFAULT 0",
                "active_reprimands": "INTEGER DEFAULT 0",
                "joined_at": "TEXT DEFAULT ''",
                "last_activity": "TEXT DEFAULT ''",
                "position": "TEXT DEFAULT ''",
            }

            columns = {
                row["name"]
                for row in db.execute(
                    "PRAGMA table_info(people)"
                ).fetchall()
            }

            for name, definition in migrations.items():
                if name not in columns:
                    db.execute(
                        f"ALTER TABLE people ADD COLUMN {name} {definition}"
                    )

            db.execute("""
                CREATE TABLE IF NOT EXISTS penalties (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    target_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    reason TEXT DEFAULT '',
                    issuer_id TEXT DEFAULT '',
                    issued_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    active INTEGER DEFAULT 1,
                    source_message_id TEXT DEFAULT '',
                    finish_status TEXT DEFAULT '',
                    failure_details TEXT DEFAULT '',
                    tech_notified_at TEXT DEFAULT '',
                    tech_notification_attempt_at TEXT DEFAULT ''
                )
            """)

            penalty_migrations = {
                "finish_status": "TEXT DEFAULT ''",
                "failure_details": "TEXT DEFAULT ''",
                "tech_notified_at": "TEXT DEFAULT ''",
                "tech_notification_attempt_at": "TEXT DEFAULT ''",
            }
            penalty_columns = {
                row["name"]
                for row in db.execute("PRAGMA table_info(penalties)").fetchall()
            }
            for name, definition in penalty_migrations.items():
                if name not in penalty_columns:
                    db.execute(
                        f"ALTER TABLE penalties ADD COLUMN {name} {definition}"
                    )

            # Если сайт/консоль закроет запись прямым UPDATE active=0,
            # SQLite автоматически пометит её как снятую администратором.
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_penalty_manual_close_status
                AFTER UPDATE OF active ON penalties
                WHEN OLD.active=1 AND NEW.active=0
                     AND COALESCE(NEW.finish_status, '')=''
                BEGIN
                    UPDATE penalties SET finish_status='admin_removed'
                    WHERE id=NEW.id;
                END;
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_penalty_reopen_clear_status
                AFTER UPDATE OF active ON penalties
                WHEN OLD.active=0 AND NEW.active=1
                BEGIN
                    UPDATE penalties
                    SET finish_status='', failure_details='', tech_notified_at='',
                        tech_notification_attempt_at=''
                    WHERE id=NEW.id;
                END;
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    name TEXT DEFAULT '',
                    entry TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    archived INTEGER DEFAULT 0
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id TEXT DEFAULT '',
                    target_id TEXT NOT NULL,
                    actor_id TEXT DEFAULT '',
                    action TEXT NOT NULL,
                    reason TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    penalty_id INTEGER DEFAULT 0,
                    penalty_mode TEXT DEFAULT '',
                    reversed INTEGER DEFAULT 0
                )
            """)

            # Переносим статусы старых снятий в новые поля, чтобы лист сразу
            # показывал корректные галочки после обновления версии.
            db.execute("""
                UPDATE penalties
                SET finish_status='expired'
                WHERE active=0 AND finish_status=''
                  AND id IN (
                      SELECT penalty_id FROM actions
                      WHERE penalty_mode='expired' AND reversed=0
                  )
            """)
            db.execute("""
                UPDATE penalties
                SET finish_status='admin_removed'
                WHERE active=0 AND finish_status=''
                  AND id IN (
                      SELECT penalty_id FROM actions
                      WHERE penalty_mode='removed' AND reversed=0
                        AND COALESCE(reason, '') NOT LIKE 'Автоматическая конвертация%'
                  )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS messages (
                    message_id TEXT PRIMARY KEY,
                    content_hash TEXT NOT NULL
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS unrecognized (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id TEXT,
                    author_id TEXT,
                    content TEXT,
                    link TEXT,
                    created_at TEXT,
                    resolved INTEGER DEFAULT 0
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS system_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT,
                    level TEXT,
                    event TEXT,
                    details TEXT
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS verbal_warnings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    target_id TEXT NOT NULL,
                    target_name TEXT DEFAULT '',
                    issuer_id TEXT DEFAULT '',
                    issuer_name TEXT DEFAULT '',
                    reason TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    source TEXT DEFAULT 'website'
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS website_accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    discord_id TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    enabled INTEGER DEFAULT 1
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS website_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT NOT NULL
                )
            """)

            # Режимы SQLite уже установлены в начале init(), до создания таблиц.
            # Повторный PRAGMA synchronous внутри транзакции вызывает
            # sqlite3.OperationalError: safety level may not be changed inside a transaction.
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_penalty_target
                ON penalties(target_id, active)
            """)

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_history_user
                ON history(user_id)
            """)

        log.info("SQLite: схема проверена")

    # --------------------------------------------------------
    # УЧАСТНИКИ
    # --------------------------------------------------------

    def ensure_person(self, user_id, name=""):
        with self.connect() as db:
            db.execute("""
                INSERT INTO people(user_id, name)
                VALUES(?, ?)
                ON CONFLICT(user_id)
                DO UPDATE SET name=excluded.name
            """, (str(user_id), str(name)))

    def person(self, user_id):
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM people WHERE user_id=?",
                (str(user_id),)
            ).fetchone()

            return dict(row) if row else {}

    def update_person(self, user_id, **fields):

        allowed = {
            "name", "messages", "mutes_given",
            "warns_given", "reprimands_given",
            "promotions", "demotions", "appointments",
            "removals", "active_warns", "active_reprimands",
            "joined_at", "last_activity", "position"
        }

        fields = {
            key: value
            for key, value in fields.items()
            if key in allowed
        }

        if not fields:
            return

        with self.connect() as db:

            db.execute(
                "INSERT OR IGNORE INTO people(user_id) VALUES(?)",
                (str(user_id),)
            )

            sql = ", ".join(
                f"{key}=?" for key in fields
            )

            db.execute(
                f"UPDATE people SET {sql} WHERE user_id=?",
                tuple(fields.values()) + (str(user_id),)
            )

    def increment(self, user_id, field, amount=1):

        allowed = {
            "messages", "mutes_given", "warns_given",
            "reprimands_given", "promotions", "demotions",
            "appointments", "removals"
        }

        if field not in allowed:
            raise ValueError("Недопустимый счётчик")

        with self.connect() as db:

            db.execute(
                "INSERT OR IGNORE INTO people(user_id) VALUES(?)",
                (str(user_id),)
            )

            db.execute(
                f"""
                UPDATE people
                SET {field}=MAX(0, {field}+?)
                WHERE user_id=?
                """,
                (amount, str(user_id))
            )

    # --------------------------------------------------------
    # НАКАЗАНИЯ
    # --------------------------------------------------------

    def issue_penalty(
        self,
        target_id,
        kind,
        reason,
        issuer_id,
        message_id=""
    ):

        days = WARNING_DAYS if kind == "warn" else REPRIMAND_DAYS

        issued = now()
        expires = issued + timedelta(days=days)

        with self.connect() as db:

            cursor = db.execute("""
                INSERT INTO penalties (
                    target_id, kind, reason,
                    issuer_id, issued_at, expires_at,
                    active, source_message_id
                )
                VALUES (?, ?, ?, ?, ?, ?, 1, ?)
            """, (
                str(target_id),
                kind,
                reason,
                str(issuer_id),
                issued.isoformat(),
                expires.isoformat(),
                str(message_id)
            ))

            penalty_id = cursor.lastrowid

            column = (
                "active_warns"
                if kind == "warn"
                else "active_reprimands"
            )

            db.execute(
                "INSERT OR IGNORE INTO people(user_id) VALUES(?)",
                (str(target_id),)
            )

            db.execute(
                f"UPDATE people SET {column}={column}+1 WHERE user_id=?",
                (str(target_id),)
            )

            row = db.execute(
                f"SELECT {column} FROM people WHERE user_id=?",
                (str(target_id),)
            ).fetchone()

            return penalty_id, int(row[column])

    def convert_two_warnings_to_reprimand(
        self, target_id, issuer_id, reason, message_id=""
    ):
        """Атомарно снимает два старых предупреждения и выдаёт один выговор."""
        issued = now()
        expires = issued + timedelta(days=REPRIMAND_DAYS)

        with self.connect() as db:
            rows = db.execute(
                """
                SELECT * FROM penalties
                WHERE target_id=? AND kind='warn' AND active=1
                ORDER BY issued_at, id
                LIMIT 2
                """,
                (str(target_id),)
            ).fetchall()

            if len(rows) < 2:
                return None

            removed = [dict(row) for row in rows]
            removed_ids = [int(row["id"]) for row in rows]
            placeholders = ",".join("?" for _ in removed_ids)

            db.execute(
                f"UPDATE penalties SET active=0, finish_status='converted', failure_details='' WHERE id IN ({placeholders})",
                tuple(removed_ids)
            )
            db.execute(
                """
                UPDATE people
                SET active_warns=MAX(0, active_warns-?)
                WHERE user_id=?
                """,
                (len(removed_ids), str(target_id))
            )

            db.execute(
                "INSERT OR IGNORE INTO people(user_id) VALUES(?)",
                (str(target_id),)
            )
            cursor = db.execute(
                """
                INSERT INTO penalties (
                    target_id, kind, reason, issuer_id, issued_at, expires_at,
                    active, source_message_id
                ) VALUES (?, 'reprimand', ?, ?, ?, ?, 1, ?)
                """,
                (
                    str(target_id), str(reason), str(issuer_id),
                    issued.isoformat(), expires.isoformat(), str(message_id)
                )
            )
            reprimand_id = int(cursor.lastrowid)
            db.execute(
                "UPDATE people SET active_reprimands=active_reprimands+1 WHERE user_id=?",
                (str(target_id),)
            )
            count_row = db.execute(
                "SELECT active_reprimands FROM people WHERE user_id=?",
                (str(target_id),)
            ).fetchone()

            return {
                "penalty_id": reprimand_id,
                "count": int(count_row["active_reprimands"]),
                "removed": removed,
            }

    def active_penalties(self, target_id, kind=None):

        with self.connect() as db:

            if kind:
                rows = db.execute("""
                    SELECT * FROM penalties
                    WHERE target_id=? AND kind=? AND active=1
                    ORDER BY issued_at
                """, (str(target_id), kind)).fetchall()

            else:
                rows = db.execute("""
                    SELECT * FROM penalties
                    WHERE target_id=? AND active=1
                    ORDER BY issued_at
                """, (str(target_id),)).fetchall()

            return [dict(row) for row in rows]

    def deactivate_penalty(self, penalty_id, finish_status="admin_removed"):
        """Однократно закрывает наказание и сохраняет причину завершения."""
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM penalties WHERE id=? AND active=1",
                (int(penalty_id),)
            ).fetchone()
            if not row:
                return None

            cursor = db.execute(
                """
                UPDATE penalties
                SET active=0, finish_status=?, failure_details=''
                WHERE id=? AND active=1
                """,
                (str(finish_status), int(penalty_id))
            )
            if cursor.rowcount != 1:
                return None

            column = (
                "active_warns"
                if row["kind"] == "warn"
                else "active_reprimands"
            )
            db.execute(
                f"""
                UPDATE people
                SET {column}=MAX(0, {column}-1)
                WHERE user_id=?
                """,
                (row["target_id"],)
            )
            result = dict(row)
            result["finish_status"] = str(finish_status)
            result["failure_details"] = ""
            return result

    def mark_penalty_expiry_error(self, penalty_id, details):
        """Оставляет наказание активным для повторной попытки и фиксирует ошибку."""
        with self.connect() as db:
            db.execute(
                """
                UPDATE penalties
                SET finish_status='error', failure_details=?
                WHERE id=? AND active=1
                """,
                (str(details)[:3000], int(penalty_id))
            )

    def penalty_by_id(self, penalty_id):
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM penalties WHERE id=?",
                (int(penalty_id),)
            ).fetchone()
            return dict(row) if row else None

    def claim_tech_notification_attempt(self, penalty_id):
        """Атомарно разрешает только одну отправку ЛС на одно наказание.

        Условный UPDATE защищает от повторного уведомления, даже если два
        фоновых цикла проверки истечения случайно выполняются одновременно.
        """
        with self.connect() as db:
            cursor = db.execute(
                """
                UPDATE penalties
                SET tech_notification_attempt_at=?
                WHERE id=? AND active=1
                  AND COALESCE(tech_notification_attempt_at, '')=''
                """,
                (now().isoformat(), int(penalty_id))
            )
            return cursor.rowcount == 1

    def mark_tech_notification_attempt(self, penalty_id):
        # Обратная совместимость для старых участков проекта.
        return self.claim_tech_notification_attempt(penalty_id)

    def mark_tech_notified(self, penalty_id):
        with self.connect() as db:
            db.execute(
                "UPDATE penalties SET tech_notified_at=? WHERE id=?",
                (now().isoformat(), int(penalty_id))
            )

    def remove_oldest_penalty(self, target_id, kind):

        rows = self.active_penalties(target_id, kind)

        if not rows:
            return None

        return self.deactivate_penalty(rows[0]["id"], finish_status="admin_removed")

    def expired_penalties(self):

        with self.connect() as db:
            rows = db.execute("""
                SELECT * FROM penalties
                WHERE active=1 AND expires_at<=?
                ORDER BY expires_at
            """, (now().isoformat(),)).fetchall()

            return [dict(row) for row in rows]

    def amnesty(self, target_id):

        rows = self.active_penalties(target_id)

        removed = []

        for row in rows:
            result = self.deactivate_penalty(row["id"], finish_status="admin_removed")
            if result:
                removed.append(result)

        return removed

    # --------------------------------------------------------
    # ИСТОРИЯ
    # --------------------------------------------------------

    def add_history(self, user_id, name, entry):

        with self.connect() as db:
            db.execute("""
                INSERT INTO history(user_id,name,entry,created_at)
                VALUES(?,?,?,?)
            """, (
                str(user_id),
                str(name),
                str(entry),
                now().isoformat()
            ))

    def get_history(self, user_id):

        with self.connect() as db:
            rows = db.execute("""
                SELECT * FROM history
                WHERE user_id=?
                ORDER BY id
            """, (str(user_id),)).fetchall()

            return [dict(row) for row in rows]

    def get_unarchived_history(self, user_id):

        with self.connect() as db:
            rows = db.execute("""
                SELECT * FROM history
                WHERE user_id=? AND archived=0
                ORDER BY id
            """, (str(user_id),)).fetchall()

            return [dict(row) for row in rows]

    def archive_history(self, ids):

        if not ids:
            return

        with self.connect() as db:

            placeholders = ",".join("?" for _ in ids)

            db.execute(
                f"UPDATE history SET archived=1 WHERE id IN ({placeholders})",
                tuple(ids)
            )

    # --------------------------------------------------------
    # ИСТОРИЯ ДЕЙСТВИЙ
    # --------------------------------------------------------

    def add_action(
        self,
        target_id,
        actor_id,
        action,
        reason="",
        message_id="",
        penalty_id=0,
        penalty_mode=""
    ):

        with self.connect() as db:

            db.execute("""
                INSERT INTO actions (
                    message_id,target_id,actor_id,
                    action,reason,created_at,
                    penalty_id,penalty_mode
                )
                VALUES(?,?,?,?,?,?,?,?)
            """, (
                str(message_id),
                str(target_id),
                str(actor_id),
                action,
                reason,
                now().isoformat(),
                int(penalty_id or 0),
                penalty_mode
            ))

    def has_manual_sheet_event(self, penalty_id):
        """Защита от повторной записи одного ручного снятия в журнал."""
        with self.connect() as db:
            row = db.execute(
                """SELECT 1 FROM actions
                   WHERE penalty_id=? AND penalty_mode='manual_sheet'
                   LIMIT 1""",
                (int(penalty_id),)
            ).fetchone()
            return row is not None

    def actions_for_message(self, message_id):

        with self.connect() as db:
            rows = db.execute("""
                SELECT * FROM actions
                WHERE message_id=? AND reversed=0
                ORDER BY id DESC
            """, (str(message_id),)).fetchall()

            return [dict(row) for row in rows]

    def reverse_message(self, message_id):

        events = self.actions_for_message(message_id)

        for event in events:

            penalty_id = event["penalty_id"]
            mode = event["penalty_mode"]

            if penalty_id and mode == "issued":
                self.deactivate_penalty(penalty_id, finish_status="reversed")

            elif penalty_id and mode == "removed":

                with self.connect() as db:

                    penalty = db.execute(
                        "SELECT * FROM penalties WHERE id=?",
                        (penalty_id,)
                    ).fetchone()

                    if penalty and not penalty["active"]:
                        if parse_time(penalty["expires_at"]) > now():

                            db.execute(
                                "UPDATE penalties SET active=1, finish_status='', failure_details='' WHERE id=?",
                                (penalty_id,)
                            )

                            column = (
                                "active_warns"
                                if penalty["kind"] == "warn"
                                else "active_reprimands"
                            )

                            db.execute(
                                f"""
                                UPDATE people
                                SET {column}={column}+1
                                WHERE user_id=?
                                """,
                                (penalty["target_id"],)
                            )

            with self.connect() as db:
                db.execute(
                    "UPDATE actions SET reversed=1 WHERE id=?",
                    (event["id"],)
                )

        return events

    # --------------------------------------------------------
    # СООБЩЕНИЯ
    # --------------------------------------------------------

    def get_message_hash(self, message_id):

        with self.connect() as db:
            row = db.execute(
                "SELECT content_hash FROM messages WHERE message_id=?",
                (str(message_id),)
            ).fetchone()

            return row["content_hash"] if row else None

    def set_message_hash(self, message_id, content_hash):

        with self.connect() as db:
            db.execute("""
                INSERT OR REPLACE INTO messages
                VALUES(?,?)
            """, (str(message_id), content_hash))

    def delete_message_hash(self, message_id):

        with self.connect() as db:
            db.execute(
                "DELETE FROM messages WHERE message_id=?",
                (str(message_id),)
            )

    # --------------------------------------------------------
    # НЕРАСПОЗНАННЫЕ СООБЩЕНИЯ
    # --------------------------------------------------------

    def add_unrecognized(self, message):

        with self.connect() as connection:
            cursor = connection.execute("""
                INSERT INTO unrecognized (
                    message_id,author_id,content,link,created_at
                )
                VALUES(?,?,?,?,?)
            """, (
                str(message.id),
                str(message.author.id),
                message.content,
                message.jump_url,
                now().isoformat()
            ))
            return int(cursor.lastrowid)

    def get_unrecognized(self):

        with self.connect() as db:
            rows = db.execute("""
                SELECT * FROM unrecognized
                WHERE resolved=0
                ORDER BY id DESC LIMIT 100
            """).fetchall()

            return [dict(row) for row in rows]

    def resolve_unrecognized(self, row_id):

        with self.connect() as db:
            db.execute(
                "UPDATE unrecognized SET resolved=1 WHERE id=?",
                (int(row_id),)
            )

    # --------------------------------------------------------
    # СТАТИСТИКА
    # --------------------------------------------------------

    def all_people(self):

        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM people"
            ).fetchall()

            return [dict(row) for row in rows]

    def daily_actions(self):

        with self.connect() as db:
            rows = db.execute("""
                SELECT
                    substr(created_at,1,10) AS day,
                    action,
                    COUNT(*) AS amount
                FROM actions
                WHERE reversed=0
                GROUP BY day,action
                ORDER BY day
            """).fetchall()

            return [dict(row) for row in rows]


db = Database()


# ============================================================
# 4. GOOGLE SHEETS
# ============================================================

class Journal:

    def __init__(self):
        # Сохраняем исходную инициализацию gspread, а отдельные credentials
        # используем только для Drive API (права файла и ProtectedRange).
        self.gc = gspread.service_account(
            filename=CREDS_FILE,
            http_client=gspread.BackOffHTTPClient
        )
        self.credentials = Credentials.from_service_account_file(
            str(CREDS_FILE),
            scopes=[
                "https://www.googleapis.com/auth/spreadsheets",
                "https://www.googleapis.com/auth/drive"
            ]
        )
        self.drive_session = AuthorizedSession(self.credentials)

        self.sh = None
        self.sheets = {}
        self.lock = threading.RLock()
        self._values_cache = {}
        self._values_cache_ttl = 15
        self._summary_last_refresh = 0.0

    def _read_values(self, title, force=False):
        """Короткий кэш чтения листов: защищает общую квоту Google Sheets."""
        with self.lock:
            now_mono = time.monotonic()
            cached = self._values_cache.get(title)
            if not force and cached and now_mono - cached[0] < self._values_cache_ttl:
                return [list(row) for row in cached[1]]
            ws = self.sheets[title]
            try:
                values = ws.get_all_values()
                self._values_cache[title] = (now_mono, values)
                return [list(row) for row in values]
            except Exception:
                if cached:
                    log.warning("Sheets read failed for %s; using cached snapshot", title, exc_info=True)
                    return [list(row) for row in cached[1]]
                raise

    def _invalidate_values(self, *titles):
        for title in titles:
            self._values_cache.pop(title, None)

    def _find_rows(self, title, value, column):
        """Ищет совпадения по уже загруженному снимку, не вызывая Worksheet.findall."""
        needle = str(value)
        rows = self._read_values(title)
        found = []
        for row_number, row in enumerate(rows[1:], start=2):
            if len(row) >= column and str(row[column - 1]).strip() == needle:
                found.append(row_number)
        return found

    def open(self):

        sheet_id = SPREADSHEET_ID

        if not sheet_id and os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, encoding="utf-8") as file:
                    sheet_id = json.load(file).get("id", "")
            except Exception:
                pass

        if sheet_id:
            try:
                self.sh = self.gc.open_by_key(sheet_id)
                return
            except gspread.SpreadsheetNotFound:
                pass

        try:
            self.sh = self.gc.open(SPREADSHEET_NAME)
            return
        except gspread.SpreadsheetNotFound:
            pass

        with open(CREDS_FILE, encoding="utf-8") as file:
            email = json.load(file).get("client_email", "?")

        raise RuntimeError(
            "Создай Google-таблицу и открой сервисному аккаунту "
            f"доступ редактора: {email}"
        )

    def get_sheet(self, title, rows=3000, cols=20):

        try:
            return self.sh.worksheet(title)
        except gspread.WorksheetNotFound:
            return self.sh.add_worksheet(
                title=title,
                rows=rows,
                cols=cols
            )

    def format_sheet(self, ws, headers, color, widths):

        # Старые версии сайта записывали лист «Логи» в порядке
        # A=имя, B=Discord ID, C=история. Бот использует B=история, C=ID.
        # При обнаружении старой схемы переставляем данные, а не только заголовки.
        if headers == LOG_HEADERS:
            existing_values = ws.get_all_values()
            if existing_values and existing_values[0][:3] == ["Имя / тег", "Discord ID", "История действий"]:
                migrated = [headers]
                for old_row in existing_values[1:]:
                    padded = old_row + [""] * max(0, 3 - len(old_row))
                    migrated.append([padded[0], padded[2], padded[1]])
                end_row = max(1, len(migrated))
                ws.update(
                    range_name=f"A1:C{end_row}",
                    values=migrated,
                    value_input_option="RAW"
                )
            elif not existing_values or existing_values[0] != headers:
                ws.update(range_name="A1", values=[headers], value_input_option="RAW")
        elif ws.row_values(1) != headers:
            ws.update(
                range_name="A1",
                values=[headers]
            )

        requests = [
            {
                "repeatCell": {
                    "range": {
                        "sheetId": ws.id,
                        "startRowIndex": 0,
                        "endRowIndex": 1,
                        "startColumnIndex": 0,
                        "endColumnIndex": len(headers)
                    },
                    "cell": {
                        "userEnteredFormat": {
                            "backgroundColor": rgb(color),
                            "horizontalAlignment": "CENTER",
                            "verticalAlignment": "MIDDLE",
                            "textFormat": {
                                "bold": True,
                                "fontSize": 10,
                                "foregroundColor": rgb("FFFFFF")
                            }
                        }
                    },
                    "fields": "userEnteredFormat"
                }
            },
            {
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": ws.id,
                        "gridProperties": {
                            "frozenRowCount": 1
                        },
                        "tabColor": rgb(color)
                    },
                    "fields": "gridProperties.frozenRowCount,tabColor"
                }
            }
        ]

        for i, width in enumerate(widths):
            requests.append({
                "updateDimensionProperties": {
                    "range": {
                        "sheetId": ws.id,
                        "dimension": "COLUMNS",
                        "startIndex": i,
                        "endIndex": i + 1
                    },
                    "properties": {"pixelSize": width},
                    "fields": "pixelSize"
                }
            })

        self.sh.batch_update({"requests": requests})

    def format_all_sheets(self):
        """Единое оформление заголовков всех листов без изменения их данных."""
        palette = {
            WORKSHEET: "1F3864", SUMMARY: "274E13", LOGS: "674EA7",
            STATS: "38761D", SYSTEM_LOGS: "783F04", COMPOSITION: "0B5394",
            RATING: "BF9000", GRAPHS: "45818E", ACTIVE_PENALTIES: "990000",
            ARCHIVE: "666666", UNRECOGNIZED: "CC0000", LEAVE_REQUESTS: "3D85C6",
            ADMIN_APPLICATIONS: "1155CC", VERBAL_WARNINGS: "B45F06",
            ACCESS_SHEET: "351C75"
        }
        requests = []
        for title, ws in self.sheets.items():
            color = palette.get(title, "1F3864")
            end_column = max(1, min(int(getattr(ws, "col_count", 20) or 20), 30))
            requests.append({
                "repeatCell": {
                    "range": {
                        "sheetId": ws.id,
                        "startRowIndex": 0,
                        "endRowIndex": 1,
                        "startColumnIndex": 0,
                        "endColumnIndex": end_column
                    },
                    "cell": {
                        "userEnteredFormat": {
                            "backgroundColor": rgb(color),
                            "horizontalAlignment": "CENTER",
                            "verticalAlignment": "MIDDLE",
                            "wrapStrategy": "WRAP",
                            "textFormat": {
                                "bold": True,
                                "fontSize": 10,
                                "foregroundColor": rgb("FFFFFF")
                            }
                        }
                    },
                    "fields": "userEnteredFormat"
                }
            })
            requests.append({
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": ws.id,
                        "gridProperties": {"frozenRowCount": 1},
                        "tabColor": rgb(color)
                    },
                    "fields": "gridProperties.frozenRowCount,tabColor"
                }
            })
            requests.append({
                "repeatCell": {
                    "range": {
                        "sheetId": ws.id,
                        "startRowIndex": 1,
                        "endRowIndex": max(1, min(int(getattr(ws, "row_count", 5000) or 5000), 5000)),
                        "startColumnIndex": 0,
                        "endColumnIndex": end_column
                    },
                    "cell": {
                        "userEnteredFormat": {
                            "verticalAlignment": "MIDDLE",
                            "wrapStrategy": "WRAP"
                        }
                    },
                    "fields": "userEnteredFormat.verticalAlignment,userEnteredFormat.wrapStrategy"
                }
            })

        # У реестра наказаний длинные текстовые поля и временные метки.
        active_ws = self.sheets.get(ACTIVE_PENALTIES)
        if active_ws is not None:
            active_widths = [85, 155, 175, 145, 300, 175, 165, 165, 115, 165, 115]
            for index, width in enumerate(active_widths):
                requests.append({
                    "updateDimensionProperties": {
                        "range": {
                            "sheetId": active_ws.id,
                            "dimension": "COLUMNS",
                            "startIndex": index,
                            "endIndex": index + 1
                        },
                        "properties": {"pixelSize": width},
                        "fields": "pixelSize"
                    }
                })

        access_ws = self.sheets.get(ACCESS_SHEET)
        if access_ws is not None:
            access_widths = [280, 130, 130, 160, 280, 180, 175]
            for index, width in enumerate(access_widths):
                requests.append({
                    "updateDimensionProperties": {
                        "range": {
                            "sheetId": access_ws.id,
                            "dimension": "COLUMNS",
                            "startIndex": index,
                            "endIndex": index + 1
                        },
                        "properties": {"pixelSize": width},
                        "fields": "pixelSize"
                    }
                })
        if requests:
            self.sh.batch_update({"requests": requests})

    def setup(self):

        self.open()

        with open(STATE_FILE, "w", encoding="utf-8") as file:
            json.dump({"id": self.sh.id}, file)

        configs = {
            WORKSHEET: (HEADERS, "1F3864", [90, 70, 170, 170, 230, 300, 100, 100, 160, 170, 260, 110]),
            LOGS: (LOG_HEADERS, "674EA7", [180, 650, 170]),
            STATS: (STATS_HEADERS, "38761D", [170, 160, 190, 100, 100, 150, 140, 110, 110, 110, 100, 160, 170, 130, 130, 120]),
            SYSTEM_LOGS: (SYSTEM_HEADERS, "783F04", [170, 100, 250, 600]),
        }

        for title, (headers, color, widths) in configs.items():

            ws = self.get_sheet(title)
            self.sheets[title] = ws

            self.format_sheet(
                ws,
                headers,
                color,
                widths
            )

        extra_sheets = {
            SUMMARY: 8,
            COMPOSITION: 5,
            RATING: 6,
            GRAPHS: 10,
            ACTIVE_PENALTIES: 11,
            ARCHIVE: 4,
            UNRECOGNIZED: 6,
            LEAVE_REQUESTS: 10,
            ADMIN_APPLICATIONS: 10,
            VERBAL_WARNINGS: 8,
            ACCESS_SHEET: 7,
        }

        for title, cols in extra_sheets.items():
            self.sheets[title] = self.get_sheet(
                title,
                rows=5000,
                cols=cols
            )
            if title == ACTIVE_PENALTIES:
                active_ws = self.sheets[title]
                if active_ws.col_count < 11 or active_ws.row_count < 5000:
                    active_ws.resize(
                        rows=max(int(active_ws.row_count), 5000),
                        cols=max(int(active_ws.col_count), 11)
                    )

        self.sheets[ARCHIVE].update(
            range_name="A1:D1",
            values=[["Имя", "Discord ID", "Дата", "Запись"]]
        )

        self.sheets[UNRECOGNIZED].update(
            range_name="A1:F1",
            values=[[
                "ID ошибки",
                "ID сообщения",
                "Автор",
                "Текст",
                "Ссылка",
                "Дата"
            ]]
        )

        self.sheets[COMPOSITION].update(
            range_name="A1:B1",
            values=[["Должность", "Количество"]]
        )

        self.sheets[RATING].update(
            range_name="A1:F1",
            values=[[
                "Место",
                "Ник",
                "Discord ID",
                "Сообщения",
                "Должность",
                "Последняя активность"
            ]]
        )

        self.sheets[GRAPHS].update(
            range_name="A1:E1",
            values=[[
                "Дата",
                "Выговоры",
                "Предупреждения",
                "Назначения",
                "Снятия"
            ]]
        )

        sheet_headers = {
            LEAVE_REQUESTS: [
                "ID заявки", "Discord ID", "Discord", "До какого числа",
                "Причина", "Дата подачи", "Статус", "Рассмотрел",
                "Дата решения", "Причина отказа"
            ],
            ADMIN_APPLICATIONS: [
                "ID сообщения", "Discord ID", "Discord", "Текст заявки",
                "Ссылка", "Дата подачи", "Статус", "Рассмотрел",
                "Дата решения", "Причина отказа"
            ],
            VERBAL_WARNINGS: [
                "ID", "Discord ID", "Ник", "Кто выдал", "ID выдавшего",
                "Причина", "Дата", "Источник"
            ],
        }
        for sheet_name, headers in sheet_headers.items():
            ws = self.sheets[sheet_name]
            if not ws.row_values(1):
                ws.update(range_name="A1", values=[headers], value_input_option="RAW")

        self.format_all_sheets()
        self.refresh_summary(force=True)
        self.refresh_active_penalties()
        try:
            self.sync_spreadsheet_edit_access()
        except Exception:
            # Не останавливаем Discord-бота, если Drive API временно недоступен.
            log.exception("Не удалось обновить лист доступа к таблице")

        return self.sh.url

    # --------------------------------------------------------
    # ЖУРНАЛ
    # --------------------------------------------------------

    def add_action(self, row):

        ws = self.sheets[WORKSHEET]

        with self.lock:
            snapshot = self._read_values(WORKSHEET)
            row_number = len(snapshot) + 1

            ws.append_row(
                row,
                value_input_option="RAW"
            )
            snapshot.append([str(value) for value in row])
            self._values_cache[WORKSHEET] = (time.monotonic(), snapshot)

            color = ACTION_COLORS.get(
                row[4],
                "FFFFFF"
            )

            self.sh.batch_update({"requests": [{
                "repeatCell": {
                    "range": {
                        "sheetId": ws.id,
                        "startRowIndex": row_number - 1,
                        "endRowIndex": row_number,
                        "startColumnIndex": 0,
                        "endColumnIndex": len(HEADERS)
                    },
                    "cell": {
                        "userEnteredFormat": {
                            "backgroundColor": rgb(color),
                            "verticalAlignment": "MIDDLE",
                            "wrapStrategy": "WRAP"
                        }
                    },
                    "fields": "userEnteredFormat"
                }
            }]})

        self.refresh_summary()

    def remove_message(self, message_id):

        ws = self.sheets[WORKSHEET]

        rows = self._find_rows(WORKSHEET, message_id, 10)
        for row_number in sorted(rows, reverse=True):
            if row_number > 1:
                ws.delete_rows(row_number)
        if rows:
            cached = self._values_cache.get(WORKSHEET)
            if cached:
                removed = set(rows)
                updated = [
                    list(row) for row_number, row in enumerate(cached[1], start=1)
                    if row_number not in removed
                ]
                self._values_cache[WORKSHEET] = (time.monotonic(), updated)
        self.refresh_summary()

    # --------------------------------------------------------
    # СВОДКА БЕЗ QUERY
    # --------------------------------------------------------

    def refresh_summary(self, force=False):

        # Сводка не должна перечитывать весь журнал после каждого события.
        now_mono = time.monotonic()
        if not force and now_mono - self._summary_last_refresh < 30:
            return
        ws = self.sheets[WORKSHEET]
        summary = self.sheets[SUMMARY]

        actions = Counter()
        people = Counter()

        for row in self._read_values(WORKSHEET)[1:]:

            if len(row) < 5:
                continue

            if row[4]:
                actions[row[4]] += 1

            if row[2]:
                people[row[2]] += 1

        summary.batch_clear([
            "A1:B1000",
            "D1:E1000"
        ])

        action_data = [
            ["Сводка по действиям"],
            ["Действие", "Количество"]
        ]

        action_data.extend([
            [name, count]
            for name, count in actions.most_common()
        ])

        people_data = [
            ["Сводка по людям"],
            ["Ник", "Записей"]
        ]

        people_data.extend([
            [name, count]
            for name, count in people.most_common()
        ])

        summary.update(
            range_name="A1",
            values=action_data
        )

        summary.update(
            range_name="D1",
            values=people_data
        )
        self._summary_last_refresh = now_mono

    # --------------------------------------------------------
    # ЛОГИ: ОДИН ЧЕЛОВЕК = ОДНА СТРОКА
    # --------------------------------------------------------

    def sync_person_log(self, user_id):

        ws = self.sheets[LOGS]

        entries = db.get_unarchived_history(user_id)

        if not entries:
            return

        name = entries[-1]["name"]

        text = "\n".join(
            row["entry"]
            for row in entries
        )

        # Перенос старой истории в архив.
        if len(text) > MAX_HISTORY_CELL:

            archive = []
            remaining = []

            current_length = len(text)

            for item in entries:

                if current_length > MAX_HISTORY_CELL - 5000:
                    archive.append(item)
                    current_length -= len(item["entry"]) + 1
                else:
                    remaining.append(item)

            if archive:

                archive_ws = self.sheets[ARCHIVE]

                archive_ws.append_rows(
                    [[
                        item["name"],
                        str(user_id),
                        item["created_at"],
                        item["entry"]
                    ] for item in archive],
                    value_input_option="RAW"
                )

                db.archive_history(
                    [item["id"] for item in archive]
                )

                entries = remaining

                text = "\n".join(
                    item["entry"]
                    for item in entries
                )

        existing_rows = self._find_rows(LOGS, user_id, 3)
        values = [[name, text, str(user_id)]]
        if existing_rows:
            row = existing_rows[0]
        else:
            row = len(self._read_values(LOGS)) + 1

        ws.update(
            range_name=f"A{row}:C{row}",
            values=values,
            value_input_option="RAW"
        )
        cached = self._values_cache.get(LOGS)
        if cached:
            snapshot = [list(item) for item in cached[1]]
            while len(snapshot) < row:
                snapshot.append([])
            snapshot[row - 1] = [name, text, str(user_id)]
            self._values_cache[LOGS] = (time.monotonic(), snapshot)

    # --------------------------------------------------------
    # ЗАЯВКИ И УСТНЫЕ ПРЕДУПРЕЖДЕНИЯ
    # --------------------------------------------------------

    def add_leave_request(self, values):
        with self.lock:
            self.sheets[LEAVE_REQUESTS].append_row(
                values, value_input_option="RAW"
            )
            cached = self._values_cache.get(LEAVE_REQUESTS)
            if cached:
                snapshot = [list(item) for item in cached[1]]
                snapshot.append([str(value) for value in values])
                self._values_cache[LEAVE_REQUESTS] = (time.monotonic(), snapshot)

    def add_admin_application(self, message):
        ws = self.sheets[ADMIN_APPLICATIONS]
        attachments = getattr(message, "attachments", [])
        content = (message.content or "[Заявка без текста]") + (
            "\\n\\nВложения: " + ", ".join(item.url for item in attachments)
            if attachments else ""
        )
        row = [
            str(message.id),
            str(message.author.id),
            str(message.author),
            content[:45000],
            str(message.jump_url),
            message.created_at.astimezone(TZ).strftime("%d.%m.%Y %H:%M:%S"),
            "Ожидает рассмотрения",
            "",
            "",
            ""
        ]
        with self.lock:
            if self._find_rows(ADMIN_APPLICATIONS, message.id, 1):
                return False
            ws.append_row(row, value_input_option="RAW")
            cached = self._values_cache.get(ADMIN_APPLICATIONS)
            if cached:
                snapshot = [list(item) for item in cached[1]]
                snapshot.append(row)
                self._values_cache[ADMIN_APPLICATIONS] = (time.monotonic(), snapshot)
        return True

    def add_verbal_warning(self, values):
        with self.lock:
            self.sheets[VERBAL_WARNINGS].append_row(
                values, value_input_option="RAW"
            )
            cached = self._values_cache.get(VERBAL_WARNINGS)
            if cached:
                snapshot = [list(item) for item in cached[1]]
                snapshot.append([str(value) for value in values])
                self._values_cache[VERBAL_WARNINGS] = (time.monotonic(), snapshot)

    # --------------------------------------------------------
    # СИСТЕМНЫЕ ЛОГИ
    # --------------------------------------------------------

    def add_system_log(self, level, event, details):

        self.sheets[SYSTEM_LOGS].append_row(
            [
                now_text(),
                level,
                event,
                str(details)[:4000]
            ],
            value_input_option="RAW"
        )

    # --------------------------------------------------------
    # СТАТИСТИКА
    # --------------------------------------------------------

    def upsert_stat(self, user_id, values):

        ws = self.sheets[STATS]
        snapshot = self._read_values(STATS)
        existing_rows = [
            row_number
            for row_number, row in enumerate(snapshot[1:], start=2)
            if len(row) >= 2 and str(row[1]).strip() == str(user_id)
        ]
        row = existing_rows[0] if existing_rows else len(snapshot) + 1

        ws.update(
            range_name=f"A{row}:P{row}",
            values=[values],
            value_input_option="RAW"
        )
        # Обновляем локальный снимок, чтобы массовая проверка состава
        # не выполняла отдельное чтение на каждого администратора.
        cached = self._values_cache.get(STATS)
        if cached:
            updated = [list(item) for item in cached[1]]
            while len(updated) < row:
                updated.append([])
            updated[row - 1] = [str(value) for value in values]
            self._values_cache[STATS] = (time.monotonic(), updated)

    def remove_stat(self, user_id):

        ws = self.sheets[STATS]
        snapshot = self._read_values(STATS)
        rows = [
            row_number
            for row_number, row in enumerate(snapshot[1:], start=2)
            if len(row) >= 2 and str(row[1]).strip() == str(user_id)
        ]

        for row_number in sorted(rows, reverse=True):
            if row_number > 1:
                ws.delete_rows(row_number)

        if rows:
            cached = self._values_cache.get(STATS)
            if cached:
                removed = set(rows)
                updated = [
                    list(row) for row_number, row in enumerate(cached[1], start=1)
                    if row_number not in removed
                ]
                self._values_cache[STATS] = (time.monotonic(), updated)

    def sync_manual_penalty_checkboxes(self):
        """Импортирует вручную установленные в Google Sheets флажки в SQLite.

        Колонки I и J завершают наказание. Колонка K фиксирует ошибку,
        но не выключает повторные попытки автоматического снятия.
        """
        ws = self.sheets.get(ACTIVE_PENALTIES)
        if ws is None:
            return 0

        try:
            values = ws.get_all_values()
        except Exception:
            log.exception("Не удалось прочитать ручные отметки реестра наказаний")
            return 0

        def checked(value):
            if isinstance(value, bool):
                return value
            return str(value or "").strip().lower() in {
                "true", "1", "yes", "да", "✓", "✔", "☑", "checked"
            }

        changed = 0
        with self.lock:
            for raw_sheet_row in values[1:]:
                # Google Sheets trims trailing empty cells in get_all_values().
                # Therefore a checked I or J cell with an empty K can arrive as
                # a 9- or 10-item list. Pad it before reading all three flags;
                # otherwise the next refresh would incorrectly reset the mark.
                sheet_row = list(raw_sheet_row[:11])
                if len(sheet_row) < 11:
                    sheet_row.extend([""] * (11 - len(sheet_row)))
                try:
                    penalty_id = int(str(sheet_row[0]).strip())
                except (TypeError, ValueError):
                    continue

                expired_checked = checked(sheet_row[8])
                admin_checked = checked(sheet_row[9])
                error_checked = checked(sheet_row[10])
                if not (expired_checked or admin_checked or error_checked):
                    continue

                penalty = db.penalty_by_id(penalty_id)
                if not penalty:
                    continue

                # Завершающие отметки имеют приоритет над отметкой ошибки.
                if penalty.get("active") and (admin_checked or expired_checked):
                    finish_status = "admin_removed" if admin_checked else "expired"
                    removed = db.deactivate_penalty(
                        penalty_id, finish_status=finish_status
                    )
                    if not removed:
                        continue

                    # Один ID наказания может попасть в ручную обработку повторно
                    # (например, при параллельной работе процессов или восстановлении
                    # состояния из старого снимка). Не создаём повторные строки журнала.
                    if db.has_manual_sheet_event(penalty_id):
                        continue

                    target_id = str(removed["target_id"])
                    person = db.person(target_id)
                    name = person.get("name") or target_id
                    is_reprimand = removed.get("kind") == "reprimand"
                    action = "Снят выговор" if is_reprimand else "Снято предупреждение"
                    reason = (
                        "Отмечено вручную: снято администратором в Google Sheets"
                        if admin_checked else
                        "Отмечено вручную: срок истёк в Google Sheets"
                    )
                    db.add_history(
                        target_id, name,
                        f"[{now_text()}] {action} — {reason}; наказание №{penalty_id}"
                    )
                    db.add_action(
                        target_id, 0, action, reason,
                        "", penalty_id, "manual_sheet"
                    )

                    current = now()
                    person_after = db.person(target_id)
                    journal_row = [
                        current.strftime("%d.%m.%Y"),
                        current.strftime("%H:%M"),
                        name,
                        target_id,
                        action,
                        reason,
                        str(person_after.get("active_warns", 0)),
                        str(person_after.get("active_reprimands", 0)),
                        "Google Sheets",
                        "",
                        "",
                        str(penalty_id)
                    ]
                    # Записи выполняются синхронно в текущей фоновой задаче,
                    # чтобы ручная отметка не потерялась при перерисовке листа.
                    try:
                        self.add_action(journal_row)
                    except Exception:
                        log.exception(
                            "Не удалось записать ручное снятие наказания №%s в журнал Sheets",
                            penalty_id
                        )
                    try:
                        self.sync_person_log(target_id)
                    except Exception:
                        log.exception(
                            "Не удалось обновить историю после ручного снятия наказания №%s",
                            penalty_id
                        )
                    changed += 1
                    continue

                # Ручная отметка ошибки только фиксирует необходимость внимания.
                # Наказание остаётся активным: автоматические попытки снятия продолжаются.
                if penalty.get("active") and error_checked:
                    current_status = str(penalty.get("finish_status") or "")
                    if current_status != "error":
                        db.mark_penalty_expiry_error(
                            penalty_id,
                            "Ошибка отмечена вручную в реестре Google Sheets."
                        )
                        changed += 1

        return changed

    def refresh_active_penalties(self):
        """Обновляет постоянный реестр наказаний: новые записи находятся сверху."""
        # Сначала забираем ручные изменения пользователя, только затем
        # перерисовываем значения, иначе галочки могли бы затереться.
        self.sync_manual_penalty_checkboxes()
        ws = self.sheets[ACTIVE_PENALTIES]
        headers = [
            "Номер", "Discord ID", "Ник", "Наказание", "Причина",
            "Выдал", "Дата выдачи", "Конец срока", "Срок истёк",
            "Снят администратором", "Ошибка снятия"
        ]
        ws.update(
            range_name="A1:K1",
            values=[headers],
            value_input_option="RAW"
        )
        ws.batch_clear(["A2:K5000"])

        with db.connect() as connection:
            penalties = connection.execute("""
                SELECT p.*,
                       COALESCE(NULLIF(person.name, ''), p.target_id) AS target_name,
                       COALESCE(NULLIF(issuer_person.name, ''), p.issuer_id) AS issuer_name
                FROM penalties AS p
                LEFT JOIN people AS person ON person.user_id=p.target_id
                LEFT JOIN people AS issuer_person ON issuer_person.user_id=p.issuer_id
                ORDER BY p.issued_at DESC, p.id DESC
            """).fetchall()

        output = []
        for penalty in penalties:
            status = str(penalty["finish_status"] or "")
            issuer = str(penalty["issuer_name"] or penalty["issuer_id"] or "")

            try:
                issued_text = parse_time(penalty["issued_at"]).astimezone(TZ).strftime("%d.%m.%Y %H:%M:%S")
            except Exception:
                issued_text = str(penalty["issued_at"] or "")
            try:
                expires_text = parse_time(penalty["expires_at"]).astimezone(TZ).strftime("%d.%m.%Y %H:%M:%S")
            except Exception:
                expires_text = str(penalty["expires_at"] or "")

            output.append([
                int(penalty["id"]),
                str(penalty["target_id"]),
                str(penalty["target_name"] or penalty["target_id"]),
                "Выговор" if penalty["kind"] == "reprimand" else "Предупреждение",
                str(penalty["reason"] or ""),
                issuer,
                issued_text,
                expires_text,
                status == "expired",
                status == "admin_removed",
                status == "error" or bool(penalty["failure_details"])
            ])

        if output:
            ws.update(
                range_name=f"A2:K{len(output) + 1}",
                values=output,
                value_input_option="RAW"
            )

        # Колонки I:K — настоящие checkbox, а не текстовые TRUE/FALSE.
        self.sh.batch_update({"requests": [{
            "setDataValidation": {
                "range": {
                    "sheetId": ws.id,
                    "startRowIndex": 1,
                    "endRowIndex": max(5000, len(output) + 1),
                    "startColumnIndex": 8,
                    "endColumnIndex": 11
                },
                "rule": {
                    "condition": {"type": "BOOLEAN"},
                    "strict": True,
                    "showCustomUi": True
                }
            }
        }]})

        # Короткий срок жизни кэша сбрасывается после полной перезаписи реестра.
        self._invalidate_values(ACTIVE_PENALTIES)

    def refresh_composition(self, guild):

        ws = self.sheets[COMPOSITION]

        counts = Counter()

        for member in guild.members:
            for role in member.roles:
                if role.id in ADMIN_ROLE_IDS:
                    counts[role.name] += 1

        values = [
            ["Должность", "Количество"]
        ]

        values.extend([
            [name, count]
            for name, count in counts.most_common()
        ])

        ws.batch_clear(["A2:B5000"])
        ws.update(
            range_name="A1",
            values=values
        )

    def refresh_rating(self):

        ws = self.sheets[RATING]

        members = db.all_people()

        members.sort(
            key=lambda item: item["messages"],
            reverse=True
        )

        values = [
            [
                "Место", "Ник", "Discord ID",
                "Сообщения", "Должность",
                "Последняя активность"
            ]
        ]

        place = 1

        for person in members:

            values.append([
                place,
                person["name"],
                person["user_id"],
                person["messages"],
                person["position"],
                person["last_activity"]
            ])

            place += 1

        ws.batch_clear(["A2:F5000"])
        ws.update(
            range_name="A1",
            values=values,
            value_input_option="RAW"
        )

    def refresh_graphs(self):

        ws = self.sheets[GRAPHS]
        daily = db.daily_actions()

        grouped = defaultdict(Counter)

        for entry in daily:
            grouped[entry["day"]][entry["action"]] += entry["amount"]

        values = [
            ["Дата", "Выговоры", "Предупреждения", "Назначения", "Снятия"]
        ]

        for day in sorted(grouped):

            counts = grouped[day]

            values.append([
                day,
                counts["Выдан выговор"] + counts["Выдан выговор за 2 предупреждения"],
                counts["Выдано предупреждение"],
                counts["Назначен на пост администрации"],
                counts["Снят с поста администрации"]
            ])

        ws.batch_clear(["A2:E5000"])
        ws.update(
            range_name="A1",
            values=values
        )

    # --------------------------------------------------------
    # Нераспознанные сообщения
    # --------------------------------------------------------

    def add_unknown(self, error_id, message):

        self.sheets[UNRECOGNIZED].append_row(
            [
                error_id,
                str(message.id),
                str(message.author),
                message.content,
                message.jump_url,
                now_text()
            ],
            value_input_option="RAW"
        )

    # --------------------------------------------------------
    # ДОСТУПЫ И ПРАВА РЕДАКТИРОВАНИЯ
    # --------------------------------------------------------

    def _drive_json(self, method, url, **kwargs):
        response = self.drive_session.request(method, url, timeout=30, **kwargs)
        if not response.ok:
            raise RuntimeError(
                f"Google Drive API {method} {url} -> {response.status_code}: "
                f"{response.text[:1200]}"
            )
        if response.content:
            return response.json()
        return {}

    def _configure_penalty_checkbox_protection(self):
        """Полностью открывает лист «Активные наказания» для редакторов таблицы.

        Ранее здесь защищались A:H. В Google Sheets это приводило к сообщению
        «Защищено» у владельца/редакторов в зависимости от старых правил и
        наследованных защит. Пользователь просил ручной контроль статусов,
        поэтому на этом листе не оставляем ни одной защиты диапазона.
        Значения I:K бот считывает до обновления реестра и переносит в SQLite.
        """
        ws = self.sheets[ACTIVE_PENALTIES]
        spreadsheet_url = f"https://sheets.googleapis.com/v4/spreadsheets/{self.sh.id}"
        metadata = self._drive_json(
            "GET", spreadsheet_url,
            params={
                "fields": (
                    "sheets(properties(sheetId,title),"
                    "protectedRanges(protectedRangeId,description,range,unprotectedRanges,editors,warningOnly))"
                )
            }
        )

        existing_ranges = []
        for sheet in metadata.get("sheets", []):
            if int(sheet.get("properties", {}).get("sheetId", -1)) == int(ws.id):
                existing_ranges = sheet.get("protectedRanges", []) or []
                break

        requests = [
            {"deleteProtectedRange": {"protectedRangeId": item["protectedRangeId"]}}
            for item in existing_ranges
            if item.get("protectedRangeId") is not None
        ]
        if requests:
            self.sh.batch_update({"requests": requests})

        verified = self._drive_json(
            "GET", spreadsheet_url,
            params={
                "fields": (
                    "sheets(properties(sheetId,title),"
                    "protectedRanges(protectedRangeId,description,range))"
                )
            }
        )
        remaining = []
        for sheet in verified.get("sheets", []):
            if int(sheet.get("properties", {}).get("sheetId", -1)) == int(ws.id):
                remaining = sheet.get("protectedRanges", []) or []
                break

        if remaining:
            descriptions = [
                str(item.get("description") or item.get("protectedRangeId"))
                for item in remaining
            ]
            raise RuntimeError(
                "Не удалось снять защиту с листа «Активные наказания»: "
                + "; ".join(descriptions)
            )

        log.info(
            "Ручное редактирование реестра наказаний включено: на листе нет защищённых диапазонов; I:K считываются ботом"
        )

    def sync_spreadsheet_edit_access(self):
        """Синхронизирует ACL файла и ведёт отдельный лист со списком доступов.

        Прямые и унаследованные доступы пользователей, групп и домена с ролью
        reader/commenter повышаются до writer (для унаследованных создаётся
        прямое право на эту таблицу). Публичная ссылка не повышается автоматически,
        чтобы не открыть редактирование всем обладателям ссылки.
        """
        access_ws = self.sheets[ACCESS_SHEET]
        base_url = f"https://www.googleapis.com/drive/v3/files/{self.sh.id}/permissions"
        params = {
            "pageSize": 100,
            "supportsAllDrives": "true",
            "fields": "nextPageToken,permissions(id,type,emailAddress,domain,role,displayName,deleted,permissionDetails(inherited))"
        }
        permissions = []
        page_token = None
        while True:
            page_params = dict(params)
            if page_token:
                page_params["pageToken"] = page_token
            payload = self._drive_json("GET", base_url, params=page_params)
            permissions.extend(payload.get("permissions", []) or [])
            page_token = payload.get("nextPageToken")
            if not page_token:
                break

        checked_at = now_text()
        rows = []
        for permission in permissions:
            if permission.get("deleted"):
                continue
            permission_type = str(permission.get("type", "unknown"))
            role_before = str(permission.get("role", "unknown"))
            identity = (
                permission.get("emailAddress")
                or permission.get("domain")
                or permission.get("displayName")
                or ("Любой, у кого есть ссылка" if permission_type == "anyone" else "Неизвестный доступ")
            )
            details = permission.get("permissionDetails") or []
            # Если у записи есть хотя бы один прямой источник, её можно обновить.
            # Только полностью унаследованные права требуют отдельного разрешения на файл.
            inherited_only = bool(details) and all(item.get("inherited") for item in details)
            role_after = role_before
            result = "Уже может редактировать" if role_before in {"writer", "owner", "organizer", "fileOrganizer"} else "Только просмотр"

            if role_before in {"reader", "commenter"} and permission_type in {"user", "group", "domain"}:
                try:
                    if inherited_only:
                        # Для унаследованного доступа добавляем прямое право writer
                        # именно на эту таблицу, не меняя родительскую папку.
                        body = {"type": permission_type, "role": "writer"}
                        if permission_type in {"user", "group"}:
                            body["emailAddress"] = permission.get("emailAddress")
                        elif permission_type == "domain":
                            body["domain"] = permission.get("domain")
                        updated = self._drive_json(
                            "POST", base_url,
                            params={"supportsAllDrives": "true", "sendNotificationEmail": "false", "fields": "id,type,role"},
                            json=body
                        )
                        role_after = str(updated.get("role", "writer"))
                        result = "Редактирование разрешено прямым доступом к этой таблице"
                    else:
                        permission_id = permission.get("id")
                        if not permission_id:
                            raise RuntimeError("Google Drive не вернул ID разрешения")
                        updated = self._drive_json(
                            "PATCH", f"{base_url}/{permission_id}",
                            params={"supportsAllDrives": "true", "fields": "id,role"},
                            json={"role": "writer"}
                        )
                        role_after = str(updated.get("role", "writer"))
                        result = "Редактирование разрешено автоматически"
                except Exception as exc:
                    result = f"Не удалось повысить доступ: {str(exc)[:220]}"
            elif permission_type == "anyone" and role_before not in {"writer", "owner"}:
                result = "Публичная ссылка не повышена до редактора из соображений безопасности"

            rows.append([
                str(identity), permission_type, role_before, role_after,
                "Да" if role_after in {"writer", "owner", "organizer", "fileOrganizer"} else "Нет",
                result, checked_at
            ])

        headers = [
            "Аккаунт / группа", "Тип доступа", "Роль до проверки",
            "Текущая роль", "Может редактировать", "Результат", "Проверено"
        ]
        access_ws.update(range_name="A1:G1", values=[headers], value_input_option="RAW")
        access_ws.batch_clear(["A2:G1000"])
        if rows:
            access_ws.update(
                range_name=f"A2:G{len(rows) + 1}",
                values=rows,
                value_input_option="RAW"
            )
        self._invalidate_values(ACCESS_SHEET)

        # На листе наказаний изменять можно только три колонки чекбоксов I:K.
        self._configure_penalty_checkbox_protection()
        log.info(
            "Доступ к таблице синхронизирован: записей ACL=%s; лист чекбоксов открыт редакторам",
            len(rows)
        )
        return len(rows)

    def share(self, email, role):
        self.sh.share(
            email,
            perm_type="user",
            role=role
        )

    def revoke(self, email):
        self.sh.remove_permissions(email)

    def permissions(self):
        return [
            (
                item.get("emailAddress", "?"),
                item.get("role", "?")
            )
            for item in self.sh.list_permissions()
            if item.get("type") == "user"
        ]

    # --------------------------------------------------------
    # ЭКСПОРТ
    # --------------------------------------------------------

    def export_csv(self):

        EXPORT_DIR.mkdir(exist_ok=True)

        path = EXPORT_DIR / "statistika_administracii.csv"

        with open(path, "w", newline="", encoding="utf-8-sig") as file:

            writer = csv.writer(file, delimiter=";")

            writer.writerows(
                self.sheets[STATS].get_all_values()
            )

        return str(path)


journal = None


# ============================================================
# 5. ИСТОРИЯ И ЛОГИРОВАНИЕ
# ============================================================

_sheet_job_queue = asyncio.Queue()
_sheet_job_worker_task = None


def schedule_sheet_job(label, function, *args):
    """Ставит необязательную синхронизацию Google Sheets в фоновую очередь."""
    global _sheet_job_worker_task

    if journal is None:
        return False

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        log.warning("Не удалось поставить задачу Sheets вне event loop: %s", label)
        return False

    _sheet_job_queue.put_nowait((str(label), function, args))
    if _sheet_job_worker_task is None or _sheet_job_worker_task.done():
        _sheet_job_worker_task = loop.create_task(_sheet_jobs_worker())
    return True


async def _sheet_jobs_worker():
    """Один последовательный worker не перегружает Google Sheets параллельными запросами."""
    while True:
        label, function, args = await _sheet_job_queue.get()
        try:
            if journal is not None:
                await asyncio.to_thread(function, *args)
        except Exception:
            log.exception("Фоновая задача Google Sheets завершилась ошибкой: %s", label)
        finally:
            _sheet_job_queue.task_done()


async def person_log(user_id, name, action, details="", link=""):
    entry = f"[{now_text()}] {action}"

    if details:
        entry += f" — {details}"

    if link:
        entry += f" — {link}"

    # История фиксируется локально немедленно; таблица обновится в фоне.
    db.add_history(user_id, name, entry)
    if journal is not None:
        schedule_sheet_job("история сотрудника", journal.sync_person_log, user_id)


async def system_log(level, event, details):
    log.info("%s: %s", event, details)

    with db.connect() as connection:
        connection.execute(
            """
            INSERT INTO system_history(created_at,level,event,details)
            VALUES(?,?,?,?)
            """,
            (now().isoformat(), level, event, str(details))
        )

    # Системный лог тоже сначала надёжно попадает в SQLite.
    if journal is not None:
        schedule_sheet_job(
            "системный лог", journal.add_system_log, level, event, details
        )


# ============================================================
# 6. РОЛИ И СТАТИСТИКА
# ============================================================

def has_admin_role(member):

    return any(
        role.id in ADMIN_ROLE_IDS
        for role in member.roles
    )


def has_protected_role(member):

    return any(
        role.id in PROTECTED_ROLE_IDS
        for role in member.roles
    )


def member_has_role_id(member, role_id):
    return bool(role_id) and any(role.id == role_id for role in getattr(member, "roles", []))


def is_tech_developer(member):
    return member_has_role_id(member, TECH_DEVELOPER_ROLE_ID)


def is_owner(member):
    return member_has_role_id(member, OWNER_ROLE_ID)


def is_tester(member):
    return member_has_role_id(member, TESTER_ROLE_ID)


def can_punish_member(actor, target):
    """Проверяет иерархию: техразработчик > владелец > обычная администрация."""
    if actor is None:  # доверенная консольная команда
        return True, ""
    if actor.id == target.id:
        return False, "Нельзя выдать наказание самому себе."
    if is_tech_developer(actor):
        return True, ""
    if is_owner(actor):
        if is_tech_developer(target):
            return False, "Владелец не может наказывать техразработчика."
        if is_tester(target):
            return False, "Владелец не может наказывать тестера."
        return True, ""
    if is_tech_developer(target):
        return False, "Наказать техразработчика может только техразработчик."
    if is_owner(target):
        return False, "Наказать владельца может только техразработчик."
    if is_tester(target):
        return False, "Наказать тестера может только техразработчик."
    if has_protected_role(target):
        return False, "У участника защищённая роль."
    return True, ""


def get_position(member):

    roles = [
        role
        for role in member.roles
        if role.id in ADMIN_ROLE_IDS
    ]

    if not roles:
        return ""

    return max(
        roles,
        key=lambda role: role.position
    ).name


def get_stat_values(member):

    db.ensure_person(
        member.id,
        member.display_name
    )

    data = db.person(member.id)

    if not data["joined_at"]:
        db.update_person(
            member.id,
            joined_at=now_text()
        )

    last_active = data["last_activity"]

    active_status = "Активен"

    if last_active:
        try:
            last = parse_time(last_active)
            days = (now() - last).days

            if days >= 7:
                active_status = "Неактивен"
        except Exception:
            pass

    return [
        member.display_name,
        str(member.id),
        get_position(member),
        data["messages"],
        data["mutes_given"],
        data["warns_given"],
        data["reprimands_given"],
        data["promotions"],
        data["demotions"],
        data["appointments"],
        data["removals"],
        data["joined_at"],
        data["last_activity"],
        data["active_warns"],
        data["active_reprimands"],
        active_status
    ]


async def refresh_admin_stat(member):

    db.ensure_person(
        member.id,
        member.display_name
    )

    if has_admin_role(member):

        db.update_person(
            member.id,
            name=member.display_name,
            position=get_position(member)
        )

        if journal is not None:
            schedule_sheet_job(
                "статистика администрации",
                journal.upsert_stat,
                member.id,
                get_stat_values(member)
            )

    else:

        if journal is not None:
            schedule_sheet_job(
                "удаление статистики сотрудника", journal.remove_stat, member.id
            )


async def fetch_member(guild, user_id):

    member = guild.get_member(int(user_id))

    if member is None:

        try:
            member = await guild.fetch_member(int(user_id))
        except discord.HTTPException:
            return None

    return member


# ============================================================
# 7. ГИБКОЕ РАСПОЗНАВАНИЕ СООБЩЕНИЙ
# ============================================================

MENTION_RE = re.compile(r"<@[!&]?\d+>")


def word_matches(words, roots):

    for word in words:

        word = word.lower().replace("ё", "е")

        for root in roots:

            root = root.lower().replace("ё", "е")

            if word.startswith(root):
                return True

            if len(word) >= 5:
                if difflib.SequenceMatcher(
                    None,
                    word,
                    root
                ).ratio() >= 0.84:
                    return True

    return False


def detect_action(text):

    words = re.findall(
        r"[a-zа-яё]+",
        text.lower()
    )

    if not words:
        return None

    снятие = word_matches(words, ("сня", "снят", "убрал", "отменил"))
    выговор = word_matches(words, ("выговор",))
    предупреждение = word_matches(words, ("предупр", "варн", "warn"))
    админ = word_matches(words, ("администрац", "админ"))
    пост = word_matches(words, ("пост", "должност"))

    if снятие and выговор:
        return "Снят выговор"

    if снятие and предупреждение:
        return "Снято предупреждение"

    if снятие and (админ or пост):
        return "Снят с поста администрации"

    if word_matches(words, ("назнач", "постав")) and (админ or пост):
        return "Назначен на пост администрации"

    if word_matches(words, ("понижен", "понизили", "пониж")):
        return "Понижен"

    if word_matches(words, ("повышен", "повысили", "повыш")):
        return "Повышен"

    if word_matches(words, ("переведен", "перевели", "перевод")):
        return "Смена / перевод"

    if выговор:
        return "Выдан выговор"

    if предупреждение:
        return "Выдано предупреждение"

    return None


def extract_reason(content):

    clean = MENTION_RE.sub("", content).strip()

    match = re.search(
        r"(?:\||причина\s*:)\s*(.+)",
        clean,
        re.IGNORECASE | re.DOTALL
    )

    if match:
        return match.group(1).strip()

    return clean


def is_announcement(message, clean):

    if message.mention_everyone or message.role_mentions:
        return True

    markers = (
        "объявление",
        "объявляю",
        "внимание",
        "новость",
        "анонс",
        "оповещение",
        "уведомление",
        "📢",
        "📣"
    )

    text = clean.lower()

    return text.startswith(markers)


# ============================================================
# 8. УЧЁТ НАКАЗАНИЙ И ДЕЙСТВИЙ
# ============================================================

PUNISHMENT_ACTIONS = {
    "Выдан выговор": "reprimand",
    "Выдано предупреждение": "warn",
}

REMOVAL_ACTIONS = {
    "Снят выговор": "reprimand",
    "Снято предупреждение": "warn",
}


async def send_staff_briefing(member, event_name, old_position="", new_position=""):
    """Отправляет краткий инструктаж при назначении или повышении."""
    embed = discord.Embed(
        title="❄️ Staff Logger — инструктаж администрации",
        description=(
            f"Поздравляем! Зафиксировано событие: **{event_name}**.\n\n"
            "**Основные правила работы:**\n"
            "1. Соблюдай правила сервера и внутренний регламент администрации.\n"
            "2. Проверяй факты и доказательства до любого наказания.\n"
            "3. В кадровых новостях обязательно указывай участника и понятную причину.\n"
            "4. Не используй административные возможности в личных целях.\n"
            "5. Не разглашай служебную информацию и данные игроков.\n"
            "6. При спорной ситуации обращайся к старшему составу.\n"
            "7. Следи за активностью и корректно общайся с игроками.\n\n"
            "Удачной работы на посту!"
        ),
        color=0x8EDBFF
    )
    if old_position or new_position:
        embed.add_field(
            name="Изменение должности",
            value=f"{old_position or 'Не указана'} → {new_position or 'Не указана'}",
            inline=False
        )
    try:
        await member.send(embed=embed)
    except (discord.Forbidden, discord.HTTPException) as exc:
        await system_log(
            "WARNING", "Не удалось отправить инструктаж",
            f"{member} ({member.id}): {exc}"
        )

class ThirdReprimandConfirmView(discord.ui.View):
    """Подтверждение третьего выговора получает только автор кадровой новости."""

    def __init__(self, issuer_id):
        super().__init__(timeout=THIRD_REPRIMAND_CONFIRM_TIMEOUT)
        self.issuer_id = int(issuer_id)
        self.value = None
        self.message = None

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.issuer_id:
            await interaction.response.send_message(
                "Подтвердить действие может только автор кадровой новости.",
                ephemeral=True
            )
            return False
        return True

    @discord.ui.button(
        label="Да, подтверждаю",
        emoji="✅",
        style=discord.ButtonStyle.success
    )
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.value = True
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(
            content="✅ Подтверждение получено. Выполняю действие.", view=self
        )
        self.stop()

    @discord.ui.button(
        label="Отмена",
        emoji="✖️",
        style=discord.ButtonStyle.danger
    )
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.value = False
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(
            content="❌ Действие отменено. Наказание не выдано.", view=self
        )
        self.stop()

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(
                    content="⌛ Время подтверждения истекло. Наказание не выдано.",
                    view=self
                )
            except discord.HTTPException:
                pass


def predicted_new_reprimands(target, action):
    """Сколько выговоров даст одно действие с учётом обмена пары предупреждений."""
    if not has_admin_role(target):
        return 0
    current_reprimands = len(db.active_penalties(target.id, "reprimand"))
    if action == "Выдан выговор":
        return 1 if current_reprimands + 1 >= 3 else 0
    if action == "Выдано предупреждение":
        current_warns = len(db.active_penalties(target.id, "warn"))
        conversions = (current_warns + 1) // 2
        return conversions if current_reprimands + conversions >= 3 else 0
    return 0


async def confirm_third_reprimand(actor, target, action, reason):
    if actor is None:
        return False

    view = ThirdReprimandConfirmView(actor.id)
    embed = discord.Embed(
        title="⚠️ Подтверждение снятия за 3/3 выговоров",
        description=(
            "Это действие приведёт к третьему действующему выговору и снятию "
            "администратора с должности.\n\n"
            f"**Сотрудник:** {target.mention}\n"
            f"**Действие:** {action}\n"
            f"**Причина:** {reason or 'Не указана'}\n\n"
            "Вы точно уверены, что хотите выполнить это действие?"
        ),
        color=0xE5A33D
    )
    embed.set_footer(
        text=f"Ответить может только инициатор • ожидание {THIRD_REPRIMAND_CONFIRM_TIMEOUT} сек."
    )

    try:
        dm_message = await actor.send(embed=embed, view=view)
        view.message = dm_message
    except (discord.Forbidden, discord.HTTPException) as exc:
        await system_log(
            "WARNING",
            "Не удалось запросить подтверждение третьего выговора",
            f"{actor} ({actor.id}); сотрудник {target} ({target.id}); {exc}"
        )
        return False

    await view.wait()
    if view.value is True:
        return True
    if view.value is False:
        return None  # явный отказ
    return False    # тайм-аут: действие не выполняем, исходную новость не удаляем


def make_journal_row(target, action, reason, actor_name, message_id="", link="", penalty_id=""):
    data = db.person(target.id)
    current = now()
    return [
        current.strftime("%d.%m.%Y"),
        current.strftime("%H:%M"),
        target.display_name,
        str(target.id),
        action,
        reason,
        str(data.get("active_warns", 0)),
        str(data.get("active_reprimands", 0)),
        actor_name,
        str(message_id or ""),
        str(link or ""),
        str(penalty_id or "")
    ]


async def publish_warning_conversion_news(target, actor, reason):
    channel = client.get_channel(NEWS_CHANNEL_ID)
    if channel is None:
        try:
            channel = await client.fetch_channel(NEWS_CHANNEL_ID)
        except discord.HTTPException:
            channel = None
    if channel is None:
        await system_log(
            "ERROR", "Не найден канал новостей для авто-выговора",
            f"Канал {NEWS_CHANNEL_ID}; сотрудник {target.id}"
        )
        return
    issuer_text = actor.mention if actor else "Staff Logger"
    try:
        await channel.send(
            "📋 **Автоматический выговор за 2 предупреждения**\n"
            f"Кому: {target.mention}\n"
            f"Выдал: {issuer_text}\n"
            f"Причина: {reason}"
        )
    except discord.HTTPException as exc:
        await system_log("ERROR", "Не удалось опубликовать авто-выговор", str(exc))


async def dismiss_for_three_reprimands(guild, target, actor, source_message=None):
    """Снимает административные роли и публикует новость только после успешного снятия."""
    roles = [
        role for role in target.roles
        if role.id in REMOVE_ROLE_IDS and role.id not in PROTECTED_ROLE_IDS
    ]
    if not roles:
        await system_log(
            "ERROR",
            "Невозможно снять за 3/3 выговоров",
            f"{target.display_name} ({target.id}): не найдены снимаемые административные роли"
        )
        return False

    try:
        await target.remove_roles(
            *roles,
            reason="Снят с поста администратора за 3/3 действующих выговоров"
        )
    except discord.Forbidden:
        await system_log(
            "ERROR", "Нет прав для снятия за 3/3 выговоров", target.display_name
        )
        return False
    except discord.HTTPException as exc:
        await system_log(
            "ERROR", "Ошибка снятия за 3/3 выговоров", str(exc)
        )
        return False

    message_id = str(source_message.id) if source_message else ""
    link = source_message.jump_url if source_message else ""
    reason = "Автоматическое снятие с поста администратора за 3/3 выговоров"
    actor_id = actor.id if actor else 0
    actor_name = actor.display_name if actor else "Staff Logger"
    removed_names = ", ".join(role.name for role in roles)

    db.increment(target.id, "removals")
    db.add_action(
        target.id, actor_id, "Снят с поста администрации за 3/3 выговоров",
        reason, message_id
    )
    if actor and has_admin_role(actor):
        db.increment(actor.id, "removals")

    await person_log(
        target.id, target.display_name,
        "Снят с поста администратора за 3/3 выговоров",
        f"Снятые роли: {removed_names}", link
    )
    await system_log(
        "WARNING", "Снятие за 3/3 выговоров",
        f"{target.display_name} ({target.id}); снятые роли: {removed_names}"
    )

    channel = client.get_channel(NEWS_CHANNEL_ID)
    if channel is None:
        try:
            channel = await client.fetch_channel(NEWS_CHANNEL_ID)
        except discord.HTTPException:
            channel = None

    if channel is not None:
        try:
            announcement = await channel.send(
                f"⛔ {target.mention} снят с поста администратора за **3/3 выговоров**."
            )
            announcement_link = announcement.jump_url
            announcement_id = str(announcement.id)
            await person_log(
                target.id, target.display_name,
                "Опубликована новость о снятии за 3/3",
                announcement_link
            )
            schedule_sheet_job(
                "журнал снятия за 3/3",
                journal.add_action,
                make_journal_row(
                    target, "Снят с поста администрации", reason,
                    actor_name, announcement_id, announcement_link
                )
            )
        except discord.HTTPException as exc:
            await system_log(
                "ERROR", "Не удалось опубликовать снятие за 3/3", str(exc)
            )
    else:
        await system_log(
            "ERROR", "Не найден канал новостей для публикации снятия за 3/3",
            f"Канал {NEWS_CHANNEL_ID}"
        )

    if actor and has_admin_role(actor):
        await refresh_admin_stat(actor)
    await refresh_admin_stat(target)
    return True


async def _apply_action_unlocked(
    guild,
    target,
    actor,
    action,
    reason="",
    source_message=None,
    console_action=False
):

    actor_id = actor.id if actor else 0
    actor_name = actor.display_name if actor else "Консоль"

    # Иерархическая защита от неправомерных кадровых действий.
    if action in PUNISHMENT_ACTIONS or action == "Снят с поста администрации":
        allowed, denial_reason = can_punish_member(actor, target)
        if not allowed:
            details = (
                f"{actor_name} попытался выполнить {action} для "
                f"{target.display_name} ({target.id}). {denial_reason}"
            )
            await person_log(
                actor_id or target.id, actor_name,
                "ЗАЩИТА: действие заблокировано", details,
                source_message.jump_url if source_message else ""
            )
            await person_log(
                target.id, target.display_name,
                "Попытка наказания заблокирована", details
            )
            await system_log("WARNING", "Заблокированное действие", details)
            return False

    if action in PUNISHMENT_ACTIONS and predicted_new_reprimands(target, action):
        if actor is None:
            print(
                "ТРЕБУЕТСЯ ПОДТВЕРЖДЕНИЕ: действие приведёт к 3/3 выговоров. "
                "Для такого наказания используй кадровую новость в Discord, "
                "чтобы получить кнопки подтверждения в ЛС."
            )
            return False
        confirmed = await confirm_third_reprimand(actor, target, action, reason)
        if confirmed is not True:
            await system_log(
                "WARNING",
                "Третий выговор отменён или не подтверждён",
                f"Инициатор: {actor} ({actor.id}); сотрудник: {target} ({target.id})"
            )
            return None if confirmed is None else False

    message_id = (
        str(source_message.id)
        if source_message else ""
    )

    penalty_id = 0
    penalty_mode = ""

    person = db.person(target.id)

    # --------------------------------------------------------
    # ВЫГОВОР / ПРЕДУПРЕЖДЕНИЕ
    # --------------------------------------------------------

    if action in PUNISHMENT_ACTIONS:
        kind = PUNISHMENT_ACTIONS[action]
        penalty_id, count = db.issue_penalty(
            target.id, kind, reason, actor_id, message_id
        )
        penalty_mode = "issued"
        db.add_action(
            target.id, actor_id, action, reason, message_id,
            penalty_id, penalty_mode
        )

        if actor and has_admin_role(actor):
            db.increment(actor.id, "warns_given" if kind == "warn" else "reprimands_given")

        penalty_name = "Выговор" if kind == "reprimand" else "Предупреждение"
        await person_log(
            target.id, target.display_name, action,
            f"№{penalty_id}; причина: {reason}; выдал: {actor_name}; всего действующих: {count}",
            source_message.jump_url if source_message else ""
        )
        await person_log(
            actor_id or target.id, actor_name, f"Выдал {penalty_name.lower()}",
            f"Кому: {target.display_name}; номер: {penalty_id}; причина: {reason}"
        )

        extra_journal_rows = []
        conversion_count = 0
        conversion_reasons = []
        reprimand_count = count if kind == "reprimand" else len(db.active_penalties(target.id, "reprimand"))

        # Каждая пара действующих предупреждений автоматически заменяется одним выговором.
        if kind == "warn":
            while len(db.active_penalties(target.id, "warn")) >= 2:
                conversion_reason = (
                    "Автоматический выговор за 2 предупреждения. Причина: "
                    + (reason or "Не указана")
                )
                conversion = db.convert_two_warnings_to_reprimand(
                    target.id, actor_id, conversion_reason, message_id
                )
                if not conversion:
                    break

                converted_id = conversion["penalty_id"]
                reprimand_count = conversion["count"]
                removed_warns = conversion["removed"]
                conversion_count += 1
                conversion_reasons.append(conversion_reason)

                # Старые предупреждения отмечаются как снятые этим событием,
                # чтобы при удалении текущей новости их можно было восстановить.
                for old_warning in removed_warns:
                    old_id = int(old_warning["id"])
                    if old_id != int(penalty_id):
                        db.add_action(
                            target.id, actor_id, "Снято предупреждение",
                            "Автоматическая конвертация двух предупреждений в выговор",
                            message_id, old_id, "removed"
                        )

                db.add_action(
                    target.id, actor_id, "Выдан выговор за 2 предупреждения", conversion_reason,
                    message_id, converted_id, "issued"
                )
                warning_ids = ", ".join(f"№{item['id']}" for item in removed_warns)
                await person_log(
                    target.id, target.display_name,
                    "Два предупреждения автоматически заменены выговором",
                    f"Сняты предупреждения: {warning_ids}; выдан выговор №{converted_id}"
                )
                await person_log(
                    actor_id or target.id, actor_name,
                    "Автоматическая конвертация предупреждений",
                    f"Сотрудник: {target.display_name}; выговор №{converted_id}"
                )
                extra_journal_rows.append(
                    make_journal_row(
                        target, "Выдан выговор за 2 предупреждения", conversion_reason, actor_name,
                        message_id, source_message.jump_url if source_message else "",
                        converted_id
                    )
                )
                for old_warning in removed_warns:
                    extra_journal_rows.append(
                        make_journal_row(
                            target, "Снято предупреждение",
                            "Автоматически при конвертации двух предупреждений в выговор",
                            "Staff Logger", message_id,
                            source_message.jump_url if source_message else "",
                            old_warning["id"]
                        )
                    )

        if conversion_count and actor and has_admin_role(actor):
            db.increment(actor.id, "reprimands_given", conversion_count)

        # Списание за 3/3 выполняется только после подтверждения инициатора.
        if reprimand_count >= 3 and has_admin_role(target):
            active = db.active_penalties(target.id, "reprimand")
            preview = "\n".join(
                f"№{item['id']} — {item['reason']} — {item['issued_at']}"
                for item in active
            )
            await person_log(
                target.id, target.display_name, "Достигнут лимит 3/3 выговоров", preview
            )
            await dismiss_for_three_reprimands(
                guild, target, actor, source_message
            )
        elif conversion_count:
            asyncio.create_task(
                publish_warning_conversion_news(
                    target, actor, "\n".join(conversion_reasons)
                )
            )

        for extra_row in extra_journal_rows:
            if journal is not None:
                schedule_sheet_job("журнал автоматической конвертации", journal.add_action, extra_row)

    # --------------------------------------------------------
    # СНЯТИЕ НАКАЗАНИЯ
    # --------------------------------------------------------

    elif action in REMOVAL_ACTIONS:

        kind = REMOVAL_ACTIONS[action]

        removed = db.remove_oldest_penalty(
            target.id,
            kind
        )

        if not removed:

            await person_log(
                target.id,
                target.display_name,
                "Не удалось снять наказание",
                f"{action}: действующего наказания не найдено"
            )

            await system_log(
                "WARNING",
                "Попытка снять отсутствующее наказание",
                f"{target.display_name}: {action}"
            )

            return False

        penalty_id = removed["id"]
        penalty_mode = "removed"

        db.add_action(
            target.id,
            actor_id,
            action,
            reason,
            message_id,
            penalty_id,
            penalty_mode
        )

        await person_log(
            target.id,
            target.display_name,
            action,
            f"Снято наказание №{penalty_id}; исполнитель: {actor_name}",
            source_message.jump_url if source_message else ""
        )

    # --------------------------------------------------------
    # НАЗНАЧЕНИЕ
    # --------------------------------------------------------

    elif action == "Назначен на пост администрации":

        role = guild.get_role(
            APPOINTMENT_ROLE_ID
        )

        if role and role not in target.roles:

            await target.add_roles(
                role,
                reason="Назначен на пост администрации"
            )

        await person_log(
            target.id,
            target.display_name,
            action,
            f"Роль: {role.name if role else APPOINTMENT_ROLE_ID}; выдал: {actor_name}",
            source_message.jump_url if source_message else ""
        )

    # --------------------------------------------------------
    # СНЯТИЕ С ПОСТА
    # --------------------------------------------------------

    elif action == "Снят с поста администрации":

        roles = [
            role
            for role in target.roles
            if role.id in REMOVE_ROLE_IDS and role.id not in PROTECTED_ROLE_IDS
        ]

        if roles:

            await target.remove_roles(
                *roles,
                reason="Снят с поста администрации"
            )

        db.increment(target.id, "removals")

        await person_log(
            target.id,
            target.display_name,
            action,
            "Сняты роли: " + (
                ", ".join(x.name for x in roles)
                if roles else "Административных ролей не было"
            ),
            source_message.jump_url if source_message else ""
        )

    # --------------------------------------------------------
    # ПОВЫШЕНИЕ / ПОНИЖЕНИЕ / ПЕРЕВОД
    # --------------------------------------------------------

    elif action in ("Повышен", "Понижен", "Смена / перевод"):

        # Счётчики повышения/понижения обновляются в handle_role_update
        # по фактическому изменению ролей, чтобы не было двойного учёта.
        await person_log(
            target.id,
            target.display_name,
            action,
            f"Исполнитель: {actor_name}; {reason}",
            source_message.jump_url if source_message else ""
        )
    else:
        return False

    # --------------------------------------------------------
    # ОБЩИЙ ЖУРНАЛ
    # --------------------------------------------------------

    row = make_journal_row(
        target, action, reason, actor_name, message_id,
        source_message.jump_url if source_message else "", penalty_id or ""
    )
    if journal is not None:
        schedule_sheet_job("журнал кадровых действий", journal.add_action, row)

    if actor and has_admin_role(actor):
        await refresh_admin_stat(actor)
    await refresh_admin_stat(target)

    if journal is not None:
        schedule_sheet_job("активные наказания", journal.refresh_active_penalties)
        schedule_sheet_job("рейтинг администрации", journal.refresh_rating)
        schedule_sheet_job("графики администрации", journal.refresh_graphs)

    return True


_target_penalty_locks = {}


async def apply_action(
    guild, target, actor, action, reason="", source_message=None, console_action=False
):
    """Сериализует наказания одного участника, чтобы не обойти правила 2→1 и 3/3."""
    if action in PUNISHMENT_ACTIONS or action in REMOVAL_ACTIONS:
        lock = _target_penalty_locks.setdefault(int(target.id), asyncio.Lock())
        async with lock:
            return await _apply_action_unlocked(
                guild, target, actor, action, reason, source_message, console_action
            )
    return await _apply_action_unlocked(
        guild, target, actor, action, reason, source_message, console_action
    )


# ============================================================
# 10. ОБРАБОТКА НОВОСТЕЙ
# ============================================================

news_lock = asyncio.Lock()


async def process_news(message):
    if message.author.bot:
        return
    if message.channel.id != NEWS_CHANNEL_ID:
        return

    author_roles = {role.id for role in getattr(message.author, "roles", [])}
    if ALLOWED_ROLE_IDS and not (author_roles & ALLOWED_ROLE_IDS):
        return

    targets = [user for user in message.mentions if not user.bot]
    if not targets:
        return

    clean = MENTION_RE.sub("", message.content).strip()
    if is_announcement(message, clean):
        return

    action = detect_action(clean)
    if not action:
        async with news_lock:
            error_id = db.add_unrecognized(message)
            if journal is not None:
                schedule_sheet_job("нераспознанное сообщение", journal.add_unknown, error_id, message)
            await person_log(
                message.author.id, message.author.display_name,
                "Не распознано кадровое сообщение", message.content, message.jump_url
            )
        await message.add_reaction("❔")
        return

    content_hash = __import__("hashlib").sha256(
        message.content.encode("utf-8")
    ).hexdigest()

    # Под блокировкой только проверяем дубликат и фиксируем hash.
    # Ожидание подтверждения в ЛС и действия Discord выполняются вне общего lock.
    async with news_lock:
        old_hash = db.get_message_hash(message.id)
        if old_hash == content_hash:
            return
        if old_hash:
            await reverse_news_message(message.id, "Сообщение изменено")
        db.set_message_hash(message.id, content_hash)

    reason = extract_reason(message.content)
    actor = message.author
    any_success = False
    any_error = False
    any_cancelled = False

    for user in targets:
        target = await fetch_member(message.guild, user.id)
        if target is None:
            any_error = True
            continue

        try:
            success = await apply_action(
                message.guild, target, actor, action, reason, message
            )
            if success is True:
                any_success = True
            elif success is None:
                any_cancelled = True
            else:
                any_error = True

        except discord.Forbidden:
            any_error = True
            await system_log(
                "ERROR", "Недостаточно прав Discord",
                f"{action}: {target.display_name}"
            )
        except discord.HTTPException as exc:
            any_error = True
            await system_log("ERROR", "Ошибка Discord API", str(exc))
        except Exception as exc:
            any_error = True
            log.exception("Ошибка кадрового действия %s для %s", action, target.id)
            await system_log("ERROR", "Ошибка кадрового действия", str(exc))

    if any_cancelled and not any_success and len(targets) == 1:
        # При явном нажатии «Отмена» удаляем исходную кадровую новость.
        # При тайм-ауте или закрытых ЛС success=False, поэтому новость остаётся.
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        db.delete_message_hash(message.id)
        return

    if any_cancelled and not any_success:
        try:
            await message.add_reaction("❌")
        except discord.HTTPException:
            pass
    elif any_success and not any_error:
        await message.add_reaction("💎")
    elif any_error:
        await message.add_reaction("⚠️")


async def reverse_news_message(message_id, reason):

    events = db.reverse_message(message_id)

    if not events:
        return

    await asyncio.to_thread(
        journal.remove_message,
        message_id
    )

    for event in events:

        person = db.person(event["target_id"])

        await person_log(
            event["target_id"],
            person.get("name", event["target_id"]),
            "Отмена кадровой записи",
            f"{reason}; действие: {event['action']}"
        )

    await system_log(
        "WARNING",
        "Новость удалена или изменена",
        f"ID: {message_id}; {reason}. Роли автоматически не возвращаются."
    )


# ============================================================
# 11. АВТОМАТИЧЕСКОЕ ИСТЕЧЕНИЕ НАКАЗАНИЙ
# ============================================================

async def notify_tech_developer_expiry_error(penalty, error_text):
    """Отправляет одно ЛС одному Tech Developer по конкретной ошибке снятия."""
    role_id = TECH_DEVELOPER_ROLE_ID
    if not role_id:
        await system_log(
            "ERROR", "Не настроена роль Tech Developer",
            "Не удалось отправить единственное уведомление об ошибке снятия наказания."
        )
        return False

    kind_name = "Выговор" if penalty.get("kind") == "reprimand" else "Предупреждение"
    expires_text = str(penalty.get("expires_at", ""))
    details = (
        f"**Наказание №{penalty.get('id')}**\n"
        f"**Сотрудник:** <@{penalty.get('target_id')}> (`{penalty.get('target_id')}`)\n"
        f"**Тип:** {kind_name}\n"
        f"**Причина:** {penalty.get('reason') or 'Не указана'}\n"
        f"**Выдано:** {penalty.get('issued_at', '')}\n"
        f"**Срок истёк:** {expires_text}\n"
        f"**Ошибка:** {str(error_text or penalty.get('failure_details') or 'Неизвестная ошибка')[:1200]}\n\n"
        "Уведомление по этому наказанию отправляется только один раз. Бот продолжит автоматические попытки; новое наказание из этой записи не создаётся."
    )
    embed = discord.Embed(
        title="⚠️ Staff Logger: ошибка снятия наказания",
        description=details,
        color=0xE67E22
    )
    for guild in client.guilds:
        role = guild.get_role(role_id)
        if role is None:
            continue
        for member in list(role.members):
            try:
                await member.send(embed=embed)
                log.info(
                    "Единственное уведомление об ошибке наказания №%s отправлено Tech Developer %s",
                    penalty.get("id"), member.id
                )
                return True
            except (discord.Forbidden, discord.HTTPException) as exc:
                log.warning("Не удалось доставить единственное Tech Developer DM %s: %s", member.id, exc)

    await system_log(
        "ERROR", "Не доставлено единственное уведомление Tech Developer",
        f"Наказание №{penalty.get('id')}; роль {role_id}; {error_text}. Повторной отправки не будет."
    )
    return False


async def expire_penalties():
    """Снимает истёкшие записи тихо; уведомление Tech Developer — строго один раз."""
    if journal is not None:
        try:
            manual_changes = await asyncio.to_thread(
                journal.sync_manual_penalty_checkboxes
            )
            if manual_changes:
                schedule_sheet_job(
                    "обновление после ручных отметок наказаний",
                    journal.refresh_active_penalties
                )
        except Exception:
            log.exception("Не удалось применить ручные отметки из Google Sheets")

    expired = db.expired_penalties()
    changed = False

    for item in expired:
        penalty_id = int(item["id"])
        try:
            removed = db.deactivate_penalty(
                penalty_id,
                finish_status="expired"
            )
        except Exception as exc:
            # Наказание остаётся активным: следующая проверка повторит попытку.
            log.exception("Не удалось автоматически снять наказание №%s", penalty_id)
            try:
                db.mark_penalty_expiry_error(penalty_id, repr(exc))
                failed_item = db.penalty_by_id(penalty_id)
                if failed_item:
                    expires_at = parse_time(failed_item["expires_at"])
                    overdue_for = now() - expires_at
                    # Уведомляем только после реальной ошибки снятия и спустя 24 часа.
                    # Claim атомарный: несколько worker-циклов не отправят дубли.
                    if (overdue_for >= timedelta(days=1)
                            and db.claim_tech_notification_attempt(penalty_id)):
                        delivered = await notify_tech_developer_expiry_error(
                            failed_item, repr(exc)
                        )
                        if delivered:
                            db.mark_tech_notified(penalty_id)
            except Exception:
                log.exception("Не удалось сохранить/передать ошибку наказания №%s", penalty_id)
            changed = True
            if journal is not None:
                schedule_sheet_job("реестр ошибок наказаний", journal.refresh_active_penalties)
            continue

        if not removed:
            # Уже закрыто другим действием; повторного снятия/уведомления не будет.
            continue

        changed = True
        if journal is not None:
            schedule_sheet_job("реестр активных наказаний", journal.refresh_active_penalties)

        target_id = str(removed["target_id"])
        person = db.person(target_id)
        name = person.get("name") or target_id
        action = "Снят выговор" if removed["kind"] == "reprimand" else "Снято предупреждение"
        reason = "Истёк срок"

        # Локальная история и БД обновляются один раз. В кадровые новости не пишем.
        await person_log(
            target_id,
            name,
            action,
            f"Наказание №{penalty_id} автоматически снято по сроку; публичная новость не публиковалась."
        )

        data = db.person(target_id)
        current = now()
        row = [
            current.strftime("%d.%m.%Y"),
            current.strftime("%H:%M"),
            name,
            target_id,
            action,
            reason,
            str(data.get("active_warns", 0)),
            str(data.get("active_reprimands", 0)),
            "Staff Logger",
            "",
            "",
            str(penalty_id)
        ]
        if journal is not None:
            schedule_sheet_job("журнал истечения наказания", journal.add_action, row)

        db.add_action(
            target_id,
            0,
            action,
            reason,
            "",
            penalty_id,
            "expired"
        )

        guild_member = None
        try:
            user_id_int = int(target_id)
        except (TypeError, ValueError):
            user_id_int = 0
        if user_id_int:
            for guild in client.guilds:
                guild_member = guild.get_member(user_id_int)
                if guild_member:
                    break
        if guild_member:
            await refresh_admin_stat(guild_member)

    if changed and journal is not None:
        schedule_sheet_job("обновление реестра наказаний", journal.refresh_active_penalties)


async def expiration_worker():

    while True:

        try:
            await expire_penalties()
        except Exception:
            log.exception("Ошибка автоматического истечения наказаний")

        await asyncio.sleep(30)


async def spreadsheet_access_worker():
    """Раз в 10 минут обновляет список доступов и права существующих пользователей."""
    while True:
        await asyncio.sleep(600)
        if journal is None:
            continue
        try:
            await asyncio.to_thread(journal.sync_spreadsheet_edit_access)
        except Exception:
            log.exception("Ошибка фоновой синхронизации прав Google Sheets")


# ============================================================
# 12. УЧЁТ СООБЩЕНИЙ АДМИНИСТРАТОРОВ
# ============================================================

async def count_admin_message(message):

    if message.author.bot:
        return

    if not isinstance(message.author, discord.Member):
        return

    member = message.author

    if not has_admin_role(member):
        return

    db.ensure_person(
        member.id,
        member.display_name
    )

    db.increment(
        member.id,
        "messages"
    )

    db.update_person(
        member.id,
        last_activity=now().isoformat(),
        name=member.display_name
    )

    content = message.content or "[Без текста]"

    if message.attachments:

        content += " | Вложения: " + ", ".join(
            item.filename
            for item in message.attachments
        )

    channel_name = getattr(
        message.channel,
        "name",
        "неизвестный канал"
    )

    await person_log(
        member.id,
        member.display_name,
        f"Сообщение в #{channel_name}",
        content.replace("\n", " ↵ "),
        message.jump_url
    )

    data = db.person(member.id)

    if data["messages"] % 10 == 0:
        await refresh_admin_stat(member)


# ============================================================
# 13. ПОВЫШЕНИЯ, ПОНИЖЕНИЯ И ИЗМЕНЕНИЕ РОЛЕЙ
# ============================================================

async def find_audit_actor(guild, target_id, action):

    try:

        async for entry in guild.audit_logs(
            limit=15,
            action=action
        ):

            if getattr(entry.target, "id", None) != target_id:
                continue

            age = (
                discord.utils.utcnow() - entry.created_at
            ).total_seconds()

            if age <= 20:
                return entry.user

    except (discord.Forbidden, discord.HTTPException):
        pass

    return None


async def handle_role_update(before, after):

    old_roles = {
        role.id: role
        for role in before.roles
        if role.id in ADMIN_ROLE_IDS
    }

    new_roles = {
        role.id: role
        for role in after.roles
        if role.id in ADMIN_ROLE_IDS
    }

    if old_roles.keys() == new_roles.keys():
        return

    actor = await find_audit_actor(
        after.guild,
        after.id,
        discord.AuditLogAction.member_role_update
    )

    actor_name = (
        actor.display_name
        if actor else "Не удалось определить"
    )

    old_top = (
        max(old_roles.values(), key=lambda x: x.position)
        if old_roles else None
    )

    new_top = (
        max(new_roles.values(), key=lambda x: x.position)
        if new_roles else None
    )

    if not old_roles and new_roles:
        action = "Получил административную роль"
        db.increment(after.id, "appointments")
        if actor and has_admin_role(actor):
            db.increment(actor.id, "appointments")

    elif old_roles and not new_roles:
        action = "Снят с административной должности"

    elif new_top.position > old_top.position:
        action = "Повышен"
        db.increment(after.id, "promotions")

    elif new_top.position < old_top.position:
        action = "Понижен"
        db.increment(after.id, "demotions")

    else:
        action = "Изменение административных ролей"

    old_name = old_top.name if old_top else "Нет должности"
    new_name = new_top.name if new_top else "Нет должности"

    details = (
        f"{old_name} → {new_name}; "
        f"изменил: {actor_name}"
    )

    await person_log(
        after.id,
        after.display_name,
        action,
        details
    )

    await system_log(
        "INFO",
        "Изменение административных ролей",
        f"{after.display_name}: {details}"
    )

    await refresh_admin_stat(after)

    if new_roles and (not old_roles or (old_top and new_top and new_top.position > old_top.position)):
        await send_staff_briefing(
            after,
            "Назначение" if not old_roles else "Повышение",
            old_name,
            new_name
        )

    if actor and actor.id != client.user.id and has_admin_role(actor):
        await person_log(
            actor.id,
            actor.display_name,
            f"Изменил должность {after.display_name}",
            details
        )

        await refresh_admin_stat(actor)


async def handle_timeout_update(before, after):

    old = getattr(before, "timed_out_until", None)
    new = getattr(after, "timed_out_until", None)

    if old == new or new is None:
        return

    actor = await find_audit_actor(
        after.guild,
        after.id,
        discord.AuditLogAction.member_update
    )

    if not actor or actor.id == client.user.id:
        return

    if not has_admin_role(actor):
        return

    db.increment(
        actor.id,
        "mutes_given"
    )

    await person_log(
        actor.id,
        actor.display_name,
        "Выдал мут",
        f"Кому: {after.display_name} ({after.id})"
    )

    await person_log(
        after.id,
        after.display_name,
        "Получил мут",
        f"Выдал: {actor.display_name}"
    )

    await refresh_admin_stat(actor)


# ============================================================
# 14. ПРОВЕРКА СОСТАВА
# ============================================================

async def verify_admins():

    for guild in client.guilds:

        try:
            members = [
                member
                async for member in guild.fetch_members(limit=None)
            ]
        except discord.HTTPException:
            members = list(guild.members)

        for member in members:

            if has_admin_role(member):
                await refresh_admin_stat(member)

            else:
                await asyncio.to_thread(
                    journal.remove_stat,
                    member.id
                )

        await asyncio.to_thread(
            journal.refresh_composition,
            guild
        )

        await asyncio.to_thread(
            journal.refresh_rating
        )


async def verification_worker():

    while True:

        try:
            await verify_admins()
        except Exception:
            log.exception("Ошибка проверки состава")

        await asyncio.sleep(900)


# ============================================================
# 15. РЕЗЕРВНОЕ КОПИРОВАНИЕ
# ============================================================

def create_backup():

    BACKUP_DIR.mkdir(exist_ok=True)

    date = now().strftime("%Y-%m-%d_%H-%M-%S")

    backup_path = BACKUP_DIR / f"Staff_Logger_{date}.zip"
    temporary_db = BACKUP_DIR / "temporary.sqlite3"

    source = sqlite3.connect(DB_FILE)
    destination = sqlite3.connect(temporary_db)

    try:
        source.backup(destination)
    finally:
        destination.close()
        source.close()

    with zipfile.ZipFile(
        backup_path,
        "w",
        zipfile.ZIP_DEFLATED
    ) as archive:

        archive.write(
            temporary_db,
            arcname="staff_logger.sqlite3"
        )

        for name, ws in journal.sheets.items():

            output = io.StringIO()

            writer = csv.writer(
                output,
                delimiter=";"
            )

            writer.writerows(
                ws.get_all_values()
            )

            archive.writestr(
                f"GoogleSheets/{name}.csv",
                output.getvalue()
            )

    temporary_db.unlink(missing_ok=True)

    backups = sorted(
        BACKUP_DIR.glob("Staff_Logger_*.zip"),
        key=lambda x: x.stat().st_mtime,
        reverse=True
    )

    for old in backups[MAX_BACKUPS:]:
        old.unlink(missing_ok=True)

    return str(backup_path)


async def backup_worker():

    while True:

        try:

            await asyncio.to_thread(
                create_backup
            )

            log.info("Резервная копия создана")

        except Exception:
            log.exception("Ошибка резервного копирования")

        await asyncio.sleep(86400)


# ============================================================
# 16. КОМАНДЫ КОНСОЛИ
# ============================================================

CONSOLE_HELP = """
================ STAFF LOGGER ================

доступ EMAIL
доступ EMAIL читатель
убрать EMAIL
список
ссылка

выдать выговор ID причина
снять выговор ID
выдать предупреждение ID причина
снять предупреждение ID

назначить ID
снять ID
повысить ID
понизить ID

амнистия ID
история ID
статистика ID
карточка ID

резервная копия
экспорт
состав
рейтинг
ошибки

массово выговор ID1,ID2 причина
массово предупреждение ID1,ID2 причина

помощь

================================================
"""


EMAIL_RE = re.compile(
    r"^[\w.+-]+@[\w-]+\.[\w.-]+$"
)


async def get_console_guild():

    if not client.guilds:
        return None

    return client.guilds[0]


async def console_action(action, user_id, reason=""):

    guild = await get_console_guild()

    if guild is None:
        print("Бот не подключён к серверу")
        return

    target = await fetch_member(
        guild,
        user_id
    )

    if target is None:
        print("Участник не найден")
        return

    success = await apply_action(
        guild,
        target,
        None,
        action,
        reason,
        console_action=True
    )

    print(
        "Действие выполнено"
        if success
        else "Действие не выполнено"
    )


async def print_history(user_id):

    entries = db.get_history(user_id)

    if not entries:
        print("История не найдена")
        return

    for item in entries:
        print(item["entry"])


async def print_statistics(user_id):

    data = db.person(user_id)

    if not data:
        print("Участник не найден")
        return

    for key, value in data.items():
        print(f"{key}: {value}")

    print(
        "Действующих предупреждений:",
        data["active_warns"]
    )

    print(
        "Действующих выговоров:",
        data["active_reprimands"]
    )


async def handle_console(line):

    parts = line.strip().split()

    if not parts:
        return

    command = parts[0].lower()

    # --------------------------------------------------------
    # ДОСТУПЫ
    # --------------------------------------------------------

    if command == "доступ":

        email = parts[1] if len(parts) > 1 else ""

        if not EMAIL_RE.match(email):
            print("Формат: доступ EMAIL [читатель]")
            return

        reader = (
            len(parts) > 2
            and parts[2].lower() == "читатель"
        )

        await asyncio.to_thread(
            journal.share,
            email,
            "reader" if reader else "writer"
        )

        print("Доступ выдан")
        return

    if command == "убрать":

        email = parts[1] if len(parts) > 1 else ""

        if not EMAIL_RE.match(email):
            print("Формат: убрать EMAIL")
            return

        await asyncio.to_thread(
            journal.revoke,
            email
        )

        print("Доступ удалён")
        return

    if command == "список":

        permissions = await asyncio.to_thread(
            journal.permissions
        )

        for email, role in permissions:
            print(email, "—", role)

        return

    if command == "ссылка":
        print(journal.sh.url)
        return

    # --------------------------------------------------------
    # НАКАЗАНИЯ
    # --------------------------------------------------------

    if command == "выдать" and len(parts) >= 4:

        kind = parts[1].lower()
        user_id = parts[2]
        reason = " ".join(parts[3:])

        if kind == "выговор":
            action = "Выдан выговор"

        elif kind in ("предупреждение", "пред"):
            action = "Выдано предупреждение"

        else:
            print("Неизвестный вид наказания")
            return

        await console_action(
            action,
            user_id,
            reason
        )

        return

    if command == "снять" and len(parts) >= 3:

        kind = parts[1].lower()
        user_id = parts[2]

        if kind == "выговор":
            action = "Снят выговор"

        elif kind in ("предупреждение", "пред"):
            action = "Снято предупреждение"

        else:
            # Снять с административной должности.
            await console_action(
                "Снят с поста администрации",
                parts[1],
                "Снятие через консоль"
            )
            return

        await console_action(
            action,
            user_id,
            "Снято через консоль"
        )

        return

    # --------------------------------------------------------
    # ДОЛЖНОСТИ
    # --------------------------------------------------------

    if command == "назначить" and len(parts) >= 2:

        await console_action(
            "Назначен на пост администрации",
            parts[1],
            "Назначение через консоль"
        )

        return

    if command in ("повысить", "понизить") and len(parts) >= 2:

        action = (
            "Повышен"
            if command == "повысить"
            else "Понижен"
        )

        await console_action(
            action,
            parts[1],
            "Изменение через консоль"
        )

        return

    # --------------------------------------------------------
    # АМНИСТИЯ
    # --------------------------------------------------------

    if command == "амнистия" and len(parts) >= 2:

        user_id = parts[1]

        penalties = db.amnesty(user_id)

        print(
            "Снято активных наказаний:",
            len(penalties)
        )

        person = db.person(user_id)

        await person_log(
            user_id,
            person.get("name", user_id),
            "Амнистия",
            f"Снято наказаний: {len(penalties)}"
        )

        await asyncio.to_thread(
            journal.refresh_active_penalties
        )

        return

    # --------------------------------------------------------
    # ПОИСК И КАРТОЧКИ
    # --------------------------------------------------------

    if command == "история" and len(parts) >= 2:
        await print_history(parts[1])
        return

    if command in ("статистика", "карточка") and len(parts) >= 2:

        await print_statistics(parts[1])
        return

    # --------------------------------------------------------
    # РЕЙТИНГ И СОСТАВ
    # --------------------------------------------------------

    if command == "состав":

        guild = await get_console_guild()

        if guild:
            for role in guild.roles:

                if role.id not in ADMIN_ROLE_IDS:
                    continue

                members = [
                    member
                    for member in guild.members
                    if role in member.roles
                ]

                print(
                    role.name,
                    "—",
                    len(members)
                )

        return

    if command == "рейтинг":

        people = db.all_people()

        people.sort(
            key=lambda x: x["messages"],
            reverse=True
        )

        for index, person in enumerate(people[:20], 1):

            print(
                index,
                person["name"],
                "—",
                person["messages"],
                "сообщений"
            )

        return

    # --------------------------------------------------------
    # РЕЗЕРВНОЕ КОПИРОВАНИЕ И ЭКСПОРТ
    # --------------------------------------------------------

    if command in ("резервная", "резервная_копия"):

        path = await asyncio.to_thread(
            create_backup
        )

        print("Резервная копия:", path)
        return

    if command == "экспорт":

        path = await asyncio.to_thread(
            journal.export_csv
        )

        print("Экспорт:", path)
        return

    # --------------------------------------------------------
    # ОШИБКИ
    # --------------------------------------------------------

    if command == "ошибки":

        errors = db.get_unrecognized()

        if not errors:
            print("Нераспознанных сообщений нет")
            return

        for item in errors:

            print(
                f"ID ошибки: {item['id']}; "
                f"Сообщение: {item['message_id']}; "
                f"Текст: {item['content']}"
            )

        return

    if command == "помощь":
        print(CONSOLE_HELP)
        return

    print("Неизвестная команда. Введите: помощь")


async def console_loop():

    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()

    def reader():

        while True:

            line = sys.stdin.readline()

            if not line:
                loop.call_soon_threadsafe(
                    queue.put_nowait,
                    None
                )
                break

            loop.call_soon_threadsafe(
                queue.put_nowait,
                line
            )

    threading.Thread(
        target=reader,
        daemon=True
    ).start()

    print(CONSOLE_HELP)

    while True:

        line = await queue.get()

        if line is None:
            return

        try:
            await handle_console(line)

        except Exception as exc:

            log.exception("Ошибка команды консоли")
            print("Ошибка:", exc)




# ============================================================
# ЗАЯВКИ НА ОТПУСК И АДМИНИСТРАТИВНЫЕ ЗАЯВКИ
# ============================================================

class LeaveRequestModal(discord.ui.Modal, title="Заявка на отпуск"):
    discord_name = discord.ui.TextInput(
        label="1. Ваш Discord",
        placeholder="Ник, тег или Discord ID",
        required=True,
        max_length=100
    )
    until_date = discord.ui.TextInput(
        label="2. По какое число? (максимум 7 дней)",
        placeholder="ДД.ММ.ГГГГ",
        required=True,
        max_length=10
    )
    reason = discord.ui.TextInput(
        label="3. Причина отпуска",
        placeholder="Укажите причину",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=1000
    )

    async def on_submit(self, interaction: discord.Interaction):
        today = now().date()
        raw_date = str(self.until_date).strip()
        parsed = None
        for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(raw_date, fmt).date()
                break
            except ValueError:
                continue
        if parsed is None:
            await interaction.response.send_message(
                "Укажи дату в формате ДД.ММ.ГГГГ.", ephemeral=True
            )
            return
        if parsed <= today:
            await interaction.response.send_message(
                "Дата окончания отпуска должна быть в будущем.", ephemeral=True
            )
            return
        if parsed > today + timedelta(days=7):
            await interaction.response.send_message(
                "Максимальная продолжительность отпуска — 7 дней.", ephemeral=True
            )
            return
        request_id = f"leave-{interaction.id}"
        row = [
            request_id,
            str(interaction.user.id),
            str(self.discord_name).strip(),
            parsed.strftime("%d.%m.%Y"),
            str(self.reason).strip(),
            now_text(),
            "Ожидает рассмотрения",
            "",
            "",
            ""
        ]
        try:
            await asyncio.to_thread(journal.add_leave_request, row)
            await system_log(
                "INFO", "Новая заявка на отпуск",
                f"{interaction.user} ({interaction.user.id}); до {parsed}; {self.reason}"
            )
            await interaction.response.send_message(
                "✅ Заявка на отпуск отправлена и сохранена в таблице.",
                ephemeral=True
            )
        except Exception as exc:
            log.exception("Ошибка сохранения заявки на отпуск")
            await interaction.response.send_message(
                "Не удалось сохранить заявку. Сообщи администрации.", ephemeral=True
            )
            await system_log("ERROR", "Ошибка заявки на отпуск", str(exc))


class LeaveRequestPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Подать заявку на отпуск",
        emoji="❄️",
        style=discord.ButtonStyle.primary,
        custom_id="staff_logger:leave_request"
    )
    async def open_modal(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(LeaveRequestModal())


async def ensure_leave_request_panel():
    channel = client.get_channel(LEAVE_CHANNEL_ID)
    if channel is None:
        try:
            channel = await client.fetch_channel(LEAVE_CHANNEL_ID)
        except discord.HTTPException:
            log.exception("Не найден канал заявок на отпуск: %s", LEAVE_CHANNEL_ID)
            return
    try:
        async for message in channel.history(limit=30):
            if message.author.id == client.user.id and "Заявка на отпуск" in (message.content or ""):
                return
        await channel.send(
            "❄️ **Заявка на отпуск**\n\n"
            "Нажми кнопку ниже и заполни все три пункта. Максимальный срок — 7 дней.\n"
            "Заявка автоматически попадёт в кадровую таблицу.",
            view=LeaveRequestPanelView()
        )
    except discord.HTTPException:
        log.exception("Не удалось опубликовать форму отпуска")


async def capture_admin_application(message):
    if message.author.bot or message.channel.id != APPLICATION_CHANNEL_ID:
        return
    try:
        added = await asyncio.to_thread(journal.add_admin_application, message)
        if added:
            await message.add_reaction("📨")
            await system_log(
                "INFO", "Получена заявка на администратора",
                f"{message.author} ({message.author.id}); сообщение {message.id}"
            )
    except Exception as exc:
        log.exception("Ошибка сохранения заявки администратора")
        await system_log("ERROR", "Заявка администратора", str(exc))


# ============================================================
# 17. СОБЫТИЯ DISCORD
# ============================================================

intents = discord.Intents.default()

intents.message_content = True
intents.members = True
intents.moderation = True

client = discord.Client(
    intents=intents
)

ready_once = False


@client.event
async def on_ready():

    global journal, ready_once

    if ready_once:
        return

    try:

        journal = Journal()

        url = await asyncio.to_thread(
            journal.setup
        )

        ready_once = True
        client.add_view(LeaveRequestPanelView())
        await ensure_leave_request_panel()

        print("=" * 60)
        print("STAFF LOGGER")
        print("ТАБЛИЦА:", url)
        print("=" * 60)

        log.info(
            "Бот запущен как %s",
            client.user
        )

        # Первичное заполнение статистики.
        for guild in client.guilds:

            try:

                async for member in guild.fetch_members(limit=None):

                    if has_admin_role(member):
                        await refresh_admin_stat(member)

            except discord.HTTPException:
                log.exception("Ошибка загрузки участников")

        await asyncio.gather(
            system_log(
                "INFO",
                "Запуск Staff Logger",
                f"{client.user}; {url}"
            ),
            verify_admins()
        )

        asyncio.create_task(expiration_worker())
        asyncio.create_task(spreadsheet_access_worker())
        asyncio.create_task(backup_worker())
        asyncio.create_task(verification_worker())
        asyncio.create_task(console_loop())

    except Exception:

        log.exception("Ошибка инициализации Staff Logger")


@client.event
async def on_message(message):

    if message.author.bot:
        return

    if not message.guild:
        return

    try:

        await count_admin_message(message)

        if message.channel.id == APPLICATION_CHANNEL_ID:
            await capture_admin_application(message)

        if message.channel.id == NEWS_CHANNEL_ID:
            await process_news(message)

    except Exception as exc:

        log.exception("Ошибка обработки сообщения")

        await system_log(
            "ERROR",
            "Ошибка обработки сообщения",
            f"{message.id}: {exc}"
        )


@client.event
async def on_raw_message_edit(payload):

    if payload.channel_id != NEWS_CHANNEL_ID:
        return

    channel = client.get_channel(
        payload.channel_id
    )

    if channel is None:
        return

    try:

        message = await channel.fetch_message(
            payload.message_id
        )

        if message.author.bot:
            return

        for emoji in ("💎", "⚠️", "❔"):

            try:
                await message.remove_reaction(
                    emoji,
                    client.user
                )
            except discord.HTTPException:
                pass

        await process_news(message)

    except discord.NotFound:
        return

    except Exception as exc:

        log.exception("Ошибка редактирования новости")

        await system_log(
            "ERROR",
            "Редактирование новости",
            str(exc)
        )


@client.event
async def on_raw_message_delete(payload):

    if payload.channel_id != NEWS_CHANNEL_ID:
        return

    try:

        await reverse_news_message(
            payload.message_id,
            "Сообщение удалено"
        )

    except Exception as exc:

        log.exception("Ошибка удаления новости")

        await system_log(
            "ERROR",
            "Удаление новости",
            str(exc)
        )


@client.event
async def on_member_update(before, after):

    try:

        await handle_role_update(
            before,
            after
        )

        await handle_timeout_update(
            before,
            after
        )

    except Exception as exc:

        log.exception("Ошибка изменения участника")

        await system_log(
            "ERROR",
            "Изменение участника",
            str(exc)
        )


@client.event
async def on_member_remove(member):

    if has_admin_role(member):

        await asyncio.to_thread(
            journal.remove_stat,
            member.id
        )

        await person_log(
            member.id,
            member.display_name,
            "Покинул сервер",
            "Удалён из текущего состава администрации"
        )


@client.event
async def on_member_join(member):

    if has_admin_role(member):

        await refresh_admin_stat(member)

        await person_log(
            member.id,
            member.display_name,
            "Вернулся на сервер"
        )


# ============================================================
# 18. ЗАПУСК
# ============================================================

if __name__ == "__main__":

    if not TOKEN:
        raise SystemExit(
            "Нет токена. Создай token.txt и вставь новый Discord-токен."
        )

    if not os.path.exists(CREDS_FILE):
        raise SystemExit(
            f"Не найден файл {CREDS_FILE}"
        )

    client.run(TOKEN)
