from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from telegram import ChatPermissions, Update
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from telegram_admin_bot.config import ChatSchedule, ConfigError, load_admin_ids, parse_days, parse_time
from telegram_admin_bot.storage import ScheduleStore


LOGGER = logging.getLogger(__name__)
GROUP_CHAT_TYPES = {"group", "supergroup"}
ACTIVE_BOT_STATUSES = {"member", "administrator"}
INACTIVE_BOT_STATUSES = {"left", "kicked"}
WEEKDAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_CHECK_INTERVAL_SECONDS = 60
PLACEHOLDER_ADMIN_ID = 123456789
CLOSED_CHAT_DM = "привет, ты че охуел? ты время видел?"


def main() -> None:
    configure_logging()

    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN environment variable is required")

    admins_path = Path(os.environ.get("BOT_ADMINS_FILE", "config/admins.json"))
    seed_admin_ids = load_admin_ids(admins_path)
    store = ScheduleStore(os.environ.get("BOT_DB", "data/bot.sqlite3"))
    admin_ids = store.ensure_admins(seed_admin_ids)
    check_interval = parse_check_interval(os.environ.get("CHECK_INTERVAL_SECONDS"))

    application = ApplicationBuilder().token(token).build()
    application.bot_data["admins_path"] = admins_path
    application.bot_data["admin_ids"] = admin_ids
    application.bot_data["store"] = store
    application.bot_data["check_interval_seconds"] = check_interval
    application.bot_data["chat_states"] = {}

    application.add_handler(ChatMemberHandler(bot_membership_changed, ChatMemberHandler.MY_CHAT_MEMBER))
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", start_command))
    application.add_handler(CommandHandler("setup", setup_command))
    application.add_handler(CommandHandler("status", status_command))
    application.add_handler(CommandHandler("schedule", status_command))
    application.add_handler(CommandHandler("chats", chats_command))
    application.add_handler(CommandHandler("open", open_command))
    application.add_handler(CommandHandler("close", close_command))
    application.add_handler(CommandHandler("remove", remove_command))
    application.add_handler(CommandHandler("leave", leave_command))
    application.add_handler(CommandHandler("admins", admins_command))
    application.add_handler(CommandHandler("add_admin", add_admin_command))
    application.add_handler(CommandHandler("remove_admin", remove_admin_command))
    application.add_handler(CommandHandler("reload_admins", reload_admins_command))
    application.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.COMMAND, unmanaged_group_command))
    application.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & ~filters.COMMAND & ~filters.StatusUpdate.ALL,
            closed_chat_message,
        )
    )
    application.add_error_handler(error_handler)

    schedule_enforcement(application)

    LOGGER.info("Starting Telegram admin bot with %s trusted admin(s)", len(admin_ids))
    application.run_polling(allowed_updates=Update.ALL_TYPES)


def configure_logging() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # httpx logs full request URLs, which include the bot token path segment.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def parse_check_interval(raw_value: str | None) -> int:
    if not raw_value:
        return DEFAULT_CHECK_INTERVAL_SECONDS

    interval = int(raw_value)
    if interval < 10:
        raise ConfigError("CHECK_INTERVAL_SECONDS must be >= 10")
    return interval


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not message:
        return
    if await leave_if_unmanaged_and_untrusted(update, context):
        return

    bootstrap_note = ""
    if chat and chat.type == "private" and user:
        bootstrap_note = await maybe_bootstrap_admin(context, user.id)
        bootstrap_note = f"\n\nВаш Telegram user ID: `{user.id}`.{bootstrap_note}"

    await message.reply_text(
        "Я бот-администратор для групповых чатов.\n\n"
        "Настройка выполняется командами бота:\n"
        "/setup 08:00 23:00 Europe/Moscow mon,tue,wed,thu,fri - сохранить расписание текущего чата\n"
        "/status - показать расписание\n"
        "/open - открыть текущий чат вручную\n"
        "/close - закрыть текущий чат вручную\n"
        "/leave - удалить чат из управления и выйти\n\n"
        "В личке доверенным администраторам доступны:\n"
        "/chats, /remove <chat_id>, /admins, /add_admin <user_id>, "
        "/remove_admin <user_id>, /reload_admins."
        f"{bootstrap_note}",
        parse_mode="Markdown",
    )


