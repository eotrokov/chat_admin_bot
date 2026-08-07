from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from telegram import (
    ChatPermissions,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from telegram_admin_bot.config import (
    CLOSE_MODE_LABELS,
    ChatSchedule,
    ConfigError,
    TimeWindow,
    load_admin_ids,
    parse_bool_arg,
    parse_close_mode,
    parse_days,
    parse_time,
    parse_windows,
)
from telegram_admin_bot.storage import ScheduleStore


LOGGER = logging.getLogger(__name__)
GROUP_CHAT_TYPES = {"group", "supergroup"}
ACTIVE_BOT_STATUSES = {"member", "administrator"}
INACTIVE_BOT_STATUSES = {"left", "kicked"}
WEEKDAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_CHECK_INTERVAL_SECONDS = 60
PRIVATE_STRANGER_REPLY = "Привет. Давай дружить!"
CALLBACK_PREFIX = "menu:"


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
    application.add_handler(MessageHandler(filters.ChatType.PRIVATE, private_non_admin_gate), group=-1)
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", start_command))
    application.add_handler(CommandHandler("menu", menu_command))
    application.add_handler(CommandHandler("setup", setup_command))
    application.add_handler(CommandHandler("windows", windows_command))
    application.add_handler(CommandHandler("mode", mode_command))
    application.add_handler(CommandHandler("announce", announce_command))
    application.add_handler(CommandHandler("pause", pause_command))
    application.add_handler(CommandHandler("resume", resume_command))
    application.add_handler(CommandHandler("whitelist", whitelist_command))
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
    application.add_handler(CallbackQueryHandler(menu_callback, pattern=f"^{CALLBACK_PREFIX}"))
    application.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.COMMAND, unmanaged_group_command))
    application.add_error_handler(error_handler)

    schedule_enforcement(application)

    LOGGER.info("Starting Telegram admin bot with %s trusted admin(s)", len(admin_ids))
    application.run_polling(allowed_updates=Update.ALL_TYPES)


def configure_logging() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def parse_check_interval(raw_value: str | None) -> int:
    if not raw_value:
        return DEFAULT_CHECK_INTERVAL_SECONDS

    interval = int(raw_value)
    if interval < 10:
        raise ConfigError("CHECK_INTERVAL_SECONDS must be >= 10")
    return interval


