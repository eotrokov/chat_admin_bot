from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from pathlib import Path

from telegram import ChatPermissions, Update
from telegram.error import TelegramError
from telegram.ext import Application, ApplicationBuilder, CommandHandler, ContextTypes

from telegram_admin_bot.config import BotConfig, ChatSchedule, ConfigError, load_config


LOGGER = logging.getLogger(__name__)
GROUP_CHAT_TYPES = {"group", "supergroup"}
WEEKDAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def main() -> None:
    configure_logging()

    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN environment variable is required")

    config_path = Path(os.environ.get("BOT_CONFIG", "config/chats.json"))
    config = load_config(config_path)

    application = ApplicationBuilder().token(token).build()
    application.bot_data["config_path"] = config_path
    application.bot_data["config"] = config
    application.bot_data["owner_ids"] = parse_owner_ids(os.environ.get("BOT_OWNER_IDS", ""))
    application.bot_data["chat_states"] = {}

    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", start_command))
    application.add_handler(CommandHandler("status", status_command))
    application.add_handler(CommandHandler("open", open_command))
    application.add_handler(CommandHandler("close", close_command))
    application.add_handler(CommandHandler("reload", reload_command))
    application.add_error_handler(error_handler)

    schedule_enforcement(application, config)

    LOGGER.info("Starting Telegram admin bot for %s configured group(s)", len(config.groups))
    application.run_polling(allowed_updates=Update.ALL_TYPES)


def configure_logging() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def parse_owner_ids(raw_value: str) -> frozenset[int]:
    if not raw_value.strip():
        return frozenset()

    owner_ids: set[int] = set()
    for raw_id in raw_value.split(","):
        raw_id = raw_id.strip()
        if raw_id:
            owner_ids.add(int(raw_id))
    return frozenset(owner_ids)


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return

    await message.reply_text(
        "Я бот-администратор для групповых чатов.\n\n"
        "Команды:\n"
        "/status - показать текущее расписание\n"
        "/open [chat_id] - открыть чат для сообщений\n"
        "/close [chat_id] - закрыть чат для сообщений\n"
        "/reload - перечитать config/chats.json\n\n"
        "Добавьте меня в нужную группу администратором с правом ограничивать участников."
    )


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return

    config: BotConfig = context.application.bot_data["config"]
    now = datetime.now(timezone.utc)
    try:
        chat_id = resolve_target_chat_id(update, context.args)
    except ValueError:
        await message.reply_text("chat_id должен быть целым числом.")
        return

    if chat_id is not None:
        group = config.get_group(chat_id)
        if not group:
            await message.reply_text(f"Чат {chat_id} не найден в конфигурации.")
            return
        await message.reply_text(format_group_status(group, now))
        return

    statuses = "\n\n".join(format_group_status(group, now) for group in config.groups)
    await message.reply_text(statuses)


async def open_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await manual_state_command(update, context, is_open=True)


async def close_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await manual_state_command(update, context, is_open=False)


async def manual_state_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    is_open: bool,
) -> None:
    message = update.effective_message
    if not message:
        return

    if not await is_authorized(update, context):
        await message.reply_text("Эта команда доступна только администраторам чата или владельцам бота.")
        return

    try:
        chat_id = resolve_target_chat_id(update, context.args)
    except ValueError:
        await message.reply_text("chat_id должен быть целым числом.")
        return

    if chat_id is None:
        await message.reply_text("Укажите chat_id или вызовите команду внутри группового чата.")
        return

    config: BotConfig = context.application.bot_data["config"]
    group = config.get_group(chat_id)
    if not group:
        await message.reply_text(f"Чат {chat_id} не найден в конфигурации.")
        return

    try:
        await apply_chat_state(context.application, group, is_open, reason="manual command")
    except TelegramError as exc:
        LOGGER.exception("Failed to update chat permissions for %s", group.chat_id)
        await message.reply_text(f"Не удалось изменить права чата: {exc.message}")
        return

    state = "открыт" if is_open else "закрыт"
    await message.reply_text(f"Чат '{group.title}' {state} для сообщений.")


