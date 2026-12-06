"""Доступ к базе: PostgreSQL в рабочем режиме, SQLite в памяти в автотестах.

Все запросы пишутся один раз с плейсхолдером «?». Блокировка строки поездки
(SELECT ... FOR UPDATE) работает в PostgreSQL; в SQLite транзакция начинается
с BEGIN IMMEDIATE, поэтому записи там и так идут по очереди.
"""
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import urlparse

from .config import Settings

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS users (
        id {pk},
        email VARCHAR(255) NOT NULL UNIQUE,
        name VARCHAR(100) NOT NULL,
        password_hash VARCHAR(255) NOT NULL,
        contact VARCHAR(100),
        about VARCHAR(300),
        created_at {ts} NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS trips (
        id {pk},
        driver_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        from_city VARCHAR(100) NOT NULL,
        to_city VARCHAR(100) NOT NULL,
        departure_at {ts} NOT NULL,
        seats_total INTEGER NOT NULL,
        price INTEGER,
        trip_comment VARCHAR(500),
        status VARCHAR(20) NOT NULL DEFAULT 'ACTIVE',
        created_at {ts} NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_trips_departure ON trips (departure_at)",
    """CREATE TABLE IF NOT EXISTS bookings (
        id {pk},
        trip_id INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
        passenger_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        seats INTEGER NOT NULL,
        created_at {ts} NOT NULL,
        UNIQUE (trip_id, passenger_id))""",
    """CREATE TABLE IF NOT EXISTS reviews (
        id {pk},
        trip_id INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
        passenger_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        driver_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
        comment VARCHAR(500),
        created_at {ts} NOT NULL,
        UNIQUE (trip_id, passenger_id))""",
    """CREATE TABLE IF NOT EXISTS notifications (
        id {pk},
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        trip_id INTEGER REFERENCES trips(id) ON DELETE CASCADE,
        kind VARCHAR(40) NOT NULL,
        message VARCHAR(500) NOT NULL,
        created_at {ts} NOT NULL,
        read_at {ts})""",
    "CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications (user_id, created_at)",
]

# Для баз, созданных до появления профиля (US-10): CREATE TABLE IF NOT EXISTS не добавляет
# новые поля в уже существующую таблицу, поэтому в PostgreSQL их добавляем отдельно.
# SQLite используется только в тестах и каждый раз создаётся заново.
POSTGRES_MIGRATIONS = [
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS contact VARCHAR(100)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS about VARCHAR(300)",
]

_SQLITE_FMT = "%Y-%m-%d %H:%M:%S"
sqlite3.register_adapter(datetime, lambda d: d.strftime(_SQLITE_FMT))


def to_db(dt: datetime) -> datetime:
    """В базе время хранится в UTC без указания пояса."""
    return dt.astimezone(timezone.utc).replace(tzinfo=None, microsecond=0)


def from_db(value) -> datetime:
    if isinstance(value, str):
        value = datetime.strptime(value[:19], _SQLITE_FMT)
    return value.replace(tzinfo=timezone.utc)


class Tx:
    def __init__(self, conn, postgres: bool):
        self._conn = conn
        self.postgres = postgres

    def _prepare(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.postgres else sql

    def all(self, sql, params=()):
        cur = self._conn.execute(self._prepare(sql), params)
        return [dict(r) for r in cur.fetchall()]

    def one(self, sql, params=()):
        rows = self.all(sql, params)
        return rows[0] if rows else None

    def run(self, sql, params=()) -> int:
        return self._conn.execute(self._prepare(sql), params).rowcount

    @property
    def for_update(self) -> str:
        return " FOR UPDATE" if self.postgres else ""


class Database:
    def __init__(self, settings: Settings):
        self.postgres = not settings.db_url.startswith("sqlite")
        if self.postgres:
            import psycopg
            from psycopg.rows import dict_row
            u = urlparse(settings.db_url)
            self._psycopg = psycopg
            # Render передаёт DATABASE_URL с логином и паролем внутри URI.
            # Локальный Docker Compose использует DB_URL + DB_USER/DB_PASSWORD.
            if u.username or u.password:
                self._kwargs = dict(conninfo=settings.db_url, row_factory=dict_row)
            else:
                self._kwargs = dict(host=u.hostname or "localhost", port=u.port or 5432,
                                    dbname=u.path.lstrip("/") or "carpool",
                                    user=settings.db_user, password=settings.db_password,
                                    row_factory=dict_row)
        else:
            self._lock = threading.RLock()
            self._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA foreign_keys = ON")
        pk = "SERIAL PRIMARY KEY" if self.postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
        ts = "TIMESTAMP" if self.postgres else "TEXT"
        with self.transaction() as tx:
            for stmt in SCHEMA:
                tx.run(stmt.format(pk=pk, ts=ts))
            if self.postgres:
                for stmt in POSTGRES_MIGRATIONS:
                    tx.run(stmt)

    @contextmanager
    def transaction(self):
        """Одна транзакция: при исключении всё откатывается, иначе фиксируется."""
        if self.postgres:
            conn = self._psycopg.connect(**self._kwargs)
            try:
                with conn:  # commit при успехе, rollback при исключении
                    yield Tx(conn, True)
            finally:
                conn.close()
        else:
            with self._lock:
                self._conn.execute("BEGIN IMMEDIATE")
                try:
                    yield Tx(self._conn, False)
                except BaseException:
                    self._conn.execute("ROLLBACK")
                    raise
                else:
                    self._conn.execute("COMMIT")
