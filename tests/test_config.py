from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

import pytest

from telegram_admin_bot.config import (
    ChatSchedule,
    ConfigError,
    TimeWindow,
    load_admin_ids,
    parse_bool_arg,
    parse_close_mode,
    parse_windows,
)


def make_schedule(
    open_at: time,
    close_at: time,
    days: set[int] | None = None,
    *,
    windows: tuple[TimeWindow, ...] | None = None,
) -> ChatSchedule:
    return ChatSchedule(
        chat_id=-100123,
        title="Test chat",
        timezone=ZoneInfo("UTC"),
        windows=windows or (TimeWindow(open_at=open_at, close_at=close_at),),
        days=frozenset(days or set(range(7))),
    )


def test_daytime_schedule_is_open_inside_window() -> None:
    schedule = make_schedule(time(8, 0), time(23, 0))

    assert schedule.is_open_at(datetime(2026, 8, 3, 12, 0, tzinfo=timezone.utc))


def test_daytime_schedule_is_closed_outside_window() -> None:
    schedule = make_schedule(time(8, 0), time(23, 0))

    assert not schedule.is_open_at(datetime(2026, 8, 3, 7, 59, tzinfo=timezone.utc))
    assert not schedule.is_open_at(datetime(2026, 8, 3, 23, 0, tzinfo=timezone.utc))


def test_overnight_schedule_uses_previous_day_before_close_time() -> None:
    monday_only = {0}
    schedule = make_schedule(time(22, 0), time(6, 0), days=monday_only)

    assert schedule.is_open_at(datetime(2026, 8, 3, 23, 0, tzinfo=timezone.utc))
    assert schedule.is_open_at(datetime(2026, 8, 4, 5, 59, tzinfo=timezone.utc))
    assert not schedule.is_open_at(datetime(2026, 8, 4, 6, 0, tzinfo=timezone.utc))


def test_multiple_windows_open_in_any_matching_slot() -> None:
    schedule = make_schedule(
        time(8, 0),
        time(13, 0),
        windows=(
            TimeWindow(open_at=time(8, 0), close_at=time(13, 0)),
            TimeWindow(open_at=time(18, 0), close_at=time(22, 0)),
        ),
    )

    assert schedule.is_open_at(datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc))
    assert not schedule.is_open_at(datetime(2026, 8, 3, 15, 0, tzinfo=timezone.utc))
    assert schedule.is_open_at(datetime(2026, 8, 3, 19, 0, tzinfo=timezone.utc))


def test_load_admin_ids_from_json(tmp_path) -> None:
    admins_file = tmp_path / "admins.json"
    admins_file.write_text('{"admin_user_ids": [123, "456"]}', encoding="utf-8")

    assert load_admin_ids(admins_file) == frozenset({123, 456})


def test_parse_windows_dash_and_pairs() -> None:
    assert parse_windows(["08:00-13:00", "18:00-22:00"]) == (
        TimeWindow(open_at=time(8, 0), close_at=time(13, 0)),
        TimeWindow(open_at=time(18, 0), close_at=time(22, 0)),
    )
    assert parse_windows(["08:00", "13:00", "18:00", "22:00"]) == (
        TimeWindow(open_at=time(8, 0), close_at=time(13, 0)),
        TimeWindow(open_at=time(18, 0), close_at=time(22, 0)),
    )


def test_parse_close_mode_and_bool() -> None:
    assert parse_close_mode("readonly") == "readonly"
    assert parse_close_mode("text") == "text"
    assert parse_close_mode("no_media") == "text"
    assert parse_bool_arg("on") is True
    assert parse_bool_arg("выкл") is False

    with pytest.raises(ConfigError):
        parse_close_mode("soft")
    with pytest.raises(ConfigError):
        parse_bool_arg("maybe")