async def reload_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return

    if not await is_authorized(update, context):
        await message.reply_text("Эта команда доступна только администраторам чата или владельцам бота.")
        return

    config_path: Path = context.application.bot_data["config_path"]
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        await message.reply_text(f"Конфигурация не загружена: {exc}")
        return

    context.application.bot_data["config"] = config
    context.application.bot_data["chat_states"] = {}
    schedule_enforcement(context.application, config)
    await message.reply_text(f"Конфигурация перечитана: {len(config.groups)} чат(ов).")


async def enforce_schedules(context: ContextTypes.DEFAULT_TYPE) -> None:
    config: BotConfig = context.application.bot_data["config"]
    now = datetime.now(timezone.utc)

    for group in config.groups:
        desired_state = group.is_open_at(now)
        if context.application.bot_data["chat_states"].get(group.chat_id) == desired_state:
            continue

        try:
            await apply_chat_state(context.application, group, desired_state, reason="schedule")
        except TelegramError:
            LOGGER.exception("Failed to enforce schedule for chat %s", group.chat_id)


async def apply_chat_state(
    application: Application,
    group: ChatSchedule,
    is_open: bool,
    *,
    reason: str,
) -> None:
    await application.bot.set_chat_permissions(
        chat_id=group.chat_id,
        permissions=build_permissions(is_open),
        use_independent_chat_permissions=True,
    )
    application.bot_data["chat_states"][group.chat_id] = is_open
    LOGGER.info(
        "Chat %s (%s) permissions changed to %s by %s",
        group.chat_id,
        group.title,
        "open" if is_open else "closed",
        reason,
    )


def build_permissions(is_open: bool) -> ChatPermissions:
    return ChatPermissions(
        can_send_messages=is_open,
        can_send_audios=is_open,
        can_send_documents=is_open,
        can_send_photos=is_open,
        can_send_videos=is_open,
        can_send_video_notes=is_open,
        can_send_voice_notes=is_open,
        can_send_polls=is_open,
        can_send_other_messages=is_open,
        can_add_web_page_previews=is_open,
    )


def schedule_enforcement(application: Application, config: BotConfig) -> None:
    if not application.job_queue:
        raise RuntimeError("JobQueue is unavailable. Install dependency with the 'job-queue' extra.")

    for job in application.job_queue.get_jobs_by_name("enforce_schedules"):
        job.schedule_removal()

    application.job_queue.run_repeating(
        enforce_schedules,
        interval=config.check_interval_seconds,
        first=1,
        name="enforce_schedules",
    )


async def is_authorized(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    chat = update.effective_chat
    owner_ids: frozenset[int] = context.application.bot_data["owner_ids"]

    if not user:
        return False
    if user.id in owner_ids:
        return True
    if not chat or chat.type not in GROUP_CHAT_TYPES:
        return False

    member = await context.bot.get_chat_member(chat.id, user.id)
    return member.status in {"administrator", "creator"}


def resolve_target_chat_id(update: Update, args: list[str]) -> int | None:
    if args:
        return int(args[0])

    chat = update.effective_chat
    if chat and chat.type in GROUP_CHAT_TYPES:
        return chat.id
    return None


def format_group_status(group: ChatSchedule, now: datetime) -> str:
    state = "открыт" if group.is_open_at(now) else "закрыт"
    days = ", ".join(WEEKDAY_NAMES[day] for day in sorted(group.days))
    return (
        f"{group.title} ({group.chat_id})\n"
        f"Сейчас по расписанию: {state}\n"
        f"Время: {group.open_at:%H:%M}-{group.close_at:%H:%M} {group.timezone.key}\n"
        f"Дни недели: {days}"
    )


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    LOGGER.exception("Unhandled bot error while processing update %s", update, exc_info=context.error)


if __name__ == "__main__":
    main()