async def setup_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat:
        return
    if chat.type not in GROUP_CHAT_TYPES:
        await message.reply_text("Команду /setup нужно вызвать внутри группового чата.")
        return
    if not await is_trusted_group_admin(update, context):
        store: ScheduleStore = context.application.bot_data["store"]
        if store.get_schedule(chat.id):
            await message.reply_text("Только доверенный администратор может настраивать чат.")
        else:
            await reject_untrusted_group(update, context, "Только доверенный администратор может настраивать чат.")
        return
    if len(context.args) < 3:
        await message.reply_text(
            "Формат: /setup <open_at> <close_at> <timezone> [days]\n"
            "Пример: /setup 08:00 23:00 Europe/Moscow mon,tue,wed,thu,fri"
        )
        return
    if not await bot_can_restrict_members(chat.id, context):
        await message.reply_text("Сначала назначьте меня администратором с правом ограничивать участников.")
        return

    try:
        schedule = build_schedule_from_args(chat.id, chat.title or str(chat.id), context.args)
    except ConfigError as exc:
        await message.reply_text(f"Не удалось сохранить расписание: {exc}")
        return

    store: ScheduleStore = context.application.bot_data["store"]
    store.upsert_schedule(schedule)
    context.application.bot_data["chat_states"].pop(chat.id, None)
    await message.reply_text("Расписание сохранено.\n\n" + format_group_status(schedule, datetime.now(timezone.utc)))


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    if await leave_if_unmanaged_and_untrusted(update, context):
        return

    store: ScheduleStore = context.application.bot_data["store"]
    now = datetime.now(timezone.utc)
    try:
        chat_id = resolve_target_chat_id(update, context.args)
    except ValueError:
        await message.reply_text("chat_id должен быть целым числом.")
        return

    if chat_id is None:
        if not await is_trusted_admin(update, context):
            await message.reply_text("В личке эта команда доступна только доверенным администраторам.")
            return
        schedules = store.list_schedules()
        if not schedules:
            await message.reply_text("Пока нет настроенных чатов.")
            return
        await message.reply_text("\n\n".join(format_group_status(group, now) for group in schedules))
        return

    group = store.get_schedule(chat_id)
    if not group:
        await message.reply_text(f"Чат {chat_id} не настроен.")
        return
    await message.reply_text(format_group_status(group, now))


async def chats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    if not await is_trusted_admin(update, context):
        await message.reply_text("Команда доступна только доверенным администраторам.")
        return

    store: ScheduleStore = context.application.bot_data["store"]
    schedules = store.list_schedules()
    if not schedules:
        await message.reply_text("Пока нет настроенных чатов.")
        return

    await message.reply_text("\n".join(f"{item.title}: {item.chat_id}" for item in schedules))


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
    if await leave_if_unmanaged_and_untrusted(update, context):
        return
    if not await is_authorized_command_user(update, context):
        await message.reply_text("Эта команда доступна только доверенным администраторам.")
        return

    try:
        chat_id = resolve_target_chat_id(update, context.args)
    except ValueError:
        await message.reply_text("chat_id должен быть целым числом.")
        return

    if chat_id is None:
        await message.reply_text("Укажите chat_id или вызовите команду внутри группового чата.")
        return

    store: ScheduleStore = context.application.bot_data["store"]
    group = store.get_schedule(chat_id)
    if not group:
        await message.reply_text(f"Чат {chat_id} не настроен.")
        return

    try:
        await apply_chat_state(context.application, group, is_open, reason="manual command")
    except TelegramError as exc:
        LOGGER.exception("Failed to update chat permissions for %s", group.chat_id)
        await message.reply_text(f"Не удалось изменить права чата: {exc.message}")
        return

    state = "открыт" if is_open else "закрыт"
    await message.reply_text(f"Чат '{group.title}' {state} для сообщений.")


