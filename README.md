# Telegram Admin Bot

Python-бот для администрирования групповых чатов Telegram. Он открывает и закрывает отправку сообщений по расписанию, а настройка нужных чатов выполняется прямо через команды бота.

Стартовый список доверенных Telegram user ID задается в JSON-файле и при запуске сохраняется в SQLite. Дальше админов можно добавлять и удалять командами бота, без редеплоя и правки файлов.

## Что умеет бот

- открывать и закрывать чат для обычных участников по времени суток;
- настраивать расписание в группе командой `/setup`;
- хранить настройки чатов и список доверенных администраторов в SQLite;
- добавлять и удалять доверенных администраторов командами `/add_admin` и `/remove_admin`;
- вручную открывать/закрывать чат командами `/open` и `/close`;
- показывать список управляемых чатов через `/chats`;
- подтягивать администраторов из JSON-файла через `/reload_admins` без перезапуска;
- выходить из чатов, куда его добавил недоверенный пользователь.

Администраторы Telegram-группы не блокируются при закрытии чата, потому что бот меняет стандартные права обычных участников через `setChatPermissions`.

## Требования

- Python 3.11+.
- Токен бота от [@BotFather](https://t.me/BotFather).
- Бот должен быть администратором группы.
- У бота должно быть право **Ban users / Restrict members** (`can_restrict_members`), иначе он не сможет менять права отправки сообщений.

## Быстрый старт

### 1. Подготовьте файлы

```bash
cp .env.example .env
cp config/admins.example.json config/admins.json
```

### 2. Заполните `.env`

```dotenv
TELEGRAM_BOT_TOKEN=123456789:your-token
BOT_ADMINS_FILE=config/admins.json
BOT_DB=data/bot.sqlite3
CHECK_INTERVAL_SECONDS=60
LOG_LEVEL=INFO
```

Переменные:

| Переменная | Значение |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | Токен от BotFather. |
| `BOT_ADMINS_FILE` | Путь к JSON-файлу со стартовым списком доверенных администраторов. |
| `BOT_DB` | Путь к SQLite-файлу, где бот хранит расписания чатов и администраторов. |
| `CHECK_INTERVAL_SECONDS` | Как часто проверять расписание. Минимум 10 секунд. |
| `LOG_LEVEL` | Уровень логирования: `INFO`, `DEBUG`, `WARNING`. |

### 3. Укажите стартовых доверенных администраторов

В `config/admins.json` добавьте Telegram user ID людей, которым разрешено управлять ботом при первом запуске:

```json
{
  "admin_user_ids": [
    123456789,
    987654321
  ]
}
```

При старте бот переносит эти ID в SQLite. Позже новых администраторов можно добавлять командой `/add_admin` в личке с ботом, без изменения файла и без редеплоя.

Узнать свой Telegram user ID можно через любого бота, который показывает ID пользователя, например через диагностических ботов формата `userinfobot`.

### 4. Запустите бота

Локально:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e .
set -a
. .env
set +a
python3 -m telegram_admin_bot
```

Через Docker Compose:

```bash
cp .env.example .env
cp config/admins.example.json config/admins.json
# заполните TELEGRAM_BOT_TOKEN и admin_user_ids
docker compose up -d --build
docker compose logs -f bot
```

Через `docker run`:

```bash
docker build -t telegram-admin-bot .
docker run --env-file .env \
  -v "$(pwd)/config/admins.json:/app/config/admins.json:ro" \
  -v "$(pwd)/data:/app/data" \
  telegram-admin-bot
```

### 5. Добавьте бота в группу

1. Доверенный администратор добавляет бота в группу.
2. Назначает бота администратором группы.
3. Выдает право ограничивать участников.
4. В группе выполняет `/setup`.

Пример:

```text
/setup 08:00 23:00 Europe/Moscow mon,tue,wed,thu,fri,sat,sun
```

После этого бот будет открывать чат с 08:00 и закрывать в 23:00 по часовому поясу `Europe/Moscow`.

## Команды в группе

Команды настройки в группе доступны только пользователям, которые:

1. есть в списке доверенных администраторов бота;
2. являются администраторами этой Telegram-группы.

| Команда | Описание |
| --- | --- |
| `/setup <open_at> <close_at> <timezone> [days]` | Сохранить или обновить расписание текущего чата. |
| `/status` | Показать расписание текущего чата. |
| `/schedule` | То же самое, что `/status`. |
| `/open` | Открыть текущий чат вручную. |
| `/close` | Закрыть текущий чат вручную. |
| `/leave` | Удалить чат из базы бота и выйти из него. |

Ручное `/open` или `/close` действует до следующей проверки расписания, если расписание требует другое состояние.

## Команды в личке с ботом

Доступны только доверенным администраторам.

| Команда | Описание |
| --- | --- |
| `/chats` | Показать настроенные чаты и их `chat_id`. |
| `/status` | Показать расписания всех чатов. |
| `/open <chat_id>` | Открыть указанный чат вручную. |
| `/close <chat_id>` | Закрыть указанный чат вручную. |
| `/remove <chat_id>` | Удалить чат из базы бота и попросить бота выйти из него. |
| `/admins` | Показать список доверенных администраторов. |
| `/add_admin <user_id>` | Добавить доверенного администратора. |
| `/remove_admin <user_id>` | Удалить доверенного администратора. Нельзя удалить последнего. |
| `/reload_admins` | Подтянуть ID из `config/admins.json` в базу, не удаляя уже добавленных через бота. |

Пример:

```text
/add_admin 987654321
/admins
/remove_admin 987654321
```

## Формат `/setup`

```text
/setup <open_at> <close_at> <timezone> [days]
```

Примеры:

```text
/setup 08:00 23:00 Europe/Moscow
/setup 09:30 18:00 Asia/Yekaterinburg mon,tue,wed,thu,fri
/setup 22:00 06:00 Europe/Moscow fri,sat
```

Правила:

- время указывается в формате `HH:MM`;
- `open_at` включительно;
- `close_at` не включительно;
- если дни недели не указаны, расписание работает каждый день;
- если интервал переходит через полночь, бот учитывает день начала интервала.

Поддерживаемые дни недели:

- английские: `mon`, `tue`, `wed`, `thu`, `fri`, `sat`, `sun`;
- русские: `пн`, `вт`, `ср`, `чт`, `пт`, `сб`, `вс`;
- числа `0-6`, где `0` - понедельник.

## Автопокидание чатов

Бот сам выходит из чата в двух случаях:

1. его добавил пользователь, которого нет среди доверенных администраторов;
2. в ненастроенном чате команду боту отправил недоверенный пользователь.

Если доверенный администратор добавил бота, бот остается в чате и просит выполнить `/setup`.

## Где хранятся настройки

- `config/admins.json` - стартовый (seed) список доверенных администраторов.
- `data/bot.sqlite3` - база с расписаниями чатов и актуальным списком доверенных администраторов.

Чтобы полностью сбросить настройки чатов и динамически добавленных администраторов, остановите бота и удалите SQLite-файл из `BOT_DB`. После следующего запуска seed-админы снова подтянутся из `config/admins.json`.

## Деплой на VPS

Бот работает через long polling: публичный домен и HTTPS не нужны. Достаточно Linux-сервера с Docker.

### 1. Подготовьте сервер

На Ubuntu/Debian:

```bash
sudo bash deploy/setup-server.sh /opt/telegram-admin-bot
```

Скрипт ставит Docker и создаёт каталог приложения.

### 2. Один раз положите секреты на сервер

Сначала синхронизируйте код (скрипт остановится, пока нет секретов):

```bash
export DEPLOY_HOST=203.0.113.10
export DEPLOY_USER=ubuntu
./deploy/deploy.sh
```

Затем на сервере:

```bash
cd /opt/telegram-admin-bot
cp deploy/env.production.example .env
cp config/admins.example.json config/admins.json
nano .env                 # TELEGRAM_BOT_TOKEN
nano config/admins.json   # ваши Telegram user ID
```

`.env` и `config/admins.json` скриптом деплоя не перезаписываются.

### 3. Задеплойте с локальной машины

```bash
export DEPLOY_HOST=203.0.113.10
export DEPLOY_USER=ubuntu
# optional: export DEPLOY_SSH_KEY=~/.ssh/id_ed25519
# optional: export DEPLOY_PATH=/opt/telegram-admin-bot
./deploy/deploy.sh
```

Скрипт синхронизирует код по SSH, собирает образ и перезапускает контейнер через `docker compose`.

Проверка:

```bash
ssh "$DEPLOY_USER@$DEPLOY_HOST" 'cd /opt/telegram-admin-bot && docker compose ps && docker compose logs --tail=50 bot'
```

### 4. Автодеплой из GitHub Actions

В репозитории уже есть workflow `.github/workflows/deploy.yml`.

1. Один раз выполните шаги 1–2 на сервере (Docker + `.env` + `admins.json`).
2. В GitHub → Settings → Secrets and variables:
   - Secret `DEPLOY_SSH_KEY` — приватный SSH-ключ для сервера.
   - Variables: `DEPLOY_HOST`, `DEPLOY_USER`.
   - Опционально: `DEPLOY_PATH`, `DEPLOY_SSH_PORT`.
3. После этого каждый push в `main` (и ручной `workflow_dispatch`) выкатывает бота.

Если переменная `DEPLOY_HOST` не задана, job деплоя пропускается.

### Обновление админов без редеплоя

В личке с ботом:

```text
/add_admin 123456789
/admins
```

Либо измените `config/admins.json` на сервере и выполните `/reload_admins` (подтянет ID из файла, не удаляя уже добавленных через бота).

## Разработка

Установка dev-зависимостей и запуск проверок:

```bash
pip install -e ".[dev]"
pytest
python3 -m compileall telegram_admin_bot tests
```

## Частые проблемы

### Бот не закрывает чат

Проверьте, что бот назначен администратором группы и имеет право ограничивать участников.

### `/setup` отвечает ошибкой про timezone

Используйте IANA timezone, например:

- `Europe/Moscow`
- `Asia/Yekaterinburg`
- `Asia/Almaty`
- `UTC`

### Доверенный администратор не может настроить чат

Проверьте два условия:

1. Telegram user ID есть среди доверенных администраторов бота (`/admins`);
2. этот пользователь является администратором конкретной группы.

Если ID есть только в `config/admins.json`, но ещё не попал в базу, выполните в личке с ботом:

```text
/reload_admins
```

Или добавьте пользователя явно:

```text
/add_admin 123456789
```
