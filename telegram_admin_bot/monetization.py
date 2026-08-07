from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
from uuid import uuid4


DEFAULT_STARS_PRICE = 150
DEFAULT_PREMIUM_DAYS = 30
DEFAULT_FREE_MAX_CHATS = 1
DEFAULT_PREMIUM_MAX_CHATS = 20
DEFAULT_CLOSED_DM_STARS_PRICE = 50
SUBSCRIPTION_PAYLOAD_PREFIX = "premium:"
CLOSED_DM_PAYLOAD_PREFIX = "closed_dm:"


@dataclass(frozen=True)
class MonetizationConfig:
    enabled: bool
    stars_price: int
    premium_days: int
    free_max_chats: int
    premium_max_chats: int
    closed_dm_stars_price: int
    support_text: str
    terms_text: str

    @property
    def invoice_title(self) -> str:
        return f"Premium на {self.premium_days} дн."

    @property
    def invoice_description(self) -> str:
        return (
            f"Премиум-доступ на {self.premium_days} дней: до {self.premium_max_chats} чатов, "
            "несколько окон, режим text, whitelist."
        )

    @property
    def closed_dm_invoice_title(self) -> str:
        return "Кастомное ЛС при закрытии"

    @property
    def closed_dm_invoice_description(self) -> str:
        return (
            "Разблокировка смены текста лички, которую бот шлёт участнику "
            "за сообщение в закрытом чате."
        )


def load_monetization_config() -> MonetizationConfig:
    return MonetizationConfig(
        enabled=_env_bool("MONETIZATION_ENABLED", default=True),
        stars_price=_env_int("PREMIUM_STARS_PRICE", DEFAULT_STARS_PRICE, minimum=1),
        premium_days=_env_int("PREMIUM_DAYS", DEFAULT_PREMIUM_DAYS, minimum=1),
        free_max_chats=_env_int("FREE_MAX_CHATS", DEFAULT_FREE_MAX_CHATS, minimum=0),
        premium_max_chats=_env_int("PREMIUM_MAX_CHATS", DEFAULT_PREMIUM_MAX_CHATS, minimum=1),
        closed_dm_stars_price=_env_int(
            "CLOSED_DM_STARS_PRICE",
            DEFAULT_CLOSED_DM_STARS_PRICE,
            minimum=1,
        ),
        support_text=os.environ.get(
            "PAYMENT_SUPPORT_TEXT",
            "По вопросам оплаты напишите доверенному администратору бота или используйте /paysupport.",
        ),
        terms_text=os.environ.get(
            "PAYMENT_TERMS_TEXT",
            "Оплачивая Premium или доп. функции звездами Telegram, вы получаете доступ к "
            "расширенным возможностям бота. Возврат возможен по решению владельца через /paysupport.",
        ),
    )


def build_premium_payload(user_id: int, days: int) -> str:
    return f"{SUBSCRIPTION_PAYLOAD_PREFIX}{user_id}:{days}:{uuid4().hex}"


def parse_premium_payload(payload: str) -> tuple[int, int] | None:
    if not payload.startswith(SUBSCRIPTION_PAYLOAD_PREFIX):
        return None
    parts = payload.split(":")
    if len(parts) != 4:
        return None
    try:
        user_id = int(parts[1])
        days = int(parts[2])
    except ValueError:
        return None
    if user_id <= 0 or days <= 0:
        return None
    return user_id, days


def build_closed_dm_payload(user_id: int, chat_id: int) -> str:
    return f"{CLOSED_DM_PAYLOAD_PREFIX}{user_id}:{chat_id}:{uuid4().hex}"


def parse_closed_dm_payload(payload: str) -> tuple[int, int] | None:
    if not payload.startswith(CLOSED_DM_PAYLOAD_PREFIX):
        return None
    parts = payload.split(":")
    if len(parts) != 4:
        return None
    try:
        user_id = int(parts[1])
        chat_id = int(parts[2])
    except ValueError:
        return None
    if user_id <= 0:
        return None
    return user_id, chat_id


def extend_premium_until(current: datetime | None, *, days: int, now: datetime | None = None) -> datetime:
    moment = now or datetime.now(timezone.utc)
    base = current if current and current > moment else moment
    return base + timedelta(days=days)


def _env_bool(name: str, *, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "да"}


def _env_int(name: str, default: int, *, minimum: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    value = int(raw)
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value