async def private_non_admin_gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Reply friendly to private non-admins and stop further handlers."""
    chat = update.effective_chat
    message = update.effective_message
    if not chat or chat.type != "private" or not message:
        return
    if await is_trusted_admin(update, context):
        return

    await message.reply_text(PRIVATE_STRANGER_REPLY)
    raise ApplicationHandlerStop


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat = update.effective_chat
    if not message:
        return
    if await leave_if_unmanaged_and_untrusted(update, context):
        return

    help_text = (
        "Я бот-администратор для групповых чатов.\n\n"
        "В группе:\n"
        "/setup 08:00 23:00 Europe/Moscow mon,tue,wed,thu,fri - расписание\n"
        "/windows 08:00-13:00 18:00-22:00 - несколько окон\n"
        "/mode readonly|text - режим закрытия\n"
        "/announce on|off - сообщения при открытии/закрытии\n"
        "/pause /resume - пауза авторасписания\n"
        "/whitelist add|remove|list <user_id> - кто может писать ночью\n"
        "/status /open /close /leave\n\n"
        "В личке:\n"
        "/menu - кнопки управления чатами\n"
        "/chats /status /open /close /remove\n"
        "/admins /add_admin /remove_admin /reload_admins"
    )

    if chat and chat.type == "private" and await is_trusted_admin(update, context):
        await message.reply_text(help_text, reply_markup=build_chats_keyboard(context))
        return

    await message.reply_text(help_text)


async def menu_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    if not await is_trusted_admin(update, context):
        await message.reply_text("Команда доступна только доверенным администраторам.")
        return

    store: ScheduleStore = context.application.bot_data["store"]
    if not store.list_schedules():
        await message.reply_text("Пока нет настроенных чатов.")
        return

    await message.reply_text("Выберите чат:", reply_markup=build_chats_keyboard(context))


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

    store: ScheduleStore = context.application.bot_data["store"]
    existing = store.get_schedule(chat.id)
    try:
        schedule = build_schedule_from_args(
            chat.id,
            chat.title or str(chat.id),
            context.args,
            existing=existing,
        )
    except ConfigError as exc:
        await message.reply_text(f"Не удалось сохранить расписание: {exc}")
        return

    store.upsert_schedule(schedule)
    context.application.bot_data["chat_states"].pop(chat.id, None)
    await message.reply_text("Расписание сохранено.\n\n" + format_group_status(schedule, datetime.now(timezone.utc)))


async def windows_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    group = await require_managed_group_for_settings(update, context)
    if group is None:
        return
    if not context.args:
        await message.reply_text(
            "Формат: /windows 08:00-13:00 18:00-22:00\n"
            "Или: /windows 08:00 13:00 18:00 22:00"
        )
        return

    try:
        windows = parse_windows(context.args)
    except ConfigError as exc:
        await message.reply_text(f"Не удалось обновить окна: {exc}")
        return

    updated = group.with_updates(windows=windows)
    store: ScheduleStore = context.application.bot_data["store"]
    store.upsert_schedule(updated)
    context.application.bot_data["chat_states"].pop(updated.chat_id, None)
    await message.reply_text("Окна обновлены.\n\n" + format_group_status(updated, datetime.now(timezone.utc)))


async def mode_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    group = await require_managed_group_for_settings(update, context)
    if group is None:
        return
    if not context.args:
        await message.reply_text(
            "Формат: /mode readonly|text\n"
            "readonly - полный запрет\n"
            "text - только текст без медиа и ссылок"
        )
        return

    try:
        close_mode = parse_close_mode(context.args[0])
    except ConfigError as exc:
        await message.reply_text(str(exc))
        return

    updated = group.with_updates(close_mode=close_mode)
    store: ScheduleStore = context.application.bot_data["store"]
    store.upsert_schedule(updated)
    context.application.bot_data["chat_states"].pop(updated.chat_id, None)
    await message.reply_text(
        f"Режим закрытия: {CLOSE_MODE_LABELS[close_mode]}.\n\n"
        + format_group_status(updated, datetime.now(timezone.utc))
    )


async def announce_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    group = await require_managed_group_for_settings(update, context)
    if group is None:
        return
    if not context.args:
        await message.reply_text("Формат: /announce on|off")
        return

    try:
        announce = parse_bool_arg(context.args[0])
    except ConfigError as exc:
        await message.reply_text(str(exc))
        return

    updated = group.with_updates(announce=announce)
    store: ScheduleStore = context.application.bot_data["store"]
    store.upsert_schedule(updated)
    state = "включены" if announce else "выключены"
    await message.reply_text(f"Объявления при открытии/закрытии {state}.")


async def pause_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await set_paused_command(update, context, paused=True)


async def resume_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await set_paused_command(update, context, paused=False)


async def set_paused_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    paused: bool,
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

    updated = group.with_updates(paused=paused)
    store.upsert_schedule(updated)
    if paused:
        await message.reply_text(
            f"Авторасписание для '{updated.title}' поставлено на паузу. "
            "Ручные /open и /close продолжают работать."
        )
        return

    context.application.bot_data["chat_states"].pop(updated.chat_id, None)
    await message.reply_text(f"Авторасписание для '{updated.title}' снова активно.")


async def whitelist_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    group = await require_managed_group_for_settings(update, context)
    if group is None:
        return

    if not context.args:
        await message.reply_text(format_whitelist(group))
        return

    action = context.args[0].lower()
    store: ScheduleStore = context.application.bot_data["store"]

    if action in {"list", "show"}:
        await message.reply_text(format_whitelist(group))
        return

    if action not in {"add", "remove", "del", "delete"}:
        await message.reply_text("Формат: /whitelist add|remove|list <user_id>")
        return

    if len(context.args) != 2:
        await message.reply_text("Формат: /whitelist add|remove <user_id>")
        return

    try:
        user_id = int(context.args[1])
    except ValueError:
        await message.reply_text("user_id должен быть целым числом.")
        return
    if user_id <= 0:
        await message.reply_text("user_id должен быть положительным числом.")
        return

    whitelist = set(group.whitelist)
    if action == "add":
        whitelist.add(user_id)
        updated = group.with_updates(whitelist=frozenset(whitelist))
        store.upsert_schedule(updated)
        context.application.bot_data["chat_states"].pop(updated.chat_id, None)
        await message.reply_text(f"Пользователь {user_id} добавлен в whitelist.")
        return

    if user_id not in whitelist:
        await message.reply_text(f"Пользователя {user_id} нет в whitelist.")
        return

    whitelist.remove(user_id)
    updated = group.with_updates(whitelist=frozenset(whitelist))
    store.upsert_schedule(updated)
    context.application.bot_data["chat_states"].pop(updated.chat_id, None)
    await message.reply_text(f"Пользователь {user_id} удален из whitelist.")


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

    lines = "\n".join(f"{item.title}: {item.chat_id}" for item in schedules)
    await message.reply_text(lines, reply_markup=build_chats_keyboard(context))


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
        await notify_admins_about_error(context.application, group, exc)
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


async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    await query.answer()

    if not await is_trusted_admin(update, context):
        await query.edit_message_text(PRIVATE_STRANGER_REPLY)
        return

    payload = query.data[len(CALLBACK_PREFIX) :]
    parts = payload.split(":")
    action = parts[0]
    store: ScheduleStore = context.application.bot_data["store"]

    if action == "home":
        await query.edit_message_text("Выберите чат:", reply_markup=build_chats_keyboard(context))
        return

    if action == "chat" and len(parts) == 2:
        chat_id = int(parts[1])
        group = store.get_schedule(chat_id)
        if not group:
            await query.edit_message_text("Чат больше не настроен.", reply_markup=build_chats_keyboard(context))
            return
        await query.edit_message_text(
            format_group_status(group, datetime.now(timezone.utc)),
            reply_markup=build_chat_actions_keyboard(chat_id, group.paused),
        )
        return

    if action in {"open", "close", "pause", "resume", "status"} and len(parts) == 2:
        chat_id = int(parts[1])
        group = store.get_schedule(chat_id)
        if not group:
            await query.edit_message_text("Чат больше не настроен.", reply_markup=build_chats_keyboard(context))
            return

        if action == "status":
            await query.edit_message_text(
                format_group_status(group, datetime.now(timezone.utc)),
                reply_markup=build_chat_actions_keyboard(chat_id, group.paused),
            )
            return

        if action in {"pause", "resume"}:
            updated = group.with_updates(paused=(action == "pause"))
            store.upsert_schedule(updated)
            if action == "resume":
                context.application.bot_data["chat_states"].pop(chat_id, None)
            text = (
                f"Авторасписание для '{updated.title}' на паузе."
                if updated.paused
                else f"Авторасписание для '{updated.title}' снова активно."
            )
            await query.edit_message_text(
                text + "\n\n" + format_group_status(updated, datetime.now(timezone.utc)),
                reply_markup=build_chat_actions_keyboard(chat_id, updated.paused),
            )
            return

        is_open = action == "open"
        try:
            await apply_chat_state(context.application, group, is_open, reason="menu")
        except TelegramError as exc:
            await notify_admins_about_error(context.application, group, exc)
            await query.edit_message_text(
                f"Не удалось изменить права: {exc.message}",
                reply_markup=build_chat_actions_keyboard(chat_id, group.paused),
            )
            return

        state = "открыт" if is_open else "закрыт"
        fresh = store.get_schedule(chat_id) or group
        await query.edit_message_text(
            f"Чат '{fresh.title}' {state}.\n\n" + format_group_status(fresh, datetime.now(timezone.utc)),
            reply_markup=build_chat_actions_keyboard(chat_id, fresh.paused),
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
        if group.paused:
            continue

        desired_state = group.is_open_at(now)
        if context.application.bot_data["chat_states"].get(group.chat_id) == desired_state:
            continue

        try:
            await apply_chat_state(context.application, group, desired_state, reason="schedule")
        except TelegramError as exc:
            LOGGER.exception("Failed to enforce schedule for chat %s", group.chat_id)
            await notify_admins_about_error(context.application, group, exc)


async def apply_chat_state(
    application: Application,
    group: ChatSchedule,
    is_open: bool,
    *,
    reason: str,
) -> None:
    await application.bot.set_chat_permissions(
        chat_id=group.chat_id,
        permissions=build_permissions(is_open, close_mode=group.close_mode),
        use_independent_chat_permissions=True,
    )
    await sync_whitelist_permissions(application, group)
    application.bot_data["chat_states"][group.chat_id] = is_open
    LOGGER.info(
        "Chat %s (%s) permissions changed to %s by %s",
        group.chat_id,
        group.title,
        "open" if is_open else f"closed/{group.close_mode}",
        reason,
    )
    if group.announce:
        await send_state_announcement(application, group, is_open=is_open)


async def sync_whitelist_permissions(
    application: Application,
    group: ChatSchedule,
) -> None:
    if not group.whitelist:
        return

    # Whitelist users get explicit send rights so they can write while the chat
    # is closed. Passing all-true permissions also lifts prior restrictions.
    permissions = build_permissions(True, close_mode=group.close_mode)
    for user_id in group.whitelist:
        try:
            await application.bot.restrict_chat_member(
                chat_id=group.chat_id,
                user_id=user_id,
                permissions=permissions,
            )
        except TelegramError:
            LOGGER.exception(
                "Failed to sync whitelist user %s in chat %s",
                user_id,
                group.chat_id,
            )


async def send_state_announcement(
    application: Application,
    group: ChatSchedule,
    *,
    is_open: bool,
) -> None:
    if is_open:
        text = f"Чат открыт по расписанию ({group.timezone.key})."
    else:
        text = (
            f"Чат закрыт ({CLOSE_MODE_LABELS[group.close_mode]}). "
            f"Часовой пояс: {group.timezone.key}."
        )
    try:
        await application.bot.send_message(chat_id=group.chat_id, text=text)
    except TelegramError:
        LOGGER.exception("Failed to announce state change in chat %s", group.chat_id)


async def notify_admins_about_error(
    application: Application,
    group: ChatSchedule,
    error: TelegramError,
) -> None:
    admin_ids: frozenset[int] = application.bot_data["admin_ids"]
    text = (
        f"Не удалось изменить права чата '{group.title}' ({group.chat_id}): "
        f"{error.message}"
    )
    for admin_id in admin_ids:
        try:
            await application.bot.send_message(chat_id=admin_id, text=text)
        except TelegramError:
            LOGGER.exception("Failed to notify admin %s about permission error", admin_id)


def build_permissions(is_open: bool, *, close_mode: str = "readonly") -> ChatPermissions:
    if is_open:
        return ChatPermissions(
            can_send_messages=True,
            can_send_audios=True,
            can_send_documents=True,
            can_send_photos=True,
            can_send_videos=True,
            can_send_video_notes=True,
            can_send_voice_notes=True,
            can_send_polls=True,
            can_send_other_messages=True,
            can_add_web_page_previews=True,
        )

    if close_mode == "text":
        return ChatPermissions(
            can_send_messages=True,
            can_send_audios=False,
            can_send_documents=False,
            can_send_photos=False,
            can_send_videos=False,
            can_send_video_notes=False,
            can_send_voice_notes=False,
            can_send_polls=False,
            can_send_other_messages=False,
            can_add_web_page_previews=False,
        )

    return ChatPermissions(
        can_send_messages=False,
        can_send_audios=False,
        can_send_documents=False,
        can_send_photos=False,
        can_send_videos=False,
        can_send_video_notes=False,
        can_send_voice_notes=False,
        can_send_polls=False,
        can_send_other_messages=False,
        can_add_web_page_previews=False,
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


def build_chats_keyboard(context: ContextTypes.DEFAULT_TYPE) -> InlineKeyboardMarkup:
    store: ScheduleStore = context.application.bot_data["store"]
    rows = [
        [InlineKeyboardButton(text=f"{item.title}", callback_data=f"{CALLBACK_PREFIX}chat:{item.chat_id}")]
        for item in store.list_schedules()
    ]
    return InlineKeyboardMarkup(rows or [[InlineKeyboardButton(text="Нет чатов", callback_data=f"{CALLBACK_PREFIX}home")]])


def build_chat_actions_keyboard(chat_id: int, paused: bool) -> InlineKeyboardMarkup:
    pause_label = "Resume" if paused else "Pause"
    pause_action = "resume" if paused else "pause"
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Open", callback_data=f"{CALLBACK_PREFIX}open:{chat_id}"),
                InlineKeyboardButton("Close", callback_data=f"{CALLBACK_PREFIX}close:{chat_id}"),
            ],
            [
                InlineKeyboardButton("Status", callback_data=f"{CALLBACK_PREFIX}status:{chat_id}"),
                InlineKeyboardButton(pause_label, callback_data=f"{CALLBACK_PREFIX}{pause_action}:{chat_id}"),
            ],
            [InlineKeyboardButton("Все чаты", callback_data=f"{CALLBACK_PREFIX}home")],
        ]
    )


async def require_managed_group_for_settings(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> ChatSchedule | None:
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat:
        return None
    if chat.type not in GROUP_CHAT_TYPES:
        await message.reply_text("Эту команду нужно вызвать внутри группового чата.")
        return None
    if not await is_trusted_group_admin(update, context):
        store: ScheduleStore = context.application.bot_data["store"]
        if store.get_schedule(chat.id):
            await message.reply_text("Только доверенный администратор может настраивать чат.")
        else:
            await reject_untrusted_group(update, context, "Только доверенный администратор может настраивать чат.")
        return None

    store = context.application.bot_data["store"]
    group = store.get_schedule(chat.id)
    if not group:
        await message.reply_text("Сначала выполните /setup для этого чата.")
        return None
    return group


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


def build_schedule_from_args(
    chat_id: int,
    title: str,
    args: list[str] | tuple[str, ...],
    *,
    existing: ChatSchedule | None = None,
) -> ChatSchedule:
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
        windows=(TimeWindow(open_at=open_at, close_at=close_at),),
        days=days,
        close_mode=existing.close_mode if existing else "readonly",
        paused=existing.paused if existing else False,
        announce=existing.announce if existing else True,
        whitelist=existing.whitelist if existing else frozenset(),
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


def format_whitelist(group: ChatSchedule) -> str:
    if not group.whitelist:
        return "Whitelist пуст. Формат: /whitelist add <user_id>"
    users = ", ".join(str(user_id) for user_id in sorted(group.whitelist))
    return f"Whitelist ({len(group.whitelist)}): {users}"


def format_group_status(group: ChatSchedule, now: datetime) -> str:
    schedule_state = "открыт" if group.is_open_at(now) else "закрыт"
    days = ", ".join(WEEKDAY_NAMES[day] for day in sorted(group.days))
    windows = ", ".join(window.format() for window in group.windows)
    paused = "да" if group.paused else "нет"
    announce = "да" if group.announce else "нет"
    whitelist = ", ".join(str(user_id) for user_id in sorted(group.whitelist)) or "—"
    return (
        f"{group.title} ({group.chat_id})\n"
        f"Сейчас по расписанию: {schedule_state}\n"
        f"Пауза авторежима: {paused}\n"
        f"Окна: {windows} {group.timezone.key}\n"
        f"Дни недели: {days}\n"
        f"Режим закрытия: {CLOSE_MODE_LABELS[group.close_mode]}\n"
        f"Объявления: {announce}\n"
        f"Whitelist: {whitelist}"
    )


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    LOGGER.exception("Unhandled bot error while processing update %s", update, exc_info=context.error)


if __name__ == "__main__":
    main()
