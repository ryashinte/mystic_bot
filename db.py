# -*- coding: utf-8 -*-
import sqlite3
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

DB_PATH = "bot.db"
LOG = logging.getLogger(__name__)


def get_conn():
    return sqlite3.connect(DB_PATH, check_same_thread=False)


@contextmanager
def conn_ctx():
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception as e:
        conn.rollback()
        LOG.exception("DB error: %s", e)
        raise
    finally:
        conn.close()


def _now():
    return datetime.now(timezone.utc)


def init_db():
    with conn_ctx() as conn:
        c = conn.cursor()
        c.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                premium_until TEXT,
                created_at TEXT
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                payload TEXT,
                stars INTEGER,
                payment_id TEXT,
                created_at TEXT
            )
        """)


def upsert_user(user_id: int):
    with conn_ctx() as conn:
        c = conn.cursor()
        now = _now().isoformat()
        c.execute("""
            INSERT INTO users (id, premium_until, created_at)
            VALUES (?, NULL, ?)
            ON CONFLICT(id) DO NOTHING
        """, (user_id, now))


def is_premium(user_id: int) -> bool:
    with conn_ctx() as conn:
        c = conn.cursor()
        c.execute("SELECT premium_until FROM users WHERE id=?", (user_id,))
        row = c.fetchone()

    if not row or not row[0]:
        return False
    try:
        dt = datetime.fromisoformat(row[0])
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt > _now()
    except Exception:
        return False


def get_premium_until(user_id: int) -> str | None:
    """Возвращает дату окончания Premium в формате ДД.ММ.ГГГГ или None."""
    with conn_ctx() as conn:
        c = conn.cursor()
        c.execute("SELECT premium_until FROM users WHERE id=?", (user_id,))
        row = c.fetchone()

    if not row or not row[0]:
        return None
    try:
        dt = datetime.fromisoformat(row[0])
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if dt > _now():
            return dt.strftime("%d.%m.%Y")
    except Exception:
        pass
    return None


def set_premium_days(user_id: int, days: int):
    with conn_ctx() as conn:
        c = conn.cursor()
        now = _now()
        base = now

        c.execute("SELECT premium_until FROM users WHERE id=?", (user_id,))
        row = c.fetchone()
        if row and row[0]:
            try:
                existing = datetime.fromisoformat(row[0])
                if existing.tzinfo is None:
                    existing = existing.replace(tzinfo=timezone.utc)
                if existing > now:
                    base = existing
            except Exception:
                pass

        premium_until = (base + timedelta(days=days)).isoformat()
        c.execute("""
            INSERT INTO users (id, premium_until, created_at)
            VALUES (?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET premium_until=excluded.premium_until
        """, (user_id, premium_until, now.isoformat()))


def log_payment(user_id: int, payload: str, stars: int, payment_id: str):
    with conn_ctx() as conn:
        c = conn.cursor()
        c.execute("""
            INSERT INTO payments (user_id, payload, stars, payment_id, created_at)
            VALUES (?, ?, ?, ?, ?)
        """, (user_id, payload, stars, payment_id, _now().isoformat()))
