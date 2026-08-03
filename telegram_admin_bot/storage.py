from __future__ import annotations

from dataclasses import dataclass
from datetime import time
from pathlib import Path
import sqlite3
from typing import Iterable
from zoneinfo import ZoneInfo

from telegram_admin_bot.config import ChatSchedule, parse_time


@dataclass(frozen=True)
class StoredSchedule:
    chat_id: int
    title: str
    timezone: str
    open_at: str
    close_at: str
    days: str

    def to_chat_schedule(self) -> ChatSchedule:
        return ChatSchedule(
            chat_id=self.chat_id,
            title=self.title,
            timezone=ZoneInfo(self.timezone),
            open_at=parse_time(self.open_at),
            close_at=parse_time(self.close_at),
            days=frozenset(int(day) for day in self.days.split(",")),
        )


class ScheduleStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def upsert_schedule(self, schedule: ChatSchedule) -> None:
        days = ",".join(str(day) for day in sorted(schedule.days))
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO chat_schedules (chat_id, title, timezone, open_at, close_at, days)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    title = excluded.title,
                    timezone = excluded.timezone,
                    open_at = excluded.open_at,
                    close_at = excluded.close_at,
                    days = excluded.days
                """,
                (
                    schedule.chat_id,
                    schedule.title,
                    schedule.timezone.key,
                    _format_time(schedule.open_at),
                    _format_time(schedule.close_at),
                    days,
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
                SELECT chat_id, title, timezone, open_at, close_at, days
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
                SELECT chat_id, title, timezone, open_at, close_at, days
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

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)


def _row_to_schedule(row: tuple[int, str, str, str, str, str]) -> ChatSchedule:
    return StoredSchedule(*row).to_chat_schedule()


def _format_time(value: time) -> str:
    return f"{value.hour:02d}:{value.minute:02d}"
