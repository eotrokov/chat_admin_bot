from datetime import time
from zoneinfo import ZoneInfo

import pytest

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


def test_ensure_admins_seeds_and_preserves_existing(tmp_path) -> None:
    store = ScheduleStore(tmp_path / "bot.sqlite3")

    assert store.ensure_admins({111, 222}) == frozenset({111, 222})
    assert store.add_admin(333)
    assert store.ensure_admins({111}) == frozenset({111, 222, 333})
    assert store.list_admins() == frozenset({111, 222, 333})


def test_add_admin_is_idempotent(tmp_path) -> None:
    store = ScheduleStore(tmp_path / "bot.sqlite3")

    assert store.add_admin(111)
    assert not store.add_admin(111)
    assert store.list_admins() == frozenset({111})


def test_remove_admin(tmp_path) -> None:
    store = ScheduleStore(tmp_path / "bot.sqlite3")
    store.ensure_admins({111, 222})

    assert store.remove_admin(111)
    assert not store.remove_admin(111)
    assert store.list_admins() == frozenset({222})


def test_parse_user_id_arg() -> None:
    from telegram_admin_bot.bot import parse_user_id_arg

    assert parse_user_id_arg(["123456789"]) == 123456789

    with pytest.raises(ValueError):
        parse_user_id_arg([])
    with pytest.raises(ValueError):
        parse_user_id_arg(["abc"])
    with pytest.raises(ValueError):
        parse_user_id_arg(["0"])
    with pytest.raises(ValueError):
        parse_user_id_arg(["-1"])
