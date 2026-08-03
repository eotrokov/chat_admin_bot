from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
import json
from pathlib import Path
from typing import Iterable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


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


class ConfigError(ValueError):
    """Raised when the bot configuration cannot be parsed."""


@dataclass(frozen=True)
class ChatSchedule:
    chat_id: int
    title: str
    timezone: ZoneInfo
    open_at: time
    close_at: time
    days: frozenset[int]

    def is_open_at(self, now: datetime) -> bool:
        local_now = now.astimezone(self.timezone)
        current_time = local_now.time().replace(second=0, microsecond=0)
        current_day = local_now.weekday()

        if self.open_at == self.close_at:
            return current_day in self.days

        if self.open_at < self.close_at:
            return current_day in self.days and self.open_at <= current_time < self.close_at

        previous_day = (current_day - 1) % 7
        return (current_day in self.days and current_time >= self.open_at) or (
            previous_day in self.days and current_time < self.close_at
        )


@dataclass(frozen=True)
class BotConfig:
    groups: tuple[ChatSchedule, ...]
    check_interval_seconds: int = 60

    def get_group(self, chat_id: int) -> ChatSchedule | None:
        return next((group for group in self.groups if group.chat_id == chat_id), None)


def load_config(path: str | Path) -> BotConfig:
    config_path = Path(path)
    try:
        raw_config = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"Config file not found: {config_path}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Config file is not valid JSON: {config_path}") from exc

    groups = raw_config.get("groups")
    if not isinstance(groups, list) or not groups:
        raise ConfigError("Config must contain a non-empty 'groups' list")

    interval = raw_config.get("check_interval_seconds", 60)
    if not isinstance(interval, int) or interval < 10:
        raise ConfigError("'check_interval_seconds' must be an integer >= 10")

    return BotConfig(
        groups=tuple(_parse_group(group, index) for index, group in enumerate(groups)),
        check_interval_seconds=interval,
    )


def _parse_group(group: object, index: int) -> ChatSchedule:
    if not isinstance(group, dict):
        raise ConfigError(f"Group #{index + 1} must be an object")

    try:
        chat_id = int(group["chat_id"])
        title = str(group.get("title") or chat_id)
        timezone = ZoneInfo(str(group["timezone"]))
        open_at = _parse_time(str(group["open_at"]))
        close_at = _parse_time(str(group["close_at"]))
    except KeyError as exc:
        raise ConfigError(f"Group #{index + 1} is missing required key: {exc.args[0]}") from exc
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"Group #{index + 1} contains invalid values") from exc
    except ZoneInfoNotFoundError as exc:
        raise ConfigError(f"Group #{index + 1} has unknown timezone") from exc

    days = _parse_days(group.get("days", list(range(7))))
    return ChatSchedule(
        chat_id=chat_id,
        title=title,
        timezone=timezone,
        open_at=open_at,
        close_at=close_at,
        days=frozenset(days),
    )


def _parse_time(value: str) -> time:
    parts = value.split(":")
    if len(parts) != 2:
        raise ConfigError(f"Time must have HH:MM format: {value}")

    hour, minute = (int(part) for part in parts)
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ConfigError(f"Time is out of range: {value}")

    return time(hour=hour, minute=minute)


def _parse_days(values: object) -> frozenset[int]:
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
