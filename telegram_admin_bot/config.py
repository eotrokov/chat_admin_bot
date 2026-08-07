from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
import json
from pathlib import Path
from typing import Iterable
from zoneinfo import ZoneInfo


DAY_ALIASES = {
    "mon": 0,
    "monday": 0,
    "пн": 0,
    "tue": 1,
    "tuesday": 1,
    "вт": 1,
    "wed": 2,
    "wednesday": 2,
    "ср": 2,
    "thu": 3,
    "thursday": 3,
    "чт": 3,
    "fri": 4,
    "friday": 4,
    "пт": 4,
    "sat": 5,
    "saturday": 5,
    "сб": 5,
    "sun": 6,
    "sunday": 6,
    "вс": 6,
}

CLOSE_MODES = frozenset({"readonly", "text"})
CLOSE_MODE_LABELS = {
    "readonly": "полный запрет сообщений",
    "text": "только текст (без медиа и ссылок)",
}
DEFAULT_CLOSE_MODE = "readonly"


class ConfigError(ValueError):
    """Raised when the bot configuration cannot be parsed."""


@dataclass(frozen=True)
class TimeWindow:
    open_at: time
    close_at: time

    def contains(self, current_day: int, current_time: time, days: frozenset[int]) -> bool:
        if self.open_at == self.close_at:
            return current_day in days

        if self.open_at < self.close_at:
            return current_day in days and self.open_at <= current_time < self.close_at

        previous_day = (current_day - 1) % 7
        return (current_day in days and current_time >= self.open_at) or (
            previous_day in days and current_time < self.close_at
        )

    def format(self) -> str:
        return f"{self.open_at:%H:%M}-{self.close_at:%H:%M}"


@dataclass(frozen=True)
class ChatSchedule:
    chat_id: int
    title: str
    timezone: ZoneInfo
    windows: tuple[TimeWindow, ...]
    days: frozenset[int]
    close_mode: str = DEFAULT_CLOSE_MODE
    paused: bool = False
    announce: bool = True
    whitelist: frozenset[int] = frozenset()
    owner_user_id: int | None = None
    closed_dm_text: str | None = None
    closed_dm_unlocked: bool = False

    def __post_init__(self) -> None:
        if not self.windows:
            raise ConfigError("Schedule must contain at least one time window")
        if self.close_mode not in CLOSE_MODES:
            raise ConfigError(f"Unknown close mode: {self.close_mode}")

    @property
    def open_at(self) -> time:
        return self.windows[0].open_at

    @property
    def close_at(self) -> time:
        return self.windows[0].close_at

    def is_open_at(self, now: datetime) -> bool:
        local_now = now.astimezone(self.timezone)
        current_time = local_now.time().replace(second=0, microsecond=0)
        current_day = local_now.weekday()
        return any(window.contains(current_day, current_time, self.days) for window in self.windows)

    def with_updates(self, **changes: object) -> ChatSchedule:
        data = {
            "chat_id": self.chat_id,
            "title": self.title,
            "timezone": self.timezone,
            "windows": self.windows,
            "days": self.days,
            "close_mode": self.close_mode,
            "paused": self.paused,
            "announce": self.announce,
            "whitelist": self.whitelist,
            "owner_user_id": self.owner_user_id,
            "closed_dm_text": self.closed_dm_text,
            "closed_dm_unlocked": self.closed_dm_unlocked,
        }
        data.update(changes)
        return ChatSchedule(**data)  # type: ignore[arg-type]


def load_admin_ids(path: str | Path) -> frozenset[int]:
    config_path = Path(path)
    try:
        raw_config = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"Config file not found: {config_path}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Config file is not valid JSON: {config_path}") from exc

    admin_ids = raw_config.get("admin_user_ids")
    if not isinstance(admin_ids, list) or not admin_ids:
        raise ConfigError("Config must contain a non-empty 'admin_user_ids' list")

    parsed_ids: set[int] = set()
    for value in admin_ids:
        try:
            parsed_ids.add(int(value))
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"Invalid admin user id: {value}") from exc
    return frozenset(parsed_ids)


def parse_time(value: str) -> time:
    parts = value.split(":")
    if len(parts) != 2:
        raise ConfigError(f"Time must have HH:MM format: {value}")

    hour, minute = (int(part) for part in parts)
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ConfigError(f"Time is out of range: {value}")

    return time(hour=hour, minute=minute)


def parse_days(values: object) -> frozenset[int]:
    if not isinstance(values, Iterable) or isinstance(values, (str, bytes)):
        raise ConfigError("'days' must be a list of weekdays")

    days: set[int] = set()
    for value in values:
        if isinstance(value, int):
            day = value
        else:
            day = DAY_ALIASES.get(str(value).strip().lower())

        if day is None or day < 0 or day > 6:
            raise ConfigError(f"Unknown weekday value: {value}")
        days.add(day)

    if not days:
        raise ConfigError("'days' must contain at least one weekday")
    return frozenset(days)


def parse_close_mode(value: str) -> str:
    mode = value.strip().lower()
    aliases = {
        "readonly": "readonly",
        "full": "readonly",
        "mute": "readonly",
        "closed": "readonly",
        "text": "text",
        "text_only": "text",
        "no_media": "text",
        "media": "text",
    }
    parsed = aliases.get(mode)
    if parsed is None:
        raise ConfigError("Close mode must be 'readonly' or 'text'")
    return parsed


def parse_bool_arg(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "on", "yes", "да", "вкл"}:
        return True
    if normalized in {"0", "false", "off", "no", "нет", "выкл"}:
        return False
    raise ConfigError("Use on/off (или да/нет)")


def parse_windows(values: Iterable[str]) -> tuple[TimeWindow, ...]:
    tokens = list(values)
    if not tokens:
        raise ConfigError("Specify at least one window as HH:MM-HH:MM or pairs HH:MM HH:MM")

    windows: list[TimeWindow] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if "-" in token and token.count(":") >= 2:
            open_raw, close_raw = token.split("-", 1)
            windows.append(TimeWindow(open_at=parse_time(open_raw), close_at=parse_time(close_raw)))
            index += 1
            continue
        if index + 1 >= len(tokens):
            raise ConfigError("Window times must be pairs: HH:MM HH:MM or HH:MM-HH:MM")
        windows.append(TimeWindow(open_at=parse_time(token), close_at=parse_time(tokens[index + 1])))
        index += 2

    return tuple(windows)
