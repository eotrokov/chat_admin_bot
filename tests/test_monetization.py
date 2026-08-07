from datetime import datetime, timedelta, timezone

from telegram_admin_bot.monetization import (
    build_premium_payload,
    extend_premium_until,
    parse_premium_payload,
)


def test_premium_payload_roundtrip() -> None:
    payload = build_premium_payload(42, 30)
    assert parse_premium_payload(payload) == (42, 30)
    assert parse_premium_payload("bad") is None
    assert parse_premium_payload("premium:x:30:abc") is None


def test_closed_dm_payload_roundtrip() -> None:
    from telegram_admin_bot.monetization import build_closed_dm_payload, parse_closed_dm_payload

    payload = build_closed_dm_payload(42, -100555)
    assert parse_closed_dm_payload(payload) == (42, -100555)
    assert parse_closed_dm_payload("closed_dm:bad") is None


def test_extend_premium_until_extends_from_future() -> None:
    now = datetime(2026, 8, 7, 12, 0, tzinfo=timezone.utc)
    current = now + timedelta(days=5)
    extended = extend_premium_until(current, days=30, now=now)
    assert extended == current + timedelta(days=30)


def test_extend_premium_until_from_now_when_expired() -> None:
    now = datetime(2026, 8, 7, 12, 0, tzinfo=timezone.utc)
    current = now - timedelta(days=2)
    extended = extend_premium_until(current, days=10, now=now)
    assert extended == now + timedelta(days=10)
