# ============================================================
# GRAND MOBILE RP — STAFF LOGGER WEB PANEL
# Flask + local accounts + Discord REST + Google Sheets + SQLite
# Python 3.11+
# Запускается отдельно от Discord-бота, использует ту же БД и таблицу.
# ============================================================

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import gspread
import requests
from flask import Flask, jsonify, redirect, render_template_string, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def env_int(name: str, default: int = 0) -> int:
    try:
        return int(os.getenv(name, str(default)).strip() or default)
    except (TypeError, ValueError):
        return default


def env_text(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


BOT_TOKEN = env_text("DISCORD_TOKEN")
if not BOT_TOKEN and (BASE_DIR / "token.txt").exists():
    BOT_TOKEN = (BASE_DIR / "token.txt").read_text(encoding="utf-8").strip()

DISCORD_CLIENT_ID = env_text("DISCORD_CLIENT_ID")
DISCORD_CLIENT_SECRET = env_text("DISCORD_CLIENT_SECRET")
DISCORD_REDIRECT_URI = env_text("DISCORD_REDIRECT_URI")
OAUTH_ENABLED = bool(DISCORD_CLIENT_ID and DISCORD_CLIENT_SECRET and DISCORD_REDIRECT_URI)
GUILD_ID = env_int("GUILD_ID")
NEWS_CHANNEL_ID = env_int("NEWS_CHANNEL_ID", 1528123664766341200)
APPLICATION_CHANNEL_ID = env_int("APPLICATION_CHANNEL_ID", 1576138916900249621)
LEAVE_CHANNEL_ID = env_int("LEAVE_CHANNEL_ID", 1577015750844219433)
APPLICATION_REVIEW_ROLE_ID = env_int("APPLICATION_REVIEW_ROLE_ID", 1571563056826417303)
APPOINTMENT_ROLE_ID = env_int("APPOINTMENT_ROLE_ID", 1579156779642654841)

# Реальные ID ролей сервера. Их можно переопределить через .env.
TECH_DEVELOPER_ROLE_ID = env_int("TECH_DEVELOPER_ROLE_ID", 1530493986840645673)
OWNER_ROLE_ID = env_int("OWNER_ROLE_ID", 1510308831467671672)
TESTER_ROLE_ID = env_int("TESTER_ROLE_ID", 1567891277595283587)
SENIOR_CURATOR_ROLE_ID = env_int("SENIOR_CURATOR_ROLE_ID", 0)
# Роль 1561057146450219078 исключена из Staff Logger по требованию владельца.
if SENIOR_CURATOR_ROLE_ID == 1561057146450219078:
    SENIOR_CURATOR_ROLE_ID = 0
MOD_ROLE_ID = env_int("MOD_ROLE_ID", 1492785190064361562)
ADMIN_ROLE_ID = env_int("ADMIN_ROLE_ID", 1527735427878883472)
EXEC_ADMIN_ROLE_ID = env_int("EXEC_ADMIN_ROLE_ID", 1527735426842890294)

REMOVE_ROLE_IDS = {
    EXEC_ADMIN_ROLE_ID, ADMIN_ROLE_ID, MOD_ROLE_ID,
    SENIOR_CURATOR_ROLE_ID, OWNER_ROLE_ID, APPOINTMENT_ROLE_ID,
}
ADMIN_ROLE_IDS = {
    EXEC_ADMIN_ROLE_ID, ADMIN_ROLE_ID, MOD_ROLE_ID, SENIOR_CURATOR_ROLE_ID,
    OWNER_ROLE_ID, APPOINTMENT_ROLE_ID, TECH_DEVELOPER_ROLE_ID, TESTER_ROLE_ID,
}
# В панель входят техразработчик, OWNER, старший куратор и MOD.
# Обычный АДМ/исп. админ и TEST не получают доступ к сайту.
SITE_ACCESS_ROLE_IDS = {TECH_DEVELOPER_ROLE_ID, OWNER_ROLE_ID, SENIOR_CURATOR_ROLE_ID, MOD_ROLE_ID, APPLICATION_REVIEW_ROLE_ID}
# Наказывать через сайт могут только техразработчик, OWNER и старший куратор.
# TEST сохраняет право выдачи наказаний в Discord-новостях, но не входит в сайт.
PUNISHER_ROLE_IDS = {TECH_DEVELOPER_ROLE_ID, OWNER_ROLE_ID, SENIOR_CURATOR_ROLE_ID, TESTER_ROLE_ID}
PROTECTED_ROLE_IDS = {TECH_DEVELOPER_ROLE_ID, TESTER_ROLE_ID, OWNER_ROLE_ID}
PUNISHABLE_ROLE_IDS = set(ADMIN_ROLE_IDS)
for _role_set in (REMOVE_ROLE_IDS, ADMIN_ROLE_IDS, SITE_ACCESS_ROLE_IDS, PUNISHER_ROLE_IDS, PROTECTED_ROLE_IDS, PUNISHABLE_ROLE_IDS):
    _role_set.discard(0)

ROLE_HIERARCHY = {
    TECH_DEVELOPER_ROLE_ID: 100,
    OWNER_ROLE_ID: 90,
    SENIOR_CURATOR_ROLE_ID: 80,
    TESTER_ROLE_ID: 75,
    MOD_ROLE_ID: 50,
    ADMIN_ROLE_ID: 40,
    EXEC_ADMIN_ROLE_ID: 30,
    APPOINTMENT_ROLE_ID: 20,
}
ROLE_HIERARCHY.pop(0, None)
EXCLUDED_STAFF_LOGGER_ROLE_ID = 1561057146450219078
for _staff_role_set in (REMOVE_ROLE_IDS, ADMIN_ROLE_IDS, SITE_ACCESS_ROLE_IDS, PUNISHER_ROLE_IDS, PROTECTED_ROLE_IDS, PUNISHABLE_ROLE_IDS):
    _staff_role_set.discard(EXCLUDED_STAFF_LOGGER_ROLE_ID)
ROLE_HIERARCHY.pop(EXCLUDED_STAFF_LOGGER_ROLE_ID, None)
for _role_var_name in (
    "TECH_DEVELOPER_ROLE_ID", "OWNER_ROLE_ID", "TESTER_ROLE_ID", "SENIOR_CURATOR_ROLE_ID",
    "MOD_ROLE_ID", "ADMIN_ROLE_ID", "EXEC_ADMIN_ROLE_ID", "APPOINTMENT_ROLE_ID", "APPLICATION_REVIEW_ROLE_ID",
):
    if globals().get(_role_var_name) == EXCLUDED_STAFF_LOGGER_ROLE_ID:
        globals()[_role_var_name] = 0

DB_FILE = Path(env_text("DB_FILE", str(BASE_DIR / "staff_logger.sqlite3")))
CREDS_FILE = Path(env_text("GOOGLE_CREDENTIALS", str(BASE_DIR / "credentials.json")))
STATE_FILE = Path(env_text("SHEET_STATE_FILE", str(BASE_DIR / "sheet_state.json")))
SPREADSHEET_ID = env_text("SPREADSHEET_ID")
SPREADSHEET_NAME = env_text("SPREADSHEET_NAME", "Кадровый журнал")
TIMEZONE = env_text("TIMEZONE", "Europe/Moscow")
try:
    TZ = ZoneInfo(TIMEZONE)
except Exception:
    TZ = timezone(timedelta(hours=3))

PORT = env_int("PORT", 12390)
HOST = env_text("HOST", "0.0.0.0")
SECRET_FILE = Path(env_text("WEB_SECRET_FILE", str(BASE_DIR / ".web_secret_key")))
if env_text("WEB_SECRET_KEY"):
    SESSION_SECRET = env_text("WEB_SECRET_KEY")
else:
    try:
        if SECRET_FILE.exists():
            SESSION_SECRET = SECRET_FILE.read_text(encoding="utf-8").strip()
        else:
            SESSION_SECRET = secrets.token_urlsafe(64)
            SECRET_FILE.write_text(SESSION_SECRET, encoding="utf-8")
            try:
                SECRET_FILE.chmod(0o600)
            except OSError:
                pass
    except OSError:
        SESSION_SECRET = secrets.token_urlsafe(64)
SESSION_COOKIE_SECURE = env_text("COOKIE_SECURE", "1") == "1"
INITIAL_TECH_USERNAME = "Den"
INITIAL_TECH_DISCORD_ID = "1380814935109664861"
# Первичный пароль меняется при первом входе. После развёртывания лучше задать
# INITIAL_TECH_PASSWORD в .env и сменить пароль через страницу сайта.
INITIAL_TECH_PASSWORD = env_text("INITIAL_TECH_PASSWORD", "")

SHEET_LEAVES = "Заявки на отпуск"
SHEET_APPLICATIONS = "Заявки на администратора"
SHEET_VERBAL = "Устные предупреждения"
SHEET_JOURNAL = "Журнал"
SHEET_ACTIVE = "Активные наказания"
SHEET_SUMMARY = "Сводка"
SHEET_BLACKLIST = "Чёрный список"
BLACKLIST_HEADERS = ["ID", "Discord ID", "Ник", "Причина", "Кто добавил", "Дата добавления", "Срок до", "Статус", "Кто амнистировал", "Дата амнистии", "Причина амнистии", "Срок дней"]
ACCOUNT_HEADERS = ["ID аккаунта", "Логин", "Discord ID", "Хеш пароля", "Роль", "Создан", "Создал", "Активен", "Обновлён"]
PASSWORD_REQUEST_HEADERS = ["ID", "ID аккаунта", "Логин", "Discord ID", "Дата запроса", "Статус", "Решил", "Дата решения", "Причина отказа"]
SHEET_SETTINGS = "Настройки сайта"
SHEET_ACCOUNTS = "Аккаунты сайта"
SHEET_PASSWORD_REQUESTS = "Заявки на смену пароля"
SHEET_SESSIONS = "Активность сайта"
SETTINGS_HEADERS = ["Ключ", "Значение", "Обновлено", "Кто изменил"]
SITE_ACTIVITY_HEADERS = ["Discord ID", "Имя", "Последняя активность", "Сайт онлайн"]

LEAVE_HEADERS = [
    "ID заявки", "Discord ID", "Discord", "До какого числа", "Причина",
    "Дата подачи", "Статус", "Рассмотрел", "Дата решения", "Причина отказа", "С какого числа", "ID сообщения"
]
APPLICATION_HEADERS = [
    "ID сообщения", "Discord ID", "Discord", "Текст заявки", "Ссылка",
    "Дата подачи", "Статус", "Рассмотрел", "Дата решения", "Причина отказа"
]
VERBAL_HEADERS = [
    "ID", "Discord ID", "Ник", "Кто выдал", "ID выдавшего",
    "Причина", "Дата", "Источник"
]
JOURNAL_HEADERS = [
    "Дата", "Время", "Ник", "Discord ID", "Действие", "Причина / детали",
    "Действующие предупреждения", "Действующие выговоры", "Выдал", "ID сообщения", "Ссылка", "ID наказания"
]
ACTIVE_HEADERS = [
    "Номер", "Discord ID", "Ник", "Наказание", "Причина", "Выдал", "Выдано", "Осталось"
]

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("staff_logger_web")

app = Flask(__name__)
app.secret_key = SESSION_SECRET
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=SESSION_COOKIE_SECURE,
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    SESSION_REFRESH_EACH_REQUEST=True,
    MAX_CONTENT_LENGTH=2 * 1024 * 1024,
)

sheet_lock = threading.RLock()


# ------------------------------------------------------------
# SQLite: тот же файл, что использует Discord-бот
# ------------------------------------------------------------

def db_connect() -> sqlite3.Connection:
    connection = sqlite3.connect(DB_FILE, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=30000")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")
    return connection


def init_db() -> None:
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    with db_connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS people (
                user_id TEXT PRIMARY KEY, name TEXT DEFAULT '', messages INTEGER DEFAULT 0,
                mutes_given INTEGER DEFAULT 0, warns_given INTEGER DEFAULT 0,
                reprimands_given INTEGER DEFAULT 0, promotions INTEGER DEFAULT 0,
                demotions INTEGER DEFAULT 0, appointments INTEGER DEFAULT 0,
                removals INTEGER DEFAULT 0, active_warns INTEGER DEFAULT 0,
                active_reprimands INTEGER DEFAULT 0, joined_at TEXT DEFAULT '',
                last_activity TEXT DEFAULT '', position TEXT DEFAULT ''
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS penalties (
                id INTEGER PRIMARY KEY AUTOINCREMENT, target_id TEXT NOT NULL,
                kind TEXT NOT NULL, reason TEXT DEFAULT '', issuer_id TEXT DEFAULT '',
                issued_at TEXT NOT NULL, expires_at TEXT NOT NULL,
                active INTEGER DEFAULT 1, source_message_id TEXT DEFAULT ''
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
                name TEXT DEFAULT '', entry TEXT NOT NULL, created_at TEXT NOT NULL,
                archived INTEGER DEFAULT 0
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, message_id TEXT DEFAULT '',
                target_id TEXT NOT NULL, actor_id TEXT DEFAULT '', action TEXT NOT NULL,
                reason TEXT DEFAULT '', created_at TEXT NOT NULL, penalty_id INTEGER DEFAULT 0,
                penalty_mode TEXT DEFAULT '', reversed INTEGER DEFAULT 0
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS verbal_warnings (
                id INTEGER PRIMARY KEY AUTOINCREMENT, target_id TEXT NOT NULL,
                target_name TEXT DEFAULT '', issuer_id TEXT DEFAULT '',
                issuer_name TEXT DEFAULT '', reason TEXT DEFAULT '',
                created_at TEXT NOT NULL, source TEXT DEFAULT 'website'
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS website_accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL, discord_id TEXT NOT NULL,
                created_by TEXT NOT NULL, created_at TEXT NOT NULL, enabled INTEGER DEFAULT 1,
                role TEXT NOT NULL DEFAULT 'Администратор',
                must_change_password INTEGER NOT NULL DEFAULT 0
            )
        """)
        account_columns = {row[1] for row in db.execute("PRAGMA table_info(website_accounts)").fetchall()}
        if "role" not in account_columns:
            db.execute("ALTER TABLE website_accounts ADD COLUMN role TEXT NOT NULL DEFAULT 'Администратор'")
        if "must_change_password" not in account_columns:
            db.execute("ALTER TABLE website_accounts ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0")
        # Аккаунт техразработчика: одноразовая установка/сброс пароля из ENV.
        # Маркер хранится в БД, поэтому последующие перезапуски не перетирают
        # пароль, который пользователь сменил через интерфейс.
        db.execute("""
            CREATE TABLE IF NOT EXISTS synced_discord_messages (
                channel_id TEXT NOT NULL,
                message_id TEXT NOT NULL,
                synced_at TEXT NOT NULL,
                PRIMARY KEY(channel_id, message_id)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS website_settings (
                setting_key TEXT PRIMARY KEY, setting_value TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS system_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT,
                level TEXT, event TEXT, details TEXT
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS idx_history_user ON history(user_id)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_penalty_target ON penalties(target_id, active)")
        people_columns = {row[1] for row in db.execute("PRAGMA table_info(people)").fetchall()}
        people_migrations = {
            "name": "TEXT DEFAULT ''", "messages": "INTEGER DEFAULT 0",
            "mutes_given": "INTEGER DEFAULT 0", "warns_given": "INTEGER DEFAULT 0",
            "reprimands_given": "INTEGER DEFAULT 0", "promotions": "INTEGER DEFAULT 0",
            "demotions": "INTEGER DEFAULT 0", "appointments": "INTEGER DEFAULT 0",
            "removals": "INTEGER DEFAULT 0", "active_warns": "INTEGER DEFAULT 0",
            "active_reprimands": "INTEGER DEFAULT 0", "joined_at": "TEXT DEFAULT ''",
            "last_activity": "TEXT DEFAULT ''", "position": "TEXT DEFAULT ''",
        }
        for column, definition in people_migrations.items():
            if column not in people_columns:
                db.execute(f"ALTER TABLE people ADD COLUMN {column} {definition}")
        db.execute("""CREATE TABLE IF NOT EXISTS password_reset_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL,
            username TEXT NOT NULL, discord_id TEXT NOT NULL, created_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Ожидает', reviewer_id TEXT DEFAULT '',
            reviewed_at TEXT DEFAULT '', reason TEXT DEFAULT '')""")
        db.execute("""CREATE TABLE IF NOT EXISTS site_presence (
            discord_id TEXT PRIMARY KEY, display_name TEXT DEFAULT '', last_seen REAL NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS idx_reset_status ON password_reset_requests(status)")
        db.execute("INSERT OR IGNORE INTO website_settings(setting_key, setting_value) VALUES('password_login_enabled', '0')")
        if INITIAL_TECH_PASSWORD:
            bootstrap = db.execute(
                "SELECT setting_value FROM website_settings WHERE setting_key='tech_password_bootstrap_v1'"
            ).fetchone()
            if not bootstrap:
                tech_exists = db.execute(
                    "SELECT id FROM website_accounts WHERE username=?", (INITIAL_TECH_USERNAME,)
                ).fetchone()
                password_hash = generate_password_hash(INITIAL_TECH_PASSWORD)
                now = datetime.now(TZ).isoformat()
                if tech_exists:
                    db.execute(
                        "UPDATE website_accounts SET password_hash=?,discord_id=?,created_by='system',enabled=1,role='Техразработчик',must_change_password=1 WHERE username=?",
                        (password_hash, INITIAL_TECH_DISCORD_ID, INITIAL_TECH_USERNAME)
                    )
                else:
                    db.execute(
                        "INSERT INTO website_accounts(username,password_hash,discord_id,created_by,created_at,enabled,role,must_change_password) VALUES(?,?,?,?,?,1,'Техразработчик',1)",
                        (INITIAL_TECH_USERNAME, password_hash, INITIAL_TECH_DISCORD_ID, "system", now)
                    )
                db.execute(
                    "INSERT INTO website_settings(setting_key,setting_value) VALUES('tech_password_bootstrap_v1','done')"
                )
        # Даже если пароль уже был установлен ранее, роль и Discord ID Den остаются корректными.
        db.execute(
            "UPDATE website_accounts SET discord_id=?,role='Техразработчик' WHERE username=?",
            (INITIAL_TECH_DISCORD_ID, INITIAL_TECH_USERNAME)
        )


def restore_accounts_from_sheets() -> None:
    if not CREDS_FILE.exists():
        return
    try:
        rows = get_sheets().get_records(SHEET_ACCOUNTS, ACCOUNT_HEADERS)
        with db_connect() as db:
            for row in rows:
                if str(row.get("Активен", "Да")).strip().lower() not in {"да", "yes", "1", "true"}:
                    continue
                username = str(row.get("Логин", "")).strip()
                password_hash = str(row.get("Хеш пароля", "")).strip()
                discord_id = str(row.get("Discord ID", "")).strip()
                if not username or not password_hash or not discord_id:
                    continue
                existing = db.execute("SELECT id FROM website_accounts WHERE username=? OR discord_id=?", (username, discord_id)).fetchone()
                if existing:
                    continue
                db.execute("INSERT INTO website_accounts(username,password_hash,discord_id,created_by,created_at,enabled,role,must_change_password) VALUES(?,?,?,?,?,1,?,0)",
                           (username,password_hash,discord_id,"google-sheets-restore",str(row.get("Создан", datetime.now(TZ).isoformat())),str(row.get("Роль", "Администратор"))))
        log.info("Website accounts restored from Google Sheets")
    except Exception:
        log.exception("Could not restore website accounts from Google Sheets")


_SHARED_PENALTY_HEADERS = ["id", "target_id", "kind", "reason", "issuer_id", "issued_at", "expires_at", "active", "source_message_id"]
_shared_penalty_cache_lock = threading.RLock()
_shared_penalty_cache = {"at": 0.0, "rows": [], "loaded": False}
_penalty_recent_mutations: dict[str, float] = {}
_penalty_cache_worker_started = False


def restore_shared_data_from_sheets() -> None:
    """Rebuild local working tables from durable Google Sheets snapshots without deleting sheet data."""
    if not CREDS_FILE.exists():
        return
    try:
        sheets = get_sheets()
        people_headers = ["discord_id", "name", "messages", "mutes_given", "warns_given", "reprimands_given", "verbal_given", "promotions", "demotions", "appointments", "removals", "active_warns", "active_reprimands", "joined_at", "last_activity", "position"]
        for row in sheets.get_records("Участники", people_headers):
            uid = str(row.get("discord_id", "")).strip()
            if not uid:
                continue
            numeric = {}
            for key in people_headers[2:13]:
                try: numeric[key] = int(str(row.get(key, "0") or "0"))
                except ValueError: numeric[key] = 0
            with db_connect() as db:
                db.execute("INSERT INTO people(user_id,name,messages,mutes_given,warns_given,reprimands_given,promotions,demotions,appointments,removals,active_warns,active_reprimands,joined_at,last_activity,position) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET name=excluded.name,messages=excluded.messages,mutes_given=excluded.mutes_given,warns_given=excluded.warns_given,reprimands_given=excluded.reprimands_given,promotions=excluded.promotions,demotions=excluded.demotions,appointments=excluded.appointments,removals=excluded.removals,active_warns=excluded.active_warns,active_reprimands=excluded.active_reprimands,joined_at=excluded.joined_at,last_activity=excluded.last_activity,position=excluded.position",
                           (uid,str(row.get("name", "")),numeric["messages"],numeric["mutes_given"],numeric["warns_given"],numeric["reprimands_given"],numeric["promotions"],numeric["demotions"],numeric["appointments"],numeric["removals"],numeric["active_warns"],numeric["active_reprimands"],str(row.get("joined_at", "")),str(row.get("last_activity", "")),str(row.get("position", ""))))
        penalty_headers = _SHARED_PENALTY_HEADERS
        sheet_penalty_rows = sheets.get_records("Наказания", penalty_headers)
        with _shared_penalty_cache_lock:
            _shared_penalty_cache.update({"at": time.monotonic(), "rows": [dict(x) for x in sheet_penalty_rows], "loaded": True})
        for row in sheet_penalty_rows:
            target = str(row.get("target_id", "")).strip()
            kind = str(row.get("kind", "")).strip()
            issued = str(row.get("issued_at", "")).strip()
            if not target or kind not in {"warn", "reprimand"} or not issued:
                continue
            try:
                active = 1 if str(row.get("active", "1")).strip().lower() in {"1", "true", "да", "yes"} else 0
                with db_connect() as db:
                    exists = db.execute("SELECT id FROM penalties WHERE target_id=? AND kind=? AND reason=? AND issued_at=?", (target,kind,str(row.get("reason", "")),issued)).fetchone()
                    if not exists:
                        raw_id = str(row.get("id", ""))
                        try:
                            db.execute("INSERT INTO penalties(id,target_id,kind,reason,issuer_id,issued_at,expires_at,active,source_message_id) VALUES(?,?,?,?,?,?,?,?,?)",
                                       (int(raw_id),target,kind,str(row.get("reason", "")),str(row.get("issuer_id", "")),issued,str(row.get("expires_at", "")),active,str(row.get("source_message_id", ""))))
                        except (ValueError, sqlite3.IntegrityError):
                            db.execute("INSERT INTO penalties(target_id,kind,reason,issuer_id,issued_at,expires_at,active,source_message_id) VALUES(?,?,?,?,?,?,?,?)",
                                       (target,kind,str(row.get("reason", "")),str(row.get("issuer_id", "")),issued,str(row.get("expires_at", "")),active,str(row.get("source_message_id", ""))))
            except Exception:
                log.exception("Could not restore a penalty row from Sheets")
        history_headers = ["id", "user_id", "name", "entry", "created_at"]
        for row in sheets.get_records("История", history_headers):
            uid, entry, created = str(row.get("user_id", "")), str(row.get("entry", "")), str(row.get("created_at", ""))
            if not uid or not entry or not created:
                continue
            with db_connect() as db:
                exists = db.execute("SELECT id FROM history WHERE user_id=? AND entry=? AND created_at=?", (uid,entry,created)).fetchone()
                if not exists:
                    db.execute("INSERT INTO history(user_id,name,entry,created_at) VALUES(?,?,?,?)", (uid,str(row.get("name", "")),entry,created))
        verbal_headers = VERBAL_HEADERS
        for row in sheets.get_records(SHEET_VERBAL, verbal_headers):
            uid, reason, created = str(row.get("Discord ID", "")), str(row.get("Причина", "")), str(row.get("Дата", ""))
            if not uid or not created:
                continue
            with db_connect() as db:
                exists = db.execute("SELECT id FROM verbal_warnings WHERE target_id=? AND reason=? AND created_at=?", (uid,reason,created)).fetchone()
                if not exists:
                    db.execute("INSERT INTO verbal_warnings(target_id,target_name,issuer_id,issuer_name,reason,created_at,source) VALUES(?,?,?,?,?,?,?)",
                               (uid,str(row.get("Ник", "")),str(row.get("ID выдавшего", "")),str(row.get("Кто выдал", "")),reason,created,str(row.get("Источник", "Google Sheets"))))
        log.info("Local working data restored from Google Sheets")
    except Exception:
        log.exception("Could not restore working data from Google Sheets")


def sync_account_to_sheets(account_id: int) -> None:
    """Google Sheets is the durable mirror for website accounts; only password hashes are stored."""
    with db_connect() as db:
        row = db.execute("SELECT * FROM website_accounts WHERE id=?", (account_id,)).fetchone()
    if not row:
        return
    item = dict(row)
    headers = ACCOUNT_HEADERS
    sheets = get_sheets()
    records = sheets.get_records(SHEET_ACCOUNTS, headers)
    values = {
        "ID аккаунта": str(item["id"]), "Логин": item["username"], "Discord ID": item["discord_id"],
        "Хеш пароля": item["password_hash"], "Роль": item["role"], "Создан": item["created_at"],
        "Создал": item["created_by"], "Активен": "Да" if item["enabled"] else "Нет",
        "Обновлён": datetime.now(TZ).isoformat(),
    }
    if any(str(x.get("ID аккаунта", "")) == str(account_id) for x in records):
        sheets.update_record(SHEET_ACCOUNTS, headers, "ID аккаунта", str(account_id), values)
    else:
        sheets.append(SHEET_ACCOUNTS, headers, [values[h] for h in headers])


def sync_all_accounts_to_sheets() -> None:
    """Одним чтением зеркалирует старые локальные аккаунты в Google Sheets."""
    with db_connect() as db:
        local_rows = db.execute("SELECT * FROM website_accounts ORDER BY id").fetchall()
    if not local_rows:
        return
    sheets = get_sheets()
    existing = sheets.get_records(SHEET_ACCOUNTS, ACCOUNT_HEADERS)
    known = {str(item.get("ID аккаунта", "")) for item in existing}
    pending = []
    for row in local_rows:
        item = dict(row)
        if str(item["id"]) in known:
            continue
        pending.append([
            str(item["id"]), item["username"], item["discord_id"],
            item["password_hash"], item.get("role", "Администратор"),
            item["created_at"], item["created_by"],
            "Да" if item["enabled"] else "Нет", datetime.now(TZ).isoformat()
        ])
    if pending:
        ws = sheets.worksheet(SHEET_ACCOUNTS, ACCOUNT_HEADERS, len(ACCOUNT_HEADERS))
        with sheet_lock:
            ws.append_rows(pending, value_input_option="RAW")
        sheets.records_cache.pop(SHEET_ACCOUNTS, None)
        sheets.values_cache.pop(SHEET_ACCOUNTS, None)


def sync_site_setting(key: str, value: str, actor: str = "system") -> None:
    headers = SETTINGS_HEADERS
    sheets = get_sheets()
    record = next((x for x in sheets.get_records(SHEET_SETTINGS, headers) if x.get("Ключ") == key), None)
    values = {"Ключ": key, "Значение": value, "Обновлено": datetime.now(TZ).isoformat(), "Кто изменил": actor}
    if record:
        sheets.update_record(SHEET_SETTINGS, headers, "Ключ", key, values)
    else:
        sheets.append(SHEET_SETTINGS, headers, [values[h] for h in headers])


def sync_password_request_to_sheets(request_id: int) -> None:
    with db_connect() as db:
        row = db.execute("SELECT * FROM password_reset_requests WHERE id=?", (request_id,)).fetchone()
    if not row:
        return
    item = dict(row)
    values = {"ID": str(item["id"]), "ID аккаунта": str(item["account_id"]), "Логин": item["username"],
              "Discord ID": item["discord_id"], "Дата запроса": item["created_at"], "Статус": item["status"],
              "Решил": item["reviewer_id"], "Дата решения": item["reviewed_at"], "Причина отказа": item["reason"]}
    sheets = get_sheets()
    records = sheets.get_records(SHEET_PASSWORD_REQUESTS, PASSWORD_REQUEST_HEADERS)
    if any(str(x.get("ID", "")) == str(request_id) for x in records):
        sheets.update_record(SHEET_PASSWORD_REQUESTS, PASSWORD_REQUEST_HEADERS, "ID", str(request_id), values)
    else:
        sheets.append(SHEET_PASSWORD_REQUESTS, PASSWORD_REQUEST_HEADERS, [values[h] for h in PASSWORD_REQUEST_HEADERS])


def record_history(user_id: str, name: str, entry: str) -> None:
    created_at = datetime.now(TZ).isoformat()
    with db_connect() as db:
        db.execute(
            "INSERT INTO history(user_id,name,entry,created_at) VALUES(?,?,?,?)",
            (str(user_id), str(name), str(entry), created_at)
        )


def sync_person_log_to_sheet(user_id: str) -> None:
    """Синхронизирует историю из общей SQLite в лист «Логи», сохраняя архив."""
    with db_connect() as db:
        rows = db.execute(
            "SELECT id,name,entry,created_at FROM history WHERE user_id=? AND archived=0 ORDER BY id",
            (str(user_id),)
        ).fetchall()
    if not rows:
        return
    try:
        history_headers = ["id", "user_id", "name", "entry", "created_at"]
        shared = get_sheets().get_records("История", history_headers)
        known_ids = {str(item.get("id", "")) for item in shared}
        missing = [item for item in rows if str(item["id"]) not in known_ids]
        if missing:
            ws_history = get_sheets().worksheet("История", history_headers, len(history_headers))
            with sheet_lock:
                ws_history.append_rows([
                    [str(item["id"]), str(user_id), item["name"], item["entry"], item["created_at"]]
                    for item in missing
                ], value_input_option="RAW")
            get_sheets().records_cache.pop("История", None)
    except Exception:
        log.exception("Не удалось синхронизировать историю в общий лист История")
    name = rows[-1]["name"] or str(user_id)
    entries = [dict(row) for row in rows]
    full_text = "\n".join(item["entry"] for item in entries)
    if len(full_text) > 40000:
        archive = []
        while entries and len("\n".join(item["entry"] for item in entries)) > 35000:
            archive.append(entries.pop(0))
        if archive:
            archive_ws = get_sheets().worksheet(
                "Архив логов", ["Имя", "Discord ID", "Дата", "Запись"], 4
            )
            with sheet_lock:
                archive_ws.append_rows([
                    [item["name"], str(user_id), item["created_at"], item["entry"]]
                    for item in archive
                ], value_input_option="RAW")
            with db_connect() as db:
                db.executemany(
                    "UPDATE history SET archived=1 WHERE id=?",
                    [(item["id"],) for item in archive]
                )
    text_value = "\n".join(item["entry"] for item in entries)
    # Совместимая с Discord-ботом схема: A — имя, B — история, C — Discord ID.
    ws = get_sheets().worksheet("Логи", ["Имя / тег", "Полная история", "Discord ID"], 3)
    with sheet_lock:
        current_values = get_sheets().get_values("Логи")
        row_no = next((index for index, row in enumerate(current_values[1:], start=2)
                       if len(row) >= 3 and str(row[2]) == str(user_id)), len(current_values) + 1)
        ws.update(
            range_name=f"A{row_no}:C{row_no}",
            values=[[name, text_value, str(user_id)]],
            value_input_option="RAW"
        )
        updated_values = [list(row) for row in current_values]
        while len(updated_values) < row_no:
            updated_values.append([])
        updated_values[row_no - 1] = [name, text_value, str(user_id)]
        get_sheets().values_cache["Логи"] = (time.monotonic(), updated_values)
        get_sheets().records_cache.pop("Логи", None)


_summary_refresh_lock = threading.RLock()
_summary_refresh_at = 0.0


def refresh_summary_sheet(force: bool = False) -> None:
    global _summary_refresh_at
    with _summary_refresh_lock:
        now_mono = time.monotonic()
        if not force and now_mono - _summary_refresh_at < 30:
            return
        sheets = get_sheets()
        sheets.worksheet(SHEET_JOURNAL, JOURNAL_HEADERS, len(JOURNAL_HEADERS))
        ws_summary = sheets.worksheet(SHEET_SUMMARY, ["Сводка"], 8)
        actions = Counter()
        people = Counter()
        for row in sheets.get_values(SHEET_JOURNAL)[1:]:
            if len(row) > 4 and row[4]:
                actions[row[4]] += 1
            if len(row) > 2 and row[2]:
                people[row[2]] += 1
        action_rows = [["Сводка по действиям"], ["Действие", "Количество"]]
        action_rows.extend([[name, count] for name, count in actions.most_common()])
        people_rows = [["Сводка по людям"], ["Ник", "Записей"]]
        people_rows.extend([[name, count] for name, count in people.most_common()])
        with sheet_lock:
            ws_summary.batch_clear(["A1:B1000", "D1:E1000"])
            ws_summary.update(range_name="A1", values=action_rows, value_input_option="RAW")
            ws_summary.update(range_name="D1", values=people_rows, value_input_option="RAW")
        _summary_refresh_at = now_mono


def upsert_admin_stat(user_id: str) -> None:
    """Обновляет строку статистики без повторных row_values/get_all_values."""
    with db_connect() as db:
        row = db.execute("SELECT * FROM people WHERE user_id=?", (str(user_id),)).fetchone()
    if not row:
        return
    person = dict(row)
    headers = [
        "Имя / тег", "Discord ID", "Текущая должность", "Сообщения",
        "Муты выдал", "Предупреждения выдал", "Выговоры выдал",
        "Повышения", "Понижения", "Назначения", "Снятия",
        "Дата вступления", "Последняя активность"
    ]
    sheets = get_sheets()
    ws = sheets.worksheet("Статистика администрации", None, len(headers))
    all_values = sheets.get_values("Статистика администрации")
    current_headers = all_values[0] if all_values else []
    if not current_headers:
        ws.update(range_name="A1", values=[headers], value_input_option="RAW")
        current_headers = headers
        all_values = [headers]
    if "Discord ID" not in current_headers:
        log.warning("В листе статистики нет столбца Discord ID; строка не перезаписана")
        return
    values = {
        "Имя / тег": person.get("name", ""),
        "Discord ID": str(user_id),
        "Текущая должность": person.get("position") or person.get("current_position", ""),
        "Сообщения": person.get("messages", 0),
        "Муты выдал": person.get("mutes_given", 0),
        "Предупреждения выдал": person.get("warns_given", 0),
        "Выговоры выдал": person.get("reprimands_given", 0),
        "Повышения": person.get("promotions", 0),
        "Понижения": person.get("demotions", 0),
        "Назначения": person.get("appointments", 0),
        "Снятия": person.get("removals", 0),
        "Дата вступления": person.get("joined_at", ""),
        "Последняя активность": person.get("last_activity", ""),
    }
    id_col = current_headers.index("Discord ID")
    row_no = next((idx for idx, values_row in enumerate(all_values[1:], 2)
                   if len(values_row) > id_col and str(values_row[id_col]) == str(user_id)),
                  len(all_values) + 1)
    current = all_values[row_no - 1] if row_no - 1 < len(all_values) else []
    current += [""] * max(0, len(current_headers) - len(current))
    for column, value in values.items():
        if column in current_headers:
            current[current_headers.index(column)] = str(value)
    end_cell = gspread.utils.rowcol_to_a1(row_no, len(current_headers))
    with sheet_lock:
        ws.update(range_name=f"A{row_no}:{end_cell}", values=[current[:len(current_headers)]], value_input_option="RAW")
        updated = [list(item) for item in all_values]
        while len(updated) < row_no:
            updated.append([])
        updated[row_no - 1] = current[:len(current_headers)]
        sheets.values_cache["Статистика администрации"] = (time.monotonic(), updated)
        sheets.records_cache.pop("Статистика администрации", None)


def record_system(level: str, event: str, details: str) -> None:
    timestamp = datetime.now(TZ)
    with db_connect() as db:
        db.execute(
            "INSERT INTO system_history(created_at,level,event,details) VALUES(?,?,?,?)",
            (timestamp.isoformat(), level, event, str(details)[:4000])
        )
    try:
        get_sheets().append(
            "Системные логи",
            ["Дата и время", "Уровень", "Событие", "Подробности"],
            [timestamp.strftime("%d.%m.%Y %H:%M:%S"), level, event, str(details)[:4000]]
        )
    except Exception:
        log.exception("Не удалось записать системный лог сайта в Google Sheets")


# ------------------------------------------------------------
# Google Sheets: таблицы добавляются без очистки старых данных
# ------------------------------------------------------------

def migrate_legacy_sheet_schema(ws, title: str, expected_headers: list[str]) -> None:
    if title == "Логи":
        values = ws.get_all_values()
        if values and values[0][:3] == ["Имя / тег", "Discord ID", "История действий"]:
            converted = [["Имя / тег", "Полная история", "Discord ID"]]
            for raw in values[1:]:
                padded = raw + [""] * max(0, 3 - len(raw))
                converted.append([padded[0], padded[2], padded[1]])
            end = gspread.utils.rowcol_to_a1(len(converted), 3)
            ws.update(range_name=f"A1:{end}", values=converted, value_input_option="RAW")
            log.info("Схема листа «Логи» мигрирована в формат Discord-бота.")
        return
    if title not in {"Заявки на отпуск", "Заявки на администратора"}:
        return
    values = ws.get_all_values()
    if not values:
        return
    old_headers = values[0]
    if title == "Заявки на отпуск" and "user_id" in old_headers and "Discord ID" not in old_headers:
        mapping = {"ID заявки": "id", "Discord ID": "user_id", "Discord": "user_tag", "До какого числа": "until_date", "Причина": "reason", "Дата подачи": "submitted_at", "Статус": "status", "ID сообщения": "source_message_id"}
    elif title == "Заявки на администратора" and "candidate_id" in old_headers and "Discord ID" not in old_headers:
        mapping = {"ID сообщения": "source_message_id", "Discord ID": "candidate_id", "Discord": "candidate_tag", "Текст заявки": "content", "Дата подачи": "submitted_at", "Статус": "status", "Причина отказа": "decision_reason"}
    else:
        return
    extras = [header for header in old_headers if header not in mapping.values()]
    new_headers = list(expected_headers) + [header for header in extras if header not in expected_headers]
    converted = [new_headers]
    for raw in values[1:]:
        padded = raw + [""] * max(0, len(old_headers) - len(raw))
        old = dict(zip(old_headers, padded))
        row = []
        for header in new_headers:
            if header in mapping:
                value = old.get(mapping[header], "")
                if header == "Статус" and value == "Новая":
                    value = "Ожидает рассмотрения"
                row.append(value)
            else:
                row.append(old.get(header, ""))
        converted.append(row)
    end = gspread.utils.rowcol_to_a1(len(converted), len(new_headers))
    ws.update(range_name=f"A1:{end}", values=converted, value_input_option="RAW")
    log.info("Схема листа '%s' мигрирована с сохранением записей.", title)


class Sheets:
    def __init__(self) -> None:
        if not CREDS_FILE.exists():
            raise RuntimeError(f"Не найден файл Google credentials: {CREDS_FILE}")
        self.gc = gspread.service_account(filename=str(CREDS_FILE), http_client=gspread.BackOffHTTPClient)
        spreadsheet_id = SPREADSHEET_ID
        if not spreadsheet_id and STATE_FILE.exists():
            try:
                spreadsheet_id = json.loads(STATE_FILE.read_text(encoding="utf-8")).get("id", "")
            except Exception:
                spreadsheet_id = ""
        if spreadsheet_id:
            self.sh = self.gc.open_by_key(spreadsheet_id)
        else:
            self.sh = self.gc.open(SPREADSHEET_NAME)
        self.cache = {}
        self.headers_checked = set()
        self.records_cache = {}
        self.records_cache_ttl = 30
        self.values_cache = {}

    def get_values(self, title: str) -> list[list[str]]:
        with sheet_lock:
            now_mono = time.monotonic()
            cached = self.values_cache.get(title)
            if cached and now_mono - cached[0] < self.records_cache_ttl:
                return [list(row) for row in cached[1]]
            ws = self.worksheet(title)
            try:
                rows = ws.get_all_values()
                self.values_cache[title] = (now_mono, rows)
                return [list(row) for row in rows]
            except Exception:
                if cached:
                    log.warning("Google Sheets read failed for %s; serving cached values", title, exc_info=True)
                    return [list(row) for row in cached[1]]
                raise

    def worksheet(self, title: str, headers: list[str] | None = None, cols: int = 15):
        with sheet_lock:
            if title in self.cache:
                ws = self.cache[title]
            else:
                try:
                    ws = self.sh.worksheet(title)
                except gspread.WorksheetNotFound:
                    legacy = None
                    if title == "Заявки на администратора":
                        try:
                            legacy = self.sh.worksheet("Заявки администрации")
                        except gspread.WorksheetNotFound:
                            legacy = None
                    if legacy is not None:
                        legacy.update_title(title)
                        ws = legacy
                    else:
                        ws = self.sh.add_worksheet(title=title, rows=5000, cols=max(cols, 10))
                self.cache[title] = ws
            if headers and title not in self.headers_checked:
                migrate_legacy_sheet_schema(ws, title, headers)
                first = ws.row_values(1)
                if not first:
                    ws.update(range_name="A1", values=[headers], value_input_option="RAW")
                else:
                    missing = [header for header in headers if header not in first]
                    if missing:
                        expanded = first + missing
                        end = gspread.utils.rowcol_to_a1(1, len(expanded))
                        ws.update(range_name=f"A1:{end}", values=[expanded], value_input_option="RAW")
                self.headers_checked.add(title)
                self.values_cache.pop(title, None)
                self.records_cache.pop(title, None)
            return ws

    def append(self, title: str, headers: list[str], values: list):
        ws = self.worksheet(title, headers, max(len(headers), len(values)))
        with sheet_lock:
            ws.append_row(values, value_input_option="RAW")
            self.records_cache.pop(title, None)
            self.values_cache.pop(title, None)

    def get_records(self, title: str, headers: list[str], force_refresh: bool = False) -> list[dict]:
        with sheet_lock:
            if force_refresh:
                # main.py and website.py may write to the same spreadsheet from
                # different processes; always allow API refreshes to bypass local cache.
                self.records_cache.pop(title, None)
                self.values_cache.pop(title, None)
            cached = self.records_cache.get(title)
            now_mono = time.monotonic()
            if cached and now_mono - cached[0] < self.records_cache_ttl:
                return [dict(item) for item in cached[1]]
            self.worksheet(title, headers, len(headers))
            try:
                rows = self.get_values(title)
            except Exception:
                if cached:
                    log.warning("Google Sheets read failed for %s; serving cached snapshot", title, exc_info=True)
                    return [dict(item) for item in cached[1]]
                raise
            if not rows:
                records = []
            else:
                names = rows[0]
                records = []
                for row_number, row in enumerate(rows[1:], 2):
                    padded = row + [""] * max(0, len(names) - len(row))
                    item = {names[i]: padded[i] for i in range(len(names))}
                    item["_row"] = row_number
                    records.append(item)
            self.records_cache[title] = (now_mono, records)
            return [dict(item) for item in records]

    def update_status(
        self, title: str, headers: list[str], row_number: int,
        status: str, reviewer: str, reason: str = ""
    ) -> None:
        ws = self.worksheet(title, headers, len(headers))
        # Update the four decision columns in one Sheets API request.
        # Use header positions instead of assuming a fixed layout in legacy sheets.
        decision_values = {
            "Статус": status,
            "Рассмотрел": reviewer,
            "Дата решения": datetime.now(TZ).strftime("%d.%m.%Y %H:%M:%S"),
            "Причина отказа": reason,
        }
        indexes = [headers.index(name) for name in decision_values if name in headers]
        if len(indexes) != len(decision_values):
            raise RuntimeError("В таблице заявок отсутствуют столбцы решения.")
        first_col, last_col = min(indexes) + 1, max(indexes) + 1
        row_values = [""] * (last_col - first_col + 1)
        for name, value in decision_values.items():
            col = headers.index(name) + 1
            row_values[col - first_col] = value
        with sheet_lock:
            ws.update(
                range_name=f"{gspread.utils.rowcol_to_a1(row_number, first_col)}:{gspread.utils.rowcol_to_a1(row_number, last_col)}",
                values=[row_values],
                value_input_option="RAW",
            )
            # Update local snapshots immediately after the write succeeds.
            cached_records = self.records_cache.get(title)
            if cached_records:
                rows = [dict(item) for item in cached_records[1]]
                for item in rows:
                    if int(item.get("_row", 0) or 0) == int(row_number):
                        item.update(decision_values)
                        break
                self.records_cache[title] = (time.monotonic(), rows)
            cached_values = self.values_cache.get(title)
            if cached_values:
                raw_rows = [list(row) for row in cached_values[1]]
                if 0 <= row_number - 1 < len(raw_rows):
                    target = raw_rows[row_number - 1]
                    if len(target) < last_col:
                        target.extend([""] * (last_col - len(target)))
                    for name, value in decision_values.items():
                        target[headers.index(name)] = value
                    self.values_cache[title] = (time.monotonic(), raw_rows)

    def append_journal(self, row: list) -> None:
        self.append(SHEET_JOURNAL, JOURNAL_HEADERS, row)

    def append_verbal(self, row: list) -> None:
        self.append(SHEET_VERBAL, VERBAL_HEADERS, row)

    def update_record(self, title: str, headers: list[str], key_name: str, key_value: str, updates: dict) -> bool:
        records = self.get_records(title, headers)
        record = next((item for item in records if str(item.get(key_name, "")) == str(key_value)), None)
        if not record:
            return False
        row_number = int(record.get("_row", 0))
        if row_number < 2:
            return False
        ws = self.worksheet(title, headers, len(headers))
        current = [str(record.get(header, "")) for header in headers]
        for key, value in updates.items():
            if key in headers:
                current[headers.index(key)] = "" if value is None else str(value)
        end = gspread.utils.rowcol_to_a1(row_number, len(headers))
        with sheet_lock:
            ws.update(range_name=f"A{row_number}:{end}", values=[current[:len(headers)]], value_input_option="RAW")
        self.records_cache.pop(title, None)
        self.values_cache.pop(title, None)
        return True


_sheets: Sheets | None = None
_sheets_init_lock = threading.RLock()


def get_sheets() -> Sheets:
    global _sheets
    with _sheets_init_lock:
        if _sheets is None:
            _sheets = Sheets()
        return _sheets


# ------------------------------------------------------------
# Discord REST API
# ------------------------------------------------------------

DISCORD_API = "https://discord.com/api/v10"
_role_cache_lock = threading.RLock()
_role_cache = {"loaded_at": 0.0, "by_id": {}}


def discord_headers() -> dict:
    if not BOT_TOKEN:
        raise RuntimeError("DISCORD_TOKEN не настроен")
    return {"Authorization": f"Bot {BOT_TOKEN}", "Content-Type": "application/json"}


def discord_request(method: str, endpoint: str, payload: dict | None = None, *, params: dict | None = None):
    response = None
    for attempt in range(4):
        response = requests.request(
            method,
            f"{DISCORD_API}{endpoint}",
            headers=discord_headers(),
            json=payload,
            params=params,
            timeout=20,
        )
        if response.status_code == 429:
            try:
                wait_for = min(float(response.json().get("retry_after", 1.0)), 8.0)
            except Exception:
                wait_for = 1.0
            time.sleep(wait_for)
            continue
        if response.status_code >= 500 and attempt < 3:
            time.sleep(0.5 * (attempt + 1))
            continue
        break
    if response is None:
        raise RuntimeError("Discord API не ответил.")
    if response.status_code == 204:
        return None
    if not response.ok:
        try:
            detail = response.json()
        except Exception:
            detail = response.text[:1000]
        raise RuntimeError(f"Discord API {response.status_code}: {detail}")
    return response.json() if response.content else None


_guild_id_lock = threading.RLock()
def resolve_guild_id() -> int:
    """Use configured GUILD_ID, or discover it from one of the known server channels.

    The old Discord bot used client.guilds and therefore did not need GUILD_ID.
    The website runs as a separate process, so it resolves the same guild through
    the bot token and its configured Discord channel IDs.
    """
    global GUILD_ID
    if GUILD_ID:
        return int(GUILD_ID)
    with _guild_id_lock:
        if GUILD_ID:
            return int(GUILD_ID)
        checked = []
        for channel_id in (NEWS_CHANNEL_ID, APPLICATION_CHANNEL_ID, LEAVE_CHANNEL_ID):
            if not channel_id or str(channel_id) in checked:
                continue
            checked.append(str(channel_id))
            try:
                channel = discord_request("GET", f"/channels/{int(channel_id)}")
                discovered = int((channel or {}).get("guild_id") or 0)
                if discovered:
                    GUILD_ID = discovered
                    log.info("Discord server ID определён автоматически по каналу %s", channel_id)
                    return discovered
            except Exception:
                log.warning("Не удалось определить сервер по Discord-каналу %s", channel_id, exc_info=True)
        raise RuntimeError(
            "Не удалось определить Discord-сервер. Укажи GUILD_ID в .env "
            "или проверь доступ бота к NEWS_CHANNEL_ID / APPLICATION_CHANNEL_ID / LEAVE_CHANNEL_ID."
        )


_member_cache_lock = threading.RLock()
_member_cache: dict[str, tuple[float, dict]] = {}
_MEMBER_CACHE_TTL = 120


def get_guild_member(user_id: str, force: bool = False) -> dict:
    guild_id = resolve_guild_id()
    key = str(user_id)
    now_mono = time.monotonic()
    with _member_cache_lock:
        cached = _member_cache.get(key)
        if not force and cached and now_mono - cached[0] < _MEMBER_CACHE_TTL:
            return dict(cached[1])
    member = discord_request("GET", f"/guilds/{guild_id}/members/{int(user_id)}")
    if not isinstance(member, dict):
        raise RuntimeError("Discord вернул некорректные данные участника.")
    with _member_cache_lock:
        _member_cache[key] = (now_mono, dict(member))
    return member


def invalidate_member_cache(user_id: str) -> None:
    with _member_cache_lock:
        _member_cache.pop(str(user_id), None)


def get_role_ids(member: dict) -> set[int]:
    return {int(role) for role in member.get("roles", [])}


def get_guild_role_map(force: bool = False) -> dict[int, dict]:
    """Возвращает реальные названия/позиции ролей Discord, с коротким кешем."""
    guild_id = resolve_guild_id()
    now_mono = time.monotonic()
    with _role_cache_lock:
        if not force and _role_cache["by_id"] and now_mono - _role_cache["loaded_at"] < 300:
            return dict(_role_cache["by_id"])
    payload = discord_request("GET", f"/guilds/{guild_id}/roles") or []
    role_map = {}
    for role in payload:
        try:
            role_map[int(role["id"])] = {
                "id": int(role["id"]),
                "name": str(role.get("name") or "Без названия"),
                "position": int(role.get("position") or 0),
            }
        except (KeyError, TypeError, ValueError):
            continue
    with _role_cache_lock:
        _role_cache["loaded_at"] = now_mono
        _role_cache["by_id"] = role_map
    return dict(role_map)


ROLE_LABELS = {
    TECH_DEVELOPER_ROLE_ID: "🎮 Тех.Разработчик",
    TESTER_ROLE_ID: "test",
    OWNER_ROLE_ID: "🌟 OWNER 🌟",
    SENIOR_CURATOR_ROLE_ID: "🔥 Старший куратор администрации",
    MOD_ROLE_ID: "🗿 MOD 🗿",
    ADMIN_ROLE_ID: "😈 АДМ",
    EXEC_ADMIN_ROLE_ID: "👾 Исп. Админ",
    APPOINTMENT_ROLE_ID: "Назначение",
}

# В управлении аккаунтами показываем только реальные роли Grand Mobile RP.
# Значения option — Discord role ID, а не старые внутренние профили сайта.
ACCOUNT_ROLE_OPTIONS = {
    TECH_DEVELOPER_ROLE_ID: ROLE_LABELS[TECH_DEVELOPER_ROLE_ID],
    TESTER_ROLE_ID: ROLE_LABELS[TESTER_ROLE_ID],
    OWNER_ROLE_ID: ROLE_LABELS[OWNER_ROLE_ID],
    SENIOR_CURATOR_ROLE_ID: ROLE_LABELS[SENIOR_CURATOR_ROLE_ID],
    MOD_ROLE_ID: ROLE_LABELS[MOD_ROLE_ID],
    ADMIN_ROLE_ID: ROLE_LABELS[ADMIN_ROLE_ID],
    EXEC_ADMIN_ROLE_ID: ROLE_LABELS[EXEC_ADMIN_ROLE_ID],
}
ACCOUNT_MANAGED_ROLE_IDS = set(ACCOUNT_ROLE_OPTIONS)

def account_role_for_member(member: dict) -> tuple[int | None, str]:
    """Return the highest managed server role currently held by a member."""
    held = get_role_ids(member) & ACCOUNT_MANAGED_ROLE_IDS
    if not held:
        return None, "Роль не назначена"
    selected = max(held, key=lambda rid: ROLE_HIERARCHY.get(rid, 0))
    return selected, ACCOUNT_ROLE_OPTIONS[selected]

def replace_account_discord_role(discord_id: str, role_id: int) -> None:
    if role_id not in ACCOUNT_ROLE_OPTIONS:
        raise ValueError("Можно назначить только одну из семи утверждённых ролей Staff Logger.")
    member = get_guild_member(discord_id)
    roles = get_role_ids(member)
    # Не трогаем сторонние роли сервера; заменяем только одну из семи ролей проекта.
    roles.difference_update(ACCOUNT_MANAGED_ROLE_IDS)
    roles.add(role_id)
    update_member_roles(discord_id, roles)
    invalidate_member_cache(discord_id)
    with _admin_members_lock:
        _admin_members_cache["at"] = 0

def role_names(role_ids: set[int]) -> list[str]:
    try:
        role_map = get_guild_role_map()
    except Exception:
        log.exception("Не удалось получить названия ролей Discord")
        role_map = {}
    found = []
    for rid in role_ids:
        item = role_map.get(rid)
        if item:
            found.append((item["position"], ROLE_LABELS.get(rid, item["name"])))
        elif rid in ROLE_LABELS:
            found.append((ROLE_HIERARCHY.get(rid, 0), ROLE_LABELS[rid]))
    found.sort(key=lambda item: (-item[0], item[1].casefold()))
    return [item[1] for item in found]


def role_allowed(role_ids: set[int]) -> bool:
    return bool(role_ids & SITE_ACCESS_ROLE_IDS)


def highest_role_level(role_ids: set[int]) -> int:
    return max((ROLE_HIERARCHY.get(role_id, 0) for role_id in role_ids), default=0)


def can_manage_staff(actor_roles: set[int], target_roles: set[int]) -> tuple[bool, str]:
    if TECH_DEVELOPER_ROLE_ID in actor_roles:
        return True, ""
    if TESTER_ROLE_ID in target_roles or TECH_DEVELOPER_ROLE_ID in target_roles:
        return False, "Техразработчика и TEST может снимать только техразработчик."
    if OWNER_ROLE_ID in target_roles:
        return False, "Роль OWNER защищена от снятия этим уровнем доступа."
    actor_level = highest_role_level(actor_roles)
    target_level = highest_role_level(target_roles)
    if actor_level <= 0 or actor_level <= target_level:
        return False, "Нельзя снимать администратора с равной или более высокой должностью."
    if actor_level < ROLE_HIERARCHY.get(SENIOR_CURATOR_ROLE_ID, 80):
        return False, "Снимать административные роли может старший куратор, OWNER или техразработчик."
    return True, ""


def can_assign_role(actor_roles: set[int], role_id: int) -> tuple[bool, str]:
    """Разрешает кадровое назначение только на должность строго ниже своей."""
    actor_level = highest_role_level(actor_roles)
    role_level = ROLE_HIERARCHY.get(int(role_id), 0)
    if actor_level < ROLE_HIERARCHY.get(SENIOR_CURATOR_ROLE_ID, 80):
        return False, "Назначать и повышать сотрудников может старший администратор и выше."
    if role_id not in ROLE_HIERARCHY or role_level <= 0:
        return False, "Эту роль нельзя использовать для назначения в администрацию."
    if role_level >= actor_level:
        return False, "Можно назначать только на должность ниже собственной."
    return True, ""


def is_tech_roles(role_ids: set[int]) -> bool:
    return bool(TECH_DEVELOPER_ROLE_ID and TECH_DEVELOPER_ROLE_ID in role_ids)


def is_owner_roles(role_ids: set[int]) -> bool:
    return bool(OWNER_ROLE_ID and OWNER_ROLE_ID in role_ids)


def can_punish_roles(actor_id: str, actor_roles: set[int], target_id: str, target_roles: set[int]) -> tuple[bool, str]:
    if str(actor_id) == str(target_id):
        return False, "Нельзя наказать самого себя."
    target_is_tech = bool(TECH_DEVELOPER_ROLE_ID and TECH_DEVELOPER_ROLE_ID in target_roles)
    target_is_owner = bool(OWNER_ROLE_ID and OWNER_ROLE_ID in target_roles)
    target_is_tester = bool(TESTER_ROLE_ID and TESTER_ROLE_ID in target_roles)
    if is_tech_roles(actor_roles):
        return True, ""
    if target_is_tech:
        return False, "Наказать техразработчика может только техразработчик."
    if target_is_tester:
        return False, "Наказать тестера может только техразработчик."
    if is_owner_roles(actor_roles):
        if target_is_owner:
            return False, "OWNER не может наказывать другого OWNER."
        return True, ""
    if target_is_owner:
        return False, "Наказать OWNER может только техразработчик."
    if target_roles & PROTECTED_ROLE_IDS:
        return False, "У участника защищённая роль."
    if not (actor_roles & PUNISHER_ROLE_IDS):
        return False, "У тебя нет прав на выдачу наказаний."
    if SENIOR_CURATOR_ROLE_ID in actor_roles and SENIOR_CURATOR_ROLE_ID in target_roles:
        return False, "Старший куратор не может наказывать другого старшего куратора."
    return True, ""


def current_identity() -> dict | None:
    account_id = session.get("website_account_id")
    if not account_id:
        return None
    with db_connect() as db:
        account = db.execute(
            "SELECT * FROM website_accounts WHERE id=? AND enabled=1", (account_id,)
        ).fetchone()
    if not account:
        session.clear()
        return None
    user_id = str(account["discord_id"])
    try:
        member = get_guild_member(user_id)
        roles = get_role_ids(member)
    except Exception:
        log.exception("Не удалось проверить участника Discord при авторизации")
        session.clear()
        return None
    account_role = str(account["role"] or "Администратор")
    is_tech = TECH_DEVELOPER_ROLE_ID in roles or (user_id == INITIAL_TECH_DISCORD_ID and str(account["username"]) == INITIAL_TECH_USERNAME)
    is_owner = OWNER_ROLE_ID in roles
    is_senior = SENIOR_CURATOR_ROLE_ID in roles
    if not is_tech and not is_owner and not is_senior and not role_allowed(roles):
        session.clear()
        return None
    username = str(account["username"])
    user = member.get("user", {})
    avatar_hash = user.get("avatar")
    avatar_url = (
        f"https://cdn.discordapp.com/avatars/{user_id}/{avatar_hash}.png?size=128"
        if avatar_hash else f"https://cdn.discordapp.com/embed/avatars/{int(user_id) % 6}.png"
    )
    display_name = member.get("nick") or user.get("global_name") or user.get("username") or username
    is_test = TESTER_ROLE_ID in roles
    is_mod = MOD_ROLE_ID in roles and not (is_tech or is_owner or is_senior or is_test)
    can_review = is_tech or is_owner or is_senior
    return {
        "id": user_id,
        "username": username,
        "display_name": display_name,
        "avatar_url": avatar_url,
        "roles": roles,
        "role_names": role_names(roles),
        "member": member,
        "is_tech": is_tech,
        "is_root_tech": is_tech,
        "is_owner": is_owner,
        "is_senior": is_senior,
        "is_test": is_test,
        "is_mod": is_mod,
        "can_view_staff": True,
        "can_manage_staff": is_tech or is_owner or is_senior,
        "can_review_leaves": is_tech or is_owner or is_senior,
        "can_view_sheets": is_tech,
        "can_review": can_review,
        "can_review_applications": can_review or APPLICATION_REVIEW_ROLE_ID in roles,
        "can_punish": bool(roles & PUNISHER_ROLE_IDS),
        "account_role": account_role,
        "account_id": int(account["id"]),
        "must_change_password": bool(account["must_change_password"]),
    }


def require_login():
    identity = current_identity()
    if identity is None:
        return None, (jsonify({"error": "Войди по логину и паролю."}), 401)
    return identity, None


def password_login_enabled() -> bool:
    with db_connect() as db:
        row = db.execute(
            "SELECT setting_value FROM website_settings WHERE setting_key='password_login_enabled'"
        ).fetchone()
        return bool(row and row[0] == "1")


def set_password_login_enabled(enabled: bool) -> None:
    with db_connect() as db:
        db.execute(
            "INSERT INTO website_settings(setting_key,setting_value) VALUES('password_login_enabled',?) "
            "ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value",
            ("1" if enabled else "0",)
        )
    try:
        sync_site_setting("password_login_enabled", "1" if enabled else "0")
    except Exception:
        log.exception("Could not mirror password login setting to Google Sheets")


# ------------------------------------------------------------
# Локальная авторизация сайта (без Discord OAuth)
# ------------------------------------------------------------

@app.get("/login")
def login():
    return redirect(url_for("index"))


@app.get("/oauth/login")
def oauth_login():
    if not OAUTH_ENABLED:
        return "Discord OAuth не настроен. Заполни DISCORD_CLIENT_ID, DISCORD_CLIENT_SECRET и DISCORD_REDIRECT_URI в .env.", 503
    state = secrets.token_urlsafe(32)
    session["oauth_state"] = state
    params = {
        "client_id": DISCORD_CLIENT_ID,
        "redirect_uri": DISCORD_REDIRECT_URI,
        "response_type": "code",
        "scope": "identify",
        "state": state,
        
    }
    from urllib.parse import urlencode
    return redirect("https://discord.com/oauth2/authorize?" + urlencode(params))


@app.get("/oauth/callback")
def oauth_callback():
    if not OAUTH_ENABLED:
        return "Discord OAuth не настроен.", 503
    code = request.args.get("code", "")
    state = request.args.get("state", "")
    expected = session.pop("oauth_state", "")
    if not code or not expected or not secrets.compare_digest(state, expected):
        return "Не удалось подтвердить Discord OAuth. Вернись на страницу входа и попробуй снова.", 400
    try:
        token_response = requests.post(
            "https://discord.com/api/v10/oauth2/token",
            data={"client_id": DISCORD_CLIENT_ID, "client_secret": DISCORD_CLIENT_SECRET,
                  "grant_type": "authorization_code", "code": code, "redirect_uri": DISCORD_REDIRECT_URI},
            headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=20,
        )
        token_response.raise_for_status()
        access_token = token_response.json()["access_token"]
        user_response = requests.get(
            "https://discord.com/api/v10/users/@me",
            headers={"Authorization": f"Bearer {access_token}"}, timeout=20,
        )
        user_response.raise_for_status()
        discord_user = user_response.json()
        discord_id = str(discord_user["id"])
        member = get_guild_member(discord_id)
        roles = get_role_ids(member)
        if not role_allowed(roles):
            return "У твоего Discord-аккаунта нет роли для входа в Staff Logger.", 403
        created_account = False
        created_account = False
        with db_connect() as db:
            account_any = db.execute("SELECT * FROM website_accounts WHERE discord_id=?", (discord_id,)).fetchone()
            if account_any and not int(account_any["enabled"]):
                return "Доступ к Staff Logger для этого Discord-аккаунта отключён техразработчиком.", 403
            account = account_any
            if not account:
                created_account = True
                username_base = "discord_" + discord_id
                password = secrets.token_urlsafe(48)
                role = "Техразработчик" if TECH_DEVELOPER_ROLE_ID in roles else ("Владелец" if OWNER_ROLE_ID in roles else "Администратор")
                db.execute(
                    "INSERT INTO website_accounts(username,password_hash,discord_id,created_by,created_at,enabled,role,must_change_password) VALUES(?,?,?,?,?,1,?,0)",
                    (username_base, generate_password_hash(password), discord_id, "discord-oauth", datetime.now(TZ).isoformat(), role),
                )
                account = db.execute("SELECT * FROM website_accounts WHERE discord_id=? AND enabled=1", (discord_id,)).fetchone()
        session.clear()
        session["website_account_id"] = int(account["id"])
        if created_account:
            try:
                sync_account_to_sheets(int(account["id"]))
            except Exception:
                log.exception("New OAuth account mirror to Google Sheets failed")
        session["username"] = str(account["username"])
        session["csrf"] = secrets.token_urlsafe(32)
        session.permanent = True
        return redirect(url_for("index"))
    except Exception as exc:
        log.exception("Discord OAuth callback failed")
        return f"Ошибка входа через Discord: {str(exc)[:300]}", 502


@app.post("/account/login")
def account_login():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    with db_connect() as db:
        account = db.execute(
            "SELECT * FROM website_accounts WHERE username=? AND enabled=1",
            (username,)
        ).fetchone()
    if not account or not check_password_hash(account["password_hash"], password):
        log.warning("Website login rejected for username=%r (account_found=%s)", username, bool(account))
        return redirect(url_for("index", login_error="1"))
    session.clear()
    session["website_account_id"] = int(account["id"])
    session["username"] = username
    session["csrf"] = secrets.token_urlsafe(32)
    session.permanent = True
    return redirect(url_for("index"))


@app.post("/account/change-password")
def account_change_password():
    account_id = session.get("website_account_id")
    if not account_id:
        return redirect(url_for("index"))
    current_password = request.form.get("current_password", "")
    new_password = request.form.get("new_password", "")
    if len(new_password) < 12:
        return "Новый пароль должен содержать минимум 12 символов.", 400
    with db_connect() as db:
        account = db.execute("SELECT * FROM website_accounts WHERE id=? AND enabled=1", (account_id,)).fetchone()
        if not account or not check_password_hash(account["password_hash"], current_password):
            return "Текущий пароль указан неверно.", 403
        db.execute(
            "UPDATE website_accounts SET password_hash=?,must_change_password=0 WHERE id=?",
            (generate_password_hash(new_password), account_id)
        )
    try:
        sync_account_to_sheets(int(account_id))
    except Exception:
        log.exception("Password hash mirror to Google Sheets failed")
    return redirect(url_for("index", password_changed="1"))


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


# ------------------------------------------------------------
# Безопасность API и служебные функции
# ------------------------------------------------------------

def check_csrf() -> bool:
    supplied = request.headers.get("X-CSRFToken") or request.form.get("csrf_token", "")
    expected = session.get("csrf", "")
    return bool(supplied and expected and secrets.compare_digest(supplied, expected))


def csrf_error():
    return jsonify({"error": "CSRF-проверка не пройдена. Обнови страницу."}), 403


def find_sheet_record(title: str, headers: list[str], key: str, value: str, force_refresh: bool = False) -> dict | None:
    records = get_sheets().get_records(title, headers, force_refresh=force_refresh)
    for item in records:
        if str(item.get(key, "")) == str(value):
            return item
    return None


def add_discord_history(user_id: str, name: str, text: str) -> None:
    record_history(user_id, name, f"[{datetime.now(TZ).strftime('%d.%m.%Y %H:%M:%S')}] {text}")
    try:
        sync_person_log_to_sheet(user_id)
    except Exception as exc:
        log.exception("Не удалось синхронизировать историю в Google Sheets")
        record_system("ERROR", "Синхронизация истории с сайтом", str(exc))


def send_dm(user_id: str, content: str) -> None:
    dm = discord_request("POST", "/users/@me/channels", {"recipient_id": str(user_id)})
    discord_request("POST", f"/channels/{dm['id']}/messages", {"content": content[:1900]})


def post_news(content: str) -> str:
    message = discord_request("POST", f"/channels/{NEWS_CHANNEL_ID}/messages", {"content": content[:1900]})
    return message.get("id", "")


def require_csrf_and_login():
    identity, error = require_login()
    if error:
        return None, error
    if not check_csrf():
        return None, csrf_error()
    return identity, None


# ------------------------------------------------------------
# Автоматический импорт заявок из заданных Discord-каналов
# ------------------------------------------------------------

_channel_sync_lock = threading.RLock()
_channel_sync_cache: dict[str, float] = {}

# Заявки синхронизируются отдельным фоновым потоком. HTTP-запросы сайта
# читают только этот готовый снимок и никогда не ждут Discord или Google Sheets.
APPLICATION_SYNC_INTERVAL_SEC = max(15, min(300, env_int("APPLICATION_SYNC_INTERVAL_SEC", 20)))
_applications_snapshot_lock = threading.RLock()
_applications_snapshot = {
    "items": [],
    "records": [],
    "updated_at": 0.0,
    "sync_started_at": 0.0,
    "sync_running": False,
    "last_error": "",
    "last_imported": 0,
    "loaded": False,
}
_applications_refresh_event = threading.Event()


def _message_text(message: dict) -> str:
    parts = [str(message.get("content") or "")]
    for embed in message.get("embeds") or []:
        if embed.get("title"):
            parts.append(str(embed["title"]))
        if embed.get("description"):
            parts.append(str(embed["description"]))
        for field in embed.get("fields") or []:
            parts.append(f"{field.get('name', '')}: {field.get('value', '')}")
    return "\n".join(x for x in parts if x).strip()


def _fetch_simple_channel_messages(channel_id: int, max_pages: int = 25) -> list[dict]:
    """Fetch ordinary messages from a text/news channel with cursor pagination."""
    messages: list[dict] = []
    before = None
    for _ in range(max_pages):
        params = {"limit": 100}
        if before:
            params["before"] = before
        batch = discord_request("GET", f"/channels/{int(channel_id)}/messages", params=params) or []
        if not batch:
            break
        if not isinstance(batch, list):
            raise RuntimeError(f"Discord вернул некорректный список сообщений канала {channel_id}.")
        for item in batch:
            if isinstance(item, dict):
                item = dict(item)
                item["channel_id"] = str(channel_id)
                messages.append(item)
        if len(batch) < 100:
            break
        next_before = str(batch[-1].get("id", ""))
        if not next_before or next_before == before:
            break
        before = next_before
    return messages


def _fetch_archived_threads(parent_id: int, privacy: str, max_pages: int = 10) -> list[dict]:
    """Fetch archived public/private threads. Private threads may be unavailable to the bot."""
    result: list[dict] = []
    before = None
    for _ in range(max_pages):
        params = {"limit": 100}
        if before:
            params["before"] = before
        payload = discord_request(
            "GET",
            f"/channels/{int(parent_id)}/threads/archived/{privacy}",
            params=params,
        ) or {}
        if not isinstance(payload, dict):
            break
        batch = payload.get("threads") or []
        if not isinstance(batch, list) or not batch:
            break
        result.extend(item for item in batch if isinstance(item, dict))
        if not payload.get("has_more"):
            break
        stamps = [
            str((item.get("thread_metadata") or {}).get("archive_timestamp", ""))
            for item in batch
            if (item.get("thread_metadata") or {}).get("archive_timestamp")
        ]
        next_before = min(stamps) if stamps else ""
        if not next_before or next_before == before:
            break
        before = next_before
    return result


def _fetch_channel_messages(channel_id: int, max_pages: int = 25, scan_application_siblings: bool = False) -> list[dict]:
    """Fetch submissions from a text channel, category, forum, or a specific forum post.

    APPLICATION_CHANNEL_ID has historically pointed at the "how to fill the form"
    post in some servers rather than the parent forum channel. Discord represents a
    forum post as a thread (channel type 11), so we must walk up to its parent forum
    and scan sibling posts. For a normal guide channel, scan all compatible siblings
    in the same category; do not rely only on channel names because the intake channel
    may have a custom name.
    """
    global _application_scan_debug
    if not channel_id:
        return []

    guild_id = resolve_guild_id()
    configured_id = int(channel_id)
    source_channels: list[int] = []
    source_info: dict[int, dict] = {}
    errors: list[str] = []
    channel_counts: dict[str, int] = {}
    discovered_category = 0
    configured_info: dict = {}
    configured_type = -1
    excluded_guide_thread_id = 0
    allowed_types = {0, 5, 15, 16}  # text, announcement, forum, media

    def add_source(item: dict | None, fallback_id: int = 0) -> None:
        if not isinstance(item, dict):
            return
        try:
            item_id = int(item.get("id") or fallback_id or 0)
            item_type = int(item.get("type", -1))
        except (TypeError, ValueError):
            return
        if not item_id:
            return
        if item_type not in allowed_types:
            return
        if item_id not in source_info:
            source_channels.append(item_id)
            source_info[item_id] = dict(item)

    try:
        configured_info = discord_request("GET", f"/channels/{configured_id}") or {}
        configured_type = int(configured_info.get("type", -1))
        if configured_type == 11:
            # The configured ID is a forum/text thread itself (often a pinned guide post).
            # Its parent is the actual forum/text channel containing other submissions.
            excluded_guide_thread_id = configured_id
            parent_id = int(configured_info.get("parent_id") or 0)
            if parent_id:
                parent_info = discord_request("GET", f"/channels/{parent_id}") or {}
                add_source(parent_info, parent_id)
                discovered_category = int(parent_info.get("parent_id") or 0)
        elif configured_type == 4:
            # The configured ID is a category: include all text, announcement, forum and media children.
            discovered_category = configured_id
        else:
            add_source(configured_info, configured_id)
            discovered_category = int(configured_info.get("parent_id") or 0)

        if scan_application_siblings:
            # Also inspect the containing category. This handles a guide channel ID
            # while actual applications are posted to a differently named sibling.
            if discovered_category:
                guild_channels = discord_request("GET", f"/guilds/{guild_id}/channels") or []
                if not isinstance(guild_channels, list):
                    raise RuntimeError("Discord вернул некорректный список каналов сервера.")
                for item in guild_channels:
                    try:
                        if int(item.get("parent_id") or 0) == discovered_category and int(item.get("type", -1)) in allowed_types:
                            add_source(item)
                    except (TypeError, ValueError, AttributeError):
                        continue
            elif configured_type not in {4, 11}:
                # No category information: search the guild for clearly named application intake channels.
                guild_channels = discord_request("GET", f"/guilds/{guild_id}/channels") or []
                if isinstance(guild_channels, list):
                    for item in guild_channels:
                        try:
                            if int(item.get("type", -1)) in allowed_types and _APPLICATION_CHANNEL_NAME_RE.search(str(item.get("name", ""))):
                                add_source(item)
                        except (TypeError, ValueError, AttributeError):
                            continue

        # When configured ID is a category, all children were added above.
        if configured_type == 4 and scan_application_siblings and not source_channels:
            raise RuntimeError(f"В категории Discord {configured_id} не найдено текстовых или форумных каналов.")
    except Exception as exc:
        errors.append(f"Не удалось определить каналы заявок: {exc}")

    collected: list[dict] = []
    seen_messages: set[str] = set()
    seen_threads: dict[str, dict] = {}

    # Ordinary text/news messages. Forum/media/category/thread channels are handled as threads below.
    for source_id in source_channels:
        meta = source_info.get(source_id, {})
        try:
            source_type = int(meta.get("type", -1))
            if source_type in {4, 11, 15, 16}:
                channel_counts[str(source_id)] = 0
                continue
            fetched = _fetch_simple_channel_messages(source_id, max_pages=max_pages)
            channel_counts[str(source_id)] = len(fetched)
            for message in fetched:
                message_id = str(message.get("id", ""))
                if not message_id or message_id in seen_messages:
                    continue
                message["channel_name"] = str(meta.get("name") or "")
                message["source_channel_type"] = source_type
                seen_messages.add(message_id)
                collected.append(message)
        except Exception as exc:
            errors.append(f"Канал {source_id} ({meta.get('name', 'без названия')}): {exc}")

    # Active threads for all discovered forum/text channels.
    try:
        active = discord_request("GET", f"/guilds/{guild_id}/threads/active") or {}
        active_threads = active.get("threads", []) if isinstance(active, dict) else []
        for thread in active_threads if isinstance(active_threads, list) else []:
            try:
                parent = int(thread.get("parent_id") or 0)
                tid = str(thread.get("id", ""))
                if parent in source_info and tid:
                    seen_threads[tid] = thread
            except (TypeError, ValueError, AttributeError):
                continue
    except Exception as exc:
        errors.append(f"Не удалось получить активные ветки Discord: {exc}")

    # Archived forum posts and archived text-channel threads. This also discovers old applications.
    for parent_id in source_channels:
        parent_type = int(source_info.get(parent_id, {}).get("type", -1))
        if parent_type not in {0, 5, 15, 16}:
            continue
        for privacy in ("public", "private"):
            try:
                for thread in _fetch_archived_threads(parent_id, privacy):
                    tid = str(thread.get("id", ""))
                    if tid:
                        seen_threads[tid] = thread
            except Exception as exc:
                # Private archive access is optional; public archive errors are surfaced in diagnostics.
                if privacy == "public":
                    errors.append(f"Архив {privacy} канала {parent_id}: {exc}")
                else:
                    log.debug("Private archived threads unavailable for %s: %s", parent_id, exc)

    # Forum post starters and their replies must both be scanned. In a forum thread,
    # replies usually have no message_reference, so _thread_id links them to the starter.
    for thread_id, thread in seen_threads.items():
        thread_messages: list[dict] = []
        starter = None
        try:
            candidate = discord_request("GET", f"/channels/{thread_id}/messages/{thread_id}")
            if isinstance(candidate, dict) and str(candidate.get("id", "")) == thread_id:
                starter = candidate
        except Exception:
            pass
        try:
            thread_messages = _fetch_simple_channel_messages(int(thread_id), max_pages=max_pages)
        except Exception as exc:
            log.debug("Не удалось прочитать сообщения ветки %s: %s", thread_id, exc)
        if starter is None:
            starter = next((item for item in thread_messages if str(item.get("id", "")) == thread_id), None)
        if starter is None and thread_messages:
            humans = [item for item in thread_messages if not (item.get("author") or {}).get("bot")]
            if humans:
                starter = sorted(humans, key=lambda x: int(x.get("id", 0)))[0]
        if isinstance(starter, dict):
            starter_id = str(starter.get("id", ""))
            if starter_id and not any(str(item.get("id", "")) == starter_id for item in thread_messages):
                thread_messages.append(dict(starter))
        else:
            starter_id = ""

        parent_id = int(thread.get("parent_id") or 0)
        parent_meta = source_info.get(parent_id, {})
        for thread_message in thread_messages:
            if not isinstance(thread_message, dict):
                continue
            item = dict(thread_message)
            message_id = str(item.get("id", ""))
            if not message_id or message_id in seen_messages:
                continue
            item["channel_id"] = thread_id
            item["_thread_id"] = thread_id
            item["_thread_parent_id"] = str(parent_id)
            item["_thread_starter"] = bool(starter_id and message_id == starter_id)
            item["channel_name"] = str(parent_meta.get("name") or thread.get("name") or "")
            item["source_channel_type"] = int(parent_meta.get("type", -1))
            seen_messages.add(message_id)
            collected.append(item)

    # Keep a structured diagnostic snapshot; a 200 response with zero imports must not conceal scan failures.
    scan_snapshot = {
        "configured_channel_id": str(configured_id),
        "configured_channel_type": configured_type,
        "category_id": str(discovered_category or ""),
        "channels": [
            {"id": str(cid), "name": str(meta.get("name") or ""), "type": int(meta.get("type", -1))}
            for cid, meta in source_info.items()
        ],
        "message_counts": channel_counts,
        "threads_found": len(seen_threads),
        "messages_found": len(collected),
        "errors": errors[:12],
    }
    with _application_scan_debug_lock:
        _application_scan_debug = scan_snapshot

    if not collected and errors:
        raise RuntimeError("; ".join(errors[:4]))
    collected.sort(key=lambda item: int(item.get("id", 0) or 0))
    return collected

def _already_synced(channel_id: int, message_id: str) -> bool:
    with db_connect() as db:
        return db.execute(
            "SELECT 1 FROM synced_discord_messages WHERE channel_id=? AND message_id=?",
            (str(channel_id), str(message_id))
        ).fetchone() is not None


def _mark_synced(channel_id: int, message_id: str) -> None:
    with db_connect() as db:
        db.execute(
            "INSERT OR IGNORE INTO synced_discord_messages(channel_id,message_id,synced_at) VALUES(?,?,?)",
            (str(channel_id), str(message_id), datetime.now(TZ).isoformat())
        )


def _extract_discord_id(message: dict, text_value: str) -> str:
    # Заявка в канале подаётся от имени автора сообщения. Сначала ищем явно
    # подписанный Discord ID, затем берём автора; случайные упоминания в тексте
    # заявки не должны подменять кандидата.
    explicit = re.search(r"(?:discord\s*id|id\s*discord|ваш\s*дс|ваш\s*discord)\s*[:：-]?\s*(\d{17,20})", text_value, re.I)
    if explicit:
        return explicit.group(1)
    author = message.get("author") or {}
    author_id = str(author.get("id", ""))
    if author_id.isdigit() and 17 <= len(author_id) <= 20 and not author.get("bot"):
        return author_id
    mention = re.search(r"<@!?(\d{17,20})>", text_value)
    return mention.group(1) if mention else ""


def _application_records_to_items(records: list[dict]) -> list[dict]:
    items = []
    for record in records:
        requirements = _application_requirements(record.get("Текст заявки", ""))
        try:
            row_number = int(record.get("_row", 0) or 0)
        except (TypeError, ValueError):
            row_number = 0
        items.append({
            "id": str(record.get("ID сообщения", "")),
            "user_id": str(record.get("Discord ID", "")),
            "discord": str(record.get("Discord", "")),
            "date": str(record.get("Дата подачи", "")),
            "status": str(record.get("Статус", "Ожидает рассмотрения") or "Ожидает рассмотрения"),
            "reviewed_by": str(record.get("Рассмотрел", "")),
            "decision_date": str(record.get("Дата решения", "")),
            "reason": str(record.get("Причина отказа", "")),
            "row_number": row_number,
            "requirements_complete": bool(requirements.get("complete", False)),
            "missing_fields": requirements.get("missing", []),
        })
    items.reverse()
    return items


def _publish_application_snapshot(records: list[dict], *, last_imported: int | None = None) -> None:
    items = _application_records_to_items(records)
    with _applications_snapshot_lock:
        _applications_snapshot["items"] = items
        _applications_snapshot["records"] = [dict(record) for record in records]
        _applications_snapshot["updated_at"] = time.time()
        _applications_snapshot["loaded"] = True
        if last_imported is not None:
            _applications_snapshot["last_imported"] = int(last_imported)


def _application_snapshot_payload() -> dict:
    with _applications_snapshot_lock:
        return {
            "items": [dict(item) for item in _applications_snapshot["items"]],
            "total": len(_applications_snapshot["items"]),
            "channel_id": str(APPLICATION_CHANNEL_ID),
            "sync_running": bool(_applications_snapshot["sync_running"]),
            "updated_at": _applications_snapshot["updated_at"],
            "sync_started_at": _applications_snapshot["sync_started_at"],
            "last_error": _applications_snapshot["last_error"],
            "last_imported": _applications_snapshot["last_imported"],
            "loaded": bool(_applications_snapshot["loaded"]),
        }


def _queue_application_sync() -> None:
    # The worker coalesces repeated clicks into one next background pass.
    _applications_refresh_event.set()


# Минимальные обязательные поля заявки на администратора.
APPLICATION_REQUIRED_FIELDS = [
    ("Никнейм", ("никнейм", "ник", "игровой ник", "nickname")),
    ("Были ли наказания на нашем сервере", ("были ли наказания на нашем сервере", "были ли наказания", "наказания на нашем сервере", "наказывали ли")),
    ("Не иметь активных наказаний на проекте", ("не иметь активных наказаний на проекте", "активные наказания на проекте", "есть ли активные наказания", "активных наказаний")),
    ("Ваше имя", ("ваше имя", "имя")),
    ("Страна и часовой пояс", ("страна и часовой пояс", "страна", "часовой пояс", "страна/часовой пояс")),
    ("Ваш возраст", ("ваш возраст", "возраст")),
    ("Чем увлекаетесь? (хобби)", ("чем увлекаетесь", "хобби", "увлечения")),
    ("Почему хотите встать на пост администрации?", ("почему хотите встать на пост администрации", "почему хотите стать администратором", "почему хотите в администрацию", "почему хотите")),
]


def _application_requirements(text_value: str) -> dict:
    """Check only presence of the eight mandatory answers; extra questions are ignored."""
    normalized = str(text_value or "").replace("\r", "")
    lines = [line.strip() for line in normalized.split("\n") if line.strip()]

    def clean_label(value: str) -> str:
        value = value.casefold().replace("ё", "е")
        value = re.sub(r"^\s*\d+\s*[.)]\s*", "", value)
        value = value.replace("**", "").replace("__", "").replace("`", "")
        value = re.sub(r"[?!.,:：()\[\]{}—–-]", " ", value)
        return re.sub(r"\s+", " ", value).strip()

    present = []
    missing = []
    for title, aliases in APPLICATION_REQUIRED_FIELDS:
        found = False
        for line in lines:
            clean = re.sub(r"^[\s>*•—–-]+", "", line).strip()
            if ":" not in clean and "：" not in clean:
                continue
            label, answer = re.split(r"[:：]", clean, maxsplit=1)
            if not answer.strip():
                continue
            normalized_label = clean_label(label)
            for alias in aliases:
                normalized_alias = clean_label(alias)
                if normalized_label == normalized_alias or normalized_label.startswith(normalized_alias + " "):
                    found = True
                    break
            if found:
                break
        (present if found else missing).append(title)
    return {"complete": not missing, "present": present, "missing": missing, "required_count": len(APPLICATION_REQUIRED_FIELDS)}



def _parse_date_value(raw: str):
    raw = raw.strip().strip(".,;:)")
    for fmt in ("%d.%m.%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            pass
    return None


def _parse_leave_form(text_value: str):
    """Returns (start, end, reason, error); accepts one legacy end-date field."""
    date_tokens = re.findall(r"(?<!\d)(\d{2}[./-]\d{2}[./-]\d{4}|\d{4}-\d{2}-\d{2})(?!\d)", text_value)
    dates = [_parse_date_value(token.replace("/", ".")) for token in date_tokens]
    dates = [value for value in dates if value]
    today = datetime.now(TZ).date()
    start = dates[0] if len(dates) >= 2 else today
    end = dates[-1] if dates else None
    reason_match = re.search(r"(?:причина|reason)\s*[:：-]\s*(.+?)(?=\n\s*[^\n:]{1,50}\s*[:：]|$)", text_value, re.I | re.S)
    reason = reason_match.group(1).strip() if reason_match else ""
    if not end:
        return None, None, reason, "Не найдена дата окончания отпуска."
    if start > end:
        return start, end, reason, "Дата начала позже даты окончания."
    if end < today:
        return start, end, reason, "Дата окончания отпуска не может быть в прошлом."
    if start < today:
        return start, end, reason, "Дата начала отпуска не может быть в прошлом."
    if (end - start).days > 6:
        return start, end, reason, "Максимальная продолжительность отпуска — 7 календарных дней."
    if not reason:
        return start, end, reason, "Не указана причина отпуска."
    return start, end, reason, ""


def _store_unrecognized(channel_id: int, message: dict, text_value: str, reason: str) -> None:
    try:
        get_sheets().append(
            "Нераспознанные сообщения",
            ["Дата", "Канал ID", "Сообщение ID", "Автор ID", "Текст", "Причина"],
            [datetime.now(TZ).strftime("%d.%m.%Y %H:%M:%S"), str(channel_id), str(message.get("id", "")),
             str((message.get("author") or {}).get("id", "")), text_value[:3500], reason]
        )
    except Exception:
        log.exception("Не удалось сохранить нераспознанное сообщение")


_APPLICATION_CHANNEL_NAME_RE = re.compile(
    r"заяв|анк|application|candidate|кандидат|форма|form|подач|прием|приём|набор|админ|staff|apply|adm",
    re.I,
)
_application_scan_debug: dict = {}
_application_scan_debug_lock = threading.RLock()


def _fetch_channel_messages(channel_id: int, max_pages: int = 25, scan_application_siblings: bool = False, scan_archives: bool = True) -> list[dict]:
    """Fetch submissions from a text channel, category, forum, or a specific forum post.

    APPLICATION_CHANNEL_ID has historically pointed at the "how to fill the form"
    post in some servers rather than the parent forum channel. Discord represents a
    forum post as a thread (channel type 11), so we must walk up to its parent forum
    and scan sibling posts. For a normal guide channel, scan all compatible siblings
    in the same category; do not rely only on channel names because the intake channel
    may have a custom name.
    """
    global _application_scan_debug
    if not channel_id:
        return []

    guild_id = resolve_guild_id()
    configured_id = int(channel_id)
    source_channels: list[int] = []
    source_info: dict[int, dict] = {}
    errors: list[str] = []
    channel_counts: dict[str, int] = {}
    discovered_category = 0
    configured_info: dict = {}
    configured_type = -1
    excluded_guide_thread_id = 0
    allowed_types = {0, 5, 15, 16}  # text, announcement, forum, media

    def add_source(item: dict | None, fallback_id: int = 0) -> None:
        if not isinstance(item, dict):
            return
        try:
            item_id = int(item.get("id") or fallback_id or 0)
            item_type = int(item.get("type", -1))
        except (TypeError, ValueError):
            return
        if not item_id:
            return
        if item_type not in allowed_types:
            return
        if item_id not in source_info:
            source_channels.append(item_id)
            source_info[item_id] = dict(item)

    try:
        configured_info = discord_request("GET", f"/channels/{configured_id}") or {}
        configured_type = int(configured_info.get("type", -1))
        if configured_type == 11:
            # The configured ID is a forum/text thread itself (often a pinned guide post).
            # Its parent is the actual forum/text channel containing other submissions.
            excluded_guide_thread_id = configured_id
            parent_id = int(configured_info.get("parent_id") or 0)
            if parent_id:
                parent_info = discord_request("GET", f"/channels/{parent_id}") or {}
                add_source(parent_info, parent_id)
                discovered_category = int(parent_info.get("parent_id") or 0)
        elif configured_type == 4:
            # The configured ID is a category: include all text, announcement, forum and media children.
            discovered_category = configured_id
        else:
            add_source(configured_info, configured_id)
            discovered_category = int(configured_info.get("parent_id") or 0)

        if scan_application_siblings:
            # Also inspect the containing category. This handles a guide channel ID
            # while actual applications are posted to a differently named sibling.
            if discovered_category:
                guild_channels = discord_request("GET", f"/guilds/{guild_id}/channels") or []
                if not isinstance(guild_channels, list):
                    raise RuntimeError("Discord вернул некорректный список каналов сервера.")
                for item in guild_channels:
                    try:
                        if int(item.get("parent_id") or 0) == discovered_category and int(item.get("type", -1)) in allowed_types:
                            add_source(item)
                    except (TypeError, ValueError, AttributeError):
                        continue
            elif configured_type not in {4, 11}:
                # No category information: search the guild for clearly named application intake channels.
                guild_channels = discord_request("GET", f"/guilds/{guild_id}/channels") or []
                if isinstance(guild_channels, list):
                    for item in guild_channels:
                        try:
                            if int(item.get("type", -1)) in allowed_types and _APPLICATION_CHANNEL_NAME_RE.search(str(item.get("name", ""))):
                                add_source(item)
                        except (TypeError, ValueError, AttributeError):
                            continue

        # When configured ID is a category, all children were added above.
        if configured_type == 4 and scan_application_siblings and not source_channels:
            raise RuntimeError(f"В категории Discord {configured_id} не найдено текстовых или форумных каналов.")
    except Exception as exc:
        errors.append(f"Не удалось определить каналы заявок: {exc}")

    collected: list[dict] = []
    seen_messages: set[str] = set()
    seen_threads: dict[str, dict] = {}

    # Ordinary text/news messages. Forum/media/category/thread channels are handled as threads below.
    for source_id in source_channels:
        meta = source_info.get(source_id, {})
        try:
            source_type = int(meta.get("type", -1))
            if source_type in {4, 11, 15, 16}:
                channel_counts[str(source_id)] = 0
                continue
            fetched = _fetch_simple_channel_messages(source_id, max_pages=max_pages)
            channel_counts[str(source_id)] = len(fetched)
            for message in fetched:
                message_id = str(message.get("id", ""))
                if not message_id or message_id in seen_messages:
                    continue
                message["channel_name"] = str(meta.get("name") or "")
                message["source_channel_type"] = source_type
                seen_messages.add(message_id)
                collected.append(message)
        except Exception as exc:
            errors.append(f"Канал {source_id} ({meta.get('name', 'без названия')}): {exc}")

    # Active threads for all discovered forum/text channels.
    try:
        active = discord_request("GET", f"/guilds/{guild_id}/threads/active") or {}
        active_threads = active.get("threads", []) if isinstance(active, dict) else []
        for thread in active_threads if isinstance(active_threads, list) else []:
            try:
                parent = int(thread.get("parent_id") or 0)
                tid = str(thread.get("id", ""))
                if parent in source_info and tid:
                    seen_threads[tid] = thread
            except (TypeError, ValueError, AttributeError):
                continue
    except Exception as exc:
        errors.append(f"Не удалось получить активные ветки Discord: {exc}")

    # Archived posts are expensive to enumerate; scan them on startup/manual refresh and periodically.
    if scan_archives:
        # Archived forum posts and archived text-channel threads. This also discovers old applications.
        for parent_id in source_channels:
            parent_type = int(source_info.get(parent_id, {}).get("type", -1))
            if parent_type not in {0, 5, 15, 16}:
                continue
            for privacy in ("public", "private"):
                try:
                    for thread in _fetch_archived_threads(parent_id, privacy):
                        tid = str(thread.get("id", ""))
                        if tid:
                            seen_threads[tid] = thread
                except Exception as exc:
                    # Private archive access is optional; public archive errors are surfaced in diagnostics.
                    if privacy == "public":
                        errors.append(f"Архив {privacy} канала {parent_id}: {exc}")
                    else:
                        log.debug("Private archived threads unavailable for %s: %s", parent_id, exc)

    # Forum post starters and their replies must both be scanned. In a forum thread,
    # replies usually have no message_reference, so _thread_id links them to the starter.
    for thread_id, thread in seen_threads.items():
        thread_messages: list[dict] = []
        starter = None
        try:
            candidate = discord_request("GET", f"/channels/{thread_id}/messages/{thread_id}")
            if isinstance(candidate, dict) and str(candidate.get("id", "")) == thread_id:
                starter = candidate
        except Exception:
            pass
        try:
            thread_messages = _fetch_simple_channel_messages(int(thread_id), max_pages=max_pages)
        except Exception as exc:
            log.debug("Не удалось прочитать сообщения ветки %s: %s", thread_id, exc)
        if starter is None:
            starter = next((item for item in thread_messages if str(item.get("id", "")) == thread_id), None)
        if starter is None and thread_messages:
            humans = [item for item in thread_messages if not (item.get("author") or {}).get("bot")]
            if humans:
                starter = sorted(humans, key=lambda x: int(x.get("id", 0)))[0]
        if isinstance(starter, dict):
            starter_id = str(starter.get("id", ""))
            if starter_id and not any(str(item.get("id", "")) == starter_id for item in thread_messages):
                thread_messages.append(dict(starter))
        else:
            starter_id = ""

        parent_id = int(thread.get("parent_id") or 0)
        parent_meta = source_info.get(parent_id, {})
        for thread_message in thread_messages:
            if not isinstance(thread_message, dict):
                continue
            item = dict(thread_message)
            message_id = str(item.get("id", ""))
            if not message_id or message_id in seen_messages:
                continue
            item["channel_id"] = thread_id
            item["_thread_id"] = thread_id
            item["_thread_parent_id"] = str(parent_id)
            item["_thread_starter"] = bool(starter_id and message_id == starter_id)
            item["channel_name"] = str(parent_meta.get("name") or thread.get("name") or "")
            item["source_channel_type"] = int(parent_meta.get("type", -1))
            seen_messages.add(message_id)
            collected.append(item)

    # Keep a structured diagnostic snapshot; a 200 response with zero imports must not conceal scan failures.
    scan_snapshot = {
        "configured_channel_id": str(configured_id),
        "configured_channel_type": configured_type,
        "category_id": str(discovered_category or ""),
        "channels": [
            {"id": str(cid), "name": str(meta.get("name") or ""), "type": int(meta.get("type", -1))}
            for cid, meta in source_info.items()
        ],
        "message_counts": channel_counts,
        "threads_found": len(seen_threads),
        "messages_found": len(collected),
        "errors": errors[:12],
    }
    with _application_scan_debug_lock:
        _application_scan_debug = scan_snapshot

    if not collected and errors:
        raise RuntimeError("; ".join(errors[:4]))
    collected.sort(key=lambda item: int(item.get("id", 0) or 0))
    return collected

def _already_synced(channel_id: int, message_id: str) -> bool:
    with db_connect() as db:
        return db.execute(
            "SELECT 1 FROM synced_discord_messages WHERE channel_id=? AND message_id=?",
            (str(channel_id), str(message_id))
        ).fetchone() is not None


def _mark_synced(channel_id: int, message_id: str) -> None:
    with db_connect() as db:
        db.execute(
            "INSERT OR IGNORE INTO synced_discord_messages(channel_id,message_id,synced_at) VALUES(?,?,?)",
            (str(channel_id), str(message_id), datetime.now(TZ).isoformat())
        )


def _extract_discord_id(message: dict, text_value: str) -> str:
    # Заявка в канале подаётся от имени автора сообщения. Сначала ищем явно
    # подписанный Discord ID, затем берём автора; случайные упоминания в тексте
    # заявки не должны подменять кандидата.
    explicit = re.search(r"(?:discord\s*id|id\s*discord|ваш\s*дс|ваш\s*discord)\s*[:：-]?\s*(\d{17,20})", text_value, re.I)
    if explicit:
        return explicit.group(1)
    author = message.get("author") or {}
    author_id = str(author.get("id", ""))
    if author_id.isdigit() and 17 <= len(author_id) <= 20 and not author.get("bot"):
        return author_id
    mention = re.search(r"<@!?(\d{17,20})>", text_value)
    return mention.group(1) if mention else ""


# Минимальные обязательные поля заявки на администратора.
APPLICATION_REQUIRED_FIELDS = [
    ("Никнейм", ("никнейм", "ник", "игровой ник", "nickname")),
    ("Были ли наказания на нашем сервере", ("были ли наказания на нашем сервере", "были ли наказания", "наказания на нашем сервере", "наказывали ли")),
    ("Не иметь активных наказаний на проекте", ("не иметь активных наказаний на проекте", "активные наказания на проекте", "есть ли активные наказания", "активных наказаний")),
    ("Ваше имя", ("ваше имя", "имя")),
    ("Страна и часовой пояс", ("страна и часовой пояс", "страна", "часовой пояс", "страна/часовой пояс")),
    ("Ваш возраст", ("ваш возраст", "возраст")),
    ("Чем увлекаетесь? (хобби)", ("чем увлекаетесь", "хобби", "увлечения")),
    ("Почему хотите встать на пост администрации?", ("почему хотите встать на пост администрации", "почему хотите стать администратором", "почему хотите в администрацию", "почему хотите")),
]


def _application_requirements(text_value: str) -> dict:
    """Check only presence of the eight mandatory answers; extra questions are ignored."""
    normalized = str(text_value or "").replace("\r", "")
    lines = [line.strip() for line in normalized.split("\n") if line.strip()]

    def clean_label(value: str) -> str:
        value = value.casefold().replace("ё", "е")
        value = re.sub(r"^\s*\d+\s*[.)]\s*", "", value)
        value = value.replace("**", "").replace("__", "").replace("`", "")
        value = re.sub(r"[?!.,:：()\[\]{}—–-]", " ", value)
        return re.sub(r"\s+", " ", value).strip()

    present = []
    missing = []
    for title, aliases in APPLICATION_REQUIRED_FIELDS:
        found = False
        for line in lines:
            clean = re.sub(r"^[\s>*•—–-]+", "", line).strip()
            if ":" not in clean and "：" not in clean:
                continue
            label, answer = re.split(r"[:：]", clean, maxsplit=1)
            if not answer.strip():
                continue
            normalized_label = clean_label(label)
            for alias in aliases:
                normalized_alias = clean_label(alias)
                if normalized_label == normalized_alias or normalized_label.startswith(normalized_alias + " "):
                    found = True
                    break
            if found:
                break
        (present if found else missing).append(title)
    return {"complete": not missing, "present": present, "missing": missing, "required_count": len(APPLICATION_REQUIRED_FIELDS)}


def _parse_date_value(raw: str):
    raw = raw.strip().strip(".,;:)")
    for fmt in ("%d.%m.%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            pass
    return None


def _parse_leave_form(text_value: str):
    """Returns (start, end, reason, error); accepts one legacy end-date field."""
    date_tokens = re.findall(r"(?<!\d)(\d{2}[./-]\d{2}[./-]\d{4}|\d{4}-\d{2}-\d{2})(?!\d)", text_value)
    dates = [_parse_date_value(token.replace("/", ".")) for token in date_tokens]
    dates = [value for value in dates if value]
    today = datetime.now(TZ).date()
    start = dates[0] if len(dates) >= 2 else today
    end = dates[-1] if dates else None
    reason_match = re.search(r"(?:причина|reason)\s*[:：-]\s*(.+?)(?=\n\s*[^\n:]{1,50}\s*[:：]|$)", text_value, re.I | re.S)
    reason = reason_match.group(1).strip() if reason_match else ""
    if not end:
        return None, None, reason, "Не найдена дата окончания отпуска."
    if start > end:
        return start, end, reason, "Дата начала позже даты окончания."
    if end < today:
        return start, end, reason, "Дата окончания отпуска не может быть в прошлом."
    if start < today:
        return start, end, reason, "Дата начала отпуска не может быть в прошлом."
    if (end - start).days > 6:
        return start, end, reason, "Максимальная продолжительность отпуска — 7 календарных дней."
    if not reason:
        return start, end, reason, "Не указана причина отпуска."
    return start, end, reason, ""


def _store_unrecognized(channel_id: int, message: dict, text_value: str, reason: str) -> None:
    try:
        get_sheets().append(
            "Нераспознанные сообщения",
            ["Дата", "Канал ID", "Сообщение ID", "Автор ID", "Текст", "Причина"],
            [datetime.now(TZ).strftime("%d.%m.%Y %H:%M:%S"), str(channel_id), str(message.get("id", "")),
             str((message.get("author") or {}).get("id", "")), text_value[:3500], reason]
        )
    except Exception:
        log.exception("Не удалось сохранить нераспознанное сообщение")


def _is_application_submission(message: dict, text_value: str, configured_channel_id: int) -> bool:
    """Reject guide posts and ordinary sibling chat while retaining incomplete applications."""
    if not text_value.strip():
        return False
    author = message.get("author") or {}
    explicit_discord_id = bool(re.search(
        r"(?:discord\s*id|id\s*discord|ваш\s*дс|ваш\s*discord)\s*[:：-]?\s*(\d{17,20})",
        text_value, re.I,
    ))
    if author.get("bot") and not explicit_discord_id:
        return False
    if message.get("pinned"):
        return False
    if str(message.get("id", "")) == str(configured_channel_id) and message.get("_thread_id"):
        # The configured forum post/thread is often the pinned sample or instructions.
        return False

    channel_name = str(message.get("channel_name") or "")
    source_type = int(message.get("source_channel_type", -1))
    is_intake_named = bool(_APPLICATION_CHANNEL_NAME_RE.search(channel_name))
    requirements = _application_requirements(text_value)
    answered = len(requirements.get("present", []))

    # Forum posts are individual submission topics; named intake channels are also trusted.
    if source_type in {15, 16} or is_intake_named:
        return len(text_value.strip()) >= 12 or explicit_discord_id
    # A differently named text sibling is considered an intake channel only when it looks like a form.
    return answered >= 2 or explicit_discord_id



def sync_application_channel(force: bool = False, deep_scan: bool = False) -> int:
    return _sync_request_channel(APPLICATION_CHANNEL_ID, "applications", force, deep_scan=deep_scan)


def sync_leave_channel(force: bool = False) -> int:
    return _sync_request_channel(LEAVE_CHANNEL_ID, "leaves", force, deep_scan=True)


def _sync_request_channel(channel_id: int, kind: str, force: bool = False, deep_scan: bool = False) -> int:
    global _application_scan_debug
    if not channel_id or not BOT_TOKEN:
        return 0
    cache_key = f"{kind}:{channel_id}"
    with _channel_sync_lock:
        now_mono = time.monotonic()
        min_interval = APPLICATION_SYNC_INTERVAL_SEC if kind == "applications" else 45
        if not force and now_mono - _channel_sync_cache.get(cache_key, 0) < min_interval:
            return 0
        try:
            messages = _fetch_channel_messages(
                channel_id,
                max_pages=25 if deep_scan else 2,
                scan_application_siblings=(kind == "applications"),
                scan_archives=deep_scan,
            )
            messages.sort(key=lambda item: int(item.get("id", 0)))
            imported = 0
            sheets = get_sheets()
            if kind == "applications":
                existing = {str(x.get("ID сообщения", "")) for x in sheets.get_records(SHEET_APPLICATIONS, APPLICATION_HEADERS)}
                reviewer_roles = {TECH_DEVELOPER_ROLE_ID, OWNER_ROLE_ID, SENIOR_CURATOR_ROLE_ID, APPLICATION_REVIEW_ROLE_ID}
            else:
                existing = {str(x.get("ID сообщения", "")) for x in sheets.get_records(SHEET_LEAVES, LEAVE_HEADERS)}

            for message in messages:
                if message.get("_thread_id") and not message.get("_thread_starter"):
                    continue
                source_channel_id = int(message.get("channel_id") or channel_id)
                message_id = str(message.get("id", ""))
                if not message_id:
                    continue
                if message_id in existing:
                    _mark_synced(source_channel_id, message_id)
                    continue
                # The Sheets record is authoritative. A forced refresh can retry records
                # previously marked locally while the old channel detector was incomplete.
                if _already_synced(source_channel_id, message_id) and not (kind == "applications" and force):
                    continue
                text_value = _message_text(message)
                author = message.get("author") or {}

                if kind == "applications" and not _is_application_submission(message, text_value, channel_id):
                    # Do not mark unrelated guide/chat messages as processed; later scanner
                    # improvements or an explicit refresh may classify them differently.
                    continue

                user_id = _extract_discord_id(message, text_value)
                if not user_id or not text_value:
                    _store_unrecognized(source_channel_id, message, text_value, "Не удалось определить заявителя или текст формы.")
                    _mark_synced(source_channel_id, message_id)
                    continue
                discord_name = str(author.get("global_name") or author.get("username") or user_id)
                try:
                    submitted_dt = datetime.fromisoformat(str(message.get("timestamp", "")).replace("Z", "+00:00")).astimezone(TZ)
                except Exception:
                    submitted_dt = datetime.now(TZ)
                submitted = submitted_dt.strftime("%d.%m.%Y %H:%M:%S")
                link = f"https://discord.com/channels/{resolve_guild_id()}/{source_channel_id}/{message_id}"
                if kind == "applications":
                    sheets.append(SHEET_APPLICATIONS, APPLICATION_HEADERS, [
                        message_id, user_id, discord_name, text_value[:12000], link, submitted,
                        "Ожидает рассмотрения", "", "", ""
                    ])
                else:
                    start_date, end_date, reason, error = _parse_leave_form(text_value)
                    if error:
                        _store_unrecognized(source_channel_id, message, text_value, error)
                    else:
                        sheets.append(SHEET_LEAVES, LEAVE_HEADERS, [
                            message_id, user_id, discord_name, end_date.strftime("%d.%m.%Y"), reason[:1500],
                            submitted, "Ожидает рассмотрения", "", "", "", start_date.strftime("%d.%m.%Y"), message_id
                        ])
                _mark_synced(source_channel_id, message_id)
                existing.add(message_id)
                imported += 1

            # Process replies only after importing submissions, so a reply written
            # before the first website scan can still update the newly imported row.
            if kind == "applications":
                app_records = sheets.get_records(SHEET_APPLICATIONS, APPLICATION_HEADERS)
                for reply in messages:
                    reference = reply.get("message_reference") or {}
                    original_id = str(reference.get("message_id", ""))
                    if not original_id and reply.get("_thread_id") and not reply.get("_thread_starter"):
                        original_id = str(reply.get("_thread_id", ""))
                    reply_author = reply.get("author") or {}
                    reply_author_id = str(reply_author.get("id", ""))
                    if not original_id or not reply_author_id or reply_author.get("bot"):
                        continue
                    app_record = next((item for item in app_records if str(item.get("ID сообщения", "")) == original_id), None)
                    if not app_record:
                        continue
                    current_status = str(app_record.get("Статус", "Ожидает рассмотрения") or "Ожидает рассмотрения")
                    if current_status in {"Одобрена", "Отклонена"}:
                        continue
                    try:
                        reply_member = get_guild_member(reply_author_id)
                        if not (get_role_ids(reply_member) & reviewer_roles):
                            continue
                        reply_name = reply_member.get("nick") or reply_author.get("global_name") or reply_author.get("username") or reply_author_id
                        reply_text = _message_text(reply)[:1500]
                        decision = _parse_application_decision(reply_text)
                        # Do not mark an application as reviewed for an ordinary comment.
                        if not decision:
                            continue
                        if decision == "approve":
                            status = "Одобрена"
                            reason = ""
                        else:
                            status = "Отклонена"
                            reason = _application_decision_reason(reply_text, decision)
                        sheets.update_status(
                            SHEET_APPLICATIONS, APPLICATION_HEADERS,
                            int(app_record["_row"]), status, reply_name, reason,
                        )
                        app_record["Статус"] = status
                        applicant_id = str(app_record.get("Discord ID", ""))
                        applicant_label = str(app_record.get("Discord", applicant_id) or applicant_id)
                        dm_text, public_text = _application_decision_messages(
                            applicant_id, applicant_label, reply_author_id, reply_name, status, reason,
                        )
                        try:
                            send_dm(applicant_id, dm_text)
                        except Exception as dm_error:
                            record_system("WARNING", "Не удалось отправить кандидату результат рассмотрения заявки", str(dm_error))
                        reviewer_notice = (
                            f"📋 Заявка кандидата {applicant_label} ({applicant_id}) рассмотрена.\n"
                            f"Результат: **{status.upper()}**.\n"
                            + (f"Причина отказа: {reason}" if reason else "")
                        )
                        try:
                            send_dm(reply_author_id, reviewer_notice)
                        except Exception as reviewer_dm_error:
                            record_system("WARNING", "Не удалось отправить проверившему уведомление о решении заявки", str(reviewer_dm_error))
                        try:
                            response_channel_id = int(reply.get("channel_id") or reply.get("_thread_id") or channel_id)
                            discord_request("POST", f"/channels/{response_channel_id}/messages", {
                                "content": public_text,
                                "message_reference": {"message_id": original_id},
                                "allowed_mentions": {"parse": []},
                            })
                        except Exception as reply_error:
                            record_system("WARNING", "Не удалось опубликовать результат рассмотрения заявки в Discord", str(reply_error))
                        try:
                            add_discord_history(
                                applicant_id, applicant_label,
                                f"Заявка на администратора {status.lower()}. Рассмотрел: {reply_name}. Причина: {reason or 'не указана'}",
                            )
                        except Exception:
                            log.exception("Не удалось записать решение по заявке в историю кандидата %s", applicant_id)
                        record_system("INFO", "Заявка рассмотрена ответом в Discord", f"{original_id}: {status}; reviewer={reply_author_id}; reason={reason}")
                    except Exception:
                        log.exception("Не удалось обработать ответ руководства на заявку %s", original_id)

            with _application_scan_debug_lock:
                scan = dict(_application_scan_debug)
            scan["imported_this_run"] = imported
            scan["sheet_records_before"] = len(existing)
            with _application_scan_debug_lock:
                _application_scan_debug = scan
            _channel_sync_cache[cache_key] = time.monotonic()
            return imported
        except Exception:
            _channel_sync_cache.pop(cache_key, None)
            log.exception("Не удалось синхронизировать Discord-канал заявок %s", channel_id)
            raise


def db_history(user_id: str) -> list[dict]:
    with db_connect() as db:
        rows = db.execute(
            "SELECT id, user_id, name, entry, created_at FROM history WHERE user_id=? ORDER BY id DESC LIMIT 100",
            (str(user_id),)
        ).fetchall()
        return [dict(row) for row in rows]


def staff_logs(user_id: str) -> dict:
    with db_connect() as db:
        person = db.execute("SELECT * FROM people WHERE user_id=?", (str(user_id),)).fetchone()
        penalties = db.execute(
            "SELECT * FROM penalties WHERE target_id=? ORDER BY id DESC LIMIT 50",
            (str(user_id),)
        ).fetchall()
        verbal = db.execute(
            "SELECT * FROM verbal_warnings WHERE target_id=? ORDER BY id DESC LIMIT 50",
            (str(user_id),)
        ).fetchall()
        actions = db.execute(
            "SELECT * FROM actions WHERE target_id=? ORDER BY id DESC LIMIT 50",
            (str(user_id),)
        ).fetchall()
    result = {
        "person": dict(person) if person else {},
        "history": db_history(user_id),
        "penalties": [dict(row) for row in penalties],
        "verbal_warnings": [dict(row) for row in verbal],
        "actions": [dict(row) for row in actions],
    }
    try:
        sheets = get_sheets()
        shared_history = sheets.get_records("История", ["id", "user_id", "name", "entry", "created_at"])
        known_history = {str(item.get("id", "")) for item in result["history"]}
        result["history"].extend({"id": item.get("id", ""), "user_id": item.get("user_id", ""), "name": item.get("name", ""), "entry": item.get("entry", ""), "created_at": item.get("created_at", "")} for item in shared_history if str(item.get("user_id", "")) == str(user_id) and str(item.get("id", "")) not in known_history)
        shared_penalties = sheets.get_records("Наказания", ["id", "target_id", "kind", "reason", "issuer_id", "issued_at", "expires_at", "active", "source_message_id"])
        known_penalties = {str(item.get("id", "")) for item in result["penalties"]}
        result["penalties"].extend({"id": item.get("id", ""), "target_id": item.get("target_id", ""), "kind": item.get("kind", ""), "reason": item.get("reason", ""), "issuer_id": item.get("issuer_id", ""), "issued_at": item.get("issued_at", ""), "expires_at": item.get("expires_at", ""), "active": str(item.get("active", "0")) == "1"} for item in shared_penalties if str(item.get("target_id", "")) == str(user_id) and str(item.get("id", "")) not in known_penalties)
        verbal_headers = ["ID", "Discord ID", "Ник", "Кто выдал", "ID выдавшего", "Причина", "Дата", "Источник"]
        shared_verbal = sheets.get_records("Устные предупреждения", verbal_headers)
        known_verbal = {str(item.get("id", "")) for item in result["verbal_warnings"]}
        result["verbal_warnings"].extend({"id": item.get("ID", ""), "target_id": item.get("Discord ID", ""), "target_name": item.get("Ник", ""), "issuer_name": item.get("Кто выдал", ""), "issuer_id": item.get("ID выдавшего", ""), "reason": item.get("Причина", ""), "created_at": item.get("Дата", ""), "source": item.get("Источник", "") } for item in shared_verbal if str(item.get("Discord ID", "")) == str(user_id) and str(item.get("ID", "")) not in known_verbal)
        result["history"].sort(key=lambda item: str(item.get("created_at", "")), reverse=True)
        result["penalties"].sort(key=lambda item: str(item.get("issued_at", "")), reverse=True)
    except Exception:
        log.exception("Не удалось загрузить общую историю из Google Sheets")
    return result


_admin_members_cache = {"at": 0.0, "items": []}
_admin_members_lock = threading.RLock()
_all_members_cache = {"at": 0.0, "items": []}
_all_members_lock = threading.RLock()
_discord_presence_cache = {"at": 0.0, "by_id": {}}

def get_discord_presence_map() -> dict[str, str]:
    if time.monotonic() - _discord_presence_cache["at"] < 60:
        return dict(_discord_presence_cache["by_id"])
    result = {}
    guild_id = resolve_guild_id()
    try:
        response = requests.get(f"https://discord.com/api/guilds/{guild_id}/widget.json", timeout=5)
        if response.ok:
            for member in response.json().get("members", []):
                result[str(member.get("id", ""))] = str(member.get("status", "unknown"))
    except Exception:
        log.debug("Discord widget presence unavailable", exc_info=True)
    _discord_presence_cache["at"] = time.monotonic()
    _discord_presence_cache["by_id"] = result
    return dict(result)

def list_admin_members(force: bool = False) -> list[dict]:
    """Return admins using the same ADMIN_ROLE_IDS check as the Discord bot."""
    guild_id = resolve_guild_id()
    with _admin_members_lock:
        if not force and _admin_members_cache["items"] and time.monotonic() - _admin_members_cache["at"] < 180:
            return [dict(x) for x in _admin_members_cache["items"]]

    # Presence is not displayed in Staff Logger's roster table. Do not spend up
    # to five seconds on the optional Discord Widget request for every refresh.
    presence = {}
    members = list_guild_members(force=force)
    admins = []
    for member in members:
        role_ids = {int(role_id) for role_id in member.get("role_ids", [])}
        # Exactly the role set accepted by the punishment API; force-refresh avoids stale dropdowns.
        if not role_ids.intersection(PUNISHABLE_ROLE_IDS):
            continue
        user_id = str(member.get("id", ""))
        admins.append({
            "id": user_id,
            "name": member.get("name") or "Без имени",
            "username": member.get("username", ""),
            "roles": role_names(role_ids & ADMIN_ROLE_IDS),
            "role_ids": sorted(role_ids & ADMIN_ROLE_IDS),
            "role_level": highest_role_level(role_ids & ADMIN_ROLE_IDS),
            "discord_status": {
                "online": "В сети",
                "idle": "Не активен",
                "dnd": "Не беспокоить",
                "offline": "Не в сети",
            }.get(presence.get(user_id, "unknown"), "Статус недоступен (виджет Discord выключен)"),
        })

    with _admin_members_lock:
        _admin_members_cache["at"] = time.monotonic()
        _admin_members_cache["items"] = [dict(x) for x in admins]
    return admins

def list_guild_members(force: bool = False) -> list[dict]:
    """Возвращает участников сервера для кадрового назначения; кэш на 60 секунд."""
    guild_id = resolve_guild_id()
    with _all_members_lock:
        if not force and _all_members_cache["items"] and time.monotonic() - _all_members_cache["at"] < 180:
            return [dict(x) for x in _all_members_cache["items"]]
    members = []
    after = "0"
    seen_ids = set()
    while True:
        batch = discord_request(
            "GET",
            f"/guilds/{guild_id}/members",
            params={"limit": 1000, "after": after},
        )
        if not batch:
            break
        if not isinstance(batch, list):
            raise RuntimeError("Discord вернул некорректный список участников сервера.")

        for member in batch:
            if not isinstance(member, dict):
                continue
            user = member.get("user") or {}
            user_id = str(user.get("id", ""))
            if not user_id or user_id in seen_ids:
                continue
            seen_ids.add(user_id)
            admin_roles = get_role_ids(member) & ADMIN_ROLE_IDS
            members.append({
                "id": user_id,
                "name": member.get("nick") or user.get("global_name") or user.get("username") or "Без имени",
                "username": user.get("username", ""),
                "avatar": user.get("avatar"),
                "role_ids": sorted(admin_roles),
                "is_admin": bool(admin_roles),
            })

        if len(batch) < 1000:
            break
        next_after = str((batch[-1].get("user") or {}).get("id", ""))
        if not next_after or next_after == after:
            raise RuntimeError(
                "Discord не продвинул пагинацию списка участников. "
                "Проверь доступ бота и привилегированный Server Members Intent."
            )
        after = next_after
    members.sort(key=lambda x: x["name"].casefold())
    with _all_members_lock:
        _all_members_cache["at"] = time.monotonic()
        _all_members_cache["items"] = [dict(x) for x in members]
    return members


def update_member_roles(user_id: str, role_ids: set[int]) -> None:
    guild_id = resolve_guild_id()
    discord_request(
        "PATCH",
        f"/guilds/{guild_id}/members/{int(user_id)}",
        {"roles": [str(role) for role in sorted(role_ids)]}
    )
    invalidate_member_cache(user_id)


def update_cached_staff_roles(user_id: str, role_ids: set[int]) -> None:
    """Update warmed member/staff snapshots after a successful Discord role mutation."""
    key = str(user_id)
    now_mono = time.monotonic()
    with _member_cache_lock:
        cached = _member_cache.get(key)
        if cached:
            member = dict(cached[1])
            member["roles"] = [str(x) for x in sorted(role_ids)]
            _member_cache[key] = (now_mono, member)
    admin_roles = set(role_ids) & ADMIN_ROLE_IDS
    with _admin_members_lock:
        current = [dict(x) for x in _admin_members_cache["items"]]
        found = False
        updated = []
        for item in current:
            if str(item.get("id", "")) != key:
                updated.append(item)
                continue
            found = True
            if admin_roles:
                item["role_ids"] = sorted(admin_roles)
                item["roles"] = role_names(admin_roles)
                item["role_level"] = highest_role_level(admin_roles)
                updated.append(item)
        if found or current:
            _admin_members_cache["items"] = updated
            _admin_members_cache["at"] = now_mono
    with _all_members_lock:
        current_all = [dict(x) for x in _all_members_cache["items"]]
        found_all = False
        for item in current_all:
            if str(item.get("id", "")) == key:
                found_all = True
                item["role_ids"] = sorted(admin_roles)
                item["is_admin"] = bool(admin_roles)
        if found_all:
            _all_members_cache["items"] = current_all
            _all_members_cache["at"] = now_mono


def write_journal_row(target_id: str, target_name: str, actor_name: str, action: str,
                      reason: str, penalty_id: str = "") -> None:
    with db_connect() as db:
        person = db.execute("SELECT * FROM people WHERE user_id=?", (str(target_id),)).fetchone()
        data = dict(person) if person else {}
    now = datetime.now(TZ)
    row = [
        now.strftime("%d.%m.%Y"), now.strftime("%H:%M"), target_name, str(target_id),
        action, reason, str(data.get("active_warns", 0)), str(data.get("active_reprimands", 0)),
        actor_name, "", "", str(penalty_id)
    ]
    get_sheets().append_journal(row)
    refresh_summary_sheet()


def refresh_active_sheet() -> None:
    ws = get_sheets().worksheet(SHEET_ACTIVE, ACTIVE_HEADERS, len(ACTIVE_HEADERS))
    with db_connect() as db:
        rows = db.execute("SELECT * FROM penalties WHERE active=1 ORDER BY expires_at").fetchall()
        values = []
        for row in rows:
            person = db.execute("SELECT name FROM people WHERE user_id=?", (row["target_id"],)).fetchone()
            name = person[0] if person else ""
            expires = datetime.fromisoformat(row["expires_at"])
            remaining = max(0, int((expires - datetime.now(TZ)).total_seconds()))
            values.append([
                str(row["id"]), row["target_id"], name,
                "Выговор" if row["kind"] == "reprimand" else "Предупреждение",
                row["reason"], row["issuer_id"], row["issued_at"], str(remaining)
            ])
    with sheet_lock:
        ws.batch_clear(["A2:H5000"])
        if values:
            ws.update(range_name=f"A2:H{len(values)+1}", values=values, value_input_option="RAW")


# ------------------------------------------------------------
# Main page and JSON API
# ------------------------------------------------------------

HTML = r'''<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Grand Mobile RP · Staff Logger — Новогодняя панель</title>
  {% if site_avatar_url %}<link rel="icon" type="image/png" href="{{ site_avatar_url }}" />{% else %}<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='16' fill='%230d2238'/%3E%3Ctext x='32' y='45' text-anchor='middle' font-size='42'%3E🎄%3C/text%3E%3C/svg%3E" />{% endif %}
  <style>
    .site-boot-loader { position:fixed; inset:0; z-index:100000; display:grid; place-items:center; padding:22px; background:radial-gradient(ellipse at 18% 15%,rgba(46,196,182,.18),transparent 42%),radial-gradient(ellipse at 82% 82%,rgba(255,209,102,.16),transparent 46%),linear-gradient(145deg,#07111f,#102a43 58%,#07111f); opacity:1; visibility:visible; transition:opacity .32s ease,visibility .32s ease; }
    .site-boot-loader.is-hidden { opacity:0; visibility:hidden; pointer-events:none; }
    .site-boot-card { width:min(100%,390px); padding:30px 26px 26px; border:1px solid rgba(255,215,110,.28); border-radius:25px; background:rgba(9,24,42,.88); box-shadow:0 24px 80px rgba(0,0,0,.4),0 0 42px rgba(46,196,182,.08); text-align:center; backdrop-filter:blur(16px); }
    .site-boot-emblem { width:76px; height:76px; display:grid; place-items:center; margin:0 auto 16px; border-radius:23px; border:1px solid rgba(255,215,110,.38); background:linear-gradient(145deg,rgba(255,209,102,.2),rgba(46,196,182,.16)); font-size:38px; box-shadow:0 0 35px rgba(255,209,102,.12); animation:boot-float 2.3s ease-in-out infinite; }
    .site-boot-title { margin:0; color:#f5f9ff; font-size:1.08rem; font-weight:900; letter-spacing:.02em; }
    .site-boot-subtitle { margin:7px 0 20px; color:#9eb4cf; font-size:.8rem; line-height:1.5; }
    .site-boot-track { height:6px; overflow:hidden; border-radius:99px; background:rgba(255,255,255,.09); }
    .site-boot-track span { display:block; width:38%; height:100%; border-radius:99px; background:linear-gradient(90deg,#2ec4b6,#ffd166,#72efdd); box-shadow:0 0 17px rgba(114,239,221,.4); animation:boot-progress 1.35s ease-in-out infinite; }
    .site-boot-status { display:block; margin-top:12px; color:#b8c9dc; font-size:.73rem; font-weight:700; letter-spacing:.025em; }
    @keyframes boot-progress { 0% { transform:translateX(-110%); } 100% { transform:translateX(310%); } }
    @keyframes boot-float { 0%,100% { transform:translateY(0); } 50% { transform:translateY(-5px); } }
    @media(prefers-reduced-motion:reduce) { .site-boot-emblem,.site-boot-track span { animation:none; } }
    :root {
      --bg-deep: #07111f;
      --bg-mid: #0d2238;
      --sidebar-bg: rgba(28, 17, 30, 0.78);
      --panel: rgba(13, 28, 48, 0.74);
      --panel-strong: rgba(16, 35, 60, 0.94);
      --border: rgba(255, 255, 255, 0.12);
      --border-glow: rgba(255, 215, 110, 0.48);
      --text: #f5f9ff;
      --muted: #9eb4cf;
      --gold: #ffd166;
      --gold-soft: rgba(255, 209, 102, 0.16);
      --emerald: #2ec4b6;
      --emerald-soft: rgba(46, 196, 182, 0.16);
      --ruby: #ff5964;
      --ruby-soft: rgba(255, 89, 100, 0.16);
      --ice: #72efdd;
      --aurora-1: rgba(114, 239, 221, 0.14);
      --aurora-2: rgba(255, 209, 102, 0.13);
      --aurora-3: rgba(67, 170, 139, 0.12);
      --shadow: 0 20px 50px rgba(0, 0, 0, 0.45);
      --radius: 20px;
      --anim-speed: 1;
    }

    /* Темы оформления */
    body[data-theme="ny-gold"] {
      --bg-deep: #07111f;
      --bg-mid: #0d2238;
      --sidebar-bg: rgba(28, 17, 30, 0.8);
      --panel: rgba(13, 28, 48, 0.74);
      --panel-strong: rgba(16, 35, 60, 0.94);
      --border-glow: rgba(255, 209, 102, 0.5);
      --gold: #ffd166;
      --emerald: #2ec4b6;
      --ruby: #ff5964;
      --ice: #72efdd;
      --aurora-1: rgba(114, 239, 221, 0.15);
      --aurora-2: rgba(255, 209, 102, 0.14);
      --aurora-3: rgba(255, 89, 100, 0.12);
    }

    body[data-theme="cyber-frost"] {
      --bg-deep: #060b19;
      --bg-mid: #0b1936;
      --sidebar-bg: rgba(12, 22, 48, 0.84);
      --panel: rgba(13, 27, 56, 0.76);
      --panel-strong: rgba(17, 35, 70, 0.95);
      --border: rgba(56, 189, 248, 0.18);
      --border-glow: rgba(56, 189, 248, 0.58);
      --text: #f0f9ff;
      --muted: #93c5fd;
      --gold: #38bdf8;
      --gold-soft: rgba(56, 189, 248, 0.18);
      --emerald: #22d3ee;
      --emerald-soft: rgba(34, 211, 238, 0.18);
      --ruby: #f43f5e;
      --ruby-soft: rgba(244, 63, 94, 0.18);
      --ice: #a5f3fc;
      --aurora-1: rgba(56, 189, 248, 0.18);
      --aurora-2: rgba(129, 140, 248, 0.16);
      --aurora-3: rgba(34, 211, 238, 0.14);
    }

    body[data-theme="crimson-velvet"] {
      --bg-deep: #140710;
      --bg-mid: #280d1d;
      --sidebar-bg: rgba(42, 12, 27, 0.85);
      --panel: rgba(36, 12, 26, 0.78);
      --panel-strong: rgba(48, 16, 35, 0.95);
      --border: rgba(251, 113, 133, 0.18);
      --border-glow: rgba(251, 191, 36, 0.55);
      --text: #fff1f2;
      --muted: #fda4af;
      --gold: #fbbf24;
      --gold-soft: rgba(251, 191, 36, 0.18);
      --emerald: #fb7185;
      --emerald-soft: rgba(251, 113, 133, 0.18);
      --ruby: #e11d48;
      --ruby-soft: rgba(225, 29, 72, 0.22);
      --ice: #fde68a;
      --aurora-1: rgba(244, 63, 94, 0.18);
      --aurora-2: rgba(251, 191, 36, 0.15);
      --aurora-3: rgba(192, 38, 211, 0.14);
    }

    body[data-theme="emerald-pine"] {
      --bg-deep: #051412;
      --bg-mid: #0a2924;
      --sidebar-bg: rgba(9, 34, 29, 0.85);
      --panel: rgba(10, 38, 33, 0.78);
      --panel-strong: rgba(14, 50, 44, 0.95);
      --border: rgba(52, 211, 153, 0.18);
      --border-glow: rgba(167, 243, 208, 0.52);
      --text: #ecfdf5;
      --muted: #6ee7b7;
      --gold: #fde047;
      --gold-soft: rgba(253, 224, 71, 0.16);
      --emerald: #10b981;
      --emerald-soft: rgba(16, 185, 129, 0.18);
      --ruby: #fb7185;
      --ruby-soft: rgba(251, 113, 133, 0.18);
      --ice: #a7f3d0;
      --aurora-1: rgba(16, 185, 129, 0.18);
      --aurora-2: rgba(253, 224, 71, 0.12);
      --aurora-3: rgba(45, 212, 191, 0.16);
    }

    body[data-theme="royal-amethyst"] {
      --bg-deep: #0d071c;
      --bg-mid: #1d1038;
      --sidebar-bg: rgba(26, 14, 50, 0.85);
      --panel: rgba(25, 14, 48, 0.78);
      --panel-strong: rgba(34, 19, 64, 0.95);
      --border: rgba(192, 132, 252, 0.2);
      --border-glow: rgba(244, 114, 182, 0.55);
      --text: #faf5ff;
      --muted: #d8b4fe;
      --gold: #f472b6;
      --gold-soft: rgba(244, 114, 182, 0.18);
      --emerald: #c084fc;
      --emerald-soft: rgba(192, 132, 252, 0.18);
      --ruby: #fb7185;
      --ruby-soft: rgba(251, 113, 133, 0.18);
      --ice: #f0abfc;
      --aurora-1: rgba(192, 132, 252, 0.18);
      --aurora-2: rgba(244, 114, 182, 0.16);
      --aurora-3: rgba(129, 140, 248, 0.16);
    }

    body[data-theme="arctic-light"] {
      --bg-deep: #dcebfa;
      --bg-mid: #eef6ff;
      --sidebar-bg: rgba(255, 255, 255, 0.82);
      --panel: rgba(255, 255, 255, 0.82);
      --panel-strong: rgba(255, 255, 255, 0.97);
      --border: rgba(15, 23, 42, 0.12);
      --border-glow: rgba(2, 132, 199, 0.45);
      --text: #0f172a;
      --muted: #475569;
      --gold: #d97706;
      --gold-soft: rgba(217, 119, 6, 0.14);
      --emerald: #0d9488;
      --emerald-soft: rgba(13, 148, 136, 0.14);
      --ruby: #e11d48;
      --ruby-soft: rgba(225, 29, 72, 0.14);
      --ice: #0284c7;
      --aurora-1: rgba(56, 189, 248, 0.22);
      --aurora-2: rgba(251, 191, 36, 0.18);
      --aurora-3: rgba(45, 212, 191, 0.18);
      --shadow: 0 18px 40px rgba(15, 23, 42, 0.12);
    }

    body[data-theme="arctic-light"] .input,
    body[data-theme="arctic-light"] .select,
    body[data-theme="arctic-light"] .textarea {
      background: rgba(241, 245, 249, 0.9);
      color: #0f172a;
    }

    body[data-theme="arctic-light"] th {
      background: rgba(15, 23, 42, 0.04);
    }

    * {
      box-sizing: border-box;
      margin: 0;
      padding: 0;
    }

    body {
      font-family: 'Manrope', system-ui, -apple-system, sans-serif;
      color: var(--text);
      min-height: 100vh;
      background:
        radial-gradient(circle at 15% 10%, var(--aurora-1), transparent 42%),
        radial-gradient(circle at 85% 15%, var(--aurora-2), transparent 44%),
        radial-gradient(circle at 50% 0%, var(--aurora-3), transparent 52%),
        linear-gradient(165deg, var(--bg-deep) 0%, var(--bg-mid) 52%, var(--bg-deep) 100%);
      overflow-x: hidden;
      position: relative;
      transition: background 0.5s ease, color 0.35s ease;
    }

    /* Северное сияние */
    .aurora {
      position: fixed;
      inset: -20% -10%;
      pointer-events: none;
      z-index: 0;
      background:
        radial-gradient(ellipse 60% 35% at 25% 20%, var(--aurora-1), transparent 70%),
        radial-gradient(ellipse 55% 40% at 75% 18%, var(--aurora-2), transparent 70%),
        radial-gradient(ellipse 65% 35% at 50% 35%, var(--aurora-3), transparent 70%);
      filter: blur(30px);
      animation: auroraDrift calc(14s / var(--anim-speed)) ease-in-out infinite alternate;
    }

    @keyframes auroraDrift {
      0% { transform: translate3d(-2%, -1%, 0) scale(1) rotate(-1deg); }
      50% { transform: translate3d(2%, 2%, 0) scale(1.06) rotate(1.5deg); }
      100% { transform: translate3d(-1%, 3%, 0) scale(1.02) rotate(-0.8deg); }
    }

    #snow-canvas {
      position: fixed;
      inset: 0;
      width: 100%;
      height: 100%;
      pointer-events: none;
      z-index: 1;
    }

    /* Новогодняя гирлянда */
    .garland {
      position: fixed;
      top: 0;
      left: 0;
      right: 0;
      z-index: 25;
      display: flex;
      justify-content: space-around;
      align-items: flex-start;
      padding: 0 24px 12px;
      pointer-events: none;
      user-select: none;
      transition: opacity 0.3s ease, transform 0.3s ease;
    }

    body.no-garland .garland {
      opacity: 0;
      transform: translateY(-24px);
    }

    .garland::before {
      content: "";
      position: absolute;
      top: 0;
      left: 0;
      right: 0;
      height: 10px;
      border-bottom: 2px solid rgba(255, 255, 255, 0.2);
      border-radius: 50%;
    }

    .bulb {
      position: relative;
      width: 12px;
      height: 18px;
      border-radius: 50% 50% 45% 45%;
      margin-top: 6px;
      transform-origin: top center;
      animation: swing calc(2.8s / var(--anim-speed)) ease-in-out infinite,
                 glowPulse calc(2.1s / var(--anim-speed)) ease-in-out infinite alternate;
    }

    .bulb::before {
      content: "";
      position: absolute;
      top: -5px;
      left: 3px;
      width: 6px;
      height: 5px;
      background: #2b3a4a;
      border-radius: 2px;
    }

    .bulb:nth-child(4n+1) {
      background: var(--ruby);
      box-shadow: 0 0 14px var(--ruby), 0 0 26px rgba(255, 89, 100, 0.45);
    }
    .bulb:nth-child(4n+2) {
      background: var(--gold);
      box-shadow: 0 0 14px var(--gold), 0 0 26px rgba(255, 209, 102, 0.45);
      animation-delay: -0.6s;
    }
    .bulb:nth-child(4n+3) {
      background: var(--emerald);
      box-shadow: 0 0 14px var(--emerald), 0 0 26px rgba(46, 196, 182, 0.45);
      animation-delay: -1.2s;
    }
    .bulb:nth-child(4n) {
      background: var(--ice);
      box-shadow: 0 0 14px var(--ice), 0 0 26px rgba(114, 239, 221, 0.45);
      animation-delay: -1.8s;
    }

    @keyframes swing {
      0%, 100% { transform: rotate(-6.5deg); }
      50% { transform: rotate(6.5deg); }
    }

    @keyframes glowPulse {
      0% { filter: brightness(0.78) scale(0.96); }
      100% { filter: brightness(1.32) scale(1.05); }
    }

    /* Общий каркас и режимы расположения */
    .app-shell {
      position: relative;
      z-index: 2;
      max-width: 1480px;
      margin: 0 auto;
      padding: 30px 20px 64px;
      display: flex;
      gap: 20px;
      align-items: flex-start;
      transition: all 0.35s cubic-bezier(0.22, 1, 0.36, 1);
    }

    /* Расположение: Сайдбар справа */
    body[data-layout="sidebar-right"] .app-shell {
      flex-direction: row-reverse;
    }

    /* Расположение: Компактный сайдбар */
    body[data-layout="compact-sidebar"] .sidebar {
      width: 224px;
      padding: 12px 10px;
    }
    body[data-layout="compact-sidebar"] .nav-item {
      padding: 9px 11px;
      font-size: 0.84rem;
    }

    /* Расположение: Верхняя панель навигации */
    body[data-layout="top-nav"] .app-shell {
      flex-direction: column;
    }
    body[data-layout="top-nav"] .sidebar {
      width: 100%;
      position: static;
      padding: 12px 14px;
    }
    body[data-layout="top-nav"] .nav-list {
      flex-direction: row;
      flex-wrap: wrap;
      gap: 6px;
    }
    body[data-layout="top-nav"] .nav-item {
      width: auto;
      padding: 9px 13px;
      font-size: 0.84rem;
    }
    body[data-layout="top-nav"] .dev-section-label {
      width: auto;
      border-top: 0;
      margin: 0 4px;
      padding-top: 0;
      align-self: center;
    }
    body[data-layout="top-nav"] .role-box {
      margin-top: 10px;
      display: flex;
      align-items: center;
      gap: 12px;
    }
    body[data-layout="top-nav"] .role-box label {
      margin-bottom: 0;
      white-space: nowrap;
    }
    body[data-layout="top-nav"] .role-box .select {
      max-width: 260px;
    }

    /* Левый сайдбар */
    .sidebar {
      width: 274px;
      flex-shrink: 0;
      background: var(--sidebar-bg);
      backdrop-filter: blur(18px);
      -webkit-backdrop-filter: blur(18px);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 16px 12px;
      box-shadow: var(--shadow);
      position: sticky;
      top: 30px;
      animation: fadeSlideDown calc(0.6s / var(--anim-speed)) cubic-bezier(0.22, 1, 0.36, 1) both;
      transition: width 0.3s ease, background 0.35s ease;
    }

    .nav-list {
      display: flex;
      flex-direction: column;
      gap: 4px;
    }

    .nav-item {
      position: relative;
      overflow: hidden;
      display: flex;
      align-items: center;
      gap: 12px;
      width: 100%;
      padding: 11px 14px;
      border-radius: 14px;
      border: 1px solid transparent;
      background: transparent;
      color: var(--text);
      font-family: inherit;
      font-size: 0.9rem;
      font-weight: 600;
      text-align: left;
      cursor: pointer;
      transition: transform 0.2s cubic-bezier(0.22, 1, 0.36, 1),
                  border-color 0.25s ease,
                  background 0.25s ease,
                  box-shadow 0.25s ease;
    }

    .nav-item::after {
      content: "";
      position: absolute;
      top: 0;
      left: -120%;
      width: 60%;
      height: 100%;
      background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.18), transparent);
      transform: skewX(-22deg);
      transition: left 0.55s ease;
    }

    .nav-item:hover::after {
      left: 150%;
    }

    .nav-item:hover {
      background: rgba(255, 255, 255, 0.08);
      transform: translateX(4px);
    }

    .nav-item.active {
      background: linear-gradient(135deg, var(--gold-soft), var(--emerald-soft));
      border-color: var(--border-glow);
      box-shadow: 0 6px 22px rgba(255, 209, 102, 0.16);
    }

    .nav-ico {
      width: 22px;
      text-align: center;
      font-size: 1rem;
      flex-shrink: 0;
      transition: transform 0.25s ease;
    }


    .nav-item:hover .nav-ico {
      transform: scale(1.2) rotate(-6deg);
    }

    .dev-section-label {
      margin: 10px 8px 6px;
      padding-top: 10px;
      border-top: 1px dashed var(--border-glow);
      font-size: 0.72rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--gold);
      display: flex;
      align-items: center;
      justify-content: space-between;
    }

    .role-box {
      margin-top: 14px;
      padding: 12px;
      border-radius: 14px;
      background: rgba(7, 17, 31, 0.45);
      border: 1px solid var(--border);
    }

    .role-box label {
      display: block;
      font-size: 0.76rem;
      color: var(--gold);
      font-weight: 700;
      margin-bottom: 6px;
    }

    /* Правая часть */
    .main-area {
      flex: 1;
      min-width: 0;
    }

    /* Шапка */
    .topbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      padding: 18px 24px;
      background: var(--panel);
      backdrop-filter: blur(18px);
      -webkit-backdrop-filter: blur(18px);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      box-shadow: var(--shadow);
      animation: fadeSlideDown calc(0.65s / var(--anim-speed)) cubic-bezier(0.22, 1, 0.36, 1) both;
    }

    .brand {
      display: flex;
      align-items: center;
      gap: 14px;
    }

    .brand-badge {
      width: 50px;
      height: 50px;
      border-radius: 15px;
      display: grid;
      place-items: center;
      font-size: 24px;
      background: linear-gradient(135deg, var(--gold-soft), var(--emerald-soft));
      border: 1px solid var(--border-glow);
      box-shadow: 0 0 24px var(--gold-soft);
      animation: floatSlow calc(3.6s / var(--anim-speed)) ease-in-out infinite;
    }

    @keyframes floatSlow {
      0%, 100% { transform: translateY(0px) rotate(0deg); }
      50% { transform: translateY(-5px) rotate(4deg); }
    }

    .brand-title {
      font-size: 1.2rem;
      font-weight: 800;
      letter-spacing: -0.01em;
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }

    .ny-pill {
      font-size: 0.72rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      padding: 3px 10px;
      border-radius: 999px;
      background: linear-gradient(90deg, var(--ruby-soft), var(--gold-soft));
      border: 1px solid var(--border-glow);
      color: var(--gold);
      animation: shimmerPill calc(3s / var(--anim-speed)) ease-in-out infinite;
    }

    @keyframes shimmerPill {
      0%, 100% { box-shadow: 0 0 0 rgba(255, 209, 102, 0); }
      50% { box-shadow: 0 0 14px var(--gold-soft); }
    }

    .brand-sub {
      font-size: 0.85rem;
      color: var(--muted);
      margin-top: 2px;
    }

    .top-actions {
      display: flex;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
    }

    .user-chip {
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 8px 14px;
      border-radius: 14px;
      background: rgba(255, 255, 255, 0.06);
      border: 1px solid var(--border);
      font-size: 0.88rem;
    }

    .status-dot {
      width: 9px;
      height: 9px;
      border-radius: 50%;
      background: var(--emerald);
      box-shadow: 0 0 10px var(--emerald);
      animation: pulseDot calc(1.8s / var(--anim-speed)) infinite;
    }

    @keyframes pulseDot {
      0%, 100% { transform: scale(1); opacity: 1; }
      50% { transform: scale(1.4); opacity: 0.65; }
    }

    /* Кнопки */
    .btn {
      position: relative;
      overflow: hidden;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      padding: 10px 16px;
      border-radius: 13px;
      border: 1px solid var(--border);
      background: rgba(255, 255, 255, 0.06);
      color: var(--text);
      font-family: inherit;
      font-size: 0.88rem;
      font-weight: 600;
      cursor: pointer;
      transition: transform 0.2s cubic-bezier(0.22, 1, 0.36, 1),
                  border-color 0.25s ease,
                  background 0.25s ease,
                  box-shadow 0.25s ease;
    }

    .btn::after {
      content: "";
      position: absolute;
      top: 0;
      left: -120%;
      width: 60%;
      height: 100%;
      background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.24), transparent);
      transform: skewX(-22deg);
      transition: left 0.55s ease;
    }

    .btn:hover::after {
      left: 150%;
    }

    .btn:hover {
      transform: translateY(-2px);
      border-color: var(--border-glow);
      background: rgba(255, 255, 255, 0.12);
    }

    .btn:active {
      transform: translateY(0) scale(0.97);
    }

    .btn-gold {
      background: linear-gradient(135deg, var(--gold), var(--emerald));
      color: #07111f;
      border-color: transparent;
      font-weight: 800;
      box-shadow: 0 8px 24px var(--gold-soft);
    }

    .btn-gold:hover {
      box-shadow: 0 12px 30px var(--gold-soft);
      filter: brightness(1.06);
    }

    .btn-emerald {
      background: var(--emerald-soft);
      border-color: rgba(46, 196, 182, 0.45);
      color: var(--ice);
    }

    .btn-ruby {
      background: var(--ruby-soft);
      border-color: rgba(255, 89, 100, 0.45);
      color: #ff9aa2;
    }

    /* Контент разделов */
    .tab-panel {
      display: none;
      margin-top: 16px;
      animation: panelEnter calc(0.42s / var(--anim-speed)) cubic-bezier(0.22, 1, 0.36, 1) both;
    }

    .tab-panel.active {
      display: block;
    }

    /* Переключатель двух списков заявок — в общей новогодней теме панели. */
    .app-status-tabs {
      display: inline-flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 7px;
      padding: 6px;
      margin: 2px 0 16px;
      border: 1px solid var(--border);
      border-radius: 15px;
      background: rgba(5, 17, 32, .42);
      box-shadow: inset 0 1px 0 rgba(255,255,255,.035);
    }
    .app-status-tab {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 9px;
      min-height: 40px;
      padding: 9px 17px;
      border: 1px solid transparent;
      border-radius: 11px;
      background: transparent;
      color: var(--muted);
      font: inherit;
      font-size: .88rem;
      font-weight: 750;
      cursor: pointer;
      transition: background .2s ease, color .2s ease, border-color .2s ease, box-shadow .2s ease, transform .2s ease;
    }
    .app-status-tab:hover {
      color: var(--text);
      background: rgba(255,255,255,.055);
      transform: translateY(-1px);
    }
    .app-status-tab.active {
      color: var(--text);
      border-color: var(--border-glow);
      background: linear-gradient(120deg, var(--gold-soft), var(--emerald-soft));
      box-shadow: 0 5px 16px rgba(255, 209, 102, .11);
    }
    .app-status-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      flex: 0 0 8px;
      box-shadow: 0 0 9px currentColor;
    }
    .app-status-dot.pending { background: var(--gold); color: var(--gold); }
    .app-status-dot.reviewed { background: #43d6ad; color: #43d6ad; }
    body[data-theme="arctic-light"] .app-status-tabs { background: rgba(255,255,255,.72); }
    @media (max-width: 520px) {
      .app-status-tabs { display: flex; width: 100%; }
      .app-status-tab { flex: 1 1 0; padding-inline: 10px; }
    }

    @keyframes panelEnter {
      from {
        opacity: 0;
        transform: translateY(16px) scale(0.985);
      }
      to {
        opacity: 1;
        transform: translateY(0) scale(1);
      }
    }

    @keyframes fadeSlideDown {
      from {
        opacity: 0;
        transform: translateY(-14px);
      }
      to {
        opacity: 1;
        transform: translateY(0);
      }
    }

    /* Карточки метрик */
    .stats-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
      gap: 16px;
    }

    .stat-card {
      position: relative;
      padding: 20px 22px;
      border-radius: var(--radius);
      background: var(--panel);
      backdrop-filter: blur(16px);
      border: 1px solid var(--border);
      box-shadow: var(--shadow);
      overflow: hidden;
      transition: transform 0.28s cubic-bezier(0.22, 1, 0.36, 1), border-color 0.28s ease, box-shadow 0.28s ease;
    }

    .stat-card::before {
      content: "";
      position: absolute;
      top: 0;
      left: 0;
      right: 0;
      height: 3px;
      background: linear-gradient(90deg, var(--gold), var(--emerald), var(--ruby));
      opacity: 0.85;
    }

    .stat-card:hover {
      transform: translateY(-6px) scale(1.01);
      border-color: var(--border-glow);
      box-shadow: 0 24px 55px rgba(0, 0, 0, 0.5);
    }

    .stat-label {
      font-size: 0.84rem;
      color: var(--muted);
      display: flex;
      align-items: center;
      justify-content: space-between;
    }

    .stat-value {
      font-size: 2rem;
      font-weight: 800;
      margin-top: 8px;
      color: var(--gold);
      letter-spacing: -0.02em;
    }

    .stat-note {
      font-size: 0.78rem;
      color: var(--ice);
      margin-top: 6px;
    }

    /* Секции и таблицы */
    .card {
      margin-top: 18px;
      padding: 22px;
      border-radius: var(--radius);
      background: var(--panel);
      backdrop-filter: blur(16px);
      border: 1px solid var(--border);
      box-shadow: var(--shadow);
      transition: border-color 0.25s ease, transform 0.25s ease;
    }

    .card-header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 16px;
    }

    .card-title {
      font-size: 1.08rem;
      font-weight: 700;
      display: flex;
      align-items: center;
      gap: 8px;
    }

    .toolbar {
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      align-items: center;
    }

    .input, .select, .textarea {
      width: 100%;
      min-height: 42px;
      padding: 10px 14px;
      border-radius: 12px;
      border: 1px solid var(--border);
      background-color: var(--panel-strong);
      color: var(--text);
      font-family: inherit;
      font-size: 0.9rem;
      outline: none;
      transition: border-color 0.2s ease, box-shadow 0.2s ease, background 0.2s ease;
    }

    /* Selects keep the panel theme instead of the browser's default white menu. */
    select.select {
      color-scheme: dark;
      appearance: none;
      -webkit-appearance: none;
      padding-right: 42px;
      cursor: pointer;
      background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='16' height='16' viewBox='0 0 24 24' fill='none' stroke='%23ffd166' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m6 9 6 6 6-6'/%3E%3C/svg%3E");
      background-repeat: no-repeat;
      background-position: right 14px center;
      background-size: 16px;
    }
    select.select option {
      background: #10233c;
      color: #f5f9ff;
      padding: 12px 14px;
    }
    select.select option:checked {
      background: #29445f;
      color: #ffd166;
      font-weight: 800;
    }
    select.select:hover {
      border-color: var(--border-glow);
      background-color: var(--panel-strong);
    }
    body[data-theme="arctic-light"] select.select {
      color-scheme: light;
    }
    body[data-theme="arctic-light"] select.select option {
      background: #f8fafc;
      color: #0f172a;
    }
    body[data-theme="arctic-light"] select.select option:checked {
      background: #dbeafe;
      color: #1d4ed8;
    }
    .select:disabled { opacity: .58; cursor: not-allowed; }

    .toolbar .input, .toolbar .select {
      width: auto;
      min-width: 200px;
    }

    .input:focus, .select:focus, .textarea:focus {
      border-color: var(--gold);
      box-shadow: 0 0 0 3px var(--gold-soft);
    }

    .table-wrap {
      overflow-x: auto;
      border-radius: 14px;
      border: 1px solid rgba(255, 255, 255, 0.08);
    }

    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.88rem;
    }

    th, td {
      padding: 13px 15px;
      text-align: left;
      border-bottom: 1px solid rgba(255, 255, 255, 0.06);
      white-space: nowrap;
    }

    th {
      background: rgba(255, 255, 255, 0.04);
      color: var(--muted);
      font-weight: 700;
      font-size: 0.8rem;
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }

    tbody tr {
      transition: background 0.2s ease, transform 0.2s ease;
    }

    tbody tr:hover {
      background: var(--gold-soft);
    }

    .badge {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 0.78rem;
      font-weight: 700;
    }

    .badge-wait {
      background: var(--gold-soft);
      color: var(--gold);
      border: 1px solid rgba(255, 209, 102, 0.35);
    }

    .badge-ok {
      background: var(--emerald-soft);
      color: var(--ice);
      border: 1px solid rgba(46, 196, 182, 0.35);
    }

    .badge-no {
      background: var(--ruby-soft);
      color: #ff9aa2;
      border: 1px solid rgba(255, 89, 100, 0.35);
    }

    /* Сетка выбора тем и расположения */
    .theme-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
      gap: 12px;
      margin-top: 10px;
    }

    .theme-card {
      padding: 14px;
      border-radius: 16px;
      border: 1px solid var(--border);
      background: rgba(255, 255, 255, 0.04);
      cursor: pointer;
      transition: transform 0.22s ease, border-color 0.22s ease, box-shadow 0.22s ease;
      text-align: left;
      color: var(--text);
      font-family: inherit;
    }

    .theme-card:hover {
      transform: translateY(-3px);
      border-color: var(--border-glow);
    }

    .theme-card.active {
      border-color: var(--gold);
      box-shadow: 0 0 22px var(--gold-soft);
      background: var(--gold-soft);
    }

    .theme-swatches {
      display: flex;
      gap: 6px;
      margin-bottom: 8px;
    }

    .swatch {
      width: 18px;
      height: 18px;
      border-radius: 50%;
      border: 1px solid rgba(255, 255, 255, 0.35);
    }

    .layout-btns {
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-top: 10px;
    }

    .layout-btn.active {
      border-color: var(--gold);
      background: var(--gold-soft);
      color: var(--gold);
    }

    .settings-stack {
      display: flex;
      flex-direction: column;
      gap: 12px;
      margin-top: 12px;
    }

    .toggle-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 12px 14px;
      border-radius: 14px;
      background: rgba(255, 255, 255, 0.04);
      border: 1px solid var(--border);
      cursor: pointer;
      font-size: 0.9rem;
    }

    /* Формы */
    .form-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
      gap: 14px;
    }

    .field label {
      display: block;
      font-size: 0.82rem;
      color: var(--muted);
      margin-bottom: 6px;
      font-weight: 600;
    }

    .field-full {
      grid-column: 1 / -1;
    }

    /* Themed scrollbar for long tables and the Google Sheets viewer. */
    * { scrollbar-width: thin; scrollbar-color: var(--gold) rgba(255,255,255,.07); }
    *::-webkit-scrollbar { width: 9px; height: 9px; }
    *::-webkit-scrollbar-track { background: rgba(255,255,255,.055); border-radius: 999px; }
    *::-webkit-scrollbar-thumb {
      background: linear-gradient(180deg, var(--gold), var(--emerald));
      border: 2px solid var(--panel-strong);
      border-radius: 999px;
    }
    *::-webkit-scrollbar-thumb:hover { filter: brightness(1.15); }

    .site-avatar, .user-avatar {
      display: block;
      object-fit: cover;
      flex: 0 0 auto;
      border: 1px solid var(--border-glow);
      box-shadow: 0 0 22px var(--gold-soft);
      background: var(--panel-strong);
    }
    .site-avatar { width: 100%; height: 100%; border: 0; border-radius: inherit; }
    .user-avatar { width: 36px; height: 36px; border-radius: 50%; }
    .user-chip { gap: 10px; }
    .user-chip-copy { min-width: 0; }
    .brand-badge { overflow: hidden; }
    .ny-countdown {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      border: 1px solid var(--border-glow);
      color: var(--ice);
      background: linear-gradient(90deg, var(--emerald-soft), var(--gold-soft));
      border-radius: 999px;
      padding: 4px 10px;
      font-size: .72rem;
      font-weight: 800;
      letter-spacing: .02em;
      white-space: nowrap;
    }
    .staff-switcher {
      display: flex;
      flex-wrap: wrap;
      gap: 9px;
      margin-bottom: 14px;
    }
    .staff-view-btn {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      border: 1px solid var(--border);
      border-radius: 13px;
      padding: 10px 16px;
      color: var(--muted);
      background: var(--panel);
      font: inherit;
      font-weight: 800;
      cursor: pointer;
      transition: .2s ease;
    }
    .staff-view-btn.active, .staff-view-btn:hover {
      color: var(--text);
      border-color: var(--border-glow);
      background: linear-gradient(120deg, var(--gold-soft), var(--emerald-soft));
      box-shadow: 0 0 18px var(--gold-soft);
    }
    .staff-view-btn[hidden], .staff-view[hidden] { display: none !important; }
    .staff-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      min-width: 330px;
      max-width: 470px;
    }
    .btn-mini {
      padding: 6px 9px;
      border-radius: 9px;
      font-size: .75rem;
      line-height: 1.15;
      white-space: nowrap;
    }
    .modal-wide { max-width: 620px; max-height: min(86vh, 820px); overflow: auto; }
    .modal-form-grid { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 12px; }
    .modal-form-grid .field-full { grid-column: 1 / -1; }
    .action-hint { color: var(--muted); font-size: .84rem; line-height: 1.55; margin: -4px 0 12px; }
    .check-card {
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 12px 14px;
      border: 1px solid var(--border);
      border-radius: 12px;
      background: rgba(255,255,255,.045);
    }
    /* Единый стиль чекбоксов — в цвет текущей темы, без стандартной синей заливки браузера. */
    input[type="checkbox"] {
      -webkit-appearance: none;
      appearance: none;
      width: 19px;
      height: 19px;
      min-width: 19px;
      min-height: 19px;
      margin: 0;
      display: inline-grid;
      place-content: center;
      vertical-align: middle;
      border: 1.5px solid var(--border-glow);
      border-radius: 6px;
      background: linear-gradient(145deg, var(--panel-strong), var(--panel));
      box-shadow: inset 0 1px 3px rgba(0,0,0,.24), 0 0 0 0 var(--gold-soft);
      cursor: pointer;
      flex: 0 0 19px;
      transition: background .18s ease, border-color .18s ease, box-shadow .18s ease, transform .18s ease;
    }
    input[type="checkbox"]::before {
      content: "";
      width: 9px;
      height: 5px;
      border: solid var(--ice);
      border-width: 0 0 2px 2px;
      transform: translateY(-1px) rotate(-45deg) scale(0);
      transform-origin: center;
      transition: transform .16s ease;
    }
    input[type="checkbox"]:checked {
      border-color: var(--gold);
      background: linear-gradient(135deg, var(--gold), var(--emerald));
      box-shadow: 0 0 0 3px var(--gold-soft), 0 0 14px var(--gold-soft);
    }
    input[type="checkbox"]:checked::before { transform: translateY(-1px) rotate(-45deg) scale(1); }
    input[type="checkbox"]:hover { border-color: var(--gold); }
    input[type="checkbox"]:focus-visible {
      outline: 2px solid var(--ice);
      outline-offset: 3px;
    }
    input[type="checkbox"]:disabled { opacity: .48; cursor: not-allowed; }
    .toggle-row input[type="checkbox"] { margin-left: auto; }
    .check-card input[type="checkbox"] { width: 19px; height: 19px; }

    /* Тематический выбор роли для аккаунтов сотрудников. */
    .role-picker { position: relative; width: 100%; min-width: 190px; }
    .role-picker-trigger {
      width: 100%; min-height: 42px; display: flex; align-items: center; justify-content: space-between;
      gap: 12px; padding: 10px 13px; border: 1px solid var(--border-glow); border-radius: 12px;
      color: var(--text); background: linear-gradient(145deg, var(--panel-strong), var(--panel));
      font: inherit; font-size: .88rem; font-weight: 700; text-align: left; cursor: pointer;
      box-shadow: inset 0 1px 0 rgba(255,255,255,.035); transition: border-color .2s ease, box-shadow .2s ease, transform .2s ease;
    }
    .role-picker-trigger:hover, .role-picker.open .role-picker-trigger {
      border-color: var(--gold); box-shadow: 0 0 0 3px var(--gold-soft), 0 8px 20px rgba(0,0,0,.16);
    }
    .role-picker-trigger:disabled { opacity: .55; cursor: not-allowed; }
    .role-picker-current { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .role-picker-chevron { color: var(--gold); font-size: .78rem; transition: transform .2s ease; }
    .role-picker.open .role-picker-chevron { transform: rotate(180deg); }
    .role-picker-menu {
      display: none; position: absolute; z-index: 80; top: calc(100% + 7px); left: 0; right: 0;
      max-height: 260px; overflow-y: auto; padding: 6px; border: 1px solid var(--border-glow);
      border-radius: 14px; background: var(--sidebar-bg); backdrop-filter: blur(18px); -webkit-backdrop-filter: blur(18px);
      box-shadow: 0 18px 45px rgba(0,0,0,.42);
    }
    .role-picker.open .role-picker-menu { display: grid; gap: 4px; }
    .role-picker-option {
      display: flex; align-items: center; justify-content: space-between; gap: 10px; width: 100%;
      padding: 10px 11px; border: 1px solid transparent; border-radius: 10px; color: var(--text);
      background: transparent; font: inherit; font-size: .84rem; text-align: left; cursor: pointer;
      transition: background .18s ease, border-color .18s ease, transform .18s ease;
    }
    .role-picker-option:hover { background: var(--gold-soft); border-color: var(--border-glow); transform: translateX(2px); }
    .role-picker-option.selected { color: var(--gold); background: linear-gradient(120deg, var(--gold-soft), var(--emerald-soft)); border-color: var(--border-glow); font-weight: 800; }
    .role-picker-check { color: var(--ice); font-weight: 900; }
    .account-role-cell { min-width: 210px; }
    .account-role-cell .role-picker { min-width: 205px; }
    .account-role-cell .role-picker.open { z-index: 95; }
    .table-wrap:has(.account-role-cell .role-picker.open) { overflow: visible; }

    /* Управление видимостью листов Google Sheets для обычных сотрудников. */
    .sheet-visibility-intro { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:14px; }
    .sheet-visibility-summary { display:flex; gap:8px; flex-wrap:wrap; }
    .sheet-summary-chip { display:inline-flex; align-items:center; gap:7px; padding:7px 11px; border:1px solid var(--border); border-radius:999px; background:rgba(255,255,255,.045); color:var(--muted); font-size:.78rem; font-weight:700; }
    .sheet-visibility-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(245px,1fr)); gap:12px; margin-top:16px; }
    .sheet-visibility-card { position:relative; display:flex; flex-direction:column; gap:12px; min-height:142px; padding:15px; border:1px solid var(--border); border-radius:16px; background:linear-gradient(145deg,rgba(255,255,255,.055),rgba(255,255,255,.018)); transition:border-color .2s ease,transform .2s ease,box-shadow .2s ease; }
    .sheet-visibility-card:hover { transform:translateY(-2px); border-color:var(--border-glow); box-shadow:0 12px 28px rgba(0,0,0,.2); }
    .sheet-visibility-card.is-visible { border-color:rgba(46,196,182,.3); }
    .sheet-card-top { display:flex; align-items:flex-start; gap:10px; }
    .sheet-card-icon { width:38px; height:38px; flex:0 0 38px; display:grid; place-items:center; border-radius:12px; border:1px solid var(--border-glow); background:linear-gradient(135deg,var(--gold-soft),var(--emerald-soft)); font-size:18px; }
    .sheet-card-name { font-weight:800; font-size:.92rem; line-height:1.35; overflow-wrap:anywhere; }
    .sheet-card-description { margin-top:4px; color:var(--muted); font-size:.76rem; line-height:1.45; }
    .sheet-card-footer { display:flex; align-items:center; justify-content:space-between; gap:10px; margin-top:auto; }
    .sheet-state { font-size:.72rem; color:var(--muted); font-weight:700; }
    .sheet-state.visible { color:var(--ice); }
    .sheet-switch { display:inline-flex; align-items:center; gap:8px; padding:6px 9px; border:1px solid var(--border); border-radius:999px; background:rgba(0,0,0,.12); color:var(--text); font:inherit; font-size:.72rem; font-weight:800; cursor:pointer; transition:border-color .2s ease,background .2s ease; }
    .sheet-switch:hover { border-color:var(--gold); }
    .sheet-switch:disabled { opacity:.5; cursor:wait; }
    .sheet-switch-track { width:34px; height:19px; padding:2px; border-radius:999px; background:rgba(148,163,184,.35); transition:background .2s ease; }
    .sheet-switch-knob { display:block; width:15px; height:15px; border-radius:50%; background:#f7fafc; box-shadow:0 1px 4px rgba(0,0,0,.35); transition:transform .2s ease; }
    .sheet-switch[aria-checked="true"] .sheet-switch-track { background:linear-gradient(90deg,var(--emerald),var(--ice)); }
    .sheet-switch[aria-checked="true"] .sheet-switch-knob { transform:translateX(15px); }
    .sheet-category-title { grid-column:1/-1; margin:9px 2px 0; color:var(--gold); font-size:.76rem; font-weight:900; letter-spacing:.06em; text-transform:uppercase; }
    @media (max-width: 680px) {
      .modal-form-grid { grid-template-columns: 1fr; }
      .modal-form-grid .field-full { grid-column: auto; }
      .staff-actions { min-width: 250px; }
      .ny-countdown { font-size: .66rem; }
    }

    /* Модальные окна */
    .modal-backdrop {
      position: fixed;
      inset: 0;
      background: rgba(4, 10, 18, 0.72);
      backdrop-filter: blur(8px);
      display: none;
      align-items: center;
      justify-content: center;
      padding: 20px;
      z-index: 50;
      opacity: 0;
      transition: opacity 0.25s ease;
    }

    .modal-backdrop.open {
      display: flex;
      opacity: 1;
    }

    .modal {
      width: 100%;
      max-width: 500px;
      background: var(--panel-strong);
      border: 1px solid var(--border-glow);
      border-radius: var(--radius);
      padding: 24px;
      box-shadow: 0 25px 70px rgba(0, 0, 0, 0.65);
      transform: translateY(16px) scale(0.96);
      transition: transform 0.28s cubic-bezier(0.22, 1, 0.36, 1);
    }

    .modal-backdrop.open .modal {
      transform: translateY(0) scale(1);
    }

    .modal-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 16px;
    }

    .modal-actions {
      display: flex;
      justify-content: flex-end;
      gap: 10px;
      margin-top: 18px;
    }

    /* Окно заявки — компактная шапка и отдельная внутренняя прокрутка */
    body.modal-open { overflow: hidden; }
    .application-modal {
      width: min(980px, calc(100vw - 32px));
      max-width: 980px;
      height: min(88dvh, 900px);
      min-height: min(460px, calc(100dvh - 28px));
      max-height: calc(100dvh - 28px);
      min-width: 0;
      padding: 0;
      display: flex;
      flex-direction: column;
      overflow: hidden;
      border-radius: 22px;
      background: linear-gradient(155deg, var(--panel-strong), var(--panel));
    }
    .application-modal-head { flex: 0 0 auto; display:flex; align-items:center; justify-content:space-between; gap:16px; padding:18px 22px; border-bottom:1px solid var(--border); background:linear-gradient(110deg,var(--gold-soft),transparent 58%,var(--emerald-soft)); }
    .application-modal-heading { display:flex; align-items:center; gap:13px; min-width:0; }
    .application-modal-heading h3 { margin:0; line-height:1.25; overflow-wrap:anywhere; }
    .application-modal-icon { width:44px; height:44px; flex:0 0 44px; display:grid; place-items:center; border-radius:14px; background:linear-gradient(135deg,var(--gold-soft),var(--ice-soft)); border:1px solid var(--border-glow); font-size:21px; }
    .application-close { flex:0 0 auto; min-width:40px; padding:8px 11px; }
    .application-modal-body { flex:1 1 auto; min-height:0; overflow-y:auto; overscroll-behavior:contain; padding:20px 22px 24px; scrollbar-width:thin; scrollbar-color:var(--gold) rgba(255,255,255,.06); }
    .application-modal-body::-webkit-scrollbar { width:9px; }
    .application-modal-body::-webkit-scrollbar-track { background:rgba(255,255,255,.035); border-radius:9px; }
    .application-modal-body::-webkit-scrollbar-thumb { background:linear-gradient(var(--gold),var(--emerald)); border:2px solid transparent; background-clip:padding-box; border-radius:9px; }
    .application-modal-footer { flex:0 0 auto; display:flex; justify-content:space-between; align-items:center; gap:12px; padding:14px 22px; border-top:1px solid var(--border); background:var(--panel-strong); }
    .application-actions { display:flex; flex-wrap:wrap; gap:8px; margin:0; }
    .application-answer-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
    .application-answer-card { min-width:0; padding:13px 14px; border:1px solid var(--border); border-radius:14px; background:linear-gradient(145deg,rgba(255,255,255,.045),rgba(255,255,255,.018)); }
    .application-answer-question { display:block; margin-bottom:7px; color:var(--gold); font-size:.76rem; font-weight:900; letter-spacing:.025em; }
    .application-answer-value { display:block; color:var(--text); line-height:1.55; overflow-wrap:anywhere; white-space:pre-wrap; }
    .application-raw-note { margin:0; color:var(--muted); font-size:.82rem; line-height:1.5; }
    .application-modal-body { scrollbar-gutter:stable; }
    .application-summary-grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:10px; margin-bottom:16px; }
    .application-summary-card { min-width:0; padding:12px 14px; border:1px solid var(--border); border-radius:14px; background:rgba(255,255,255,.035); }
    .application-summary-label { display:block; margin-bottom:5px; color:var(--muted); font-size:.72rem; font-weight:800; letter-spacing:.04em; text-transform:uppercase; }
    .application-summary-value { display:block; color:var(--text); font-weight:800; overflow-wrap:anywhere; }
    .application-detail-card { margin-top:13px; padding:16px; border:1px solid var(--border); border-radius:16px; background:rgba(255,255,255,.028); }
    .application-detail-card h4 { display:flex; align-items:center; gap:8px; margin:0 0 11px; color:var(--text); font-size:.96rem; }
    .application-pre { margin:0; padding:14px; border:1px solid var(--border); border-radius:12px; background:rgba(0,0,0,.13); color:var(--text); white-space:pre-wrap; overflow-wrap:anywhere; word-break:break-word; font:inherit; font-size:.9rem; line-height:1.7; }
    .application-link { display:inline-flex; align-items:center; gap:8px; margin-top:12px; color:var(--ice); font-weight:800; text-decoration:none; }
    .application-requirements { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; }
    .application-requirement { display:flex; align-items:flex-start; gap:8px; padding:10px 11px; border:1px solid var(--border); border-radius:11px; background:rgba(255,255,255,.025); color:var(--muted); font-size:.82rem; line-height:1.4; }
    .application-requirement.ok { border-color:rgba(46,196,182,.24); color:var(--text); }
    .application-requirement-mark { color:var(--ice); font-weight:900; }
    .application-log-list { display:grid; gap:7px; margin:0; padding:0; list-style:none; }
    .application-log-list li { padding:9px 11px; border:1px solid var(--border); border-radius:10px; color:var(--muted); font-size:.82rem; line-height:1.5; overflow-wrap:anywhere; }
    .application-empty-note { color:var(--muted); font-size:.85rem; }
    .application-loading { display:flex; align-items:center; gap:12px; padding:36px 12px; justify-content:center; color:var(--muted); }
    .application-loading-spinner { width:19px; height:19px; border:2px solid var(--border-glow); border-top-color:var(--gold); border-radius:50%; animation:application-spin .8s linear infinite; }
    @keyframes application-spin { to { transform:rotate(360deg); } }

    /* Красивый выбор участника и роли для кадрового назначения */
    .appointment-layout { display:grid; grid-template-columns:minmax(0,1.1fr) minmax(0,.9fr); gap:18px; }
    .appointment-column { min-width:0; padding:16px; border:1px solid var(--border); border-radius:18px; background:rgba(255,255,255,.025); }
    .appointment-section-head { display:flex; align-items:center; gap:10px; margin-bottom:14px; }
    .appointment-step { width:32px; height:32px; display:grid; place-items:center; flex:0 0 32px; border-radius:10px; color:var(--gold); background:var(--gold-soft); border:1px solid var(--border-glow); font-size:.78rem; font-weight:900; }
    .appointment-section-head strong,.appointment-section-head small { display:block; }
    .appointment-section-head small { margin-top:3px; color:var(--muted); font-size:.74rem; }
    .appointment-member-list { display:flex; flex-direction:column; gap:6px; max-height:430px; overflow:auto; margin-top:10px; padding-right:4px; scrollbar-width:thin; scrollbar-color:var(--gold) rgba(255,255,255,.05); }
    .appointment-member-option { display:flex; width:100%; align-items:center; justify-content:space-between; gap:10px; padding:10px 12px; text-align:left; color:var(--text); background:rgba(255,255,255,.025); border:1px solid var(--border); border-radius:12px; cursor:pointer; transition:.18s ease; }
    .appointment-member-option:hover { border-color:var(--border-glow); background:var(--gold-soft); }
    .appointment-member-option.selected { border-color:var(--gold); background:linear-gradient(110deg,var(--gold-soft),var(--emerald-soft)); box-shadow:0 0 0 2px var(--gold-soft); }
    .appointment-member-main { min-width:0; }
    .appointment-member-main strong,.appointment-member-main small { display:block; overflow-wrap:anywhere; }
    .appointment-member-main small { color:var(--muted); margin-top:3px; font-size:.7rem; }
    .appointment-member-tag { flex:0 0 auto; color:var(--muted); font-size:.67rem; font-weight:800; }
    .appointment-member-tag.in-staff { color:var(--ice); }
    .appointment-selected-note { margin-top:11px; min-height:38px; padding:10px 12px; border:1px dashed var(--border-glow); border-radius:11px; color:var(--muted); font-size:.78rem; overflow-wrap:anywhere; }
    .appointment-role-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; }
    .appointment-role-option,.role-choice-option { display:flex; align-items:center; justify-content:flex-start; gap:9px; min-height:48px; padding:11px 12px; text-align:left; color:var(--text); background:rgba(255,255,255,.03); border:1px solid var(--border); border-radius:12px; cursor:pointer; font:inherit; font-size:.82rem; font-weight:800; transition:.18s ease; }
    .appointment-role-option:hover,.role-choice-option:hover { border-color:var(--border-glow); background:var(--gold-soft); }
    .appointment-role-option.selected,.role-choice-option.selected { border-color:var(--gold); background:linear-gradient(120deg,var(--gold-soft),var(--emerald-soft)); box-shadow:0 0 0 2px var(--gold-soft); }
    .appointment-role-mark { display:grid; place-items:center; width:24px; height:24px; flex:0 0 24px; border-radius:8px; color:var(--gold); background:rgba(255,255,255,.06); }
    .appointment-submit-wrap { margin-top:18px; padding-top:15px; border-top:1px solid var(--border); }
    .appointment-submit-wrap .btn { width:100%; justify-content:center; }
    .appointment-submit-wrap .brand-sub { margin-top:8px; text-align:center; font-size:.73rem; }
    .appointment-empty { padding:20px 10px; text-align:center; color:var(--muted); font-size:.82rem; }
    .role-choice-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; }
    .role-choice-option { width:100%; }
    .custom-days-field[hidden] { display:none !important; }
    @media (max-width:760px) {
      .appointment-layout { grid-template-columns:1fr; }
      .application-summary-grid { grid-template-columns:repeat(2,minmax(0,1fr)); }
    }
    @media (max-width:560px) {
      .application-modal { width:calc(100vw - 16px); height:92dvh; min-height:0; max-height:92dvh; }
      .application-modal-head,.application-modal-body { padding-left:14px; padding-right:14px; }
      .application-modal-footer { padding:11px 14px; flex-wrap:wrap; }
      .application-summary-grid,.application-requirements,.appointment-role-grid,.role-choice-grid,.application-answer-grid { grid-template-columns:1fr; }
    }

    /* Тосты */
    .toast-container {
      position: fixed;
      right: 20px;
      bottom: 20px;
      z-index: 80;
      display: flex;
      flex-direction: column;
      gap: 10px;
      max-width: 360px;
    }

    .toast {
      padding: 13px 16px;
      border-radius: 14px;
      background: var(--panel-strong);
      border: 1px solid var(--border-glow);
      box-shadow: var(--shadow);
      font-size: 0.88rem;
      display: flex;
      align-items: center;
      gap: 10px;
      animation: toastIn calc(0.35s / var(--anim-speed)) cubic-bezier(0.22, 1, 0.36, 1) both;
    }

    @keyframes toastIn {
      from { opacity: 0; transform: translateX(30px) scale(0.95); }
      to { opacity: 1; transform: translateX(0) scale(1); }
    }

    @media (max-width: 900px) {
      .app-shell,
      body[data-layout="sidebar-right"] .app-shell {
        flex-direction: column;
        padding-top: 26px;
      }
      .sidebar,
      body[data-layout="compact-sidebar"] .sidebar {
        width: 100%;
        position: static;
      }
      .nav-list {
        flex-direction: row;
        flex-wrap: wrap;
      }
      .nav-item {
        width: auto;
      }
      .dev-section-label {
        width: 100%;
      }
    }

    @media (max-width: 640px) {
      .topbar { padding: 14px 16px; }
      .stat-value { font-size: 1.65rem; }
    }

    /* Окно причины отказа */
    .application-reject-modal { max-width:480px; text-align:left; padding:28px; }
    .application-review-meta { margin-top:6px; color:var(--muted); font-size:.72rem; line-height:1.45; overflow-wrap:anywhere; }
    .application-reject-icon { display:grid; place-items:center; width:46px; height:46px; margin-bottom:16px; border-radius:15px; color:#ff8b9b; background:rgba(244,63,94,.13); border:1px solid rgba(244,63,94,.28); font-size:1.35rem; font-weight:900; }
    .application-reject-eyebrow { color:var(--gold); font-size:.68rem; font-weight:900; letter-spacing:.13em; }
    .application-reject-modal h3 { margin:7px 0 8px; font-size:1.35rem; }
    .application-reject-description { margin:0 0 16px; color:var(--muted); font-size:.86rem; line-height:1.55; }
    .application-reject-target { margin-bottom:17px; padding:10px 12px; border:1px solid var(--border); border-radius:11px; color:var(--text); background:rgba(255,255,255,.035); font-size:.8rem; }
    .application-reject-label { display:block; margin-bottom:7px; color:var(--text); font-size:.8rem; font-weight:850; }
    .application-reject-textarea { display:block; width:100%; min-height:112px; resize:vertical; padding:12px 13px; border:1px solid var(--border-glow); border-radius:12px; outline:none; color:var(--text); background:var(--panel); font:inherit; font-size:.86rem; line-height:1.5; }
    .application-reject-textarea:focus { border-color:var(--gold); box-shadow:0 0 0 3px var(--gold-soft); }
    .application-reject-hint { margin-top:7px; color:var(--muted); font-size:.7rem; }
    .application-reject-actions { display:flex; justify-content:flex-end; flex-wrap:wrap; gap:9px; margin-top:22px; }

    /* Адаптация Staff Logger для планшетов и телефонов */
    html { -webkit-text-size-adjust:100%; text-size-adjust:100%; }
    body { min-width:320px; overflow-x:hidden; }
    img,canvas,svg,video { max-width:100%; }
    button,a,input,select,textarea { touch-action:manipulation; }
    .table-wrap,.table-container,.table-scroll,.data-table-wrap { max-width:100%; overflow-x:auto; -webkit-overflow-scrolling:touch; }
    table { max-width:100%; }
    @media (min-width:761px) and (max-width:1100px) {
      .app-shell,body[data-layout="sidebar-right"] .app-shell { gap:16px; padding-left:16px; padding-right:16px; }
      .sidebar,body[data-layout="compact-sidebar"] .sidebar { width:220px; flex:0 0 220px; }
      .main-content { min-width:0; }
      .stats-grid,.dashboard-grid { grid-template-columns:repeat(2,minmax(0,1fr)); }
      .panel,.card { min-width:0; }
    }
    @media (max-width:760px) {
      .app-shell,body[data-layout="sidebar-right"] .app-shell { display:flex; flex-direction:column; gap:14px; padding:12px 12px 28px; }
      .sidebar,body[data-layout="compact-sidebar"] .sidebar { width:100%; max-width:none; position:static; flex:none; padding:12px; }
      .nav-list { display:flex; flex-direction:row; flex-wrap:nowrap; gap:7px; overflow-x:auto; padding:3px 1px 8px; scrollbar-width:thin; }
      .nav-item { flex:0 0 auto; width:auto; min-height:42px; white-space:nowrap; }
      .main-content,.content,.page-content { width:100%; min-width:0; }
      .topbar { position:relative; flex-wrap:wrap; gap:10px; }
      .stats-grid,.dashboard-grid { grid-template-columns:repeat(2,minmax(0,1fr)); }
      .panel,.card,.section-card { min-width:0; }
      .table-wrap,.table-container,.table-scroll,.data-table-wrap { overflow-x:auto; }
      table { min-width:620px; }
      .modal-backdrop { padding:10px; align-items:center; }
      .modal { max-height:calc(100dvh - 20px); overflow-y:auto; }
      .application-reject-modal { padding:21px; }
      .toast-container { right:10px; bottom:10px; left:10px; max-width:none; }
    }
    @media (max-width:480px) {
      .app-shell,body[data-layout="sidebar-right"] .app-shell { padding:8px 8px 22px; }
      .topbar { padding:12px; }
      .stats-grid,.dashboard-grid { grid-template-columns:1fr; }
      .stat-value { font-size:1.45rem; }
      .panel,.card,.section-card { padding:13px; border-radius:14px; }
      .btn { min-height:40px; }
      .application-reject-actions { display:grid; grid-template-columns:1fr; }
      .application-reject-actions .btn { width:100%; justify-content:center; }
      .application-modal { width:calc(100vw - 12px); height:94dvh; max-height:94dvh; }
      .application-modal-head,.application-modal-body { padding-left:12px; padding-right:12px; }
      .application-modal-footer { padding:10px 12px; }
    }
    @media (hover:none) and (pointer:coarse) {
      .nav-item,.btn,.appointment-role-option,.role-choice-option { min-height:44px; }
    }

    /* Mobile-first layout: all navigation and table content stays inside the screen. */
    @media (max-width:760px) {
      html, body { width:100%; max-width:100%; overflow-x:clip; }
      .app-shell, body[data-layout="sidebar-right"] .app-shell,
      body[data-layout="top-nav"] .app-shell {
        display:flex; flex-direction:column; width:100%; max-width:100%;
        gap:10px; padding:8px 8px 22px; margin:0;
      }
      .sidebar, body[data-layout="compact-sidebar"] .sidebar,
      body[data-layout="top-nav"] .sidebar {
        position:relative; top:auto; width:100%; max-width:none; flex:none;
        padding:10px; margin:0; border-radius:16px;
      }
      .nav-list, body[data-layout="top-nav"] .nav-list {
        display:grid; grid-template-columns:repeat(2,minmax(0,1fr));
        gap:6px; width:100%; overflow:visible; padding:0;
      }
      #devMenuBlock { display:contents; }
      .dev-section-label { grid-column:1/-1; width:auto; margin:6px 3px 2px; padding-top:7px; }
      .nav-item, body[data-layout="compact-sidebar"] .nav-item,
      body[data-layout="top-nav"] .nav-item {
        display:flex; width:100%; min-width:0; min-height:44px;
        align-items:center; justify-content:flex-start; gap:7px;
        padding:8px 9px; border-radius:11px; font-size:.76rem;
        line-height:1.2; white-space:normal; overflow-wrap:anywhere;
      }
      .nav-item:hover { transform:none; }
      .nav-ico { width:18px; min-width:18px; font-size:.95rem; }
      .role-box { margin-top:9px; padding:9px; }
      .main-area, .main-content, .content, .page-content {
        width:100%; min-width:0; max-width:100%;
      }
      .topbar { width:100%; min-width:0; padding:11px 12px; gap:8px; flex-wrap:wrap; }
      .card, .panel, .section-card { width:100%; min-width:0; max-width:100%; }
      .card-header { align-items:stretch; flex-direction:column; gap:10px; }
      .toolbar { width:100%; display:grid; grid-template-columns:minmax(0,1fr); gap:8px; }
      .toolbar .input, .toolbar .select, .toolbar .btn,
      .toolbar button { width:100%; min-width:0; max-width:100%; }
      .app-status-tabs { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); width:100%; gap:5px; }
      .app-status-tab { min-width:0; padding:9px 6px; gap:6px; font-size:.76rem; white-space:normal; }
      .table-wrap, .table-container, .table-scroll, .data-table-wrap {
        width:100%; max-width:100%; overflow:visible !important;
        max-height:none !important; border:0; border-radius:0;
      }
      .table-wrap table, .table-container table, .table-scroll table, .data-table-wrap table {
        display:block; width:100% !important; min-width:0 !important;
        max-width:100%; table-layout:fixed; border-collapse:separate; border-spacing:0;
      }
      .table-wrap thead, .table-container thead, .table-scroll thead, .data-table-wrap thead { display:none; }
      .table-wrap tbody, .table-container tbody, .table-scroll tbody, .data-table-wrap tbody {
        display:grid; grid-template-columns:minmax(0,1fr); gap:9px; width:100%;
      }
      .table-wrap tbody tr, .table-container tbody tr, .table-scroll tbody tr, .data-table-wrap tbody tr {
        display:block; width:100%; min-width:0; margin:0; padding:4px 0;
        border:1px solid var(--border); border-radius:13px;
        background:var(--panel); box-shadow:0 5px 16px rgba(0,0,0,.08);
        overflow:hidden;
      }
      .table-wrap tbody td, .table-container tbody td, .table-scroll tbody td, .data-table-wrap tbody td {
        display:grid; grid-template-columns:minmax(88px,34%) minmax(0,1fr);
        align-items:start; gap:8px; width:100%; min-width:0;
        padding:8px 10px; border:0; border-bottom:1px solid var(--border);
        white-space:normal; overflow-wrap:anywhere; word-break:break-word;
        font-size:.79rem; line-height:1.4;
      }
      .table-wrap tbody td:last-child, .table-container tbody td:last-child,
      .table-scroll tbody td:last-child, .data-table-wrap tbody td:last-child { border-bottom:0; }
      .table-wrap tbody td::before, .table-container tbody td::before,
      .table-scroll tbody td::before, .data-table-wrap tbody td::before {
        content:attr(data-label); min-width:0; color:var(--muted);
        font-size:.68rem; font-weight:800; line-height:1.35;
      }
      .table-wrap tbody td[colspan], .table-container tbody td[colspan],
      .table-scroll tbody td[colspan], .data-table-wrap tbody td[colspan] {
        display:block; padding:15px 10px; text-align:center;
      }
      .table-wrap tbody td[colspan]::before, .table-container tbody td[colspan]::before,
      .table-scroll tbody td[colspan]::before, .data-table-wrap tbody td[colspan]::before { display:none; }
      .table-wrap tbody td:has(.btn), .table-container tbody td:has(.btn),
      .table-scroll tbody td:has(.btn), .data-table-wrap tbody td:has(.btn) {
        display:block;
      }
      .table-wrap tbody td:has(.btn)::before, .table-container tbody td:has(.btn)::before,
      .table-scroll tbody td:has(.btn)::before, .data-table-wrap tbody td:has(.btn)::before {
        display:block; margin-bottom:6px;
      }
      .table-wrap .btn, .table-container .btn, .table-scroll .btn, .data-table-wrap .btn {
        max-width:100%; margin:2px 4px 2px 0; white-space:normal;
      }
      .stats-grid, .dashboard-grid { grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; }
      .stat-value { font-size:1.35rem; }
      .modal-backdrop { padding:8px; align-items:center; }
      .modal { width:100%; max-width:100%; max-height:calc(100dvh - 16px); overflow:auto; }
      .application-modal { width:100%; height:calc(100dvh - 16px); max-height:calc(100dvh - 16px); }
      .application-summary-grid, .application-answer-grid { grid-template-columns:1fr; }
      .application-modal-head, .application-modal-body { padding-left:12px; padding-right:12px; }
      .application-reject-modal { width:100%; max-width:100%; padding:18px; }
      .application-reject-actions { display:grid; grid-template-columns:1fr; }
      .application-reject-actions .btn { width:100%; }
      .toast-container { left:8px; right:8px; bottom:8px; max-width:none; }
      input, select, textarea { max-width:100%; }
    }
    @media (min-width:761px) and (max-width:900px) {
      .app-shell, body[data-layout="sidebar-right"] .app-shell,
      body[data-layout="top-nav"] .app-shell {
        display:flex; flex-direction:row; align-items:flex-start; gap:12px;
        padding:16px 12px 30px;
      }
      .sidebar, body[data-layout="compact-sidebar"] .sidebar,
      body[data-layout="top-nav"] .sidebar { width:210px; flex:0 0 210px; position:sticky; top:14px; }
      .nav-list, body[data-layout="top-nav"] .nav-list { display:flex; flex-direction:column; flex-wrap:nowrap; }
      .main-area { flex:1; min-width:0; }
      .table-wrap { max-width:100%; overflow-x:auto; }
    }

  </style>
</head>
<body data-theme="ny-gold" data-layout="sidebar-left">
{% if identity %}

  <div id="siteBootLoader" class="site-boot-loader" role="status" aria-live="polite">
    <div class="site-boot-card">
      <div class="site-boot-emblem">🎄</div>
      <h2 class="site-boot-title">Grand Mobile RP · Staff Logger</h2>
      <p class="site-boot-subtitle">Подготавливаем панель администрации и загружаем основные данные</p>
      <div class="site-boot-track"><span></span></div>
      <span class="site-boot-status" id="siteBootStatus">Подключаем рабочее пространство…</span>
    </div>
  </div>
  <div class="aurora"></div>
  <canvas id="snow-canvas"></canvas>

  <!-- Новогодняя гирлянда -->
  <div class="garland" aria-hidden="true">
    <span class="bulb"></span><span class="bulb"></span><span class="bulb"></span><span class="bulb"></span>
    <span class="bulb"></span><span class="bulb"></span><span class="bulb"></span><span class="bulb"></span>
    <span class="bulb"></span><span class="bulb"></span><span class="bulb"></span><span class="bulb"></span>
    <span class="bulb"></span><span class="bulb"></span><span class="bulb"></span><span class="bulb"></span>
  </div>

  <div class="app-shell">
    <!-- Меню навигации -->
    <aside class="sidebar">
      <nav class="nav-list" role="tablist">
        <button class="nav-item active" data-tab="overview">
          <span class="nav-ico">❄️</span><span>Главная</span>
        </button>
        <button class="nav-item" data-tab="leaves" data-permission="canReviewLeaves">
          <span class="nav-ico">🌧️</span><span>Заявки на отпуск</span>
        </button>
        <button class="nav-item" data-tab="blacklist" data-permission="canReview">
          <span class="nav-ico">⛔</span><span>Чёрный список</span>
        </button>
        <button class="nav-item" data-tab="staff" data-permission="canViewStaff">
          <span class="nav-ico">👥</span><span>Состав администрации</span>
        </button>
        <button class="nav-item" data-tab="applications" data-permission="canReviewApps">
          <span class="nav-ico">📨</span><span>Заявки на администратора</span>
        </button>
        <button class="nav-item" data-tab="promotions" data-permission="canManageStaff">
          <span class="nav-ico">✨</span><span>Назначение</span>
        </button>
        <button class="nav-item" data-tab="sheets" data-permission="canViewSheets">
          <span class="nav-ico">📊</span><span>Google Sheets</span>
        </button>
        <button class="nav-item" data-tab="settings">
          <span class="nav-ico">⚙️</span><span>Настройки</span>
        </button>

        {% if identity.is_root_tech %}<div id="devMenuBlock">
          <div class="dev-section-label">
            <span>Только техразработчик</span>
            <span>🛠️</span>
          </div>
          <button class="nav-item" data-tab="accounts">
            <span class="nav-ico">🔐</span><span>Управление аккаунтами</span>
          </button>
          <button class="nav-item" data-tab="password-requests">
            <span class="nav-ico">🔑</span><span>Заявки на смену пароля</span>
          </button>
          <button class="nav-item" data-tab="sheet-visibility">
            <span class="nav-ico">📊</span><span>Видимость таблиц</span>
          </button>
        </div>{% endif %}
      </nav>
    </aside>

    <!-- Правая рабочая область -->
    <div class="main-area">
      <header class="topbar">
        <div class="brand">
          <div class="brand-badge">
            {% if site_avatar_url %}<img class="site-avatar" src="{{ site_avatar_url }}" alt="Аватар сервера" onerror="this.remove();this.parentElement.textContent='🎄'" />{% else %}<span>🎄</span>{% endif %}
          </div>
          <div>
            <div class="brand-title">
              Grand Mobile RP · Staff Logger
              <span class="ny-pill">New Year 2027</span>
              <span class="ny-countdown" id="newYearCountdown">🎆 До Нового года: считаем…</span>
            </div>
            <div class="brand-sub">Кадровый журнал, заявки и контроль состава администрации</div>
          </div>
        </div>

        <div class="top-actions">
          <div class="user-chip">
            <img class="user-avatar" src="{{ identity.avatar_url }}" alt="Аватар Discord" onerror="this.src='https://cdn.discordapp.com/embed/avatars/0.png'" />
            <span class="status-dot"></span>
            <span class="user-chip-copy"><strong>{{ identity.display_name }}</strong><br><span id="currentRoleText">{{ identity.role_names|join(" · ") }}</span></span>
          </div>
          <button class="btn btn-gold" onclick="triggerSnowBurst()">❄️ Снегопад+</button>
          <form method="post" action="/logout" style="margin:0"><button class="btn" type="submit">Выйти</button></form>
        </div>
      </header>

      <!-- 1. Главная -->
      <section id="tab-overview" class="tab-panel active">
        <div class="stats-grid">
          <div class="stat-card">
            <div class="stat-label"><span>Активный состав</span><span>🛡️</span></div>
            <div class="stat-value" id="statStaff">0</div>
            <div class="stat-note">Контроль предупреждений и выговоров</div>
          </div>
          <div class="stat-card">
            <div class="stat-label"><span>Заявок на админку</span><span>📋</span></div>
            <div class="stat-value" id="statApps">0</div>
            <div class="stat-note">Ожидают рассмотрения</div>
          </div>
          <div class="stat-card">
            <div class="stat-label"><span>Заявок на отпуск</span><span>🌴</span></div>
            <div class="stat-value" id="statLeaves">0</div>
            <div class="stat-note">Актуальные периоды отдыха</div>
          </div>
          <div class="stat-card">
            <div class="stat-label"><span>Активных наказаний</span><span>⚖️</span></div>
            <div class="stat-value" id="statPenalties">0</div>
            <div class="stat-note">Предупреждения и выговоры</div>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <div class="card-title">🎄 Журнал кадровых событий</div>
            <div class="toolbar">
              <input id="logFilterInput" class="input" type="text" placeholder="Поиск по журналу..." oninput="renderJournal()" />
              <button class="btn btn-emerald" onclick="showToast('Синхронизация с Google Sheets выполнена!')">🔄 Синхронизировать</button>
            </div>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Дата</th>
                  <th>Сотрудник</th>
                  <th>Discord ID</th>
                  <th>Действие</th>
                  <th>Детали</th>
                  <th>Ответственный</th>
                </tr>
              </thead>
              <tbody id="journalBody"></tbody>
            </table>
          </div>
        </div>
      </section>

      <!-- 3. Заявки на отпуск -->
      <section id="tab-leaves" class="tab-panel">
        <div class="card">
          <div class="card-header">
            <div class="card-title">🌧️ Заявки на отпуск</div>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Сотрудник</th>
                  <th>Период</th>
                  <th>Причина</th>
                  <th>Статус</th>
                  <th>Действия</th>
                </tr>
              </thead>
              <tbody id="leavesBody"></tbody>
            </table>
          </div>
        </div>
      </section>

      <!-- 4. Чёрный список -->
      <section id="tab-blacklist" class="tab-panel">
        <div class="card">
          <div class="card-header">
            <div class="card-title">⛔ Внести в чёрный список</div>
          </div>
          <form class="form-grid" onsubmit="addBlacklistItem(event)">
            <div class="field">
              <label>Ник</label>
              <input id="blName" class="input" type="text" required />
            </div>
            <div class="field">
              <label>Discord ID</label>
              <input id="blId" class="input" type="text" required />
            </div>
            <div class="field">
              <label>Срок (дней, 0 = навсегда)</label>
              <input id="blDays" class="input" type="number" min="0" value="0" required />
            </div>
            <div class="field">
              <label>Причина</label>
              <input id="blReason" class="input" type="text" required />
            </div>
            <div class="field field-full">
              <button class="btn btn-ruby" type="submit">⛔ Добавить в ЧС</button>
            </div>
          </form>
        </div>

        <div class="card">
          <div class="card-header">
            <div class="card-title">Список чёрного списка</div>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Ник</th>
                  <th>Discord ID</th>
                  <th>Причина</th>
                  <th>Срок до</th>
                  <th>Статус</th>
                  <th>Действие</th>
                </tr>
              </thead>
              <tbody id="blacklistBody"></tbody>
            </table>
          </div>
        </div>
      </section>

      <!-- 4. Состав администрации: только действующие сотрудники -->
      <section id="tab-staff" class="tab-panel">
        <div class="card">
          <div class="card-header">
            <div class="card-title">👥 Состав администрации</div>
            <div class="toolbar">
              <span class="badge badge-ok" id="verifiedStaffCount">0 сотрудников</span>
              <input id="staffSearch" class="input" type="text" placeholder="Поиск по нику, роли или Discord ID..." oninput="renderStaff()" />
            </div>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Ник</th>
                  <th>Discord ID</th>
                  <th>Должность</th>
                  <th>Предупреждения</th>
                  <th>Выговоры</th>
                  <th>Действия</th>
                </tr>
              </thead>
              <tbody id="staffBody"></tbody>
            </table>
          </div>
        </div>
      </section>

      <!-- 5. Заявки на администратора: отдельный раздел -->
      <section id="tab-applications" class="tab-panel">
        <div class="card">
          <div class="card-header">
            <div>
              <div class="card-title">📨 Заявки на администратора</div>
              <div class="brand-sub">Здесь находятся только анкеты кандидатов. Действующий состав отображается отдельно.</div>
            </div>
            <div class="toolbar">
              <input id="appSearch" class="input" type="text" placeholder="Поиск по нику или Discord ID..." oninput="renderApps()" />
              <button id="refreshAppsBtn" class="btn btn-primary" type="button" onclick="refreshApps()">↻ Обновить</button>
            </div>
          </div>
          <div class="app-status-tabs" role="tablist" aria-label="Статусы заявок">
            <button type="button" class="app-status-tab active" role="tab" aria-selected="true" data-app-view="pending" onclick="switchAppsView('pending')">
              <span class="app-status-dot pending"></span>Ожидают
            </button>
            <button type="button" class="app-status-tab" role="tab" aria-selected="false" data-app-view="reviewed" onclick="switchAppsView('reviewed')">
              <span class="app-status-dot reviewed"></span>Рассмотренные
            </button>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Кандидат</th>
                  <th>Discord ID</th>
                  <th>Дата подачи</th>
                  <th>Статус</th>
                  <th>Действия</th>
                </tr>
              </thead>
              <tbody id="appsBody"></tbody>
            </table>
          </div>
        </div>
      </section>

      <!-- Назначение роли участнику сервера -->
      <section id="tab-promotions" class="tab-panel">
        <div class="card appointment-card">
          <div class="card-header">
            <div>
              <div class="card-title">✨ Назначение</div>
              <div class="brand-sub">Выбери участника сервера и роль, которую нужно ему выдать.</div>
            </div>
            <button class="btn" type="button" onclick="loadAppointmentPanel(true)">↻ Обновить список</button>
          </div>
          <div class="appointment-layout">
            <div class="appointment-column">
              <div class="appointment-section-head">
                <span class="appointment-step">01</span>
                <div><strong>Участник сервера</strong><small>Все участники Discord-сервера</small></div>
              </div>
              <input id="appointmentSearch" class="input" type="search" placeholder="Поиск по нику или Discord ID…" oninput="renderAppointmentMembers()" autocomplete="off" />
              <div id="appointmentMemberOptions" class="appointment-member-list" role="listbox" aria-label="Участники сервера">
                <div class="appointment-empty">Загружаю список участников…</div>
              </div>
              <div id="appointmentMemberSelected" class="appointment-selected-note">Участник не выбран</div>
            </div>
            <div class="appointment-column">
              <div class="appointment-section-head">
                <span class="appointment-step">02</span>
                <div><strong>Выбери роль</strong><small>Доступные роли сервера</small></div>
              </div>
              <div id="appointmentRoleOptions" class="appointment-role-grid">
                <div class="appointment-empty">Загружаю роли…</div>
              </div>
              <div class="appointment-submit-wrap">
                <button id="appointmentSubmit" class="btn btn-gold" type="button" onclick="submitAppointment()" disabled>✨ Назначить роль</button>
                <div class="brand-sub">После назначения бот опубликует новость в кадровом канале.</div>
              </div>
            </div>
          </div>
        </div>
      </section>

      <!-- 9. Google Sheets -->
      <section id="tab-sheets" class="tab-panel">
        <div class="card">
          <div class="card-header">
            <div class="card-title">📊 Интеграция с Google Sheets</div>
          </div>
          <p class="brand-sub" style="margin-bottom:14px;">
            Таблица: <strong>Grand Mobile RP · Кадровый журнал</strong> · Статус: <strong style="color:var(--ice);">Подключено</strong>
          </p>
          <div class="toolbar">
            <select id="sheetSelect" class="select" style="max-width:320px" onchange="loadSelectedSheet()"><option value="">Загружаю список листов...</option></select>
            <button class="btn btn-emerald" onclick="loadSheets()">🔄 Обновить список листов</button>
            {% if identity.is_root_tech %}<button id="exportAccountsBtn" class="btn" onclick="exportAccounts()">📤 Выгрузить аккаунты</button>{% endif %}
          </div>
          <div id="sheetNotice" class="brand-sub" style="margin-top:12px"></div>
          <div class="table-wrap" style="margin-top:14px;max-height:520px;overflow:auto">
            <table><thead id="sheetHead"></thead><tbody id="sheetRows"><tr><td>Выбери лист для просмотра.</td></tr></tbody></table>
          </div>
        </div>
      </section>

      <!-- 10. Настройки: темы, расположение и анимации -->
      <section id="tab-settings" class="tab-panel">
        <div class="card">
          <div class="card-header">
            <div class="card-title">🔐 Настройки аккаунта</div>
          </div>
          <p class="brand-sub" style="margin-bottom:14px">Здесь можно изменить пароль своего аккаунта Staff Logger.</p>
          <button class="btn btn-gold" type="button" onclick="openModal('passModal')">🔑 Сменить пароль</button>
        </div>

        <div class="card">
          <div class="card-header">
            <div class="card-title">🎨 Темы оформления</div>
          </div>
          <div class="theme-grid" id="themeGrid">
            <button class="theme-card active" data-theme="ny-gold" onclick="applyTheme('ny-gold', 'Новогоднее золото')">
              <div class="theme-swatches">
                <span class="swatch" style="background:#ffd166;"></span>
                <span class="swatch" style="background:#2ec4b6;"></span>
                <span class="swatch" style="background:#ff5964;"></span>
              </div>
              <strong>Новогоднее золото</strong>
            </button>
            <button class="theme-card" data-theme="cyber-frost" onclick="applyTheme('cyber-frost', 'Кибер-мороз')">
              <div class="theme-swatches">
                <span class="swatch" style="background:#38bdf8;"></span>
                <span class="swatch" style="background:#22d3ee;"></span>
                <span class="swatch" style="background:#818cf8;"></span>
              </div>
              <strong>Кибер-мороз</strong>
            </button>
            <button class="theme-card" data-theme="crimson-velvet" onclick="applyTheme('crimson-velvet', 'Рубиновый бархат')">
              <div class="theme-swatches">
                <span class="swatch" style="background:#fbbf24;"></span>
                <span class="swatch" style="background:#fb7185;"></span>
                <span class="swatch" style="background:#e11d48;"></span>
              </div>
              <strong>Рубиновый бархат</strong>
            </button>
            <button class="theme-card" data-theme="emerald-pine" onclick="applyTheme('emerald-pine', 'Изумрудная хвоя')">
              <div class="theme-swatches">
                <span class="swatch" style="background:#10b981;"></span>
                <span class="swatch" style="background:#fde047;"></span>
                <span class="swatch" style="background:#a7f3d0;"></span>
              </div>
              <strong>Изумрудная хвоя</strong>
            </button>
            <button class="theme-card" data-theme="royal-amethyst" onclick="applyTheme('royal-amethyst', 'Королевский аметист')">
              <div class="theme-swatches">
                <span class="swatch" style="background:#c084fc;"></span>
                <span class="swatch" style="background:#f472b6;"></span>
                <span class="swatch" style="background:#818cf8;"></span>
              </div>
              <strong>Королевский аметист</strong>
            </button>
            <button class="theme-card" data-theme="arctic-light" onclick="applyTheme('arctic-light', 'Арктический свет')">
              <div class="theme-swatches">
                <span class="swatch" style="background:#eef6ff;"></span>
                <span class="swatch" style="background:#0284c7;"></span>
                <span class="swatch" style="background:#d97706;"></span>
              </div>
              <strong>Арктический свет</strong>
            </button>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <div class="card-title">📐 Расположение меню и дизайн</div>
          </div>
          <div class="layout-btns" id="layoutBtns">
            <button class="btn layout-btn active" data-layout="sidebar-left" onclick="applyLayout('sidebar-left', 'Меню слева')">⬅️ Меню слева</button>
            <button class="btn layout-btn" data-layout="sidebar-right" onclick="applyLayout('sidebar-right', 'Меню справа')">➡️ Меню справа</button>
            <button class="btn layout-btn" data-layout="top-nav" onclick="applyLayout('top-nav', 'Верхняя панель')">⬆️ Верхняя панель</button>
            <button class="btn layout-btn" data-layout="compact-sidebar" onclick="applyLayout('compact-sidebar', 'Компактный сайдбар')">🗜️ Компактный</button>
          </div>

          <div class="settings-stack">
            <label class="toggle-row">
              <span>✨ Праздничная гирлянда сверху</span>
              <input type="checkbox" checked onchange="toggleGarland(this.checked)" />
            </label>
            <label class="toggle-row">
              <span>❄️ Анимация снегопада и северного сияния</span>
              <input type="checkbox" checked onchange="toggleFx(this.checked)" />
            </label>
            <label class="toggle-row">
              <span>⚡ Динамичная скорость анимаций (x1.5)</span>
              <input type="checkbox" onchange="toggleFastAnim(this.checked)" />
            </label>
          </div>
        </div>
      </section>

      <!-- 11. Управление аккаунтами (только техразработчик) -->
      <section id="tab-accounts" class="tab-panel">
        <div class="card">
          <div class="card-header">
            <div class="card-title">🔐 Создать аккаунт доступа</div>
          </div>
          <form class="form-grid" onsubmit="addAccountItem(event)">
            <div class="field">
              <label>Логин</label>
              <input id="accLogin" class="input" type="text" required />
            </div>
            <div class="field">
              <label>Discord ID</label>
              <input id="accDiscord" class="input" type="text" required />
            </div>
            <div class="field">
              <label>Роль сотрудника в Discord</label>
              <input id="accRole" type="hidden" value="" />
              <div id="accRolePickerHost"></div>
              <small class="brand-sub">Выбери реальную роль сервера — она будет назначена аккаунту в Discord.</small>
            </div>
            <div class="field">
              <label>Временный пароль</label>
              <input id="accPass" class="input" type="text" value="Создаётся автоматически" readonly />
            </div>
            <div class="field field-full">
              <button class="btn btn-gold" type="submit">➕ Создать аккаунт</button>
            </div>
          </form>
        </div>

        <div class="card">
          <div class="card-header">
            <div class="card-title">Аккаунты сотрудников</div>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Логин</th>
                  <th>Discord ID</th>
                  <th>Роль</th>
                  <th>Статус</th>
                  <th>Действие</th>
                </tr>
              </thead>
              <tbody id="accountsBody"></tbody>
            </table>
          </div>
        </div>
        <div id="accountResult" class="card" style="display:none;margin-top:16px;white-space:pre-wrap"></div>
      </section>

      {% if identity.is_root_tech %}
      <!-- 12. Управление видимостью Google Sheets (только техразработчик) -->
      <section id="tab-sheet-visibility" class="tab-panel">
        <div class="card">
          <div class="card-header">
            <div>
              <div class="card-title">👁️ Видимость таблиц Google Sheets</div>
              <p class="brand-sub" style="margin-top:5px">Выбирай, какие листы будут доступны сотрудникам в разделе Google Sheets. Техразработчик продолжит видеть все листы.</p>
            </div>
            <button class="btn btn-emerald" type="button" onclick="loadSheetVisibility()">🔄 Обновить список</button>
          </div>
          <div class="sheet-visibility-intro">
            <div class="sheet-visibility-summary" id="sheetVisibilitySummary">
              <span class="sheet-summary-chip">Загружаю список листов…</span>
            </div>
            <span class="brand-sub">Изменения сохраняются в листе «Настройки сайта».</span>
          </div>
          <div id="sheetVisibilityList" class="sheet-visibility-grid">
            <div class="sheet-visibility-card"><div class="sheet-card-name">Загружаю листы Google Sheets…</div></div>
          </div>
          <div id="sheetVisibilityNotice" class="brand-sub" style="margin-top:14px"></div>
        </div>
      </section>
      {% endif %}

      <!-- 13. Заявки на смену пароля (только техразработчик) -->
      <section id="tab-password-requests" class="tab-panel">
        <div class="card">
          <div class="card-header">
            <div class="card-title">🔑 Заявки на смену пароля</div>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Логин</th>
                  <th>Discord ID</th>
                  <th>Дата</th>
                  <th>Статус</th>
                  <th>Действия</th>
                </tr>
              </thead>
              <tbody id="passwordRequestsBody"></tbody>
            </table>
          </div>
        </div>
      </section>
    </div>
  </div>

  <!-- Универсальное тематическое окно кадрового действия -->
  <div id="staffActionModal" class="modal-backdrop" onclick="if(event.target===this)closeModal('staffActionModal')">
    <div class="modal modal-wide">
      <div class="modal-head">
        <h3 id="staffActionTitle">Действие с сотрудником</h3>
        <button class="btn" type="button" onclick="closeModal('staffActionModal')">✕</button>
      </div>
      <p class="action-hint" id="staffActionHint"></p>
      <form id="staffActionForm" onsubmit="submitStaffAction(event)">
        <div id="staffActionContent"></div>
        <div class="modal-actions">
          <button class="btn" type="button" onclick="closeModal('staffActionModal')">Отмена</button>
          <button class="btn btn-gold" type="submit" id="staffActionSubmit">Подтвердить</button>
        </div>
      </form>
    </div>
  </div>

  <!-- Красивое окно просмотра заявки: фиксированная шапка, прокручиваемое содержимое, нижние действия -->
  <div id="applicationModal" class="modal-backdrop" onclick="if(event.target===this)closeModal('applicationModal')">
    <section class="modal application-modal" role="dialog" aria-modal="true" aria-labelledby="applicationTitle">
      <header class="application-modal-head">
        <div class="application-modal-heading">
          <div class="application-modal-icon">📨</div>
          <div>
            <h3 id="applicationTitle">Заявка на администратора</h3>
            <div id="applicationSubtitle" class="brand-sub">Загрузка анкеты…</div>
          </div>
        </div>
        <button class="btn application-close" type="button" aria-label="Закрыть" onclick="closeModal('applicationModal')">✕</button>
      </header>
      <div id="applicationContent" class="application-modal-body">
        <div class="application-loading"><span class="application-loading-spinner"></span>Загружаю анкету…</div>
      </div>
      <footer class="application-modal-footer">
        <div id="applicationActions" class="application-actions"></div>
        <button class="btn" type="button" onclick="closeModal('applicationModal')">Закрыть</button>
      </footer>
    </section>
  </div>

  <!-- Красивое окно указания причины отказа по заявке -->
  <div id="applicationRejectModal" class="modal-backdrop" onclick="if(event.target===this)closeModal('applicationRejectModal')">
    <section class="modal application-reject-modal" role="dialog" aria-modal="true" aria-labelledby="applicationRejectTitle">
      <div class="application-reject-icon">✕</div>
      <div class="application-reject-eyebrow">РАССМОТРЕНИЕ ЗАЯВКИ</div>
      <h3 id="applicationRejectTitle">Отклонить заявку?</h3>
      <p class="application-reject-description">Укажи причину отказа. Она сохранится в истории заявки и будет отправлена кандидату.</p>
      <div class="application-reject-target" id="applicationRejectTarget">Заявка</div>
      <label class="application-reject-label" for="applicationRejectReason">Причина отказа</label>
      <textarea id="applicationRejectReason" class="application-reject-textarea" maxlength="1000" rows="4" placeholder="Например: не заполнены обязательные пункты анкеты…"></textarea>
      <div class="application-reject-hint">Причина обязательна · до 1000 символов</div>
      <div class="application-reject-actions">
        <button class="btn" type="button" onclick="closeModal('applicationRejectModal')">Вернуться</button>
        <button class="btn btn-ruby" type="button" id="confirmApplicationReject" onclick="confirmApplicationRejection()">Подтвердить отказ</button>
      </div>
    </section>
  </div>

  <!-- Подтверждение снятия за 3/3 выговоров -->
  <div id="thirdReprimandModal" class="modal-backdrop" onclick="if(event.target===this)settleThirdReprimand(false)">
    <section class="modal application-reject-modal" role="dialog" aria-modal="true" aria-labelledby="thirdReprimandTitle">
      <div class="application-reject-icon">⚠️</div>
      <div class="application-reject-eyebrow">КРИТИЧЕСКОЕ КАДРОВОЕ ДЕЙСТВИЕ</div>
      <h3 id="thirdReprimandTitle">Выдать третий выговор?</h3>
      <p class="application-reject-description" id="thirdReprimandDescription">Третий выговор приведёт к снятию сотрудника с поста администратора.</p>
      <div class="application-reject-target">После подтверждения Staff Logger снимет административные роли и опубликует новость о снятии за 3/3.</div>
      <div class="application-reject-actions">
        <button class="btn" type="button" onclick="settleThirdReprimand(false)">Отмена</button>
        <button class="btn btn-ruby" type="button" onclick="settleThirdReprimand(true)">Да, уверен</button>
      </div>
    </section>
  </div>

  <!-- Модалка смены пароля -->
  <div id="passModal" class="modal-backdrop" onclick="if(event.target===this)closeModal('passModal')">
    <div class="modal">
      <div class="modal-head">
        <h3>🔑 Смена пароля аккаунта</h3>
        <button class="btn" onclick="closeModal('passModal')">✕</button>
      </div>
      <form method="post" action="/account/change-password">
        <input type="hidden" name="csrf_token" value="{{ csrf }}" />
        <div class="field" style="margin-bottom:12px;">
          <label>Текущий пароль</label>
          <input class="input" name="current_password" type="password" required autocomplete="current-password" placeholder="••••••••" />
        </div>
        <div class="field">
          <label>Новый пароль</label>
          <input class="input" name="new_password" type="password" required minlength="12" autocomplete="new-password" placeholder="Минимум 12 символов" />
        </div>
        <div class="modal-actions">
          <button type="button" class="btn" onclick="closeModal('passModal')">Отмена</button>
          <button type="submit" class="btn btn-gold">Сохранить</button>
        </div>
      </form>
    </div>
  </div>

  <!-- Тосты -->
  <div id="toastContainer" class="toast-container"></div>

  <script>
const CSRF = {{ csrf|tojson }};
const USER = {
  id: {{ identity.id|tojson }},
  name: {{ identity.display_name|tojson }},
  role: {{ identity.role_names|join(' · ')|tojson }},
  mustChangePassword: {{ identity.must_change_password|tojson }}
};
const CAN = {
  canReviewApps: {{ identity.can_review_applications|tojson }},
  canReviewLeaves: {{ identity.can_review_leaves|tojson }},
  canReview: {{ identity.can_review|tojson }},
  canViewStaff: {{ identity.can_view_staff|tojson }},
  canManageStaff: {{ identity.can_manage_staff|tojson }},
  canPunish: {{ identity.can_punish|tojson }},
  canViewSheets: {{ (not identity.is_mod)|tojson }},
  isRootTech: {{ identity.is_root_tech|tojson }}
};

const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const asArray = (value) => Array.isArray(value) ? value : [];
let staffData = [], appsData = [], leavesData = [], blacklistData = [], penaltiesData = [], accountsData = [], passwordRequestsData = [], journalData = [], assignableRoles = [], sheetsList = [], guildMembers = [];
let selectedAppointmentMemberId = '', selectedAppointmentRoleId = '';
let appsView = 'pending';
let currentApplicationRowNumber = 0;
let fxEnabled = true;

async function api(url, method='GET', payload=null) {
  const options = {method, credentials:'same-origin', headers:{'Accept':'application/json'}};
  if (payload !== null) {
    options.headers['Content-Type'] = 'application/json';
    options.headers['X-CSRFToken'] = CSRF;
    options.body = JSON.stringify(payload);
  }
  const response = await fetch(url, options);
  const text = await response.text();
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch (_) { data = {error:text || 'Сервер вернул некорректный ответ.'}; }
  if (!response.ok) {
    const error = new Error(data.error || `Ошибка ${response.status}`);
    error.status = response.status; error.data = data; throw error;
  }
  return data;
}

let thirdReprimandResolver = null;
function settleThirdReprimand(confirmed) {
  closeModal('thirdReprimandModal');
  if (thirdReprimandResolver) { const resolve = thirdReprimandResolver; thirdReprimandResolver = null; resolve(Boolean(confirmed)); }
}
function askThirdReprimandConfirmation(data={}) {
  const description = $('thirdReprimandDescription');
  if (description) description.textContent = data.error || 'Это действие приведёт сотрудника к 3/3 действующих выговоров и автоматическому снятию с поста администратора.';
  openModal('thirdReprimandModal');
  return new Promise(resolve => { thirdReprimandResolver = resolve; });
}
async function apiPunishWithConfirmation(payload) {
  try { return await api('/api/punish', 'POST', payload); }
  catch (error) {
    if (error.status !== 409 || !error.data?.confirm_required) throw error;
    const confirmed = await askThirdReprimandConfirmation(error.data);
    if (!confirmed) return null;
    return await api('/api/punish', 'POST', {...payload, confirm_third:true});
  }
}
function hideSiteBootLoader() {
  const loader = $('siteBootLoader'); if (!loader) return;
  loader.classList.add('is-hidden');
  window.setTimeout(() => loader.remove(), 420);
}

function updateNewYearCountdown() {
  const node = $('newYearCountdown');
  if (!node) return;
  const target = new Date(2027, 0, 1, 0, 0, 0, 0);
  const remaining = target.getTime() - Date.now();
  if (remaining <= 0) {
    node.textContent = '🎉 С Новым 2027 годом!';
    return;
  }
  const days = Math.ceil(remaining / 86400000);
  const hours = Math.floor((remaining % 86400000) / 3600000);
  node.textContent = `🎆 До Нового года: ${days} дн. ${hours} ч.`;
}

function showToast(message) {
  const container = $('toastContainer');
  if (!container) return;
  const toast = document.createElement('div');
  toast.className = 'toast';
  const icon = document.createElement('span'); icon.textContent = '🎄';
  const text = document.createElement('span'); text.textContent = String(message ?? '');
  toast.append(icon, text); container.appendChild(toast);
  setTimeout(() => { toast.style.opacity='0'; toast.style.transform='translateX(20px)'; toast.style.transition='all .25s ease'; setTimeout(()=>toast.remove(),260); }, 3200);
}
function openModal(id) {
  const modal = $(id);
  if (!modal) return;
  modal.classList.add('open');
  document.body.classList.add('modal-open');
}
function closeModal(id) {
  $(id)?.classList.remove('open');
  if (!document.querySelector('.modal-backdrop.open')) document.body.classList.remove('modal-open');
}
function statusText(status) {
  const s = String(status || '—').toLowerCase();
  if (s.includes('ожида')) return 'Ожидает';
  if (s.includes('одобр')) return 'Одобрено';
  if (s.includes('отклон')) return 'Отклонено';
  if (s.includes('актив')) return 'Активен';
  if (s.includes('амнист')) return 'Амнистирован';
  if (s.includes('ист')) return 'Истёк';
  return String(status || '—');
}
function badgeForStatus(status) {
  const s = statusText(status);
  const cls = ['Одобрено','Активен','Амнистирован'].includes(s) ? 'badge-ok' : (['Отклонено','Отключён','Истёк'].includes(s) ? 'badge-no' : 'badge-wait');
  return `<span class="badge ${cls}">${esc(s)}</span>`;
}
function showTableMessage(id, message, colspan=6) {
  const root = $(id); if (root) root.innerHTML = `<tr><td colspan="${colspan}" style="text-align:center;color:var(--muted)">${esc(message)}</td></tr>`;
}

function applyResponsiveTableLabels() {
  if (window.innerWidth > 760) return;
  document.querySelectorAll('.table-wrap table, .table-container table, .table-scroll table, .data-table-wrap table').forEach(table => {
    const headers = Array.from(table.querySelectorAll('thead th')).map(cell => (cell.textContent || '').trim());
    if (!headers.length) return;
    table.querySelectorAll('tbody tr').forEach(row => {
      Array.from(row.children).forEach((cell, index) => {
        if (cell.tagName !== 'TD' || cell.hasAttribute('colspan')) return;
        if (!cell.dataset.label) cell.dataset.label = headers[index] || `Поле ${index + 1}`;
      });
    });
  });
}
let responsiveLabelsObserver = null;
function initResponsiveTables() {
  applyResponsiveTableLabels();
  if (responsiveLabelsObserver || !document.body || !('MutationObserver' in window)) return;
  responsiveLabelsObserver = new MutationObserver(() => applyResponsiveTableLabels());
  responsiveLabelsObserver.observe(document.body, {subtree:true, childList:true});
  window.addEventListener('resize', applyResponsiveTableLabels, {passive:true});
}

function removeUnauthorizedTabs() {
  document.querySelectorAll('.nav-item[data-permission]').forEach(button => {
    const permission = button.dataset.permission;
    if (!CAN[permission]) {
      const tab = button.dataset.tab;
      button.remove();
      $(`tab-${tab}`)?.remove();
    }
  });
  if (!CAN.isRootTech) { $('devMenuBlock')?.remove(); $('exportAccountsBtn')?.remove(); }
}
function initNavigation() {
  document.addEventListener('click', closeRolePickersOutside);
  document.querySelectorAll('.nav-item').forEach(button => {
    button.addEventListener('click', () => {
      document.querySelectorAll('.nav-item').forEach(item => item.classList.remove('active'));
      document.querySelectorAll('.tab-panel').forEach(panel => panel.classList.remove('active'));
      button.classList.add('active');
      const panel = $(`tab-${button.dataset.tab}`);
      panel?.classList.add('active');
      loadTab(button.dataset.tab);
    });
  });
}
function loadTab(tab) {
  const loaders = {
    overview: refreshOverview, leaves: loadLeaves,
    blacklist: loadBlacklist, staff: loadStaff, applications: loadApps,
    promotions: loadAppointmentPanel,
    sheets: loadSheets, accounts: loadAccounts, 'password-requests': loadPasswordRequests,
    'sheet-visibility': loadSheetVisibility
  };
  loaders[tab]?.();
}

async function refreshOverview() {
  const dashboardTask = (async () => {
    try {
      const data = await api('/api/dashboard');
      $('statStaff').textContent = data.staff ?? '—';
      $('statApps').textContent = data.pending_applications ?? '—';
      $('statLeaves').textContent = data.pending_leaves ?? '—';
      $('statPenalties').textContent = data.active_penalties ?? '—';
    } catch (error) { showToast(error.message); }
  })();
  await Promise.allSettled([dashboardTask, loadJournal()]);
}

async function loadJournal() {
  const root = $('journalBody');
  if (!root) return;
  try {
    const data = await api('/api/sheets/' + encodeURIComponent('Журнал'));
    const headers = data.headers || [];
    journalData = asArray(data.rows).map(row => ({
      date: row[headers.indexOf('Дата')] ?? '',
      time: row[headers.indexOf('Время')] ?? '',
      name: row[headers.indexOf('Ник')] ?? '',
      id: row[headers.indexOf('Discord ID')] ?? '',
      action: row[headers.indexOf('Действие')] ?? '',
      details: row[headers.indexOf('Причина / детали')] ?? '',
      actor: row[headers.indexOf('Выдал')] ?? ''
    })).reverse();
    renderJournal();
  } catch (error) {
    root.innerHTML = `<tr><td colspan="6" style="text-align:center;color:var(--muted)">${esc(error.message)}</td></tr>`;
  }
}
function renderJournal() {
  const root = $('journalBody'); if (!root) return;
  const query = ($('logFilterInput')?.value || '').trim().toLowerCase();
  const rows = journalData.filter(item => !query || [item.date,item.name,item.id,item.action,item.details,item.actor].join(' ').toLowerCase().includes(query));
  root.innerHTML = rows.map(item => `<tr><td>${esc(item.date)}<br><span class="brand-sub">${esc(item.time)}</span></td><td><strong>${esc(item.name)}</strong></td><td><code>${esc(item.id)}</code></td><td>${esc(item.action)}</td><td>${esc(item.details)}</td><td>${esc(item.actor)}</td></tr>`).join('') || '<tr><td colspan="6" style="text-align:center;color:var(--muted)">Записей пока нет.</td></tr>';
}
async function syncAll() {
  await refreshOverview();
  if (CAN.canReviewApps) await loadApps();
  if (CAN.canReviewLeaves) await loadLeaves();
  if (CAN.canReview) await loadBlacklist();
  if (CAN.canViewStaff) await loadStaff(true);
  if (CAN.canViewSheets) await loadSheets();
  showToast('Данные Staff Logger обновлены.');
}

const appsCacheKey = `staff-logger-applications-v2:${USER.id}`;
let appsLoadedFromServer = false;
let appsRequestInProgress = false;
let appsPollTimer = null;
let appsSyncRunning = false;
function startAppsPolling() {
  if (appsPollTimer) return;
  appsPollTimer = setInterval(async () => {
    if (!$('tab-applications')?.classList.contains('active')) return;
    try {
      const data = await api('/api/applications');
      const incoming = asArray(data.items);
      if (data.loaded && (!appsLoadedFromServer || Number(data.updated_at || 0) > Number(window._appsServerUpdatedAt || 0))) {
        appsData = incoming;
        appsLoadedFromServer = true;
        window._appsServerUpdatedAt = Number(data.updated_at || 0);
        saveAppsCache();
        renderApps();
      }
      appsSyncRunning = !!data.sync_running;
      const button = $('refreshAppsBtn');
      if (button && !appsSyncRunning && button.dataset.busy === '1') {
        button.dataset.busy = '0';
        button.disabled = false;
        button.textContent = '↻ Обновить';
      }
    } catch (error) { console.warn('Фоновое обновление заявок недоступно:', error); }
  }, 5000);
}
function saveAppsCache() {
  try { localStorage.setItem(appsCacheKey, JSON.stringify({savedAt:Date.now(), items:appsData})); } catch (_) {}
}
function readAppsCache() {
  try {
    const cached = JSON.parse(localStorage.getItem(appsCacheKey) || 'null');
    if (cached && Array.isArray(cached.items)) return cached.items;
  } catch (_) {}
  return null;
}
async function loadApps(forceFetch=false) {
  const root = $('appsBody'); if (!root || appsRequestInProgress) return;
  startAppsPolling();
  if (!forceFetch && !appsLoadedFromServer) {
    const cached = readAppsCache();
    if (cached) {
      appsData = cached;
      renderApps();
      // Older localStorage versions did not contain Sheets row numbers. Hydrate
      // them in the background so the next decision can update one verified row
      // instead of waiting for a full worksheet scan. Server status also repairs
      // any stale cached badge after a previous review.
      if (cached.some(item => !Number(item.row_number || 0))) {
        api('/api/applications').then(data => {
          if (!data.loaded) return;
          appsData = asArray(data.items);
          appsLoadedFromServer = true;
          window._appsServerUpdatedAt = Number(data.updated_at || 0);
          saveAppsCache();
          renderApps();
        }).catch(error => console.warn('Не удалось обновить кеш заявок:', error));
      }
      return;
    }
  }
  if (!forceFetch && appsLoadedFromServer) { renderApps(); return; }
  appsRequestInProgress = true;
  if (!appsData.length) root.innerHTML = '<tr><td colspan="5">Загружаю сохранённые заявки…</td></tr>';
  try {
    const data = await api('/api/applications');
    if (data.loaded) {
      appsData = asArray(data.items);
      appsLoadedFromServer = true;
      window._appsServerUpdatedAt = Number(data.updated_at || 0);
      saveAppsCache();
      renderApps();
    } else if (!appsData.length) {
      showTableMessage('appsBody', 'Подготавливаем кеш заявок. Синхронизация выполняется в фоне…', 5);
    }
    appsSyncRunning = !!data.sync_running;
  } catch (error) {
    if (!appsData.length) showTableMessage('appsBody', error.message, 5);
    else showToast('Не удалось обновить заявки: ' + error.message);
  } finally { appsRequestInProgress = false; }
}
async function refreshApps() {
  const button = $('refreshAppsBtn');
  if (button) { button.disabled = true; button.dataset.busy = '1'; button.textContent = '⟳ Запущено в фоне…'; }
  try {
    const data = await api('/api/applications?refresh=1');
    if (data.loaded) {
      appsData = asArray(data.items);
      appsLoadedFromServer = true;
      window._appsServerUpdatedAt = Number(data.updated_at || 0);
      saveAppsCache();
      renderApps();
    }
    appsSyncRunning = !!data.sync_running;
    showToast('Синхронизация запущена в фоне. Список обновится автоматически.');
    startAppsPolling();
    if (button) {
      // Do not keep the control locked while Discord/Sheets are being processed.
      button.disabled = false;
      button.dataset.busy = '0';
      button.textContent = '↻ Обновить';
    }
  } catch (error) {
    showToast('Не удалось запустить синхронизацию: ' + error.message);
    if (button) { button.disabled = false; button.dataset.busy = '0'; button.textContent = '↻ Обновить'; }
  }
}
function switchAppsView(view) {
  appsView = view === 'reviewed' ? 'reviewed' : 'pending';
  document.querySelectorAll('.app-status-tab').forEach(button => {
    button.classList.toggle('active', button.dataset.appView === appsView);
    button.setAttribute('aria-selected', button.dataset.appView === appsView ? 'true' : 'false');
  });
  renderApps();
}
function renderApps() {
  const root = $('appsBody'); if (!root) return;
  const query = ($('appSearch')?.value || '').toLowerCase().trim();
  const rows = appsData.filter(item => {
    const pending = statusText(item.status) === 'Ожидает';
    const belongsToView = appsView === 'pending' ? pending : !pending;
    return belongsToView && (!query || `${item.discord || ''} ${item.user_id || ''}`.toLowerCase().includes(query));
  });
  root.innerHTML = rows.map(item => {
    const pending = statusText(item.status) === 'Ожидает';
    const reviewMeta = !pending ? `<div class="application-review-meta">${item.reviewed_by ? `Рассмотрел: ${esc(item.reviewed_by)}` : ''}${item.decision_date ? `<br>${esc(item.decision_date)}` : ''}${item.reason ? `<br>Причина: ${esc(item.reason)}` : ''}</div>` : '';
    const actions = `<button class="btn btn-mini" onclick="openApplication('${esc(item.id)}')">Открыть заявку</button>` + (CAN.canReviewApps && pending ? ` <button class="btn btn-emerald btn-mini" onclick="setAppStatus('${esc(item.id)}','approve')">✓ Одобрить</button> <button class="btn btn-ruby btn-mini" onclick="setAppStatus('${esc(item.id)}','reject')">✕ Отклонить</button>` : '');
    return `<tr><td><strong>${esc(item.discord || 'Без имени')}</strong></td><td><code>${esc(item.user_id)}</code></td><td>${esc(item.date)}</td><td>${badgeForStatus(item.status)}${reviewMeta}</td><td>${actions}</td></tr>`;
  }).join('') || `<tr><td colspan="5" style="text-align:center;color:var(--muted)">${appsView === 'pending' ? 'Нет заявок, ожидающих рассмотрения.' : 'Рассмотренных заявок пока нет.'}</td></tr>`;
}
function buildApplicationRequirements(requirements) {
  const required = [
    'Никнейм', 'Были ли наказания на нашем сервере',
    'Не иметь активных наказаний на проекте', 'Ваше имя',
    'Страна и часовой пояс', 'Ваш возраст',
    'Чем увлекаетесь? (хобби)', 'Почему хотите встать на пост администрации?'
  ];
  const present = asArray(requirements?.present);
  const missing = asArray(requirements?.missing);
  return `<div class="application-requirements">${required.map(title => {
    const ok = present.includes(title) || !missing.includes(title) && Boolean(requirements?.complete);
    return `<div class="application-requirement ${ok ? 'ok' : ''}"><span class="application-requirement-mark">${ok ? '✓' : '○'}</span><span>${esc(title)}</span></div>`;
  }).join('')}</div>`;
}
function applicationLogSection(title, rows, formatter, emptyText) {
  const content = asArray(rows).map(formatter).filter(Boolean);
  return `<section class="application-detail-card"><h4>${title}</h4>${content.length ? `<ul class="application-log-list">${content.map(item => `<li>${item}</li>`).join('')}</ul>` : `<div class="application-empty-note">${emptyText}</div>`}</section>`;
}
function formatApplicationAnswers(rawText) {
  const source = String(rawText || '').replace(/\r/g, '').trim();
  if (!source || /^\[Заявка без текста\]$/i.test(source)) {
    return '<p class="application-raw-note">Текст анкеты не был сохранён. Открой исходное сообщение в Discord — возможно, ответы находятся во вложении или в форме.</p>';
  }
  const lines = source.split('\n');
  const answers = [];
  let current = null;
  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) continue;
    const cleaned = line.replace(/^(?:[>*•\-]+\s*|\d+[.)]\s*)/, '').replace(/^\*\*(.*?)\*\*$/, '$1').trim();
    const separator = cleaned.search(/[:：]/);
    if (separator > 0) {
      const question = cleaned.slice(0, separator).replace(/[*_`]/g, '').trim();
      const answer = cleaned.slice(separator + 1).replace(/^\s+/, '').replace(/\*\*/g, '').trim();
      if (question && answer) {
        current = {question, answer};
        answers.push(current);
        continue;
      }
    }
    if (current && !/^(?:вложения|attachments?)\s*:/i.test(cleaned)) current.answer += '\n' + cleaned;
    else if (!current) current = {question:'Дополнительная информация', answer:cleaned}, answers.push(current);
    else { current = {question:'Дополнительная информация', answer:cleaned}; answers.push(current); }
  }
  if (!answers.length) return `<pre class="application-pre">${esc(source)}</pre>`;
  return `<div class="application-answer-grid">${answers.map(item => `<div class="application-answer-card"><span class="application-answer-question">${esc(item.question)}</span><span class="application-answer-value">${esc(item.answer)}</span></div>`).join('')}</div>`;
}
async function openApplication(id) {
  currentApplicationRowNumber = 0;
  $('applicationTitle').textContent = 'Заявка на администратора';
  $('applicationSubtitle').textContent = `ID сообщения: ${id}`;
  $('applicationContent').innerHTML = '<div class="application-loading"><span class="application-loading-spinner"></span>Загружаю анкету…</div>';
  $('applicationActions').innerHTML = '';
  openModal('applicationModal');
  try {
    const data = await api('/api/applications/' + encodeURIComponent(id));
    const a = data.application || {}, logs = data.logs || {};
    if (!a.id) throw new Error('Сервер не вернул данные заявки. Обнови список заявок.');
    currentApplicationRowNumber = Number(a.row_number || 0);
    const cachedApplication = appsData.find(item => String(item.id) === String(id));
    if (cachedApplication && currentApplicationRowNumber) { cachedApplication.row_number = currentApplicationRowNumber; saveAppsCache(); }
    const name = a.discord || a.user_id || id;
    const rawText = String(a.text || '').trim();
    const status = a.status || 'Ожидает рассмотрения';
    $('applicationTitle').textContent = `Анкета · ${name}`;
    $('applicationSubtitle').textContent = `Заявка #${id} · ${a.date || 'Дата не указана'}`;
    const historyHtml = applicationLogSection('📚 История кандидата', logs.history,
      x => `${esc(x.created_at || '')} · ${esc(x.entry || '')}`, 'История действий не найдена.');
    const penaltiesHtml = applicationLogSection('⚖️ Наказания', logs.penalties,
      x => `№${esc(x.id || '')} · ${esc(x.kind || '')} · ${esc(x.reason || '')} · ${x.active ? 'Активно' : 'Закрыто'}`,
      'Записей о наказаниях нет.');
    const actions = [];
    if (CAN.canReviewApps && statusText(status) === 'Ожидает') {
      actions.push(`<button class="btn btn-emerald" type="button" onclick="setAppStatus('${esc(id)}','approve')">✓ Одобрить заявку</button>`);
      actions.push(`<button class="btn btn-ruby" type="button" onclick="setAppStatus('${esc(id)}','reject')">✕ Отклонить заявку</button>`);
    }
    $('applicationActions').innerHTML = actions.join('');
    $('applicationContent').innerHTML = `
      <div class="application-summary-grid">
        <div class="application-summary-card"><span class="application-summary-label">Кандидат</span><span class="application-summary-value">${esc(name)}</span></div>
        <div class="application-summary-card"><span class="application-summary-label">Discord ID</span><span class="application-summary-value">${esc(a.user_id || '—')}</span></div>
        <div class="application-summary-card"><span class="application-summary-label">Статус</span><span class="application-summary-value">${badgeForStatus(status)}</span></div>
      </div>
      <section class="application-detail-card">
        <h4>📝 Ответы кандидата</h4>
        ${formatApplicationAnswers(rawText)}
        ${a.url ? `<a class="application-link" href="${esc(a.url)}" target="_blank" rel="noopener">Открыть исходное сообщение в Discord ↗</a>` : ''}
      </section>
      <section class="application-detail-card">
        <h4>📋 Проверка обязательных пунктов</h4>
        ${buildApplicationRequirements(a.requirements || {})}
        ${a.requirements?.complete ? '<p class="application-empty-note" style="margin:10px 0 0">Все обязательные пункты заполнены.</p>' : `<p class="application-empty-note" style="margin:10px 0 0">Не найдены ответы: ${esc(asArray(a.requirements?.missing).join(', ') || 'проверь текст анкеты вручную')}.</p>`}
      </section>
      ${historyHtml}
      ${penaltiesHtml}
    `;
  } catch (error) {
    $('applicationContent').innerHTML = `<section class="application-detail-card"><h4>Не удалось открыть заявку</h4><p class="application-empty-note">${esc(error.message)}</p></section>`;
    showToast(error.message);
  }
}
let pendingApplicationRejectionId = null;
function setAppStatus(id, decision) {
  if (decision === 'reject') {
    pendingApplicationRejectionId = String(id);
    const field = $('applicationRejectReason');
    if (field) field.value = '';
    $('applicationRejectTarget').textContent = `Заявка #${id}`;
    openModal('applicationRejectModal');
    setTimeout(() => field?.focus(), 80);
    return;
  }
  return submitApplicationDecision(String(id), decision, '');
}
async function confirmApplicationRejection() {
  const reason = ($('applicationRejectReason')?.value || '').trim();
  if (!reason) { showToast('Укажи причину отказа.'); $('applicationRejectReason')?.focus(); return; }
  if (reason.length > 1000) { showToast('Причина слишком длинная. Максимум 1000 символов.'); return; }
  if (!pendingApplicationRejectionId) return;
  const id = pendingApplicationRejectionId;
  const button = $('confirmApplicationReject');
  if (button) { button.disabled = true; button.textContent = 'Сохраняю…'; }
  try {
    await submitApplicationDecision(id, 'reject', reason);
    closeModal('applicationRejectModal');
    pendingApplicationRejectionId = null;
  } catch (error) { /* Ошибка уже показана через уведомление. */ } finally {
    if (button) { button.disabled = false; button.textContent = 'Подтвердить отказ'; }
  }
}
async function submitApplicationDecision(id, decision, reason) {
  try {
    const cachedBeforeDecision = appsData.find(item => String(item.id) === String(id));
    const rowNumber = Number(cachedBeforeDecision?.row_number || currentApplicationRowNumber || 0);
    const result = await api('/api/applications/' + encodeURIComponent(id) + '/decision', 'POST', {decision, reason, row_number: rowNumber});
    const decisionStatus = result.status || (decision === 'reject' ? 'Отклонена' : 'Одобрена');
    let reviewedItem = appsData.find(item => String(item.id) === String(id));
    if (!reviewedItem) {
      reviewedItem = {id: String(id), discord: 'Заявка', user_id: '', date: '', row_number: rowNumber};
      appsData.unshift(reviewedItem);
    }
    reviewedItem.row_number = reviewedItem.row_number || rowNumber;
    reviewedItem.status = decisionStatus;
    reviewedItem.reviewed_by = result.reviewed_by || USER.name || 'Администратор';
    reviewedItem.decision_date = result.decision_date || new Date().toLocaleString('ru-RU');
    reviewedItem.reason = result.reason || reason || '';
    appsLoadedFromServer = true;
    saveAppsCache();
    // Show the saved result straight away instead of leaving the user on the
    // pending tab where the just-reviewed application has correctly disappeared.
    switchAppsView('reviewed');
    showToast(decision === 'reject' ? 'Заявка отклонена. Причина сохранена.' : 'Заявка одобрена.');
    closeModal('applicationModal');
    // Refresh dashboard counters without holding the decision dialog open.
    refreshOverview().catch(error => console.warn('Не удалось обновить сводку после решения:', error));
  } catch (error) { showToast(error.message); throw error; }
}

async function loadLeaves() {
  const root = $('leavesBody'); if (!root) return;
  try { leavesData = asArray((await api('/api/leaves')).items); renderLeaves(); }
  catch (error) { showTableMessage('leavesBody', error.message, 5); }
}
function renderLeaves() {
  const root = $('leavesBody'); if (!root) return;
  root.innerHTML = leavesData.map(item => {
    const pending = statusText(item.status) === 'Ожидает';
    const actions = CAN.canReviewLeaves && pending ? `<button class="btn btn-emerald" style="padding:6px 10px;font-size:.8rem" onclick="setLeaveStatus('${esc(item.id)}','approve')">✓</button> <button class="btn btn-ruby" style="padding:6px 10px;font-size:.8rem" onclick="setLeaveStatus('${esc(item.id)}','reject')">✕</button>` : '—';
    return `<tr><td><strong>${esc(item.discord)}</strong><br><code>${esc(item.user_id)}</code></td><td>${esc(item.until)}</td><td>${esc(item.reason)}</td><td>${badgeForStatus(item.status)}</td><td>${actions}</td></tr>`;
  }).join('') || '<tr><td colspan="5" style="text-align:center;color:var(--muted)">Заявок на отпуск нет.</td></tr>';
}
async function setLeaveStatus(id, decision) {
  let reason = '';
  if (decision === 'reject') { reason = (prompt('Причина отказа:') || '').trim(); if (!reason) return; }
  try { await api('/api/leaves/' + encodeURIComponent(id) + '/decision', 'POST', {decision, reason}); showToast('Решение по отпуску сохранено.'); await loadLeaves(); await refreshOverview(); }
  catch (error) { showToast(error.message); }
}

function addDaysDate(days) {
  const date = new Date(); date.setDate(date.getDate() + Number(days));
  const pad = n => String(n).padStart(2,'0');
  return `${pad(date.getDate())}.${pad(date.getMonth()+1)}.${date.getFullYear()}`;
}
async function addBlacklistItem(event) {
  event.preventDefault();
  const user_id = $('blId').value.trim(), reason = $('blReason').value.trim(), days = Number($('blDays').value || 0);
  if (!user_id || !reason) return showToast('Заполни Discord ID и причину.');
  try {
    await api('/api/blacklist','POST',{user_id, reason, until: days > 0 ? addDaysDate(days) : ''});
    event.target.reset(); $('blDays').value = '0'; showToast('Запись добавлена в чёрный список.'); await loadBlacklist(); await refreshOverview();
  } catch (error) { showToast(error.message); }
}
async function loadBlacklist() {
  try { blacklistData = asArray((await api('/api/blacklist')).items); renderBlacklist(); }
  catch (error) { showTableMessage('blacklistBody', error.message); }
}
function renderBlacklist() {
  const root = $('blacklistBody'); if (!root) return;
  root.innerHTML = blacklistData.map(item => `<tr><td><strong>${esc(item.name)}</strong></td><td><code>${esc(item.user_id)}</code></td><td>${esc(item.reason)}</td><td>${esc(item.until || 'Навсегда')}</td><td>${badgeForStatus(item.status)}</td><td>${item.status === 'Активен' ? `<button class="btn btn-emerald" style="padding:6px 10px;font-size:.8rem" onclick="amnestyBlacklist('${esc(item.id)}')">Амнистировать</button>` : '—'}</td></tr>`).join('') || '<tr><td colspan="6" style="text-align:center;color:var(--muted)">Чёрный список пуст.</td></tr>';
}
async function amnestyBlacklist(id) {
  const reason = (prompt('Причина амнистии:') || '').trim(); if (!reason) return;
  try { await api('/api/blacklist/' + encodeURIComponent(id) + '/amnesty','POST',{reason}); showToast('Запись амнистирована.'); await loadBlacklist(); }
  catch (error) { showToast(error.message); }
}

async function loadStaff(force=false) {
  const root = $('staffBody'); if (!root) return;
  root.innerHTML = '<tr><td colspan="6">Загружаю проверенный состав из Discord...</td></tr>';
  try {
    staffData = asArray((await api('/api/staff' + (force ? '?refresh=1' : ''))).items);
    renderStaff();
  } catch (error) { showTableMessage('staffBody', error.message); }
}
function renderStaff() {
  const root = $('staffBody'); if (!root) return;
  const query = ($('staffSearch')?.value || '').trim().toLowerCase();
  const rows = staffData.filter(item => !query || `${item.name} ${asArray(item.roles).join(' ')} ${item.id}`.toLowerCase().includes(query));
  if ($('verifiedStaffCount')) $('verifiedStaffCount').textContent = String(staffData.length);
  root.innerHTML = rows.map(item => {
    const id = esc(item.id), name = esc(item.name || item.id);
    const actions = [];
    if (CAN.canManageStaff) {
      actions.push(`<button class="btn btn-mini btn-gold" onclick="openStaffAction('promote','${id}')">⬆ Повысить</button>`);
      actions.push(`<button class="btn btn-mini" onclick="openStaffAction('demote','${id}')">⬇ Понизить</button>`);
      actions.push(`<button class="btn btn-mini btn-ruby" onclick="openStaffAction('fire','${id}')">Уволить</button>`);
      actions.push(`<button class="btn btn-mini" onclick="openStaffAction('blacklist','${id}')">⛔ ЧС</button>`);
    }
    if (CAN.canPunish) {
      actions.push(`<button class="btn btn-mini btn-ruby" onclick="openStaffAction('punish','${id}')">⚖ Наказать</button>`);
      actions.push(`<button class="btn btn-mini btn-emerald" onclick="openStaffAction('removePenalty','${id}')">↩ Снять наказание</button>`);
    }
    return `<tr><td><strong>${name}</strong></td><td><code>${id}</code></td><td>${esc(asArray(item.roles).join(' · '))}</td><td>${Number(item.active_warns || 0)} / 3</td><td>${Number(item.active_reprimands || 0)} / 3</td><td><div class="staff-actions">${actions.join('')}</div></td></tr>`;
  }).join('') || '<tr><td colspan="6" style="text-align:center;color:var(--muted)">Администраторы не найдены.</td></tr>';
}

let activeStaffAction = null;
let activeStaffActionMember = null;
function actionField(label, html, full=false) {
  return `<div class="field${full ? ' field-full' : ''}"><label>${label}</label>${html}</div>`;
}
async function openStaffAction(action, id) {
  const memberItem = staffData.find(item => String(item.id) === String(id)) || {id, name:id, roles:[], role_ids:[], role_level:0};
  activeStaffAction = {action, id:String(id), name:memberItem.name || id};
  activeStaffActionMember = memberItem;
  const titleMap = {promote:'Повышение', demote:'Понижение', fire:'Увольнение', punish:'Выдать наказание', removePenalty:'Снять наказание', blacklist:'Добавить в ЧС администрации'};
  $('staffActionTitle').textContent = titleMap[action] || 'Действие с сотрудником';
  $('staffActionHint').textContent = `${memberItem.name || id} · Discord ID: ${id}`;
  $('staffActionSubmit').textContent = ({promote:'Повысить',demote:'Понизить',fire:'Уволить',punish:'Выдать наказание',removePenalty:'Снять наказание',blacklist:'Добавить в ЧС'})[action] || 'Подтвердить';
  const content = $('staffActionContent');
  content.innerHTML = '<div class="action-hint">Загружаю необходимые данные…</div>';
  openModal('staffActionModal');
  try {
    if (action === 'promote' || action === 'demote') {
      if (!assignableRoles.length) await loadAssignableRoles();
      const currentLevel = Number(memberItem.role_level || 0);
      const choices = assignableRoles.filter(role => action === 'promote' ? Number(role.level) > currentLevel : Number(role.level) < currentLevel);
      if (!choices.length) throw new Error(action === 'promote' ? 'Нет доступной должности для повышения.' : 'Нет доступной должности для понижения.');
      const firstRole = choices[0];
      const options = choices.map((role, index) => `<button class="role-choice-option ${index === 0 ? 'selected' : ''}" type="button" aria-pressed="${index === 0 ? 'true' : 'false'}" onclick="selectStaffActionRole('${esc(role.id)}',this)"><span class="appointment-role-mark">${index === 0 ? '✓' : '◆'}</span><span>${esc(role.name)}</span></button>`).join('');
      content.innerHTML = `<div class="field field-full"><label>${action === 'promote' ? 'Выбери новую должность' : 'Выбери должность после понижения'}</label><input type="hidden" id="staffActionRole" value="${esc(firstRole.id)}" /><div class="role-choice-grid">${options}</div></div>`;
    } else if (action === 'fire') {
      content.innerHTML = `<div class="modal-form-grid">${actionField('Причина увольнения','<textarea class="textarea" id="staffActionReason" rows="3" required maxlength="1000" placeholder="Укажи причину увольнения"></textarea>',true)}${actionField('Срок ЧС администрации','<select class="select" id="staffActionDays" onchange="toggleCustomBlacklistDays()"><option value="" selected>Не добавлять в ЧС</option><option value="7">7 дней</option><option value="21">21 день</option><option value="custom">Свой вариант</option></select>')}<div id="customBlacklistDaysWrap" class="field field-full custom-days-field" hidden><label>Свой срок (дней)</label><input class="input" id="staffActionCustomDays" type="number" min="1" max="3650" placeholder="Количество дней" value="" /></div></div>`;
    } else if (action === 'punish') {
      content.innerHTML = `<div class="modal-form-grid">${actionField('Тип наказания','<select class="select" id="staffActionKind"><option value="verbal">Устное предупреждение</option><option value="warn">Предупреждение</option><option value="reprimand">Выговор</option></select>')}${actionField('Причина','<textarea class="textarea" id="staffActionReason" rows="3" required maxlength="1000" placeholder="Причина наказания"></textarea>',true)}<div class="field field-full"><label class="check-card"><input id="staffActionQuiet" type="checkbox" /><span>Тихо: не публиковать новость в канале</span></label></div></div>`;
    } else if (action === 'removePenalty') {
      await loadActivePenalties();
      const filtered = penaltiesData.filter(item => String(item.target_id) === String(id));
      if (!filtered.length) throw new Error('У этого сотрудника нет активных наказаний.');
      const options = filtered.map(item => `<option value="${esc(item.id)}">№${esc(item.id)} · ${esc(item.kind_label || item.kind)} · до ${esc(item.expires_at || 'без срока')} · ${esc(item.reason)}</option>`).join('');
      content.innerHTML = `<div class="modal-form-grid">${actionField('Какое наказание снять',`<select class="select" id="staffActionPenalty" required>${options}</select>`,true)}${actionField('Причина снятия','<textarea class="textarea" id="staffActionReason" rows="3" required maxlength="1000" placeholder="Причина снятия наказания"></textarea>',true)}<div class="field field-full"><label class="check-card"><input id="staffActionQuiet" type="checkbox" /><span>Тихо: не публиковать новость о снятии</span></label></div></div>`;
    } else if (action === 'blacklist') {
      content.innerHTML = `<div class="modal-form-grid">${actionField('Срок ЧС','<select class="select" id="staffActionDays" onchange="toggleCustomBlacklistDays()"><option value="7">7 дней</option><option value="21">21 день</option><option value="custom">Свой вариант</option></select>')}<div id="customBlacklistDaysWrap" class="field field-full custom-days-field" hidden><label>Свой срок (дней)</label><input class="input" id="staffActionCustomDays" type="number" min="1" max="3650" placeholder="Количество дней" value="" /></div>${actionField('Причина','<textarea class="textarea" id="staffActionReason" rows="3" required maxlength="1000" placeholder="Причина внесения в ЧС"></textarea>',true)}<div class="field field-full"><label class="check-card"><input id="staffActionQuiet" type="checkbox" /><span>Тихо: не публиковать новость о ЧС</span></label></div></div>`;
    }
  } catch (error) {
    content.innerHTML = `<p class="action-hint">${esc(error.message)}</p>`;
    $('staffActionSubmit').disabled = true;
    return;
  }
  $('staffActionSubmit').disabled = false;
}
async function submitStaffAction(event) {
  event.preventDefault();
  if (!activeStaffAction) return;
  const {action, id} = activeStaffAction;
  const val = (elementId) => $(elementId)?.value ?? '';
  const checked = (elementId) => Boolean($(elementId)?.checked);
  try {
    let result;
    if (action === 'promote' || action === 'demote') {
      result = await api('/api/staff/' + encodeURIComponent(id) + '/roles', 'POST', {role_id:val('staffActionRole'), action});
    } else if (action === 'fire') {
      const daysChoice = val('staffActionDays');
      if (daysChoice === 'custom' && !val('staffActionCustomDays').trim()) throw new Error('Укажи количество дней для своего варианта.');
      const blacklist_days = daysChoice === 'custom' ? Number(val('staffActionCustomDays')) : Number(daysChoice || 0);
      result = await api('/api/staff/' + encodeURIComponent(id) + '/remove', 'POST', {reason:val('staffActionReason').trim(), blacklist_days});
    } else if (action === 'punish') {
      result = await apiPunishWithConfirmation({target_id:id, kind:val('staffActionKind'), reason:val('staffActionReason').trim(), quiet:checked('staffActionQuiet')});
      if (!result) return;
    } else if (action === 'removePenalty') {
      const penalty = penaltiesData.find(item => String(item.id) === String(val('staffActionPenalty')) && String(item.target_id) === String(id));
      if (!penalty) throw new Error('Выбранное активное наказание не найдено. Обнови список наказаний.');
      result = await api('/api/penalties/remove', 'POST', {target_id:id, penalty_id:val('staffActionPenalty'), reason:val('staffActionReason').trim(), quiet:checked('staffActionQuiet')});
    } else if (action === 'blacklist') {
      const days = val('staffActionDays');
      if (days === 'custom' && !val('staffActionCustomDays').trim()) throw new Error('Укажи количество дней для своего варианта.');
      result = await api('/api/blacklist/admin', 'POST', {user_id:id, days, custom_days:val('staffActionCustomDays'), reason:val('staffActionReason').trim(), quiet:checked('staffActionQuiet')});
    }
    closeModal('staffActionModal');
    showToast(result?.message || 'Действие выполнено.');
    const refreshTasks = [loadStaff(false), refreshOverview()];
    if (CAN.canReview) refreshTasks.push(loadBlacklist());
    Promise.allSettled(refreshTasks).catch(error => console.debug('Background page refresh:', error));
  } catch (error) { showToast(error.message); }
}
async function loadAppointmentPanel(force=false) {
  if (!CAN.canManageStaff) return;
  const membersRoot = $('appointmentMemberOptions');
  const rolesRoot = $('appointmentRoleOptions');
  if (membersRoot) membersRoot.innerHTML = '<div class="appointment-empty">Загружаю участников сервера…</div>';
  if (rolesRoot) rolesRoot.innerHTML = '<div class="appointment-empty">Загружаю доступные роли…</div>';
  try {
    const [membersResponse] = await Promise.all([
      api('/api/members' + (force ? '?refresh=1' : '')),
      loadAssignableRoles()
    ]);
    guildMembers = asArray(membersResponse.items);
    renderAppointmentMembers();
    renderAppointmentRoles();
  } catch (error) {
    if (membersRoot) membersRoot.innerHTML = `<div class="appointment-empty">${esc(error.message)}</div>`;
    if (rolesRoot) rolesRoot.innerHTML = '<div class="appointment-empty">Не удалось загрузить роли.</div>';
    showToast(error.message);
  }
}
function renderAppointmentMembers() {
  const root = $('appointmentMemberOptions');
  if (!root) return;
  const query = ($('appointmentSearch')?.value || '').trim().toLowerCase();
  const filtered = guildMembers.filter(member => `${member.name || ''} ${member.username || ''} ${member.id || ''}`.toLowerCase().includes(query));
  root.innerHTML = filtered.map(member => {
    const id = String(member.id);
    const selected = id === selectedAppointmentMemberId;
    const badge = member.is_admin ? '<span class="appointment-member-tag in-staff">В составе</span>' : '<span class="appointment-member-tag">Участник</span>';
    return `<button type="button" role="option" aria-selected="${selected ? 'true' : 'false'}" class="appointment-member-option ${selected ? 'selected' : ''}" onclick="selectAppointmentMember('${esc(id)}')"><span class="appointment-member-main"><strong>${esc(member.name || member.username || id)}</strong><small>${esc(id)}</small></span>${badge}</button>`;
  }).join('') || '<div class="appointment-empty">По этому запросу никого не найдено.</div>';
  updateAppointmentSubmitState();
}
function selectAppointmentMember(id) {
  const member = guildMembers.find(item => String(item.id) === String(id));
  if (!member) return;
  selectedAppointmentMemberId = String(member.id);
  const note = $('appointmentMemberSelected');
  if (note) note.innerHTML = `<strong>${esc(member.name || member.username || member.id)}</strong> · Discord ID: ${esc(member.id)}${member.is_admin ? ' · Уже состоит в администрации' : ''}`;
  renderAppointmentMembers();
}
function renderAppointmentRoles() {
  const root = $('appointmentRoleOptions');
  if (!root) return;
  if (!assignableRoles.some(role => String(role.id) === String(selectedAppointmentRoleId))) {
    selectedAppointmentRoleId = assignableRoles.length ? String(assignableRoles[0].id) : '';
  }
  root.innerHTML = assignableRoles.map((role, index) => {
    const id = String(role.id);
    const selected = id === selectedAppointmentRoleId;
    return `<button type="button" class="appointment-role-option ${selected ? 'selected' : ''}" aria-pressed="${selected ? 'true' : 'false'}" onclick="selectAppointmentRole('${esc(id)}')"><span class="appointment-role-mark">${selected ? '✓' : '◆'}</span><span>${esc(role.name)}</span></button>`;
  }).join('') || '<div class="appointment-empty">Нет доступных ролей.</div>';
  updateAppointmentSubmitState();
}
function selectAppointmentRole(id) {
  selectedAppointmentRoleId = String(id);
  renderAppointmentRoles();
}
function updateAppointmentSubmitState() {
  const button = $('appointmentSubmit');
  if (button) button.disabled = !(selectedAppointmentMemberId && selectedAppointmentRoleId);
}
function selectStaffActionRole(id, button) {
  const hidden = $('staffActionRole');
  if (hidden) hidden.value = String(id);
  const parent = button?.closest('.role-choice-grid');
  parent?.querySelectorAll('.role-choice-option').forEach(item => {
    const selected = item === button;
    item.classList.toggle('selected', selected);
    item.setAttribute('aria-pressed', selected ? 'true' : 'false');
    const mark = item.querySelector('.appointment-role-mark');
    if (mark) mark.textContent = selected ? '✓' : '◆';
  });
}
function toggleCustomBlacklistDays() {
  const choice = $('staffActionDays')?.value || '';
  const wrap = $('customBlacklistDaysWrap');
  const input = $('staffActionCustomDays');
  const visible = choice === 'custom';
  if (wrap) wrap.hidden = !visible;
  if (input) {
    input.required = visible;
    if (!visible) input.value = '';
  }
}
async function submitAppointment() {
  if (!selectedAppointmentMemberId || !selectedAppointmentRoleId) return showToast('Выбери участника сервера и роль.');
  const member = guildMembers.find(item => String(item.id) === selectedAppointmentMemberId);
  if (!member) return showToast('Участник не найден. Обнови список.');
  if (member.is_admin) return showToast('Этот участник уже находится в составе. Для него используй действия в разделе состава администрации.');
  const button = $('appointmentSubmit');
  if (button) { button.disabled = true; button.textContent = 'Назначаю…'; }
  try {
    const result = await api('/api/staff/' + encodeURIComponent(selectedAppointmentMemberId) + '/roles', 'POST', {role_id:selectedAppointmentRoleId, action:'add'});
    showToast(result.message || 'Роль назначена.');
    selectedAppointmentMemberId = '';
    selectedAppointmentRoleId = '';
    if ($('appointmentSearch')) $('appointmentSearch').value = '';
    if ($('appointmentMemberSelected')) $('appointmentMemberSelected').textContent = 'Участник не выбран';
    await Promise.allSettled([loadAppointmentPanel(true), loadStaff(), refreshOverview()]);
  } catch (error) {
    showToast(error.message);
  } finally {
    if (button) { button.textContent = '✨ Назначить роль'; updateAppointmentSubmitState(); }
  }
}

async function loadAssignableRoles() {
  if (!CAN.canManageStaff) return;
  try {
    assignableRoles = asArray((await api('/api/staff/assignable-roles')).items);
  } catch (error) { showToast(error.message); }
}


async function loadActivePenalties() {
  penaltiesData = asArray((await api('/api/penalties/active')).items);
  return penaltiesData;
}

async function loadSheets() {
  if (!CAN.canViewSheets) return;
  const select = $('sheetSelect');
  const notice = $('sheetNotice');
  if (select) select.innerHTML = '<option value="">Загружаю список листов…</option>';
  if (notice) notice.textContent = 'Подключаюсь к Google Sheets…';
  try {
    const response = await api('/api/sheets');
    sheetsList = asArray(response.items).map(value => String(value || '').trim()).filter(Boolean);
    // The Journal is already readable on the dashboard; keep it visible in the
    // table browser even when an old visibility setting accidentally hid it.
    if (!sheetsList.includes('Журнал')) sheetsList.unshift('Журнал');
    else sheetsList = ['Журнал', ...sheetsList.filter(title => title !== 'Журнал')];
    if (!select) return;
    const previous = select.dataset.loadedTitle || select.value;
    select.innerHTML = sheetsList.map(title => `<option value="${esc(title)}">${esc(title)}</option>`).join('') || '<option value="">Нет доступных листов</option>';
    select.value = previous && sheetsList.includes(previous) ? previous : 'Журнал';
    select.dataset.loadedTitle = select.value;
    if (notice) notice.textContent = `${sheetsList.length} листов доступно для просмотра.`;
    if (select.value) await loadSelectedSheet();
  } catch (error) {
    // The dashboard may already be able to read «Журнал» even if the full
    // worksheet catalogue or visibility settings are temporarily unavailable.
    // Keep that known-good sheet usable instead of showing an empty section.
    if (notice) notice.textContent = `Не удалось получить полный список листов (${error.message}). Показываю доступный журнал.`;
    sheetsList = ['Журнал'];
    if (select) {
      select.innerHTML = '<option value="Журнал">Журнал</option>';
      select.value = 'Журнал';
      select.dataset.loadedTitle = 'Журнал';
      try { await loadSelectedSheet(); }
      catch (sheetError) { showTableMessage('sheetRows', sheetError.message, 1); }
    } else {
      showTableMessage('sheetRows', error.message, 1);
    }
  }
}
async function loadSelectedSheet() {
  const title = $('sheetSelect')?.value; if (!title) return;
  try {
    const data = await api('/api/sheets/' + encodeURIComponent(title));
    $('sheetHead').innerHTML = '<tr>' + asArray(data.headers).map(h => `<th>${esc(h)}</th>`).join('') + '</tr>';
    $('sheetRows').innerHTML = asArray(data.rows).map(row => '<tr>' + row.map(value => `<td>${esc(value)}</td>`).join('') + '</tr>').join('') || `<tr><td colspan="${Math.max(1,asArray(data.headers).length)}">Лист пуст.</td></tr>`;
    $('sheetNotice').textContent = `${title}${data.truncated ? ' · показаны последние 200 строк' : ''}`;
  } catch (error) { $('sheetNotice').textContent = error.message; showTableMessage('sheetRows', error.message, 1); }
}
async function exportAccounts() {
  try {
    const data = await api('/api/security/accounts');
    const rows = [['ID','Логин','Discord ID','Роль','Статус'], ...asArray(data.items).map(x => [x.id,x.username,x.discord_id,x.role,x.enabled ? 'Активен':'Отключён'])];
    const csv = '\ufeff' + rows.map(row => row.map(v => `"${String(v ?? '').replace(/"/g,'""')}"`).join(';')).join('\r\n');
    const blob = new Blob([csv], {type:'text/csv;charset=utf-8'}), url = URL.createObjectURL(blob);
    const link = document.createElement('a'); link.href=url; link.download='staff_logger_accounts.csv'; document.body.appendChild(link); link.click(); link.remove(); URL.revokeObjectURL(url);
    showToast('Файл аккаунтов подготовлен.');
  } catch (error) { showToast(error.message); }
}

function rolePickerMarkup(pickerId, roleOptions, selectedValue, disabled=false) {
  const selected = roleOptions.find(role => String(role.id) === String(selectedValue)) || null;
  const label = selected ? selected.name : 'Выбери роль';
  const options = roleOptions.map(role => {
    const active = selected && String(selected.id) === String(role.id);
    return `<button type="button" class="role-picker-option ${active ? 'selected' : ''}" data-value="${esc(role.id)}" data-label="${esc(role.name)}" onclick="selectRolePicker('${esc(pickerId)}',this.dataset.value)"><span>${esc(role.name)}</span><span class="role-picker-check">${active ? '✓' : ''}</span></button>`;
  }).join('');
  return `<div class="role-picker" id="${esc(pickerId)}" data-value="${selected ? esc(selected.id) : ''}">
    <button type="button" class="role-picker-trigger" ${disabled ? 'disabled' : ''} aria-haspopup="listbox" aria-expanded="false" onclick="toggleRolePicker('${esc(pickerId)}')">
      <span class="role-picker-current">${esc(label)}</span><span class="role-picker-chevron">⌄</span>
    </button>
    <div class="role-picker-menu" role="listbox">${options || '<span class="brand-sub" style="padding:10px">Роли не найдены.</span>'}</div>
  </div>`;
}
function toggleRolePicker(pickerId) {
  const picker = $(pickerId); if (!picker || picker.querySelector('.role-picker-trigger')?.disabled) return;
  document.querySelectorAll('.role-picker.open').forEach(item => {
    if (item !== picker) { item.classList.remove('open'); item.querySelector('.role-picker-trigger')?.setAttribute('aria-expanded','false'); }
  });
  const open = picker.classList.toggle('open');
  picker.querySelector('.role-picker-trigger')?.setAttribute('aria-expanded', String(open));
}
function selectRolePicker(pickerId, value) {
  const picker = $(pickerId); if (!picker) return;
  const option = Array.from(picker.querySelectorAll('.role-picker-option')).find(item => String(item.dataset.value) === String(value));
  if (!option) return;
  picker.dataset.value = option.dataset.value;
  picker.querySelector('.role-picker-current').textContent = option.dataset.label || option.textContent.trim();
  picker.querySelectorAll('.role-picker-option').forEach(item => {
    const active = item === option;
    item.classList.toggle('selected', active);
    const check = item.querySelector('.role-picker-check'); if (check) check.textContent = active ? '✓' : '';
  });
  picker.classList.remove('open');
  picker.querySelector('.role-picker-trigger')?.setAttribute('aria-expanded','false');
  if (pickerId === 'accRolePicker') $('accRole').value = picker.dataset.value;
}
function closeRolePickersOutside(event) {
  if (event.target.closest('.role-picker')) return;
  document.querySelectorAll('.role-picker.open').forEach(item => {
    item.classList.remove('open'); item.querySelector('.role-picker-trigger')?.setAttribute('aria-expanded','false');
  });
}

async function loadAccounts() {
  if (!CAN.isRootTech) return;
  try {
    const data = await api('/api/security/accounts'); accountsData = asArray(data.items);
    const roleOptions = asArray(data.role_options);
    const defaultRole = roleOptions.find(role => /😈\s*АДМ/i.test(role.name)) || roleOptions.find(role => /администратор/i.test(role.name)) || roleOptions[0] || null;
    $('accRolePickerHost').innerHTML = rolePickerMarkup('accRolePicker', roleOptions, defaultRole?.id || '', false);
    $('accRole').value = defaultRole?.id || '';
    renderAccounts(roleOptions);
  } catch (error) { showTableMessage('accountsBody', error.message); }
}
function renderAccounts(roleOptions=[]) {
  const root = $('accountsBody'); if (!root) return;
  root.innerHTML = accountsData.map(account => {
    const rolePicker = rolePickerMarkup(`account-role-picker-${Number(account.id)}`, roleOptions, account.role_id, !!account.is_current);
    return `<tr><td>${esc(account.id)}</td><td><strong>${esc(account.username)}</strong></td><td><code>${esc(account.discord_id)}</code></td><td class="account-role-cell">${rolePicker}</td><td>${badgeForStatus(account.enabled ? 'Активен':'Отключён')}</td><td>${account.is_current ? 'Текущий аккаунт' : `<button class="btn btn-gold" style="padding:7px 10px;font-size:.78rem" onclick="saveAccountRole(${Number(account.id)})">Сохранить роль</button> <button class="btn ${account.enabled?'btn-ruby':'btn-emerald'}" style="padding:7px 10px;font-size:.78rem" onclick="toggleAccountStatus(${Number(account.id)},${!account.enabled})">${account.enabled?'Отключить':'Включить'}</button>`}</td></tr>`;
  }).join('') || '<tr><td colspan="6">Аккаунтов нет.</td></tr>';
}
async function addAccountItem(event) {
  event.preventDefault();
  const username = $('accLogin').value.trim(), discord_id = $('accDiscord').value.trim(), role_id = $('accRole').value;
  if (!username || !discord_id || !role_id) return showToast('Заполни логин, Discord ID и роль.');
  try {
    const data = await api('/api/security/accounts','POST',{username,discord_id,role_id});
    const box = $('accountResult'); box.style.display='block'; box.textContent = `Аккаунт создан.\nЛогин: ${data.username}\nПароль: ${data.password}\nDiscord ID: ${data.discord_id}\nРоль: ${data.role}\nСохрани пароль сейчас — повторно он не отображается.`;
    event.target.reset(); showToast('Аккаунт создан и роль назначена в Discord.'); await loadAccounts();
  } catch (error) { showToast(error.message); }
}
async function saveAccountRole(id) {
  const role_id = $(`account-role-picker-${id}`)?.dataset.value; if (!role_id) return showToast('Выбери роль сотрудника.');
  try { await api(`/api/security/accounts/${id}`,'PATCH',{role_id}); showToast('Роль Discord обновлена.'); await loadAccounts(); }
  catch (error) { showToast(error.message); }
}
async function toggleAccountStatus(id, enabled) {
  try { await api(`/api/security/accounts/${id}/toggle`,'POST',{enabled}); showToast(enabled ? 'Аккаунт включён.' : 'Аккаунт отключён.'); await loadAccounts(); }
  catch (error) { showToast(error.message); }
}
async function loadPasswordRequests() {
  if (!CAN.isRootTech) return;
  try { passwordRequestsData = asArray((await api('/api/security/password-requests')).items); renderPasswordRequests(); }
  catch (error) { showTableMessage('passwordRequestsBody', error.message); }
}
function renderPasswordRequests() {
  const root = $('passwordRequestsBody'); if (!root) return;
  root.innerHTML = passwordRequestsData.map(item => {
    const pending = item.status === 'Ожидает';
    const date = item.created_at ? new Date(item.created_at).toLocaleString('ru-RU') : '';
    return `<tr><td>${esc(item.id)}</td><td><strong>${esc(item.username)}</strong></td><td><code>${esc(item.discord_id)}</code></td><td>${esc(date)}</td><td>${badgeForStatus(item.status)}</td><td>${pending ? `<button class="btn btn-emerald" style="padding:6px 10px;font-size:.8rem" onclick="decidePasswordRequest(${Number(item.id)},'approve')">Одобрить</button> <button class="btn btn-ruby" style="padding:6px 10px;font-size:.8rem" onclick="decidePasswordRequest(${Number(item.id)},'reject')">Отклонить</button>` : '—'}</td></tr>`;
  }).join('') || '<tr><td colspan="6">Заявок на смену пароля нет.</td></tr>';
}
async function decidePasswordRequest(id, decision) {
  let reason = '';
  if (decision === 'reject') { reason = (prompt('Причина отказа:') || '').trim(); if (!reason) return; }
  try { await api(`/api/security/password-requests/${id}/decision`,'POST',{decision,reason}); showToast('Решение по заявке сохранено.'); await loadPasswordRequests(); }
  catch (error) { showToast(error.message); }
}

let sheetVisibilityData = {sheets:[], hidden:[]};
const SHEET_META = {
  'Журнал': ['📘','Журнал кадровых действий','Основные данные о повышениях, наказаниях и кадровых изменениях.'],
  'Сводка': ['📈','Сводные показатели','Итоговые показатели и общая статистика администрации.'],
  'Логи': ['🧾','История действий','История активности и действий сотрудников.'],
  'Статистика администрации': ['📊','Статистика администрации','Показатели работы и активности администраторов.'],
  'Состав администрации': ['👥','Состав администрации','Список участников административного состава.'],
  'Рейтинг': ['🏆','Рейтинг сотрудников','Сводный рейтинг администрации.'],
  'Графики': ['📉','Графики и динамика','Данные для графиков и визуальной статистики.'],
  'Активные наказания': ['⚖️','Активные наказания','Текущие предупреждения и выговоры.'],
  'Архив логов': ['🗄️','Архив логов','Архивные записи журнала и истории.'],
  'Нераспознанные сообщения': ['📨','Нераспознанные сообщения','Сообщения, которые бот не смог обработать автоматически.'],
  'Заявки на отпуск': ['🌧️','Заявки на отпуск','Заявки сотрудников на временный отпуск.'],
  'Заявки на администратора': ['📨','Заявки на администратора','Анкеты кандидатов в состав администрации.'],
  'Чёрный список': ['⛔','Чёрный список','Записи о действующих ограничениях и амнистиях.'],
  'Устные предупреждения': ['⚠️','Устные предупреждения','Учёт выданных устных предупреждений.'],
  'Аккаунты сайта': ['🔐','Аккаунты сайта','Служебные аккаунты панели Staff Logger.'],
  'Заявки на смену пароля': ['🔑','Заявки на смену пароля','Служебные запросы на восстановление доступа.'],
  'Настройки сайта': ['⚙️','Настройки сайта','Служебные параметры и настройки видимости.'],
  'Активность сайта': ['🟢','Активность сайта','Сведения об активности пользователей панели.'],
  'Системные логи': ['🛠️','Системные логи','Технические события и ошибки сайта.']
};
function sheetMeta(title) {
  return SHEET_META[title] || ['📄', title, 'Лист Google Sheets. Управляй его доступностью для сотрудников.'];
}
async function loadSheetVisibility() {
  if (!CAN.isRootTech) return;
  const list = $('sheetVisibilityList'); if (list) list.innerHTML = '<div class="sheet-visibility-card"><div class="sheet-card-name">Загружаю листы Google Sheets…</div></div>';
  try {
    sheetVisibilityData = await api('/api/security/sheet-visibility');
    renderSheetVisibility();
    $('sheetVisibilityNotice').textContent = 'Настройки сохраняются автоматически после каждого переключения.';
  } catch (error) {
    if (list) list.innerHTML = `<div class="sheet-visibility-card"><div class="sheet-card-name">Не удалось загрузить список листов</div><div class="sheet-card-description">${esc(error.message)}</div></div>`;
    showToast(error.message);
  }
}
function renderSheetVisibility() {
  const list = $('sheetVisibilityList'); if (!list) return;
  const sheets = asArray(sheetVisibilityData.sheets);
  const hidden = new Set(asArray(sheetVisibilityData.hidden));
  const visibleCount = sheets.filter(title => !hidden.has(title)).length;
  $('sheetVisibilitySummary').innerHTML = `<span class="sheet-summary-chip">📚 Всего листов: <strong>${sheets.length}</strong></span><span class="sheet-summary-chip">🟢 Показываются: <strong>${visibleCount}</strong></span><span class="sheet-summary-chip">🔒 Скрыты: <strong>${hidden.size}</strong></span>`;
  if (!sheets.length) { list.innerHTML = '<div class="sheet-visibility-card"><div class="sheet-card-name">Листы не найдены.</div></div>'; return; }
  const internal = new Set(['Аккаунты сайта','Заявки на смену пароля','Настройки сайта','Активность сайта','Системные логи']);
  const groups = [
    {title:'Основные листы',items:sheets.filter(title => !internal.has(title))},
    {title:'Служебные листы',items:sheets.filter(title => internal.has(title))}
  ].filter(group => group.items.length);
  list.innerHTML = groups.map(group => `<div class="sheet-category-title">${group.title}</div>` + group.items.map(title => {
    const isHidden = hidden.has(title), meta = sheetMeta(title);
    return `<article class="sheet-visibility-card ${isHidden ? '' : 'is-visible'}">
      <div class="sheet-card-top"><div class="sheet-card-icon">${meta[0]}</div><div><div class="sheet-card-name">${esc(meta[1])}</div><div class="sheet-card-description">${esc(meta[2])}</div></div></div>
      <div class="sheet-card-footer"><span class="sheet-state ${isHidden ? '' : 'visible'}">${isHidden ? '🔒 Скрыт от сотрудников' : '🟢 Доступен сотрудникам'}</span>
        <button type="button" class="sheet-switch" role="switch" aria-checked="${!isHidden}" data-title="${esc(title)}" data-hidden="${isHidden ? '1' : '0'}" onclick="toggleSheetVisibility(this)"><span>${isHidden ? 'Показать' : 'Скрыть'}</span><span class="sheet-switch-track"><span class="sheet-switch-knob"></span></span></button></div>
    </article>`;
  }).join('')).join('');
}
async function toggleSheetVisibility(button) {
  if (!button || button.disabled) return;
  const title = button.dataset.title, wasHidden = button.dataset.hidden === '1';
  button.disabled = true;
  try {
    await api('/api/security/sheet-visibility','POST',{title,hidden:!wasHidden});
    const hidden = new Set(asArray(sheetVisibilityData.hidden));
    if (wasHidden) hidden.delete(title); else hidden.add(title);
    sheetVisibilityData.hidden = Array.from(hidden);
    renderSheetVisibility();
    $('sheetVisibilityNotice').textContent = `Настройка листа «${title}» сохранена.`;
    showToast(wasHidden ? `Лист «${title}» теперь показывается сотрудникам.` : `Лист «${title}» скрыт от сотрудников.`);
  } catch (error) { button.disabled = false; showToast(error.message); }
}

function applyTheme(themeKey, label) {
  document.body.dataset.theme = themeKey;
  document.querySelectorAll('.theme-card').forEach(card => card.classList.toggle('active', card.dataset.theme === themeKey));
  try { localStorage.setItem('staff-logger-theme', themeKey); } catch (_) {}
  showToast(`Тема: ${label}`);
}
function applyLayout(layoutKey, label) {
  document.body.dataset.layout = layoutKey;
  document.querySelectorAll('.layout-btn').forEach(button => button.classList.toggle('active', button.dataset.layout === layoutKey));
  try { localStorage.setItem('staff-logger-layout', layoutKey); } catch (_) {}
  showToast(`Расположение: ${label}`);
}
function toggleGarland(enabled) { document.body.classList.toggle('no-garland', !enabled); showToast(enabled ? 'Гирлянда включена' : 'Гирлянда скрыта'); }
function toggleFx(enabled) {
  fxEnabled = enabled;
  const aurora = document.querySelector('.aurora'), canvas = $('snow-canvas');
  if (aurora) aurora.style.display = enabled ? 'block' : 'none';
  if (canvas) canvas.style.display = enabled ? 'block' : 'none';
  showToast(enabled ? 'Снегопад и сияние включены' : 'Фоновые эффекты отключены');
}
function toggleFastAnim(fast) { document.documentElement.style.setProperty('--anim-speed', fast ? '1.6' : '1'); showToast(fast ? 'Скорость анимаций x1.6' : 'Обычная скорость анимаций'); }

// Снегопад — оригинальная анимация из присланного HTML.
const canvas = $('snow-canvas');
const ctx = canvas?.getContext ? canvas.getContext('2d') : null;
let flakes = [];
function resizeCanvas() { if (!canvas || !ctx) return; canvas.width=window.innerWidth; canvas.height=window.innerHeight; }
window.addEventListener('resize', resizeCanvas);
resizeCanvas();
function createFlakes(count=85) {
  if (!canvas) return;
  flakes=[];
  for(let i=0;i<count;i++) flakes.push({x:Math.random()*canvas.width,y:Math.random()*canvas.height,r:1.4+Math.random()*3.2,vy:.7+Math.random()*1.8,vx:-.5+Math.random(),swing:Math.random()*Math.PI*2,alpha:.35+Math.random()*.65});
}
createFlakes();
function triggerSnowBurst() {
  if (!canvas) return;
  for(let i=0;i<45;i++) flakes.push({x:Math.random()*canvas.width,y:-10-Math.random()*80,r:2+Math.random()*3.5,vy:1.4+Math.random()*2.4,vx:-1+Math.random()*2,swing:Math.random()*Math.PI*2,alpha:.85});
  if(flakes.length>220) flakes.splice(0,flakes.length-220);
  showToast('Добавили праздничного снега!');
}
function drawSnow() {
  if(ctx && canvas) {
    ctx.clearRect(0,0,canvas.width,canvas.height);
    if(fxEnabled) for(const flake of flakes) {
      flake.swing += .02; flake.x += flake.vx + Math.sin(flake.swing)*.45; flake.y += flake.vy;
      if(flake.y>canvas.height+10){flake.y=-10;flake.x=Math.random()*canvas.width;}
      if(flake.x>canvas.width+10)flake.x=-10; if(flake.x<-10)flake.x=canvas.width+10;
      ctx.beginPath();ctx.arc(flake.x,flake.y,flake.r,0,Math.PI*2);ctx.fillStyle=`rgba(240,249,255,${flake.alpha})`;ctx.fill();
    }
  }
  requestAnimationFrame(drawSnow);
}
if (ctx) drawSnow();

async function initStaffLogger() {
  removeUnauthorizedTabs();
  initNavigation();
  initResponsiveTables();
  try {
    const savedTheme = localStorage.getItem('staff-logger-theme');
    const savedLayout = localStorage.getItem('staff-logger-layout');
    if (savedTheme && document.querySelector(`.theme-card[data-theme="${savedTheme}"]`)) applyTheme(savedTheme, savedTheme);
    if (savedLayout && document.querySelector(`.layout-btn[data-layout="${savedLayout}"]`)) applyLayout(savedLayout, savedLayout);
  } catch (_) {}
  updateNewYearCountdown();
  setInterval(updateNewYearCountdown, 60 * 1000);
  // The page is interactive immediately. Only the visible dashboard is fetched now;
  // every other tab loads when the user opens it instead of delaying first paint.
  const bootTask = refreshOverview();
  const failsafe = new Promise(resolve => setTimeout(resolve, 3200));
  await Promise.race([bootTask.catch(() => {}), failsafe]);
  hideSiteBootLoader();
  bootTask.finally(() => hideSiteBootLoader());
  if (USER.mustChangePassword) openModal('passModal');
  const params = new URLSearchParams(location.search);
  if (params.get('password_changed') === '1') showToast('Пароль успешно изменён.');
}
document.addEventListener('DOMContentLoaded', initStaffLogger);
window.addEventListener('load', () => window.setTimeout(hideSiteBootLoader, 1800), {once:true});
</script>
{% else %}

<div class="login-page" style="position:relative;z-index:3;min-height:75vh;display:grid;place-items:center;padding:24px">
  <div class="card login-card" style="width:min(100%,520px);padding:30px;background:var(--panel);border:1px solid var(--border);border-radius:24px;box-shadow:var(--shadow);backdrop-filter:blur(18px)">
    <div class="brand-badge" style="font-size:34px;text-align:center;margin:0 auto 8px;width:62px;height:62px">{% if site_avatar_url %}<img class="site-avatar" src="{{ site_avatar_url }}" alt="Аватар сервера" onerror="this.remove();this.parentElement.textContent='🎄'" />{% else %}🎄{% endif %}</div>
    <h1 style="text-align:center;margin:10px 0 4px">Grand Mobile RP · Staff Logger</h1>
    <p class="brand-sub" style="text-align:center;margin:0 0 22px">Кадровый журнал, заявки и контроль состава администрации</p>
    {% if login_error %}<div class="badge badge-no" style="display:block;margin-bottom:14px">Неверный логин или пароль.</div>{% endif %}
    <form method="post" action="/account/login">
      <div class="field"><label>Логин</label><input class="input" name="username" type="text" required autocomplete="username" placeholder="Логин аккаунта" /></div>
      <div class="field"><label>Пароль</label><input class="input" name="password" type="password" required autocomplete="current-password" placeholder="Пароль" /></div>
      <button class="btn btn-gold" type="submit" style="width:100%;margin-top:8px">Войти в Staff Logger</button>
    </form>
    {% if oauth_enabled %}<div style="text-align:center;margin-top:16px"><a class="btn" href="/oauth/login">Войти через Discord</a></div>{% endif %}
  </div>
</div>

{% endif %}
</body></html>'''


_site_avatar_cache = {"url": "", "expires": 0.0, "refreshing": False}
_site_avatar_lock = threading.RLock()


def _refresh_site_avatar_cache() -> None:
    """Refresh the Discord guild icon without holding up the first HTML response."""
    try:
        guild_id = resolve_guild_id()
        guild = discord_request("GET", f"/guilds/{guild_id}")
        icon = str((guild or {}).get("icon") or "")
        url = ""
        if icon:
            extension = "gif" if icon.startswith("a_") else "png"
            url = f"https://cdn.discordapp.com/icons/{guild_id}/{icon}.{extension}?size=128"
        with _site_avatar_lock:
            _site_avatar_cache["url"] = url
            _site_avatar_cache["expires"] = time.time() + 900
    except Exception:
        log.debug("Не удалось обновить иконку Discord-сервера", exc_info=True)
        with _site_avatar_lock:
            _site_avatar_cache["expires"] = time.time() + 60
    finally:
        with _site_avatar_lock:
            _site_avatar_cache["refreshing"] = False


def get_site_avatar_url() -> str:
    """Return the last known icon immediately and refresh it in a daemon thread."""
    now = time.time()
    should_refresh = False
    with _site_avatar_lock:
        url = str(_site_avatar_cache.get("url", ""))
        if _site_avatar_cache.get("expires", 0.0) <= now and not _site_avatar_cache.get("refreshing"):
            _site_avatar_cache["refreshing"] = True
            should_refresh = True
    if should_refresh:
        threading.Thread(
            target=_refresh_site_avatar_cache,
            name="staff-logger-site-avatar-refresh",
            daemon=True,
        ).start()
    return url


@app.get("/")
def index():
    identity = current_identity()
    if identity:
        session.setdefault("csrf", secrets.token_urlsafe(32))
    return render_template_string(
        HTML,
        identity=identity,
        csrf=session.get("csrf", ""),
        login_error=request.args.get("login_error") == "1",
        oauth_enabled=OAUTH_ENABLED,
        application_channel_id=APPLICATION_CHANNEL_ID,
        site_avatar_url=get_site_avatar_url(),
    )


@app.get("/api/dashboard")
def api_dashboard():
    identity, error = require_login()
    if error:
        return error
    try:
        with db_connect() as db:
            staff_fallback = int(db.execute("SELECT COUNT(*) FROM people WHERE COALESCE(position,'')<>''").fetchone()[0])
            active_penalties = int(db.execute("SELECT COUNT(*) FROM penalties WHERE active=1").fetchone()[0])
            verbal = int(db.execute("SELECT COUNT(*) FROM verbal_warnings").fetchone()[0])
            person = db.execute("SELECT * FROM people WHERE user_id=?", (str(identity["id"]),)).fetchone()
        my_stats = dict(person) if person else {}

        # All dashboard counters are read from already-warmed snapshots or SQLite.
        # The request never calls Discord REST or Google Sheets.
        with _admin_members_lock:
            cached_staff = len(_admin_members_cache["items"])
        staff_count = cached_staff or staff_fallback
        with _applications_snapshot_lock:
            application_records = [dict(x) for x in _applications_snapshot.get("records", [])]
        if not application_records and _sheets is not None:
            cached = _sheets.records_cache.get(SHEET_APPLICATIONS)
            if cached:
                application_records = [dict(x) for x in cached[1]]
        leave_records = []
        if _sheets is not None:
            cached = _sheets.records_cache.get(SHEET_LEAVES)
            if cached:
                leave_records = [dict(x) for x in cached[1]]
        pending_apps = sum(str(x.get("Статус", "")) == "Ожидает рассмотрения" for x in application_records)
        pending_leaves = sum(str(x.get("Статус", "")) == "Ожидает рассмотрения" for x in leave_records)
        return jsonify({
            "staff": staff_count,
            "pending_applications": pending_apps,
            "pending_leaves": pending_leaves,
            "active_penalties": active_penalties,
            "verbal_warnings": verbal,
            "my_stats": {key: my_stats.get(key, 0 if key != "last_activity" else "—") for key in ("messages", "warns_given", "reprimands_given", "promotions", "demotions", "active_warns", "active_reprimands", "last_activity")},
            "cached": True,
        })
    except Exception as exc:
        log.exception("Dashboard error")
        return jsonify({"error": str(exc)}), 500


def is_blacklisted(user_id: str) -> bool:
    try:
        rows = get_sheets().get_records(SHEET_BLACKLIST, BLACKLIST_HEADERS)
        now = datetime.now(TZ)
        for row in rows:
            if str(row.get("Discord ID", "")) != str(user_id) or row.get("Статус") != "Активен":
                continue
            until = str(row.get("Срок до", "")).strip()
            if not until:
                return True
            parsed = None
            for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y", "%Y-%m-%d"):
                try:
                    parsed = datetime.strptime(until, fmt).replace(tzinfo=TZ)
                    break
                except ValueError:
                    pass
            if parsed is None or parsed >= now:
                return True
        return False
    except Exception:
        log.exception("Не удалось проверить ЧС администрации")
        # Fail closed: do not approve an application if blacklist state cannot be checked.
        raise


@app.get("/api/applications")
def api_applications():
    identity, error = require_login()
    if error:
        return error
    if identity.get("is_mod"):
        return jsonify({"error": "MOD не имеет доступа к заявкам."}), 403
    # Refresh is a signal to the worker, not a synchronous scan. The response always
    # serves the last complete in-memory snapshot immediately.
    refresh_requested = request.args.get("refresh") == "1"
    if refresh_requested:
        _queue_application_sync()
    payload = _application_snapshot_payload()
    payload["refresh_queued"] = refresh_requested
    payload["imported"] = payload.get("last_imported", 0)
    return jsonify(payload)


@app.get("/api/applications/<application_id>")
def api_application_detail(application_id: str):
    identity, error = require_login()
    if error:
        return error
    try:
        with _applications_snapshot_lock:
            record = next(
                (dict(item) for item in _applications_snapshot["records"]
                 if str(item.get("ID сообщения", "")) == str(application_id)),
                None,
            )
        if not record:
            # Opening a modal is cache-only. The worker will add newly submitted forms.
            log.info("Application detail is not in the current in-memory snapshot yet: id=%s", application_id)
            return jsonify({"error": "Заявка ещё синхронизируется. Подожди обновления списка и открой её снова."}), 404
        user_id = str(record.get("Discord ID", ""))
        application_text = str(record.get("Текст заявки", "") or "").strip()
        # Application content is cached by the background importer. Do not fetch
        # Discord here: opening a modal must remain independent of API latency.
        logs = staff_logs(user_id)
        submitted_raw = record.get("Дата подачи", "")
        cutoff = None
        for date_format in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M"):
            try:
                cutoff = datetime.strptime(submitted_raw, date_format).replace(tzinfo=TZ)
                break
            except ValueError:
                continue
        if cutoff is not None:
            def is_before(value):
                try:
                    parsed = datetime.fromisoformat(str(value))
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=TZ)
                    return parsed.astimezone(TZ) <= cutoff
                except Exception:
                    return False
            logs["history"] = [x for x in logs["history"] if is_before(x.get("created_at"))]
            logs["penalties"] = [x for x in logs["penalties"] if is_before(x.get("issued_at"))]
            logs["actions"] = [x for x in logs["actions"] if is_before(x.get("created_at"))]
            logs["verbal_warnings"] = [x for x in logs["verbal_warnings"] if is_before(x.get("created_at"))]
        return jsonify({
            "application": {
                "id": application_id,
                "user_id": user_id,
                "discord": record.get("Discord", ""),
                "text": application_text,
                "url": record.get("Ссылка", ""),
                "date": submitted_raw,
                "status": record.get("Статус", "Ожидает рассмотрения"),
                "row_number": int(record.get("_row", 0) or 0),
                "requirements": _application_requirements(application_text),
            },
            "logs": logs,
        })
    except Exception as exc:
        log.exception("Application details error")
        return jsonify({"error": str(exc)}), 500


_application_decision_lock = threading.RLock()


def _finish_application_decision_in_background(
    application_id: str,
    user_id: str,
    applicant_name: str,
    status: str,
    reviewer_name: str,
    reviewer_id: str,
    reason: str,
    dm_message: str,
    *,
    assign_exec_admin: bool = False,
    publish_appointment: bool = False,
    automatic_blacklist_rejection: bool = False,
) -> None:
    """Discord notifications and secondary history work must not hold up the saved decision."""
    if assign_exec_admin:
        try:
            member = get_guild_member(user_id, force=True)
            roles = get_role_ids(member)
            roles.add(EXEC_ADMIN_ROLE_ID)
            update_member_roles(user_id, roles)
        except Exception as role_error:
            log.exception("Не удалось выдать роль после одобрения заявки %s", application_id)
            try:
                record_system("ERROR", "Не удалось назначить Исп. Админа после одобрения заявки", f"{application_id}: {role_error}")
            except Exception:
                log.exception("Не удалось записать ошибку назначения роли в системный журнал")

    try:
        add_discord_history(
            user_id,
            applicant_name,
            f"Заявка на администратора {status.lower()}. Рассмотрел: {reviewer_name}. Причина: {reason or '—'}"
        )
    except Exception:
        log.exception("Не удалось добавить решение по заявке %s в историю кандидата", application_id)

    try:
        send_dm(user_id, dm_message)
    except Exception as dm_error:
        log.exception("Не удалось отправить ЛС по заявке %s", application_id)
        try:
            record_system("WARNING", "Не удалось отправить ЛС по заявке", str(dm_error))
        except Exception:
            log.exception("Не удалось записать ошибку ЛС в системный журнал")

    try:
        discord_request("POST", f"/channels/{APPLICATION_CHANNEL_ID}/messages", {
            "content": f"Заявка <@{user_id}> **{status.lower()}**. Рассмотрел: <@{reviewer_id}>." + (f" Причина: {reason}" if reason else ""),
            "message_reference": {"message_id": application_id},
            "allowed_mentions": {"parse": []},
        })
    except Exception as reply_error:
        log.exception("Не удалось опубликовать результат рассмотрения заявки %s", application_id)
        try:
            record_system("WARNING", "Не удалось ответить в канале заявок", str(reply_error))
        except Exception:
            log.exception("Не удалось записать ошибку ответа в канале заявок")

    if publish_appointment:
        try:
            post_news(
                f"🎉 **Назначение в администрацию**\n"
                f"Администратор <@{user_id}> назначен на должность **👾 Исп. Админ**.\n"
                f"Рассмотрел: <@{reviewer_id}>."
            )
        except Exception as news_error:
            log.exception("Не удалось опубликовать назначение после одобрения заявки %s", application_id)
            try:
                record_system("ERROR", "Не удалось опубликовать назначение Исп. Админа", str(news_error))
            except Exception:
                log.exception("Не удалось записать ошибку публикации новости")
    elif automatic_blacklist_rejection:
        try:
            post_news(f"⛔ Заявка <@{user_id}> автоматически отклонена: действует ЧС администрации.")
        except Exception as news_error:
            log.exception("Не удалось опубликовать автоотказ по ЧС для заявки %s", application_id)

    try:
        record_system(
            "INFO",
            "Решение по заявке администратора",
            f"{application_id}: {status}; {reviewer_id}; {reason}"
        )
    except Exception:
        log.exception("Не удалось записать решение по заявке %s в системный журнал", application_id)


@app.post("/api/applications/<application_id>/decision")
def api_application_decision(application_id: str):
    identity, error = require_csrf_and_login()
    if error:
        return error
    if not identity["can_review_applications"]:
        return jsonify({"error": "Рассматривать заявки может руководство или участник с ролью заявок."}), 403
    data = request.get_json(silent=True) or {}
    decision = data.get("decision")
    reason = str(data.get("reason", "")).strip()
    if decision not in {"approve", "reject"}:
        return jsonify({"error": "Неизвестное решение."}), 400
    if decision == "reject" and not reason:
        return jsonify({"error": "При отказе обязательно укажи причину."}), 400

    try:
        sheets = get_sheets()
        # Lock + forced read prevents two reviewers from processing the same old cached row.
        with _application_decision_lock:
            # Preferred fast path: use the row number returned by the applications
            # API, then verify its message ID before touching the row.
            record = None
            try:
                hinted_row = int(data.get("row_number") or 0)
            except (TypeError, ValueError):
                hinted_row = 0
            if hinted_row >= 2:
                ws = sheets.worksheet(SHEET_APPLICATIONS, APPLICATION_HEADERS, len(APPLICATION_HEADERS))
                row_values = ws.row_values(hinted_row)
                padded = row_values + [""] * max(0, len(APPLICATION_HEADERS) - len(row_values))
                if str(padded[APPLICATION_HEADERS.index("ID сообщения")]) == str(application_id):
                    record = {header: padded[index] for index, header in enumerate(APPLICATION_HEADERS)}
                    record["_row"] = hinted_row
            # Fallback for older browser caches without row_number or if rows moved.
            if not record:
                record = find_sheet_record(
                    SHEET_APPLICATIONS, APPLICATION_HEADERS,
                    "ID сообщения", application_id, force_refresh=False
                )
            if not record:
                record = find_sheet_record(
                    SHEET_APPLICATIONS, APPLICATION_HEADERS,
                    "ID сообщения", application_id, force_refresh=True
                )
            if not record:
                return jsonify({"error": "Заявка не найдена."}), 404
            if record.get("Статус", "Ожидает рассмотрения") != "Ожидает рассмотрения":
                return jsonify({"error": "Эта заявка уже рассмотрена."}), 409

            user_id = str(record.get("Discord ID", ""))
            applicant_name = record.get("Discord", user_id)
            automatic_blacklist_rejection = False
            assign_exec_admin = False
            publish_appointment = False

            if decision == "approve":
                # Blacklist validation remains fail-closed, but role assignment and
                # all Discord messages are sent only after the sheet status is saved.
                if is_blacklisted(user_id):
                    status = "Отклонена"
                    saved_reason = "Автоматический отказ: действует ЧС администрации."
                    reviewer_name = "Staff Logger — автоматическая проверка"
                    dm_message = "Твоя заявка на администрацию автоматически отклонена: у тебя действует ЧС администрации."
                    automatic_blacklist_rejection = True
                else:
                    status = "Одобрена"
                    saved_reason = reason
                    reviewer_name = identity["display_name"]
                    dm_message = (
                        "Твоя заявка на вступление в администрацию одобрена. Поздравляем!\n\n"
                        "Памятка Staff Logger:\n"
                        "1. Соблюдай правила сервера и регламент администрации.\n"
                        "2. Общайся уважительно и сохраняй доказательства действий.\n"
                        "3. Кадровые действия публикуй в установленном новостном канале.\n"
                        "4. Не передавай доступы и не используй полномочия вне регламента.\n"
                        "5. По вопросам обращайся к руководству администрации."
                    )
                    assign_exec_admin = True
                    publish_appointment = True
            else:
                status = "Отклонена"
                saved_reason = reason
                reviewer_name = identity["display_name"]
                dm_message = f"Твоя заявка на вступление в администрацию отклонена. Причина: {reason}"

            # This is the only synchronous write required to complete the decision.
            # The frontend receives success only after Google Sheets confirms the update.
            sheets.update_status(
                SHEET_APPLICATIONS, APPLICATION_HEADERS, int(record["_row"]),
                status, reviewer_name, saved_reason
            )

        decision_date = datetime.now(TZ).strftime("%d.%m.%Y %H:%M:%S")
        with _applications_snapshot_lock:
            for cached_item in _applications_snapshot["items"]:
                if str(cached_item.get("id", "")) == str(application_id):
                    cached_item.update({
                        "status": status,
                        "reviewed_by": reviewer_name,
                        "decision_date": decision_date,
                        "reason": saved_reason,
                        "row_number": int(record.get("_row", 0) or 0),
                    })
                    break
            for cached_record in _applications_snapshot["records"]:
                if str(cached_record.get("ID сообщения", "")) == str(application_id):
                    cached_record.update({
                        "Статус": status,
                        "Рассмотрел": reviewer_name,
                        "Дата решения": decision_date,
                        "Причина отказа": saved_reason,
                    })
                    break
            _applications_snapshot["updated_at"] = time.time()
        try:
            worker = threading.Thread(
                target=_finish_application_decision_in_background,
                args=(
                    application_id, user_id, applicant_name, status,
                    reviewer_name, str(identity["id"]), saved_reason, dm_message
                ),
                kwargs={
                    "assign_exec_admin": assign_exec_admin,
                    "publish_appointment": publish_appointment,
                    "automatic_blacklist_rejection": automatic_blacklist_rejection,
                },
                name=f"application-decision-{application_id}",
                daemon=True,
            )
            worker.start()
        except Exception:
            log.exception("Не удалось запустить фоновые уведомления по заявке %s", application_id)

        return jsonify({
            "ok": True,
            "status": status,
            "reviewed_by": reviewer_name,
            "decision_date": decision_date,
            "reason": saved_reason,
            "id": application_id,
        })
    except Exception as exc:
        log.exception("Application decision error")
        return jsonify({"error": str(exc)}), 500


@app.get("/api/leaves")
def api_leaves():
    identity, error = require_login()
    if error:
        return error
    try:
        sync_leave_channel()
        records = get_sheets().get_records(SHEET_LEAVES, LEAVE_HEADERS)
        items = [{
            "id": x.get("ID заявки", ""),
            "user_id": x.get("Discord ID", ""),
            "discord": x.get("Discord", ""),
            "until": (x.get("С какого числа", "") + " — " if x.get("С какого числа") else "") + x.get("До какого числа", ""),
            "reason": x.get("Причина", ""),
            "date": x.get("Дата подачи", ""),
            "status": x.get("Статус", "Ожидает рассмотрения"),
        } for x in records]
        items.reverse()
        return jsonify({"items": items})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.post("/api/leaves/<request_id>/decision")
def api_leave_decision(request_id: str):
    identity, error = require_csrf_and_login()
    if error:
        return error
    if not identity.get("can_review_leaves"):
        return jsonify({"error": "Одобрять и отклонять отпуска может только руководство администрации."}), 403
    data = request.get_json(silent=True) or {}
    decision = data.get("decision")
    reason = str(data.get("reason", "")).strip()
    if decision not in {"approve", "reject"}:
        return jsonify({"error": "Неизвестное решение."}), 400
    if decision == "reject" and not reason:
        return jsonify({"error": "При отказе укажи причину."}), 400
    try:
        sheets = get_sheets()
        record = find_sheet_record(SHEET_LEAVES, LEAVE_HEADERS, "ID заявки", request_id)
        if not record:
            return jsonify({"error": "Заявка не найдена."}), 404
        if record.get("Статус", "Ожидает рассмотрения") != "Ожидает рассмотрения":
            return jsonify({"error": "Заявка уже рассмотрена."}), 409
        status = "Одобрена" if decision == "approve" else "Отклонена"
        user_id = str(record.get("Discord ID", ""))
        applicant = record.get("Discord", user_id)
        sheets.update_status(SHEET_LEAVES, LEAVE_HEADERS, int(record["_row"]), status, identity["display_name"], reason)
        note = (
            f"Заявка на отпуск {record.get('С какого числа', '')} — {record.get('До какого числа','')} одобрена."
            if decision == "approve" else
            f"Заявка на отпуск отклонена. Причина: {reason}"
        )
        add_discord_history(user_id, applicant, f"Заявка на отпуск {status.lower()}. Рассмотрел: {identity['display_name']}. {reason}")
        try:
            send_dm(user_id, note)
        except Exception as dm_error:
            record_system("WARNING", "Не удалось отправить ЛС по отпуску", str(dm_error))
        try:
            discord_request("POST", f"/channels/{LEAVE_CHANNEL_ID}/messages", {
                "content": f"Заявка на отпуск <@{user_id}> **{status.lower()}**. Рассмотрел: <@{identity['id']}>." + (f" Причина: {reason}" if reason else ""),
                "message_reference": {"message_id": request_id},
                "allowed_mentions": {"parse": []},
            })
        except Exception as reply_error:
            record_system("WARNING", "Не удалось ответить в канале отпусков", str(reply_error))
        record_system("INFO", "Решение по заявке на отпуск", f"{request_id}: {status}; {identity['id']}; {reason}")
        return jsonify({"ok": True, "status": status})
    except Exception as exc:
        log.exception("Leave decision error")
        return jsonify({"error": str(exc)}), 500


@app.get("/api/members")
def api_members():
    identity, error = require_login()
    if error:
        return error
    if not identity["can_manage_staff"]:
        return jsonify({"error": "Раздел назначений доступен старшему администратору и выше."}), 403
    try:
        items = list_guild_members(force=request.args.get("refresh") == "1")
        role_map = get_guild_role_map()
        for item in items:
            roles = {int(role_id) for role_id in item.get("role_ids", [])}
            item["roles"] = role_names(roles)
            item["role_level"] = highest_role_level(roles)
            item["role_ids"] = [str(role_id) for role_id in sorted(roles)]
        return jsonify({"items": items})
    except Exception as exc:
        log.exception("Guild members list error")
        return jsonify({"error": str(exc)}), 500


@app.get("/api/staff")
def api_staff():
    identity, error = require_login()
    if error:
        return error
    try:
        items = list_admin_members(force=request.args.get("refresh") == "1")
        with db_connect() as db:
            active = {str(r["discord_id"]) for r in db.execute("SELECT discord_id FROM site_presence WHERE last_seen>=?", (time.time()-180,)).fetchall()}
            people_rows = db.execute("SELECT user_id,active_warns,active_reprimands FROM people").fetchall()
        people_stats = {str(row["user_id"]): dict(row) for row in people_rows}
        for item in items:
            item["site_online"] = item["id"] in active
            item["role_ids"] = [str(role_id) for role_id in item.get("role_ids", [])]
            stats = people_stats.get(str(item["id"]), {})
            item["active_warns"] = int(stats.get("active_warns", 0) or 0)
            item["active_reprimands"] = int(stats.get("active_reprimands", 0) or 0)
        return jsonify({"items": items})
    except Exception as exc:
        log.exception("Staff list error")
        return jsonify({"error": str(exc)}), 500


@app.get("/api/staff/<user_id>")
def api_staff_detail(user_id: str):
    identity, error = require_login()
    if error:
        return error
    try:
        member = get_guild_member(user_id)
        user = member.get("user", {})
        display = member.get("nick") or user.get("global_name") or user.get("username") or user_id
        roles = get_role_ids(member)
        leave_records = get_sheets().get_records(SHEET_LEAVES, LEAVE_HEADERS)
        user_leaves = [{"from": x.get("С какого числа", ""), "until": x.get("До какого числа", ""), "reason": x.get("Причина", ""), "status": x.get("Статус", ""), "submitted": x.get("Дата подачи", "")} for x in leave_records if str(x.get("Discord ID", "")) == str(user_id)]
        admin_roles = roles & ADMIN_ROLE_IDS
        return jsonify({
            "member": {
                "id": str(user_id),
                "name": display,
                "roles": role_names(roles),
                "role_ids": [str(role_id) for role_id in sorted(roles)],
                "admin_role_ids": [str(role_id) for role_id in sorted(admin_roles)],
                "is_admin": bool(admin_roles),
                "role_level": highest_role_level(admin_roles),
            },
            "logs": staff_logs(user_id),
            "leaves": user_leaves,
        })
    except Exception as exc:
        log.exception("Staff detail error")
        return jsonify({"error": str(exc)}), 500


@app.get("/api/staff/assignable-roles")
def api_staff_assignable_roles():
    identity, error = require_login()
    if error:
        return error
    if not identity["can_manage_staff"]:
        return jsonify({"error": "У тебя нет прав назначать роли."}), 403
    try:
        role_map = get_guild_role_map(force=True)
        items = []
        for role_id, role in role_map.items():
            allowed, _ = can_assign_role(identity["roles"], role_id)
            if allowed and role_id != GUILD_ID:
                items.append({"id": str(role_id), "name": role["name"], "position": role["position"], "level": ROLE_HIERARCHY.get(role_id, 0)})
        items.sort(key=lambda x: (-x["position"], x["name"].casefold()))
        return jsonify({"items": items})
    except Exception as exc:
        log.exception("Assignable roles error")
        return jsonify({"error": str(exc)}), 500


def _finish_site_role_change_background(
    *, user_id: str, target_name: str, actor_id: str, actor_name: str,
    action: str, role_name: str, role_id: int, old_role_name: str,
    briefing_required: bool, removed_role: bool,
):
    verb = "повысил до должности" if action == "promote" else ("понизил до должности" if action == "demote" else ("назначил" if action == "add" else "снял"))
    try:
        add_discord_history(user_id, target_name, f"{actor_name} {verb} «{role_name}» через сайт Staff Logger.")
    except Exception:
        log.exception("Не удалось записать историю изменения должности")
    try:
        now_role = datetime.now(TZ)
        journal_action = "Повышение" if action == "promote" else ("Понижение" if action == "demote" else ("Назначение роли" if action == "add" else "Снятие роли"))
        get_sheets().append_journal([now_role.strftime("%d.%m.%Y"), now_role.strftime("%H:%M"), target_name, user_id, journal_action, role_name, "", "", actor_name, "", "", ""])
        refresh_summary_sheet()
    except Exception as sheet_error:
        record_system("ERROR", "Не удалось записать изменение роли в Google Sheets", str(sheet_error))
    counter_field = None
    if action == "remove" and removed_role:
        counter_field = "removals"
    elif action == "promote":
        counter_field = "promotions"
    elif action == "demote":
        counter_field = "demotions"
    elif action == "add":
        counter_field = "appointments"
    if counter_field:
        try:
            sync_shared_person_counter(user_id, target_name, counter_field)
        except Exception:
            log.exception("Не удалось обновить счётчик кадрового действия")
    if briefing_required:
        briefing = ("Поздравляем с назначением/повышением в администрации!\n\nПамятка Staff Logger:\n"
                    "1. Соблюдай правила сервера и регламент администрации.\n"
                    "2. Общайся уважительно и сохраняй доказательства действий.\n"
                    "3. Кадровые действия публикуй в установленном новостном канале.\n"
                    "4. Не передавай доступы и не используй полномочия вне регламента.\n"
                    "5. По вопросам обращайся к руководству администрации.")
        try:
            send_dm(user_id, briefing)
        except Exception as dm_error:
            record_system("WARNING", "Не удалось отправить инструктаж после назначения", str(dm_error))
    news_message_id = ""
    if action in {"add", "promote", "demote"}:
        if action == "promote":
            announcement = (f"⬆️ **Повышение в администрации**\nСотрудник: <@{user_id}>\n"
                            f"Предыдущая должность: **{old_role_name or 'не определена'}**\nНовая должность: **{role_name}**\nОформил: <@{actor_id}>.")
        elif action == "demote":
            announcement = (f"⬇️ **Понижение в администрации**\nСотрудник: <@{user_id}>\n"
                            f"Предыдущая должность: **{old_role_name or 'не определена'}**\nНовая должность: **{role_name}**\nОформил: <@{actor_id}>.")
        else:
            announcement = f"🎉 **Назначение в администрацию**\nСотрудник: <@{user_id}>\nДолжность: **{role_name}**\nНазначил: <@{actor_id}>."
        try:
            news_message_id = post_news(announcement)
        except Exception as news_error:
            record_system("ERROR", "Не удалось опубликовать новость о назначении/повышении", f"target={user_id}; role={role_id}; actor={actor_id}; error={news_error}")
    record_system("INFO", "Изменение роли Discord", f"{action}; target={user_id}; role={role_id} ({role_name}); by={actor_id}; news={news_message_id}")


@app.post("/api/staff/<user_id>/roles")
def api_staff_change_role(user_id: str):
    identity, error = require_csrf_and_login()
    if error:
        return error
    if not identity["can_manage_staff"]:
        return jsonify({"error": "У тебя нет прав управлять ролями."}), 403
    data = request.get_json(silent=True) or {}
    try:
        role_id = int(data.get("role_id", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "Некорректный ID роли."}), 400
    action = str(data.get("action", "add"))
    if action not in {"add", "remove", "promote", "demote"}:
        return jsonify({"error": "Неизвестное действие с ролью."}), 400
    try:
        member = get_cached_member_for_action(user_id)
        target_roles = get_role_ids(member)
        old_admin_roles = target_roles & PUNISHABLE_ROLE_IDS
        old_level = highest_role_level(old_admin_roles)
        if user_id == identity["id"] and action == "remove":
            return jsonify({"error": "Нельзя снимать роли самому себе."}), 400
        manageable, denial = can_manage_staff(identity["roles"], target_roles)
        if not manageable:
            return jsonify({"error": denial}), 403
        role_map = get_guild_role_map()
        old_top_role_id = max(old_admin_roles, key=lambda rid: ROLE_HIERARCHY.get(rid, 0)) if old_admin_roles else None
        old_role_name = role_map.get(old_top_role_id, {}).get("name", "") if old_top_role_id else ""
        if role_id not in role_map:
            return jsonify({"error": "Роль не найдена на сервере."}), 404
        if action in {"add", "promote", "demote"}:
            allowed, denial = can_assign_role(identity["roles"], role_id)
            if not allowed:
                return jsonify({"error": denial}), 403
            if role_id in target_roles:
                return jsonify({"error": "У пользователя уже есть эта роль."}), 409
            current_admin_roles = target_roles & PUNISHABLE_ROLE_IDS
            if action == "add" and current_admin_roles:
                return jsonify({"error": "У пользователя уже есть административная должность. Используй повышение."}), 409
            if action in {"promote", "demote"}:
                if not current_admin_roles:
                    return jsonify({"error": "Участник ещё не состоит в администрации."}), 409
                current_level = highest_role_level(current_admin_roles)
                next_level = ROLE_HIERARCHY.get(role_id, 0)
                if action == "promote" and current_level >= next_level:
                    return jsonify({"error": "Повышение должно вести на должность выше текущей, но ниже твоей."}), 403
                if action == "demote" and (next_level <= 0 or current_level <= next_level):
                    return jsonify({"error": "Понижение должно вести на должность ниже текущей."}), 403
                target_roles.difference_update(current_admin_roles)
            target_roles.add(role_id)
        else:
            if role_id not in target_roles:
                return jsonify({"error": "У пользователя нет этой роли."}), 409
            if TECH_DEVELOPER_ROLE_ID in target_roles and TECH_DEVELOPER_ROLE_ID != role_id and TECH_DEVELOPER_ROLE_ID not in identity["roles"]:
                return jsonify({"error": "Нельзя менять роли техразработчика."}), 403
            if TESTER_ROLE_ID in target_roles and TESTER_ROLE_ID != role_id and TECH_DEVELOPER_ROLE_ID not in identity["roles"]:
                return jsonify({"error": "Нельзя менять роли TEST."}), 403
            if TECH_DEVELOPER_ROLE_ID not in identity["roles"] and role_id in {TECH_DEVELOPER_ROLE_ID, TESTER_ROLE_ID}:
                return jsonify({"error": "Эти роли может снимать только техразработчик."}), 403
            target_roles.remove(role_id)

        # This is the actual Discord action. Once it succeeds, everything else can safely run in background.
        update_member_roles(user_id, target_roles)
        update_cached_staff_roles(user_id, target_roles)
        user = member.get("user", {})
        target_name = member.get("nick") or user.get("global_name") or user.get("username") or user_id
        role_name = role_map[role_id]["name"]
        briefing_required = action in {"add", "promote"} and (role_id == APPOINTMENT_ROLE_ID or highest_role_level(target_roles) > old_level)
        _run_site_background(
            "staff-role-change", _finish_site_role_change_background,
            user_id=user_id, target_name=target_name, actor_id=str(identity["id"]),
            actor_name=identity["display_name"], action=action, role_name=role_name,
            role_id=role_id, old_role_name=old_role_name, briefing_required=briefing_required,
            removed_role=role_id in REMOVE_ROLE_IDS,
        )
        result_message = f"Повышение до должности «{role_name}» выполнено." if action == "promote" else (f"Понижение до должности «{role_name}» выполнено." if action == "demote" else (f"Роль «{role_name}» назначена." if action == "add" else f"Роль «{role_name}» снята."))
        result_message += " Журнал, статистика, ЛС и новость обновляются в фоне."
        return jsonify({"ok": True, "message": result_message, "roles": role_names(target_roles), "role_ids": sorted(target_roles)})
    except Exception as exc:
        log.exception("Staff role change error")
        return jsonify({"error": str(exc)}), 500


def _finish_site_staff_removal_background(
    *, user_id: str, target_name: str, actor_id: str, actor_name: str,
    removal_reason: str, removed_text: str, blacklist_days: int,
):
    blacklist_note = ""
    if blacklist_days:
        now_blacklist = datetime.now(TZ)
        until_blacklist = now_blacklist + timedelta(days=blacklist_days)
        record_id = secrets.token_hex(8)
        try:
            get_sheets().append(SHEET_BLACKLIST, BLACKLIST_HEADERS, [
                record_id, user_id, target_name, removal_reason, actor_name,
                now_blacklist.strftime("%d.%m.%Y %H:%M:%S"),
                until_blacklist.strftime("%d.%m.%Y %H:%M:%S"), "Активен", "", "", "", str(blacklist_days)
            ])
            blacklist_note = f"\nЧС администрации: {blacklist_days} дней, до {until_blacklist.strftime('%d.%m.%Y %H:%M')}."
        except Exception:
            log.exception("Не удалось добавить сотрудника в ЧС после снятия")
            record_system("ERROR", "Не удалось добавить сотрудника в ЧС после снятия", f"target={user_id}; days={blacklist_days}")
    try:
        add_discord_history(user_id, target_name, f"Снятие административных ролей через сайт. Роли: {removed_text}. Причина: {removal_reason}. Снял: {actor_name}." + blacklist_note)
        add_discord_history(actor_id, actor_name, f"Снял административные роли у {target_name} ({user_id}). Роли: {removed_text}.")
    except Exception:
        log.exception("Не удалось записать историю снятия администрации")
    try:
        now = datetime.now(TZ)
        get_sheets().append_journal([
            now.strftime("%d.%m.%Y"), now.strftime("%H:%M"), target_name, user_id,
            "Снятие администрации", removal_reason, "", "", actor_name, "", "", ""
        ])
        refresh_summary_sheet()
    except Exception as sheet_error:
        record_system("ERROR", "Синхронизация снятия администрации", str(sheet_error))
    try:
        post_news(f"📤 **Снятие с должности**\nАдминистратор: <@{user_id}>\nСнятые роли: {removed_text}\nПричина: {removal_reason}{blacklist_note}\nСнял: <@{actor_id}>")
    except Exception as news_error:
        record_system("ERROR", "Не удалось опубликовать новость о снятии администрации", str(news_error))
    record_system("WARNING", "Сняты административные роли", f"target={user_id}; roles={removed_text}; reason={removal_reason}; by={actor_id}")


@app.post("/api/staff/<user_id>/remove")
def api_staff_remove(user_id: str):
    identity, error = require_csrf_and_login()
    if error:
        return error
    if not identity["can_manage_staff"]:
        return jsonify({"error": "У тебя нет прав снимать административные роли."}), 403
    if not user_id.isdigit() or not (17 <= len(user_id) <= 20):
        return jsonify({"error": "Некорректный Discord ID."}), 400
    if user_id == identity["id"]:
        return jsonify({"error": "Нельзя снять администрацию самому себе."}), 400
    data = request.get_json(silent=True) or {}
    removal_reason = str(data.get("reason", "")).strip()[:1000]
    if not removal_reason:
        return jsonify({"error": "Укажи причину снятия администрации."}), 400
    try:
        blacklist_days = int(data.get("blacklist_days", 0) or 0)
    except (TypeError, ValueError):
        return jsonify({"error": "Некорректный срок ЧС."}), 400
    if blacklist_days < 0 or blacklist_days > 3650:
        return jsonify({"error": "Срок ЧС должен быть от 1 до 3650 дней или 0 без ЧС."}), 400
    try:
        member = get_cached_member_for_action(user_id)
        target_roles = get_role_ids(member)
        allowed, denial = can_manage_staff(identity["roles"], target_roles)
        if not allowed:
            return jsonify({"error": denial}), 403
        roles_to_remove = target_roles & REMOVE_ROLE_IDS
        if not roles_to_remove:
            return jsonify({"error": "У пользователя не найдено управляемых административных ролей."}), 409
        # Discord PATCH returns an error when the bot cannot really remove a role;
        # an additional GET verification would only add another slow round-trip.
        update_member_roles(user_id, target_roles - roles_to_remove)
        updated_roles = target_roles - roles_to_remove
        update_cached_staff_roles(user_id, updated_roles)
        user = member.get("user", {})
        target_name = member.get("nick") or user.get("global_name") or user.get("username") or user_id
        removed = role_names(roles_to_remove)
        removed_text = ", ".join(removed) if removed else ", ".join(map(str, sorted(roles_to_remove)))
        _run_site_background(
            "staff-removal", _finish_site_staff_removal_background,
            user_id=user_id, target_name=target_name, actor_id=str(identity["id"]),
            actor_name=identity["display_name"], removal_reason=removal_reason,
            removed_text=removed_text, blacklist_days=blacklist_days,
        )
        message = f"Административные роли сняты: {removed_text}. Журнал и новость обновляются в фоне."
        if blacklist_days:
            message += f" ЧС на {blacklist_days} дней также оформляется в фоне."
        return jsonify({"ok": True, "message": message})
    except Exception as exc:
        log.exception("Staff removal error")
        return jsonify({"error": str(exc)}), 500


@app.get("/api/blacklist")
def api_blacklist_list():
    identity, error = require_login()
    if error:
        return error
    if identity.get("is_mod"):
        return jsonify({"error": "MOD не имеет доступа к ЧС."}), 403
    try:
        records = get_sheets().get_records(SHEET_BLACKLIST, BLACKLIST_HEADERS)
        now = datetime.now(TZ)
        for record in records:
            if record.get("Статус") != "Активен" or not record.get("Срок до"):
                continue
            try:
                expiry = datetime.strptime(str(record.get("Срок до")), "%d.%m.%Y %H:%M:%S").replace(tzinfo=TZ)
                if expiry < now:
                    get_sheets().update_record(SHEET_BLACKLIST, BLACKLIST_HEADERS, "ID", str(record.get("ID", "")), {"Статус": "Истёк"})
                    record["Статус"] = "Истёк"
            except ValueError:
                continue
        items = [{"id": x.get("ID", ""), "user_id": x.get("Discord ID", ""), "name": x.get("Ник", ""), "reason": x.get("Причина", ""), "until": x.get("Срок до", ""), "status": x.get("Статус", ""), "date": x.get("Дата добавления", "")} for x in records]
        items.reverse()
        return jsonify({"items": items})
    except Exception as exc:
        log.exception("Blacklist list error")
        return jsonify({"error": str(exc)}), 500


@app.post("/api/blacklist")
def api_blacklist_add():
    identity, error = require_csrf_and_login()
    if error:
        return error
    if not identity["can_review"]:
        return jsonify({"error": "Добавлять записи может только техразработчик, OWNER или старший куратор."}), 403
    data = request.get_json(silent=True) or {}
    user_id = str(data.get("user_id", "")).strip()
    reason = str(data.get("reason", "")).strip()[:1500]
    until = str(data.get("until", "")).strip()
    if not user_id.isdigit() or not reason:
        return jsonify({"error": "Укажи корректный Discord ID и причину."}), 400
    if until:
        try:
            datetime.strptime(until, "%d.%m.%Y")
        except ValueError:
            return jsonify({"error": "Срок должен быть в формате ДД.ММ.ГГГГ."}), 400
    try:
        member = get_guild_member(user_id)
        user = member.get("user", {})
        name = member.get("nick") or user.get("global_name") or user.get("username") or user_id
        record_id = secrets.token_hex(6)
        row = [record_id, user_id, name, reason, identity["display_name"], datetime.now(TZ).strftime("%d.%m.%Y %H:%M:%S"), until, "Активен", "", "", ""]
        get_sheets().append(SHEET_BLACKLIST, BLACKLIST_HEADERS, row)
        add_discord_history(user_id, name, f"Добавлен в чёрный список. Причина: {reason}. Срок: {until or 'бессрочно'}.")
        record_system("WARNING", "Добавление в чёрный список", f"target={user_id}; by={identity['id']}; until={until}")
        return jsonify({"ok": True, "id": record_id})
    except Exception as exc:
        log.exception("Blacklist add error")
        return jsonify({"error": str(exc)}), 500


@app.post("/api/blacklist/<record_id>/amnesty")
def api_blacklist_amnesty(record_id: str):
    identity, error = require_csrf_and_login()
    if error:
        return error
    if not identity["can_review"]:
        return jsonify({"error": "Амнистировать может только техразработчик, OWNER или старший куратор."}), 403
    data = request.get_json(silent=True) or {}
    reason = str(data.get("reason", "")).strip()[:1000]
    if not reason:
        return jsonify({"error": "Укажи причину амнистии."}), 400
    try:
        records = get_sheets().get_records(SHEET_BLACKLIST, BLACKLIST_HEADERS)
        record = next((x for x in records if str(x.get("ID", "")) == record_id), None)
        if not record:
            return jsonify({"error": "Запись не найдена."}), 404
        if record.get("Статус") != "Активен":
            return jsonify({"error": "Запись уже закрыта."}), 409
        ok = get_sheets().update_record(SHEET_BLACKLIST, BLACKLIST_HEADERS, "ID", record_id, {
            "Статус": "Амнистирован", "Кто амнистировал": identity["display_name"],
            "Дата амнистии": datetime.now(TZ).strftime("%d.%m.%Y %H:%M:%S"), "Причина амнистии": reason
        })
        if not ok:
            return jsonify({"error": "Не удалось обновить запись."}), 500
        add_discord_history(str(record.get("Discord ID", "")), str(record.get("Ник", "")), f"Амнистирован из чёрного списка. Причина: {reason}.")
        record_system("INFO", "Амнистия из чёрного списка", f"id={record_id}; by={identity['id']}; reason={reason}")
        return jsonify({"ok": True})
    except Exception as exc:
        log.exception("Blacklist amnesty error")
        return jsonify({"error": str(exc)}), 500


@app.get("/api/sheets")
def api_sheets_list():
    identity, error = require_login()
    if error:
        return error
    if identity.get("is_mod"):
        return jsonify({"error": "MOD не имеет доступа к Google Sheets."}), 403
    try:
        sheets = get_sheets()
        titles = [str(ws.title) for ws in sheets.sh.worksheets()]
        # The dashboard reads «Журнал» through /api/sheets/Журнал. Keep the
        # same sheet present in the browser list: legacy hide_sheet entries
        # must not make a working Journal disappear from the Sheets section.
        if SHEET_JOURNAL not in titles:
            sheets.sh.worksheet(SHEET_JOURNAL)  # raise a useful error if it truly does not exist
            titles.insert(0, SHEET_JOURNAL)
        if not identity.get("is_root_tech"):
            try:
                settings = sheets.get_records(SHEET_SETTINGS, SETTINGS_HEADERS)
            except Exception:
                # A missing/delayed visibility-settings sheet must not block
                # the regular Google Sheets browser; the Journal is always shown.
                log.exception("Не удалось прочитать настройки видимости листов; показываю доступные основные листы")
                settings = []
            hidden = {
                str(x.get("Ключ", "")).split(":", 1)[1]
                for x in settings
                if str(x.get("Ключ", "")).startswith("hide_sheet:") and x.get("Значение") == "1"
            }
            hidden |= {
                name for name in (SHEET_ACCOUNTS, SHEET_PASSWORD_REQUESTS, SHEET_SETTINGS, SHEET_SESSIONS, "Системные логи")
                if not any(x.get("Ключ") == "hide_sheet:" + name and x.get("Значение") == "0" for x in settings)
            }
            titles = [title for title in titles if title not in hidden or title == SHEET_JOURNAL]
        # Put the Journal first so the same data visible on the dashboard is
        # immediately available when the Google Sheets tab opens.
        titles = [SHEET_JOURNAL] + [title for title in titles if title != SHEET_JOURNAL]
        return jsonify({"items": titles})
    except Exception as exc:
        log.exception("Sheets list error")
        return jsonify({"error": str(exc)}), 500


@app.get("/api/sheets/<path:title>")
def api_sheet_content(title: str):
    identity, error = require_login()
    if error:
        return error
    if identity.get("is_mod"):
        return jsonify({"error": "MOD не имеет доступа к Google Sheets."}), 403
    if not identity.get("is_root_tech") and title != SHEET_JOURNAL:
        settings = get_sheets().get_records(SHEET_SETTINGS, SETTINGS_HEADERS)
        hidden = {str(x.get("Ключ", "")).split(":", 1)[1] for x in settings if str(x.get("Ключ", "")).startswith("hide_sheet:") and x.get("Значение") == "1"}
        hidden |= {name for name in (SHEET_ACCOUNTS, SHEET_PASSWORD_REQUESTS, SHEET_SETTINGS, SHEET_SESSIONS, "Системные логи") if not any(x.get("Ключ") == "hide_sheet:" + name and x.get("Значение") == "0" for x in settings)}
        if title in hidden:
            return jsonify({"error": "Этот лист скрыт техразработчиком."}), 403
    try:
        values = get_sheets().get_values(title)
        if not values:
            return jsonify({"headers": [], "rows": [], "truncated": False})
        headers = values[0]
        body = values[1:]
        truncated = len(body) > 200
        if truncated:
            body = body[-200:]
        width = len(headers)
        body = [row + [""] * max(0, width - len(row)) for row in body]
        return jsonify({"headers": headers, "rows": body, "truncated": truncated})
    except Exception as exc:
        log.exception("Sheet read error")
        return jsonify({"error": str(exc)}), 500


def sync_shared_person_counter(user_id: str, name: str, field: str) -> None:
    people_headers = ["discord_id", "name", "messages", "mutes_given", "warns_given", "reprimands_given", "verbal_given", "promotions", "demotions", "appointments", "removals", "active_warns", "active_reprimands", "joined_at", "last_activity", "position"]
    if field not in {"warns_given", "reprimands_given", "verbal_given", "active_warns", "active_reprimands", "promotions", "demotions", "appointments", "removals", "messages"}:
        return
    sheets = get_sheets()
    people = sheets.get_records("Участники", people_headers)
    row = next((item for item in people if str(item.get("discord_id", "")) == str(user_id)), None)
    if row:
        sheets.update_record("Участники", people_headers, "discord_id", user_id, {"name": name, field: int(row.get(field, 0) or 0) + 1})
    else:
        values = {key: "" for key in people_headers}
        values.update({"discord_id": str(user_id), "name": name, "messages": "0", field: "1"})
        sheets.append("Участники", people_headers, [values[key] for key in people_headers])

    bot_column = {
        "messages": "Сообщения", "mutes_given": "Муты выдал",
        "warns_given": "Предупреждения выдал", "reprimands_given": "Выговоры выдал",
        "promotions": "Повышения", "demotions": "Понижения",
        "appointments": "Назначения", "removals": "Снятия",
    }.get(field)
    if bot_column:
        bot_headers = ["Имя / тег", "Discord ID", "Текущая должность", "Сообщения", "Муты выдал", "Предупреждения выдал", "Выговоры выдал", "Повышения", "Понижения", "Назначения", "Снятия", "Дата вступления", "Последняя активность"]
        bot_records = sheets.get_records("Статистика администрации", bot_headers)
        bot_row = next((item for item in bot_records if str(item.get("Discord ID", "")) == str(user_id)), None)
        if bot_row:
            try:
                current_value = int(str(bot_row.get(bot_column, "0") or "0"))
            except ValueError:
                current_value = 0
            sheets.update_record("Статистика администрации", bot_headers, "Discord ID", user_id, {bot_column: current_value + 1, "Имя / тег": name})


def active_penalty_snapshot(target_id: str) -> list[dict]:
    """Return a merged in-memory/local snapshot; never wait for Google Sheets in an API action."""
    target_id = str(target_id)
    with db_connect() as db:
        local_rows = db.execute(
            "SELECT id,target_id,kind,reason,issuer_id,issued_at,expires_at,active,source_message_id "
            "FROM penalties WHERE target_id=? AND active=1 ORDER BY issued_at,id",
            (target_id,),
        ).fetchall()
    items = []
    for row in local_rows:
        item = dict(row)
        item["db_id"] = int(item["id"])
        item["sheet_id"] = ""
        items.append(item)

    with _shared_penalty_cache_lock:
        cached_rows = [dict(x) for x in _shared_penalty_cache.get("rows", [])]
        cache_loaded = bool(_shared_penalty_cache.get("loaded"))
        recent_change = time.monotonic() - _penalty_recent_mutations.get(target_id, 0.0) < 60

    matched_sheet_ids = set()
    for item in list(items):
        key = (
            str(item.get("kind", "")), str(item.get("issued_at", "")),
            str(item.get("reason", "")), str(item.get("issuer_id", "")),
        )
        mirrored = next((row for row in cached_rows if
            str(row.get("target_id", "")) == target_id and
            (str(row.get("kind", "")), str(row.get("issued_at", "")),
             str(row.get("reason", "")), str(row.get("issuer_id", ""))) == key), None)
        if mirrored:
            item["sheet_id"] = str(mirrored.get("id", ""))
            matched_sheet_ids.add(str(mirrored.get("id", "")))
            sheet_active = str(mirrored.get("active", "0")).strip().lower() in {"1", "true", "да", "yes"}
            # A recent local decision is authoritative until its background Sheets write completes.
            if not sheet_active and not recent_change:
                items.remove(item)
                with db_connect() as db:
                    db.execute("UPDATE penalties SET active=0 WHERE id=?", (item["db_id"],))

    # Include sheet-only active rows from the last completed background refresh.
    if cache_loaded and not recent_change:
        for row in cached_rows:
            if str(row.get("target_id", "")) != target_id:
                continue
            sheet_id = str(row.get("id", ""))
            if sheet_id in matched_sheet_ids:
                continue
            if str(row.get("active", "0")).strip().lower() not in {"1", "true", "да", "yes"}:
                continue
            items.append({
                "id": sheet_id, "db_id": None, "sheet_id": sheet_id,
                "target_id": target_id, "kind": str(row.get("kind", "")),
                "reason": str(row.get("reason", "")), "issuer_id": str(row.get("issuer_id", "")),
                "issued_at": str(row.get("issued_at", "")), "expires_at": str(row.get("expires_at", "")),
                "active": 1, "source_message_id": str(row.get("source_message_id", "")),
            })
    items.sort(key=lambda x: (str(x.get("issued_at", "")), str(x.get("id", ""))))
    return items


def refresh_shared_penalty_cache() -> None:
    """Refresh Google Sheets and local SQLite copies in a background worker."""
    rows = get_sheets().get_records("Наказания", _SHARED_PENALTY_HEADERS, force_refresh=True)
    now_mono = time.monotonic()
    with _shared_penalty_cache_lock:
        _shared_penalty_cache.update({"at": now_mono, "rows": [dict(x) for x in rows], "loaded": True})
        recent_targets = {uid for uid, stamp in _penalty_recent_mutations.items() if now_mono - stamp < 60}
    target_counts = {}
    with db_connect() as db:
        for row in rows:
            target_id = str(row.get("target_id", "")).strip()
            kind = str(row.get("kind", "")).strip()
            issued = str(row.get("issued_at", "")).strip()
            if not target_id or kind not in {"warn", "reprimand"} or not issued or target_id in recent_targets:
                continue
            active = 1 if str(row.get("active", "1")).strip().lower() in {"1", "true", "да", "yes"} else 0
            target_counts.setdefault(target_id, {"warn": 0, "reprimand": 0})
            natural = (target_id, kind, str(row.get("reason", "")), issued)
            existing = db.execute(
                "SELECT id FROM penalties WHERE target_id=? AND kind=? AND reason=? AND issued_at=?",
                natural,
            ).fetchone()
            if existing:
                db.execute(
                    "UPDATE penalties SET active=?,expires_at=?,issuer_id=?,source_message_id=? WHERE id=?",
                    (active, str(row.get("expires_at", "")), str(row.get("issuer_id", "")),
                     str(row.get("source_message_id", "")), int(existing["id"])),
                )
            else:
                raw_id = str(row.get("id", ""))
                try:
                    db.execute(
                        "INSERT INTO penalties(id,target_id,kind,reason,issuer_id,issued_at,expires_at,active,source_message_id) VALUES(?,?,?,?,?,?,?,?,?)",
                        (int(raw_id), target_id, kind, str(row.get("reason", "")), str(row.get("issuer_id", "")), issued,
                         str(row.get("expires_at", "")), active, str(row.get("source_message_id", ""))),
                    )
                except (ValueError, sqlite3.IntegrityError):
                    db.execute(
                        "INSERT INTO penalties(target_id,kind,reason,issuer_id,issued_at,expires_at,active,source_message_id) VALUES(?,?,?,?,?,?,?,?)",
                        (target_id, kind, str(row.get("reason", "")), str(row.get("issuer_id", "")), issued,
                         str(row.get("expires_at", "")), active, str(row.get("source_message_id", ""))),
                    )
            if active:
                target_counts[target_id][kind] += 1
        for target_id, counts in target_counts.items():
            if target_id in recent_targets:
                continue
            db.execute(
                "INSERT OR IGNORE INTO people(user_id,name) VALUES(?,?)", (target_id, target_id)
            )
            db.execute(
                "UPDATE people SET active_warns=?,active_reprimands=? WHERE user_id=?",
                (counts["warn"], counts["reprimand"], target_id),
            )


def _penalty_cache_worker() -> None:
    while True:
        try:
            refresh_shared_penalty_cache()
        except Exception:
            log.warning("Не удалось обновить фоновый кеш наказаний из Google Sheets", exc_info=True)
        time.sleep(15)


def start_penalty_cache_worker() -> None:
    global _penalty_cache_worker_started
    if _penalty_cache_worker_started:
        return
    _penalty_cache_worker_started = True
    threading.Thread(target=_penalty_cache_worker, name="staff-logger-penalty-cache", daemon=True).start()


def set_shared_active_penalty_counts(target_id: str, target_name: str, warns: int, reprimands: int) -> None:
    """After a conversion, store the exact active totals rather than incrementing stale counters."""
    headers = ["discord_id", "name", "messages", "mutes_given", "warns_given", "reprimands_given", "verbal_given", "promotions", "demotions", "appointments", "removals", "active_warns", "active_reprimands", "joined_at", "last_activity", "position"]
    sheets = get_sheets()
    records = sheets.get_records("Участники", headers)
    row = next((item for item in records if str(item.get("discord_id", "")) == str(target_id)), None)
    if row:
        sheets.update_record("Участники", headers, "discord_id", target_id, {
            "name": target_name, "active_warns": max(0, int(warns)), "active_reprimands": max(0, int(reprimands)),
        })
    else:
        values = {key: "" for key in headers}
        values.update({"discord_id": str(target_id), "name": target_name, "messages": "0",
                       "active_warns": str(max(0, int(warns))), "active_reprimands": str(max(0, int(reprimands)))})
        sheets.append("Участники", headers, [values[key] for key in headers])


def sync_shared_penalty(target_id: str, target_name: str, actor_id: str, actor_name: str, kind: str,
                        reason: str, penalty_id: str, issued_at: datetime, expires_at: datetime | None) -> None:
    """Write website-issued penalties into the same Google Sheets schema used by the bot."""
    sheets = get_sheets()
    penalty_headers = ["id", "target_id", "kind", "reason", "issuer_id", "issued_at", "expires_at", "active", "source_message_id"]
    sheets.append("Наказания", penalty_headers, [
        str(penalty_id), str(target_id), kind, reason, str(actor_id), issued_at.isoformat(),
        expires_at.isoformat() if expires_at else "", "1", ""
    ])
    sync_shared_person_counter(target_id, target_name, "active_warns" if kind == "warn" else "active_reprimands")
    sync_shared_person_counter(actor_id, actor_name, "warns_given" if kind == "warn" else "reprimands_given")


def get_cached_member_for_action(user_id: str) -> dict:
    key = str(user_id)
    now_mono = time.monotonic()
    with _member_cache_lock:
        cached = _member_cache.get(key)
        if cached and now_mono - cached[0] < _MEMBER_CACHE_TTL:
            return dict(cached[1])
    # The staff list already contains server member roles. Reuse it instead of
    # performing another Discord REST round-trip immediately after a click.
    try:
        with _all_members_lock:
            all_fresh = bool(_all_members_cache["items"] and now_mono - _all_members_cache["at"] < 120)
            cached_items = [dict(x) for x in _all_members_cache["items"]] if all_fresh else []
        with _admin_members_lock:
            admin_fresh = bool(_admin_members_cache["items"] and now_mono - _admin_members_cache["at"] < 120)
            if not cached_items and admin_fresh:
                cached_items = [dict(x) for x in _admin_members_cache["items"]]
        found = next((item for item in cached_items if str(item.get("id", "")) == key), None)
        if found:
            raw_user = found.get("user") or {
                "id": key,
                "username": found.get("username", ""),
                "global_name": found.get("name", ""),
                "avatar": found.get("avatar", ""),
            }
            member = {
                "user": raw_user,
                "nick": found.get("name") or found.get("nick") or "",
                "roles": [str(x) for x in (found.get("role_ids") or found.get("roles_ids") or [])],
            }
            with _member_cache_lock:
                _member_cache[key] = (now_mono, dict(member))
            return member
    except Exception:
        log.debug("Member cache miss for punishment target %s", key, exc_info=True)
    return get_guild_member(key)


def _run_site_background(name: str, callback, *args, **kwargs) -> None:
    def runner():
        try:
            callback(*args, **kwargs)
        except Exception:
            log.exception("Фоновая задача Staff Logger завершилась ошибкой: %s", name)
            try:
                record_system("ERROR", f"Фоновая задача: {name}", "Подробности находятся в журнале веб-сервера.")
            except Exception:
                log.exception("Не удалось записать ошибку фоновой задачи: %s", name)
    threading.Thread(target=runner, name=f"staff-logger-{name}", daemon=True).start()


def _finish_site_punishment_background(
    *, target_id: str, target_name: str, actor_id: str, actor_name: str,
    created_penalties: list[dict], deactivated_sheet_ids: list[str],
    active_warns: int, active_reprimands: int, journal_entries: list[tuple[str, str, str]],
    history_entries: list[str], quiet: bool, is_third: bool, roles_to_remove: set[int],
    original_target_roles: set[int],
):
    """Finish Discord actions first; mirror to Google Sheets afterwards.

    The API has already committed the punishment in SQLite. Role removal, DM and
    news are therefore not held up by slow Google Sheets requests.
    """
    removed_ok = False
    if is_third:
        try:
            if not roles_to_remove:
                raise RuntimeError("У сотрудника не найдено ни одной роли администратора из REMOVE_ROLE_IDS.")
            # Refresh live roles in the background so a stale web cache cannot overwrite
            # a role granted after the punishment form was opened.
            live_member = get_guild_member(target_id, force=True)
            live_roles = get_role_ids(live_member)
            live_admin_roles = live_roles & REMOVE_ROLE_IDS
            if not live_admin_roles:
                raise RuntimeError("В Discord не найдено действующих ролей администратора для снятия.")
            remaining_roles = live_roles - live_admin_roles
            update_member_roles(target_id, remaining_roles)
            removed_ok = True
            update_cached_staff_roles(target_id, remaining_roles)
        except Exception as removal_error:
            log.exception("Не удалось снять администратора за 3/3 выговоров")
            try:
                record_system("ERROR", "Не удалось снять администратора за 3/3 выговоров", str(removal_error))
            except Exception:
                log.exception("Не удалось записать ошибку снятия за 3/3")

    dm_text = "Тебе выдано наказание: " + (journal_entries[0][0] if journal_entries else "наказание Staff Logger") + "."
    if any("за 2 предупреждения" in entry.lower() for entry in history_entries):
        dm_text += " Два действующих предупреждения преобразованы в один выговор."
    if is_third:
        dm_text += (" Достигнуто 3/3 выговоров. Ты снят с поста администратора."
                    if removed_ok else " Достигнуто 3/3 выговоров, но автоматическое снятие ролей не удалось. Обратитесь к руководству.")
    try:
        send_dm(target_id, dm_text)
    except Exception as dm_error:
        try:
            record_system("WARNING", "Не удалось отправить ЛС о наказании", str(dm_error))
        except Exception:
            log.exception("Не удалось записать ошибку отправки ЛС")

    if (not quiet or is_third) and (not is_third or removed_ok):
        if is_third:
            announcement = f"⛔ <@{target_id}> снят с поста администратора за **3/3 выговоров**."
        elif any("за 2 предупреждения" in action.lower() for action, _reason, _pid in journal_entries):
            auto = next((reason for action, reason, _pid in journal_entries if "за 2 предупреждения" in action.lower()), "")
            announcement = f"📋 **Автоматический выговор за 2 предупреждения**\nКому: <@{target_id}>\nВыдал: <@{actor_id}>\nПричина: {auto}"
        else:
            action, reason, _pid = journal_entries[0]
            announcement = f"📋 **{action}**\nКому: <@{target_id}>\nВыдал: <@{actor_id}>\nПричина: {reason}"
        try:
            post_news(announcement)
        except Exception as news_error:
            try:
                record_system("ERROR", "Не удалось опубликовать новость о наказании", str(news_error))
            except Exception:
                log.exception("Не удалось записать ошибку публикации новости")

    # Google Sheets is the shared long-term record; complete it after the
    # user-facing Discord actions. Failures are logged without undoing 3/3.
    try:
        sheets = get_sheets()
        penalty_headers = ["id", "target_id", "kind", "reason", "issuer_id", "issued_at", "expires_at", "active", "source_message_id"]
        for item in created_penalties:
            issued = datetime.fromisoformat(item["issued_at"])
            expires = datetime.fromisoformat(item["expires_at"]) if item.get("expires_at") else None
            sync_shared_penalty(
                target_id, target_name, actor_id, actor_name, item["kind"], item["reason"],
                str(item["id"]), issued, expires,
            )
        for shared_id in dict.fromkeys(str(x) for x in deactivated_sheet_ids if str(x)):
            sheets.update_record("Наказания", penalty_headers, "id", shared_id, {"active": "0"})
        set_shared_active_penalty_counts(target_id, target_name, active_warns, active_reprimands)
        for action, reason, penalty_id in journal_entries:
            write_journal_row(target_id, target_name, actor_name, action, reason, str(penalty_id))
        refresh_active_sheet()
        upsert_admin_stat(target_id)
        upsert_admin_stat(actor_id)
        for entry in history_entries:
            add_discord_history(target_id, target_name, entry)
        if is_third and removed_ok:
            add_discord_history(target_id, target_name, "Снят с поста администратора за 3/3 действующих выговоров.")
            sync_shared_person_counter(actor_id, actor_name, "removals")
    except Exception as sheet_error:
        log.exception("Не удалось синхронизировать наказание с Google Sheets")
        try:
            record_system("ERROR", "Ошибка фоновой синхронизации наказания", str(sheet_error))
        except Exception:
            log.exception("Не удалось записать ошибку синхронизации наказания")

    try:
        record_system(
            "INFO", "Наказание через сайт",
            f"target={target_id}; actor={actor_id}; created={len(created_penalties)}; 3/3={is_third}; roles_removed={removed_ok}",
        )
    except Exception:
        log.exception("Не удалось записать системный лог о наказании")


@app.post("/api/punish")
def api_punish():
    identity, error = require_csrf_and_login()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    target_id = str(data.get("target_id", "")).strip()
    kind = str(data.get("kind", "")).strip()
    reason = str(data.get("reason", "")).strip()[:1000]
    if not target_id.isdigit() or not reason:
        return jsonify({"error": "Выбери сотрудника и укажи причину."}), 400
    if kind not in {"warn", "reprimand", "verbal"}:
        return jsonify({"error": "Неверный тип наказания."}), 400
    try:
        target_member = get_cached_member_for_action(target_id)
        target_roles = get_role_ids(target_member)
        if not target_roles & PUNISHABLE_ROLE_IDS:
            return jsonify({"error": "В списке наказаний можно выбирать только действующих администраторов."}), 400
        if identity["is_tech"] and str(identity["id"]) != str(target_id):
            allowed, denial = True, ""
        else:
            allowed, denial = can_punish_roles(identity["id"], identity["roles"], target_id, target_roles)
        if not allowed:
            return jsonify({"error": denial}), 403

        user = target_member.get("user", {})
        target_name = target_member.get("nick") or user.get("global_name") or user.get("username") or target_id
        actor_name = identity["display_name"]
        actor_id = str(identity["id"])
        now = datetime.now(TZ)
        timestamp = now.strftime("%d.%m.%Y %H:%M:%S")
        quiet = bool(data.get("quiet", False))

        if kind == "verbal":
            with db_connect() as db:
                cursor = db.execute(
                    "INSERT INTO verbal_warnings(target_id,target_name,issuer_id,issuer_name,reason,created_at,source) VALUES(?,?,?,?,?,?,?)",
                    (target_id, target_name, actor_id, actor_name, reason, now.isoformat(), "website"),
                )
                verbal_id = int(cursor.lastrowid)
            def finish_verbal():
                try:
                    get_sheets().append_verbal([str(verbal_id), target_id, target_name, actor_name, actor_id, reason, timestamp, "Сайт"])
                    sync_shared_person_counter(actor_id, actor_name, "verbal_given")
                except Exception as sheet_error:
                    record_system("ERROR", "Не удалось записать устное предупреждение в таблицу", str(sheet_error))
                for uid, name, entry in (
                    (target_id, target_name, f"Получено устное предупреждение №{verbal_id}. Причина: {reason}. Выдал: {actor_name}"),
                    (actor_id, actor_name, f"Выдал устное предупреждение №{verbal_id} для {target_name} ({target_id}). Причина: {reason}"),
                ):
                    add_discord_history(uid, name, entry)
                try:
                    send_dm(target_id, f"Тебе выдано устное предупреждение. Причина: {reason}")
                except Exception as dm_error:
                    record_system("WARNING", "Не удалось отправить ЛС об устном предупреждении", str(dm_error))
                if not quiet:
                    try:
                        post_news(f"🔔 **Устное предупреждение**\nКому: <@{target_id}>\nВыдал: <@{actor_id}>\nПричина: {reason}")
                    except Exception as news_error:
                        record_system("ERROR", "Не удалось опубликовать устное предупреждение", str(news_error))
            _run_site_background("verbal-punishment", finish_verbal)
            return jsonify({"ok": True, "message": "Устное предупреждение сохранено. Уведомления отправляются в фоне.", "id": str(verbal_id)})

        active = active_penalty_snapshot(target_id)
        active_warns_rows = [item for item in active if item.get("kind") == "warn"]
        active_reprimand_rows = [item for item in active if item.get("kind") == "reprimand"]
        future_conversion_count = (len(active_warns_rows) + 1) // 2 if kind == "warn" else 0
        future_reprimand_count = len(active_reprimand_rows) + (future_conversion_count if kind == "warn" else 1)
        third_required = future_reprimand_count >= 3
        if third_required and not bool(data.get("confirm_third")):
            return jsonify({
                "error": f"После этого действия будет {future_reprimand_count}/3 выговоров. Сотрудник будет снят с поста администратора. Вы точно уверены?",
                "confirm_required": True,
                "active_reprimands": len(active_reprimand_rows),
                "warnings_to_convert": future_conversion_count,
            }), 409

        created_penalties: list[dict] = []
        deactivated_sheet_ids: list[str] = []
        journal_entries: list[tuple[str, str, str]] = []
        history_entries: list[str] = []
        db_actions: list[tuple[str, str, int]] = []
        expiry_days = 1 if kind == "warn" else 3
        expires = now + timedelta(days=expiry_days)
        primary_action = "Выдано предупреждение" if kind == "warn" else "Выдан выговор"

        with db_connect() as db:
            db.execute("INSERT OR IGNORE INTO people(user_id,name) VALUES(?,?)", (target_id, target_name))
            db.execute("UPDATE people SET name=? WHERE user_id=?", (target_name, target_id))
            cursor = db.execute(
                "INSERT INTO penalties(target_id,kind,reason,issuer_id,issued_at,expires_at,active,source_message_id) VALUES(?,?,?,?,?,?,1,'')",
                (target_id, kind, reason, actor_id, now.isoformat(), expires.isoformat()),
            )
            primary_id = int(cursor.lastrowid)
            created_penalties.append({
                "id": str(primary_id), "kind": kind, "reason": reason,
                "issued_at": now.isoformat(), "expires_at": expires.isoformat(),
            })
            journal_entries.append((primary_action, reason, str(primary_id)))
            db_actions.append((primary_action, reason, primary_id))
            history_entries.append(f"{primary_action} №{primary_id}. Причина: {reason}. Выдал: {actor_name}")

            selected_warnings = []
            if kind == "warn":
                all_warnings = active_warns_rows + [{
                    "id": str(primary_id), "db_id": primary_id, "sheet_id": "",
                    "kind": "warn", "reason": reason, "issuer_id": actor_id,
                    "issued_at": now.isoformat(), "expires_at": expires.isoformat(),
                }]
                all_warnings.sort(key=lambda x: (str(x.get("issued_at", "")), str(x.get("id", ""))))
                conversion_count = len(all_warnings) // 2
                selected_warnings = all_warnings[:conversion_count * 2]
                for warning in selected_warnings:
                    db_id = warning.get("db_id")
                    if db_id is not None:
                        db.execute("UPDATE penalties SET active=0 WHERE id=? AND target_id=?", (int(db_id), target_id))
                    shared_id = warning.get("sheet_id") or (str(primary_id) if str(warning.get("id")) == str(primary_id) else "")
                    if shared_id:
                        deactivated_sheet_ids.append(str(shared_id))
                for index in range(conversion_count):
                    first, second = selected_warnings[index * 2:index * 2 + 2]
                    combined_reason = "Автоматический выговор за 2 предупреждения. " + reason
                    reprimand_expires = now + timedelta(days=3)
                    cursor = db.execute(
                        "INSERT INTO penalties(target_id,kind,reason,issuer_id,issued_at,expires_at,active,source_message_id) VALUES(?,?,?,?,?,?,1,'')",
                        (target_id, "reprimand", combined_reason, actor_id, now.isoformat(), reprimand_expires.isoformat()),
                    )
                    auto_id = int(cursor.lastrowid)
                    created_penalties.append({
                        "id": str(auto_id), "kind": "reprimand", "reason": combined_reason,
                        "issued_at": now.isoformat(), "expires_at": reprimand_expires.isoformat(),
                    })
                    auto_action = "Выдан выговор за 2 предупреждения"
                    journal_entries.append((auto_action, combined_reason, str(auto_id)))
                    db_actions.append((auto_action, combined_reason, auto_id))
                    history_entries.append(f"Автоматически выдан выговор №{auto_id} за два предупреждения. Причина: {reason}. Выдал: {actor_name}")

            active_warns_after = len(active_warns_rows) + (1 if kind == "warn" else 0) - len(selected_warnings)
            active_reprimands_after = len(active_reprimand_rows) + sum(1 for item in created_penalties if item["kind"] == "reprimand")
            db.execute(
                "UPDATE people SET active_warns=?,active_reprimands=? WHERE user_id=?",
                (max(0, active_warns_after), max(0, active_reprimands_after), target_id),
            )
            db.execute("INSERT OR IGNORE INTO people(user_id,name) VALUES(?,?)", (actor_id, actor_name))
            issuer_warn_delta = 1 if kind == "warn" else 0
            issuer_reprimand_delta = sum(1 for item in created_penalties if item["kind"] == "reprimand")
            if issuer_warn_delta:
                db.execute("UPDATE people SET warns_given=warns_given+1 WHERE user_id=?", (actor_id,))
            if issuer_reprimand_delta:
                db.execute("UPDATE people SET reprimands_given=reprimands_given+? WHERE user_id=?", (issuer_reprimand_delta, actor_id))
            for action, action_reason, penalty_db_id in db_actions:
                db.execute(
                    "INSERT INTO actions(message_id,target_id,actor_id,action,reason,created_at,penalty_id,penalty_mode,reversed) VALUES(?,?,?,?,?,?,?,?,0)",
                    ("", target_id, actor_id, action, action_reason, now.isoformat(), penalty_db_id, "issued"),
                )

        is_third = active_reprimands_after >= 3 and active_reprimands_after > len(active_reprimand_rows)
        with _shared_penalty_cache_lock:
            _penalty_recent_mutations[target_id] = time.monotonic()
        roles_to_remove = target_roles & REMOVE_ROLE_IDS if is_third else set()
        history_entries.insert(0, f"{primary_action} через сайт. Причина: {reason}. Выдал: {actor_name}")
        _run_site_background(
            "punishment-sync", _finish_site_punishment_background,
            target_id=target_id, target_name=target_name, actor_id=actor_id, actor_name=actor_name,
            created_penalties=created_penalties, deactivated_sheet_ids=deactivated_sheet_ids,
            active_warns=max(0, active_warns_after), active_reprimands=max(0, active_reprimands_after),
            journal_entries=journal_entries, history_entries=history_entries, quiet=quiet,
            is_third=is_third, roles_to_remove=roles_to_remove, original_target_roles=target_roles,
        )

        if is_third:
            response_message = "Наказание сохранено. Достигнуто 3/3: снятие ролей, ЛС и новость выполняются в фоне."
        elif any("за 2 предупреждения" in action.lower() for action, _reason, _pid in journal_entries):
            response_message = "Два предупреждения автоматически преобразованы в один выговор. Синхронизация выполняется в фоне."
        else:
            response_message = f"{primary_action} сохранено. Google Sheets и Discord обновляются в фоне."
        return jsonify({"ok": True, "message": response_message, "id": str(primary_id), "active_warns": max(0, active_warns_after), "active_reprimands": max(0, active_reprimands_after)})
    except Exception as exc:
        log.exception("Punishment error")
        return jsonify({"error": str(exc)}), 500


@app.get("/api/security/accounts")
def api_security_accounts_list():
    identity, error = require_login()
    if error:
        return error
    if not identity["is_root_tech"]:
        return jsonify({"error": "Управлять аккаунтами может только главный техразработчик."}), 403
    with db_connect() as db:
        rows = db.execute("SELECT id,username,discord_id,role,enabled FROM website_accounts ORDER BY id").fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["is_current"] = int(row["id"]) == int(identity["account_id"])
        try:
            member = get_guild_member(str(row["discord_id"]))
            role_id, role_label = account_role_for_member(member)
            item["role_id"] = str(role_id) if role_id is not None else None
            item["role"] = role_label
        except Exception:
            log.exception("Could not resolve Discord role for account %s", row["id"])
            item["role_id"] = None
            item["role"] = "Роль не определена"
        items.append(item)
    # Frontend получает список ролей из того же источника, который проверяет PATCH.
    # Это исключает рассинхронизацию статических ID в HTML и настроек сервера.
    role_options = [
        {"id": str(role_id), "name": str(role_name)}
        for role_id, role_name in ACCOUNT_ROLE_OPTIONS.items()
    ]
    return jsonify({"items": items, "role_options": role_options})


@app.post("/api/security/accounts")
def api_security_create_account():
    identity, error = require_csrf_and_login()
    if error:
        return error
    if not identity["is_root_tech"]:
        return jsonify({"error": "Создавать аккаунты может только главный техразработчик."}), 403
    data = request.get_json(silent=True) or {}
    username = str(data.get("username", "")).strip()
    discord_id = str(data.get("discord_id", "")).strip()
    try:
        role_id = int(data.get("role_id", 0))
    except (TypeError, ValueError):
        role_id = 0
    role = ACCOUNT_ROLE_OPTIONS.get(role_id, "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
        return jsonify({"error": "Логин: 3–32 символа, латиница, цифры, точка, дефис или подчёркивание."}), 400
    if not discord_id.isdigit() or not (17 <= len(discord_id) <= 20):
        return jsonify({"error": "Укажи корректный Discord ID (17–20 цифр)."}), 400
    if not role:
        return jsonify({"error": "Выбери одну из семи реальных ролей сервера."}), 400
    password = secrets.token_urlsafe(18)
    try:
        with db_connect() as db:
            db.execute(
                "INSERT INTO website_accounts(username,password_hash,discord_id,created_by,created_at,enabled,role,must_change_password) VALUES(?,?,?,?,?,1,?,1)",
                (username, generate_password_hash(password), discord_id, identity["id"], datetime.now(TZ).isoformat(), role)
            )
        with db_connect() as db:
            created = db.execute("SELECT id FROM website_accounts WHERE username=?", (username,)).fetchone()
        # Выдаём выбранную реальную роль Discord и сохраняем её название в реестре аккаунтов.
        replace_account_discord_role(discord_id, role_id)
        if created:
            sync_account_to_sheets(int(created["id"]))
        record_system("INFO", "Создан аккаунт сайта и назначена роль Discord", f"username={username}; discord={discord_id}; role_id={role_id}; role={role}; by={identity['id']}")
        return jsonify({"ok": True, "username": username, "password": password, "discord_id": discord_id, "role": role, "role_id": role_id})
    except sqlite3.IntegrityError:
        return jsonify({"error": "Такой логин уже существует."}), 409
    except Exception as exc:
        log.exception("Account creation error")
        return jsonify({"error": str(exc)}), 500


@app.post("/api/security/accounts/<int:account_id>/toggle")
def api_security_toggle_account(account_id: int):
    identity, error = require_csrf_and_login()
    if error:
        return error
    if not identity.get("is_root_tech"):
        return jsonify({"error": "Управлять аккаунтами может только главный техразработчик."}), 403
    if account_id == int(identity.get("account_id", 0)):
        return jsonify({"error": "Нельзя отключить собственный главный аккаунт."}), 409
    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled"))
    with db_connect() as db:
        row = db.execute("SELECT id,username,discord_id FROM website_accounts WHERE id=?", (account_id,)).fetchone()
        if not row:
            return jsonify({"error": "Аккаунт не найден."}), 404
        db.execute("UPDATE website_accounts SET enabled=? WHERE id=?", (1 if enabled else 0, account_id))
    try:
        sync_account_to_sheets(account_id)
    except Exception as exc:
        record_system("ERROR", "Не удалось синхронизировать статус аккаунта с Google Sheets", str(exc))
    record_system("INFO", "Изменён статус аккаунта сайта", f"username={row['username']}; enabled={enabled}; by={identity['id']}")
    return jsonify({"ok": True, "enabled": enabled})


@app.route("/api/security/accounts/<int:account_id>", methods=["PATCH", "DELETE"])
def api_security_manage_account(account_id: int):
    identity, error = require_csrf_and_login()
    if error:
        return error
    if not identity["is_root_tech"]:
        return jsonify({"error": "Менять аккаунты может только главный техразработчик."}), 403
    try:
        current_account_id = int(identity.get("account_id", 0))
    except (TypeError, ValueError):
        current_account_id = 0
    if account_id == current_account_id:
        return jsonify({"error": "Нельзя изменить или удалить собственный главный аккаунт."}), 409
    with db_connect() as db:
        account = db.execute("SELECT * FROM website_accounts WHERE id=?", (account_id,)).fetchone()
        if not account:
            return jsonify({"error": "Аккаунт не найден."}), 404
        account_data = dict(account)
        if request.method == "DELETE":
            db.execute("UPDATE website_accounts SET enabled=0 WHERE id=?", (account_id,))
            action = "delete"
            role = ""
        else:
            data = request.get_json(silent=True) or {}
            try:
                role_id = int(data.get("role_id", 0))
            except (TypeError, ValueError):
                role_id = 0
            role = ACCOUNT_ROLE_OPTIONS.get(role_id, "")
            if not role:
                allowed = ", ".join(str(value) for value in ACCOUNT_ROLE_OPTIONS)
                log.warning(
                    "Rejected account role update: account_id=%s, requested_role_id=%r, allowed_role_ids=%s, actor=%s",
                    account_id, data.get("role_id"), allowed, identity.get("id")
                )
                return jsonify({"error": f"Выбрана неизвестная роль Discord (ID: {data.get('role_id')}). Обнови страницу и выбери роль из списка."}), 400
            # Назначение роли в Discord — основное действие; локальная запись только зеркало.
            replace_account_discord_role(str(account_data["discord_id"]), role_id)
            db.execute("UPDATE website_accounts SET role=? WHERE id=?", (role, account_id))
            action = "role"
    # Лог пишется после закрытия транзакции SQLite: иначе второй writer
    # мог ждать блокировку первой транзакции и создание/удаление зависало.
    try:
        sync_account_to_sheets(account_id)
    except Exception as exc:
        record_system("ERROR", "Не удалось синхронизировать аккаунт с Google Sheets", str(exc))
    if action == "delete":
        with db_connect() as db:
            db.execute("DELETE FROM website_accounts WHERE id=?", (account_id,))
        record_system("WARNING", "Удалён аккаунт сайта", f"username={account_data['username']}; discord={account_data['discord_id']}; by={identity['id']}")
        return jsonify({"ok": True, "deleted": True})
    record_system("INFO", "Изменена роль аккаунта Discord", f"username={account_data['username']}; role={role}; by={identity['id']}")
    return jsonify({"ok": True, "role": role, "role_id": role_id})


@app.post("/api/security/password-reset")
def api_password_reset_request():
    identity, error = require_csrf_and_login()
    if error:
        return error
    with db_connect() as db:
        pending = db.execute("SELECT id FROM password_reset_requests WHERE account_id=? AND status='Ожидает'", (identity["account_id"],)).fetchone()
        if pending:
            return jsonify({"error": "Заявка на смену пароля уже ожидает рассмотрения."}), 409
        cur = db.execute("INSERT INTO password_reset_requests(account_id,username,discord_id,created_at,status) VALUES(?,?,?,?, 'Ожидает')",
                         (identity["account_id"], identity["username"], identity["id"], datetime.now(TZ).isoformat()))
        request_id = int(cur.lastrowid)
    try:
        sync_password_request_to_sheets(request_id)
    except Exception as exc:
        record_system("ERROR", "Не удалось записать запрос смены пароля в Google Sheets", str(exc))
        return jsonify({"error": "Не удалось сохранить заявку в Google Sheets. Попробуй позже."}), 503
    record_system("INFO", "Заявка на смену пароля", f"request={request_id}; user={identity['id']}")
    return jsonify({"ok": True, "message": "Заявка отправлена техразработчику."})


@app.get("/api/security/password-requests")
def api_password_requests():
    identity, error = require_login()
    if error:
        return error
    if not identity["is_root_tech"]:
        return jsonify({"error": "Доступ только техразработчику."}), 403
    with db_connect() as db:
        rows = db.execute("SELECT * FROM password_reset_requests ORDER BY id DESC").fetchall()
    return jsonify({"items": [dict(x) for x in rows]})


@app.post("/api/security/password-requests/<int:request_id>/decision")
def api_password_request_decision(request_id: int):
    identity, error = require_csrf_and_login()
    if error:
        return error
    if not identity["is_root_tech"]:
        return jsonify({"error": "Доступ только техразработчику."}), 403
    data = request.get_json(silent=True) or {}
    decision = str(data.get("decision", ""))
    reason = str(data.get("reason", "")).strip()[:1000]
    if decision not in {"approve", "reject"}:
        return jsonify({"error": "Неизвестное решение."}), 400
    with db_connect() as db:
        row = db.execute("SELECT * FROM password_reset_requests WHERE id=?", (request_id,)).fetchone()
        if not row:
            return jsonify({"error": "Заявка не найдена."}), 404
        if row["status"] != "Ожидает":
            return jsonify({"error": "Заявка уже рассмотрена."}), 409
        if decision == "approve":
            new_password = secrets.token_urlsafe(18)
            new_hash = generate_password_hash(new_password)
            db.execute("UPDATE website_accounts SET password_hash=?,must_change_password=1 WHERE id=?", (new_hash, row["account_id"]))
            db.execute("UPDATE password_reset_requests SET status='Одобрена',reviewer_id=?,reviewed_at=? WHERE id=?",
                       (identity["id"], datetime.now(TZ).isoformat(), request_id))
        else:
            if not reason:
                return jsonify({"error": "Укажи причину отказа."}), 400
            new_password = ""
            db.execute("UPDATE password_reset_requests SET status='Отклонена',reviewer_id=?,reviewed_at=?,reason=? WHERE id=?",
                       (identity["id"], datetime.now(TZ).isoformat(), reason, request_id))
    try:
        sync_password_request_to_sheets(request_id)
        if decision == "approve":
            sync_account_to_sheets(int(row["account_id"]))
            send_dm(str(row["discord_id"]), f"Техразработчик одобрил смену пароля. Временный пароль: {new_password}\nПосле входа обязательно задай новый пароль.")
        else:
            send_dm(str(row["discord_id"]), f"Заявка на смену пароля отклонена. Причина: {reason}")
    except Exception as exc:
        record_system("ERROR", "Сбой синхронизации смены пароля", str(exc))
    return jsonify({"ok": True, "status": "Одобрена" if decision == "approve" else "Отклонена"})


@app.post("/api/blacklist/admin")
def api_blacklist_admin_action():
    identity, error = require_csrf_and_login()
    if error:
        return error
    if not identity["can_manage_staff"]:
        return jsonify({"error": "У тебя нет прав управлять ЧС администрации."}), 403
    data = request.get_json(silent=True) or {}
    user_id = str(data.get("user_id", "")).strip()
    reason = str(data.get("reason", "")).strip()[:1000]
    days_raw = str(data.get("days", "7"))
    quiet = bool(data.get("quiet", False))
    if not user_id.isdigit() or not reason:
        return jsonify({"error": "Укажи Discord ID и причину."}), 400
    if days_raw == "custom":
        try:
            days = int(data.get("custom_days", 0))
        except (TypeError, ValueError):
            days = 0
        if not 1 <= days <= 3650:
            return jsonify({"error": "Свой срок должен быть от 1 до 3650 дней."}), 400
    else:
        try: days = int(days_raw)
        except ValueError: days = 0
        if days not in {7, 21}:
            return jsonify({"error": "Допустимый срок: 7, 21 день или свой срок."}), 400
    try:
        member = get_guild_member(user_id)
        roles = get_role_ids(member)
        if not roles & PUNISHABLE_ROLE_IDS:
            return jsonify({"error": "Участник не является администратором."}), 400
        allowed, denial = can_manage_staff(identity["roles"], roles)
        if not allowed:
            return jsonify({"error": denial}), 403
        user = member.get("user", {})
        name = member.get("nick") or user.get("global_name") or user.get("username") or user_id
        now = datetime.now(TZ); until = now + timedelta(days=days)
        record_id = secrets.token_hex(8)
        get_sheets().append(SHEET_BLACKLIST, BLACKLIST_HEADERS, [record_id,user_id,name,reason,identity["display_name"],now.strftime("%d.%m.%Y %H:%M:%S"),until.strftime("%d.%m.%Y %H:%M:%S"),"Активен","","","",str(days)])
        announcement = f"⛔ **ЧС администрации**\nАдминистратор: <@{user_id}>\nСрок: **{days} дней** (до {until.strftime('%d.%m.%Y %H:%M')})\nПричина: {reason}\nВыдал: <@{identity['id']}>\nВсе новые заявки на администрацию будут автоматически отклоняться."
        news_id = ""
        notification = "ЧС сохранён в Google Sheets."
        if quiet:
            notification += " Выдан тихо: новость не публиковалась."
        else:
            try:
                news_id = post_news(announcement)
                notification += " Новость опубликована."
            except Exception as news_error:
                record_system("ERROR", "Не удалось опубликовать выдачу ЧС", str(news_error))
                notification += " Не удалось опубликовать новость — проверь канал и права бота."
        try:
            send_dm(user_id, f"Тебе выдан ЧС администрации на {days} дней. Причина: {reason}. До: {until.strftime('%d.%m.%Y %H:%M')}.")
        except Exception as dm_error:
            record_system("WARNING", "Не удалось отправить ЛС о ЧС", str(dm_error))
            notification += " Не удалось отправить ЛС."
        add_discord_history(user_id, name, f"Внесён в ЧС администрации на {days} дней. Причина: {reason}.")
        return jsonify({"ok": True, "until": until.isoformat(), "news_id": news_id, "message": notification})
    except Exception as exc:
        log.exception("Admin blacklist action failed")
        return jsonify({"error": str(exc)}), 500


@app.get("/api/penalties/active")
def api_active_penalties():
    identity, error = require_login()
    if error:
        return error
    if not identity.get("can_punish"):
        return jsonify({"error": "Нет прав просматривать и снимать наказания."}), 403
    try:
        with db_connect() as db:
            rows = db.execute(
                "SELECT p.*,COALESCE(pe.name,p.target_id) AS target_name "
                "FROM penalties p LEFT JOIN people pe ON pe.user_id=p.target_id "
                "WHERE p.active=1 ORDER BY p.issued_at DESC,p.id DESC"
            ).fetchall()
            issuers = db.execute("SELECT user_id,name FROM people").fetchall()
        issuer_names = {str(row["user_id"]): str(row["name"] or row["user_id"]) for row in issuers}
        kind_labels = {"warn": "Предупреждение", "reprimand": "Выговор"}
        items = []
        for row in rows:
            item = dict(row)
            item["name"] = item.get("target_name") or item.get("target_id", "")
            item["issuer_name"] = issuer_names.get(str(item.get("issuer_id", "")), str(item.get("issuer_id", "—")) or "—")
            item["kind_label"] = kind_labels.get(str(item.get("kind", "")), str(item.get("kind", "")))
            items.append(item)
        return jsonify({"items": items, "cached": True})
    except Exception as exc:
        log.exception("Active penalties list error")
        return jsonify({"error": str(exc)}), 500


def _finish_site_penalty_removal_background(
    *, target_id: str, target_name: str, actor_id: str, actor_name: str,
    penalty_id: str, kind: str, reason: str, quiet: bool,
    active_warns: int, active_reprimands: int, issued_at: str,
):
    headers = _SHARED_PENALTY_HEADERS
    try:
        rows = get_sheets().get_records("Наказания", headers, force_refresh=True)
        shared_row = next((row for row in rows if
            str(row.get("id", "")) == str(penalty_id) and str(row.get("target_id", "")) == str(target_id)), None)
        if shared_row:
            get_sheets().update_record("Наказания", headers, "id", str(penalty_id), {"active": "0"})
        else:
            # If the shared ID differs from the local SQLite ID, reconcile by stable row fields.
            shared_row = next((row for row in rows if
                str(row.get("target_id", "")) == str(target_id) and
                str(row.get("kind", "")) == str(kind) and
                str(row.get("issued_at", "")) == str(issued_at) and
                str(row.get("active", "0")).strip().lower() in {"1", "true", "да", "yes"}), None)
            if shared_row:
                get_sheets().update_record("Наказания", headers, "id", str(shared_row.get("id", "")), {"active": "0"})
        set_shared_active_penalty_counts(target_id, target_name, active_warns, active_reprimands)
        now = datetime.now(TZ)
        write_journal_row(target_id, target_name, actor_name, "Снятие наказания", reason, str(penalty_id))
        refresh_active_sheet()
    except Exception:
        log.exception("Не удалось синхронизировать снятие наказания с Google Sheets")
        record_system("ERROR", "Не удалось синхронизировать снятие наказания", f"target={target_id}; penalty={penalty_id}")
    try:
        add_discord_history(target_id, target_name, f"Снято наказание №{penalty_id}. Причина: {reason}. Снял: {actor_name}.")
    except Exception:
        log.exception("Не удалось добавить историю снятого наказания")
    try:
        send_dm(target_id, f"С тебя снято наказание №{penalty_id}. Причина: {reason}.")
    except Exception as dm_error:
        record_system("WARNING", "Не удалось отправить ЛС о снятии наказания", str(dm_error))
    if not quiet:
        try:
            post_news(f"✅ **Снятие наказания**\nКому: <@{target_id}>\nНаказание №{penalty_id}\nПричина: {reason}\nСнял: <@{actor_id}>")
        except Exception as news_error:
            record_system("ERROR", "Не удалось опубликовать снятие наказания", str(news_error))


@app.post("/api/penalties/remove")
def api_remove_penalty():
    identity, error = require_csrf_and_login()
    if error:
        return error
    if not identity.get("can_punish"):
        return jsonify({"error": "Нет прав снимать наказания."}), 403
    data = request.get_json(silent=True) or {}
    target_id = str(data.get("target_id", "")).strip()
    penalty_id = str(data.get("penalty_id", "")).strip()
    reason = str(data.get("reason", "")).strip()[:1000]
    quiet = bool(data.get("quiet", False))
    if not target_id.isdigit() or not penalty_id.isdigit() or not reason:
        return jsonify({"error": "Укажи администратора, наказание и причину снятия."}), 400
    try:
        target_member = get_cached_member_for_action(target_id)
        target_roles = get_role_ids(target_member)
        allowed, denial = can_punish_roles(identity["id"], identity["roles"], target_id, target_roles)
        if not allowed:
            return jsonify({"error": denial}), 403

        penalty_data = next((item for item in active_penalty_snapshot(target_id)
                             if str(item.get("id", "")) == penalty_id or str(item.get("db_id", "")) == penalty_id), None)
        if penalty_data is None:
            return jsonify({"error": "Активное наказание не найдено в последнем локальном снимке. Нажми обновить список наказаний."}), 404
        db_id = penalty_data.get("db_id")
        if db_id is None:
            try:
                db_id = int(penalty_data.get("id", penalty_id))
            except (TypeError, ValueError):
                return jsonify({"error": "У наказания отсутствует локальный идентификатор."}), 409

        with db_connect() as db:
            row = db.execute("SELECT * FROM penalties WHERE id=? AND target_id=? AND active=1", (int(db_id), target_id)).fetchone()
            if not row:
                return jsonify({"error": "Наказание уже снято или изменено."}), 409
            kind_db = str(row["kind"])
            db.execute("UPDATE penalties SET active=0 WHERE id=? AND target_id=?", (int(db_id), target_id))
            counter = "active_warns" if kind_db == "warn" else "active_reprimands"
            db.execute(f"UPDATE people SET {counter}=MAX(0,{counter}-1) WHERE user_id=?", (target_id,))
            db.execute("UPDATE actions SET reversed=1,penalty_mode='removed' WHERE penalty_id=?", (int(db_id),))
            person = db.execute("SELECT name,active_warns,active_reprimands FROM people WHERE user_id=?", (target_id,)).fetchone()
            person_data = dict(person) if person else {}
            active_warns = int(person_data.get("active_warns", 0) or 0)
            active_reprimands = int(person_data.get("active_reprimands", 0) or 0)
        target_user = target_member.get("user", {})
        person_name = person_data.get("name") or target_member.get("nick") or target_user.get("global_name") or target_user.get("username") or target_id
        actor_name = identity["display_name"]
        issued_at = str(row["issued_at"])
        with _shared_penalty_cache_lock:
            _penalty_recent_mutations[target_id] = time.monotonic()
        _run_site_background(
            "penalty-removal", _finish_site_penalty_removal_background,
            target_id=target_id, target_name=person_name, actor_id=str(identity["id"]), actor_name=actor_name,
            penalty_id=str(penalty_data.get("sheet_id") or penalty_data.get("id") or penalty_id),
            kind=kind_db, reason=reason, quiet=quiet,
            active_warns=active_warns, active_reprimands=active_reprimands, issued_at=issued_at,
        )
        return jsonify({"ok": True, "message": "Наказание снято. Google Sheets, история и уведомления обновляются в фоне."})
    except Exception as exc:
        log.exception("Penalty removal failed")
        return jsonify({"error": str(exc)}), 500


@app.post("/api/presence")
def api_presence():
    identity, error = require_csrf_and_login()
    if error:
        return error
    with db_connect() as db:
        db.execute("INSERT INTO site_presence(discord_id,display_name,last_seen) VALUES(?,?,?) ON CONFLICT(discord_id) DO UPDATE SET display_name=excluded.display_name,last_seen=excluded.last_seen",
                   (identity["id"], identity["display_name"], time.time()))
    return jsonify({"ok": True})


@app.get("/api/security/sheet-visibility")
def api_sheet_visibility():
    identity, error = require_login()
    if error: return error
    if not identity["is_root_tech"]: return jsonify({"error":"Только техразработчик."}),403
    headers = SETTINGS_HEADERS
    rows = get_sheets().get_records(SHEET_SETTINGS, headers)
    hidden = [str(x.get("Ключ", "")).split(":", 1)[1] for x in rows if str(x.get("Ключ", "")).startswith("hide_sheet:") and x.get("Значение")=="1"]
    hidden = sorted(set(hidden) | {name for name in (SHEET_ACCOUNTS, SHEET_PASSWORD_REQUESTS, SHEET_SETTINGS, SHEET_SESSIONS, "Системные логи") if not any(x.get("Ключ") == "hide_sheet:" + name and x.get("Значение") == "0" for x in rows)})
    return jsonify({"hidden":hidden,"sheets":[ws.title for ws in get_sheets().sh.worksheets()]})


@app.post("/api/security/sheet-visibility")
def api_sheet_visibility_update():
    identity, error = require_csrf_and_login()
    if error: return error
    if not identity["is_root_tech"]: return jsonify({"error":"Только техразработчик."}),403
    data=request.get_json(silent=True) or {}; title=str(data.get("title","")); hidden=bool(data.get("hidden"))
    existing=[ws.title for ws in get_sheets().sh.worksheets()]
    if title not in existing: return jsonify({"error":"Лист не найден."}),404
    key="hide_sheet:"+title
    sync_site_setting(key,"1" if hidden else "0",identity["id"])
    return jsonify({"ok":True})


@app.get("/health")
def health():
    return jsonify({
        "ok": True,
        "service": "grand-mobile-staff-control",
        "discord_configured": bool(BOT_TOKEN and (GUILD_ID or NEWS_CHANNEL_ID or APPLICATION_CHANNEL_ID or LEAVE_CHANNEL_ID)),
        "oauth_configured": OAUTH_ENABLED,
        "applications_channel_configured": bool(APPLICATION_CHANNEL_ID),
        "leaves_channel_configured": bool(LEAVE_CHANNEL_ID),
        "sheets_configured": bool(CREDS_FILE.exists() and (SPREADSHEET_ID or STATE_FILE.exists() or SPREADSHEET_NAME)),
        "database_exists": DB_FILE.exists(),
    })


@app.errorhandler(413)
def too_large(_error):
    return jsonify({"error": "Слишком большой запрос."}), 413



def _blacklist_application_guard_loop():
    """Keep Discord applications and their Google Sheets snapshot warm off-request."""
    first_pass = True
    last_deep_scan = 0.0
    while True:
        pass_started = time.monotonic()
        manual_refresh = _applications_refresh_event.is_set()
        if manual_refresh:
            _applications_refresh_event.clear()
        with _applications_snapshot_lock:
            _applications_snapshot["sync_running"] = True
            _applications_snapshot["sync_started_at"] = time.time()
            _applications_snapshot["last_error"] = ""
        try:
            if CREDS_FILE.exists():
                sheets = get_sheets()
                # Warm the API cache from the durable sheet before contacting Discord.
                # A page opened during the initial scan still gets this existing snapshot.
                snapshot_read_ok = False
                try:
                    existing_records = sheets.get_records(SHEET_APPLICATIONS, APPLICATION_HEADERS, force_refresh=first_pass)
                    _publish_application_snapshot(existing_records)
                    snapshot_read_ok = True
                except Exception:
                    log.exception("Не удалось предварительно загрузить заявки из Google Sheets")
                    existing_records = []

                imported = 0
                if BOT_TOKEN:
                    try:
                        resolve_guild_id()
                        now_mono = time.monotonic()
                        deep_scan = manual_refresh or (not first_pass and (last_deep_scan <= 0 or now_mono - last_deep_scan >= 300))
                        if first_pass and not manual_refresh:
                            # Startup checks only newest messages and active threads, so new
                            # submissions are imported quickly. The historical/archive backfill
                            # is postponed to a later worker pass and never blocks this warmup.
                            imported = sync_application_channel(force=True, deep_scan=False)
                            try:
                                quick_records = sheets.get_records(SHEET_APPLICATIONS, APPLICATION_HEADERS, force_refresh=True)
                                _publish_application_snapshot(quick_records, last_imported=imported)
                                snapshot_read_ok = True
                            except Exception:
                                log.exception("Не удалось опубликовать быстрые заявки после запуска")
                            last_deep_scan = time.monotonic()
                        else:
                            # Regular passes stay small; full archive scans happen on demand
                            # and every five minutes, entirely in this background thread.
                            if deep_scan:
                                last_deep_scan = time.monotonic()
                            imported = sync_application_channel(
                                force=manual_refresh,
                                deep_scan=deep_scan,
                            )
                    except Exception as sync_error:
                        log.exception("Фоновая синхронизация заявок с Discord завершилась ошибкой")
                        with _applications_snapshot_lock:
                            _applications_snapshot["last_error"] = str(sync_error)[:1000]

                # Update the in-memory snapshot after the import pass. This can take
                # time, but it happens only in this daemon worker, never in an HTTP request.
                try:
                    records = sheets.get_records(SHEET_APPLICATIONS, APPLICATION_HEADERS, force_refresh=True)
                    snapshot_read_ok = True
                except Exception:
                    log.exception("Не удалось перечитать заявки после фоновой синхронизации")
                    records = existing_records

                # Automatic blacklist rejection remains in the same worker, after import.
                changed = False
                for pending in records:
                    candidate_id = str(pending.get("Discord ID", ""))
                    if pending.get("Статус", "Ожидает рассмотрения") != "Ожидает рассмотрения" or not candidate_id:
                        continue
                    try:
                        blacklisted = is_blacklisted(candidate_id)
                    except Exception:
                        # Fail closed: never auto-approve, but do not alter an application
                        # while blacklist state cannot be verified.
                        continue
                    if not blacklisted:
                        continue
                    reason = "Автоматический отказ: действует ЧС администрации."
                    try:
                        sheets.update_status(
                            SHEET_APPLICATIONS, APPLICATION_HEADERS, int(pending["_row"]),
                            "Отклонена", "Staff Logger — автоматическая проверка", reason,
                        )
                        pending["Статус"] = "Отклонена"
                        pending["Рассмотрел"] = "Staff Logger — автоматическая проверка"
                        pending["Дата решения"] = datetime.now(TZ).strftime("%d.%m.%Y %H:%M:%S")
                        pending["Причина отказа"] = reason
                        changed = True
                    except Exception:
                        log.exception("Не удалось автоматически отклонить заявку %s по ЧС", candidate_id)
                        continue
                    try:
                        send_dm(candidate_id, "Твоя заявка на администрацию автоматически отклонена: у тебя действует ЧС администрации.")
                    except Exception as exc:
                        record_system("WARNING", "Не удалось отправить автоотказ по ЧС", str(exc))
                    try:
                        post_news(f"⛔ Заявка <@{candidate_id}> автоматически отклонена: действует ЧС администрации.")
                    except Exception as exc:
                        record_system("WARNING", "Не удалось опубликовать автоотказ по ЧС", str(exc))

                if snapshot_read_ok:
                    _publish_application_snapshot(records, last_imported=imported)
                    if imported:
                        log.info(
                            "Фоновая синхронизация заявок: импортировано %s, всего в кеше %s",
                            imported, len(records),
                        )
            else:
                with _applications_snapshot_lock:
                    _applications_snapshot["last_error"] = "Не найден файл Google credentials."
        except Exception as exc:
            log.exception("Background applications worker failed")
            with _applications_snapshot_lock:
                _applications_snapshot["last_error"] = str(exc)[:1000]
        finally:
            with _applications_snapshot_lock:
                _applications_snapshot["sync_running"] = False
                _applications_snapshot["updated_at"] = time.time()
            first_pass = False

        # Clicking Refresh wakes this worker; no browser request waits for the sync.
        # Wait after each completed pass so a long scan cannot cause a tight retry loop.
        # A manual Refresh event still wakes the worker immediately.
        _applications_refresh_event.wait(APPLICATION_SYNC_INTERVAL_SEC)


# Инициализация SQLite выполняется сразу. Медленные Google Sheets операции
# запускаются отдельно, чтобы импорт модуля не задерживал запуск Flask/Wispbyte.
init_db()


def _startup_google_restore_worker():
    if not CREDS_FILE.exists():
        log.warning("Google credentials не найдены: локальная панель запущена без синхронизации Sheets.")
        return
    try:
        restore_accounts_from_sheets()
    except Exception:
        log.exception("Не удалось восстановить аккаунты из Google Sheets")
    try:
        restore_shared_data_from_sheets()
    except Exception:
        log.exception("Не удалось восстановить локальные данные из Google Sheets")
    try:
        sync_all_accounts_to_sheets()
    except Exception:
        log.exception("Не удалось синхронизировать локальные аккаунты с Google Sheets")
    try:
        start_penalty_cache_worker()
    except Exception:
        log.exception("Не удалось запустить фоновый кеш наказаний")


_startup_restore_thread = threading.Thread(
    target=_startup_google_restore_worker,
    name="staff-logger-startup-google-restore",
    daemon=True,
)
_startup_restore_thread.start()
log.info("Восстановление Google Sheets запущено в фоне; веб-сервер не ждёт завершения.")


def _staff_roster_cache_worker():
    """Keep the Discord staff/member snapshots warm before anyone opens the site."""
    while True:
        try:
            if BOT_TOKEN:
                admins = list_admin_members(force=True)
                log.info("Фоновое обновление состава администрации: %s участников.", len(admins))
        except Exception:
            log.exception("Не удалось обновить фоновый кеш состава администрации")
        time.sleep(120)


if BOT_TOKEN and env_text("ENABLE_BACKGROUND_STAFF_CACHE", "1") == "1":
    _staff_roster_thread = threading.Thread(
        target=_staff_roster_cache_worker,
        name="staff-logger-roster-cache",
        daemon=True,
    )
    _staff_roster_thread.start()
    log.info("Фоновый кеш состава администрации включён.")


_guard_thread_started = False
# This worker is independent of browser sessions. It can be disabled explicitly,
# but is enabled by default even if the legacy blacklist-guard toggle is unset.
if env_text("ENABLE_BACKGROUND_APP_SYNC", "1") == "1":
    _guard_thread = threading.Thread(target=_blacklist_application_guard_loop, name="staff-logger-applications-sync", daemon=True)
    _guard_thread.start()
    _guard_thread_started = True
    log.info("Фоновая синхронизация заявок включена: интервал %s сек.", APPLICATION_SYNC_INTERVAL_SEC)

if __name__ == "__main__":
    log.info("Staff Logger web server starting on %s:%s", HOST, PORT)
    app.run(host=HOST, port=PORT, debug=False, threaded=True)