async def remove_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await remove_or_leave_chat(update, context, delete_schedule=True)


async def leave_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await remove_or_leave_chat(update, context, delete_schedule=True)


async def remove_or_leave_chat(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    delete_schedule: bool,
) -> None:
    message = update.effective_message
    if not message:
        return
    if not await is_authorized_command_user(update, context):
        await message.reply_text("Эта команда доступна только доверенным администраторам.")
        return

    try:
        chat_id = resolve_target_chat_id(update, context.args)
    except ValueError:
        await message.reply_text("chat_id должен быть целым числом.")
        return
    if chat_id is None:
        await message.reply_text("Укажите chat_id или вызовите команду внутри группового чата.")
        return

    store: ScheduleStore = context.application.bot_data["store"]
    if delete_schedule:
        store.delete_schedule(chat_id)
        context.application.bot_data["chat_states"].pop(chat_id, None)

    await message.reply_text(f"Удаляю чат {chat_id} из управления и выхожу.")
    try:
        await context.bot.leave_chat(chat_id)
    except TelegramError as exc:
        await message.reply_text(f"Настройки удалены, но выйти из чата не удалось: {exc.message}")


async def admins_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    if not await is_trusted_admin(update, context):
        await message.reply_text("Команда доступна только доверенным администраторам.")
        return

    admin_ids = sorted(context.application.bot_data["admin_ids"])
    lines = "\n".join(str(admin_id) for admin_id in admin_ids)
    await message.reply_text(f"Доверенные администраторы ({len(admin_ids)}):\n{lines}")


async def add_admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    if not await is_trusted_admin(update, context):
        await message.reply_text("Команда доступна только доверенным администраторам.")
        return

    try:
        user_id = parse_user_id_arg(context.args)
    except ValueError as exc:
        await message.reply_text(str(exc))
        return

    store: ScheduleStore = context.application.bot_data["store"]
    added = store.add_admin(user_id)
    refresh_admin_ids(context)
    if added:
        await message.reply_text(f"Администратор {user_id} добавлен.")
    else:
        await message.reply_text(f"Пользователь {user_id} уже является доверенным администратором.")


async def remove_admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    if not await is_trusted_admin(update, context):
        await message.reply_text("Команда доступна только доверенным администраторам.")
        return

    try:
        user_id = parse_user_id_arg(context.args)
    except ValueError as exc:
        await message.reply_text(str(exc))
        return

    admin_ids: frozenset[int] = context.application.bot_data["admin_ids"]
    if user_id not in admin_ids:
        await message.reply_text(f"Пользователь {user_id} не является доверенным администратором.")
        return
    if len(admin_ids) <= 1:
        await message.reply_text("Нельзя удалить последнего доверенного администратора.")
        return

    store: ScheduleStore = context.application.bot_data["store"]
    store.remove_admin(user_id)
    refresh_admin_ids(context)
    await message.reply_text(f"Администратор {user_id} удален.")


