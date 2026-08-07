from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

import pytest

from telegram_admin_bot.config import ChatSchedule, TimeWindow
from telegram_admin_bot.storage import ScheduleStore


def make_schedule(**overrides: object) -> ChatSchedule:
    data = {
        "chat_id": -100123,
        "title": "Test chat",
        "timezone": ZoneInfo("Europe/Moscow"),
        "windows": (TimeWindow(open_at=time(8, 0), close_at=time(23, 0)),),
        "days": frozenset({0, 1, 2, 3, 4}),
        "close_mode": "readonly",
        "paused": False,
        "announce": True,
        "whitelist": frozenset(),
        "owner_user_id": None,
    }
    data.update(overrides)
    return ChatSchedule(**data)  # type: ignore[arg-type]


def test_schedule_store_round_trips_schedule(tmp_path) -> None:
    store = ScheduleStore(tmp_path / "bot.sqlite3")
    schedule = make_schedule(
        close_mode="text",
        paused=True,
        announce=False,
        whitelist=frozenset({111, 222}),
        windows=(
            TimeWindow(open_at=time(8, 0), close_at=time(13, 0)),
            TimeWindow(open_at=time(18, 0), close_at=time(22, 0)),
        ),
    )

    store.upsert_schedule(schedule)
    stored = store.get_schedule(schedule.chat_id)

    assert stored == schedule
    assert store.list_schedules() == (schedule,)


def test_schedule_store_deletes_schedule(tmp_path) -> None:
    store = ScheduleStore(tmp_path / "bot.sqlite3")
    schedule = make_schedule(timezone=ZoneInfo("UTC"), days=frozenset(range(7)))

    store.upsert_schedule(schedule)

    assert store.delete_schedule(schedule.chat_id)
    assert store.get_schedule(schedule.chat_id) is None


def test_legacy_rows_without_new_columns_still_load(tmp_path) -> None:
    db_path = tmp_path / "legacy.sqlite3"
    store = ScheduleStore(db_path)
    # Simulate a row written before new columns existed by inserting minimally
    # then relying on migration defaults via get_schedule after re-open.
    import sqlite3

    with sqlite3.connect(db_path) as connection:
        connection.execute("DELETE FROM chat_schedules")
        connection.execute(
            """
            INSERT INTO chat_schedules (chat_id, title, timezone, open_at, close_at, days)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (-1001, "Legacy", "UTC", "09:00", "18:00", "0,1,2,3,4"),
        )

    reloaded = ScheduleStore(db_path).get_schedule(-1001)
    assert reloaded is not None
    assert reloaded.windows == (TimeWindow(open_at=time(9, 0), close_at=time(18, 0)),)
    assert reloaded.close_mode == "readonly"
    assert reloaded.paused is False
    assert reloaded.announce is True
    assert reloaded.whitelist == frozenset()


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


def test_premium_entitlement_and_payment_storage(tmp_path) -> None:
    store = ScheduleStore(tmp_path / "bot.sqlite3")
    until = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)

    store.set_premium_until(111, until, source="stars")
    assert store.get_premium_until(111) == until
    assert store.record_star_payment(
        user_id=111,
        payload="premium:111:30:abc",
        currency="XTR",
        total_amount=150,
        telegram_payment_charge_id="charge-1",
        provider_payment_charge_id="",
    )
    assert not store.record_star_payment(
        user_id=111,
        payload="premium:111:30:abc",
        currency="XTR",
        total_amount=150,
        telegram_payment_charge_id="charge-1",
        provider_payment_charge_id="",
    )
    assert store.clear_premium(111)
    assert store.get_premium_until(111) is None


def test_count_schedules_for_owner(tmp_path) -> None:
    store = ScheduleStore(tmp_path / "bot.sqlite3")
    store.upsert_schedule(make_schedule(chat_id=-1, owner_user_id=111))
    store.upsert_schedule(make_schedule(chat_id=-2, owner_user_id=111, title="B"))
    store.upsert_schedule(make_schedule(chat_id=-3, owner_user_id=222, title="C"))

    assert store.count_schedules_for_owner(111) == 2
    assert store.count_schedules_for_owner(222) == 1
    assert store.count_schedules_for_owner(999) == 0


def test_build_permissions_modes() -> None:
    from telegram_admin_bot.bot import build_permissions

    opened = build_permissions(True)
    assert opened.can_send_messages is True
    assert opened.can_send_photos is True

    readonly = build_permissions(False, close_mode="readonly")
    assert readonly.can_send_messages is False

    text_only = build_permissions(False, close_mode="text")
    assert text_only.can_send_messages is True
    assert text_only.can_send_photos is False
    assert text_only.can_add_web_page_previews is False


def test_format_closed_chat_dm_includes_chat() -> None:
    from datetime import time
    from zoneinfo import ZoneInfo

    from telegram_admin_bot.bot import CLOSED_CHAT_DM, format_closed_chat_dm
    from telegram_admin_bot.config import ChatSchedule, TimeWindow

    schedule = ChatSchedule(
        chat_id=-100123,
        title="Ночной чат",
        timezone=ZoneInfo("UTC"),
        windows=(TimeWindow(open_at=time(8, 0), close_at=time(23, 0)),),
        days=frozenset(range(7)),
    )
    text = format_closed_chat_dm(schedule)
    assert CLOSED_CHAT_DM in text
    assert "Ночной чат" in text
    assert "-100123" in text


def test_format_closed_chat_dm_uses_custom_text() -> None:
    from datetime import time
    from zoneinfo import ZoneInfo

    from telegram_admin_bot.bot import format_closed_chat_dm
    from telegram_admin_bot.config import ChatSchedule, TimeWindow

    schedule = ChatSchedule(
        chat_id=-100123,
        title="Ночной чат",
        timezone=ZoneInfo("UTC"),
        windows=(TimeWindow(open_at=time(8, 0), close_at=time(23, 0)),),
        days=frozenset(range(7)),
        closed_dm_text="спокойной ночи",
        closed_dm_unlocked=True,
    )
    text = format_closed_chat_dm(schedule)
    assert "спокойной ночи" in text
    assert "Ночной чат" in text


def test_closed_dm_unlock_persists(tmp_path) -> None:
    store = ScheduleStore(tmp_path / "bot.sqlite3")
    schedule = make_schedule(closed_dm_unlocked=True, closed_dm_text="кастом")
    store.upsert_schedule(schedule)
    stored = store.get_schedule(schedule.chat_id)
    assert stored is not None
    assert stored.closed_dm_unlocked is True
    assert stored.closed_dm_text == "кастом"
