from datetime import time
from zoneinfo import ZoneInfo

from telegram_admin_bot.config import ChatSchedule
from telegram_admin_bot.storage import ScheduleStore


def test_schedule_store_round_trips_schedule(tmp_path) -> None:
    store = ScheduleStore(tmp_path / "bot.sqlite3")
    schedule = ChatSchedule(
        chat_id=-100123,
        title="Test chat",
        timezone=ZoneInfo("Europe/Moscow"),
        open_at=time(8, 0),
        close_at=time(23, 0),
        days=frozenset({0, 1, 2, 3, 4}),
    )

    store.upsert_schedule(schedule)
    stored = store.get_schedule(schedule.chat_id)

    assert stored == schedule
    assert store.list_schedules() == (schedule,)


def test_schedule_store_deletes_schedule(tmp_path) -> None:
    store = ScheduleStore(tmp_path / "bot.sqlite3")
    schedule = ChatSchedule(
        chat_id=-100123,
        title="Test chat",
        timezone=ZoneInfo("UTC"),
        open_at=time(8, 0),
        close_at=time(23, 0),
        days=frozenset(range(7)),
    )

    store.upsert_schedule(schedule)

    assert store.delete_schedule(schedule.chat_id)
    assert store.get_schedule(schedule.chat_id) is None
