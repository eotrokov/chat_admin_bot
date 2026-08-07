from __future__ import annotations

from datetime import time
import json
from pathlib import Path
import sqlite3
from typing import Iterable
from zoneinfo import ZoneInfo

from telegram_admin_bot.config import (
    DEFAULT_CLOSE_MODE,
    ChatSchedule,
    TimeWindow,
    parse_time,
)


class ScheduleStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def upsert_schedule(self, schedule: ChatSchedule) -> None:
        days = ",".join(str(day) for day in sorted(schedule.days))
        whitelist = ",".join(str(user_id) for user_id in sorted(schedule.whitelist))
        windows = _serialize_windows(schedule.windows)
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO chat_schedules (
                    chat_id, title, timezone, open_at, close_at, days,
                    windows, close_mode, paused, announce, whitelist
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    title = excluded.title,
                    timezone = excluded.timezone,
                    open_at = excluded.open_at,
                    close_at = excluded.close_at,
                    days = excluded.days,
                    windows = excluded.windows,
                    close_mode = excluded.close_mode,
                    paused = excluded.paused,
                    announce = excluded.announce,
                    whitelist = excluded.whitelist
                """,
                (
                    schedule.chat_id,
                    schedule.title,
                    schedule.timezone.key,
                    _format_time(schedule.open_at),
                    _format_time(schedule.close_at),
                    days,
                    windows,
                    schedule.close_mode,
                    int(schedule.paused),
                    int(schedule.announce),
                    whitelist,
                ),
            )

    def delete_schedule(self, chat_id: int) -> bool:
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM chat_schedules WHERE chat_id = ?", (chat_id,))
            return cursor.rowcount > 0

    def get_schedule(self, chat_id: int) -> ChatSchedule | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT chat_id, title, timezone, open_at, close_at, days,
                       windows, close_mode, paused, announce, whitelist
                FROM chat_schedules
                WHERE chat_id = ?
                """,
                (chat_id,),
            ).fetchone()

        if row is None:
            return None
        return _row_to_schedule(row)

    def list_schedules(self) -> tuple[ChatSchedule, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT chat_id, title, timezone, open_at, close_at, days,
                       windows, close_mode, paused, announce, whitelist
                FROM chat_schedules
                ORDER BY title COLLATE NOCASE
                """
            ).fetchall()

        return tuple(_row_to_schedule(row) for row in rows)

    def ensure_admins(self, admin_ids: Iterable[int]) -> frozenset[int]:
        """Insert missing admin IDs and return the full trusted-admin set."""
        with self._connect() as connection:
            connection.executemany(
                """
                INSERT INTO trusted_admins (user_id)
                VALUES (?)
                ON CONFLICT(user_id) DO NOTHING
                """,
                ((admin_id,) for admin_id in admin_ids),
            )
            rows = connection.execute(
                "SELECT user_id FROM trusted_admins ORDER BY user_id"
            ).fetchall()
        return frozenset(row[0] for row in rows)

    def list_admins(self) -> frozenset[int]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT user_id FROM trusted_admins ORDER BY user_id"
            ).fetchall()
        return frozenset(row[0] for row in rows)

    def add_admin(self, user_id: int) -> bool:
        """Add a trusted admin. Returns True if the user was newly added."""
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO trusted_admins (user_id)
                VALUES (?)
                ON CONFLICT(user_id) DO NOTHING
                """,
                (user_id,),
            )
            return cursor.rowcount > 0

    def remove_admin(self, user_id: int) -> bool:
        """Remove a trusted admin. Returns True if the user was removed."""
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM trusted_admins WHERE user_id = ?",
                (user_id,),
            )
            return cursor.rowcount > 0

    def _init_schema(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_schedules (
                    chat_id INTEGER PRIMARY KEY,
                    title TEXT NOT NULL,
                    timezone TEXT NOT NULL,
                    open_at TEXT NOT NULL,
                    close_at TEXT NOT NULL,
                    days TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS trusted_admins (
                    user_id INTEGER PRIMARY KEY
                )
                """
            )
            _ensure_column(connection, "chat_schedules", "windows", "TEXT")
            _ensure_column(connection, "chat_schedules", "close_mode", f"TEXT NOT NULL DEFAULT '{DEFAULT_CLOSE_MODE}'")
            _ensure_column(connection, "chat_schedules", "paused", "INTEGER NOT NULL DEFAULT 0")
            _ensure_column(connection, "chat_schedules", "announce", "INTEGER NOT NULL DEFAULT 1")
            _ensure_column(connection, "chat_schedules", "whitelist", "TEXT NOT NULL DEFAULT ''")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)


def _ensure_column(connection: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    existing = {
        row[1]
        for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
    }
    if column not in existing:
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _row_to_schedule(row: tuple) -> ChatSchedule:
    (
        chat_id,
        title,
        timezone_name,
        open_at,
        close_at,
        days,
        windows_raw,
        close_mode,
        paused,
        announce,
        whitelist_raw,
    ) = row

    windows = _parse_windows_value(windows_raw, open_at, close_at)
    whitelist = frozenset(
        int(part) for part in str(whitelist_raw or "").split(",") if part.strip()
    )
    return ChatSchedule(
        chat_id=chat_id,
        title=title,
        timezone=ZoneInfo(timezone_name),
        windows=windows,
        days=frozenset(int(day) for day in str(days).split(",") if day != ""),
        close_mode=close_mode or DEFAULT_CLOSE_MODE,
        paused=bool(paused),
        announce=bool(announce if announce is not None else 1),
        whitelist=whitelist,
    )


def _parse_windows_value(windows_raw: str | None, open_at: str, close_at: str) -> tuple[TimeWindow, ...]:
    if windows_raw:
        payload = json.loads(windows_raw)
        return tuple(
            TimeWindow(open_at=parse_time(item["open"]), close_at=parse_time(item["close"]))
            for item in payload
        )
    return (TimeWindow(open_at=parse_time(open_at), close_at=parse_time(close_at)),)


def _serialize_windows(windows: tuple[TimeWindow, ...]) -> str:
    return json.dumps(
        [{"open": _format_time(window.open_at), "close": _format_time(window.close_at)} for window in windows],
        ensure_ascii=True,
    )


def _format_time(value: time) -> str:
    return f"{value.hour:02d}:{value.minute:02d}"
