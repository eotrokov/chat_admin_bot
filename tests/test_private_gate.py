import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from telegram.ext import ApplicationHandlerStop

from telegram_admin_bot.bot import PRIVATE_STRANGER_REPLY, private_non_admin_gate


def _make_update(*, chat_type: str, user_id: int, text: str = "hello") -> MagicMock:
    update = MagicMock()
    update.effective_chat = MagicMock()
    update.effective_chat.type = chat_type
    update.effective_user = MagicMock()
    update.effective_user.id = user_id
    update.effective_message = MagicMock()
    update.effective_message.text = text
    update.effective_message.reply_text = AsyncMock()
    return update


def _make_context(*, admin_ids: set[int]) -> MagicMock:
    context = MagicMock()
    context.application.bot_data = {"admin_ids": frozenset(admin_ids)}
    return context


def test_private_non_admin_gets_friendly_reply() -> None:
    update = _make_update(chat_type="private", user_id=999)
    context = _make_context(admin_ids={111})

    with pytest.raises(ApplicationHandlerStop):
        asyncio.run(private_non_admin_gate(update, context))

    update.effective_message.reply_text.assert_awaited_once_with(PRIVATE_STRANGER_REPLY)


def test_private_admin_passes_through() -> None:
    update = _make_update(chat_type="private", user_id=111)
    context = _make_context(admin_ids={111})

    asyncio.run(private_non_admin_gate(update, context))

    update.effective_message.reply_text.assert_not_awaited()


def test_group_message_is_ignored_by_gate() -> None:
    update = _make_update(chat_type="supergroup", user_id=999)
    context = _make_context(admin_ids={111})

    asyncio.run(private_non_admin_gate(update, context))

    update.effective_message.reply_text.assert_not_awaited()


def test_private_non_admin_can_reach_paysupport() -> None:
    update = _make_update(chat_type="private", user_id=999)
    update.effective_message.text = "/paysupport"
    context = _make_context(admin_ids={111})

    asyncio.run(private_non_admin_gate(update, context))

    update.effective_message.reply_text.assert_not_awaited()