async def maybe_bootstrap_admin(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> str:
    """Promote the first private /start user when only the placeholder admin is configured."""
    admin_ids: frozenset[int] = context.application.bot_data["admin_ids"]
    if admin_ids != frozenset({PLACEHOLDER_ADMIN_ID}):
        return ""
    if user_id == PLACEHOLDER_ADMIN_ID:
        return ""

    store: ScheduleStore = context.application.bot_data["store"]
    admins_path: Path = context.application.bot_data["admins_path"]
    payload = {"admin_user_ids": [user_id]}
    admins_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    store.remove_admin(PLACEHOLDER_ADMIN_ID)
    store.add_admin(user_id)
    context.application.bot_data["admin_ids"] = frozenset({user_id})
    LOGGER.info("Bootstrapped trusted admin from placeholder: %s", user_id)
    return (
        "\nВы зарегистрированы как первый доверенный администратор. "
        "Теперь можно добавлять бота в группы и выполнять /setup."
    )


async def reload_admins_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    if not await is_trusted_admin(update, context):
        await message.reply_text("Команда доступна только доверенным администраторам.")
        return

    admins_path: Path = context.application.bot_data["admins_path"]
    store: ScheduleStore = context.application.bot_data["store"]
    try:
        seed_admin_ids = load_admin_ids(admins_path)
    except ConfigError as exc:
        await message.reply_text(f"Список администраторов не загружен: {exc}")
        return

    admin_ids = store.ensure_admins(seed_admin_ids)
    context.application.bot_data["admin_ids"] = admin_ids
    await message.reply_text(
        "Список доверенных администраторов обновлен из файла и базы: "
        f"{len(admin_ids)}."
    )


def refresh_admin_ids(context: ContextTypes.DEFAULT_TYPE) -> frozenset[int]:
    store: ScheduleStore = context.application.bot_data["store"]
    admin_ids = store.list_admins()
    context.application.bot_data["admin_ids"] = admin_ids
    return admin_ids


def parse_user_id_arg(args: list[str] | tuple[str, ...]) -> int:
    if len(args) != 1:
        raise ValueError("Формат: /add_admin <user_id> или /remove_admin <user_id>")
    try:
        user_id = int(args[0])
    except ValueError as exc:
        raise ValueError("user_id должен быть целым числом.") from exc
    if user_id <= 0:
        raise ValueError("user_id должен быть положительным числом.")
    return user_id


async def closed_chat_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    message = update.effective_message
    user = update.effective_user
    if not chat or not message or not user or chat.type not in GROUP_CHAT_TYPES:
        return
    if user.is_bot:
        return

    store: ScheduleStore = context.application.bot_data["store"]
    schedule = store.get_schedule(chat.id)
    if not schedule:
        return
    if is_chat_currently_open(context, schedule):
        return

    member = await context.bot.get_chat_member(chat.id, user.id)
    if member.status in {"administrator", "creator"}:
        return

    try:
        await message.delete()
    except TelegramError:
        LOGGER.exception("Failed to delete message %s in closed chat %s", message.message_id, chat.id)
        return

    try:
        await context.bot.send_message(chat_id=user.id, text=CLOSED_CHAT_DM)
    except TelegramError as exc:
        LOGGER.info("Could not DM user %s about closed chat %s: %s", user.id, chat.id, exc)


def is_chat_currently_open(context: ContextTypes.DEFAULT_TYPE, schedule: ChatSchedule) -> bool:
    cached = context.application.bot_data["chat_states"].get(schedule.chat_id)
    if cached is not None:
        return bool(cached)
    return schedule.is_open_at(datetime.now(timezone.utc))


async def unmanaged_group_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await leave_if_unmanaged_and_untrusted(update, context)


async def bot_membership_changed(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    event = update.my_chat_member
    if not event or event.chat.type not in GROUP_CHAT_TYPES:
        return

    chat_id = event.chat.id
    new_status = event.new_chat_member.status
    old_status = event.old_chat_member.status
    store: ScheduleStore = context.application.bot_data["store"]

    if new_status in INACTIVE_BOT_STATUSES:
        store.delete_schedule(chat_id)
        context.application.bot_data["chat_states"].pop(chat_id, None)
        LOGGER.info("Bot was removed from chat %s; schedule deleted", chat_id)
        return

    if old_status in INACTIVE_BOT_STATUSES and new_status in ACTIVE_BOT_STATUSES:
        actor = event.from_user
        if not actor or actor.id not in context.application.bot_data["admin_ids"]:
            LOGGER.info("Leaving unauthorized chat %s added by user %s", chat_id, actor.id if actor else None)
            await safe_send_message(
                context,
                chat_id,
                "Меня может добавлять только доверенный администратор. Выхожу из чата.",
            )
            await leave_chat_and_forget(context, chat_id)
            return

        await safe_send_message(
            context,
            chat_id,
            "Я добавлен в чат. Доверенный администратор должен назначить меня админом "
            "и выполнить /setup 08:00 23:00 Europe/Moscow.",
        )


async def enforce_schedules(context: ContextTypes.DEFAULT_TYPE) -> None:
    store: ScheduleStore = context.application.bot_data["store"]
    now = datetime.now(timezone.utc)

    for group in store.list_schedules():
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
    # Keep send permissions enabled even when closed so the bot can see messages,
    # delete them, and DM the sender. Closed state is enforced by closed_chat_message.
    await application.bot.set_chat_permissions(
        chat_id=group.chat_id,
        permissions=build_permissions(True),
        use_independent_chat_permissions=True,
    )
    application.bot_data["chat_states"][group.chat_id] = is_open
    LOGGER.info(
        "Chat %s (%s) marked %s by %s",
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


def schedule_enforcement(application: Application) -> None:
    if not application.job_queue:
        raise RuntimeError("JobQueue is unavailable. Install dependency with the 'job-queue' extra.")

    application.job_queue.run_repeating(
        enforce_schedules,
        interval=application.bot_data["check_interval_seconds"],
        first=1,
        name="enforce_schedules",
    )


async def is_authorized_command_user(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    chat = update.effective_chat
    if chat and chat.type in GROUP_CHAT_TYPES:
        return await is_trusted_group_admin(update, context)
    return await is_trusted_admin(update, context)


async def is_trusted_group_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not await is_trusted_admin(update, context):
        return False

    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user or chat.type not in GROUP_CHAT_TYPES:
        return False

    member = await context.bot.get_chat_member(chat.id, user.id)
    return member.status in {"administrator", "creator"}


async def is_trusted_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    admin_ids: frozenset[int] = context.application.bot_data["admin_ids"]
    return bool(user and user.id in admin_ids)


async def bot_can_restrict_members(chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    bot_user = await context.bot.get_me()
    member = await context.bot.get_chat_member(chat_id, bot_user.id)
    return member.status == "administrator" and bool(getattr(member, "can_restrict_members", False))


async def leave_if_unmanaged_and_untrusted(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    chat = update.effective_chat
    if not chat or chat.type not in GROUP_CHAT_TYPES:
        return False

    store: ScheduleStore = context.application.bot_data["store"]
    if store.get_schedule(chat.id):
        return False
    if await is_trusted_admin(update, context):
        return False

    await reject_untrusted_group(update, context, "Этот чат не настроен доверенным администратором.")
    return True


async def reject_untrusted_group(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    chat = update.effective_chat
    message = update.effective_message
    if not chat:
        return

    if message:
        try:
            await message.reply_text(f"{text} Выхожу из чата.")
        except TelegramError:
            LOGGER.exception("Failed to send rejection message to chat %s", chat.id)
    await leave_chat_and_forget(context, chat.id)


async def leave_chat_and_forget(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    store: ScheduleStore = context.application.bot_data["store"]
    store.delete_schedule(chat_id)
    context.application.bot_data["chat_states"].pop(chat_id, None)
    await context.bot.leave_chat(chat_id)


async def safe_send_message(context: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str) -> None:
    try:
        await context.bot.send_message(chat_id=chat_id, text=text)
    except TelegramError:
        LOGGER.exception("Failed to send message to chat %s", chat_id)


def build_schedule_from_args(chat_id: int, title: str, args: list[str] | tuple[str, ...]) -> ChatSchedule:
    try:
        open_at = parse_time(args[0])
        close_at = parse_time(args[1])
        timezone = ZoneInfo(args[2])
        days = parse_days_from_args(args[3:])
    except ZoneInfoNotFoundError as exc:
        raise ConfigError(f"Unknown timezone: {args[2]}") from exc
    except (IndexError, ValueError) as exc:
        raise ConfigError("Use time format HH:MM and a valid IANA timezone") from exc

    return ChatSchedule(
        chat_id=chat_id,
        title=title,
        timezone=timezone,
        open_at=open_at,
        close_at=close_at,
        days=days,
    )


def parse_days_from_args(args: list[str] | tuple[str, ...]) -> frozenset[int]:
    if not args:
        return frozenset(range(7))
    values = " ".join(args).replace(",", " ").split()
    return parse_days(values)


def resolve_target_chat_id(update: Update, args: list[str] | tuple[str, ...]) -> int | None:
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
