from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from telegram_admin_bot.config import ChatSchedule, load_admin_ids


def make_schedule(open_at: time, close_at: time, days: set[int] | None = None) -> ChatSchedule:
    return ChatSchedule(
        chat_id=-100123,
        title="Test chat",
        timezone=ZoneInfo("UTC"),
        open_at=open_at,
        close_at=close_at,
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


def test_load_admin_ids_from_json(tmp_path) -> None:
    admins_file = tmp_path / "admins.json"
    admins_file.write_text('{"admin_user_ids": [123, "456"]}', encoding="utf-8")

    assert load_admin_ids(admins_file) == frozenset({123, 456})
