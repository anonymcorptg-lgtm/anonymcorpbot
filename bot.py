import asyncio
import difflib
import base64
from datetime import datetime, timezone, timedelta
import html
import io
import math
import json
import logging
import os
import random
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from contextlib import closing
from pathlib import Path

import qrcode
from dotenv import load_dotenv
import requests
from PIL import Image

from friendlist import (
    build_chain as friendlist_build_chain,
    records_from_owned as friendlist_records,
    build_links as friendlist_build_links,
)
from friendlist_art import render_friendlist as friendlist_render
from voice import voice_init, voice_on_message, voice_toggle

from crypto_utils import (
    init_crypto_from_env,
    encrypt_text,
    decrypt_text,
    is_encrypted,
    blind_index,
)

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputProfilePhotoStatic,
    LinkPreviewOptions,
    LabeledPrice,
    InlineQueryResultCachedPhoto,
    BotCommand,
)
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    BusinessConnectionHandler,
    BusinessMessagesDeletedHandler,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    InlineQueryHandler,
    PreCheckoutQueryHandler,
    filters,
)


# ============================================================
# ENV
# ============================================================

ENV_FILE = Path(__file__).resolve().parent / ".env"
load_dotenv(ENV_FILE)

TOKEN = os.getenv("BOT_TOKEN", "").strip()
GIGACHAT_CREDENTIALS = os.getenv("GIGACHAT_CREDENTIALS", "").strip()
GIGACHAT_SCOPE = os.getenv("GIGACHAT_SCOPE", "GIGACHAT_API_PERS").strip()
GIGACHAT_CA_BUNDLE_FILE = os.getenv("GIGACHAT_CA_BUNDLE_FILE", "").strip()
GIGACHAT_VERIFY_SSL_CERTS = os.getenv(
    "GIGACHAT_VERIFY_SSL_CERTS",
    "false",
).strip().lower() in {"1", "true", "yes", "on"}
GIGACHAT_MODEL = os.getenv(
    "GIGACHAT_MODEL",
    "GigaChat-2-Pro",
).strip() or "GigaChat-2-Pro"

# Платный доступ к AI-командам.
OWNER_ID = 8619742582
AI_SUBSCRIPTION_STARS = 100
AI_SUBSCRIPTION_DAYS = 30
SUMMARY_FREE_DAILY_LIMIT = 3
PORTRET_FREE_DAILY_LIMIT = 1
CHECK_FREE_DAILY_LIMIT = 3
AI_USAGE_TIMEZONE = timezone(timedelta(hours=3), name="MSK")

if not TOKEN:
    raise RuntimeError(
        f"BOT_TOKEN не найден. Проверь файл: {ENV_FILE}"
    )

# Ключ шифрования данных в базе (см. crypto_utils.py).
init_crypto_from_env()

# Юридические документы.
TERMS_URL = "https://teletype.in/@anonymcorpsupport/termsnewsss"
PRIVACY_URL = "https://teletype.in/@anonymcorpsupport/privacybotnewss"


# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

logger = logging.getLogger("telegram-business-bot")


# ============================================================
# REQUIRED SUBSCRIPTION
# ============================================================

REQUIRED_CHANNEL = "@anonymcorporation"
REQUIRED_CHANNEL_URL = "https://t.me/anonymcorporation"


def build_subscription_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "📢 Подписаться на канал",
                url=REQUIRED_CHANNEL_URL,
            )
        ],
        [
            InlineKeyboardButton(
                "✅ Проверить подписку",
                callback_data="check_subscription",
            )
        ],
    ])


async def is_subscribed(bot, user_id):
    """Проверяет, состоит ли пользователь в обязательном канале."""
    try:
        member = await bot.get_chat_member(
            chat_id=REQUIRED_CHANNEL,
            user_id=user_id,
        )

        status = getattr(member, "status", None)

        if status in {"member", "administrator", "creator"}:
            return True

        if status == "restricted":
            return bool(getattr(member, "is_member", False))

    except TelegramError:
        logger.exception(
            "Не удалось проверить подписку пользователя %s на %s",
            user_id,
            REQUIRED_CHANNEL,
        )
    except Exception:
        logger.exception(
            "Ошибка проверки подписки пользователя %s",
            user_id,
        )

    return False


async def send_subscription_required(bot, user_id):
    """Отправляет владельцу Business-аккаунта требование подписаться."""
    try:
        await bot.send_message(
            chat_id=user_id,
            text=(
                "❗ <b>Для использования бота обязательно нужно "
                "подписаться на канал.</b>\n\n"
                "Подпишитесь на канал и нажмите «Проверить подписку»."
            ),
            parse_mode="HTML",
            reply_markup=build_subscription_keyboard(),
        )
        return True
    except TelegramError:
        logger.exception(
            "Не удалось отправить требование подписки пользователю %s",
            user_id,
        )
    except Exception:
        logger.exception(
            "Ошибка отправки требования подписки пользователю %s",
            user_id,
        )

    return False


async def require_subscription(bot, user_id):
    """Возвращает True только при наличии подписки."""
    if await is_subscribed(bot, user_id):
        return True

    await send_subscription_required(bot, user_id)
    return False


def _tg_emoji(emoji_id, fallback):
    return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'


def build_start_text():
    """Приветствие в лс бота (после /start и проверки подписки)."""
    return (
        f'{_tg_emoji("5433776470080107054", "⭐")} <b>anon helper premium</b>\n\n'
        "Умный набор инструментов для Telegram Business: управление "
        "диалогами, автоматизация, контроль профиля и AI-функции.\n\n"
        "<b>Возможности</b>\n"
        f'{_tg_emoji("5843553939672274145", "⚡️")} Полезные инструменты для ежедневной работы\n'
        f'{_tg_emoji("5778423822940114949", "🛡")} Управление сообщениями и чатами\n'
        f'{_tg_emoji("5886352111955878352", "💎")} AI-анализ, пересказы и умный суфлёр\n'
        f'{_tg_emoji("5883964170268840032", "👤")} Настройка и мониторинг профиля\n\n'
        "<b>Быстрый старт</b>\n"
        "1. Подключи бота в Telegram для бизнеса → Чат-боты.\n"
        "2. Разреши доступ к нужным диалогам.\n"
        "3. Открой любой Business-чат и отправь <code>.help</code>.\n\n"
        "Для работы команд также требуется подписка на наш канал."
    )


def _plain_emoji_text(text):
    """Заменяет <tg-emoji> на обычный эмодзи из тега."""
    return re.sub(r"<tg-emoji[^>]*>(.*?)</tg-emoji>", r"\1", text, flags=re.DOTALL)


async def send_start_message(message, user):
    """Отправляет приветствие с кнопками-ознакомлением. Если Telegram не принял
    премиум-эмодзи, повторяет отправку с обычными."""
    text = build_start_text()

    try:
        await message.reply_text(
            text,
            parse_mode="HTML",
            reply_markup=build_help_keyboard(user, "info"),
        )
    except BadRequest:
        logger.warning("Приветствие с премиум-эмодзи не принято, отправляю обычное", exc_info=True)
        await message.reply_text(
            _plain_emoji_text(text),
            parse_mode="HTML",
            reply_markup=build_help_keyboard(None, "info"),
        )


async def edit_start_message(message, text, keyboard, user=None):
    """Редактирует сообщение в лс бота; при ошибке эмодзи — без премиум-эмодзи."""
    try:
        await message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=keyboard,
        )
    except BadRequest as exc:
        if "not modified" in str(exc).lower():
            return
        logger.warning("Не удалось отредактировать с премиум-эмодзи, пробую обычные: %s", exc)
        await message.edit_text(
            _plain_emoji_text(text),
            parse_mode="HTML",
            reply_markup=_plain_keyboard_like(keyboard),
        )


def _plain_keyboard_like(keyboard):
    """Копия клавиатуры без кастомных эмодзи-иконок (для fallback)."""
    if keyboard is None:
        return None

    rows = []
    for row in keyboard.inline_keyboard:
        new_row = []
        for btn in row:
            new_row.append(
                InlineKeyboardButton(
                    btn.text,
                    url=btn.url,
                    callback_data=btn.callback_data,
                )
            )
        rows.append(new_row)

    return InlineKeyboardMarkup(rows)


async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/start в личке бота: проверка подписки и приветствие."""
    message = update.effective_message

    if not message or not update.effective_chat:
        return

    if update.effective_chat.type != "private":
        return

    user = update.effective_user

    if user and not await is_subscribed(context.bot, user.id):
        await message.reply_text(
            "❗ <b>Для использования бота обязательно нужно "
            "подписаться на канал.</b>\n\n"
            "Подпишитесь на канал и нажмите «Проверить подписку».",
            parse_mode="HTML",
            reply_markup=build_subscription_keyboard(),
        )
        return

    await send_start_message(message, user)


async def handle_privacy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/privacy — только в личке с ботом: условия и политика конфиденциальности."""
    message = update.effective_message
    chat = update.effective_chat

    if not message or not chat or chat.type != "private":
        return

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📄 Условия использования", url=TERMS_URL)],
        [InlineKeyboardButton("🔒 Политика конфиденциальности", url=PRIVACY_URL)],
    ])

    text = (
        "🔒 <b>Конфиденциальность и условия</b>\n\n"
        "Пользуясь ботом, вы принимаете Условия использования и "
        "Политику конфиденциальности.\n\n"
        "Чувствительные данные (тексты для функции «Суфлёр», портрет стиля, "
        "имена собеседников) хранятся в базе в зашифрованном виде.\n\n"
        "Подробности — по кнопкам ниже 👇"
    )

    await message.reply_text(
        text,
        parse_mode="HTML",
        reply_markup=keyboard,
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def handle_subscription_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query

    if not query or query.data != "check_subscription":
        return

    user = query.from_user

    if not user:
        await query.answer(
            "Не удалось определить пользователя.",
            show_alert=True,
        )
        return

    if await is_subscribed(context.bot, user.id):
        await query.answer(
            "✅ Подписка подтверждена!",
            show_alert=True,
        )

        try:
            if query.message:
                await edit_start_message(
                    query.message,
                    build_start_text(),
                    build_help_keyboard(user, "info"),
                    user,
                )
        except TelegramError:
            logger.exception("Не удалось показать приветствие после проверки подписки")
    else:
        await query.answer(
            "❌ Вы ещё не подписались на канал.",
            show_alert=True,
        )


# ============================================================
# STORAGE
# ============================================================

mirror_enabled = {}
antimute_enabled = {}
business_owner_ids = {}
warnings = {}

clone_profiles = {}

# .time: сохранённые исходные имена Business-аккаунтов и состояние команды.
time_profiles = {}
TIMEZONE_MSK = timezone(timedelta(hours=3), name="MSK")


# Лимиты бесплатных AI-команд и оплаченный доступ.
# Runtime-состояние не сохраняется на Volume и сбрасывается при перезапуске.

mute_chats = {}

# .newuser — только runtime-состояние.
# После перезапуска карточки снова включены по умолчанию.
new_user_enabled = {}
seen_business_users = set()


# Путь к базе данных.
#
# Без подключённого Railway Volume файловая система эфемерна: после
# каждого редеплоя/перезапуска контейнера файл chat_history.sqlite3
# исчезает, а вместе с ним — огоньки, история переписки, дневные
# лимиты AI-команд и оплаченные подписки.
#
# Если к сервису подключён Volume, Railway САМ создаёт переменную
# RAILWAY_VOLUME_MOUNT_PATH с путём монтирования (например /data) —
# её и используем автоматически, ничего вручную указывать не нужно.
#
# DB_PATH остаётся как ручной override на случай, если нужно указать
# путь явно (например, при локальном запуске или нестандартной схеме).
_DB_PATH_ENV = os.getenv("DB_PATH", "").strip()
_RAILWAY_VOLUME_PATH = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "").strip()

if _DB_PATH_ENV:
    HISTORY_DB = Path(_DB_PATH_ENV).expanduser()
elif _RAILWAY_VOLUME_PATH:
    HISTORY_DB = Path(_RAILWAY_VOLUME_PATH) / "chat_history.sqlite3"
else:
    HISTORY_DB = Path(__file__).resolve().parent / "chat_history.sqlite3"

HISTORY_DB.parent.mkdir(parents=True, exist_ok=True)
HISTORY_LIMIT = 1000

# На Volume сохраняются данные огоньков и админские подписи (.badge).
# История сообщений, AI-лимиты, подписки и состояние .newuser
# работают только в памяти.
STREAK_DB = HISTORY_DB
RUNTIME_DB = sqlite3.connect(":memory:", check_same_thread=False)
RUNTIME_DB.row_factory = sqlite3.Row


def init_user_stats_db():
    """Постоянная статистика Business-подключений и активности пользователей."""
    with sqlite3.connect(STREAK_DB) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS bot_business_connections (
                business_connection_id TEXT PRIMARY KEY,
                owner_id INTEGER NOT NULL,
                username TEXT,
                full_name TEXT,
                is_enabled INTEGER NOT NULL DEFAULT 0,
                connected_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_bot_connections_owner
                ON bot_business_connections(owner_id);
            CREATE TABLE IF NOT EXISTS bot_user_chats (
                business_connection_id TEXT NOT NULL,
                owner_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                message_count INTEGER NOT NULL DEFAULT 0,
                last_activity REAL NOT NULL,
                PRIMARY KEY (business_connection_id, chat_id)
            );
            CREATE INDEX IF NOT EXISTS idx_bot_user_chats_owner
                ON bot_user_chats(owner_id);
        """)
        conn.commit()


def save_business_connection_stats(connection):
    user = getattr(connection, "user", None)
    if not user:
        return
    now = time.time()
    with sqlite3.connect(STREAK_DB) as conn:
        conn.execute("""
            INSERT INTO bot_business_connections
                (business_connection_id, owner_id, username, full_name,
                 is_enabled, connected_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(business_connection_id) DO UPDATE SET
                owner_id=excluded.owner_id,
                username=excluded.username,
                full_name=excluded.full_name,
                is_enabled=excluded.is_enabled,
                updated_at=excluded.updated_at
        """, (
            connection.id, int(user.id), getattr(user, "username", None),
            getattr(user, "full_name", None) or str(user.id),
            int(bool(connection.is_enabled)), now, now,
        ))
        conn.commit()


def record_bot_user_activity(business_connection_id, owner_id, chat_id):
    if not business_connection_id or owner_id is None or chat_id is None:
        return
    now = time.time()
    with sqlite3.connect(STREAK_DB) as conn:
        conn.execute("""
            INSERT INTO bot_user_chats
                (business_connection_id, owner_id, chat_id, message_count, last_activity)
            VALUES (?, ?, ?, 1, ?)
            ON CONFLICT(business_connection_id, chat_id) DO UPDATE SET
                owner_id=excluded.owner_id,
                message_count=bot_user_chats.message_count + 1,
                last_activity=excluded.last_activity
        """, (business_connection_id, int(owner_id), int(chat_id), now))
        conn.commit()


async def handle_users_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Подробная статистика бота — только владельцу и только в личке."""
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not message or not chat or chat.type != "private":
        return
    if not user or user.id != OWNER_ID:
        return

    now = time.time()
    day_ago = now - 86400
    week_ago = now - 7 * 86400

    with sqlite3.connect(STREAK_DB) as conn:
        conn.row_factory = sqlite3.Row
        user_rows = conn.execute("""
            SELECT owner_id, MAX(username) AS username,
                   MAX(full_name) AS full_name, MAX(is_enabled) AS connected
            FROM bot_business_connections GROUP BY owner_id
        """).fetchall()
        activity_rows = conn.execute("""
            SELECT owner_id, COUNT(*) AS chats,
                   SUM(message_count) AS messages,
                   MAX(last_activity) AS last_activity
            FROM bot_user_chats GROUP BY owner_id
        """).fetchall()
        chat_totals = conn.execute("""
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN last_activity >= ? THEN 1 ELSE 0 END) AS active_24h,
                   SUM(CASE WHEN last_activity >= ? THEN 1 ELSE 0 END) AS active_7d,
                   COALESCE(SUM(message_count), 0) AS messages
            FROM bot_user_chats
        """, (day_ago, week_ago)).fetchone()
        streak_count = conn.execute(
            "SELECT COUNT(*) FROM streaks WHERE stopped_at IS NULL"
        ).fetchone()[0]
        try:
            sufler_count = conn.execute("SELECT COUNT(*) FROM sufler_chats").fetchone()[0]
        except sqlite3.OperationalError:
            sufler_count = 0

    activity = {int(r["owner_id"]): r for r in activity_rows}
    total_users = len(user_rows)
    active_users = sum(1 for r in user_rows if r["connected"])
    disconnected_users = total_users - active_users
    active_24h_users = sum(
        1 for r in user_rows
        if int(r["owner_id"]) in activity
        and activity[int(r["owner_id"])]["last_activity"]
        and activity[int(r["owner_id"])]["last_activity"] >= day_ago
    )
    with RUNTIME_DB as conn:
        premium_count = conn.execute(
            "SELECT COUNT(*) FROM ai_subscriptions WHERE expires_at > ?", (now,)
        ).fetchone()[0]
    premium_count += len(TEMP_PREMIUM_USERS)
    spectate_count = len(spectate_tasks)

    lines = [
        "📊 <b>Статистика бота</b>", "",
        "👤 <b>Подключения</b>",
        f"• Подключали бота: <b>{total_users}</b>",
        f"• Подключение активно: <b>{active_users}</b>",
        f"• Отключили: <b>{disconnected_users}</b>",
        f"• Активны за 24 часа: <b>{active_24h_users}</b>", "",
        "💬 <b>Чаты и сообщения</b>",
        f"• Всего чатов: <b>{chat_totals['total'] or 0}</b>",
        f"• Активны за 24 часа: <b>{chat_totals['active_24h'] or 0}</b>",
        f"• Активны за 7 дней: <b>{chat_totals['active_7d'] or 0}</b>",
        f"• Обработано сообщений: <b>{chat_totals['messages'] or 0}</b>", "",
        "⚙️ <b>Функции</b>",
        f"• Активные AI Premium: <b>{premium_count}</b>",
        f"• Активные слежки .spectate: <b>{spectate_count}</b>",
        f"• Активные огоньки: <b>{streak_count}</b>",
        f"• Чаты с суфлёром: <b>{sufler_count}</b>", "",
        "📈 <b>Пользователи по активности</b>",
    ]

    def user_activity_time(row):
        item = activity.get(int(row["owner_id"]))
        return float(item["last_activity"] or 0) if item else 0

    for row in sorted(user_rows, key=user_activity_time, reverse=True):
        uid = int(row["owner_id"])
        a = activity.get(uid)
        display = f"@{row['username']}" if row["username"] else (row["full_name"] or "Без имени")
        last = (
            datetime.fromtimestamp(a["last_activity"], AI_USAGE_TIMEZONE).strftime("%d.%m.%Y %H:%M")
            if a and a["last_activity"] else "нет активности"
        )
        lines.extend([
            "",
            f"• <b>{html.escape(display)}</b> {'🟢' if row['connected'] else '⚪'}",
            f"  ID: <code>{uid}</code>",
            f"  Чатов: <b>{a['chats'] if a else 0}</b> · Сообщений: <b>{a['messages'] if a else 0}</b>",
            f"  Последняя активность: <b>{last}</b>",
        ])
    if not user_rows:
        lines.append("Пока никто не подключал бота.")

    output = "\n".join(lines)
    for offset in range(0, len(output), 3900):
        await message.reply_text(output[offset:offset + 3900], parse_mode="HTML")


def init_history_db():
    # В памяти — временные данные, которые не должны занимать Volume.
    with RUNTIME_DB as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS business_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                business_connection_id TEXT NOT NULL,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                sender_id INTEGER,
                sender_name TEXT NOT NULL,
                text TEXT NOT NULL,
                created_at REAL NOT NULL,
                media_json TEXT NOT NULL DEFAULT '[]',
                UNIQUE(business_connection_id, chat_id, message_id)
            );
            CREATE INDEX IF NOT EXISTS idx_business_messages_chat
            ON business_messages(business_connection_id, chat_id, id);

            CREATE TABLE IF NOT EXISTS ai_daily_usage (
                user_id INTEGER NOT NULL, feature TEXT NOT NULL,
                usage_date TEXT NOT NULL, usage_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, feature, usage_date)
            );
            CREATE TABLE IF NOT EXISTS ai_subscriptions (
                user_id INTEGER PRIMARY KEY, expires_at REAL NOT NULL,
                telegram_payment_charge_id TEXT, updated_at REAL NOT NULL
            );
        """)
        columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(business_messages)").fetchall()
        }
        if "media_json" not in columns:
            conn.execute(
                "ALTER TABLE business_messages ADD COLUMN media_json TEXT NOT NULL DEFAULT '[]'"
            )

    # На Volume создаём то, что относится к огонькам и админским подписям.
    with sqlite3.connect(STREAK_DB) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS streaks (
                business_connection_id TEXT NOT NULL,
                chat_id INTEGER NOT NULL,
                started_date TEXT NOT NULL,
                stopped_at REAL,
                partner_name TEXT,
                PRIMARY KEY (business_connection_id, chat_id)
            )
        """)

        # Совместимость со старой базой, где partner_name ещё не было.
        columns = {row[1] for row in conn.execute("PRAGMA table_info(streaks)").fetchall()}
        if "partner_name" not in columns:
            conn.execute("ALTER TABLE streaks ADD COLUMN partner_name TEXT")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS streak_activity (
                business_connection_id TEXT NOT NULL,
                chat_id INTEGER NOT NULL,
                activity_date TEXT NOT NULL,
                sender_role TEXT NOT NULL,
                PRIMARY KEY (business_connection_id, chat_id, activity_date, sender_role)
            )
        """)

        # Удаляем старые таблицы .newuser из уже существующего Volume.
        conn.execute("DROP TABLE IF EXISTS business_settings")
        conn.execute("DROP TABLE IF EXISTS seen_business_users")

        conn.commit()

    # Таблица админских подписей (.badge) — тоже на Volume, чтобы
    # переживала рестарт бота.
    init_user_stats_db()
    init_badges_table()
    load_badges_into_memory()
    init_easter_egg_table()


def encrypt_existing_data():
    """Одноразово шифрует старые открытые данные в базе (идемпотентно)."""
    changed = 0

    with sqlite3.connect(STREAK_DB) as conn:
        cur = conn.cursor()

        for table, pk, cols in (
            ("sufler_chats", ("bc", "chat_id"), ("peer_name",)),
            ("streaks", ("business_connection_id", "chat_id"), ("partner_name",)),
            ("sufler_samples", ("id",), ("text",)),
            ("sufler_profile", ("owner_id",), ("profile",)),
        ):
            try:
                rows = cur.execute(
                    f"SELECT {', '.join(pk + cols)} FROM {table}"
                ).fetchall()
            except sqlite3.OperationalError:
                continue
            for r in rows:
                keys, vals = r[: len(pk)], r[len(pk):]
                for col, val in zip(cols, vals):
                    if val is not None and not is_encrypted(val):
                        where = " AND ".join(f"{k}=?" for k in pk)
                        cur.execute(
                            f"UPDATE {table} SET {col}=? WHERE {where}",
                            (encrypt_text(val), *keys),
                        )
                        changed += 1

        try:
            pairs = cur.execute(
                "SELECT id, owner_id, prev, reply FROM sufler_pairs"
            ).fetchall()
        except sqlite3.OperationalError:
            pairs = []
        for pid, owner_id, prev, reply in pairs:
            if is_encrypted(prev) and is_encrypted(reply):
                continue
            try:
                cur.execute(
                    "UPDATE sufler_pairs SET prev=?, reply=?, pair_hash=? WHERE id=?",
                    (encrypt_text(prev), encrypt_text(reply),
                     blind_index(prev, reply), pid),
                )
            except sqlite3.IntegrityError:
                # такая пара уже есть — дубль удаляем
                cur.execute("DELETE FROM sufler_pairs WHERE id=?", (pid,))
            changed += 1

        conn.commit()

    if changed:
        # VACUUM затирает старые открытые значения в свободных страницах файла.
        conn = sqlite3.connect(STREAK_DB)
        try:
            conn.execute("VACUUM")
        finally:
            conn.close()
        logger.info("Зашифровано полей в базе: %s", changed)


def is_new_user_notice_enabled(business_connection_id):
    """Возвращает runtime-состояние .newuser. По умолчанию функция включена."""
    if not business_connection_id:
        return True
    return bool(new_user_enabled.get(business_connection_id, True))


def set_new_user_notice_enabled(business_connection_id, enabled):
    """Устанавливает runtime-состояние .newuser. На Volume ничего не записывает."""
    if not business_connection_id:
        return False
    enabled = bool(enabled)
    new_user_enabled[business_connection_id] = enabled
    return enabled


def is_new_business_user(business_connection_id, user, chat_id=None):
    """
    Определяет нового пользователя только в рамках текущего запуска бота.
    После перезапуска список очищается.
    """
    if not business_connection_id or not user:
        return False

    try:
        user_id = int(user.id)
    except (TypeError, ValueError, AttributeError):
        return False

    key = (business_connection_id, user_id)
    if key in seen_business_users:
        return False

    seen_business_users.add(key)
    return True


# ============================================================
# ADMIN BADGES (владелец бота ставит подпись конкретному user_id)
# ============================================================
#
# Владелец бота (OWNER_ID) в личных сообщениях боту командой .badge
# может привязать текстовую подпись к любому Telegram user_id.
#
# Если этот пользователь потом пишет первое сообщение в каком-либо
# Business-чате и там срабатывает карточка "Новый неизвестный
# пользователь", в карточку автоматически добавляется строка
# "Подпись от администратора бота: <текст>".
#
# Если подписи для пользователя нет — ничего не добавляется.
#
# Хранится на Volume (STREAK_DB), переживает перезапуск бота.

user_badges = {}  # кэш в памяти: user_id -> текст подписи


def init_badges_table():
    with sqlite3.connect(STREAK_DB) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_badges (
                user_id INTEGER PRIMARY KEY,
                badge_text TEXT NOT NULL,
                created_at REAL NOT NULL
            )
        """)
        conn.commit()


def load_badges_into_memory():
    with sqlite3.connect(STREAK_DB) as conn:
        rows = conn.execute(
            "SELECT user_id, badge_text FROM user_badges"
        ).fetchall()

    user_badges.clear()
    for uid, text in rows:
        user_badges[int(uid)] = text


def set_user_badge(user_id, text):
    with sqlite3.connect(STREAK_DB) as conn:
        conn.execute(
            """
            INSERT INTO user_badges (user_id, badge_text, created_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                badge_text = excluded.badge_text,
                created_at = excluded.created_at
            """,
            (int(user_id), text, time.time()),
        )
        conn.commit()

    user_badges[int(user_id)] = text


def remove_user_badge(user_id):
    with sqlite3.connect(STREAK_DB) as conn:
        conn.execute(
            "DELETE FROM user_badges WHERE user_id = ?",
            (int(user_id),),
        )
        conn.commit()

    user_badges.pop(int(user_id), None)


def get_user_badge(user_id):
    try:
        return user_badges.get(int(user_id))
    except (TypeError, ValueError):
        return None


async def handle_owner_dm_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    """
    Команда .badge, доступна ТОЛЬКО владельцу бота (OWNER_ID) и ТОЛЬКО
    в личных сообщениях самому боту (не в Business-чатах).

    .badge <user_id> <текст>  — поставить/обновить подпись
    .badge <user_id>          — снять подпись
    .badge list                — показать все текущие подписи
    """
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user

    if not message or not chat or chat.type != "private":
        return

    if not user or user.id != OWNER_ID:
        return

    text = (message.text or "").strip()
    command, arg = command_parts(text)

    if command != "badge":
        return

    if not arg:
        await message.reply_text(
            "Использование:\n"
            "<code>.badge id текст</code> — поставить/обновить подпись\n"
            "<code>.badge id</code> — снять подпись\n"
            "<code>.badge list</code> — список всех подписей",
            parse_mode="HTML",
        )
        return

    parts = arg.split(maxsplit=1)

    if parts[0].lower() == "list":
        if not user_badges:
            await message.reply_text("🏷 Подписей пока нет.")
            return

        lines = [
            f"<code>{uid}</code> — {html.escape(txt)}"
            for uid, txt in user_badges.items()
        ]

        result_text = "\n".join(lines)

        for start in range(0, len(result_text), 3900):
            await message.reply_text(
                result_text[start:start + 3900],
                parse_mode="HTML",
            )
        return

    if not parts[0].isdigit():
        await message.reply_text("❌ ID пользователя должен быть числом.")
        return

    target_id = int(parts[0])
    badge_text = parts[1].strip() if len(parts) > 1 else ""

    if not badge_text:
        remove_user_badge(target_id)
        await message.reply_text(
            f"🏷 Подпись для <code>{target_id}</code> удалена.",
            parse_mode="HTML",
        )
        logger.info("BADGE removed | user_id=%s", target_id)
        return

    badge_text = badge_text[:200]
    set_user_badge(target_id, badge_text)

    await message.reply_text(
        f"🏷 Подпись для <code>{target_id}</code> установлена:\n"
        f"{html.escape(badge_text)}",
        parse_mode="HTML",
    )

    logger.info("BADGE set | user_id=%s text=%r", target_id, badge_text)


# ============================================================
# AI LIMITS / STARS SUBSCRIPTION
# ============================================================

# Выданные владельцем временные Premium-доступы живут только до перезапуска.
TEMP_PREMIUM_USERS = set()

def _ai_today():
    return datetime.now(AI_USAGE_TIMEZONE).date().isoformat()


def is_ai_subscription_active(user_id):
    if int(user_id) == OWNER_ID or int(user_id) in TEMP_PREMIUM_USERS:
        return True

    with RUNTIME_DB as conn:
        row = conn.execute(
            "SELECT expires_at FROM ai_subscriptions WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()

    return bool(row and float(row[0]) > time.time())


def get_ai_daily_usage(user_id, feature):
    with RUNTIME_DB as conn:
        row = conn.execute(
            """
            SELECT usage_count
            FROM ai_daily_usage
            WHERE user_id = ? AND feature = ? AND usage_date = ?
            """,
            (int(user_id), feature, _ai_today()),
        ).fetchone()

    return int(row[0]) if row else 0


def consume_ai_daily_usage(user_id, feature, limit):
    """Атомарно резервирует одно бесплатное использование."""
    if int(user_id) == OWNER_ID:
        return True, 0

    today = _ai_today()

    with RUNTIME_DB as conn:
        row = conn.execute(
            """
            SELECT usage_count
            FROM ai_daily_usage
            WHERE user_id = ? AND feature = ? AND usage_date = ?
            """,
            (int(user_id), feature, today),
        ).fetchone()

        used = int(row[0]) if row else 0

        if used >= limit:
            return False, used

        if row:
            conn.execute(
                """
                UPDATE ai_daily_usage
                SET usage_count = usage_count + 1
                WHERE user_id = ? AND feature = ? AND usage_date = ?
                """,
                (int(user_id), feature, today),
            )
        else:
            conn.execute(
                """
                INSERT INTO ai_daily_usage
                (user_id, feature, usage_date, usage_count)
                VALUES (?, ?, ?, 1)
                """,
                (int(user_id), feature, today),
            )

    return True, used + 1


def grant_ai_subscription(user_id, payment_charge_id):
    expires_at = time.time() + AI_SUBSCRIPTION_DAYS * 86400

    with RUNTIME_DB as conn:
        current = conn.execute(
            "SELECT expires_at FROM ai_subscriptions WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()

        if current and float(current[0]) > time.time():
            expires_at = float(current[0]) + AI_SUBSCRIPTION_DAYS * 86400

        conn.execute(
            """
            INSERT INTO ai_subscriptions
            (user_id, expires_at, telegram_payment_charge_id, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                expires_at = excluded.expires_at,
                telegram_payment_charge_id = excluded.telegram_payment_charge_id,
                updated_at = excluded.updated_at
            """,
            (
                int(user_id),
                expires_at,
                payment_charge_id,
                time.time(),
            ),
        )

    return expires_at


def build_ai_payment_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                f"⭐ Купить доступ за {AI_SUBSCRIPTION_STARS} Stars",
                callback_data="ai_buy",
            )
        ],
    ])


async def send_ai_subscription_offer(message, feature):
    bot = message.get_bot()
    owner_id = message.from_user.id if message.from_user else None

    if not owner_id:
        return

    if feature == "friendlist":
        await bot.send_message(
            chat_id=owner_id,
            text=(
                "⭐ <b>.friendlist доступна только с AI Premium.</b>\n\n"
                f"Доступ стоит <b>{AI_SUBSCRIPTION_STARS} Stars</b> и действует {AI_SUBSCRIPTION_DAYS} дней: "
                "открывает .friendlist, .sufler, .ai и снимает дневные лимиты "
                "для .summary, .portret и .check."
            ),
            parse_mode="HTML",
            reply_markup=build_ai_payment_keyboard(),
        )
        await reply_text(
            message,
            "⭐ .friendlist доступна только с AI Premium.\n"
            "Ссылка на оплату отправлена вам в личные сообщения боту.",
        )
        return

    if feature == "summary":
        feature_name = ".summary"
    elif feature == "portret":
        feature_name = ".portret"
    elif feature == "sufler":
        feature_name = ".sufler"
    elif feature == "ai":
        feature_name = ".ai"
    else:
        feature_name = ".check"

    await bot.send_message(
        chat_id=owner_id,
        text=(
            f"⭐ <b>Бесплатный лимит {feature_name} на сегодня исчерпан.</b>\n\n"
            f"Можно оформить AI-доступ за <b>{AI_SUBSCRIPTION_STARS} Stars</b>.\n"
            f"Доступ действует {AI_SUBSCRIPTION_DAYS} дней и снимает дневные лимиты "
            "для .summary, .portret, .check, .sufler и .ai, а также открывает .friendlist."
        ),
        parse_mode="HTML",
        reply_markup=build_ai_payment_keyboard(),
    )

    # В Business-чате оставляем понятное уведомление.
    await reply_text(
        message,
        (
            f"⭐ Бесплатный лимит {feature_name} на сегодня исчерпан.\n"
            f"Ссылка на оплату отправлена вам в личные сообщения боту."
        ),
    )


async def handle_ai_buy_callback(update, context):
    query = update.callback_query
    if not query or query.data != "ai_buy":
        return

    user = query.from_user
    if not user:
        await query.answer("Не удалось определить пользователя.", show_alert=True)
        return

    if user.id == OWNER_ID or is_ai_subscription_active(user.id):
        await query.answer("AI-доступ уже активен.", show_alert=True)
        return

    await query.answer()

    payload = f"ai_subscription:{user.id}:{int(time.time())}"

    try:
        await context.bot.send_invoice(
            chat_id=user.id,
            title="AI-доступ",
            description=(
                f"Доступ к .summary, .portret, .check, .sufler, .ai и .friendlist на {AI_SUBSCRIPTION_DAYS} дней"
            ),
            payload=payload,
            currency="XTR",
            prices=[
                LabeledPrice(
                    "AI-доступ",
                    AI_SUBSCRIPTION_STARS,
                )
            ],
        )
    except TelegramError:
        logger.exception("Не удалось отправить invoice AI-доступа")
        await context.bot.send_message(
            chat_id=user.id,
            text="❌ Не удалось создать счёт. Попробуйте ещё раз.",
        )


async def handle_ai_precheckout(update, context):
    query = update.pre_checkout_query
    if not query:
        return

    payload = query.invoice_payload or ""

    if (
        payload.startswith("ai_subscription:")
        and query.currency == "XTR"
        and query.total_amount == AI_SUBSCRIPTION_STARS
    ):
        await query.answer(ok=True)
    else:
        await query.answer(
            ok=False,
            error_message="Счёт недействителен или устарел.",
        )


async def handle_ai_successful_payment(update, context):
    message = update.effective_message
    payment = getattr(message, "successful_payment", None) if message else None

    if not message or not payment:
        return

    payload = payment.invoice_payload or ""
    if not payload.startswith("ai_subscription:"):
        return

    try:
        paid_user_id = int(payload.split(":")[1])
    except (ValueError, IndexError):
        return

    if message.from_user and message.from_user.id != paid_user_id:
        return

    expires_at = grant_ai_subscription(
        paid_user_id,
        getattr(payment, "telegram_payment_charge_id", ""),
    )

    expires_text = datetime.fromtimestamp(
        expires_at,
        AI_USAGE_TIMEZONE,
    ).strftime("%d.%m.%Y")

    await message.reply_text(
        "✅ <b>AI-доступ активирован!</b>\n\n"
        f"Теперь .summary и .portret доступны без дневного лимита "
        f"до <b>{expires_text}</b>.",
        parse_mode="HTML",
    )

# ============================================================
# TELEGRAM ACCOUNT AGE
# ============================================================

TELEGRAM_ID_AGE_MILESTONES = [
    (100_000_000, (2013, 8)),
    (200_000_000, (2014, 6)),
    (300_000_000, (2015, 6)),
    (400_000_000, (2016, 6)),
    (500_000_000, (2017, 6)),
    (600_000_000, (2018, 1)),
    (700_000_000, (2018, 8)),
    (800_000_000, (2019, 1)),
    (900_000_000, (2019, 6)),
    (1_000_000_000, (2019, 11)),
    (1_100_000_000, (2020, 3)),
    (1_200_000_000, (2020, 6)),
    (1_300_000_000, (2020, 9)),
    (1_400_000_000, (2020, 12)),
    (1_500_000_000, (2021, 3)),
    (1_600_000_000, (2021, 5)),
    (1_700_000_000, (2021, 8)),
    (1_800_000_000, (2021, 11)),
    (1_900_000_000, (2022, 1)),
    (2_000_000_000, (2022, 3)),
    (2_100_000_000, (2022, 6)),
    (2_500_000_000, (2022, 10)),
    (3_000_000_000, (2023, 2)),
    (4_000_000_000, (2023, 8)),
    (5_000_000_000, (2024, 1)),
    (6_000_000_000, (2024, 6)),
    (7_000_000_000, (2024, 11)),
]


def _month_index(year, month):
    return year * 12 + (month - 1)


def _interpolate_registration_month(user_id):
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        return None

    points = TELEGRAM_ID_AGE_MILESTONES

    if user_id < points[0][0]:
        return points[0][1][0] + (points[0][1][1] - 1) / 12

    for (id1, (y1, m1)), (id2, (y2, m2)) in zip(
        points,
        points[1:],
    ):
        if id1 <= user_id <= id2:
            span = id2 - id1
            ratio = (user_id - id1) / span if span else 0

            month1 = _month_index(y1, m1)
            month2 = _month_index(y2, m2)

            return month1 + (month2 - month1) * ratio

    (id1, (y1, m1)), (id2, (y2, m2)) = points[-2], points[-1]

    month1 = _month_index(y1, m1)
    month2 = _month_index(y2, m2)

    months_per_id = (month2 - month1) / (id2 - id1)

    return month2 + (user_id - id2) * months_per_id


def get_account_age_notice(user_id):
    """Возвращает предупреждение по приблизительному возрасту аккаунта."""
    estimated_month = _interpolate_registration_month(user_id)

    if estimated_month is None:
        return (
            '\n\n'
            '<tg-emoji emoji-id="5985346521103604145">❌</tg-emoji> | '
            'Информации по базам данных не найдено, Возможно человек не является скаммером'
        )

    now = datetime.now(timezone.utc)

    current_month = _month_index(
        now.year,
        now.month,
    )

    age_months = current_month - estimated_month

    base = (
        '<tg-emoji emoji-id="5985346521103604145">❌</tg-emoji> | '
        'Информации по базам данных не найдено, Возможно человек не является скаммером'
    )

    if age_months < 24:
        return (
            f"\n\n{base}"
            "\n<tg-emoji emoji-id=\"5881702736843511327\">⚠️</tg-emoji> | "
            "Аккаунт является новым, не рекомендуется идти первым, "
            "шансы на скам увеличены"
        )

    return (
        f"\n\n{base}"
        "\n<tg-emoji emoji-id=\"5879813604068298387\">❗️</tg-emoji> | "
        "Аккаунт является старым"
    )


# ============================================================
# BLOCKCHAIN GIFTS
# ============================================================

async def get_blockchain_gift_notice(bot, user_id):
    """
    Проверяет подарки пользователя.

    Если найден хотя бы один уникальный подарок,
    который пришёл из TON blockchain, возвращает
    предупреждение для карточки пользователя.

    Если подарков нет, API недоступен или blockchain-подарков
    нет — возвращается пустая строка.
    """

    try:
        offset = None

        while True:
            kwargs = {
                "user_id": user_id,
                "limit": 100,
                "sort_by_price": False,
            }

            if offset:
                kwargs["offset"] = offset

            result = await bot.get_user_gifts(
                **kwargs
            )

            for owned_gift in result.gifts:
                gift_type = getattr(
                    owned_gift,
                    "type",
                    "",
                )

                if gift_type != "unique":
                    continue

                gift = getattr(
                    owned_gift,
                    "gift",
                    None,
                )

                if not gift:
                    continue

                if getattr(
                    gift,
                    "is_from_blockchain",
                    False,
                ):
                    return (
                        '\n'
                        '<tg-emoji emoji-id="5994368422031397063">⚠️</tg-emoji> | '
                        '<b>Обнаружен арендованный подарок будьте бдительны</b>'
                    )

            offset = result.next_offset

            if not offset:
                break

    except TelegramError:
        logger.exception(
            "Не удалось проверить blockchain gifts пользователя %s",
            user_id,
        )

    except Exception:
        logger.exception(
            "Ошибка проверки blockchain gifts пользователя %s",
            user_id,
        )

    return ""


# ============================================================
# NEW USER INFO
# ============================================================

async def format_new_user_info(
    bot,
    user,
    message,
):
    username = (
        f"@{user.username}"
        if user.username
        else "нет"
    )

    full_name = (
        user.full_name
        or "Без имени"
    )

    language = (
        getattr(
            user,
            "language_code",
            None,
        )
        or "не указано"
    )

    premium = (
        "да"
        if getattr(
            user,
            "is_premium",
            False,
        )
        else "нет"
    )

    user_type = (
        "бот"
        if getattr(
            user,
            "is_bot",
            False,
        )
        else "пользователь"
    )

    first_message = (
        message.text
        or message.caption
        or ""
    ).strip()

    if len(first_message) > 500:
        first_message = (
            first_message[:500]
            + "…"
        )

    # Проверяем наличие подарка из TON blockchain.
    blockchain_notice = await get_blockchain_gift_notice(
        bot,
        user.id,
    )

    # Если владелец бота поставил этому пользователю подпись через
    # .badge — добавляем её отдельной строкой. Если подписи нет,
    # ничего не добавляется.
    badge_text = get_user_badge(user.id)
    badge_notice = (
        '\n\n'
        '<tg-emoji emoji-id="5305629674058061875">🏷</tg-emoji> | '
        f'<b>Подпись от администрации бота:</b> {html.escape(badge_text)}'
        if badge_text
        else ""
    )

    return (
        '<tg-emoji emoji-id="5775887550262546277">🆕</tg-emoji> '
        '<b>Новый неизвестный пользователь</b>\n\n'

        f'<tg-emoji emoji-id="5883964170268840032">👤</tg-emoji> '
        f'<b>Имя:</b> {html.escape(full_name)}\n'

        f'<tg-emoji emoji-id="5877465816030515018">🔗</tg-emoji> '
        f'<b>Username:</b> {html.escape(username)}\n'

        f'<tg-emoji emoji-id="5877260593903177342">🆔</tg-emoji> '
        f'<b>ID:</b> <code>{user.id}</code>\n'

        f'<tg-emoji emoji-id="5879585266426973039">🌐</tg-emoji> '
        f'<b>Язык:</b> {html.escape(language)}\n'

        f'<tg-emoji emoji-id="5874948844935974490">⭐</tg-emoji> '
        f'<b>Telegram Premium:</b> {premium}\n'

        f'<tg-emoji emoji-id="5931415565955503486">🤖</tg-emoji> '
        f'<b>Тип:</b> {user_type}\n'

        f'<tg-emoji emoji-id="5884510167986343350">💬</tg-emoji> '
        f'<b>Первое сообщение:</b> '
        f'{html.escape(first_message or "без текста")}'

        # Сначала существующая информация по скам-базам.
        f'{get_account_age_notice(user.id)}'

        # Затем предупреждение о TON-подарке.
        f'{blockchain_notice}'

        # И, если есть, подпись от администратора бота.
        f'{badge_notice}'
    )


async def notify_new_user_in_chat(
    bot,
    message,
    user,
):
    """Отправляет карточку нового пользователя прямо в его Business-чат."""
    bc_id = get_business_id(message)

    if not bc_id or not user:
        return

    # ВАЖНО: format_new_user_info теперь async,
    # потому что внутри выполняется запрос get_user_gifts().
    info = await format_new_user_info(
        bot,
        user,
        message,
    )

    try:
        with get_help_banner_photo() as photo:
            await bot.send_photo(
                chat_id=message.chat_id,
                photo=photo,
                caption=info,
                parse_mode="HTML",
                business_connection_id=bc_id,
            )

        logger.info(
            "New user card sent in business chat | user=%s chat=%s",
            user.id,
            message.chat_id,
        )

    except TelegramError:
        logger.exception(
            "Не удалось отправить карточку нового пользователя в чат"
        )


# ============================================================
# HISTORY
# ============================================================

def extract_business_message_media(message):
    """Собирает file_id обычных вложений для последующей отправки."""
    media = []

    def add(kind, obj):
        file_id = getattr(obj, "file_id", None)
        if file_id:
            media.append({"type": kind, "file_id": file_id})

    photos = getattr(message, "photo", None) or []
    if photos:
        add("photo", photos[-1])

    for attr, kind in (
        ("video", "video"), ("voice", "voice"), ("audio", "audio"),
        ("document", "document"), ("animation", "animation"),
        ("video_note", "video_note"), ("sticker", "sticker"),
    ):
        obj = getattr(message, attr, None)
        if obj:
            add(kind, obj)
    return media


def save_chat_message(message):
    text = (message.text or message.caption or "").strip()
    media_json = json.dumps(extract_business_message_media(message), ensure_ascii=False)
    if not text and media_json == "[]":
        return

    sender = message.from_user
    if sender:
        sender_name = f"@{sender.username}" if sender.username else (sender.full_name or str(sender.id))
        sender_id = sender.id
    else:
        sender_name, sender_id = "Неизвестный пользователь", None

    bc_id = get_business_id(message)
    if not bc_id:
        return

    with RUNTIME_DB as conn:
        conn.execute(
            """
            INSERT INTO business_messages
            (business_connection_id, chat_id, message_id, sender_id,
             sender_name, text, created_at, media_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(business_connection_id, chat_id, message_id)
            DO UPDATE SET
                sender_id = excluded.sender_id,
                sender_name = excluded.sender_name,
                text = excluded.text,
                media_json = excluded.media_json
            """,
            (bc_id, message.chat_id, message.message_id, sender_id,
             sender_name, text[:12000], time.time(), media_json),
        )
        conn.execute(
            """
            DELETE FROM business_messages
            WHERE business_connection_id = ? AND chat_id = ?
              AND id NOT IN (
                SELECT id FROM business_messages
                WHERE business_connection_id = ? AND chat_id = ?
                ORDER BY id DESC LIMIT ?
              )
            """,
            (bc_id, message.chat_id, bc_id, message.chat_id, HISTORY_LIMIT),
        )


def get_deleted_messages(business_connection_id, chat_id, message_ids):
    """Возвращает сохранённый текст и вложения удалённых сообщений."""
    if not business_connection_id or not message_ids:
        return []
    ids = [int(message_id) for message_id in message_ids]
    placeholders = ",".join("?" for _ in ids)
    with RUNTIME_DB as conn:
        rows = conn.execute(
            f"""
            SELECT message_id, sender_id, sender_name, text, created_at, media_json
            FROM business_messages
            WHERE business_connection_id = ? AND chat_id = ?
              AND message_id IN ({placeholders})
            ORDER BY created_at ASC
            """,
            (business_connection_id, chat_id, *ids),
        ).fetchall()
    return rows


def get_chat_history(
    business_connection_id,
    chat_id,
    limit=100,
):
    limit = max(
        1,
        min(
            int(limit),
            HISTORY_LIMIT,
        ),
    )

    with RUNTIME_DB as conn:
        rows = conn.execute(
            """
            SELECT sender_name, text
            FROM business_messages
            WHERE business_connection_id = ?
              AND chat_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (
                business_connection_id,
                chat_id,
                limit,
            ),
        ).fetchall()

    return list(
        reversed(rows)
    )


def make_summary_prompt(rows):
    lines = []

    for row in rows:
        if len(row) >= 3:
            sender_name, msg_text, timestamp = (
                row[0],
                row[1],
                row[2],
            )
        else:
            sender_name, msg_text = (
                row[0],
                row[1],
            )
            timestamp = ""

        safe_text = (
            msg_text
            or ""
        ).replace(
            "\x00",
            " ",
        ).strip()

        if not safe_text:
            continue

        if timestamp:
            try:
                from datetime import datetime

                dt = datetime.fromtimestamp(
                    float(timestamp)
                )

                time_text = dt.strftime(
                    "%d.%m.%Y %H:%M"
                )

            except Exception:
                time_text = str(timestamp)

            lines.append(
                f"[{time_text}] {sender_name}: {safe_text}"
            )

        else:
            lines.append(
                f"{sender_name}: {safe_text}"
            )

    chat_text = "\n".join(lines)

    return f"""Ты пересказываешь обычную переписку пользователей.

Напиши ОЧЕНЬ КОРОТКИЙ и естественный пересказ того, о чём говорили люди.

ВАЖНЫЕ ПРАВИЛА:
- Учитывай дату и точное время каждого сообщения.
- Строго соблюдай хронологию переписки.
- Не меняй время событий и не придумывай его.
- Не превращай ночное обсуждение в дневное и наоборот.
- Если речь идёт о «завтра», «сегодня», «ночью», «утром» и т.п., определяй смысл с учётом даты и времени сообщения.
- Не используй списки, заголовки, пункты или нумерацию.
- Не пересказывай каждое сообщение отдельно.
- Объедини сообщения в один связный рассказ.
- Начни именно со слов «Пользователи обсудили...».
- Напиши связный пересказ примерно из 5–8 предложений, ориентировочно 100–200 слов.
- Укажи основные темы разговора, важные события, договорённости и изменения в ходе обсуждения.
- Сохраняй достаточно контекста, чтобы человек понял, как развивался разговор и к чему в итоге пришли.
- Не упрощай пересказ до одной-двух общих фраз, если в переписке было несколько значимых моментов.
- Второстепенные детали вроде того, во что кто-то играл до разговора, опускай, если они не важны для основной темы.
- Не выдумывай факты, которых нет в переписке.

Пример:
«Пользователи ночью обсудили, когда смогут вместе поиграть в Dota 2, и договорились встретиться около 12 часов дня.»

Переписка:
{chat_text}
"""


_GIGA_TOKEN = {"value": None, "exp": 0.0}
_GIGA_TOKEN_LOCK = threading.Lock()


def _reset_gigachat_token():
    with _GIGA_TOKEN_LOCK:
        _GIGA_TOKEN["value"] = None
        _GIGA_TOKEN["exp"] = 0.0


def _get_gigachat_token(verify):
    """OAuth-токен GigaChat живёт ~30 минут: кэшируем, а не берём на каждый запрос."""
    import uuid

    with _GIGA_TOKEN_LOCK:
        if _GIGA_TOKEN["value"] and time.time() < _GIGA_TOKEN["exp"] - 60:
            return _GIGA_TOKEN["value"]

        token_response = requests.post(
            "https://ngw.devices.sberbank.ru:9443/api/v2/oauth",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "RqUID": str(uuid.uuid4()),
                "Authorization": f"Basic {GIGACHAT_CREDENTIALS}",
            },
            data={"scope": GIGACHAT_SCOPE},
            timeout=30,
            verify=verify,
        )
        token_response.raise_for_status()
        token_json = token_response.json()
        access_token = token_json.get("access_token")

        if not access_token:
            raise RuntimeError("GigaChat не вернул access_token")

        expires_at = token_json.get("expires_at")
        try:
            exp = float(expires_at) / 1000.0
        except (TypeError, ValueError):
            exp = time.time() + 25 * 60

        _GIGA_TOKEN["value"] = access_token
        _GIGA_TOKEN["exp"] = exp
        return access_token


def generate_gigachat_summary(
    prompt,
    image_bytes=None,
    temperature=None,
    system_prompt=None,
):
    """
    Прямой REST-запрос к GigaChat.
    Если image_bytes передан, аватар временно загружается в хранилище
    GigaChat и передаётся модели как attachment для визуального анализа.
    """
    if not GIGACHAT_CREDENTIALS:
        raise RuntimeError(
            "Не найден GIGACHAT_CREDENTIALS в .env"
        )

    verify = GIGACHAT_VERIFY_SSL_CERTS

    if GIGACHAT_CA_BUNDLE_FILE:
        verify = GIGACHAT_CA_BUNDLE_FILE

    access_token = _get_gigachat_token(verify)

    chat_url = (
        "https://api.giga.chat/v1/chat/completions"
    )

    chat_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Bearer {access_token}",
    }

    uploaded_file_id = None

    try:
        message_payload = {
            "role": "user",
            "content": prompt,
        }

        if image_bytes:
            upload_response = requests.post(
                "https://api.giga.chat/v1/files",
                headers={
                    "Accept": "application/json",
                    "Authorization": f"Bearer {access_token}",
                },
                files={
                    "file": (
                        "avatar.jpg",
                        image_bytes,
                        "image/jpeg",
                    )
                },
                data={
                    "purpose": "general",
                },
                timeout=60,
                verify=verify,
            )
            upload_response.raise_for_status()
            upload_json = upload_response.json()
            uploaded_file_id = upload_json.get("id")

            if not uploaded_file_id:
                raise RuntimeError(
                    f"GigaChat не вернул id загруженного изображения: {upload_json}"
                )

            message_payload["attachments"] = [uploaded_file_id]

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append(message_payload)

        payload = {
            "model": GIGACHAT_MODEL,
            "messages": messages,
        }

        if temperature is not None:
            payload["temperature"] = temperature

        response = requests.post(
            chat_url,
            headers=chat_headers,
            json=payload,
            timeout=120,
            verify=verify,
        )

        if response.status_code == 401:
            _reset_gigachat_token()
        response.raise_for_status()
        data = response.json()

    finally:
        if uploaded_file_id:
            try:
                requests.post(
                    f"https://api.giga.chat/v1/files/{uploaded_file_id}/delete",
                    headers={
                        "Accept": "application/json",
                        "Authorization": f"Bearer {access_token}",
                    },
                    timeout=30,
                    verify=verify,
                )
            except Exception:
                logger.warning(
                    "Не удалось удалить временный файл GigaChat %s",
                    uploaded_file_id,
                    exc_info=True,
                )

    choices = data.get(
        "choices"
    ) or []

    if not choices:
        raise RuntimeError(
            f"GigaChat не вернул choices: {data}"
        )

    content = (
        choices[0].get("message")
        or {}
    ).get("content")

    if not content:
        raise RuntimeError(
            "GigaChat не вернул текст ответа"
        )

    return str(content).strip()


# ============================================================
# AI: ЕДИНЫЙ СЛОЙ (ретраи при фильтре, запасной провайдер, красивое форматирование)
# ============================================================

class AIRefusedError(RuntimeError):
    """Провайдер ответил заглушкой-фильтром, и обойти её не удалось."""


AI_REFUSED_TEXT = (
    "🤖 <b>Нейросеть не смогла ответить на этот запрос.</b>\n\n"
    "Сработал фильтр провайдера. Попробуй переформулировать вопрос "
    "или задать его более конкретно."
)

AI_FORMAT_SYSTEM_PROMPT = (
    "Оформляй ответ Markdown-разметкой, которую понимает Telegram: "
    "**жирный** для ключевых слов и подзаголовков, *курсив* для акцентов, "
    "`код` для коротких фрагментов кода и команд, блоки кода в тройных "
    "обратных кавычках, маркированные списки через «- », нумерованные "
    "через «1.», цитаты через «> ». "
    "Не используй HTML-теги, таблицы, картинки и символы # для заголовков — "
    "вместо заголовков пиши строку в **жирном**. "
    "Не начинай ответ с вводных фраз вроде «Конечно!» или «Отличный вопрос!»."
)

# Стандартная заглушка GigaChat, когда срабатывает его фильтр.
_AI_STUB_RE = re.compile(
    r"(генеративн\w+\s+языков\w+\s+модел|"
    r"чувствительн\w+\s+тем|"
    r"ответы\s+на\s+вопросы.{0,80}ограничен|"
    r"благодарим\s+за\s+понимание|"
    r"не\s+обладают\s+собственным\s+мнением)",
    re.IGNORECASE | re.DOTALL,
)

_AI_NEUTRAL_NOTE = (
    "Ответь по существу и нейтрально: опирайся на факты и общеизвестные "
    "сведения, без оценочных суждений и личного мнения.\n\n"
)

AI_FALLBACK_BASE_URL = os.getenv("AI_FALLBACK_BASE_URL", "").strip().rstrip("/")
AI_FALLBACK_API_KEY = os.getenv("AI_FALLBACK_API_KEY", "").strip()
AI_FALLBACK_MODEL = os.getenv("AI_FALLBACK_MODEL", "").strip()


def is_ai_refusal(text):
    """True, если ответ — это короткая заглушка фильтра, а не реальный ответ."""
    t = (text or "").strip()
    return bool(t) and len(t) < 700 and bool(_AI_STUB_RE.search(t))


voice_init(
    get_token=_get_gigachat_token,
    reset_token=_reset_gigachat_token,
    verify=GIGACHAT_CA_BUNDLE_FILE or GIGACHAT_VERIFY_SSL_CERTS,
    model=GIGACHAT_MODEL,
    is_refusal=is_ai_refusal,
    logger=logger,
    has_premium=is_ai_subscription_active,
    get_usage=get_ai_daily_usage,
    consume_usage=consume_ai_daily_usage,
)


def _ai_fallback_chat(prompt, temperature=None, system_prompt=None):
    """Запасной OpenAI-совместимый провайдер (необязательный, только текст)."""
    if not (AI_FALLBACK_BASE_URL and AI_FALLBACK_API_KEY and AI_FALLBACK_MODEL):
        return None
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})
    response = requests.post(
        f"{AI_FALLBACK_BASE_URL}/chat/completions",
        headers={
            "Authorization": f"Bearer {AI_FALLBACK_API_KEY}",
            "Content-Type": "application/json",
        },
        json={
            "model": AI_FALLBACK_MODEL,
            "messages": messages,
            "temperature": 0.7 if temperature is None else temperature,
        },
        timeout=90,
    )
    response.raise_for_status()
    data = response.json()
    return (data["choices"][0]["message"]["content"] or "").strip()


def generate_ai_text(prompt, image_bytes=None, temperature=None, system_prompt=None):
    """
    Надёжный вызов нейросети (синхронный, запускать через asyncio.to_thread).

    1. Обычный запрос.
    2. Если пришла заглушка фильтра или сетевая ошибка — повтор с другой
       температурой, затем с нейтральной формулировкой «по фактам».
    3. Если задан запасной провайдер (AI_FALLBACK_*) — пробуем его.
    4. Заглушка не показывается пользователю никогда: вместо неё
       поднимается AIRefusedError.
    """
    plans = [
        (prompt, temperature),
        (prompt, 0.3),
        (_AI_NEUTRAL_NOTE + prompt, 0.5),
    ]
    refused = False
    last_exc = None

    for index, (p, t) in enumerate(plans):
        try:
            text = generate_gigachat_summary(
                p, image_bytes, t, system_prompt=system_prompt
            )
        except Exception as exc:
            last_exc = exc
            logger.warning("GigaChat попытка %s не удалась: %s", index + 1, exc)
            time.sleep(1.0)
            continue
        if is_ai_refusal(text):
            refused = True
            logger.info("GigaChat вернул заглушку фильтра (попытка %s)", index + 1)
            continue
        return text

    if not image_bytes:
        try:
            text = _ai_fallback_chat(prompt, temperature, system_prompt)
            if text and not is_ai_refusal(text):
                return text
        except Exception:
            logger.exception("Запасной AI-провайдер не ответил")

    if refused:
        raise AIRefusedError("Фильтр провайдера отклонил запрос")
    raise last_exc or RuntimeError("AI не вернул ответ")


# ---------- Markdown -> Telegram HTML ----------

_AI_PH_OPEN = "\ue000"
_AI_PH_CLOSE = "\ue001"
_AI_TAG_RE = re.compile(r"<(/?)(b|i|u|s|code|pre|a|blockquote)(?:\s[^>]*)?>")


def _ai_inline(text):
    """Строчная разметка Markdown -> HTML (текст экранируется)."""
    stash = []

    def keep(value):
        stash.append(value)
        return f"{_AI_PH_OPEN}{len(stash) - 1}{_AI_PH_CLOSE}"

    text = re.sub(
        r"`([^`\n]+)`",
        lambda m: keep("<code>" + html.escape(m.group(1), quote=False) + "</code>"),
        text,
    )
    text = re.sub(
        r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)",
        lambda m: keep(
            '<a href="' + html.escape(m.group(2), quote=True) + '">'
            + html.escape(m.group(1), quote=False) + "</a>"
        ),
        text,
    )

    text = html.escape(text, quote=False)

    text = re.sub(r"\*\*\*(?=\S)(.+?)(?<=\S)\*\*\*", r"<b><i>\1</i></b>", text)
    text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<![\w_])__(?=\S)(.+?)(?<=\S)__(?![\w_])", r"<b>\1</b>", text)
    text = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<s>\1</s>", text)
    text = re.sub(
        r"(?<![\w*])\*(?![\s*])(.+?)(?<![\s*])\*(?![\w*])", r"<i>\1</i>", text
    )
    text = re.sub(
        r"(?<![\w_])_(?![\s_])(.+?)(?<![\s_])_(?![\w_])", r"<i>\1</i>", text
    )
    # Оставшиеся «осиротевшие» маркеры не показываем.
    text = text.replace("**", "").replace("~~", "")

    return re.sub(
        _AI_PH_OPEN + r"(\d+)" + _AI_PH_CLOSE,
        lambda m: stash[int(m.group(1))],
        text,
    )


def _ai_table_to_pre(rows):
    parsed = []
    for row in rows:
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) or c == "" for c in cells) and any(cells):
            continue
        parsed.append([re.sub(r"[*`]", "", c) for c in cells])
    if not parsed:
        return ""
    cols = max(len(r) for r in parsed)
    for r in parsed:
        r.extend([""] * (cols - len(r)))
    widths = [min(28, max(len(r[i]) for r in parsed)) for i in range(cols)]
    lines = []
    for n, r in enumerate(parsed):
        lines.append("  ".join(r[i][:28].ljust(widths[i]) for i in range(cols)).rstrip())
        if n == 0 and len(parsed) > 1:
            lines.append("  ".join("─" * widths[i] for i in range(cols)))
    return "<pre>" + html.escape("\n".join(lines), quote=False) + "</pre>"


def _ai_convert(text):
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\x00", " ")
    text = text.replace(_AI_PH_OPEN, "").replace(_AI_PH_CLOSE, "")
    lines = text.split("\n")
    out = []
    i, n = 0, len(lines)

    while i < n:
        line = lines[i]

        # Блок кода
        m = re.match(r"^\s*```\s*([\w+#.-]*)\s*$", line)
        if m:
            lang = m.group(1)
            i += 1
            code = []
            while i < n and not re.match(r"^\s*```\s*$", lines[i]):
                code.append(lines[i])
                i += 1
            i += 1
            body = html.escape("\n".join(code).strip("\n"), quote=False)
            if body.strip():
                if lang:
                    out.append(f'<pre><code class="language-{lang}">{body}</code></pre>')
                else:
                    out.append(f"<pre>{body}</pre>")
            continue

        # Таблица
        if re.match(r"^\s*\|.*\|\s*$", line):
            rows = []
            while i < n and re.match(r"^\s*\|.*\|\s*$", lines[i]):
                rows.append(lines[i])
                i += 1
            table = _ai_table_to_pre(rows)
            if table:
                out.append(table)
            continue

        # Цитата
        if re.match(r"^\s*>\s?", line):
            quote = []
            while i < n and re.match(r"^\s*>\s?", lines[i]):
                quote.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            inner = "\n".join(_ai_inline(q) for q in quote).strip()
            if inner:
                out.append(f"<blockquote>{inner}</blockquote>")
            continue

        # Заголовок
        m = re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        if m:
            title = m.group(1).replace("**", "").replace("__", "")
            out.append(f"<b>{_ai_inline(title)}</b>")
            i += 1
            continue

        # Горизонтальная линия
        if re.match(r"^\s*([-*_])(\s*\1){2,}\s*$", line):
            out.append("──────────")
            i += 1
            continue

        # Маркированный список
        m = re.match(r"^(\s*)[-*+•]\s+(.*)$", line)
        if m:
            level = min(len(m.group(1).replace("\t", "    ")) // 2, 3)
            bullet = ["•", "◦", "▪", "▫"][level]
            out.append("\u2003" * level + f"{bullet} " + _ai_inline(m.group(2)))
            i += 1
            continue

        # Нумерованный список
        m = re.match(r"^(\s*)(\d{1,3})[.)]\s+(.*)$", line)
        if m:
            level = min(len(m.group(1).replace("\t", "    ")) // 2, 3)
            out.append("\u2003" * level + f"{m.group(2)}. " + _ai_inline(m.group(3)))
            i += 1
            continue

        out.append(_ai_inline(line))
        i += 1

    result = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", result).strip()


def _ai_html_balanced(value):
    stack = []
    for m in _AI_TAG_RE.finditer(value):
        if m.group(1):
            if not stack or stack.pop() != m.group(2):
                return False
        else:
            stack.append(m.group(2))
    return not stack


def ai_markdown_to_html(text):
    """Markdown от нейросети -> безопасный Telegram HTML."""
    try:
        result = _ai_convert(text)
        if _ai_html_balanced(result):
            return result
    except Exception:
        logger.exception("Не удалось конвертировать Markdown")
    plain = re.sub(r"\*\*|__|~~|`", "", text or "")
    return html.escape(plain, quote=False)


def split_ai_text(text, limit=3000):
    """Режет длинный ответ по абзацам, не ломая блоки кода."""
    text = (text or "").strip()
    if len(text) <= limit:
        return [text] if text else []

    lines = []
    for line in text.split("\n"):
        while len(line) > limit:
            cut = line.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            lines.append(line[:cut])
            line = line[cut:].lstrip()
        lines.append(line)

    chunks, cur, cur_len, fence = [], [], 0, None

    def flush():
        nonlocal cur, cur_len
        body = "\n".join(cur).strip("\n")
        if fence is not None:
            body += "\n```"
        if body.strip():
            chunks.append(body)
        cur = [f"```{fence}"] if fence is not None else []
        cur_len = sum(len(x) + 1 for x in cur)

    for line in lines:
        if cur and (
            cur_len + len(line) + 1 > limit
            or (cur_len > limit * 0.75 and not line.strip() and fence is None)
        ):
            flush()
        cur.append(line)
        cur_len += len(line) + 1
        m = re.match(r"^\s*```\s*([\w+#.-]*)\s*$", line)
        if m:
            fence = m.group(1) if fence is None else None

    if "\n".join(cur).strip():
        chunks.append("\n".join(cur).strip("\n"))
    return chunks


async def _ai_edit_or_reply(message, status, text_html):
    """Заменяет статус-сообщение текстом (HTML), при сбое отправляет новым."""
    if status is not None:
        try:
            await status.edit_text(text_html, parse_mode="HTML")
            return
        except BadRequest as exc:
            low = str(exc).lower()
            if "not modified" in low:
                return
            if "parse entities" in low:
                try:
                    await status.edit_text(strip_html_tags(text_html))
                    return
                except TelegramError:
                    pass
        except TelegramError:
            pass
    await reply_text(message, text_html, parse_mode="HTML")


async def send_ai_answer(message, status, text, header=""):
    """Отправляет ответ нейросети красиво: жирный, списки, код, цитаты."""
    chunks = split_ai_text(text)
    if not chunks:
        raise RuntimeError("Пустой ответ нейросети")
    for idx, chunk in enumerate(chunks):
        body = ai_markdown_to_html(chunk)
        if idx == 0:
            await _ai_edit_or_reply(message, status, header + body)
        else:
            await reply_text(message, body, parse_mode="HTML")


# ============================================================
# HELP
# ============================================================

_PROJECT_DIR = Path(__file__).resolve().parent
_DEFAULT_HELP_BANNER_CANDIDATES = [
    _PROJECT_DIR / "telegram_business_bot" / "help_banner.png",
    _PROJECT_DIR / "help_banner.png",
]

_HELP_BANNER_ENV = os.getenv("HELP_BANNER_PATH", "").strip()
HELP_BANNER_PATH = (
    Path(_HELP_BANNER_ENV).expanduser()
    if _HELP_BANNER_ENV
    else next(
        (path for path in _DEFAULT_HELP_BANNER_CANDIDATES if path.is_file()),
        _DEFAULT_HELP_BANNER_CANDIDATES[0],
    )
)


def get_help_banner_photo():
    """Открывает именно оригинальный telegram_business_bot/help_banner.png."""
    if not HELP_BANNER_PATH.is_file():
        raise FileNotFoundError(
            f"Файл help_banner.png не найден: {HELP_BANNER_PATH}. "
            "Проверьте, что telegram_business_bot/help_banner.png добавлен в деплой."
        )
    return HELP_BANNER_PATH.open("rb")


HELP_MENU_TEXT = """<b>📖 Команды бота</b>

<b>@savedchat_bot - Твой лучший помощник.</b> Все команды представлены снизу"""

HELP_DETAILS = {
    "mute": """<b>🔇 Управление мутом</b>

<blockquote><b>.mute [2|3m|4h|5d|forever]</b></blockquote>
Заглушает текущий чат на выбранное время. Без аргумента — навсегда. Входящие сообщения собеседника удаляются и отправляются вам в лог.

<blockquote><b>.unmute</b></blockquote>
Снимает заглушение с текущего чата. После этого сообщения снова обрабатываются как обычно.

<b>Как вызвать:</b>
<code>.mute</code> — навсегда
<code>.mute 3m</code> — на 3 минуты
<code>.mute 4h</code> — на 4 часа
<code>.unmute</code> — снять мут""",

    "antimute": """<b>🛡 Antimute</b>

<blockquote><b>.antimute</b></blockquote>

Включает или выключает обход мута. Если кто-то замутил вас, бот позволяет обходить мут от чужого бота.

<b>Как вызвать:</b> <code>.antimute</code>""",

    "newuser": """<b>🆕 Карточка нового пользователя</b>

<blockquote><b>.newuser</b></blockquote>

Переключает автоматическую карточку с информацией о новом собеседнике (имя, username, ID, возраст аккаунта и т.д.), которая присылается при первом сообщении нового пользователя.

<b>Как вызвать:</b>
<code>.newuser</code> — выключить или повторно включить
<code>.newuser on</code> — включить
<code>.newuser off</code> — выключить

Настройка действует только до перезапуска бота и на Volume не сохраняется.""",

    "mirror": """<b>🪞 Дублирование</b>

<blockquote><b>.mirror</b></blockquote>

Включить или выключить зеркало. При включённом зеркале новые сообщения собеседника будут дублироваться ботом.

<b>Как вызвать:</b> <code>.mirror</code> / <code>.зеркало</code>""",

    "voice": """<b>🎙 Голосовые в текст</b>

<blockquote><b>.voice</b></blockquote>

Включает или выключает расшифровку в текущем чате. Пока режим включён, бот переводит каждое новое голосовое сообщение и кружок собеседника в текст и отправляет его ответом в этот чат. Расшифровку видят оба.

Ваши голосовые и кружки не расшифровываются. Речь распознаётся через GigaChat.

<b>Лимит:</b> без AI Premium — 3 расшифровки в день на все чаты. С Premium — без этого лимита. Настройка действует до перезапуска бота.

<b>Как вызвать:</b>
<code>.voice</code> — включить или выключить
<code>.voice on</code> — включить
<code>.voice off</code> — выключить""",

    "spam": """<b>📢 Спам</b>

<blockquote><b>.spam [1-50] [текст]</b></blockquote>

Повторяет указанный текст заданное количество раз.

<b>Как вызвать:</b> <code>.spam 5 Привет</code>""",

    "gifts": """<b>🎁 Подарки</b>

<blockquote><b>.gifts</b></blockquote>

Показывает доступные подарки и отправителей подарков.

<b>Как вызвать:</b> <code>.gifts</code>""",

    "spectate": """<b>👁 Наблюдение за профилем</b>

<blockquote><b>.spectate</b></blockquote>

Ответь командой на сообщение пользователя. Бот пришлёт в лс <b>карточку профиля</b> (аватар, имя, username, ID, описание, Premium, примерная дата регистрации) и будет раз в сутки проверять имя, username, описание, аватарку, дату рождения и эмодзи-статус. Если что-то изменилось — придёт новая карточка с отчётом.

<b>Остальное:</b>
<code>.spectate check</code> — проверить сейчас или получить разовую карточку
<code>.spectate list</code> — список наблюдений
<code>.spectate off</code> — снять слежку

Наблюдения сохраняются и переживают перезапуск бота. Все ответы приходят в лс, собеседник ничего не видит.

<b>Как вызвать:</b> ответить <code>.spectate</code> на сообщение пользователя.""",

    "clone": """<b>👤 Клон профиля</b>

<blockquote><b>.clone</b></blockquote>

Ответь этой командой на сообщение собеседника. Бот сохранит твой профиль и скопирует имя и аватар собеседника.

<b>Важно:</b> Telegram Bot API позволяет изменить bio аккаунта, но не предоставляет боту его текущее описание для чтения. Поэтому описание автоматически скопировать и затем гарантированно восстановить через один только Bot API нельзя.

<b>Как вызвать:</b> ответить <code>.clone</code> на сообщение пользователя.""",

    "unclone": """<b>↩️ Вернуть профиль</b>

<blockquote><b>.unclone</b></blockquote>

Возвращает сохранённые имя и аватар профиля, которые были до последнего <code>.clone</code>.

<b>Как вызвать:</b> <code>.unclone</code>""",

    "summary": """<b>🤖 Пересказ чата</b>

<blockquote><b>.summary</b></blockquote>

AI анализирует последние 100 сохранённых сообщений текущего чата и делает связный пересказ с основными событиями, договорённостями и хронологией.

<b>Как вызвать:</b> <code>.summary</code>""",

    "check": """<b>🧾 Проверка чека</b>

<blockquote><b>.check</b></blockquote>

GigaChat Vision анализирует фотографию чека: реквизиты, сумму, дату, получателя и возможные визуальные признаки редактирования.

<b>Важно:</b> анализ фотографии не является доказательством подлинности платежа.

<b>Как вызвать:</b> ответить <code>.check</code> на фотографию чека.""",

    "portret": """<b>🧠 Психологический портрет</b>

<blockquote><b>.portret</b></blockquote>

Анализирует профиль пользователя, доступные подарки и переписку и формирует осторожный психологический портрет без постановки диагнозов.

<b>Лимит:</b> 1 бесплатное использование в день. После лимита доступен платный AI-доступ за 100 Stars.

<b>Как вызвать:</b> ответить <code>.portret</code> на сообщение пользователя.""",

    "friendlist": """<b>⛓ Цепочка близости</b>

<blockquote><b>.friendlist</b></blockquote>
Бот читает подписи к подаркам, которые получил человек, и выстраивает цепочку близости: кто ему ближе всех — Любимая, Брат, Лучший друг, Знакомый. Результат — красивый баннер с аватарками, именами, @username, ID, ролью и процентом близости.

<b>Две ступени.</b> Сначала — кто дарил человеку и кем он ему приходится; затем — кто дарил самым близким из них и кем они им приходятся (если их подарки не скрыты).

<b>Различает пол.</b> Роль зависит от пола отправителя и получателя (по имени и по тексту подписей): «люблю тебя» от Лены — «Девушка», от Димы — «Парень», а у двух подруг — «Близкая подруга». «Брату» от девушки — «Сестра», «Маме» — «Дочь» или «Сын». Пара бывает только разнополой. Слово «мама» в обычном тексте родством не считается — только обращение («маме», «моя мама»). Эмодзи роль не определяют: бот лишь показывает, какое именно стояло (например, «красное сердце»).

<b>Параметры:</b> <code>.friendlist 12</code> — показать до 12 человек (3–12, по умолчанию 8).

Это оценка по тексту, а не точный факт. Анонимные отправители объединяются в одну строку. Команда доступна с активным AI Premium.

<b>Как вызвать:</b> ответить <code>.friendlist</code> на сообщение пользователя.""",

    "ai": """<b>🪄 GigaChat</b>

<blockquote><b>.ai вопрос</b></blockquote>
Задай любой вопрос — GigaChat подготовит ответ. Можно попросить объяснение, совет, идею, перевод или помощь с текстом.

<b>Пример:</b> <code>.ai почему небо голубое?</code>

Команда доступна с активным AI Premium.""",

    "sufler": """<b>🎭 Суфлёр</b>

<blockquote><b>.sufler</b></blockquote>
Привязывает чат: бот изучает твои сообщения и составляет портрет твоей манеры писать. Ответ приходит только в лс боту, собеседник ничего не видит.

<blockquote><b>.sufler on</b></blockquote>
Автопилот: бот сам отвечает за тебя в твоей манере, а в лс держит одну карточку с альтернативными вариантами. Если ты пишешь в чат сам, бот замолкает на 10 минут.

<blockquote><b>.sufler hint</b></blockquote>
Только подсказки: бот присылает 3 варианта в лс, отправляешь нужный кнопкой.

<b>Остальное:</b> <code>.sufler off</code> · <code>status</code> · <code>stop</code> · <code>reset</code>""",

    "time": """<b>🕐 Время в нике</b>

<blockquote><b>.time</b></blockquote>

Сохраняет текущее имя Business-аккаунта и добавляет к нему московское время в формате <code>[4:30]</code>. Время обновляется ровно при наступлении каждой новой минуты.

Повторная команда <code>.time</code> отключает режим и возвращает сохранённое имя. Также можно использовать <code>.time off</code>.

<b>Пример:</b> <code>Анонимный господин [4:30]</code>

<b>Как вызвать:</b> <code>.time</code>""",
}


# Категории .help: id -> (название, id премиум-эмодзи, обычный эмодзи, [команды])
HELP_CATEGORIES = {
    "premium": (
        "Premium",
        "5296742257146241213",
        "💎",
        ["summary", "check", "portret", "sufler", "ai"],
    ),
    "useful": (
        "Полезные",
        "6008118472066732010",
        "⚡",
        ["newuser", "gifts", "spam"],
    ),
    "style": (
        "Профиль и стиль",
        "5924961243721896074",
        "🖌",
        ["clone", "unclone", "time"],
    ),
    "special": (
        "Особые возможности",
        "5954224165874569584",
        "✨",
        ["mute", "antimute", "mirror", "spectate", "voice", "friendlist"],
    ),
}

# Команда -> (id премиум-эмодзи, обычный эмодзи)
HELP_COMMAND_ICONS = {
    "summary": ("6017174676898321263", "🤖"),
    "check": ("5874960879434338403", "🧾"),
    "portret": ("5766879414704935108", "🧠"),
    "friendlist": ("5875180111744995604", "⛓"),
    "sufler": ("5891093751555694829", "🎭"),
    "ai": ("5897607722295103204", "🪄"),
    "newuser": ("5906995262378741881", "🆕"),
    "gifts": ("5875180111744995604", "🎁"),
    "spam": ("5877536313623711363", "📢"),
    "clone": ("5920344347152224466", "👤"),
    "unclone": ("5922712343011135025", "↩️"),
    "time": ("5778605968208170641", "🕐"),
    "spectate": ("5960714428394507968", "👁"),
    "mute": ("5897853622057700958", "🔇"),
    "antimute": ("5775887550262546277", "🛡"),
    "mirror": ("5987661379627128559", "🪞"),
    "voice": ("5933541411558264121", "🎙"),
}

HELP_CHANNEL_URL = "https://t.me/anonymcorporation"
HELP_CHANNEL_ICON = ("5229027828527309057", "📖")
HELP_CONNECT_ICON = ("5875465628285931233", "⛓️‍💥")

HELP_COMMAND_CATEGORY = {
    cmd: cat_id
    for cat_id, (_, _, _, cmds) in HELP_CATEGORIES.items()
    for cmd in cmds
}


def help_user_has_premium(user):
    """Есть ли у пользователя Telegram Premium (для кастомных эмодзи)."""
    return bool(getattr(user, "is_premium", False))


def _help_button(text, premium, icons, **kwargs):
    """Кнопка: кастомное эмодзи при Premium, иначе обычный эмодзи в тексте."""
    custom_id, fallback = icons
    if premium and custom_id:
        return InlineKeyboardButton(
            text,
            icon_custom_emoji_id=custom_id,
            **kwargs,
        )
    return InlineKeyboardButton(f"{fallback} {text}", **kwargs)


def build_help_keyboard(user=None, prefix="help"):
    premium = help_user_has_premium(user)

    rows = [
        [
            _help_button(
                title,
                premium,
                (custom_id, fallback),
                callback_data=f"{prefix}:cat:{cat_id}",
            )
        ]
        for cat_id, (title, custom_id, fallback, _cmds) in HELP_CATEGORIES.items()
    ]

    rows.append([
        _help_button(
            "Наш канал и обновления",
            premium,
            HELP_CHANNEL_ICON,
            url=HELP_CHANNEL_URL,
        )
    ])
    rows.append([
        _help_button(
            "Подключить бота",
            premium,
            HELP_CONNECT_ICON,
            url=HELP_CHANNEL_URL,
        )
    ])

    return InlineKeyboardMarkup(rows)


def build_help_category_text(cat_id, info_only=False):
    title = HELP_CATEGORIES[cat_id][0]
    text = f"<b>{html.escape(title)}</b>\n\nВыбери команду, чтобы узнать подробнее."

    if info_only:
        text += (
            "\n\nℹ️ Здесь только ознакомление: команды работают "
            "в Личных-чатах, а не в этом диалоге."
        )

    return text


def build_help_category_keyboard(cat_id, user=None, prefix="help"):
    premium = help_user_has_premium(user)
    cmds = HELP_CATEGORIES[cat_id][3]

    rows = [
        [
            _help_button(
                f".{cmd}",
                premium,
                HELP_COMMAND_ICONS[cmd],
                callback_data=f"{prefix}:{cmd}",
            )
        ]
        for cmd in cmds
    ]
    rows.append([
        InlineKeyboardButton("◀️ Назад", callback_data=f"{prefix}:menu"),
    ])

    return InlineKeyboardMarkup(rows)


def build_help_detail_keyboard(command, user=None, prefix="help"):
    cat_id = HELP_COMMAND_CATEGORY.get(command)
    back = f"{prefix}:cat:{cat_id}" if cat_id else f"{prefix}:menu"

    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("◀️ Назад", callback_data=back),
        ],
    ])


async def cmd_help(message):
    bot = message.get_bot()
    bc_id = get_business_id(message)
    user = message.from_user

    # Карточка профиля (ник, username, аватар, Premium, примечание).
    card = None
    if user is not None:
        card = await _help_build_card(bot, user)

    if card:
        try:
            await bot.send_photo(
                chat_id=message.chat_id,
                photo=card,
                caption=HELP_MENU_TEXT,
                parse_mode="HTML",
                reply_markup=build_help_keyboard(user),
                business_connection_id=bc_id,
            )
            return
        except TelegramError:
            logger.exception("Не удалось отправить карточку .help, пробую баннер")

    # Запасной вариант: старый баннер.
    photo = None
    try:
        photo = get_help_banner_photo()
        await bot.send_photo(
            chat_id=message.chat_id,
            photo=photo,
            caption=HELP_MENU_TEXT,
            parse_mode="HTML",
            reply_markup=build_help_keyboard(user),
            business_connection_id=bc_id,
        )

    except FileNotFoundError:
        logger.error("Баннер .help не найден: %s", HELP_BANNER_PATH)
        await reply_text(
            message,
            "❌ Не удалось собрать карточку и не найден help_banner.png.",
        )
    except TelegramError:
        logger.exception("Не удалось отправить .help")
    finally:
        if photo and hasattr(photo, "close"):
            photo.close()


async def handle_help_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query

    if not query or not query.data:
        return

    await query.answer()

    if not query.data.startswith(("help:", "info:")):
        return

    # "help" — меню .help в Личном-чате, "info" — ознакомление в лс бота.
    prefix = query.data.split(":", 1)[0]
    info_only = prefix == "info"

    message = query.message

    if not message:
        return

    bc_id = getattr(
        message,
        "business_connection_id",
        None,
    )

    owner_id = (
        business_owner_ids.get(bc_id)
        if bc_id
        else None
    )

    user = query.from_user

    if owner_id is not None and user.id != owner_id:
        return

    action = query.data.split(
        ":",
        1,
    )[1]

    media_kind, media_key = "menu", None

    try:
        if action == "menu":
            text = build_start_text() if info_only else HELP_MENU_TEXT
            keyboard = build_help_keyboard(user, prefix)
        elif action.startswith("cat:"):
            cat_id = action[4:]

            if cat_id not in HELP_CATEGORIES:
                return

            media_kind, media_key = "cat", cat_id
            text = build_help_category_text(cat_id, info_only)
            keyboard = build_help_category_keyboard(cat_id, user, prefix)
        else:
            text = HELP_DETAILS.get(action)

            if text is None:
                return

            media_kind, media_key = "cmd", action

            if info_only:
                text += (
                    "\n\nℹ️ <i>Команда работает в Личном-чате. "
                    "В этом диалоге она не выполняется.</i>"
                )

            keyboard = build_help_detail_keyboard(action, user, prefix)

        if info_only:
            await edit_start_message(message, text, keyboard, user)
            return

        if getattr(message, "photo", None):
            # На баннере тоже показываем раздел / команду и её описание.
            if media_kind == "menu":
                image = await _help_build_card(context.bot, user)
                if image is None:
                    try:
                        image = HELP_BANNER_PATH.read_bytes()
                    except OSError:
                        image = None
            else:
                image = await _help_section_image(media_kind, media_key)

            await _help_edit_photo_message(
                context.bot, message, bc_id, text, keyboard, image
            )
        else:
            await context.bot.edit_message_text(
                chat_id=message.chat_id,
                message_id=message.message_id,
                text=text,
                parse_mode="HTML",
                reply_markup=keyboard,
                business_connection_id=bc_id,
            )

    except TelegramError:
        logger.exception(
            "Не удалось изменить сообщение .help"
        )


# ============================================================
# HELPERS
# ============================================================

def get_business_id(message):
    return getattr(
        message,
        "business_connection_id",
        None,
    )


def command_parts(text):
    if not text:
        return None, ""

    text = text.strip()

    if not text.startswith("."):
        return None, ""

    match = re.match(
        r"^\.([A-Za-zА-Яа-я0-9_]+)(?:\s+(.*))?$",
        text,
        re.DOTALL,
    )

    if not match:
        return None, ""

    command = match.group(1).lower()
    arg = (
        match.group(2)
        or ""
    ).strip()

    return command, arg


# Все команды, которые реально обрабатываются в Business-чатах.
KNOWN_BUSINESS_COMMANDS = (
    "premium",
    "help",
    "mute",
    "unmute",
    "antimute",
    "newuser",
    "mirror",
    "voice",
    "gifts",
    "spam",
    "spectate",
    "clone",
    "unclone",
    "summary",
    "check",
    "portret",
    "friendlist",
    "time",
    "sufler",
    "ai",
    "achivment"
)


def suggest_command(command):
    """Подбирает ближайшую известную команду при опечатке."""
    command = (command or "").strip().lower()
    if len(command) < 2:
        return None

    matches = difflib.get_close_matches(
        command,
        KNOWN_BUSINESS_COMMANDS,
        n=1,
        cutoff=0.55,
    )
    return matches[0] if matches else None


_AUTO_PARSE = object()
_HTML_TAG_RE = re.compile(
    r"</?(?:b|i|u|s|code|pre|a|blockquote|tg-spoiler|tg-emoji)(?:\s[^>]*)?>",
    re.IGNORECASE,
)


def strip_html_tags(text):
    """Убирает HTML-теги и возвращает читаемый текст (для fallback)."""
    return html.unescape(re.sub(r"<[^>]+>", "", text or ""))


async def reply_text(message, text, parse_mode=_AUTO_PARSE):
    """
    Отправляет сообщение в чат.

    parse_mode не указан  -> HTML включается сам, если в тексте есть теги
                             (<b>, <code>, <i>, <a> и т.д.), иначе обычный текст.
    parse_mode="HTML"     -> всегда HTML.
    parse_mode=None       -> всегда обычный текст (например, для чужих сообщений).

    Если Telegram не смог разобрать разметку, сообщение отправляется
    повторно обычным текстом без тегов, а не теряется.
    """
    bot = message.get_bot()
    bc_id = get_business_id(message)

    if parse_mode is _AUTO_PARSE:
        parse_mode = "HTML" if _HTML_TAG_RE.search(text or "") else None

    kwargs = {
        "chat_id": message.chat_id,
        "text": text,
        "business_connection_id": bc_id,
    }
    if parse_mode:
        kwargs["parse_mode"] = parse_mode

    try:
        return await bot.send_message(**kwargs)
    except BadRequest as exc:
        if parse_mode and "parse entities" in str(exc).lower():
            logger.warning("Не удалось разобрать HTML, отправляю как текст: %s", exc)
            kwargs.pop("parse_mode", None)
            kwargs["text"] = strip_html_tags(text)
            return await bot.send_message(**kwargs)
        raise


# ------------------------------------------------------------
# Понятные сообщения об ошибках
# ------------------------------------------------------------

BUSINESS_RIGHT_TITLES = {
    "can_reply": "Отвечать на сообщения",
    "can_read_messages": "Читать сообщения",
    "can_delete_sent_messages": "Удалять отправленные сообщения",
    "can_delete_all_messages": "Удалять все сообщения",
    "can_edit_name": "Изменять имя",
    "can_edit_bio": "Изменять описание (bio)",
    "can_edit_profile_photo": "Изменять фото профиля",
    "can_edit_username": "Изменять username",
    "can_change_gift_settings": "Менять настройки подарков",
    "can_view_gifts_and_stars": "Просматривать подарки и Stars",
    "can_convert_gifts_to_stars": "Конвертировать подарки в Stars",
    "can_transfer_and_upgrade_gifts": "Передавать и улучшать подарки",
    "can_transfer_stars": "Передавать Stars",
    "can_manage_stories": "Управлять историями",
}

BUSINESS_RIGHTS_HINT = (
    "Открой Telegram → Настройки → Telegram для бизнеса → Чат-боты, "
    "выбери этого бота и включи право «{title}»."
)


class BusinessRightError(RuntimeError):
    """У Business-бота нет нужного права в подключении."""

    def __init__(self, right):
        self.right = right
        super().__init__(f"У Business-бота нет права {right}.")


def require_business_right(connection, right):
    """Бросает BusinessRightError, если право явно выключено."""
    rights = getattr(connection, "rights", None)

    if rights is not None and not getattr(rights, right, True):
        raise BusinessRightError(right)


def explain_error(exc):
    """
    Превращает исключение в (причина, подсказка) обычным текстом.
    Подсказка может быть None.
    """
    raw = str(exc).strip() or exc.__class__.__name__
    low = raw.lower()

    right = getattr(exc, "right", None)
    if not right:
        match = re.search(r"\b(can_[a-z_]+)\b", raw)
        right = match.group(1) if match else None

    if right:
        title = BUSINESS_RIGHT_TITLES.get(right, right)
        return (
            f"у бота нет права «{title}».",
            BUSINESS_RIGHTS_HINT.format(title=title),
        )

    retry_after = getattr(exc, "retry_after", None)
    if retry_after is not None or "too many requests" in low or "flood" in low:
        wait = f" Подожди {int(retry_after)} сек." if retry_after else ""
        return (
            "Telegram временно ограничил частоту запросов." + wait,
            "Повтори команду чуть позже.",
        )

    if "business_connection" in low or "connection_invalid" in low:
        return (
            "Telegram не принял подключение бота к Business-аккаунту.",
            "Отключи и снова подключи бота: Настройки → Telegram для бизнеса → Чат-боты.",
        )

    if "not enough rights" in low or "forbidden" in low or "rights" in low:
        return (
            "у бота недостаточно прав для этого действия.",
            "Проверь разрешения бота: Настройки → Telegram для бизнеса → Чат-боты.",
        )

    if "not modified" in low:
        return ("Telegram сообщил, что ничего не изменилось.", None)

    if "firstname_invalid" in low or "first name" in low:
        return ("Telegram не принял имя пользователя.", None)

    return (raw, None)


def format_command_error(command, exc):
    """Готовое HTML-сообщение об ошибке команды."""
    reason, hint = explain_error(exc)

    text = (
        f"⚠️ <b>Ошибка {html.escape(command)}</b>\n\n"
        f"<b>Причина:</b> {html.escape(reason)}"
    )
    if hint:
        text += f"\n\n💡 <b>Как исправить:</b> {html.escape(hint)}"

    return text


async def send_photo(
    message,
    photo,
    caption=None,
):
    bot = message.get_bot()
    bc_id = get_business_id(message)

    return await bot.send_photo(
        chat_id=message.chat_id,
        photo=photo,
        caption=caption,
        business_connection_id=bc_id,
    )


# ============================================================
# MUTE
# ============================================================

def parse_mute_duration(arg):
    """
    Возвращает количество секунд или None для forever.

    Без аргумента = навсегда.
    Число без суффикса = минуты.
    """

    arg = (
        arg
        or ""
    ).strip().lower()

    if not arg or arg == "forever":
        return None

    match = re.fullmatch(
        r"(\d+)([mhd]?)",
        arg,
    )

    if not match:
        return False

    value = int(
        match.group(1)
    )

    unit = (
        match.group(2)
        or "m"
    )

    if value <= 0:
        return False

    multipliers = {
        "m": 60,
        "h": 60 * 60,
        "d": 24 * 60 * 60,
    }

    return value * multipliers[unit]


async def cmd_mute(
    message,
    arg,
):
    duration = parse_mute_duration(arg)

    if duration is False:
        await reply_text(
            message,
            "Использование:\n"
            ".mute — навсегда\n"
            ".mute 2 — на 2 минуты\n"
            ".mute 3m — на 3 минуты\n"
            ".mute 4h — на 4 часа\n"
            ".mute 5d — на 5 дней\n"
            ".mute forever — навсегда",
        )
        return

    key = (
        get_business_id(message),
        message.chat_id,
    )

    if duration is None:
        mute_chats[key] = None

        await reply_text(
            message,
            "🔇 Чат заглушён навсегда.",
        )

        logger.info(
            "MUTE enabled forever | chat=%s business_connection=%s",
            message.chat_id,
            get_business_id(message),
        )

        return

    expires_at = (
        time.time()
        + duration
    )

    mute_chats[key] = expires_at

    if duration % 86400 == 0:
        human = f"{duration // 86400} д."
    elif duration % 3600 == 0:
        human = f"{duration // 3600} ч."
    else:
        human = f"{duration // 60} мин."

    await reply_text(
        message,
        f"🔇 Чат заглушён на {human}.",
    )

    logger.info(
        "MUTE enabled | chat=%s business_connection=%s "
        "duration=%ss expires_at=%s",
        message.chat_id,
        get_business_id(message),
        duration,
        expires_at,
    )


async def cmd_unmute(message):
    key = (
        get_business_id(message),
        message.chat_id,
    )

    if key not in mute_chats:
        await reply_text(
            message,
            "🔊 Чат не заглушён.",
        )
        return

    mute_chats.pop(
        key,
        None,
    )

    await reply_text(
        message,
        "🔊 Заглушение с чата снято.",
    )

    logger.info(
        "MUTE disabled | chat=%s business_connection=%s",
        message.chat_id,
        get_business_id(message),
    )


# ============================================================
# ANTIMUTE HELPERS
# ============================================================

async def resend_business_owner_message(message):
    """
    Re-sends an owner message THROUGH the business connection.

    copy_message() is not suitable here: Telegram does not expose
    business_connection_id for copyMessage. We therefore recreate the
    message with the appropriate send* method and the original file_id.
    """
    bot = message.get_bot()
    bc_id = get_business_id(message)
    chat_id = message.chat_id

    # Text
    if message.text is not None:
        return await bot.send_message(
            chat_id=chat_id,
            text=message.text,
            entities=getattr(message, "entities", None),
            business_connection_id=bc_id,
        )

    caption = getattr(message, "caption", None)
    caption_entities = getattr(message, "caption_entities", None)

    # Photo
    if message.photo:
        return await bot.send_photo(
            chat_id=chat_id,
            photo=message.photo[-1].file_id,
            caption=caption,
            caption_entities=caption_entities,
            business_connection_id=bc_id,
        )

    # Video
    if message.video:
        return await bot.send_video(
            chat_id=chat_id,
            video=message.video.file_id,
            caption=caption,
            caption_entities=caption_entities,
            business_connection_id=bc_id,
        )

    # Animation / GIF
    if message.animation:
        return await bot.send_animation(
            chat_id=chat_id,
            animation=message.animation.file_id,
            caption=caption,
            caption_entities=caption_entities,
            business_connection_id=bc_id,
        )

    # Audio
    if message.audio:
        return await bot.send_audio(
            chat_id=chat_id,
            audio=message.audio.file_id,
            caption=caption,
            caption_entities=caption_entities,
            business_connection_id=bc_id,
        )

    # Document
    if message.document:
        return await bot.send_document(
            chat_id=chat_id,
            document=message.document.file_id,
            caption=caption,
            caption_entities=caption_entities,
            business_connection_id=bc_id,
        )

    # Voice
    if message.voice:
        return await bot.send_voice(
            chat_id=chat_id,
            voice=message.voice.file_id,
            caption=caption,
            caption_entities=caption_entities,
            business_connection_id=bc_id,
        )

    # Video note
    if message.video_note:
        return await bot.send_video_note(
            chat_id=chat_id,
            video_note=message.video_note.file_id,
            business_connection_id=bc_id,
        )

    # Sticker
    if message.sticker:
        return await bot.send_sticker(
            chat_id=chat_id,
            sticker=message.sticker.file_id,
            business_connection_id=bc_id,
        )

    # Location
    if message.location:
        return await bot.send_location(
            chat_id=chat_id,
            latitude=message.location.latitude,
            longitude=message.location.longitude,
            business_connection_id=bc_id,
        )

    # Venue
    if message.venue:
        return await bot.send_venue(
            chat_id=chat_id,
            latitude=message.venue.location.latitude,
            longitude=message.venue.location.longitude,
            title=message.venue.title,
            address=message.venue.address,
            foursquare_id=message.venue.foursquare_id,
            foursquare_type=message.venue.foursquare_type,
            google_place_id=message.venue.google_place_id,
            google_place_type=message.venue.google_place_type,
            business_connection_id=bc_id,
        )

    # Contact
    if message.contact:
        return await bot.send_contact(
            chat_id=chat_id,
            phone_number=message.contact.phone_number,
            first_name=message.contact.first_name,
            last_name=message.contact.last_name,
            vcard=message.contact.vcard,
            business_connection_id=bc_id,
        )

    # Dice
    if message.dice:
        return await bot.send_dice(
            chat_id=chat_id,
            emoji=message.dice.emoji,
            business_connection_id=bc_id,
        )

    raise TelegramError(
        f"Antimute: неподдерживаемый тип сообщения: {getattr(message, 'content_type', 'unknown')}"
    )


# ============================================================
# ANTIMUTE
# ============================================================

async def cmd_antimute(message, arg):
    key = (get_business_id(message), message.chat_id)
    value = (arg or "").strip().lower()

    if value in {"on", "вкл", "включить", "+"}:
        enabled = True
    elif value in {"off", "выкл", "выключить", "-"}:
        enabled = False
    elif value:
        await reply_text(message, "Использование:\n.antimute — переключить режим\n.antimute on — включить\n.antimute off — выключить")
        return
    else:
        enabled = not antimute_enabled.get(key, False)

    antimute_enabled[key] = enabled

    await reply_text(
        message,
        "🛡 Antimute включён в этом чате.\nВы спокойно обходите мут)"
        if enabled else
        "🛡 Antimute выключен в этом чате.",
    )

    logger.info(
        "ANTIMUTE %s | chat=%s business_connection=%s",
        "enabled" if enabled else "disabled",
        message.chat_id,
        get_business_id(message),
    )


# ============================================================
# NEW USER NOTICE TOGGLE
# ============================================================

async def cmd_newuser(message, arg):
    """Переключает карточки новых пользователей или задаёт состояние явно."""
    bc_id = get_business_id(message)

    if not bc_id:
        await reply_text(message, "❌ Не найден business_connection_id.")
        return

    value = (arg or "").strip().lower()

    if value in {"on", "вкл", "включить", "enable", "1", "+"}:
        enabled = set_new_user_notice_enabled(bc_id, True)
        await reply_text(message, "🆕 Карточки новых пользователей включены.")
        logger.info("NEWUSER enabled | business_connection=%s", bc_id)
        return

    if value in {"off", "выкл", "выключить", "disable", "0", "-"}:
        enabled = set_new_user_notice_enabled(bc_id, False)
        await reply_text(message, "🆕 Карточки новых пользователей выключены.")
        logger.info("NEWUSER disabled | business_connection=%s", bc_id)
        return

    if value:
        await reply_text(
            message,
            "Использование:\n"
            "<code>.newuser</code> — переключить\n"
            "<code>.newuser on</code> — включить\n"
            "<code>.newuser off</code> — выключить",
        )
        return

    # Без аргумента .newuser именно переключает состояние.
    enabled = not is_new_user_notice_enabled(bc_id)
    set_new_user_notice_enabled(bc_id, enabled)

    await reply_text(
        message,
        "🆕 Карточки новых пользователей "
        + ("ВКЛЮЧЕНЫ ✅" if enabled else "ВЫКЛЮЧЕНЫ ❌"),
    )
    logger.info(
        "NEWUSER toggled | business_connection=%s enabled=%s",
        bc_id,
        enabled,
    )


# MIRROR
# ============================================================

async def cmd_mirror(message):
    key = (
        get_business_id(message),
        message.chat_id,
    )

    current = mirror_enabled.get(
        key,
        False,
    )

    mirror_enabled[key] = not current

    if mirror_enabled[key]:
        await reply_text(
            message,
            "🪞 Mirror включён в этом чате.\n"
            "Теперь будут дублироваться только новые сообщения "
            "собеседника.",
        )
    else:
        await reply_text(
            message,
            "🪞 Mirror выключен в этом чате.",
        )


# ============================================================
# KEYBOARD / FIX
# ============================================================

def fix_keyboard_layout(text):
    en_to_ru = dict(
        zip(
            "qwertyuiop[]asdfghjkl;'zxcvbnm,./",
            "йцукенгшщзхъфывапролджэячсмитьбю."
        )
    )

    ru_to_en = {
        v: k
        for k, v in en_to_ru.items()
    }

    def convert(
        value,
        mapping,
    ):
        return "".join(
            mapping.get(
                ch.lower(),
                ch,
            )
            for ch in value
        )

    latin = len(
        re.findall(
            r"[A-Za-z]",
            text,
        )
    )

    cyrillic = len(
        re.findall(
            r"[А-Яа-яЁё]",
            text,
        )
    )

    if latin > 3 and cyrillic == 0:
        candidate = convert(
            text,
            en_to_ru,
        )

        if sum(
            ch in "аеёиоуыэюя"
            for ch in candidate.lower()
        ) >= 1:
            return candidate

    if cyrillic > 3 and latin == 0:
        candidate = convert(
            text,
            ru_to_en,
        )

        common_en = len(
            re.findall(
                r"\b(the|and|you|hello|what|this|that|is|are|i)\b",
                candidate.lower(),
            )
        )

        if common_en:
            return candidate

    return text


COMMON_TYPO_REPLACEMENTS = {
    "превет": "привет",
    "привт": "привет",
    "спсибо": "спасибо",
    "пожалста": "пожалуйста",
    "пжлста": "пожалуйста",
    "сегдня": "сегодня",
    "завтраа": "завтра",
    "хорошоого": "хорошего",
    "потомуучто": "потому что",
    "щас": "сейчас",
    "токо": "только",
    "кароче": "короче",
    "вообщем": "в общем",
    "извените": "извините",
    "извени": "извини",
    "незнаю": "не знаю",
    "нечего": "ничего",
    "нече": "нечего",
}


def fix_text_basic(text):
    text = fix_keyboard_layout(text)

    for wrong, right in COMMON_TYPO_REPLACEMENTS.items():
        pattern = re.compile(
            rf"(?<!\w){re.escape(wrong)}(?!\w)",
            re.IGNORECASE,
        )

        def replace(
            match,
            right=right,
        ):
            value = right

            if match.group(0)[:1].isupper():
                value = (
                    value[:1].upper()
                    + value[1:]
                )

            return value

        text = pattern.sub(
            replace,
            text,
        )

    text = re.sub(
        r"[ \t]+",
        " ",
        text,
    )

    text = re.sub(
        r"\s+([,.!?;:])",
        r"\1",
        text,
    )

    text = re.sub(
        r"([,;:])(?=\S)",
        r"\1 ",
        text,
    )

    text = re.sub(
        r"([!?]){3,}",
        r"\1\1",
        text,
    )

    text = re.sub(
        r"\.{4,}",
        "...",
        text,
    )

    text = re.sub(
        r"(^|[.!?]\s+)([а-яёa-z])",
        lambda m: (
            m.group(1)
            + m.group(2).upper()
        ),
        text,
        flags=re.IGNORECASE,
    )

    text = text.strip()

    if text and text[-1].isalnum():
        text += "."

    return text


async def cmd_fix(
    message,
    arg,
):
    source = arg

    if not source and message.reply_to_message:
        reply = message.reply_to_message

        source = (
            reply.text
            or reply.caption
            or ""
        )

    if not source:
        await reply_text(
            message,
            "Использование:\n"
            ".fix текст\n"
            "или ответь .fix на сообщение с текстом.",
        )
        return

    fixed = fix_text_basic(source)

    await reply_text(
        message,
        fixed[:4000],
    )


# ============================================================
# PRINT / TYPE
# ============================================================

async def cmd_print_like(
    message,
    text,
    speed=0.08,
):
    if not text:
        await reply_text(
            message,
            "Укажи текст после команды.",
        )
        return

    text = text[:3500]

    sent = await reply_text(
        message,
        "▌",
    )

    bot = message.get_bot()
    bc_id = get_business_id(message)

    current = ""

    for char in text:
        current += char

        try:
            await bot.edit_message_text(
                chat_id=message.chat_id,
                message_id=sent.message_id,
                text=current + "▌",
                business_connection_id=bc_id,
            )
        except TelegramError:
            break

        await asyncio.sleep(speed)

    try:
        await bot.edit_message_text(
            chat_id=message.chat_id,
            message_id=sent.message_id,
            text=current,
            business_connection_id=bc_id,
        )
    except TelegramError:
        pass


# ============================================================
# SPAM
# ============================================================

async def cmd_spam(
    message,
    arg,
):
    parts = arg.split(
        maxsplit=1
    )

    if len(parts) != 2:
        await reply_text(
            message,
            "Использование:\n.spam 3 текст",
        )
        return

    if not parts[0].isdigit():
        await reply_text(
            message,
            "Количество должно быть числом от 1 до 50.",
        )
        return

    count = max(
        1,
        min(
            50,
            int(parts[0]),
        ),
    )

    text = parts[1][:1000]

    for _ in range(count):
        await reply_text(
            message,
            text,
        )

        await asyncio.sleep(0.05)


# ============================================================
# HA
# ============================================================

async def cmd_ha(
    message,
    arg,
):
    if arg:
        if not arg.isdigit():
            await reply_text(
                message,
                "Использование:\n.ha 1-50",
            )
            return

        count = max(
            1,
            min(
                50,
                int(arg),
            ),
        )

    else:
        count = random.randint(
            5,
            10,
        )

    laughs = [
        "LOL AHAHHAHAHAH",
        "XDXDXDXDXDXD",
        "АЗАЗЗАЗААЗЗА",
        "ВАХХВАХВАХВА",
        "ВАЗПВАХЗВПАЗЗВПАЗВПАЗЗВПА",
        "АХВХАХВАХВАХХВАХВА",
        "АХВХВАХВАХВАХ",
        "ПАХВХВПАХАХВП",
    ]

    for _ in range(count):
        await reply_text(
            message,
            random.choice(laughs),
        )

        await asyncio.sleep(0.05)


# ============================================================
# LOVE
# ============================================================

async def cmd_love(
    message,
    text,
):
    lines = [
        "🌚🌚❤❤❤🌚🌚🌚❤❤❤🌚🌚",
        "🌚❤❤❤❤❤🌚❤❤❤❤❤🌚",
        "🌚❤❤❤❤❤❤❤❤❤❤❤🌚",
        "🌚❤❤❤❤❤❤❤❤❤❤❤🌚",
        "🌚🌚❤❤❤❤❤❤❤❤❤🌚🌚",
        "🌚🌚🌚❤❤❤❤❤❤❤🌚🌚🌚",
        "🌚🌚🌚🌚❤❤❤❤❤🌚🌚🌚🌚",
        "🌚🌚🌚🌚🌚❤❤❤🌚🌚🌚🌚🌚",
    ]

    bot = message.get_bot()
    bc_id = get_business_id(message)

    sent = await bot.send_message(
        chat_id=message.chat_id,
        text=lines[0],
        business_connection_id=bc_id,
    )

    for i in range(
        1,
        len(lines),
    ):
        await asyncio.sleep(0.35)

        try:
            await bot.edit_message_text(
                chat_id=message.chat_id,
                message_id=sent.message_id,
                text="\n".join(
                    lines[:i + 1]
                ),
                business_connection_id=bc_id,
            )
        except TelegramError:
            break


# ============================================================
# QR
# ============================================================

async def cmd_qr(
    message,
    arg,
):
    if not arg and message.reply_to_message:
        arg = (
            message.reply_to_message.text
            or message.reply_to_message.caption
            or ""
        ).strip()

    if not arg:
        await reply_text(
            message,
            "Использование:\n.qr текст или URL",
        )
        return

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=4,
    )

    qr.add_data(arg)
    qr.make(fit=True)

    image = qr.make_image()

    output = io.BytesIO()
    output.name = "qr.png"

    image.save(
        output,
        format="PNG",
    )

    output.seek(0)

    await send_photo(
        message,
        output,
        caption="🔳 QR-код готов",
    )


# ============================================================
# QUOTE
# ============================================================

async def cmd_quote(message):
    reply = message.reply_to_message

    if not reply:
        await reply_text(
            message,
            "Ответь командой .quote на сообщение.",
        )
        return

    text = (
        reply.text
        or reply.caption
        or "📎 Медиа"
    )

    await reply_text(
        message,
        f"💬 Цитата:\n\n{text[:3500]}",
        parse_mode=None,
    )


# ============================================================
# WARN
# ============================================================

async def cmd_warn(message):
    reply = message.reply_to_message

    if not reply:
        await reply_text(
            message,
            "Ответь .warn на сообщение пользователя.",
        )
        return

    user = reply.from_user

    if not user:
        await reply_text(
            message,
            "Не удалось определить пользователя.",
        )
        return

    key = (
        message.chat_id,
        user.id,
    )

    warnings[key] = warnings.get(
        key,
        0,
    ) + 1

    await reply_text(
        message,
        "⚠️ Предупреждение выдано.\n"
        f"Количество: {warnings[key]}",
    )


async def cmd_unwarn(message):
    reply = message.reply_to_message

    if not reply:
        await reply_text(
            message,
            "Ответь .unwarn на сообщение пользователя.",
        )
        return

    user = reply.from_user

    if not user:
        await reply_text(
            message,
            "Не удалось определить пользователя.",
        )
        return

    key = (
        message.chat_id,
        user.id,
    )

    current = warnings.get(
        key,
        0,
    )

    if current <= 0:
        await reply_text(
            message,
            "У пользователя нет предупреждений.",
        )
        return

    warnings[key] = current - 1

    await reply_text(
        message,
        "✅ Предупреждение снято.\n"
        f"Осталось: {warnings[key]}",
    )


# ============================================================
# SUMMARY
# ============================================================

async def cmd_summary(
    message,
    arg,
):
    user_id = message.from_user.id if message.from_user else None
    if not user_id:
        return

    if not GIGACHAT_CREDENTIALS:
        await reply_text(
            message,
            "❌ GigaChat не настроен.\n\n"
            "Добавь GIGACHAT_CREDENTIALS=... в .env и перезапусти бота.",
        )
        return

    rows = get_chat_history(
        get_business_id(message),
        message.chat_id,
        100,
    )

    if not rows:
        await reply_text(
            message,
            "📭 В истории пока нет текстовых сообщений.\n\n"
            "Бот сможет делать пересказ только из сообщений, "
            "которые он получил после включения сохранения истории.",
        )
        return

    if not is_ai_subscription_active(user_id):
        allowed, used = consume_ai_daily_usage(
            user_id,
            "summary",
            SUMMARY_FREE_DAILY_LIMIT,
        )
        if not allowed:
            await send_ai_subscription_offer(message, "summary")
            return

    status = await reply_text(
        message,
        "🧠 Читаю последние 100 сообщений и делаю краткий пересказ...",
    )

    prompt = make_summary_prompt(rows)

    try:
        summary = await asyncio.to_thread(
            generate_ai_text,
            prompt,
            None,
            None,
            AI_FORMAT_SYSTEM_PROMPT,
        )

        if not summary:
            raise RuntimeError("Пустой ответ GigaChat")

        await send_ai_answer(
            message,
            status,
            summary,
            header="📝 <b>Краткий пересказ</b>\n\n",
        )

    except AIRefusedError:
        await _ai_edit_or_reply(message, status, AI_REFUSED_TEXT)

    except Exception:
        logger.exception("GigaChat summary error")
        await _ai_edit_or_reply(
            message,
            status,
            "⚠️ Не удалось сделать пересказ. Попробуй ещё раз чуть позже.",
        )


# ============================================================
# CHECK — AI-ПРОВЕРКА ЧЕКА ЧЕРЕЗ GIGACHAT VISION
# ============================================================

CHECK_FEATURE_NAME = ".check"


def make_check_prompt():
    now = datetime.now(AI_USAGE_TIMEZONE)

    return f"""
Ты — эксперт по проверке платёжных чеков и квитанций на признаки подлинности.

Текущая дата и время: {now.strftime("%d.%m.%Y, %H:%M")} (МСК).

Я пришлю тебе данные чека. Проанализируй их и дай краткий структурированный вывод.

Важные правила:
- Не выводи в ответе конфиденциальные данные из чека (номера операций, номера кошельков, телефоны, email, ФИО, суммы) — ссылайся на них обобщённо, например "номер операции указан".
- Не используй заголовки с # — для выделения ключевых слов можно использовать **жирный**.
- Не используй эмодзи.
- Будь лаконичен — не более 6-8 предложений.

Что нужно проверить:
1. Присутствуют ли обязательные для данного типа документа реквизиты (в общем виде, без их значений).
2. Сходится ли арифметика (сумма + комиссия = итог).
3. Посмотри дату и время операции на чеке. Обрати внимание, не в будущем ли указана дата операции.
4. Есть ли признаки, характерные для подделки (нестандартный формат номеров, отсутствие фискальных данных, нечитаемый QR-код).
5. Можно ли проверить чек через официальный сервис (ФНС, банк, платёжная система) — укажи какой, без адресов и данных чека.

Если возникает ошибка 502,не выдавай ссылку на https://api.giga.chat/v1/files,просто напиши "Ошибка. Скриншот не похож на чек"
В конце дай короткий вывод: похож чек на подлинный или вызывает сомнения, и что сделать для 100% проверки.


Данные чека:
[ВСТАВЬ СЮДА ДАННЫЕ ЧЕКА]

""".strip()


async def _download_replied_image(message):
    """Скачивает фото/изображение из сообщения, на которое ответили .check."""
    reply = getattr(message, "reply_to_message", None)

    if not reply:
        return None

    bot = message.get_bot()

    # Обычная фотография Telegram.
    photos = getattr(reply, "photo", None)
    if photos:
        photo = photos[-1]
        tg_file = await bot.get_file(photo.file_id)
        buffer = io.BytesIO()
        await tg_file.download_to_memory(buffer)
        return buffer.getvalue()

    # Изображение, отправленное как файл.
    document = getattr(reply, "document", None)
    if document:
        mime_type = (
            getattr(document, "mime_type", "") or ""
        ).lower()

        file_name = (
            getattr(document, "file_name", "") or ""
        ).lower()

        allowed_mime = {
            "image/jpeg",
            "image/png",
            "image/webp",
            "image/tiff",
            "image/bmp",
        }

        allowed_ext = (
            file_name.endswith(".jpg")
            or file_name.endswith(".jpeg")
            or file_name.endswith(".png")
            or file_name.endswith(".webp")
            or file_name.endswith(".tiff")
            or file_name.endswith(".bmp")
        )

        if mime_type in allowed_mime or allowed_ext:
            tg_file = await bot.get_file(document.file_id)
            buffer = io.BytesIO()
            await tg_file.download_to_memory(buffer)
            return buffer.getvalue()

    return None


async def cmd_ai(message, arg):
    """Свободный вопрос к GigaChat в Business-чате."""
    user_id = message.from_user.id if message.from_user else None
    question = (arg or "").strip()
    if not user_id:
        return
    if not question:
        await reply_text(
            message,
            "🪄 Напиши вопрос после команды.\nПример: <code>.ai как работает машинное обучение?</code>",
            parse_mode="HTML",
        )
        return
    if not GIGACHAT_CREDENTIALS:
        await reply_text(
            message,
            "❌ GigaChat не настроен. Добавь GIGACHAT_CREDENTIALS в .env / переменные хостинга.",
        )
        return

    status = await reply_text(message, "🪄 Думаю над ответом...")
    prompt = (
        "Ты — полезный русскоязычный помощник. Ответь непосредственно на вопрос "
        "пользователя, учитывая контекст и формулировку. Не начинай с шаблонных "
        "фраз о том, что ты языковая модель или искусственный интеллект. "
        "Не отказывайся от безобидных вопросов из-за разговорного стиля, сленга "
        "или ненормативной лексики; воспринимай их как обычную часть речи. "
        "Если запрос неоднозначен — уточни или обозначь допущение. "
        "Если не знаешь точного ответа, честно скажи об этом и предложи полезный "
        "способ разобраться. Соблюдай применимые правила безопасности и закона. "
        "Пиши естественно, по-русски, структурируй ответ только когда это помогает.\n\n"
        f"Вопрос пользователя:\n{question[:10000]}"
    )
    try:
        answer = await asyncio.to_thread(
            generate_ai_text,
            prompt,
            None,
            0.7,
            AI_FORMAT_SYSTEM_PROMPT,
        )
        answer = (answer or "").strip()
        if not answer:
            raise RuntimeError("GigaChat вернул пустой ответ")
        await send_ai_answer(message, status, answer)
    except AIRefusedError:
        await _ai_edit_or_reply(message, status, AI_REFUSED_TEXT)
    except Exception:
        logger.exception("GigaChat .ai error")
        await _ai_edit_or_reply(
            message,
            status,
            "⚠️ Не удалось получить ответ. Попробуй ещё раз позже.",
        )


async def cmd_check(message, arg):
    """Проверяет фото чека через GigaChat Vision."""
    user_id = message.from_user.id if message.from_user else None
    if not user_id:
        return

    if not GIGACHAT_CREDENTIALS:
        await reply_text(
            message,
            "❌ GigaChat не настроен.\n\n"
            "Добавь GIGACHAT_CREDENTIALS в переменные Railway "
            "и перезапусти бота.",
        )
        return

    image_bytes = await _download_replied_image(message)

    if not image_bytes:
        await reply_text(
            message,
            "🧾 Ответь командой <code>.check</code> именно на фотографию "
            "или файл с изображением чека.",
            parse_mode="HTML",
        )
        return

    if not is_ai_subscription_active(user_id):
        allowed, used = consume_ai_daily_usage(
            user_id,
            "check",
            CHECK_FREE_DAILY_LIMIT,
        )
        if not allowed:
            await send_ai_subscription_offer(message, "check")
            return

    status = await reply_text(
        message,
        "Проверяю чек.. подождите",
    )

    try:
        result = await asyncio.to_thread(
            generate_ai_text,
            make_check_prompt(),
            image_bytes,
            None,
            AI_FORMAT_SYSTEM_PROMPT,
        )

        if not result:
            raise RuntimeError("GigaChat вернул пустой ответ")

        await send_ai_answer(
            message,
            status,
            result.strip(),
            header="🧾 <b>Проверка чека</b>\n\n",
        )

    except AIRefusedError:
        await _ai_edit_or_reply(message, status, AI_REFUSED_TEXT)

    except Exception as exc:
        logger.exception("GigaChat check error")

        error_text = (
            "⚠️ <b>Не удалось проверить чек через GigaChat Vision.</b>\n\n"
            f"Ошибка: {html.escape(str(exc))}"
        )

        try:
            await status.edit_text(
                error_text,
                parse_mode="HTML",
            )
        except Exception:
            await reply_text(
                message,
                error_text,
                parse_mode="HTML",
            )


# ============================================================
# PORTRET
# ============================================================

async def _get_user_gifts_for_portret(bot, user_id):
    gifts = []
    offset = None

    while True:
        kwargs = {
            "user_id": user_id,
            "limit": 100,
            "sort_by_price": False,
        }

        if offset:
            kwargs["offset"] = offset

        result = await bot.get_user_gifts(**kwargs)
        gifts.extend(result.gifts)

        offset = result.next_offset
        if not offset:
            break

    return gifts


def _format_gift_for_portret(owned, index):
    gift = getattr(owned, "gift", None)
    sender = getattr(owned, "sender_user", None)

    sender_text = "неизвестный отправитель"
    if sender:
        username = getattr(sender, "username", None)
        sender_text = (
            f"@{username}"
            if username
            else getattr(sender, "full_name", None) or str(sender.id)
        )

    gift_type = getattr(owned, "type", "")
    star_count = getattr(gift, "star_count", None)
    emoji = "🎁"

    sticker = getattr(gift, "sticker", None)
    if sticker and getattr(sticker, "emoji", None):
        emoji = sticker.emoji

    # В разных версиях Bot API текст подарка может находиться
    # непосредственно в OwnedGift либо в его дополнительных полях.
    gift_caption = (
        getattr(owned, "text", None)
        or getattr(owned, "caption", None)
        or getattr(gift, "text", None)
        or getattr(gift, "caption", None)
    )

    parts = [
        f"{index}. {emoji}",
        f"от {sender_text}",
        "уникальный" if gift_type == "unique" else "обычный",
    ]

    if star_count is not None:
        parts.append(f"⭐ {star_count}")

    if gift_caption:
        safe_caption = str(gift_caption).strip().replace("\n", " ")
        if safe_caption:
            parts.append(f'подпись: "{safe_caption[:300]}"')

    return " — ".join(parts)


def format_ai_portrait_html(text):
    """Совместимость: Markdown от GigaChat -> Telegram HTML."""
    return ai_markdown_to_html(text)


def make_portret_prompt(
    target,
    profile_text,
    chat_rows,
    gifts_text,
    avatar_available,
):
    target_id = getattr(target, "id", "неизвестно")

    chat_lines = []
    for sender_name, msg_text in chat_rows:
        if not msg_text:
            continue
        chat_lines.append(f"{sender_name}: {msg_text}")

    chat_text = "\n".join(chat_lines[-300:])

    return f"""
Ты создаёшь осторожный психологический портрет пользователя по доступным цифровым следам.

ВАЖНО:
- Это НЕ медицинский диагноз и НЕ клиническое заключение.
- Не утверждай наличие психических расстройств, заболеваний или диагнозов.
- Не делай выводов о возрасте, расе, религии, сексуальной ориентации, политических взглядах,
  состоянии здоровья или других чувствительных характеристиках, если они прямо не указаны.
- Не выдавай догадки за факты.
- Отделяй наблюдаемое поведение от вероятных интерпретаций.
- Если данных мало, прямо скажи об этом.
- Не оскорбляй человека и не используй уничижительные ярлыки.
- Не делай выводов только по аватарке; учитывай её лишь как визуальный контекст,
  если он действительно доступен.

Профиль:
{profile_text}

Аватарка:
{"аватарка доступна для анализа" if avatar_available else "аватарка недоступна"}

Подарки и подписи:
{gifts_text or "нет доступных данных о подарках"}

Переписка:
{chat_text or "нет текстовой переписки"}

Сделай компактный портрет примерно на 7–10 предложений.
Опиши:
1) заметные особенности стиля общения;
2) типичные темы и интересы, которые прямо видны из переписки;
3) как человек обычно реагирует на собеседника;
4) вероятные коммуникативные привычки;
5) сильные стороны поведения, если они действительно видны;
6) возможные особенности или риски общения, но только как осторожные гипотезы;
7) что остаётся неизвестным из-за недостатка данных.

Не придумывай факты и не ставь диагнозов.

ФОРМАТ ОТВЕТА:
- Не используй Markdown, тройные обратные кавычки и символы `*` для оформления.
- Пиши обычным текстом. Заголовки разделов выделяй парой ** в начале и конце названия — бот автоматически превратит их в жирный текст.
- Не используй HTML-теги.
""".strip()


async def cmd_portret(message, arg):
    user_id = message.from_user.id if message.from_user else None
    if not user_id:
        return

    bot = message.get_bot()

    if not GIGACHAT_CREDENTIALS:
        await reply_text(
            message,
            "❌ GigaChat не настроен. Добавьте GIGACHAT_CREDENTIALS в .env.",
        )
        return

    reply = getattr(message, "reply_to_message", None)
    target = getattr(reply, "from_user", None) if reply else None

    if not target:
        await reply_text(
            message,
            "👤 Использование: ответьте командой .portret на сообщение пользователя.",
        )
        return

    if not is_ai_subscription_active(user_id):
        allowed, used = consume_ai_daily_usage(
            user_id,
            "portret",
            PORTRET_FREE_DAILY_LIMIT,
        )
        if not allowed:
            await send_ai_subscription_offer(message, "portret")
            return

    status = await reply_text(
        message,
        "🧠 Изучаю профиль, доступные подарки и переписку пользователя...",
    )

    try:
        profile = await bot.get_chat(target.id)

        username = getattr(target, "username", None)
        full_name = getattr(target, "full_name", None) or "Без имени"
        bio = getattr(profile, "bio", None) or getattr(profile, "description", None)

        profile_lines = [
            f"Имя: {full_name}",
            f"Username: @{username}" if username else "Username: нет",
            f"ID: {target.id}",
            f"Premium: {'да' if getattr(target, 'is_premium', False) else 'нет'}",
            f"Описание/bio: {bio or 'не указано или недоступно'}",
        ]

        avatar_available = False
        avatar_bytes = None
        try:
            avatar_bytes = await _download_profile_photo(
                bot,
                target.id,
            )
            avatar_available = bool(avatar_bytes)
        except Exception:
            logger.exception(
                "Не удалось получить аватар пользователя %s",
                target.id,
            )

        gifts = []
        try:
            gifts = await _get_user_gifts_for_portret(bot, target.id)
        except TelegramError:
            logger.exception(
                "Не удалось получить подарки пользователя %s",
                target.id,
            )

        gifts_text = "\n".join(
            _format_gift_for_portret(gift, i)
            for i, gift in enumerate(gifts[:100], 1)
        )

        rows = get_chat_history(
            get_business_id(message),
            message.chat_id,
            HISTORY_LIMIT,
        )

        prompt = make_portret_prompt(
            target,
            "\n".join(profile_lines),
            rows,
            gifts_text,
            avatar_available,
        )

        portrait = await asyncio.to_thread(
            generate_ai_text,
            prompt,
            avatar_bytes,
            None,
            AI_FORMAT_SYSTEM_PROMPT,
        )

        if not portrait:
            raise RuntimeError("Пустой ответ GigaChat")

        await send_ai_answer(
            message,
            status,
            portrait,
            header=(
                f"🧠 <b>Психологический портрет: "
                f"{html.escape(full_name)}</b>\n\n"
            ),
        )

    except AIRefusedError:
        await _ai_edit_or_reply(message, status, AI_REFUSED_TEXT)

    except Exception as exc:
        logger.exception("GigaChat portrait error")

        try:
            await status.edit_text(
                "⚠️ Не удалось составить портрет.\n\n"
                f"Ошибка: {html.escape(str(exc))}",
                parse_mode="HTML",
            )
        except Exception:
            await reply_text(
                message,
                "⚠️ Не удалось составить портрет.\n\n"
                f"Ошибка: {html.escape(str(exc))}", parse_mode="HTML",
            )


# ============================================================
# GIFTS
# ============================================================

async def cmd_gifts(message):
    """
    Показывает подарки пользователя:
    - эмодзи подарка;
    - username / имя отправителя;
    - стоимость каждого обычного подарка;
    - общую стоимость обычных подарков в Telegram Stars.
    """

    bot = message.get_bot()

    target_user = message.from_user

    reply = getattr(
        message,
        "reply_to_message",
        None,
    )

    if reply and getattr(
        reply,
        "from_user",
        None,
    ):
        target_user = reply.from_user

    if not target_user:
        await reply_text(
            message,
            "❌ Не удалось определить пользователя.",
        )
        return

    try:
        all_gifts = []
        offset = None

        while True:
            kwargs = {
                "user_id": target_user.id,
                "limit": 100,
                "sort_by_price": False,
            }

            if offset:
                kwargs["offset"] = offset

            result = await bot.get_user_gifts(
                **kwargs
            )

            all_gifts.extend(
                result.gifts
            )

            offset = result.next_offset

            if not offset:
                break

        if not all_gifts:
            await reply_text(
                message,
                "🎁 У пользователя нет подарков.",
            )
            return

        lines = [
            "🎁 Подарки:",
            "",
        ]

        total_stars = 0
        priced_gifts = 0
        unique_count = 0

        for i, owned in enumerate(
            all_gifts,
            1,
        ):
            gift = getattr(
                owned,
                "gift",
                None,
            )

            sender = getattr(
                owned,
                "sender_user",
                None,
            )

            if sender:
                username = getattr(
                    sender,
                    "username",
                    None,
                )

                if username:
                    sender_text = f"@{username}"
                else:
                    full_name = getattr(
                        sender,
                        "full_name",
                        None,
                    )

                    if full_name:
                        sender_text = full_name
                    else:
                        sender_text = str(
                            sender.id
                        )
            else:
                sender_text = (
                    "неизвестный пользователь"
                )

            emoji = "🎁"

            gift_type = getattr(
                owned,
                "type",
                "",
            )

            if gift_type == "regular":
                price = getattr(
                    gift,
                    "star_count",
                    None,
                )

                if price is not None:
                    total_stars += price
                    priced_gifts += 1

                sticker = getattr(
                    gift,
                    "sticker",
                    None,
                )

                if sticker:
                    sticker_emoji = getattr(
                        sticker,
                        "emoji",
                        None,
                    )

                    if sticker_emoji:
                        emoji = sticker_emoji

                if price is not None:
                    lines.append(
                        f"{i}. {emoji} — от "
                        f"{sender_text} — ⭐ {price}"
                    )
                else:
                    lines.append(
                        f"{i}. {emoji} — от "
                        f"{sender_text}"
                    )

            elif gift_type == "unique":
                unique_count += 1

                lines.append(
                    f"{i}. 💎 — от {sender_text} "
                    f"— уникальный подарок"
                )

            else:
                lines.append(
                    f"{i}. {emoji} — от {sender_text}"
                )

        lines.extend(
            [
                "",
                "━━━━━━━━━━━━━━",
                f"📦 Всего подарков: {len(all_gifts)}",
                f"💰 Общая стоимость: ⭐ {total_stars}",
            ]
        )

        if unique_count > 0:
            lines.append(
                f"💎 Уникальных подарков: {unique_count}"
            )

            lines.append(
                "ℹ️ Стоимость уникальных подарков "
                "не включена в общую сумму."
            )

        result_text = "\n".join(lines)

        for start in range(
            0,
            len(result_text),
            3900,
        ):
            await reply_text(
                message,
                result_text[
                    start:start + 3900
                ],
            )

    except TelegramError as exc:
        logger.exception(
            "Gifts error"
        )

        await reply_text(
            message,
            format_command_error(".gifts", exc),
            parse_mode="HTML",
        )

    except Exception as exc:
        logger.exception(
            "Unexpected gifts error"
        )

        await reply_text(
            message,
            format_command_error(".gifts", exc),
            parse_mode="HTML",
        )


# ============================================================
# FRIENDLIST (Premium) — цепочка близости по подписям к подаркам
# ============================================================

FRIENDLIST_DEFAULT_PEOPLE = 8
FRIENDLIST_MIN_PEOPLE = 3
FRIENDLIST_MAX_PEOPLE = 12
FRIENDLIST_MAX_GIFT_PAGES = 6  # до 600 подарков
FRIENDLIST_LINK_OWNERS = 3      # звено 2: у скольких людей из топа смотрим подарки
FRIENDLIST_LINK_PEOPLE = 3      # звено 2: сколько дарителей показываем каждому
FRIENDLIST_LINK_GIFT_PAGES = 2  # звено 2: до 200 подарков на человека


async def _friendlist_fetch_gifts(bot, user_id, max_pages=FRIENDLIST_MAX_GIFT_PAGES):
    gifts = []
    offset = None
    for _ in range(max_pages):
        kwargs = {"user_id": user_id, "limit": 100, "sort_by_price": False}
        if offset:
            kwargs["offset"] = offset
        result = await bot.get_user_gifts(**kwargs)
        gifts.extend(result.gifts)
        offset = result.next_offset
        if not offset:
            break
    return gifts


async def _friendlist_attach_links(bot, chain):
    """Звено 2: кто дарил людям из топа первого звена и кем они им приходятся."""
    owners = [p for p in chain.people if p.user_id and not p.hidden][:FRIENDLIST_LINK_OWNERS]
    if not owners:
        return
    sem = asyncio.Semaphore(3)

    async def one(person):
        async with sem:
            try:
                owned = await asyncio.wait_for(
                    _friendlist_fetch_gifts(bot, person.user_id, FRIENDLIST_LINK_GIFT_PAGES),
                    timeout=25,
                )
                return person.user_id, friendlist_records(owned)
            except Exception as exc:
                # скрытые подарки / приватность / таймаут — звено просто помечаем
                logger.info("FRIENDLIST: подарки user_id=%s недоступны: %s", person.user_id, exc)
                return person.user_id, None

    sub_records = dict(await asyncio.gather(*(one(p) for p in owners)))
    friendlist_build_links(chain, sub_records, FRIENDLIST_LINK_PEOPLE)


def _friendlist_caption(name, chain):
    return (
        f"⛓ Цепочка близости: {name}\n"
        f"🎁 Подарков: {chain.total_gifts} · с подписями: {chain.signed_gifts} · "
        f"отправителей: {chain.senders}"
    )


async def _friendlist_avatar(bot, user_id):
    """Аватар или None: у чужих отправителей Bot API может его не отдать."""
    try:
        return await asyncio.wait_for(_download_profile_photo(bot, user_id), timeout=12)
    except Exception:
        logger.info("FRIENDLIST: нет аватара user_id=%s", user_id)
        return None


async def _friendlist_avatars(bot, user_ids):
    sem = asyncio.Semaphore(4)

    async def one(uid):
        async with sem:
            return uid, await _friendlist_avatar(bot, uid)

    return dict(await asyncio.gather(*(one(uid) for uid in user_ids)))


def _friendlist_target(message):
    """Цель: автор сообщения, на которое ответили; иначе собеседник по личному чату."""
    reply = getattr(message, "reply_to_message", None)
    user = getattr(reply, "from_user", None) if reply else None
    if user is not None:
        return {
            "id": user.id,
            "first_name": user.first_name or "",
            "last_name": user.last_name or "",
            "username": user.username or "",
            "is_bot": bool(getattr(user, "is_bot", False)),
        }
    chat = getattr(message, "chat", None)
    if chat is not None and getattr(chat, "type", "") == "private":
        return {
            "id": chat.id,
            "first_name": getattr(chat, "first_name", "") or "",
            "last_name": getattr(chat, "last_name", "") or "",
            "username": getattr(chat, "username", "") or "",
            "is_bot": False,
        }
    return None


async def _friendlist_drop(bot, message, status):
    if status is None:
        return
    try:
        await bot.delete_business_messages(
            business_connection_id=get_business_id(message),
            message_ids=[status.message_id],
        )
    except Exception:
        logger.info("FRIENDLIST: не удалось удалить статус-сообщение")


async def cmd_friendlist(message, arg=""):
    bot = message.get_bot()

    target = _friendlist_target(message)
    if not target:
        await reply_text(
            message,
            "⛓ Использование: ответь командой <code>.friendlist</code> на сообщение пользователя.",
            parse_mode="HTML",
        )
        return
    if target["is_bot"]:
        await reply_text(message, "🤖 У ботов нет подарков, цепочку построить нельзя.")
        return

    limit = FRIENDLIST_DEFAULT_PEOPLE
    match = re.search(r"\d+", arg or "")
    if match:
        limit = max(FRIENDLIST_MIN_PEOPLE, min(FRIENDLIST_MAX_PEOPLE, int(match.group())))

    status = await reply_text(message, "⛓ Читаю подписи к подаркам и строю цепочку близости...")

    try:
        owned = await _friendlist_fetch_gifts(bot, target["id"])
        if not owned:
            await reply_text(
                message,
                "🎁 У пользователя нет видимых подарков: цепочку построить не из чего.",
            )
            return

        chain = friendlist_build_chain(
            target["id"],
            target["first_name"],
            target["last_name"],
            friendlist_records(owned),
            limit,
        )

        await _friendlist_attach_links(bot, chain)

        sender_ids = {p.user_id for p in chain.people if p.user_id}
        for link in chain.links:
            sender_ids |= {p.user_id for p in link.people if p.user_id}
        avatars, target_avatar = await asyncio.gather(
            _friendlist_avatars(bot, sender_ids),
            _friendlist_avatar(bot, target["id"]),
        )

        png = await asyncio.to_thread(
            friendlist_render, target, chain, target_avatar, avatars
        )

        name = (
            " ".join(x for x in (target["first_name"], target["last_name"]) if x)
            or (f"@{target['username']}" if target["username"] else f"ID {target['id']}")
        )
        caption = _friendlist_caption(name, chain)

        await send_photo(message, png, caption)

    except TelegramError as exc:
        logger.exception("Friendlist error")
        await reply_text(message, format_command_error(".friendlist", exc), parse_mode="HTML")

    except Exception as exc:
        logger.exception("Unexpected friendlist error")
        await reply_text(message, format_command_error(".friendlist", exc), parse_mode="HTML")

    finally:
        await _friendlist_drop(bot, message, status)


# ============================================================
# TIME IN BUSINESS NAME
# ============================================================

_TIME_SUFFIX_RE = re.compile(r"\s*\[\d{1,2}:\d{2}\]\s*$")


def _time_display_name(first_name, last_name, now=None):
    """Собирает имя с московским временем, не допуская накопления [HH:MM]."""
    now = now or datetime.now(TIMEZONE_MSK)
    time_text = f"[{now.hour}:{now.minute:02d}]"

    first = _TIME_SUFFIX_RE.sub("", first_name or "").strip()
    last = _TIME_SUFFIX_RE.sub("", last_name or "").strip()

    if last:
        # Сохраняем отображаемое имя вида: Анонимный господин [4:30].
        last = f"{last} {time_text}"[:64]
        return first[:64] or "Пользователь", last

    return f"{first or 'Пользователь'} {time_text}"[:64], ""


async def _update_time_profile(bot, bc_id):
    """Обновляет имя конкретного Business-аккаунта по московскому времени."""
    profile = time_profiles.get(bc_id)
    if not profile or not profile.get("enabled"):
        return

    first_name, last_name = _time_display_name(
        profile.get("first_name", ""),
        profile.get("last_name", ""),
    )

    await bot.set_business_account_name(
        business_connection_id=bc_id,
        first_name=first_name,
        last_name=last_name,
    )


async def _time_update_loop(app):
    """Обновляет все активные .time ровно на границе каждой минуты по МСК."""
    while True:
        now = datetime.now(TIMEZONE_MSK)
        next_minute = (now + timedelta(minutes=1)).replace(
            second=0,
            microsecond=0,
        )
        await asyncio.sleep(max(0.05, (next_minute - now).total_seconds()))

        for bc_id, profile in list(time_profiles.items()):
            if not profile.get("enabled"):
                continue

            try:
                await _update_time_profile(app.bot, bc_id)
            except TelegramError:
                logger.exception(
                    "TIME update Telegram error | business_connection=%s",
                    bc_id,
                )
            except Exception:
                logger.exception(
                    "TIME update error | business_connection=%s",
                    bc_id,
                )


# ============================================================
# STREAKS / ОГОНЁК
# ============================================================

STREAK_TIMEZONE = timezone(timedelta(hours=3), name="MSK")
STREAK_IMAGE_PATHS = {
    1: _PROJECT_DIR / "fire.png",
    2: _PROJECT_DIR / "fire2.png",
    3: _PROJECT_DIR / "fire4.png",
}

# Фото-напоминание для 1 уровня огонька (используется только когда
# огонёк рискует погаснуть и его уровень равен 1).
STREAK_SLEEP_IMAGE_PATH = _PROJECT_DIR / "firesleep1.png"

# Во сколько по МСК проверять, не рискуют ли активные огоньки сгореть
# из-за того, что владелец и/или собеседник ещё не написали сегодня.
STREAK_REMINDER_HOUR = 22


def streak_today():
    return datetime.now(STREAK_TIMEZONE).date().isoformat()


def streak_key(message):
    return get_business_id(message), message.chat_id


def _day_word(n):
    """Возвращает правильное русское склонение слова «день» для числа n."""
    n = abs(int(n))

    if 11 <= n % 100 <= 14:
        return "дней"

    last_digit = n % 10

    if last_digit == 1:
        return "день"

    if 2 <= last_digit <= 4:
        return "дня"

    return "дней"


def record_streak_activity(business_connection_id, chat_id, sender_role):
    """Отмечает активность роли (owner/interlocutor) за сегодня.

    Возвращает True, если именно этим сообщением сегодняшний день
    огонька был засчитан впервые — то есть до этого сообщения
    отметилась максимум одна сторона, а после него отметились обе.
    В остальных случаях (день ещё не полный, уже был полным, огонёк
    не активен и т.п.) возвращает False.
    """
    if not business_connection_id or chat_id is None:
        return False
    if sender_role not in {"owner", "interlocutor"}:
        return False

    today = streak_today()
    with sqlite3.connect(STREAK_DB) as conn:
        row = conn.execute(
            """SELECT started_date, stopped_at FROM streaks
               WHERE business_connection_id = ? AND chat_id = ?""",
            (business_connection_id, chat_id),
        ).fetchone()
        if not row or row[1] is not None or today < row[0]:
            return False

        before = conn.execute(
            """SELECT COUNT(DISTINCT sender_role) FROM streak_activity
               WHERE business_connection_id = ? AND chat_id = ?
                 AND activity_date = ?""",
            (business_connection_id, chat_id, today),
        ).fetchone()[0]

        conn.execute(
            """INSERT OR IGNORE INTO streak_activity
               (business_connection_id, chat_id, activity_date, sender_role)
               VALUES (?, ?, ?, ?)""",
            (business_connection_id, chat_id, today, sender_role),
        )

        after = conn.execute(
            """SELECT COUNT(DISTINCT sender_role) FROM streak_activity
               WHERE business_connection_id = ? AND chat_id = ?
                 AND activity_date = ?""",
            (business_connection_id, chat_id, today),
        ).fetchone()[0]

    return before < 2 and after == 2


async def notify_streak_day_completed(message):
    """Отправляет уведомление о засчитанном дне прямо в Business-чат."""
    business_connection_id = get_business_id(message)
    chat_id = message.chat_id
    days = get_streak_days(business_connection_id, chat_id)
    level = get_streak_level(days)

    text = (
        "🔥 Огонёк загорелся!\n\n"
        f"Сегодняшний день засчитан. Всего: {days} {_day_word(days)}.\n"
        f"Уровень: {level}"
    )

    try:
        await reply_text(message, text)
        logger.info(
            "STREAK day completed notice sent | business_connection=%s chat=%s days=%s level=%s",
            business_connection_id, chat_id, days, level,
        )
        return True
    except TelegramError as exc:
        logger.exception(
            "Не удалось отправить уведомление о засчитанном дне огонька | "
            "business_connection=%s chat=%s error=%s",
            business_connection_id, chat_id, exc,
        )
        return False


def get_streak_days(business_connection_id, chat_id):
    with sqlite3.connect(STREAK_DB) as conn:
        row = conn.execute(
            """SELECT started_date, stopped_at FROM streaks
               WHERE business_connection_id = ? AND chat_id = ?""",
            (business_connection_id, chat_id),
        ).fetchone()
        if not row:
            return 0

        started_date, stopped_at = row
        end_date = (
            datetime.fromtimestamp(stopped_at, STREAK_TIMEZONE).date()
            if stopped_at is not None
            else datetime.now(STREAK_TIMEZONE).date()
        )
        active = conn.execute(
            """SELECT activity_date FROM streak_activity
               WHERE business_connection_id = ? AND chat_id = ?
                 AND activity_date >= ? AND activity_date <= ?
               GROUP BY activity_date
               HAVING COUNT(DISTINCT sender_role) = 2
               ORDER BY activity_date ASC""",
            (business_connection_id, chat_id, started_date, end_date.isoformat()),
        ).fetchall()

    active_days = {datetime.strptime(x[0], "%Y-%m-%d").date() for x in active}
    current = datetime.strptime(started_date, "%Y-%m-%d").date()
    total = 0
    while current <= end_date and current in active_days:
        total += 1
        current += timedelta(days=1)
    return total


async def get_streak_partner_name(business_connection_id, chat_id, owner_id=None):
    """Возвращает сохранённое имя партнёра огонька.

    Имя хранится вместе с огоньком, поэтому для этой функции не нужна
    постоянная история переписки.
    """
    with sqlite3.connect(STREAK_DB) as conn:
        row = conn.execute(
            "SELECT partner_name FROM streaks WHERE business_connection_id = ? AND chat_id = ?",
            (business_connection_id, chat_id),
        ).fetchone()

    if row and row[0]:
        return (decrypt_text(row[0]) or "").strip()

    # Для старых огоньков без partner_name пробуем временную историю,
    # если она ещё есть в текущем запуске.
    with RUNTIME_DB as conn:
        params = [business_connection_id, chat_id]
        owner_filter = ""
        if owner_id is not None:
            owner_filter = "AND bm.sender_id != ?"
            params.append(owner_id)
        row = conn.execute(
            f"""SELECT bm.sender_name
                FROM business_messages AS bm
                WHERE bm.business_connection_id = ?
                  AND bm.chat_id = ?
                  AND bm.sender_id IS NOT NULL
                  {owner_filter}
                ORDER BY bm.id DESC LIMIT 1""",
            tuple(params),
        ).fetchone()

    return (row[0].strip() if row and row[0] else "собеседником")


def get_streak_level(days):
    """Возвращает уровень огонька: 1 — до 10 дней, 2 — от 10, 3 — от 30."""
    if days >= 30:
        return 3
    if days >= 10:
        return 2
    return 1


def build_streak_caption(partner_name, days, status="запущен"):
    # При запуске показываем первый день, даже если оба участника
    # ещё не успели написать сообщения. В базе при этом остаётся 0
    # фактически засчитанных дней до активности обоих участников.
    display_days = max(1, days)
    day_word = _day_word(display_days)
    hint = "\n💬 День засчитается, когда вы оба напишете." if days == 0 else ""
    return (
        f"🔥 Ваш огонёк с «{partner_name}» {status}.\n\n"
        f"Длится: {display_days} {day_word}.\n"
        f"Уровень: {get_streak_level(display_days)}"
        f"{hint}"
    )


async def cmd_ogonek(message):
    bc_id, chat_id = streak_key(message)
    today = streak_today()
    owner_id = business_owner_ids.get(bc_id)
    if owner_id is None and message.from_user:
        owner_id = message.from_user.id

    partner_name = await get_streak_partner_name(
        bc_id,
        chat_id,
        owner_id,
    )

    with sqlite3.connect(STREAK_DB) as conn:
        row = conn.execute(
            """SELECT started_date, stopped_at FROM streaks
               WHERE business_connection_id = ? AND chat_id = ?""",
            (bc_id, chat_id),
        ).fetchone()

        already_active = bool(row and row[1] is None)

        if not already_active:
            conn.execute(
                """INSERT INTO streaks
                   (business_connection_id, chat_id, started_date, stopped_at, partner_name)
                   VALUES (?, ?, ?, NULL, ?)
                   ON CONFLICT(business_connection_id, chat_id) DO UPDATE SET
                   started_date = excluded.started_date,
                   stopped_at = NULL,
                   partner_name = excluded.partner_name""",
                (bc_id, chat_id, today, encrypt_text(partner_name)),
            )

    days = get_streak_days(bc_id, chat_id)
    status = "уже запущен" if already_active else "запущен"
    caption = build_streak_caption(partner_name, days, status)
    image_path = STREAK_IMAGE_PATHS[get_streak_level(max(1, days))]

    try:
        with image_path.open("rb") as photo:
            await send_photo(message, photo, caption)
    except FileNotFoundError:
        logger.error("Файл уровня огонька не найден: %s", image_path)
        await reply_text(
            message,
            caption + f"\n\n⚠️ Не найден файл {image_path.name}.",
        )


def get_streak(business_connection_id, chat_id):
    with sqlite3.connect(STREAK_DB) as conn:
        return conn.execute(
            """SELECT started_date, stopped_at FROM streaks WHERE business_connection_id = ? AND chat_id = ?""",
            (business_connection_id, chat_id),
        ).fetchone()


async def cmd_streak(message):
    bc_id, chat_id = streak_key(message)
    row = get_streak(bc_id, chat_id)
    if not row or row[1] is not None:
        await reply_text(message, "🔥 В этом чате огонёк не запущен.")
        return

    owner_id = business_owner_ids.get(bc_id)
    if owner_id is None and message.from_user:
        owner_id = message.from_user.id

    partner_name = await get_streak_partner_name(bc_id, chat_id, owner_id)
    days = get_streak_days(bc_id, chat_id)
    await reply_text(
        message,
        build_streak_caption(partner_name, days, "активен"),
    )


async def cmd_streaks(message):
    bc_id = get_business_id(message)
    owner_id = business_owner_ids.get(bc_id)
    if owner_id is None and message.from_user:
        owner_id = message.from_user.id

    with sqlite3.connect(STREAK_DB) as conn:
        rows = conn.execute(
            """SELECT chat_id FROM streaks
               WHERE business_connection_id = ? AND stopped_at IS NULL
               ORDER BY chat_id""",
            (bc_id,),
        ).fetchall()

    if not rows:
        await reply_text(message, "🔥 Активных огоньков нет.")
        return

    lines = ["🔥 Все активные огоньки:", ""]
    for (chat_id,) in rows:
        partner_name = await get_streak_partner_name(
            bc_id,
            chat_id,
            owner_id,
        )
        days = get_streak_days(bc_id, chat_id)
        lines.append(
            f"• {partner_name}: {days} дн. · уровень {get_streak_level(days)}"
        )

    await reply_text(message, "\n".join(lines))


async def cmd_stop_streak(message):
    bc_id, chat_id = streak_key(message)
    with sqlite3.connect(STREAK_DB) as conn:
        row = conn.execute(
            """SELECT stopped_at FROM streaks
               WHERE business_connection_id = ? AND chat_id = ?""",
            (bc_id, chat_id),
        ).fetchone()
        if not row or row[0] is not None:
            await reply_text(message, "🔥 В этом чате нет активного огонька.")
            return
        conn.execute(
            """UPDATE streaks SET stopped_at = ?
               WHERE business_connection_id = ? AND chat_id = ?""",
            (time.time(), bc_id, chat_id),
        )
    await reply_text(message, "🕯 Огонёк погашен.")


async def _resolve_streak_owner_id(bot, business_connection_id):
    """Достаёт id владельца Business-аккаунта из кэша либо через API."""
    owner_id = business_owner_ids.get(business_connection_id)

    if owner_id is not None:
        return owner_id

    try:
        connection = await bot.get_business_connection(business_connection_id)
        if connection and connection.user:
            owner_id = connection.user.id
            business_owner_ids[business_connection_id] = owner_id
    except TelegramError:
        logger.exception(
            "Не удалось получить владельца Business-аккаунта для напоминания "
            "об огоньке | business_connection=%s",
            business_connection_id,
        )

    return owner_id


async def _send_streak_reminder(
    bot,
    chat_id,
    text,
    level,
    business_connection_id=None,
):
    """Отправляет напоминание об огоньке.

    Для уровня 1 отправляется фото firesleep1.png с текстом в подписи.
    Для остальных уровней (2, 3) отправляется обычное текстовое сообщение.
    Если файл firesleep1.png не найден или отправка фото не удалась,
    происходит откат на обычный текст, чтобы напоминание в любом случае
    дошло до пользователя.
    """
    kwargs = {"chat_id": chat_id}

    if business_connection_id:
        kwargs["business_connection_id"] = business_connection_id

    if level == 1 and STREAK_SLEEP_IMAGE_PATH.is_file():
        try:
            with STREAK_SLEEP_IMAGE_PATH.open("rb") as photo:
                await bot.send_photo(
                    photo=photo,
                    caption=text,
                    **kwargs,
                )
            return
        except TelegramError:
            logger.exception(
                "Не удалось отправить firesleep1.png для напоминания об огоньке, "
                "отправляю обычным текстом | chat=%s business_connection=%s",
                chat_id,
                business_connection_id,
            )

    await bot.send_message(
        text=text,
        **kwargs,
    )


async def _check_and_send_streak_reminders(bot):
    """Проверяет все активные огоньки и шлёт напоминание,
    если сегодня ещё не написал владелец, собеседник или оба.

    Напоминание уходит двумя путями:
    - владельцу Business-аккаунта в личные сообщения боту;
    - прямо в сам Business-чат с собеседником, чтобы уведомление увидели
      обе стороны переписки.

    Для огоньков 1 уровня оба напоминания отправляются с фото
    firesleep1.png, для остальных уровней — обычным текстом.
    """
    today = streak_today()

    with sqlite3.connect(STREAK_DB) as conn:
        streak_rows = conn.execute(
            """SELECT business_connection_id, chat_id FROM streaks
               WHERE stopped_at IS NULL"""
        ).fetchall()

    for business_connection_id, chat_id in streak_rows:
        with sqlite3.connect(STREAK_DB) as conn:
            roles_present = {
                row[0]
                for row in conn.execute(
                    """SELECT sender_role FROM streak_activity
                       WHERE business_connection_id = ? AND chat_id = ?
                         AND activity_date = ?""",
                    (business_connection_id, chat_id, today),
                ).fetchall()
            }

        # День уже полностью засчитан — напоминать не о чем.
        if roles_present == {"owner", "interlocutor"}:
            continue

        owner_id = await _resolve_streak_owner_id(bot, business_connection_id)

        if owner_id is None:
            continue

        missing = []

        if "owner" not in roles_present:
            missing.append("вы ещё не написали")

        if "interlocutor" not in roles_present:
            missing.append("собеседник ещё не написал")

        partner_name = await get_streak_partner_name(
            business_connection_id,
            chat_id,
            owner_id,
        )

        days = get_streak_days(business_connection_id, chat_id)
        level = get_streak_level(days)

        text = (
            "⚠️ Риск потерять огонёк!\n\n"
            f"С «{partner_name}» сегодня {' и '.join(missing)}.\n"
            f"Текущий стрик: {days} {_day_word(days)}.\n"
            "Напишите хотя бы одно сообщение до конца дня, чтобы не потерять огонёк."
        )

        # Напоминание в личные сообщения владельцу.
        try:
            await _send_streak_reminder(bot, owner_id, text, level)

            logger.info(
                "STREAK reminder sent (DM) | business_connection=%s chat=%s owner=%s "
                "missing=%s level=%s",
                business_connection_id,
                chat_id,
                owner_id,
                missing,
                level,
            )
        except TelegramError:
            logger.exception(
                "Не удалось отправить напоминание об огоньке в ЛС | "
                "business_connection=%s chat=%s owner=%s",
                business_connection_id,
                chat_id,
                owner_id,
            )

        # Напоминание прямо в Business-чат, видно обеим сторонам.
        try:
            await _send_streak_reminder(
                bot,
                chat_id,
                text,
                level,
                business_connection_id=business_connection_id,
            )

            logger.info(
                "STREAK reminder sent (chat) | business_connection=%s chat=%s owner=%s "
                "missing=%s level=%s",
                business_connection_id,
                chat_id,
                owner_id,
                missing,
                level,
            )
        except TelegramError:
            logger.exception(
                "Не удалось отправить напоминание об огоньке в чат | "
                "business_connection=%s chat=%s owner=%s",
                business_connection_id,
                chat_id,
                owner_id,
            )


async def _streak_reminder_loop(app):
    """Раз в сутки, в STREAK_REMINDER_HOUR по МСК, проверяет незасчитанные дни
    у всех активных огоньков и шлёт напоминания владельцам."""
    while True:
        now = datetime.now(STREAK_TIMEZONE)
        target = now.replace(
            hour=STREAK_REMINDER_HOUR,
            minute=0,
            second=0,
            microsecond=0,
        )

        if now >= target:
            target += timedelta(days=1)

        await asyncio.sleep(max(1.0, (target - now).total_seconds()))

        try:
            await _check_and_send_streak_reminders(app.bot)
        except Exception:
            logger.exception("Ошибка при проверке напоминаний об огоньке")


async def cmd_time(message, arg):
    """Включает/выключает московское время в имени Business-аккаунта."""
    bc_id = get_business_id(message)
    bot = message.get_bot()

    if not bc_id:
        await reply_text(message, "❌ Не найден business_connection_id.")
        return

    value = (arg or "").strip().lower()
    profile = time_profiles.get(bc_id)

    if value in {"off", "выкл", "выключить", "stop", "стоп", "-"}:
        disable = True
    elif value:
        await reply_text(
            message,
            "Использование:\n"
            ".time — включить/выключить время\n"
            ".time off — выключить и вернуть исходный ник",
        )
        return
    else:
        disable = bool(profile and profile.get("enabled"))

    if disable:
        if not profile:
            await reply_text(message, "🕐 Режим времени не включён.")
            return

        try:
            await bot.set_business_account_name(
                business_connection_id=bc_id,
                first_name=(profile.get("first_name") or "Пользователь")[:64],
                last_name=(profile.get("last_name") or "")[:64],
            )
            time_profiles.pop(bc_id, None)
            await reply_text(message, "🕐 Время в нике выключено. Исходный ник восстановлен.")
        except TelegramError as exc:
            logger.exception("TIME disable error | business_connection=%s", bc_id)
            await reply_text(message, f"❌ Не удалось восстановить ник:\n{html.escape(str(exc))}", parse_mode="HTML")
        return

    if profile and profile.get("enabled"):
        await reply_text(message, "🕐 Время уже включено в нике.")
        return

    try:
        connection = await bot.get_business_connection(bc_id)
        if not connection or not connection.user:
            raise RuntimeError("Telegram не вернул данные владельца Business-аккаунта.")

        require_business_right(connection, "can_edit_name")

        owner = connection.user
        original_first = owner.first_name or "Пользователь"
        original_last = owner.last_name or ""

        time_profiles[bc_id] = {
            "first_name": original_first,
            "last_name": original_last,
            "enabled": True,
            "started_at": time.time(),
        }

        await _update_time_profile(bot, bc_id)

        await reply_text(
            message,
            "🕐 Время в нике включено.",
        )

        logger.info(
            "TIME enabled | business_connection=%s original_name=%r %r",
            bc_id,
            original_first,
            original_last,
        )

    except TelegramError as exc:
        time_profiles.pop(bc_id, None)
        logger.exception("TIME enable Telegram error | business_connection=%s", bc_id)
        await reply_text(message, format_command_error(".time", exc), parse_mode="HTML")
    except Exception as exc:
        time_profiles.pop(bc_id, None)
        logger.exception("TIME enable error | business_connection=%s", bc_id)
        await reply_text(message, format_command_error(".time", exc), parse_mode="HTML")


# ============================================================
# SPECTATE
# ============================================================

from PIL import ImageDraw, ImageFilter, ImageFont

# Наблюдения хранятся в БД на Volume и восстанавливаются после перезапуска.
spectate_tasks = {}   # (bc_id, target_id) -> asyncio.Task
spectate_meta = {}    # (bc_id, target_id) -> {"owner_id", "snapshot", "started_at", "last_check"}

try:
    SPECTATE_INTERVAL = max(60, int(os.getenv("SPECTATE_INTERVAL_SECONDS", "86400")))
except ValueError:
    SPECTATE_INTERVAL = 86400


def _spectate_interval_text():
    s = SPECTATE_INTERVAL
    if s % 86400 == 0:
        d = s // 86400
        return "раз в сутки" if d == 1 else f"раз в {d} дн."
    if s % 3600 == 0:
        return f"раз в {s // 3600} ч."
    return f"раз в {max(1, s // 60)} мин."


# ---------- хранилище ----------

def _spectate_db_purge():
    """Наблюдения не сохраняются между запусками: чистим остатки старых версий."""
    try:
        with sqlite3.connect(STREAK_DB) as conn:
            conn.execute("DROP TABLE IF EXISTS spectate_watches")
    except Exception:
        logger.exception("SPECTATE: не удалось очистить старые наблюдения")


def _spectate_db_init():
    with sqlite3.connect(STREAK_DB) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS spectate_watches (
                business_connection_id TEXT NOT NULL,
                owner_id INTEGER NOT NULL,
                target_id INTEGER NOT NULL,
                snapshot TEXT NOT NULL,
                started_at REAL NOT NULL,
                last_check REAL NOT NULL,
                PRIMARY KEY (business_connection_id, target_id)
            )
        """)
        conn.commit()


def _spectate_db_save(bc_id, owner_id, target_id, snapshot, started_at, last_check):
    return  # не сохраняем в БД
    try:
        with sqlite3.connect(STREAK_DB) as conn:
            conn.execute(
                """
                INSERT INTO spectate_watches
                    (business_connection_id, owner_id, target_id, snapshot, started_at, last_check)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(business_connection_id, target_id) DO UPDATE SET
                    owner_id = excluded.owner_id,
                    snapshot = excluded.snapshot,
                    started_at = excluded.started_at,
                    last_check = excluded.last_check
                """,
                (
                    str(bc_id), int(owner_id), int(target_id),
                    json.dumps(snapshot, ensure_ascii=False),
                    float(started_at), float(last_check),
                ),
            )
            conn.commit()
    except Exception:
        logger.exception("SPECTATE: не удалось сохранить наблюдение в БД")


def _spectate_db_delete(bc_id, target_id):
    return  # не сохраняем в БД
    try:
        with sqlite3.connect(STREAK_DB) as conn:
            conn.execute(
                "DELETE FROM spectate_watches WHERE business_connection_id = ? AND target_id = ?",
                (str(bc_id), int(target_id)),
            )
            conn.commit()
    except Exception:
        logger.exception("SPECTATE: не удалось удалить наблюдение из БД")


def _spectate_db_load():
    with sqlite3.connect(STREAK_DB) as conn:
        return conn.execute(
            "SELECT business_connection_id, owner_id, target_id, snapshot, started_at, last_check "
            "FROM spectate_watches"
        ).fetchall()


# ---------- снимок профиля ----------

async def _get_profile_snapshot(bot, user_id):
    """Имя, username, bio, дата рождения, эмодзи-статус и id текущей аватарки."""
    chat = await bot.get_chat(user_id)

    photos = await bot.get_user_profile_photos(user_id=user_id, limit=1)
    photo_unique_id = None
    if photos and photos.photos and photos.photos[0]:
        photo = photos.photos[0][-1]
        photo_unique_id = getattr(photo, "file_unique_id", None) or getattr(photo, "file_id", None)

    birth_text = ""
    birthdate = getattr(chat, "birthdate", None)
    if birthdate:
        try:
            birth_text = f"{int(birthdate.day):02d}.{int(birthdate.month):02d}"
            if getattr(birthdate, "year", None):
                birth_text += f".{int(birthdate.year)}"
        except Exception:
            birth_text = ""

    return {
        "first_name": getattr(chat, "first_name", None) or "",
        "last_name": getattr(chat, "last_name", None) or "",
        "username": getattr(chat, "username", None) or "",
        "bio": getattr(chat, "bio", None) or "",
        "photo_unique_id": photo_unique_id,
        "birthdate": birth_text,
        "emoji_status": str(getattr(chat, "emoji_status_custom_emoji_id", None) or ""),
        "premium": False,
    }


def _spectate_name(snapshot):
    name = " ".join(
        p for p in (snapshot.get("first_name"), snapshot.get("last_name")) if p
    ).strip()
    return name or "Без имени"


def _spectate_diff(old, new):
    """Список строк (HTML) с тем, что изменилось между двумя снимками."""
    changes = []

    def short(value, limit=160):
        value = value or ""
        return value if len(value) <= limit else value[:limit].rstrip() + "…"

    if (old.get("first_name"), old.get("last_name")) != (new.get("first_name"), new.get("last_name")):
        changes.append(
            f"👤 <b>Имя:</b> {html.escape(_spectate_name(old))} → {html.escape(_spectate_name(new))}"
        )

    if (old.get("username") or "") != (new.get("username") or ""):
        o = f"@{old['username']}" if old.get("username") else "отсутствует"
        n = f"@{new['username']}" if new.get("username") else "отсутствует"
        changes.append(f"🔗 <b>Username:</b> {html.escape(o)} → {html.escape(n)}")

    if (old.get("bio") or "") != (new.get("bio") or ""):
        o = short(old.get("bio")) or "отсутствует"
        n = short(new.get("bio")) or "отсутствует"
        changes.append(f"📝 <b>Описание:</b> {html.escape(o)} → {html.escape(n)}")

    if old.get("photo_unique_id") != new.get("photo_unique_id"):
        if old.get("photo_unique_id") and new.get("photo_unique_id"):
            text = "аватарка изменена"
        elif new.get("photo_unique_id"):
            text = "аватарка добавлена"
        else:
            text = "аватарка удалена (или скрыта настройками приватности)"
        changes.append(f"🖼 <b>Аватар:</b> {text}")

    if (old.get("birthdate") or "") != (new.get("birthdate") or ""):
        o = old.get("birthdate") or "не указана"
        n = new.get("birthdate") or "не указана"
        changes.append(f"🎂 <b>Дата рождения:</b> {html.escape(o)} → {html.escape(n)}")

    if (old.get("emoji_status") or "") != (new.get("emoji_status") or ""):
        if not old.get("emoji_status"):
            text = "установлен"
        elif not new.get("emoji_status"):
            text = "убран"
        else:
            text = "изменён"
        changes.append(f"✨ <b>Эмодзи-статус:</b> {text}")

    return changes


# ---------- карточка профиля (картинка) ----------

_SPECTATE_FONT_NAMES = {
    False: ["DejaVuSans.ttf", "LiberationSans-Regular.ttf", "NotoSans-Regular.ttf",
            "arial.ttf", "Arial.ttf", "Arial Unicode.ttf"],
    True: ["DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "NotoSans-Bold.ttf",
           "arialbd.ttf", "Arial Bold.ttf", "Arial Unicode.ttf"],
}
_spectate_font_cache = {}


def _spectate_font_dirs():
    dirs = []
    env_dir = os.getenv("SPECTATE_FONT_DIR", "").strip()
    if env_dir:
        dirs.append(Path(env_dir).expanduser())
    dirs += [
        _PROJECT_DIR / "fonts",
        _PROJECT_DIR / "telegram_business_bot" / "fonts",
        _PROJECT_DIR,
        Path("/usr/share/fonts/truetype/dejavu"),
        Path("/usr/share/fonts/dejavu"),
        Path("/usr/share/fonts/TTF"),
        Path("/usr/share/fonts/truetype/liberation"),
        Path("/usr/share/fonts/truetype/noto"),
        Path("C:/Windows/Fonts"),
        Path("/Library/Fonts"),
        Path("/System/Library/Fonts/Supplemental"),
    ]
    return dirs


def _spectate_font(size, bold=False):
    key = (size, bold)
    if key in _spectate_font_cache:
        return _spectate_font_cache[key]

    font = None
    for directory in _spectate_font_dirs():
        for name in _SPECTATE_FONT_NAMES[bold]:
            path = directory / name
            if path.is_file():
                try:
                    font = ImageFont.truetype(str(path), size)
                    break
                except OSError:
                    continue
        if font:
            break

    if font is None:
        logger.warning(
            "SPECTATE: не найден шрифт с кириллицей. Положи DejaVuSans.ttf и "
            "DejaVuSans-Bold.ttf в папку fonts рядом с ботом."
        )
        try:
            font = ImageFont.load_default(size)
        except TypeError:
            font = ImageFont.load_default()

    _spectate_font_cache[key] = font
    return font


# Эмодзи и спецсимволы шрифт не нарисует — на карточке их убираем.
_CARD_UNSAFE_RE = re.compile(
    "[\U00010000-\U0010FFFF\u2190-\u2BFF\uFE00-\uFE0F\u200b-\u200f\u202a-\u202e\u2060-\u2064]"
)


def _card_text(value):
    return re.sub(r"\s+", " ", _CARD_UNSAFE_RE.sub("", value or "")).strip()


def _card_fit(draw, text, font, max_w):
    if draw.textlength(text, font=font) <= max_w:
        return text
    while text and draw.textlength(text + "…", font=font) > max_w:
        text = text[:-1]
    return text.rstrip() + "…"


def _card_wrap(draw, text, font, max_w, max_lines):
    words = text.split()
    lines, cur = [], ""
    for word in words:
        trial = (cur + " " + word).strip()
        if draw.textlength(trial, font=font) <= max_w:
            cur = trial
            continue
        if cur:
            lines.append(cur)
        cur = word
        while len(cur) > 1 and draw.textlength(cur, font=font) > max_w:
            k = len(cur)
            while k > 1 and draw.textlength(cur[:k], font=font) > max_w:
                k -= 1
            lines.append(cur[:k])
            cur = cur[k:]
        if len(lines) >= max_lines:
            break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    lines = lines[:max_lines]
    if lines and " ".join(lines) != " ".join(words):
        last = lines[-1]
        while last and draw.textlength(last + "…", font=font) > max_w:
            last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    return lines


def _spectate_avatar_tile(avatar_bytes, size, initial):
    """Круглый аватар с красным кольцом (с суперсэмплингом для гладких краёв)."""
    resample = getattr(Image, "Resampling", Image).LANCZOS
    ss, pad = 4, 10
    total = size + pad * 2

    big = Image.new("RGBA", (total * ss, total * ss), (0, 0, 0, 0))
    ImageDraw.Draw(big).ellipse(
        (0, 0, total * ss - 1, total * ss - 1), outline=(200, 30, 45, 255), width=6 * ss
    )

    photo = None
    if avatar_bytes:
        try:
            im = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
            w, h = im.size
            s = min(w, h)
            left, top = (w - s) // 2, (h - s) // 2
            photo = im.crop((left, top, left + s, top + s)).resize((size * ss, size * ss), resample)
        except Exception:
            photo = None

    if photo is None:
        photo = Image.new("RGB", (size * ss, size * ss), (34, 34, 44))
        pd = ImageDraw.Draw(photo)
        font = _spectate_font(size * ss // 2, True)
        box = pd.textbbox((0, 0), initial, font=font)
        pd.text(
            ((size * ss - (box[2] - box[0])) // 2 - box[0],
             (size * ss - (box[3] - box[1])) // 2 - box[1]),
            initial, font=font, fill=(210, 70, 85),
        )

    mask = Image.new("L", (size * ss, size * ss), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * ss - 1, size * ss - 1), fill=255)
    big.paste(photo, (pad * ss, pad * ss), mask)
    return big.resize((total, total), resample)


def _render_spectate_card(snapshot, user_id, avatar_bytes, started_at, changed=False):
    """Рисует карточку профиля и возвращает JPEG-байты."""
    W = 1000
    BG, RED, RED_SOFT = (10, 10, 14), (200, 30, 45), (225, 75, 90)
    WHITE, GRAY, LINE = (240, 240, 245), (140, 140, 155), (58, 58, 72)

    # Сначала считаем строки данных, чтобы подогнать высоту карточки.
    tx = 340
    label_font, value_font = _spectate_font(20), _spectate_font(25)
    label_x, value_x = tx, tx + 190
    value_w = W - 56 - value_x
    scratch = ImageDraw.Draw(Image.new("RGB", (1, 1)))

    est = _interpolate_registration_month(user_id)
    reg = f"≈ {int(est // 12)} г." if est is not None else "неизвестно"
    bio = _card_text(snapshot.get("bio"))
    has_photo = bool(snapshot.get("photo_unique_id"))

    rows = [("ID", str(user_id), RED_SOFT, True)]
    rows.append(("Описание", bio or "отсутствует", WHITE if bio else GRAY, False))
    rows.append(("Premium", "да" if snapshot.get("premium") else "нет", WHITE, False))
    rows.append((
        "Аватарка", "установлена" if has_photo else "нет или скрыта",
        WHITE if has_photo else GRAY, False,
    ))
    if snapshot.get("birthdate"):
        rows.append(("Дата рождения", snapshot["birthdate"], WHITE, False))
    rows.append(("Регистрация", reg, WHITE, False))

    layout, y = [], 262
    for label, value, color, bold in rows:
        if label == "Описание":
            lines = _card_wrap(scratch, value, value_font, value_w, 2) or [value]
            step = 30 * len(lines) + 12
        else:
            lines = [_card_fit(scratch, value, _spectate_font(25, bold), value_w)]
            step = 42
        layout.append((label, lines, color, bold, y))
        y += step
    H = max(560, y + 110)

    base = Image.new("RGBA", (W, H), BG + (255,))
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((540, -240, 1160, 320), fill=(190, 20, 40, 125))
    gd.ellipse((-280, 330, 280, 800), fill=(120, 10, 25, 95))
    base = Image.alpha_composite(base, glow.filter(ImageFilter.GaussianBlur(90)))

    panel = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(panel).rounded_rectangle(
        (24, 24, W - 24, H - 24), radius=28, fill=(16, 16, 22, 218),
        outline=(150, 25, 40, 255), width=2,
    )
    base = Image.alpha_composite(base, panel)
    d = ImageDraw.Draw(base)

    # Шапка: глаз + SPECTATE
    d.ellipse((58, 52, 104, 76), outline=RED_SOFT, width=3)
    d.ellipse((73, 56, 89, 72), fill=RED_SOFT)
    x = 118
    for ch in "SPECTATE":
        d.text((x, 50), ch, font=_spectate_font(26, True), fill=WHITE)
        x += d.textlength(ch, font=_spectate_font(26, True)) + 4

    # Статус справа
    status = "ИЗМЕНЕНИЯ В ПРОФИЛЕ" if changed else "НАБЛЮДЕНИЕ АКТИВНО"
    pill_font = _spectate_font(18, True)
    tw = d.textlength(status, font=pill_font)
    px1, py1 = W - 56, 48
    px0 = px1 - tw - 52
    d.rounded_rectangle(
        (px0, py1, px1, py1 + 38), radius=19,
        fill=(95, 15, 28) if changed else (18, 40, 26),
        outline=RED if changed else (60, 160, 90), width=2,
    )
    d.ellipse((px0 + 16, py1 + 13, px0 + 28, py1 + 25), fill=RED_SOFT if changed else (80, 200, 110))
    d.text((px0 + 38, py1 + 9), status, font=pill_font, fill=WHITE)

    d.line((56, 112, W - 56, 112), fill=LINE, width=2)

    # Аватар
    name = _card_text(_spectate_name(snapshot)) or "Без имени"
    initial = next((c.upper() for c in name if c.isalnum()), "?")
    tile = _spectate_avatar_tile(avatar_bytes, 230, initial)
    base.alpha_composite(tile, (52, 150))
    d = ImageDraw.Draw(base)

    # Имя и username
    max_w = W - 56 - tx
    d.text((tx, 140), _card_fit(d, name, _spectate_font(44, True), max_w),
           font=_spectate_font(44, True), fill=WHITE)
    username = snapshot.get("username")
    if username:
        d.text((tx, 200), _card_fit(d, "@" + username, _spectate_font(28), max_w),
               font=_spectate_font(28), fill=RED_SOFT)
    else:
        d.text((tx, 200), "username не указан", font=_spectate_font(28), fill=GRAY)

    # Строки данных
    for label, lines, color, bold, row_y in layout:
        d.text((label_x, row_y + 3), label, font=label_font, fill=GRAY)
        for i, line in enumerate(lines):
            d.text((value_x, row_y + i * 30), line, font=_spectate_font(25, bold), fill=color)

    # Подвал
    d.line((56, H - 78, W - 56, H - 78), fill=LINE, width=2)
    since = datetime.fromtimestamp(started_at, AI_USAGE_TIMEZONE).strftime("%d.%m.%Y")
    d.text(
        (56, H - 64),
        f"Наблюдение с {since}  ·  проверка {_spectate_interval_text()}",
        font=_spectate_font(20), fill=GRAY,
    )

    out = io.BytesIO()
    base.convert("RGB").save(out, format="JPEG", quality=93, optimize=True)
    return out.getvalue()


async def _spectate_build_card(bot, snapshot, target_id, started_at, changed=False):
    """Карточка профиля; при любой ошибке возвращает None (уйдёт обычный текст)."""
    avatar = None
    if snapshot.get("photo_unique_id"):
        try:
            avatar = await _download_profile_photo(bot, target_id)
        except Exception:
            logger.warning("SPECTATE: не удалось скачать аватар %s", target_id, exc_info=True)
    try:
        return await asyncio.to_thread(
            _render_spectate_card, snapshot, target_id, avatar, started_at, changed
        )
    except Exception:
        logger.exception("SPECTATE: не удалось нарисовать карточку")
        return None


# ============================================================
# HELP CARD (карточка профиля для .help)
# ============================================================

def _help_premium_info(user_id):
    """(активен ли Premium бота, подпись о сроке)."""
    uid = int(user_id)
    if uid == OWNER_ID:
        return True, "без ограничения срока"
    if uid in TEMP_PREMIUM_USERS:
        return True, "до перезапуска бота"
    try:
        with RUNTIME_DB as conn:
            row = conn.execute(
                "SELECT expires_at FROM ai_subscriptions WHERE user_id = ?", (uid,)
            ).fetchone()
    except Exception:
        row = None
    if row and float(row[0]) > time.time():
        until = datetime.fromtimestamp(float(row[0]), AI_USAGE_TIMEZONE)
        return True, "до " + until.strftime("%d.%m.%Y")
    return False, "подписка не оформлена"


def _card_gradient(size, c1, c2, vertical=False):
    """Диагональный (или вертикальный) градиент c1 → c2."""
    w, h = size
    grad = Image.linear_gradient("L")  # 256x256, чёрный сверху → белый снизу
    if not vertical:
        grad = grad.rotate(45, resample=Image.BICUBIC, expand=False)
    grad = grad.resize((w, h))
    return Image.composite(
        Image.new("RGB", (w, h), c2), Image.new("RGB", (w, h), c1), grad
    )


def _card_star(draw, cx, cy, r, fill):
    pts = []
    for i in range(10):
        ang = -math.pi / 2 + i * math.pi / 5
        rad = r if i % 2 == 0 else r * 0.46
        pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
    draw.polygon(pts, fill=fill)


def _help_avatar_tile(avatar_bytes, size, initial):
    """Круглый аватар с градиентным кольцом и мягким свечением."""
    resample = getattr(Image, "Resampling", Image).LANCZOS
    ss, ring, gap = 4, 9, 7
    total = size + (ring + gap) * 2

    # Кольцо-градиент
    big_total = total * ss
    ring_mask = Image.new("L", (big_total, big_total), 0)
    rd = ImageDraw.Draw(ring_mask)
    rd.ellipse((0, 0, big_total - 1, big_total - 1), fill=255)
    inner = ring * ss
    rd.ellipse((inner, inner, big_total - 1 - inner, big_total - 1 - inner), fill=0)
    grad = _card_gradient((big_total, big_total), (235, 45, 70), (255, 150, 60)).convert("RGBA")
    out = Image.new("RGBA", (big_total, big_total), (0, 0, 0, 0))
    out.paste(grad, (0, 0), ring_mask)

    # Фото / заглушка
    photo = None
    if avatar_bytes:
        try:
            im = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
            w, h = im.size
            s = min(w, h)
            left, top = (w - s) // 2, (h - s) // 2
            photo = im.crop((left, top, left + s, top + s)).resize((size * ss, size * ss), resample)
        except Exception:
            photo = None
    if photo is None:
        photo = _card_gradient((size * ss, size * ss), (52, 20, 32), (24, 24, 40))
        pd = ImageDraw.Draw(photo)
        font = _spectate_font(size * ss // 2, True)
        box = pd.textbbox((0, 0), initial, font=font)
        pd.text(
            ((size * ss - (box[2] - box[0])) // 2 - box[0],
             (size * ss - (box[3] - box[1])) // 2 - box[1]),
            initial, font=font, fill=(240, 120, 130),
        )

    mask = Image.new("L", (size * ss, size * ss), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * ss - 1, size * ss - 1), fill=255)
    off = (ring + gap) * ss
    out.paste(photo, (off, off), mask)
    return out.resize((total, total), resample)


def _card_chip(base, xy, text, font, fg, bg, outline, dot=None, pad=18):
    """Скруглённая «таблетка»; возвращает правый край."""
    d = ImageDraw.Draw(base)
    x, y = xy
    tw = d.textlength(text, font=font)
    dot_w = 22 if dot else 0
    w = int(tw + pad * 2 + dot_w)
    h = 40
    d.rounded_rectangle((x, y, x + w, y + h), radius=h // 2, fill=bg, outline=outline, width=2)
    if dot:
        d.ellipse((x + pad, y + 14, x + pad + 12, y + 26), fill=dot)
    d.text((x + pad + dot_w, y + 8), text, font=font, fill=fg)
    return x + w


def _render_help_card(name, username, user_id, avatar_bytes, tg_premium, bot_premium,
                      premium_note, badge):
    """Рисует карточку для .help и возвращает JPEG-байты."""
    W = 1000
    BG = (9, 9, 14)
    RED, RED_SOFT = (205, 35, 55), (235, 85, 100)
    WHITE, GRAY, LINE = (244, 244, 249), (140, 142, 158), (52, 52, 68)
    GOLD, GOLD_SOFT = (255, 197, 70), (255, 224, 140)
    GREEN = (84, 205, 120)

    name = _card_text(name) or "Без имени"
    initial = next((c.upper() for c in name if c.isalnum()), "?")
    badge = _card_text(badge) if badge else ""

    scratch = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    tx = 392
    right_w = W - 56 - tx

    # Высота: аватар заканчивается около y=432; ниже — примечание (если есть)
    note_lines = []
    note_font = _spectate_font(26)
    if badge:
        note_lines = _card_wrap(scratch, badge, note_font, W - 56 * 2 - 70, 3)
    content_bottom = 484
    note_h = (74 + len(note_lines) * 36) if note_lines else 0
    if note_lines:
        content_bottom += note_h + 4
    H = content_bottom + 84

    # Фон: градиент + свечение + точечная сетка
    base = _card_gradient((W, H), (9, 9, 14), (22, 10, 18), vertical=True).convert("RGBA")
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((560, -260, 1180, 300), fill=(200, 25, 50, 130))
    gd.ellipse((-300, 300, 300, 820), fill=(130, 12, 28, 100))
    gd.ellipse((90, 120, 340, 380), fill=(220, 50, 60, 70))  # свет за аватаром
    base = Image.alpha_composite(base, glow.filter(ImageFilter.GaussianBlur(85)))

    dots = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dd = ImageDraw.Draw(dots)
    for gx in range(40, W, 34):
        for gy in range(40, H, 34):
            dd.ellipse((gx, gy, gx + 2, gy + 2), fill=(255, 255, 255, 12))
    base = Image.alpha_composite(base, dots)

    # Панель с градиентной рамкой
    frame_mask = Image.new("L", (W, H), 0)
    fm = ImageDraw.Draw(frame_mask)
    fm.rounded_rectangle((22, 22, W - 22, H - 22), radius=30, fill=255)
    fm.rounded_rectangle((25, 25, W - 25, H - 25), radius=27, fill=0)
    frame = _card_gradient((W, H), (215, 40, 60), (110, 18, 40)).convert("RGBA")
    base.paste(frame, (0, 0), frame_mask)
    panel = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(panel).rounded_rectangle(
        (25, 25, W - 25, H - 25), radius=27, fill=(14, 14, 20, 205)
    )
    base = Image.alpha_composite(base, panel)
    d = ImageDraw.Draw(base)

    # ---- Шапка ----
    d.rounded_rectangle((56, 52, 100, 96), radius=12, fill=RED)
    d.ellipse((69, 65, 87, 83), fill=WHITE)
    d.text((112, 50), "КОМАНДЫ БОТА", font=_spectate_font(26, True), fill=WHITE)
    d.text((112, 82), "профиль и меню", font=_spectate_font(17), fill=GRAY)

    pill_font = _spectate_font(18, True)
    status = "PREMIUM АКТИВЕН" if bot_premium else "БЕЗ PREMIUM"
    tw = d.textlength(status, font=pill_font)
    px1, py0 = W - 56, 54
    px0 = px1 - tw - 70
    if bot_premium:
        d.rounded_rectangle((px0, py0, px1, py0 + 42), radius=21,
                            fill=(58, 42, 10), outline=GOLD, width=2)
        _card_star(d, px0 + 28, py0 + 21, 11, GOLD)
        d.text((px0 + 48, py0 + 10), status, font=pill_font, fill=GOLD_SOFT)
    else:
        d.rounded_rectangle((px0, py0, px1, py0 + 42), radius=21,
                            fill=(26, 26, 34), outline=LINE, width=2)
        d.ellipse((px0 + 20, py0 + 15, px0 + 32, py0 + 27), fill=GRAY)
        d.text((px0 + 48, py0 + 10), status, font=pill_font, fill=GRAY)

    d.line((56, 124, W - 56, 124), fill=LINE, width=2)

    # ---- Аватар ----
    tile = _help_avatar_tile(avatar_bytes, 236, initial)
    base.alpha_composite(tile, (62, 160))
    d = ImageDraw.Draw(base)

    # ---- Имя / username ----
    name_size = 48
    while name_size > 32 and d.textlength(name, font=_spectate_font(name_size, True)) > right_w:
        name_size -= 2
    name_font = _spectate_font(name_size, True)
    d.text((tx, 156 + (48 - name_size) // 2), _card_fit(d, name, name_font, right_w),
           font=name_font, fill=WHITE)
    if username:
        d.text((tx, 220), _card_fit(d, "@" + username, _spectate_font(29), right_w),
               font=_spectate_font(29), fill=RED_SOFT)
    else:
        d.text((tx, 220), "username не указан", font=_spectate_font(29), fill=GRAY)

    # ---- Чипы: ID и Telegram Premium ----
    chip_font = _spectate_font(20, True)
    x_end = _card_chip(base, (tx, 276), f"ID  {user_id}", chip_font, WHITE,
                       (30, 30, 42), LINE)
    tg_text = "Telegram Premium" if tg_premium else "Без Telegram Premium"
    _card_chip(
        base, (x_end + 12, 276), tg_text, chip_font,
        (190, 215, 255) if tg_premium else GRAY,
        (22, 36, 62) if tg_premium else (24, 24, 32),
        (80, 130, 220) if tg_premium else LINE,
        dot=(110, 165, 255) if tg_premium else (90, 90, 104),
    )

    # ---- Блок Premium бота ----
    py = 334
    ph = 108
    block = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    bd = ImageDraw.Draw(block)
    if bot_premium:
        bd.rounded_rectangle((tx, py, W - 56, py + ph), radius=22,
                             fill=(48, 36, 12, 235), outline=GOLD + (255,), width=2)
    else:
        bd.rounded_rectangle((tx, py, W - 56, py + ph), radius=22,
                             fill=(24, 24, 32, 235), outline=LINE + (255,), width=2)
    base = Image.alpha_composite(base, block)
    d = ImageDraw.Draw(base)
    cx, cy = tx + 50, py + ph // 2
    if bot_premium:
        d.ellipse((cx - 30, cy - 30, cx + 30, cy + 30), fill=(92, 68, 14))
        _card_star(d, cx, cy, 20, GOLD)
    else:
        d.ellipse((cx - 30, cy - 30, cx + 30, cy + 30), fill=(38, 38, 48))
        _card_star(d, cx, cy, 20, (88, 88, 102))
    d.text((tx + 98, py + 12), "PREMIUM БОТА", font=_spectate_font(17, True),
           fill=GOLD if bot_premium else GRAY)
    d.text((tx + 98, py + 34),
           _card_fit(d, ("Активен" if bot_premium else "Не активен"),
                     _spectate_font(30, True), right_w - 120),
           font=_spectate_font(30, True), fill=WHITE if bot_premium else GRAY)
    d.text((tx + 98, py + 74),
           _card_fit(d, premium_note, _spectate_font(19), right_w - 120),
           font=_spectate_font(19), fill=GOLD_SOFT if bot_premium else GRAY)

    # ---- Примечание ----
    if note_lines:
        ny = 484
        nb = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        nd = ImageDraw.Draw(nb)
        nd.rounded_rectangle((56, ny, W - 56, ny + note_h), radius=22,
                             fill=(30, 14, 22, 235), outline=(120, 25, 45, 255), width=2)
        nd.rounded_rectangle((56, ny, 66, ny + note_h), radius=5, fill=RED + (255,))
        base = Image.alpha_composite(base, nb)
        d = ImageDraw.Draw(base)
        d.text((94, ny + 18), "ПРИМЕЧАНИЕ ОТ АДМИНИСТРАЦИИ", font=_spectate_font(17, True),
               fill=RED_SOFT)
        for i, line in enumerate(note_lines):
            d.text((94, ny + 48 + i * 36), line, font=note_font, fill=WHITE)

    # ---- Подвал ----
    d = ImageDraw.Draw(base)
    d.line((56, H - 74, W - 56, H - 74), fill=LINE, width=2)
    d.text((56, H - 58), "Выбери раздел в меню ниже", font=_spectate_font(20), fill=GRAY)
    stamp = datetime.now(AI_USAGE_TIMEZONE).strftime("%d.%m.%Y")
    d.text((W - 56 - d.textlength(stamp, font=_spectate_font(20)), H - 58), stamp,
           font=_spectate_font(20), fill=GRAY)

    out = io.BytesIO()
    base.convert("RGB").save(out, format="JPEG", quality=93, optimize=True)
    return out.getvalue()


_HELP_SECTION_CARD_CACHE = {}
_HELP_LABELS_RE = re.compile(r"^(Как вызвать|Пример|Важно|Лимит|Остальное):\s*(.*)$")


def _help_plain(fragment):
    """HTML-кусок -> обычный текст без тегов и эмодзи."""
    return _card_text(html.unescape(re.sub(r"<[^>]+>", "", fragment or "")))


def _help_parse_detail(raw):
    """HELP_DETAILS[cmd] -> (заголовок, [(тип, данные)]).

    Типы: cmd — строка с командой из <blockquote>, p — абзац текста,
    label — блок «Как вызвать / Пример / Важно …».
    """
    m = re.match(r"\s*<b>(.*?)</b>", raw, flags=re.S)
    title = _help_plain(m.group(1)) if m else ""

    items = []
    parts = re.split(r"<blockquote>(.*?)</blockquote>", raw, flags=re.S)
    for i, chunk in enumerate(parts):
        if i % 2 == 1:
            cmd = _help_plain(chunk)
            if cmd:
                items.append(("cmd", cmd))
            continue
        if i == 0:
            chunk = re.sub(r"^\s*<b>.*?</b>", "", chunk, count=1, flags=re.S)
        for para in re.split(r"\n\s*\n", chunk):
            lines = [_help_plain(ln) for ln in para.split("\n")]
            lines = [ln for ln in lines if ln]
            if not lines:
                continue
            lm = _HELP_LABELS_RE.match(lines[0])
            if lm:
                rest = ([lm.group(2)] if lm.group(2) else []) + lines[1:]
                items.append(("label", (lm.group(1).upper(), rest)))
            else:
                items.append(("p", lines))
    return title, items


def _help_card_base(W, H):
    """Фон карточки: градиент, свечение, сетка и панель с красной рамкой."""
    base = _card_gradient((W, H), (9, 9, 14), (22, 10, 18), vertical=True).convert("RGBA")
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((560, -260, 1180, 300), fill=(200, 25, 50, 130))
    gd.ellipse((-300, H - 520, 300, H + 80), fill=(130, 12, 28, 100))
    base = Image.alpha_composite(base, glow.filter(ImageFilter.GaussianBlur(85)))

    dots = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dd = ImageDraw.Draw(dots)
    for gx in range(40, W, 34):
        for gy in range(40, H, 34):
            dd.ellipse((gx, gy, gx + 2, gy + 2), fill=(255, 255, 255, 12))
    base = Image.alpha_composite(base, dots)

    frame_mask = Image.new("L", (W, H), 0)
    fm = ImageDraw.Draw(frame_mask)
    fm.rounded_rectangle((22, 22, W - 22, H - 22), radius=30, fill=255)
    fm.rounded_rectangle((25, 25, W - 25, H - 25), radius=27, fill=0)
    frame = _card_gradient((W, H), (215, 40, 60), (110, 18, 40)).convert("RGBA")
    base.paste(frame, (0, 0), frame_mask)
    panel = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(panel).rounded_rectangle(
        (25, 25, W - 25, H - 25), radius=27, fill=(14, 14, 20, 205)
    )
    return Image.alpha_composite(base, panel)


def _render_help_section_card(head_sub, pill, title, subtitle, items, footer):
    """Рисует карточку раздела/команды .help и возвращает JPEG-байты."""
    W = 1000
    LEFT, RIGHT = 56, W - 56
    CW = RIGHT - LEFT
    RED, RED_SOFT = (205, 35, 55), (235, 85, 100)
    WHITE, GRAY, LINE = (244, 244, 249), (140, 142, 158), (52, 52, 68)
    TEXT = (214, 214, 226)
    GOLD, GOLD_SOFT = (255, 197, 70), (255, 224, 140)

    layer = Image.new("RGBA", (W, 3600), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    y = 152

    # ---- Заголовок ----
    ts = 50
    while ts > 30 and d.textlength(title, font=_spectate_font(ts, True)) > CW:
        ts -= 2
    d.text((LEFT, y), _card_fit(d, title, _spectate_font(ts, True), CW),
           font=_spectate_font(ts, True), fill=WHITE)
    y += ts + 18
    if subtitle:
        sub_font = _spectate_font(24)
        for line in _card_wrap(d, subtitle, sub_font, CW, 2):
            d.text((LEFT, y), line, font=sub_font, fill=GRAY)
            y += 34
    y += 18

    # ---- Содержимое ----
    for kind, data in items:
        if kind == "cmd":
            fs = 36
            while fs > 22 and d.textlength(data, font=_spectate_font(fs, True)) > CW - 74:
                fs -= 2
            font = _spectate_font(fs, True)
            h = fs + 46
            d.rounded_rectangle((LEFT, y, RIGHT, y + h), radius=20,
                                fill=(46, 16, 28, 255), outline=(150, 30, 52, 255), width=2)
            d.rounded_rectangle((LEFT, y, LEFT + 10, y + h), radius=5, fill=RED + (255,))
            d.text((LEFT + 36, y + (h - fs) // 2 - 4),
                   _card_fit(d, data, font, CW - 74), font=font, fill=WHITE)
            y += h + 18

        elif kind == "p":
            font = _spectate_font(27)
            for ln in data:
                for line in _card_wrap(d, ln, font, CW - 8, 14):
                    d.text((LEFT + 4, y), line, font=font, fill=TEXT)
                    y += 39
            y += 16

        elif kind == "label":
            label, lines = data
            accent = GOLD if label in ("ВАЖНО", "ЛИМИТ") else RED
            accent_soft = GOLD_SOFT if accent == GOLD else RED_SOFT
            font = _spectate_font(26)
            wrapped = []
            for ln in lines:
                wrapped += _card_wrap(d, ln, font, CW - 70, 8)
            h = 20 + 26 + 12 + len(wrapped) * 37 + 16
            d.rounded_rectangle((LEFT, y, RIGHT, y + h), radius=20,
                                fill=(24, 24, 34, 255), outline=LINE + (255,), width=2)
            d.rounded_rectangle((LEFT, y, LEFT + 10, y + h), radius=5, fill=accent + (255,))
            d.text((LEFT + 36, y + 18), label, font=_spectate_font(17, True), fill=accent_soft)
            ty = y + 56
            for line in wrapped:
                d.text((LEFT + 36, ty), line, font=font, fill=WHITE)
                ty += 37
            y += h + 16

        elif kind == "row":
            cmd, desc = data
            dfont = _spectate_font(23)
            dl = _card_wrap(d, desc, dfont, CW - 70, 2) if desc else []
            h = 18 + 40 + len(dl) * 31 + 16
            d.rounded_rectangle((LEFT, y, RIGHT, y + h), radius=20,
                                fill=(24, 24, 34, 255), outline=LINE + (255,), width=2)
            d.rounded_rectangle((LEFT, y, LEFT + 10, y + h), radius=5, fill=RED + (255,))
            d.text((LEFT + 36, y + 14), cmd, font=_spectate_font(32, True), fill=WHITE)
            ty = y + 58
            for line in dl:
                d.text((LEFT + 36, ty), line, font=dfont, fill=GRAY)
                ty += 31
            y += h + 14

    H = max(y + 96, 440)
    base = _help_card_base(W, H)
    base.alpha_composite(layer.crop((0, 0, W, H)))
    d = ImageDraw.Draw(base)

    # ---- Шапка ----
    d.rounded_rectangle((56, 52, 100, 96), radius=12, fill=RED)
    d.ellipse((69, 65, 87, 83), fill=WHITE)
    d.text((112, 50), "КОМАНДЫ БОТА", font=_spectate_font(26, True), fill=WHITE)
    d.text((112, 82), head_sub, font=_spectate_font(17), fill=GRAY)

    if pill:
        pill_font = _spectate_font(18, True)
        pill = _card_fit(d, pill, pill_font, 330)
        tw = d.textlength(pill, font=pill_font)
        px1, py0 = W - 56, 54
        px0 = px1 - tw - 52
        d.rounded_rectangle((px0, py0, px1, py0 + 42), radius=21,
                            fill=(46, 16, 28), outline=RED_SOFT, width=2)
        d.ellipse((px0 + 18, py0 + 15, px0 + 30, py0 + 27), fill=RED_SOFT)
        d.text((px0 + 42, py0 + 10), pill, font=pill_font, fill=WHITE)

    d.line((56, 124, W - 56, 124), fill=LINE, width=2)

    # ---- Подвал ----
    d.line((56, H - 74, W - 56, H - 74), fill=LINE, width=2)
    d.text((56, H - 58), footer, font=_spectate_font(20), fill=GRAY)

    out = io.BytesIO()
    base.convert("RGB").save(out, format="JPEG", quality=93, optimize=True)
    return out.getvalue()


def _help_section_card_sync(kind, key):
    """kind='cat' — карточка раздела, kind='cmd' — карточка команды."""
    if kind == "cat":
        title, _cid, _emoji, cmds = HELP_CATEGORIES[key]
        rows = []
        for cmd in cmds:
            _t, parsed = _help_parse_detail(HELP_DETAILS.get(cmd, ""))
            desc = next((" ".join(data) for k, data in parsed if k == "p"), "")
            rows.append(("row", (f".{cmd}", desc)))
        return _render_help_section_card(
            "раздел команд",
            f"РАЗДЕЛ  ·  {len(cmds)} КОМАНД",
            _card_text(title) or title,
            "Выбери команду, чтобы узнать подробнее.",
            rows,
            "Выбери команду в меню ниже",
        )

    raw = HELP_DETAILS[key]
    title, items = _help_parse_detail(raw)
    cat_id = HELP_COMMAND_CATEGORY.get(key)
    cat_title = HELP_CATEGORIES[cat_id][0] if cat_id else ""
    return _render_help_section_card(
        "описание команды",
        cat_title.upper(),
        title or f".{key}",
        "",
        items,
        "Назад — кнопка под сообщением",
    )


async def _help_section_image(kind, key):
    """JPEG-карточка раздела/команды (кэшируется); при ошибке None."""
    ck = (kind, key)
    data = _HELP_SECTION_CARD_CACHE.get(ck)
    if data:
        return data
    try:
        data = await asyncio.to_thread(_help_section_card_sync, kind, key)
    except Exception:
        logger.exception("HELP: не удалось нарисовать карточку %s:%s", kind, key)
        return None
    _HELP_SECTION_CARD_CACHE[ck] = data
    return data


async def _help_edit_photo_message(bot, message, bc_id, caption, keyboard, image):
    """Меняет и картинку, и подпись; если картинки нет — только подпись."""
    if image:
        try:
            await bot.edit_message_media(
                chat_id=message.chat_id,
                message_id=message.message_id,
                media=InputMediaPhoto(media=image, caption=caption, parse_mode="HTML"),
                reply_markup=keyboard,
                business_connection_id=bc_id,
            )
            return
        except BadRequest as exc:
            if "not modified" in str(exc).lower():
                return
            logger.warning("HELP: edit_message_media не удался: %s", exc)
        except TelegramError:
            logger.warning("HELP: edit_message_media не удался", exc_info=True)

    try:
        await bot.edit_message_caption(
            chat_id=message.chat_id,
            message_id=message.message_id,
            caption=caption,
            parse_mode="HTML",
            reply_markup=keyboard,
            business_connection_id=bc_id,
        )
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            raise



async def _help_build_card(bot, user):
    """Карточка для .help; при любой ошибке возвращает None (уйдёт старый баннер)."""
    avatar = None
    try:
        avatar = await _download_profile_photo(bot, user.id)
    except Exception:
        logger.warning("HELP: не удалось скачать аватар %s", user.id, exc_info=True)

    bot_premium, premium_note = _help_premium_info(user.id)
    try:
        return await asyncio.to_thread(
            _render_help_card,
            user.full_name,
            user.username,
            user.id,
            avatar,
            bool(getattr(user, "is_premium", False)),
            bot_premium,
            premium_note,
            get_user_badge(user.id),
        )
    except Exception:
        logger.exception("HELP: не удалось нарисовать карточку")
        return None


# ---------- сообщения ----------

async def _send_spectate_message(bot, chat_id, caption, card=None):
    """Карточка с подписью; если не вышло — обычное сообщение."""
    if card:
        try:
            if len(strip_html_tags(caption)) <= 1024:
                await bot.send_photo(
                    chat_id=chat_id, photo=card, caption=caption, parse_mode="HTML"
                )
            else:
                await bot.send_photo(chat_id=chat_id, photo=card)
                await bot.send_message(chat_id=chat_id, text=caption[:4000], parse_mode="HTML")
            return
        except TelegramError:
            logger.exception("SPECTATE: не удалось отправить карточку | chat=%s", chat_id)

    try:
        await bot.send_message(chat_id=chat_id, text=caption[:4000], parse_mode="HTML")
    except BadRequest:
        await bot.send_message(chat_id=chat_id, text=strip_html_tags(caption)[:4000])


def _format_spectate_initial_data(snapshot, target_id):
    username = snapshot.get("username")
    bio = snapshot.get("bio") or ""
    lines = [
        f"👁 <b>Вы успешно поставили слежку за {html.escape(_spectate_name(snapshot))}</b>",
        "",
        f"🆔 ID: <code>{target_id}</code>",
        f"🔗 Username: {html.escape('@' + username) if username else 'отсутствует'}",
        f"📝 Описание: {html.escape(bio[:250]) if bio else 'отсутствует'}",
        f"💎 Premium: {'да' if snapshot.get('premium') else 'нет'}",
        f"🖼 Аватарка: {'есть' if snapshot.get('photo_unique_id') else 'нет или скрыта'}",
    ]
    if snapshot.get("birthdate"):
        lines.append(f"🎂 Дата рождения: {html.escape(snapshot['birthdate'])}")
    lines += [
        "",
        f"⏱ Проверка выполняется {_spectate_interval_text()}.",
        "💾 Наблюдение сохраняется и после перезапуска бота.",
    ]
    return "\n".join(lines)


def _format_spectate_notification(snapshot, target_id, changes):
    lines = [
        "👁 <b>Spectate: обнаружены изменения профиля</b>",
        "",
        f"👤 {html.escape(_spectate_name(snapshot))} · 🆔 <code>{target_id}</code>",
        "",
    ]
    lines.extend(changes)
    return "\n".join(lines)


def _format_spectate_no_changes(snapshot, target_id):
    return (
        "👁 <b>Spectate</b>\n\n"
        f"{html.escape(_spectate_name(snapshot))} · <code>{target_id}</code>: "
        "<b>ничего не изменилось</b>.\n"
        f"Проверка выполняется {_spectate_interval_text()}."
    )


# ---------- проверка и цикл ----------

async def _spectate_run_check(bot, key, report_no_changes=True):
    """Сравнивает профиль с сохранённым снимком, шлёт отчёт владельцу. True — были изменения."""
    meta = spectate_meta.get(key)
    if not meta:
        return False
    bc_id, target_id = key
    previous = meta["snapshot"]
    owner_id = meta["owner_id"]

    current = await _get_profile_snapshot(bot, target_id)
    current["premium"] = previous.get("premium", False)
    changes = _spectate_diff(previous, current)

    if changes:
        card = await _spectate_build_card(bot, current, target_id, meta["started_at"], True)
        await _send_spectate_message(
            bot, owner_id, _format_spectate_notification(current, target_id, changes), card
        )
    elif report_no_changes:
        await _send_spectate_message(
            bot, owner_id, _format_spectate_no_changes(current, target_id)
        )

    meta["snapshot"] = current
    meta["last_check"] = time.time()
    _spectate_db_save(bc_id, owner_id, target_id, current, meta["started_at"], meta["last_check"])
    return bool(changes)


async def _spectate_loop(bot, key, first_delay=None):
    delay = SPECTATE_INTERVAL if first_delay is None else max(5, first_delay)
    bc_id, target_id = key

    try:
        while spectate_tasks.get(key) is asyncio.current_task():
            await asyncio.sleep(delay)
            delay = SPECTATE_INTERVAL

            if spectate_tasks.get(key) is not asyncio.current_task():
                break

            try:
                await _spectate_run_check(bot, key)
            except TelegramError:
                logger.exception(
                    "SPECTATE Telegram API error | business_connection=%s target=%s",
                    bc_id, target_id,
                )
            except Exception:
                logger.exception(
                    "SPECTATE check error | business_connection=%s target=%s",
                    bc_id, target_id,
                )
    except asyncio.CancelledError:
        raise
    finally:
        if spectate_tasks.get(key) is asyncio.current_task():
            spectate_tasks.pop(key, None)


def _spectate_start_task(bot, key, owner_id, snapshot, started_at, last_check, first_delay=None):
    spectate_meta[key] = {
        "owner_id": owner_id,
        "snapshot": snapshot,
        "started_at": started_at,
        "last_check": last_check,
    }
    spectate_tasks[key] = asyncio.create_task(_spectate_loop(bot, key, first_delay))


async def _spectate_restore(bot):
    """После перезапуска поднимает все сохранённые наблюдения."""
    try:
        rows = _spectate_db_load()
    except Exception:
        logger.exception("SPECTATE: не удалось загрузить наблюдения из БД")
        return

    now = time.time()
    restored = 0
    for bc_id, owner_id, target_id, snapshot_json, started_at, last_check in rows:
        key = (bc_id, int(target_id))
        if key in spectate_tasks:
            continue
        try:
            snapshot = json.loads(snapshot_json)
        except Exception:
            continue
        delay = max(5, last_check + SPECTATE_INTERVAL - now)
        _spectate_start_task(
            bot, key, int(owner_id), snapshot, started_at, last_check, first_delay=delay
        )
        restored += 1
    if restored:
        logger.info("SPECTATE: восстановлено наблюдений: %s", restored)


# ---------- команда ----------

async def cmd_spectate(message, arg=""):
    """
    .spectate            (ответом на сообщение) — поставить слежку, прислать карточку профиля
    .spectate check      — проверить сейчас (или разовая карточка, если слежки нет)
    .spectate list       — список наблюдений
    .spectate off        — снять слежку (ответом на сообщение или .spectate off <id>)
    Все ответы приходят владельцу в личные сообщения, а не в чат с собеседником.
    """
    arg = (arg or "").strip()
    parts = arg.split()
    sub = parts[0].lower() if parts else ""
    reply = getattr(message, "reply_to_message", None)
    target = getattr(reply, "from_user", None) if reply else None
    bc_id = get_business_id(message)
    bot = message.get_bot()

    if not bc_id:
        await reply_text(message, "❌ Не найден business_connection_id.")
        return

    owner_id = business_owner_ids.get(bc_id)
    if owner_id is None:
        try:
            connection = await bot.get_business_connection(bc_id)
            owner_id = connection.user.id if connection and connection.user else None
            if owner_id is not None:
                business_owner_ids[bc_id] = owner_id
        except TelegramError:
            logger.exception("Не удалось получить владельца Business-аккаунта для SPECTATE")

    if owner_id is None:
        await reply_text(message, "❌ Не удалось определить владельца Business-аккаунта.")
        return

    async def say(text, card=None):
        try:
            await _send_spectate_message(bot, owner_id, text, card)
        except TelegramError:
            logger.exception("SPECTATE: не удалось написать владельцу в лс")
            await reply_text(message, text, parse_mode="HTML")

    # --- list ---
    if sub in ("list", "список"):
        items = [(k, m) for k, m in spectate_meta.items() if k[0] == bc_id]
        if not items:
            await say("👁 Активных наблюдений нет.")
            return
        lines = ["👁 <b>Активные наблюдения</b>", ""]
        for (_, tid), meta in items:
            snap = meta["snapshot"]
            uname = f" (@{snap['username']})" if snap.get("username") else ""
            since = datetime.fromtimestamp(meta["started_at"], AI_USAGE_TIMEZONE).strftime("%d.%m.%Y")
            lines.append(
                f"• {html.escape(_spectate_name(snap))}{html.escape(uname)} — "
                f"<code>{tid}</code> · с {since}"
            )
        await say("\n".join(lines))
        return

    # --- цель: reply или id из аргумента ---
    target_id = target.id if target else None
    if target_id is None and len(parts) > 1 and parts[1].lstrip("-").isdigit():
        target_id = int(parts[1])

    # --- off ---
    if sub in ("off", "stop", "выкл", "стоп"):
        if target_id is None:
            await say("👁 Ответь на сообщение пользователя или напиши <code>.spectate off ID</code>.")
            return
        key = (bc_id, target_id)
        task = spectate_tasks.pop(key, None)
        meta = spectate_meta.pop(key, None)
        if task:
            task.cancel()
        _spectate_db_delete(bc_id, target_id)
        if task or meta:
            name = _spectate_name(meta["snapshot"]) if meta else str(target_id)
            await say(f"👁 Слежка за <b>{html.escape(name)}</b> (<code>{target_id}</code>) снята.")
        else:
            await say("👁 За этим пользователем наблюдение не велось.")
        return

    # --- check ---
    if sub in ("check", "now", "проверить", "card", "карточка"):
        if target_id is None:
            await say("👁 Ответь на сообщение пользователя, чтобы проверить профиль.")
            return
        key = (bc_id, target_id)
        try:
            if key in spectate_meta:
                changed = await _spectate_run_check(bot, key, report_no_changes=False)
                if not changed:
                    meta = spectate_meta[key]
                    card = await _spectate_build_card(
                        bot, meta["snapshot"], target_id, meta["started_at"], False
                    )
                    await say(
                        "👁 <b>Проверка выполнена: изменений нет.</b>\n"
                        f"🆔 <code>{target_id}</code>",
                        card,
                    )
            else:
                snapshot = await _get_profile_snapshot(bot, target_id)
                if target:
                    snapshot["premium"] = bool(getattr(target, "is_premium", False))
                now = time.time()
                card = await _spectate_build_card(bot, snapshot, target_id, now, False)
                await say(
                    f"🪪 <b>Карточка профиля: {html.escape(_spectate_name(snapshot))}</b>\n"
                    f"🆔 <code>{target_id}</code>\n\n"
                    "Слежка не ставилась. Чтобы начать наблюдение, ответь командой "
                    "<code>.spectate</code>.",
                    card,
                )
        except Exception as exc:
            logger.exception("SPECTATE check failed target=%s", target_id)
            await say(format_command_error(".spectate check", exc))
        return

    # --- старт слежки ---
    if not target:
        await say(
            "👁 <b>Использование</b>\n\n"
            "Ответь командой <code>.spectate</code> на сообщение пользователя.\n"
            "Ещё: <code>.spectate check</code> · <code>.spectate list</code> · "
            "<code>.spectate off</code>"
        )
        return

    if target.id == owner_id:
        await say("👁 За собой следить незачем.")
        return

    key = (bc_id, target.id)
    current_task = spectate_tasks.get(key)
    if current_task and not current_task.done():
        await say(
            "👁 За этим пользователем уже ведётся наблюдение.\n"
            "Снять: <code>.spectate off</code>, проверить сейчас: <code>.spectate check</code>."
        )
        return

    try:
        snapshot = await _get_profile_snapshot(bot, target.id)
    except Exception as exc:
        logger.exception("Не удалось получить профиль SPECTATE target=%s", target.id)
        await say(format_command_error(".spectate", exc))
        return

    snapshot["premium"] = bool(getattr(target, "is_premium", False))
    now = time.time()

    _spectate_start_task(bot, key, owner_id, snapshot, now, now)
    _spectate_db_save(bc_id, owner_id, target.id, snapshot, now, now)

    card = await _spectate_build_card(bot, snapshot, target.id, now, False)
    await say(_format_spectate_initial_data(snapshot, target.id), card)

    logger.info(
        "SPECTATE enabled | business_connection=%s owner=%s target=%s",
        bc_id, owner_id, target.id,
    )


# ============================================================
# CLONE / UNCLONE
# ============================================================

async def _download_profile_photo(
    bot,
    user_id,
):
    """Скачать аватар пользователя и привести его к обычному JPEG."""
    photos = await bot.get_user_profile_photos(
        user_id=user_id,
        limit=1,
    )

    if (
        not photos
        or not photos.photos
        or not photos.photos[0]
    ):
        return None

    photo = photos.photos[0][-1]

    tg_file = await bot.get_file(
        photo.file_id
    )

    raw = bytes(
        await tg_file.download_as_bytearray()
    )

    try:
        source = io.BytesIO(raw)
        image = Image.open(source)

        if image.mode not in (
            "RGB",
            "L",
        ):
            background = Image.new(
                "RGB",
                image.size,
                "white",
            )

            if "A" in image.getbands():
                background.paste(
                    image,
                    mask=image.getchannel("A"),
                )

                image = background

            else:
                image = image.convert(
                    "RGB"
                )

        else:
            image = image.convert(
                "RGB"
            )

        output = io.BytesIO()
        output.name = "profile.jpg"

        image.save(
            output,
            format="JPEG",
            quality=95,
            optimize=True,
        )

        return output.getvalue()

    except Exception:
        logger.exception(
            "Не удалось перекодировать аватар user_id=%s",
            user_id,
        )

        return raw


async def _set_business_photo(
    bot,
    bc_id,
    photo_bytes,
):
    """Установить именно основную аватарку Business-аккаунта."""
    if not photo_bytes:
        return await bot.remove_business_account_profile_photo(
            business_connection_id=bc_id,
        )

    return await bot.set_business_account_profile_photo(
        business_connection_id=bc_id,
        photo=InputProfilePhotoStatic(
            photo=photo_bytes
        ),
    )


async def cmd_clone(message):
    """Клонировать имя и основную аватарку пользователя в Business-аккаунт."""
    reply = getattr(
        message,
        "reply_to_message",
        None,
    )

    if (
        not reply
        or not getattr(
            reply,
            "from_user",
            None,
        )
    ):
        await reply_text(
            message,
            "👤 Использование:\n"
            "ответь командой .clone на сообщение пользователя.",
        )
        return

    bc_id = get_business_id(message)
    bot = message.get_bot()
    target = reply.from_user

    if not bc_id:
        await reply_text(
            message,
            "❌ Не найден business_connection_id.",
        )
        return

    if bc_id in clone_profiles:
        await reply_text(
            message,
            "⚠️ Профиль уже клонирован. Сначала используй .unclone.",
        )
        return

    try:
        connection = await bot.get_business_connection(
            bc_id
        )

        if (
            not connection
            or not connection.user
        ):
            raise RuntimeError(
                "Telegram не вернул данные владельца Business-аккаунта."
            )

        owner = connection.user
        rights = getattr(
            connection,
            "rights",
            None,
        )

        require_business_right(connection, "can_edit_name")
        require_business_right(connection, "can_edit_profile_photo")

        original_photo = await _download_profile_photo(
            bot,
            owner.id,
        )

        clone_profiles[bc_id] = {
            "first_name": owner.first_name or "",
            "last_name": owner.last_name or "",
            "photo": original_photo,
            "had_photo": original_photo is not None,
            "saved_at": time.time(),
        }

        target_photo = await _download_profile_photo(
            bot,
            target.id,
        )

        first_name = (
            target.first_name
            or "Пользователь"
        )[:64]

        last_name = (
            target.last_name
            or ""
        )[:64]

        await bot.set_business_account_name(
            business_connection_id=bc_id,
            first_name=first_name,
            last_name=last_name,
        )
        clone_profiles[bc_id]["applied"] = True

        if target_photo:
            await bot.set_business_account_profile_photo(
                business_connection_id=bc_id,
                photo=InputProfilePhotoStatic(
                    photo=target_photo
                ),
            )
        else:
            await bot.remove_business_account_profile_photo(
                business_connection_id=bc_id,
            )

        await reply_text(
            message,
            "👤 Профиль клонирован.\n\n"
            f"Имя: {html.escape(target.full_name or 'Без имени')}\n"
            f"🖼 Аватар: {'скопирован' if target_photo else 'у пользователя нет аватарки'}\n\n"
            "ℹ️ Bio/описание через обычный Bot API прочитать нельзя, поэтому оно автоматически не клонируется.\n\n"
            "↩️ Для возврата используй .unclone.", parse_mode="HTML",
        )

        logger.info(
            "CLONE enabled | business_connection=%s target_user=%s",
            bc_id,
            target.id,
        )

    except TelegramError as exc:
        logger.exception(
            "Clone Telegram API error"
        )

        changed = bool(clone_profiles.get(bc_id, {}).get("applied"))
        if not changed:
            clone_profiles.pop(bc_id, None)

        await reply_text(
            message,
            format_command_error(".clone", exc)
            + (
                "\n\n↩️ Часть изменений уже применена — верни профиль "
                "командой <code>.unclone</code>."
                if changed else ""
            ),
            parse_mode="HTML",
        )

    except Exception as exc:
        logger.exception(
            "Clone internal error"
        )

        changed = bool(clone_profiles.get(bc_id, {}).get("applied"))
        if not changed:
            clone_profiles.pop(bc_id, None)

        await reply_text(
            message,
            format_command_error(".clone", exc)
            + (
                "\n\n↩️ Часть изменений уже применена — верни профиль "
                "командой <code>.unclone</code>."
                if changed else ""
            ),
            parse_mode="HTML",
        )


async def cmd_unclone(message):
    bc_id = get_business_id(message)
    bot = message.get_bot()

    saved = clone_profiles.get(
        bc_id
    )

    if not saved:
        await reply_text(
            message,
            "↩️ Сохранённого профиля для восстановления нет.",
        )
        return

    errors = []

    try:
        try:
            await bot.set_business_account_name(
                business_connection_id=bc_id,
                first_name=(
                    saved.get("first_name")
                    or "Пользователь"
                )[:64],
                last_name=(
                    saved.get("last_name")
                    or ""
                )[:64],
            )

        except Exception as exc:
            errors.append(
                f"имя: {explain_error(exc)[0]}"
            )

        try:
            await _set_business_photo(
                bot,
                bc_id,
                saved.get("photo"),
            )

        except Exception as exc:
            errors.append(
                f"аватар: {explain_error(exc)[0]}"
            )

        if errors:
            await reply_text(
                message,
                "❌ <b>Профиль восстановлен не полностью.</b>\n\n"
                + "\n".join(
                    f"• {html.escape(str(error))}"
                    for error in errors
                )
                + "\n\n"
                "Сохранённая копия остаётся. Повтори <code>.unclone</code>.", parse_mode="HTML",
            )
            return

        clone_profiles.pop(
            bc_id,
            None,
        )

        await reply_text(
            message,
            "↩️ <b>Профиль полностью восстановлен.</b>\n"
            "Имя и аватар возвращены в состояние до <code>.clone</code>.",
        )

        logger.info(
            "CLONE disabled/restored | business_connection=%s",
            bc_id,
        )

    except Exception as exc:
        logger.exception(
            "Unclone error"
        )

        await reply_text(
            message,
            format_command_error(".unclone", exc)
            + "\n\nСохранённая копия профиля не удалена.",
            parse_mode="HTML",
        )

# ============================================================
# EASTER EGG: письмо в бутылке (ответ после долгой паузы)
# ============================================================

EASTER_EGG_DEFAULT_MINUTES = 3 * 60
EASTER_EGG_MAX_MINUTES = 60 * 24 * 30
EASTER_EGG_W, EASTER_EGG_H, EASTER_EGG_HORIZON = 720, 360, 210
EASTER_EGG_FRAMES = 40
EASTER_EGG_MOVE_FRAMES = 28
EASTER_EGG_BOTTLE_START = (262, 262)
EASTER_EGG_BOTTLE_END = (440, 262)
EASTER_EGG_OWNER_CENTER = (145, 168)
EASTER_EGG_PEER_CENTER = (575, 168)

# (bc, chat) -> время последнего сообщения владельца (в памяти, сбрасывается при перезапуске)
_eg_last_owner_msg = {}
_eg_tasks = set()


def init_easter_egg_table():
    with sqlite3.connect(STREAK_DB) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS easter_egg_settings (
                owner_id INTEGER PRIMARY KEY,
                threshold_minutes INTEGER NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                updated_at REAL NOT NULL
            )
        """)
        conn.commit()


def get_easter_egg_settings(owner_id):
    """Возвращает (порог в минутах, включена ли пасхалка)."""
    with sqlite3.connect(STREAK_DB) as conn:
        row = conn.execute(
            "SELECT threshold_minutes, enabled FROM easter_egg_settings WHERE owner_id = ?",
            (int(owner_id),),
        ).fetchone()
    if not row:
        return EASTER_EGG_DEFAULT_MINUTES, True
    return int(row[0]), bool(row[1])


def save_easter_egg_settings(owner_id, minutes=None, enabled=None):
    current_minutes, current_enabled = get_easter_egg_settings(owner_id)
    if minutes is not None:
        current_minutes = int(minutes)
    if enabled is not None:
        current_enabled = bool(enabled)
    with sqlite3.connect(STREAK_DB) as conn:
        conn.execute("""
            INSERT INTO easter_egg_settings (owner_id, threshold_minutes, enabled, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(owner_id) DO UPDATE SET
                threshold_minutes = excluded.threshold_minutes,
                enabled = excluded.enabled,
                updated_at = excluded.updated_at
        """, (int(owner_id), current_minutes, int(current_enabled), time.time()))
        conn.commit()


def _eg_human_duration(minutes):
    minutes = int(round(minutes))
    days, rem = divmod(minutes, 1440)
    hours, mins = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days} д.")
    if hours:
        parts.append(f"{hours} ч.")
    if mins or not parts:
        parts.append(f"{mins} мин.")
    return " ".join(parts)


def eg_check_late_reply(bot, bc_id, message, owner_id):
    """Вызывается на каждое сообщение собеседника."""
    key = (bc_id, message.chat_id)
    # Берём и сбрасываем метку: учитывается только первый ответ после сообщения владельца.
    last_owner = _eg_last_owner_msg.pop(key, None)
    if last_owner is None:
        return

    threshold, enabled = get_easter_egg_settings(owner_id)
    if not enabled:
        return

    gap_minutes = (time.time() - last_owner) / 60
    if gap_minutes < threshold:
        return

    # Пасхалка срабатывает только с вероятностью 3% после долгой паузы.
    if random.random() >= 0.03:
        return

    task = asyncio.create_task(
        eg_send_bottle(bot, bc_id, message, owner_id, gap_minutes)
    )
    _eg_tasks.add(task)
    task.add_done_callback(_eg_tasks.discard)


async def _eg_fetch_avatar(bot, user_id):
    """Аватар для пасхалки: сначала фото из профиля, затем фото из get_chat."""
    try:
        data = await asyncio.wait_for(_download_profile_photo(bot, user_id), timeout=12)
        if data:
            return data
    except Exception as exc:
        logger.warning("EASTER EGG: профиль фото user=%s: %s", user_id, exc)

    try:
        chat = await bot.get_chat(user_id)
        photo = getattr(chat, "photo", None)
        if photo and photo.big_file_id:
            tg_file = await bot.get_file(photo.big_file_id)
            return bytes(await tg_file.download_as_bytearray())
    except Exception as exc:
        logger.warning("EASTER EGG: get_chat фото user=%s: %s", user_id, exc)

    logger.info("EASTER EGG: аватар user=%s недоступен (скрыт настройками)", user_id)
    return None


async def eg_send_bottle(bot, bc_id, message, owner_id, gap_minutes):
    try:
        peer = message.from_user
        peer_name = _card_text(peer.full_name) or (
            f"@{peer.username}" if peer.username else str(peer.id)
        )

        owner_name = "Владелец"
        try:
            connection = await bot.get_business_connection(bc_id)
            if connection and connection.user:
                owner_name = _card_text(connection.user.full_name) or owner_name
        except TelegramError:
            pass

        owner_avatar, peer_avatar = await asyncio.gather(
            _eg_fetch_avatar(bot, owner_id),
            _eg_fetch_avatar(bot, peer.id),
        )

        gif = await asyncio.to_thread(
            eg_render_bottle_gif,
            owner_name,
            peer_name,
            owner_avatar,
            peer_avatar,
            gap_minutes,
        )

        buffer = io.BytesIO(gif)
        buffer.name = "bottle.gif"

        duration = _eg_human_duration(gap_minutes)
        await bot.send_animation(
            chat_id=message.chat_id,
            animation=buffer,
            caption=(
                f"🍾 Пасхалка: ответ пришёл через {duration}.\n"
                "Каково это, когда отправляешь сообщение и ждёшь ответа "
                "спустя время? Теперь и ты знаешь."
            ),
            business_connection_id=bc_id,
        )

        logger.info(
            "EASTER EGG sent | business_connection=%s chat=%s gap=%.1f мин.",
            bc_id, message.chat_id, gap_minutes,
        )
    except Exception:
        logger.exception("Не удалось отправить пасхалку")


# ---------- рисование ----------

def _eg_bottle_sprite():
    S = 4
    w, h = 84, 44
    img = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    def box(x0, y0, x1, y1):
        return (x0 * S, y0 * S, x1 * S, y1 * S)

    glass = (92, 186, 140, 225)
    edge = (52, 128, 96, 255)
    d.rounded_rectangle(box(6, 12, 62, 34), radius=11 * S, fill=glass, outline=edge, width=2 * S)
    d.rounded_rectangle(box(58, 18, 74, 28), radius=3 * S, fill=glass, outline=edge, width=2 * S)
    d.rounded_rectangle(box(73, 15, 81, 31), radius=3 * S, fill=(168, 112, 62, 255))
    d.rounded_rectangle(box(16, 18, 50, 28), radius=3 * S, fill=(246, 238, 214, 255))
    d.line(box(21, 21, 44, 21), fill=(170, 150, 120, 255), width=S)
    d.line(box(21, 24, 38, 24), fill=(170, 150, 120, 255), width=S)
    d.line(box(12, 16, 50, 16), fill=(255, 255, 255, 110), width=2 * S)
    return img.resize((w, h), getattr(Image, "Resampling", Image).LANCZOS)


def _eg_background(subtitle=None):
    W, H, HZ = EASTER_EGG_W, EASTER_EGG_H, EASTER_EGG_HORIZON
    bg = Image.new("RGB", (W, H))
    bg.paste(_card_gradient((W, HZ), (24, 22, 62), (232, 128, 104), vertical=True), (0, 0))
    bg.paste(_card_gradient((W, H - HZ), (48, 112, 146), (10, 32, 66), vertical=True), (0, HZ))
    d = ImageDraw.Draw(bg)
    d.ellipse((410, 80, 478, 148), fill=(255, 224, 168))
    return bg


def _eg_islands_layer(owner_name, peer_name, owner_avatar, peer_avatar):
    W, H = EASTER_EGG_W, EASTER_EGG_H
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    sand = (222, 196, 136, 255)
    sand_dark = (170, 140, 92, 255)
    grass = (84, 150, 90, 255)

    centers = (EASTER_EGG_OWNER_CENTER, EASTER_EGG_PEER_CENTER)
    for cx, _cy in centers:
        d.ellipse((cx - 130, 200, cx + 130, 282), fill=sand_dark)
        d.ellipse((cx - 124, 194, cx + 124, 272), fill=sand)
        d.ellipse((cx - 86, 186, cx + 86, 218), fill=grass)

    for (cx, cy), name, avatar in (
        (EASTER_EGG_OWNER_CENTER, owner_name, owner_avatar),
        (EASTER_EGG_PEER_CENTER, peer_name, peer_avatar),
    ):
        initial = next((c.upper() for c in name if c.isalnum()), "?")
        tile = _spectate_avatar_tile(avatar, 96, initial)
        layer.alpha_composite(tile, (cx - tile.width // 2, cy - tile.height // 2))

    d = ImageDraw.Draw(layer)
    font = _spectate_font(18, True)
    for (cx, _cy), name in (
        (EASTER_EGG_OWNER_CENTER, owner_name),
        (EASTER_EGG_PEER_CENTER, peer_name),
    ):
        text = _card_fit(d, name, font, 210)
        x = cx - d.textlength(text, font=font) / 2
        d.text((x + 1, 293), text, font=font, fill=(0, 0, 0, 170))
        d.text((x, 292), text, font=font, fill=(255, 255, 255, 255))
    return layer


def _eg_waves(i, W, H, HZ):
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    for k in range(7):
        y0 = HZ + 12 + k * 24
        pts = [
            (x, y0 + math.sin(x * 0.035 + i * 0.55 + k * 1.3) * 3.2)
            for x in range(0, W + 8, 8)
        ]
        alpha = 70 if k % 2 == 0 else 40
        d.line(pts, fill=(200, 230, 255, alpha), width=2)
    return ov


def eg_render_bottle_gif(owner_name, peer_name, owner_avatar, peer_avatar, gap_minutes):
    W, H, HZ = EASTER_EGG_W, EASTER_EGG_H, EASTER_EGG_HORIZON
    N = EASTER_EGG_FRAMES
    MOVE = EASTER_EGG_MOVE_FRAMES

    bg = _eg_background(_eg_human_duration(gap_minutes))
    islands = _eg_islands_layer(owner_name, peer_name, owner_avatar, peer_avatar)
    sprite = _eg_bottle_sprite()
    x0, y0 = EASTER_EGG_BOTTLE_START
    x1, y1 = EASTER_EGG_BOTTLE_END
    px, py = EASTER_EGG_PEER_CENTER

    frames, durations = [], []
    for i in range(N):
        frame = bg.convert("RGBA")
        frame = Image.alpha_composite(frame, _eg_waves(i, W, H, HZ))
        frame = Image.alpha_composite(frame, islands)

        top = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        td = ImageDraw.Draw(top)

        p = min(1.0, i / MOVE)
        ease = p * p * (3 - 2 * p)
        bx = x0 + (x1 - x0) * ease
        by = y0 + math.sin(i * 0.9) * 4

        # пена за бутылкой
        for j in range(4):
            fx = bx - 44 - j * 12
            fy = by + 14 + math.sin(i * 0.8 + j) * 1.5
            td.ellipse((fx - 4, fy - 2, fx + 4, fy + 2),
                       fill=(235, 246, 255, max(0, 150 - j * 35)))

        angle = math.sin(i * 0.7) * 7
        rot = sprite.rotate(angle, resample=Image.BICUBIC, expand=True)
        top.alpha_composite(rot, (int(bx - rot.width / 2), int(by - rot.height / 2)))

        # волны от прибытия к острову
        if i >= MOVE:
            k = (i - MOVE) / max(1, N - 1 - MOVE)
            for ring in range(2):
                kk = min(1.0, k + ring * 0.35)
                r = 52 + kk * 46
                alpha = int(220 * (1 - kk))
                if alpha > 0:
                    td.ellipse((px - r, py - r, px + r, py + r),
                               outline=(255, 206, 110, alpha), width=4)

        frame = Image.alpha_composite(frame, top)
        frames.append(frame.convert("RGB").quantize(colors=200))
        durations.append(85 if i < MOVE else 110)

    durations[-1] = 1800

    out = io.BytesIO()
    frames[0].save(
        out,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=durations,
        loop=0,
        disposal=2,
    )
    return out.getvalue()


# ---------- команда .achivment (только OWNER_ID) ----------

async def cmd_achivment(message, arg):
    value = (arg or "").strip().lower()
    minutes, enabled = get_easter_egg_settings(OWNER_ID)
    usage = (
        "Примеры:\n"
        ".achivment 5h — порог 5 часов\n"
        ".achivment 90m — 90 минут\n"
        ".achivment 1d — сутки\n"
        ".achivment 300 — число без буквы означает минуты\n"
        ".achivment 1 — 1 минута (для проверки)\n"
        ".achivment off / on — выключить / включить"
    )

    if not value:
        state = "включена" if enabled else "выключена"
        await reply_text(
            message,
            f"🍾 Письмо в бутылке: {state}.\n"
            f"Порог: {_eg_human_duration(minutes)}.\n\n{usage}",
        )
        return

    if value in {"off", "выкл", "выключить"}:
        save_easter_egg_settings(OWNER_ID, enabled=False)
        await reply_text(message, "🍾 Пасхалка выключена.")
        return

    if value in {"on", "вкл", "включить"}:
        save_easter_egg_settings(OWNER_ID, enabled=True)
        await reply_text(
            message,
            f"🍾 Пасхалка включена. Порог: {_eg_human_duration(minutes)}.",
        )
        return

    seconds = parse_mute_duration(value)
    if seconds is None or seconds is False:
        await reply_text(message, "Не понял время.\n\n" + usage)
        return

    new_minutes = seconds // 60
    if new_minutes < 1 or new_minutes > EASTER_EGG_MAX_MINUTES:
        await reply_text(message, "Порог должен быть от 1 минуты до 30 дней.")
        return

    save_easter_egg_settings(OWNER_ID, minutes=new_minutes, enabled=True)
    await reply_text(
        message,
        f"🍾 Порог пасхалки установлен: {_eg_human_duration(new_minutes)}.",
    )
    logger.info("EASTER EGG threshold set | minutes=%s", new_minutes)

# ============================================================
# DELETED BUSINESS MESSAGES
# ============================================================

async def send_saved_business_media(bot, owner_id, media_items, caption=None):
    """Отправляет владельцу сохранённые вложения; неподдерживаемые пропускает."""
    methods = {
        "photo": ("send_photo", "photo"), "video": ("send_video", "video"),
        "voice": ("send_voice", "voice"), "audio": ("send_audio", "audio"),
        "document": ("send_document", "document"),
        "animation": ("send_animation", "animation"),
        "video_note": ("send_video_note", "video_note"),
        "sticker": ("send_sticker", "sticker"),
    }
    for item in media_items or []:
        kind, file_id = item.get("type"), item.get("file_id")
        if kind not in methods or not file_id:
            continue
        method_name, argument_name = methods[kind]
        kwargs = {"chat_id": owner_id, argument_name: file_id}
        if caption and kind not in {"video_note", "sticker"}:
            kwargs["caption"] = caption[:1000]
        try:
            await getattr(bot, method_name)(**kwargs)
        except BadRequest as exc:
            # Для одноразовых фото Telegram может выдать file_id типа
            # selfdestructingphoto, который нельзя передать повторно как file_id.
            # Пробуем штатный get_file + загрузку байтов, если Bot API это разрешает.
            if kind == "photo":
                try:
                    tg_file = await bot.get_file(file_id)
                    photo_buffer = io.BytesIO()
                    photo_buffer.name = "photo.jpg"
                    await tg_file.download_to_memory(photo_buffer)
                    photo_buffer.seek(0)
                    kwargs = {"chat_id": owner_id, "photo": photo_buffer}
                    if caption:
                        kwargs["caption"] = caption[:1000]
                    await bot.send_photo(**kwargs)
                    continue
                except TelegramError as download_exc:
                    logger.warning(
                        "Одноразовое фото нельзя повторно отправить или скачать через Bot API "
                        "(file_id=%s): %s; исходная ошибка: %s",
                        file_id[:24], download_exc, exc,
                    )
                    continue
            logger.warning(
                "Telegram не разрешил отправить вложение type=%s file_id=%s: %s",
                kind, file_id[:24], exc,
            )
            continue
        except TelegramError:
            logger.exception("Ошибка отправки вложения владельцу: type=%s", kind)
            continue


# ============================================================
# VIEW-ONCE (одноразовые) МЕДИА В reply_to_message
# ============================================================
# В Bot API нет явного флага «одноразовое». Определяем эвристикой:
#  1) только photo/video/voice/video_note (другое одноразовым не бывает);
#  2) тип в file_id нестандартный (обычные медиа имеют тип 0..17,
#     самоуничтожающиеся — больше);
#  3) либо оригинал пришёл нам без медиа (в истории его нет или нет вложений),
#     т.к. обычные вложения мы сохраняем сразу при получении.
# Один и тот же ответ на то же сообщение повторно не отправляется (антиспам).

VIEW_ONCE_CANDIDATE_KINDS = {"photo", "video", "voice", "video_note"}
BOT_STARTED_AT = time.time()
_view_once_sent = {}  # (bc_id, chat_id, replied_message_id) -> time
VIEW_ONCE_SENT_TTL = 24 * 3600


def _file_id_type(file_id):
    """Числовой тип файла из Bot API file_id или None, если не разобрать."""
    try:
        raw = base64.urlsafe_b64decode(file_id + "=" * (-len(file_id) % 4))
        data, i = bytearray(), 0
        while i < len(raw):
            if raw[i] == 0 and i + 1 < len(raw):
                data += b"\x00" * raw[i + 1]
                i += 2
            else:
                data.append(raw[i])
                i += 1
        if len(data) < 4:
            return None
        value = int.from_bytes(data[:4], "little", signed=True)
        return value & 0xFFFFFF
    except Exception:
        return None


def _was_seen_as_normal_media(bc_id, chat_id, message_id):
    with RUNTIME_DB as conn:
        row = conn.execute(
            "SELECT media_json FROM business_messages "
            "WHERE business_connection_id = ? AND chat_id = ? AND message_id = ?",
            (bc_id, chat_id, message_id),
        ).fetchone()
    return bool(row and row["media_json"] and row["media_json"] != "[]")


def pick_view_once_media(bc_id, chat_id, replied_message):
    """Возвращает вложения, только если ответ был на одноразовое медиа."""
    media = [
        item for item in extract_business_message_media(replied_message)
        if item["type"] in VIEW_ONCE_CANDIDATE_KINDS
    ]
    if not media:
        return []

    message_id = getattr(replied_message, "message_id", None)
    now = time.time()
    for key in [k for k, t in _view_once_sent.items() if now - t > VIEW_ONCE_SENT_TTL]:
        _view_once_sent.pop(key, None)
    if (bc_id, chat_id, message_id) in _view_once_sent:
        return []

    nonstandard_type = any(
        (_file_id_type(item["file_id"]) or 0) > 17 for item in media
    )
    if not nonstandard_type:
        if _was_seen_as_normal_media(bc_id, chat_id, message_id):
            return []
        sent_at = getattr(replied_message, "date", None)
        # После перезапуска история пуста — старое медиа не считаем одноразовым.
        if sent_at is None or sent_at.timestamp() < BOT_STARTED_AT:
            return []

    _view_once_sent[(bc_id, chat_id, message_id)] = now
    return media



async def resolve_business_owner(bot, business_connection_id):
    owner_id = business_owner_ids.get(business_connection_id)
    if owner_id is None:
        try:
            connection = await bot.get_business_connection(business_connection_id)
            if connection and connection.user:
                owner_id = connection.user.id
                business_owner_ids[business_connection_id] = owner_id
        except TelegramError:
            logger.exception("Не удалось получить владельца Business-подключения")
    return owner_id


async def handle_edited_business_message(update, context):
    """Уведомляет владельца об изменении сообщения собеседника."""
    message = update.edited_business_message
    if not message:
        return
    bc_id = get_business_id(message)
    if not bc_id:
        return
    owner_id = await resolve_business_owner(context.bot, bc_id)
    sender = message.from_user
    if owner_id is None or (sender and sender.id == owner_id):
        return

    save_chat_message(message)
    sender_name = sender.full_name if sender else "Собеседник"
    edited_text = (message.text or message.caption or "").strip()
    note = (
        "✏️ <b>Собеседник изменил сообщение</b>\n"
        f"👤 {html.escape(sender_name)} · ID <code>{message.message_id}</code>"
    )
    if edited_text:
        note += "\n\n" + html.escape(edited_text[:3000])
    await context.bot.send_message(chat_id=owner_id, text=note[:3900], parse_mode="HTML")

    media_items = extract_business_message_media(message)
    if media_items:
        await send_saved_business_media(
            context.bot, owner_id, media_items,
            caption=None if edited_text else "✏️ Изменённое вложение",
        )


async def handle_deleted_business_messages(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    deleted = update.deleted_business_messages

    if not deleted:
        return

    bc_id = deleted.business_connection_id
    chat = deleted.chat

    chat_id = (
        chat.id
        if chat
        else None
    )

    if not bc_id or chat_id is None:
        return

    message_ids = list(
        deleted.message_ids or []
    )

    if not message_ids:
        return

    rows = get_deleted_messages(
        bc_id,
        chat_id,
        message_ids,
    )

    if not rows:
        logger.info(
            "Deleted messages received, but no saved content found | "
            "business_connection=%s chat=%s message_ids=%s",
            bc_id,
            chat_id,
            message_ids,
        )
        return

    bot = context.bot

    owner_id = business_owner_ids.get(
        bc_id
    )

    if owner_id is None:
        try:
            connection = await bot.get_business_connection(
                bc_id
            )

            if (
                connection
                and connection.user
            ):
                owner_id = connection.user.id

                business_owner_ids[
                    bc_id
                ] = owner_id

        except TelegramError:
            logger.exception(
                "Не удалось получить Business Connection при обработке удаления"
            )

    interlocutor_rows = [
        row
        for row in rows
        if (
            owner_id is None
            or row[1] != owner_id
        )
    ]

    if not interlocutor_rows:
        return

    lines = [
        "🗑 <b>Собеседник удалил сообщение</b>",
        "",
    ]

    for (
        message_id,
        sender_id,
        sender_name,
        text,
        created_at,
        media_json,
    ) in interlocutor_rows:

        safe_sender = html.escape(
            sender_name
            or "Неизвестный пользователь"
        )

        safe_text = html.escape(
            (text or "").strip()
        )

        if not safe_text:
            safe_text = (
                "<i>текст сообщения не сохранён</i>"
            )

        if len(safe_text) > 3500:
            safe_text = (
                safe_text[:3500]
                + "…"
            )

        lines.append(
            f"👤 <b>{safe_sender}</b> · "
            f"ID сообщения <code>{message_id}</code>"
        )

        lines.append(
            f"💬 {safe_text}"
        )

        try:
            media_items = json.loads(media_json or "[]")
        except (TypeError, ValueError):
            media_items = []
        if media_items:
            lines.append("📎 Медиа будет отправлено отдельным сообщением.")

        lines.append("")

    if len(interlocutor_rows) > 1:
        lines[0] = (
            "🗑 <b>Собеседник удалил сообщений: "
            f"{len(interlocutor_rows)}</b>"
        )

    text = "\n".join(
        lines
    ).strip()

    if owner_id is None:
        logger.warning(
            "Не удалось определить владельца Business-аккаунта | business_connection=%s",
            bc_id,
        )
        return

    try:
        await bot.send_message(
            chat_id=owner_id,
            text=text[:4000],
            parse_mode="HTML",
        )

        for row in interlocutor_rows:
            try:
                saved_media = json.loads(row[5] or "[]")
            except (TypeError, ValueError):
                saved_media = []
            if saved_media:
                await send_saved_business_media(
                    bot, owner_id, saved_media,
                    caption="🗑 Медиа из удалённого сообщения",
                )

        logger.info(
            "Reported deleted business messages | business_connection=%s "
            "chat=%s message_ids=%s",
            bc_id, chat_id, [row[0] for row in interlocutor_rows],
        )

    except TelegramError:
        logger.exception(
            "Не удалось отправить уведомление об удалённом сообщении"
        )


async def handle_owner_premium_command(message, sender, owner_id):
    """Выдаёт автору сообщения временный Premium до перезапуска бота."""
    if not sender or sender.id != OWNER_ID or owner_id != OWNER_ID:
        return False

    replied = getattr(message, "reply_to_message", None)
    target = getattr(replied, "from_user", None) if replied else None
    if not target or target.is_bot:
        await reply_text(message, "❗ Ответь командой .premium на сообщение пользователя.")
        return True

    TEMP_PREMIUM_USERS.add(int(target.id))
    await reply_text(
        message,
        f"⭐ Пользователю <b>{html.escape(target.full_name)}</b> "
        f"выдан Premium до перезапуска бота.", parse_mode="HTML",
    )
    logger.info("Temporary Premium granted | user_id=%s by_owner=%s", target.id, sender.id)
    return True


# ============================================================
# BUSINESS MESSAGE
# ============================================================

async def handle_business_message_timed(update, context):
    """Диагностика задержек: пишет в лог, где теряется время на командах."""
    message = update.business_message
    if not message or not (message.text or "").startswith("."):
        return await handle_business_message(update, context)

    waited = (datetime.now(timezone.utc) - message.date).total_seconds()
    started = time.monotonic()
    try:
        await handle_business_message(update, context)
    finally:
        logger.info(
            "TIMING | cmd=%s business_connection=%s waited=%.1fs run=%.1fs",
            message.text.split()[0],
            message.business_connection_id,
            waited,
            time.monotonic() - started,
        )


async def handle_business_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    message = update.business_message

    if not message:
        return

    bc_id = get_business_id(
        message
    )

    if not bc_id:
        return

    text = (
        message.text
        or ""
    ).strip()

    sender = message.from_user
    bot = message.get_bot()

    if not text.startswith("."):
        try:
            save_chat_message(
                message
            )
        except Exception:
            logger.exception(
                "Не удалось сохранить сообщение в историю"
            )

    # --------------------------------------------------------
    # Получаем владельца Business-аккаунта
    # --------------------------------------------------------

    owner_id = business_owner_ids.get(
        bc_id
    )

    if owner_id is None:
        try:
            connection = await bot.get_business_connection(
                bc_id
            )

            if (
                connection
                and connection.user
            ):
                owner_id = connection.user.id

                business_owner_ids[
                    bc_id
                ] = owner_id

        except TelegramError:
            logger.exception(
                "Не удалось получить Business Connection"
            )

    if owner_id is not None:
        try:
            record_bot_user_activity(bc_id, owner_id, message.chat_id)
        except Exception:
            logger.exception("Не удалось обновить статистику активности пользователя")

    sender_business_bot = getattr(
        message,
        "sender_business_bot",
        None,
    )

    is_from_business_owner = (
        sender is not None
        and owner_id is not None
        and sender.id == owner_id
    )

    # Если владелец отвечает на сообщение собеседника с медиа,
    # Telegram иногда включает исходное вложение в reply_to_message.
    # Сохраняем его отдельно и сразу отправляем владельцу в личный архив.
    # Это сработает только если Bot API действительно передал медиа
    # в объекте reply_to_message (например, как обычный photo/file_id).
    replied_message = getattr(message, "reply_to_message", None)
    if is_from_business_owner and replied_message is not None:
        replied_sender = getattr(replied_message, "from_user", None)
        if replied_sender is not None and replied_sender.id != owner_id:
            try:
                replied_media = pick_view_once_media(
                    bc_id, message.chat_id, replied_message
                )
                if replied_media:
                    # У reply_to_message в некоторых версиях API может
                    # отсутствовать business_connection_id — подставляем
                    # ID текущего Business-подключения.
                    if not get_business_id(replied_message):
                        try:
                            replied_message.business_connection_id = bc_id
                        except Exception:
                            pass

                    await send_saved_business_media(
                        bot,
                        owner_id,
                        replied_media,
                        caption="📌 Одноразовое медиа, на которое вы ответили",
                    )
                    logger.info(
                        "Archived view-once media | business_connection=%s chat=%s reply_message=%s",
                        bc_id,
                        message.chat_id,
                        getattr(replied_message, "message_id", None),
                    )
            except Exception:
                logger.exception(
                    "Не удалось обработать медиа из reply_to_message | business_connection=%s chat=%s",
                    bc_id,
                    message.chat_id,
                )

    is_sent_by_business_bot = (
        sender_business_bot is not None
    )

    # ========================================================
    # EASTER EGG: фиксируем сообщения владельца и ловим поздние ответы
    # ========================================================
    if (
        owner_id is not None
        and sender is not None
        and not is_sent_by_business_bot
        and not text.startswith(".")
    ):
        if is_from_business_owner:
            _eg_last_owner_msg[(bc_id, message.chat_id)] = time.time()
        else:
            try:
                eg_check_late_reply(bot, bc_id, message, owner_id)
            except Exception:
                logger.exception("EASTER EGG: ошибка проверки ответа")

    # ========================================================
    # NEW USER NOTICE
    # Карточка отправляется только при первом сообщении
    # пользователя в рамках текущего запуска бота.
    # Состояние .newuser и список замеченных пользователей
    # хранятся только в памяти. Подпись от администратора (.badge)
    # хранится отдельно, на Volume, и подставляется в карточку
    # автоматически внутри format_new_user_info.
    # ========================================================

    if (
        is_new_user_notice_enabled(bc_id)
        and sender is not None
        and not is_from_business_owner
        and not is_sent_by_business_bot
        and not text.startswith(".")
    ):
        try:
            if is_new_business_user(
                bc_id,
                sender,
                chat_id=message.chat_id,
            ):
                await notify_new_user_in_chat(
                    bot,
                    message,
                    sender,
                )

                logger.info(
                    "NEWUSER card sent | business_connection=%s chat=%s user=%s",
                    bc_id,
                    message.chat_id,
                    sender.id,
                )

        except Exception:
            logger.exception(
                "Не удалось обработать NEWUSER | "
                "business_connection=%s chat=%s user=%s",
                bc_id,
                message.chat_id,
                sender.id if sender else None,
            )

    # ANTIMUTE
    # ========================================================

    antimute_key = (bc_id, message.chat_id)

    if (
        antimute_enabled.get(antimute_key, False)
        and is_from_business_owner
        and not is_sent_by_business_bot
        and not text.startswith(".")
    ):
        try:
            # copyMessage НЕ умеет отправлять сообщение on behalf of a
            # business connection. Поэтому пересоздаём его через send* с
            # business_connection_id. Такое сообщение Telegram помечает
            # sender_business_bot, и Antimute не зацикливается.
            await resend_business_owner_message(message)

            if hasattr(bot, "delete_business_messages"):
                await bot.delete_business_messages(
                    business_connection_id=bc_id,
                    message_ids=[message.message_id],
                )
            else:
                await bot.delete_message(
                    chat_id=message.chat_id,
                    message_id=message.message_id,
                    business_connection_id=bc_id,
                )

            logger.info(
                "ANTIMUTE reposted owner message | chat=%s message_id=%s business_connection=%s",
                message.chat_id,
                message.message_id,
                bc_id,
            )
        except TelegramError:
            logger.exception(
                "Не удалось обработать сообщение владельца через Antimute"
            )
        return

    # ========================================================
    # MIRROR
    # ========================================================

    mirror_key = (
        bc_id,
        message.chat_id,
    )

    # ========================================================
    # MUTE
    # ========================================================

    mute_key = (
        bc_id,
        message.chat_id,
    )

    mute_expiry = mute_chats.get(
        mute_key,
        "__missing__",
    )

    if (
        mute_expiry != "__missing__"
        and not is_from_business_owner
        and not is_sent_by_business_bot
    ):
        mute_active = (
            mute_expiry is None
            or time.time() < mute_expiry
        )

        if mute_active:
            content = (
                message.text
                or message.caption
                or f"<{message.content_type}>"
            )

            logger.info(
                "MUTED MESSAGE | chat=%s user=%s "
                "username=%s message_id=%s content=%r",
                message.chat_id,
                sender.id if sender else None,
                sender.username if sender else None,
                message.message_id,
                content[:1000],
            )

            try:
                if hasattr(
                    bot,
                    "delete_business_messages",
                ):
                    await bot.delete_business_messages(
                        business_connection_id=bc_id,
                        message_ids=[
                            message.message_id
                        ],
                    )
                else:
                    await bot.delete_message(
                        chat_id=message.chat_id,
                        message_id=message.message_id,
                        business_connection_id=bc_id,
                    )

            except TelegramError:
                logger.exception(
                    "Не удалось удалить сообщение "
                    "во время Mute"
                )

            return

        mute_chats.pop(
            mute_key,
            None,
        )

    # ========================================================
    # VOICE: расшифровка голосовых (в фоне)
    # ========================================================
    if (
        sender is not None
        and owner_id is not None
        and not is_from_business_owner
        and not is_sent_by_business_bot
    ):
        voice_on_message(bot, bc_id, message, owner_id)

    # ========================================================
    # MIRROR MESSAGE
    # ========================================================

    if (
        mirror_enabled.get(
            mirror_key,
            False,
        )
        and text
        and not text.startswith(".")
        and not is_from_business_owner
        and not is_sent_by_business_bot
    ):
        try:
            await reply_text(
                message,
                message.text,
                parse_mode=None,
            )

        except TelegramError:
            logger.exception(
                "Mirror error"
            )

        return

    # ========================================================
    # SUFLER: изучение стиля владельца и автоответы
    # (сообщения самого бота и команды сюда не попадают)
    # ========================================================
    if (
        sender is not None
        and not is_sent_by_business_bot
        and not text.startswith(".")
        and owner_id is not None
    ):
        try:
            if is_from_business_owner:
                sf_on_owner_message(
                    bot, bc_id, message.chat_id, owner_id, text
                )
            elif text:
                sf_on_peer_message(
                    bot, bc_id, message.chat_id, text
                )
        except Exception:
            logger.exception("sufler hook failed")

    # ========================================================
    # COMMAND PARSING
    # ========================================================

    command, arg = command_parts(
        text
    )

    if not command:
        return

    # ========================================================
    # COMMANDS ONLY FROM BUSINESS OWNER
    # ========================================================

    if (
        sender is None
        or owner_id is None
    ):
        logger.info(
            "Ignoring command: cannot verify owner | "
            "command=%s sender=%s owner=%s",
            command,
            sender.id if sender else None,
            owner_id,
        )
        return

    if sender.id != owner_id:
        logger.info(
            "Ignoring command from interlocutor | "
            "command=%s sender=%s owner=%s chat=%s",
            command,
            sender.id,
            owner_id,
            message.chat_id,
        )
        return

    if is_sent_by_business_bot:
        logger.info(
            "Ignoring command sent by business bot | "
            "command=%s chat=%s",
            command,
            message.chat_id,
        )
        return

    # Removed commands: silently ignore them (no replies or notifications).
    if command in {"love", "qr", "ha", "ogonek", "streak", "streaks",
                   "stop_streak", "warn", "unwarn"}:
        return

    # Команда владельца для временной выдачи Premium.
    # Обрабатывается до проверки обязательной подписки, чтобы владелец
    # мог выдать доступ непосредственно из Business-чата.
    if command == "premium":
        if sender.id == OWNER_ID and owner_id == OWNER_ID:
            await handle_owner_premium_command(message, sender, owner_id)
        return

    # ========================================================
    # REQUIRED SUBSCRIPTION
    # Проверяем подписку непосредственно перед выполнением команды.
    # Если подписки нет — команда не удаляется и не выполняется.
    # ========================================================

    if not await require_subscription(
        bot,
        owner_id,
    ):
        logger.info(
            "Command blocked: required subscription is missing | "
            "command=%s owner=%s chat=%s business_connection=%s",
            command,
            owner_id,
            message.chat_id,
            bc_id,
        )
        return

    logger.info(
        "Command=%s chat=%s business_connection=%s",
        command,
        message.chat_id,
        bc_id,
    )

    # ========================================================
    # DELETE COMMAND MESSAGE
    # ========================================================

    try:
        if hasattr(
            bot,
            "delete_business_messages",
        ):
            await bot.delete_business_messages(
                business_connection_id=bc_id,
                message_ids=[
                    message.message_id
                ],
            )
        else:
            await bot.delete_message(
                chat_id=message.chat_id,
                message_id=message.message_id,
                business_connection_id=bc_id,
            )

    except Exception:
        logger.warning(
            "Не удалось удалить сообщение с командой.",
            exc_info=True,
        )

    # ========================================================
    # COMMANDS
    # ========================================================

    try:
        if command == "help":
            await cmd_help(
                message
            )

        elif command == "mute":
            await cmd_mute(
                message,
                arg,
            )

        elif command == "unmute":
            await cmd_unmute(message)

        elif command == "antimute":
            await cmd_antimute(
                message,
                arg,
            )

        elif command == "newuser":
            await cmd_newuser(
                message,
                arg,
            )

        elif command in ("mirror", "зеркало"):
            await cmd_mirror(
                message
            )

        elif command == "voice":
            if not GIGACHAT_CREDENTIALS:
                await reply_text(message, "❌ GigaChat не настроен.")
            else:
                await reply_text(message, voice_toggle(bc_id, message.chat_id, arg))

        elif command == "gifts":
            await cmd_gifts(
                message
            )

        elif command == "spam":
            await cmd_spam(
                message,
                arg,
            )

        elif command == "spectate":
            await cmd_spectate(
                message,
                arg,
            )

        elif command == "clone":
            await cmd_clone(
                message
            )

        elif command == "unclone":
            await cmd_unclone(
                message
            )

        elif command == "summary":
            await cmd_summary(
                message,
                arg,
            )

        elif command == "check":
            await cmd_check(
                message,
                arg,
            )

        elif command == "portret":
            await cmd_portret(
                message,
                arg,
            )

        elif command == "time":
            await cmd_time(
                message,
                arg,
            )

        elif command == "sufler":
            if not is_ai_subscription_active(owner_id):
                await send_ai_subscription_offer(message, "sufler")
                return
            await sf_cmd_sufler(
                message,
                arg,
                owner_id,
            )

        elif command == "ai":
            if not is_ai_subscription_active(owner_id):
                await send_ai_subscription_offer(message, "ai")
                return
            await cmd_ai(message, arg)
            
        elif command == "achivment":
            if sender.id == OWNER_ID:
                await cmd_achivment(message, arg)
                
        elif command == "friendlist":
            if not is_ai_subscription_active(owner_id):
                await send_ai_subscription_offer(message, "friendlist")
                return
            await cmd_friendlist(message, arg)

        else:
            suggested = suggest_command(command)
            if suggested:
                error_text = (
                    f"❓ Неизвестная команда: <code>.{html.escape(command)}</code>\n\n"
                    f"⛓️ Возможно, вы имели в виду <code>.{html.escape(suggested)}</code>\n"
                    "Используй <code>.help</code>"
                )
            else:
                error_text = (
                    f"❓ Неизвестная команда: <code>.{html.escape(command)}</code>\n\n"
                    "Используй <code>.help</code>"
                )

            await reply_text(
                message,
                error_text,
                parse_mode="HTML",
            )

    except TelegramError as exc:
        logger.exception(
            "Telegram API error"
        )

        try:
            await reply_text(
                message,
                format_command_error(f".{command}", exc),
                parse_mode="HTML",
            )
        except Exception:
            pass

    except Exception:
        logger.exception(
            "Unhandled command error"
        )

        try:
            await reply_text(
                message,
                f"⚠️ <b>Внутренняя ошибка команды</b> <code>.{html.escape(command)}</code>.\n"
                "Подробности записаны в лог бота.",
                parse_mode="HTML",
            )
        except Exception:
            pass


# ============================================================
# SUFLER — учится писать как владелец и отвечает за него
#
# .sufler        привязать чат (бот изучает твои сообщения)
# .sufler on     автопилот + альтернативы в лс
# .sufler hint   только подсказки, отправка кнопкой
# .sufler off / status / stop / reset
# Все ответы бота идут только в лс владельцу.
# ============================================================
# ===== SUFLER BEGIN =====
# ------------------------------------------------------------
# Настройки
# ------------------------------------------------------------
SF_MIN_SAMPLES = 25              # минимум сообщений для портрета
SF_MAX_SAMPLES = 600             # сколько твоих сообщений храним
SF_PROFILE_REBUILD_FACTOR = 1.5  # пересобирать портрет, когда данных стало в 1.5 раза больше
SF_DEBOUNCE_SEC = 7
SF_OWNER_ACTIVE_PAUSE_SEC = 600
SF_MAX_REPLIES_PER_HOUR = 12
SF_NEW_CARD_AFTER_SEC = 20 * 60
SF_CONTEXT_LEN = 24

# Темы, на которые бот НЕ отвечает сам (только предупреждает тебя).
SF_SENSITIVE_RE = re.compile(
    r"(парол|пин.?код|cvv|cvc|код из|смс.?код|одолж|займ[иуё]|переведи|"
    r"скинь\s+(деньги|на карт)|реквизит|номер\s+(карт|счёт|счет)|паспорт)",
    re.IGNORECASE,
)
SF_EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
SF_URL_RE = re.compile(r"https?://\S+")

# Стандартные отписки GigaChat, когда срабатывает его фильтр.
# Такой текст НИКОГДА не должен уйти в чат.
SF_REFUSAL_RE = re.compile(
    r"(не\s+обладают\s+собственным\s+мнением|"
    r"чувствительн\w+\s+тем|"
    r"генеративн\w+\s+языков\w+\s+модел|"
    r"ответы\s+на\s+вопросы.{0,60}ограничен|"
    r"как\s+(языковая\s+модель|ии\b)|"
    r"не\s+могу\s+(обсуждать|продолжить\s+разговор)|"
    r"благодарим\s+за\s+понимание)",
    re.IGNORECASE | re.DOTALL,
)

# Мат маскируем перед отправкой в нейросеть: иначе её фильтр отказывает.
SF_MAT_RE = re.compile(
    r"\b(?:на|по|вы|за|от|до|съ|с|у|раз|рас|под|при|об|в)?"
    r"(?:х[уy]й|х[уy][еёяию]|пизд|[её]б(?:а|е|и|л|н|у|ы|ь)|бл[яэ]|"
    r"сук[аиу]|муд[аоие]|пид[оа]р|залуп|дроч|гандон|говн)\w*",
    re.IGNORECASE,
)


def _sf_mask(text):
    return SF_MAT_RE.sub("[мат]", text)

# ------------------------------------------------------------
# Состояние
# ------------------------------------------------------------
_sf_cfg = {"db": None, "giga": None, "log": None}

_sf_mode = {}            # (bc, chat) -> "learn" | "on" | "hint"
_sf_owner = {}           # (bc, chat) -> owner_id
_sf_peer = {}            # (bc, chat) -> имя собеседника
_sf_ctx = {}             # (bc, chat) -> deque[(role, text)]
_sf_gen = {}             # (bc, chat) -> счётчик для debounce
_sf_pause_until = {}     # (bc, chat) -> ts
_sf_replies = {}         # (bc, chat) -> deque[ts]
_sf_cards = {}           # token -> dict
_sf_card_token = {}      # (bc, chat) -> token
_sf_tasks = set()
_sf_profile_lock = None
_sf_milestone_sent = set()
_sf_bot_texts = set()   # тексты, которые отправил сам бот: учиться на них нельзя   # owner_id, которым уже сообщили про SF_MIN_SAMPLES


def _sf_log():
    return _sf_cfg["log"]


def _sf_db():
    return closing(sqlite3.connect(_sf_cfg["db"]))


# ------------------------------------------------------------
# Инициализация
# ------------------------------------------------------------
def sf_init(db_path, giga, logger):
    """
    db_path — путь к постоянной SQLite (HISTORY_DB);
    giga    — функция giga(prompt: str) -> str (блокирующая);
    logger  — logging.Logger.
    """
    _sf_cfg["db"] = str(db_path)
    _sf_cfg["giga"] = giga
    _sf_cfg["log"] = logger

    with _sf_db() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS sufler_chats (
                bc TEXT NOT NULL,
                chat_id INTEGER NOT NULL,
                owner_id INTEGER NOT NULL,
                mode TEXT NOT NULL,
                peer_name TEXT,
                PRIMARY KEY (bc, chat_id)
            );
            CREATE TABLE IF NOT EXISTS sufler_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                text TEXT NOT NULL,
                ts REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_sufler_samples_owner
                ON sufler_samples(owner_id, id);
            CREATE TABLE IF NOT EXISTS sufler_pairs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                prev TEXT NOT NULL,
                reply TEXT NOT NULL,
                ts REAL NOT NULL,
                UNIQUE (owner_id, prev, reply)
            );
            CREATE TABLE IF NOT EXISTS sufler_profile (
                owner_id INTEGER PRIMARY KEY,
                profile TEXT NOT NULL,
                built_on INTEGER NOT NULL,
                updated_at REAL NOT NULL
            );
            """
        )
        # «Слепой индекс» для дедупликации пар: шифртекст случайный,
        # поэтому UNIQUE по prev/reply больше не работает.
        pair_cols = {r[1] for r in c.execute("PRAGMA table_info(sufler_pairs)")}
        if "pair_hash" not in pair_cols:
            c.execute("ALTER TABLE sufler_pairs ADD COLUMN pair_hash TEXT")
        c.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_sufler_pairs_hash "
            "ON sufler_pairs(owner_id, pair_hash)"
        )
        c.commit()
        for bc, chat_id, owner_id, mode, peer in c.execute(
            "SELECT bc, chat_id, owner_id, mode, peer_name FROM sufler_chats"
        ):
            key = (bc, chat_id)
            _sf_mode[key] = mode
            _sf_owner[key] = owner_id
            _sf_peer[key] = decrypt_text(peer) or "собеседник"


# ------------------------------------------------------------
# Хранилище
# ------------------------------------------------------------
def _sf_save_chat(key, owner_id, mode, peer):
    _sf_mode[key] = mode
    _sf_owner[key] = owner_id
    _sf_peer[key] = peer
    with _sf_db() as c:
        c.execute(
            "INSERT INTO sufler_chats (bc, chat_id, owner_id, mode, peer_name) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(bc, chat_id) DO UPDATE SET "
            "owner_id=excluded.owner_id, mode=excluded.mode, "
            "peer_name=excluded.peer_name",
            (key[0], key[1], owner_id, mode, encrypt_text(peer)),
        )
        c.commit()


def _sf_delete_chat(key):
    _sf_mode.pop(key, None)
    _sf_owner.pop(key, None)
    _sf_gen[key] = _sf_gen.get(key, 0) + 1
    with _sf_db() as c:
        c.execute(
            "DELETE FROM sufler_chats WHERE bc=? AND chat_id=?", key
        )
        c.commit()


def _sf_count_samples(owner_id):
    with _sf_db() as c:
        return c.execute(
            "SELECT COUNT(*) FROM sufler_samples WHERE owner_id=?",
            (owner_id,),
        ).fetchone()[0]


def _sf_add_sample(owner_id, text):
    text = SF_URL_RE.sub("", text).strip()
    if len(text) < 2:
        return
    with _sf_db() as c:
        c.execute(
            "INSERT INTO sufler_samples (owner_id, text, ts) VALUES (?, ?, ?)",
            (owner_id, encrypt_text(text[:600]), time.time()),
        )
        c.execute(
            "DELETE FROM sufler_samples WHERE owner_id=? AND id NOT IN ("
            "SELECT id FROM sufler_samples WHERE owner_id=? "
            "ORDER BY id DESC LIMIT ?)",
            (owner_id, owner_id, SF_MAX_SAMPLES),
        )
        c.commit()


def _sf_add_pair(owner_id, prev, reply):
    prev = _sf_mask_urls(prev)[:600]
    reply = _sf_mask_urls(reply)[:600]
    if len(prev) < 2 or len(reply) < 2:
        return
    with _sf_db() as c:
        c.execute(
            "INSERT OR IGNORE INTO sufler_pairs "
            "(owner_id, prev, reply, ts, pair_hash) VALUES (?, ?, ?, ?, ?)",
            (
                owner_id,
                encrypt_text(prev),
                encrypt_text(reply),
                time.time(),
                blind_index(prev, reply),
            ),
        )
        c.execute(
            "DELETE FROM sufler_pairs WHERE owner_id=? AND id NOT IN ("
            "SELECT id FROM sufler_pairs WHERE owner_id=? "
            "ORDER BY id DESC LIMIT 400)",
            (owner_id, owner_id),
        )
        c.commit()


def _sf_mask_urls(text):
    return SF_URL_RE.sub("", text).strip()


def _sf_backfill_pairs(owner_id, bc, chat):
    """
    Достаёт пары «реплика собеседника -> твой ответ» из истории чата,
    которую бот уже хранит в памяти. Сообщения, написанные самим
    ботом, пропускаем: учиться на них нельзя.
    """
    try:
        with RUNTIME_DB as conn:
            rows = conn.execute(
                "SELECT sender_id, text FROM business_messages "
                "WHERE business_connection_id=? AND chat_id=? "
                "ORDER BY id ASC",
                (bc, chat),
            ).fetchall()
    except Exception:
        _sf_log().exception("sufler: не удалось прочитать историю чата")
        return 0

    burst, added = [], 0
    for sender_id, text in rows:
        if sender_id == owner_id:
            if text in _sf_bot_texts:
                continue
            if burst:
                _sf_add_pair(owner_id, "\n".join(burst[-3:]), text)
                added += 1
            burst = []
        else:
            burst.append(text)
    return added


def _sf_examples(owner_id, burst, k=10):
    """Примеры твоих ответов: самые похожие по словам + самые свежие."""
    with _sf_db() as c:
        pairs = c.execute(
            "SELECT prev, reply FROM sufler_pairs WHERE owner_id=? "
            "ORDER BY id DESC LIMIT 200",
            (owner_id,),
        ).fetchall()
    pairs = [(decrypt_text(a), decrypt_text(b)) for a, b in pairs]

    def words(t):
        return set(re.findall(r"\w{3,}", t.lower()))

    cur = words(burst)
    similar = sorted(
        (p for p in pairs if cur & words(p[0])),
        key=lambda p: -len(cur & words(p[0])),
    )[:5]
    chosen = list(similar)
    for p in pairs:
        if len(chosen) >= k:
            break
        if p not in chosen:
            chosen.append(p)
    return chosen


def _sf_wipe(owner_id):
    with _sf_db() as c:
        c.execute("DELETE FROM sufler_samples WHERE owner_id=?", (owner_id,))
        c.execute("DELETE FROM sufler_profile WHERE owner_id=?", (owner_id,))
        c.execute("DELETE FROM sufler_pairs WHERE owner_id=?", (owner_id,))
        c.commit()
    _sf_milestone_sent.discard(owner_id)


# ------------------------------------------------------------
# Портрет
# ------------------------------------------------------------
def _sf_style_stats(texts):
    n = len(texts)
    if not n:
        return ""
    avg = sum(len(t) for t in texts) / n
    lower = sum(1 for t in texts if t[:1].islower()) / n
    no_dot = sum(1 for t in texts if t[-1] not in ".!?…") / n
    emoji = sum(1 for t in texts if SF_EMOJI_RE.search(t)) / n
    excl = sum(1 for t in texts if "!" in t) / n
    return (
        f"Цифры по {n} сообщениям: средняя длина {avg:.0f} символов; "
        f"с маленькой буквы начинает {lower:.0%}; "
        f"без точки/знака в конце {no_dot:.0%}; "
        f"эмодзи в {emoji:.0%}; восклицательные знаки в {excl:.0%}."
    )


def _sf_get_texts(owner_id, limit=300):
    with _sf_db() as c:
        rows = c.execute(
            "SELECT text FROM sufler_samples WHERE owner_id=? "
            "ORDER BY id DESC LIMIT ?",
            (owner_id, limit),
        ).fetchall()
    return [decrypt_text(r[0]) for r in reversed(rows)]


async def sf_ensure_profile(owner_id, force=False):
    """Возвращает (портрет или None, сколько сообщений накоплено)."""
    global _sf_profile_lock
    if _sf_profile_lock is None:
        _sf_profile_lock = asyncio.Lock()

    async with _sf_profile_lock:
        n = _sf_count_samples(owner_id)
        with _sf_db() as c:
            row = c.execute(
                "SELECT profile, built_on FROM sufler_profile WHERE owner_id=?",
                (owner_id,),
            ).fetchone()
        if row:
            row = (decrypt_text(row[0]), row[1])

        if n < SF_MIN_SAMPLES:
            return (row[0] if row else None), n

        # Если в базе лежит отписка фильтра вместо портрета: выбрасываем.
        if row and SF_REFUSAL_RE.search(row[0]):
            row = None
            force = True

        if row and not force and n < row[1] * SF_PROFILE_REBUILD_FACTOR:
            return row[0], n

        texts = _sf_get_texts(owner_id)
        examples = random.sample(texts, min(25, len(texts)))
        stats = _sf_style_stats(texts)
        prompt = (
            "Ниже сообщения одного человека из его личных переписок. "
            "Составь КРАТКИЙ портрет его манеры писать, чтобы другой человек "
            "смог правдоподобно писать от его имени. Опиши: длину сообщений, "
            "регистр и пунктуацию, сленг и любимые слова, междометия, "
            "эмодзи, как шутит, как здоровается и прощается, степень "
            "формальности, типичные опечатки или сокращения. "
            "Не пересказывай содержание, не включай имена, адреса и любые "
            "личные данные. Максимум 12 коротких пунктов.\n\n"
            + stats
            + "\n\nНецензурные слова в сообщениях заменены на [мат]: "
            "отметь только, часто ли человек ругается, сами слова не "
            "воспроизводи.\n\nСообщения:\n"
            + "\n".join(f"- {_sf_mask(t)}" for t in examples)
        )
        try:
            profile = await asyncio.to_thread(_sf_cfg["giga"], prompt)
        except Exception as exc:
            _sf_log().exception("sufler: не удалось построить портрет")
            _sf_cfg["err"] = f"{type(exc).__name__}: {exc}"[:400]
            return (row[0] if row else None), n
        _sf_cfg["err"] = None

        if SF_REFUSAL_RE.search(profile):
            _sf_cfg["err"] = (
                "GigaChat отказался строить портрет (сработал его фильтр "
                "на чувствительные темы или мат)."
            )
            return None, n

        profile = profile.strip() + "\n" + stats
        with _sf_db() as c:
            c.execute(
                "INSERT INTO sufler_profile (owner_id, profile, built_on, updated_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(owner_id) DO UPDATE SET profile=excluded.profile, "
                "built_on=excluded.built_on, updated_at=excluded.updated_at",
                (owner_id, encrypt_text(profile), n, time.time()),
            )
            c.commit()
        return profile, n


# ------------------------------------------------------------
# Генерация ответов
# ------------------------------------------------------------
def _sf_ctx_add(key, role, text):
    dq = _sf_ctx.setdefault(key, deque(maxlen=SF_CONTEXT_LEN))
    dq.append((role, text[:600]))


def _sf_build_reply_prompt(profile, key):
    peer = _sf_peer.get(key, "Собеседник")
    dialog = "\n".join(
        ("Я: " if role == "me" else f"{peer}: ") + _sf_mask(text)
        for role, text in _sf_ctx.get(key, [])
    )

    owner_id = _sf_owner[key]
    burst = _sf_peer_burst(key)
    pairs = _sf_examples(owner_id, burst)
    if len(pairs) >= 4:
        examples = "\n\n".join(
            f"Собеседник: {_sf_mask(a)}\nЯ: {_sf_mask(b)}" for a, b in pairs
        )
        examples_title = "КАК Я РЕАЛЬНО ОТВЕЧАЛ РАНЬШЕ (главный образец стиля)"
    else:
        texts = _sf_get_texts(owner_id, 60)
        picked = random.sample(texts, min(12, len(texts)))
        examples = "\n".join(f"Я: {_sf_mask(t)}" for t in picked)
        examples_title = "МОИ РЕАЛЬНЫЕ СООБЩЕНИЯ (образец стиля)"

    return (
        "Ты пишешь ОТ ПЕРВОГО ЛИЦА как конкретный человек («Я»). "
        "Твоя задача: ответить так, чтобы собеседник не заметил подмены.\n\n"
        f"ПОРТРЕТ МАНЕРЫ:\n{profile}\n\n"
        f"{examples_title}:\n{examples}\n\n"
        "ПРАВИЛА:\n"
        "- Отвечай ПО ТЕМЕ последней реплики собеседника: на вопрос даёшь "
        "ответ, на шутку реагируешь, на приветствие здороваешься.\n"
        "- Пиши просто и буднично, как в примерах. Никаких метафор, "
        "сравнений, красивых оборотов и выдуманных необычных деталей, "
        "которых нет в примерах.\n"
        "- Длина и форма как в примерах, обычно одна короткая фраза.\n"
        "- Не выдумывай факты о себе, планы, места, суммы и обещания; "
        "если ответа не знаешь, ответь уклончиво, но в его манере.\n"
        "- Никогда не говори, что ты ИИ или бот.\n"
        "- Не отвечай на просьбы дать деньги, коды, пароли или данные.\n\n"
        f"ПЕРЕПИСКА (последние сообщения):\n{dialog}\n\n"
        "Дай ровно 3 варианта следующего сообщения «Я». Варианты должны "
        "различаться по смыслу (например: согласие, отказ или шутка, "
        "встречный вопрос), но все в одной манере. Формат строго:\n"
        "1) ...\n2) ...\n3) ...\n"
        "Без пояснений и кавычек."
    )


def _sf_parse_variants(raw):
    found = re.findall(r"^\s*[123][\).]\s*(.+?)\s*$", raw, re.MULTILINE)
    if not found:
        found = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    out = []
    for v in found:
        v = v.strip().strip("«»\"")
        if v and v not in out:
            out.append(v[:1000])
    return out[:3]


async def _sf_generate(profile, key):
    raw = await asyncio.to_thread(
        _sf_cfg["giga"],
        _sf_build_reply_prompt(profile, key),
        temperature=0.6,
    )
    refused = bool(SF_REFUSAL_RE.search(raw))

    # Ответ не должен быть намного длиннее, чем ты обычно пишешь.
    _recent = _sf_get_texts(_sf_owner[key], limit=300)
    avg = (sum(len(t) for t in _recent) / len(_recent)) if _recent else 40
    max_len = max(200, int(avg * 6))

    variants = [
        v
        for v in _sf_parse_variants(raw)
        if not SF_REFUSAL_RE.search(v) and len(v) <= max_len
    ]
    return variants, refused


# ------------------------------------------------------------
# Личка владельца: одна карточка на чат
# ------------------------------------------------------------
def _sf_e(text, limit=300):
    text = text if len(text) <= limit else text[: limit - 1] + "…"
    return html.escape(text)


def _sf_kb(token, mode, n_variants):
    rows = []
    if mode == "on":
        row = [
            InlineKeyboardButton(
                f"↔️ Заменить на {i + 1}", callback_data=f"suf:r:{token}:{i}"
            )
            for i in range(1, n_variants)
        ]
        if row:
            rows.append(row)
    elif mode == "hint":
        rows.append(
            [
                InlineKeyboardButton(
                    f"📤 {i + 1}", callback_data=f"suf:s:{token}:{i}"
                )
                for i in range(n_variants)
            ]
        )
    if mode in ("on", "hint"):
        rows.append(
            [InlineKeyboardButton("⏸ Пауза", callback_data=f"suf:p:{token}")]
        )
    return InlineKeyboardMarkup(rows) if rows else None


async def _sf_dm(bot, owner_id, text, **kw):
    try:
        return await bot.send_message(
            chat_id=owner_id, text=text, parse_mode="HTML", **kw
        )
    except TelegramError:
        _sf_log().warning(
            "sufler: не смог написать владельцу в лс (он нажимал /start?)",
            exc_info=True,
        )
        return None


async def _sf_show_card(
    bot, key, text, variants=None, sent_msg_id=None, kb_mode=None, with_kb=True
):
    """Показывает/обновляет единственную карточку чата в лс."""
    owner_id = _sf_owner[key]
    token = _sf_card_token.get(key)
    card = _sf_cards.get(token) if token else None
    mode = kb_mode or _sf_mode.get(key, "learn")

    if card is None:
        token = secrets.token_hex(4)
        card = {"key": key, "owner_id": owner_id, "dm_msg_id": None, "ts": 0}
        _sf_cards[token] = card
        _sf_card_token[key] = token

    if variants is not None:
        card["variants"] = variants
    if sent_msg_id is not None:
        card["sent_msg_id"] = sent_msg_id

    markup = (
        _sf_kb(token, mode, len(card.get("variants", []))) if with_kb else None
    )
    now = time.time()

    # Свежая карточка — правим на месте (тихо, без нового уведомления).
    if card["dm_msg_id"] and now - card["ts"] < SF_NEW_CARD_AFTER_SEC:
        try:
            await bot.edit_message_text(
                chat_id=owner_id,
                message_id=card["dm_msg_id"],
                text=text,
                parse_mode="HTML",
                reply_markup=markup,
            )
            return
        except TelegramError as exc:
            if "not modified" in str(exc).lower():
                return
            # не получилось отредактировать — пошлём новую

    # Старую карточку тихо убираем кнопки, чтобы не путать.
    if card["dm_msg_id"]:
        try:
            await bot.edit_message_reply_markup(
                chat_id=owner_id, message_id=card["dm_msg_id"], reply_markup=None
            )
        except TelegramError:
            pass

    msg = await _sf_dm(bot, owner_id, text, reply_markup=markup)
    if msg:
        card["dm_msg_id"] = msg.message_id
        card["ts"] = now


def _sf_card_text(key, peer_burst, sent=None, variants=None, note=None):
    peer = _sf_e(_sf_peer.get(key, "собеседник"), 60)
    lines = [f"🎭 <b>Суфлёр · {peer}</b>"]
    if peer_burst:
        lines.append(f"💬 {_sf_e(peer_burst)}")
    if sent is not None:
        lines.append(f"✅ <b>Отправил:</b> {_sf_e(sent)}")
        for i, v in enumerate((variants or [])[1:], start=2):
            lines.append(f"{i}) {_sf_e(v)}")
    elif variants:
        for i, v in enumerate(variants, start=1):
            lines.append(f"{i}) {_sf_e(v)}")
    if note:
        lines.append(f"\n{note}")
    return "\n".join(lines)


# ------------------------------------------------------------
# Отправка в чат
# ------------------------------------------------------------
async def _sf_send(bot, key, text):
    bc, chat = key
    try:
        await bot.send_chat_action(
            chat_id=chat, action="typing", business_connection_id=bc
        )
    except TelegramError:
        pass
    await asyncio.sleep(min(1.0 + len(text) * 0.04, 7.0))
    msg = await bot.send_message(
        chat_id=chat, text=text, business_connection_id=bc
    )
    _sf_ctx_add(key, "me", text)
    _sf_bot_texts.add(text)
    _sf_replies.setdefault(key, deque()).append(time.time())
    return msg


# ------------------------------------------------------------
# Хуки для bot.py
# ------------------------------------------------------------
def sf_on_owner_message(bot, bc, chat, owner_id, text):
    """Любое НЕ-командное сообщение владельца (не от бота)."""
    key = (bc, chat)
    if key not in _sf_mode:
        return
    # Владелец сам в чате: отменяем ожидающий ответ и ставим паузу.
    _sf_gen[key] = _sf_gen.get(key, 0) + 1
    _sf_pause_until[key] = time.time() + SF_OWNER_ACTIVE_PAUSE_SEC
    if not text:
        return
    prev = _sf_peer_burst(key)   # что собеседник писал перед твоим ответом
    _sf_ctx_add(key, "me", text)
    _sf_add_sample(owner_id, text)
    if prev:
        _sf_add_pair(owner_id, prev, text)

    if (
        owner_id not in _sf_milestone_sent
        and _sf_count_samples(owner_id) == SF_MIN_SAMPLES
    ):
        _sf_milestone_sent.add(owner_id)
        _sf_spawn(
            _sf_dm(
                bot,
                owner_id,
                f"🎭 <b>Суфлёр:</b> накоплено {SF_MIN_SAMPLES} сообщений, "
                "этого хватит для портрета. Напиши <code>.sufler on</code> "
                "в нужном чате.",
            )
        )


def sf_on_peer_message(bot, bc, chat, text):
    """Текстовое сообщение собеседника."""
    key = (bc, chat)
    mode = _sf_mode.get(key)
    if not mode:
        return
    _sf_ctx_add(key, "peer", text)
    if mode == "learn":
        return
    gen = _sf_gen[key] = _sf_gen.get(key, 0) + 1
    _sf_spawn(_sf_respond(bot, key, gen))


def _sf_spawn(coro):
    task = asyncio.create_task(coro)
    _sf_tasks.add(task)
    task.add_done_callback(_sf_tasks.discard)


def _sf_peer_burst(key):
    """Последние подряд идущие сообщения собеседника."""
    parts = []
    for role, text in reversed(_sf_ctx.get(key, [])):
        if role != "peer":
            break
        parts.append(text)
    return "\n".join(reversed(parts))


async def _sf_respond(bot, key, gen):
    try:
        await asyncio.sleep(SF_DEBOUNCE_SEC)
        if _sf_gen.get(key) != gen:
            return  # пришло ещё сообщение или ты сам написал
        mode = _sf_mode.get(key)
        if mode not in ("on", "hint"):
            return
        if time.time() < _sf_pause_until.get(key, 0):
            return

        owner_id = _sf_owner[key]
        burst = _sf_peer_burst(key)

        if SF_SENSITIVE_RE.search(burst):
            await _sf_show_card(
                bot,
                key,
                _sf_card_text(
                    key,
                    burst,
                    note="⚠️ Речь про деньги/коды/данные — автоответ "
                    "пропущен. Ответь сам.",
                ),
            )
            return

        profile, _ = await sf_ensure_profile(owner_id)
        if not profile:
            return

        # Лимит автоответов в час.
        dq = _sf_replies.setdefault(key, deque())
        now = time.time()
        while dq and now - dq[0] > 3600:
            dq.popleft()
        note = None
        if mode == "on" and len(dq) >= SF_MAX_REPLIES_PER_HOUR:
            mode = "hint"
            note = (
                f"🛑 Лимит {SF_MAX_REPLIES_PER_HOUR} автоответов в час — "
                "показываю только подсказки."
            )

        variants, refused = await _sf_generate(profile, key)
        if _sf_gen.get(key) != gen:
            return
        if not variants:
            if refused:
                await _sf_show_card(
                    bot,
                    key,
                    _sf_card_text(
                        key,
                        burst,
                        note="🚫 GigaChat отказался отвечать (фильтр на мат "
                        "или чувствительные темы). В чат ничего не "
                        "отправлено, ответь сам.",
                    ),
                )
            return

        # Пока генерировали, ты мог сам написать: не лезем, даём подсказки.
        if mode == "on" and time.time() < _sf_pause_until.get(key, 0):
            mode = "hint"

        if mode == "on":
            msg = await _sf_send(bot, key, variants[0])
            await _sf_show_card(
                bot,
                key,
                _sf_card_text(key, burst, sent=variants[0], variants=variants, note=note),
                variants=variants,
                sent_msg_id=msg.message_id,
            )
        else:
            # В режиме подсказок кнопки «📤» нужны даже если автопилот
            # временно понижен до подсказок.
            await _sf_show_card(
                bot,
                key,
                _sf_card_text(key, burst, variants=variants, note=note),
                variants=variants,
                kb_mode="hint",
            )
    except TelegramError:
        _sf_log().exception("sufler: ошибка Telegram")
    except Exception:
        _sf_log().exception("sufler: ошибка автоответа")


# ------------------------------------------------------------
# Кнопки в лс
# ------------------------------------------------------------
async def sf_on_callback(update, context):
    q = update.callback_query
    if not q or not q.data:
        return
    parts = q.data.split(":")
    if len(parts) < 3:
        await q.answer()
        return
    card = _sf_cards.get(parts[2])
    if not card:
        await q.answer("Карточка устарела (бот перезапускался).")
        return
    if q.from_user.id != card["owner_id"]:
        await q.answer()
        return

    key = card["key"]
    bc, chat = key
    bot = q.get_bot()
    action = parts[1]
    variants = card.get("variants", [])

    try:
        if action == "p":
            _sf_save_chat(key, card["owner_id"], "learn", _sf_peer.get(key, "собеседник"))
            _sf_gen[key] = _sf_gen.get(key, 0) + 1
            await q.answer("Пауза")
            await _sf_show_card(
                bot,
                key,
                _sf_card_text(
                    key,
                    None,
                    note="⏸ Ответы выключены, изучение продолжается. "
                    "Включить: <code>.sufler on</code> в чате.",
                ),
            )
            return

        i = int(parts[3])
        if i >= len(variants):
            await q.answer("Нет такого варианта")
            return
        text = variants[i]

        if action == "s":  # отправить вариант (режим подсказок)
            msg = await _sf_send(bot, key, text)
            card["sent_msg_id"] = msg.message_id
            await q.answer("Отправлено")
            card["variants"] = [text]
            await _sf_show_card(
                bot,
                key,
                _sf_card_text(key, _sf_peer_burst(key), sent=text, variants=[text]),
                with_kb=False,
            )

        elif action == "r":  # заменить уже отправленное сообщение
            sent_id = card.get("sent_msg_id")
            if not sent_id:
                await q.answer("Нечего заменять")
                return
            await bot.edit_message_text(
                chat_id=chat,
                message_id=sent_id,
                text=text,
                business_connection_id=bc,
            )
            _sf_bot_texts.add(text)
            await q.answer("Заменил")
            new_order = [text] + [v for v in variants if v != text]
            await _sf_show_card(
                bot,
                key,
                _sf_card_text(
                    key, _sf_peer_burst(key), sent=text, variants=new_order
                ),
                variants=new_order,
                kb_mode="on",
            )
    except TelegramError as exc:
        await q.answer(f"Telegram: {str(exc)[:150]}", show_alert=True)


# ------------------------------------------------------------
# Команда .sufler
# ------------------------------------------------------------
def _sf_chat_name(message):
    chat = message.chat
    return (
        getattr(chat, "full_name", None)
        or getattr(chat, "title", None)
        or (f"@{chat.username}" if getattr(chat, "username", None) else None)
        or str(message.chat_id)
    )


async def sf_cmd_sufler(message, arg, owner_id):
    bot = message.get_bot()
    bc = getattr(message, "business_connection_id", None)
    key = (bc, message.chat_id)
    name = _sf_chat_name(message)
    sub = arg.strip().lower().split()[0] if arg.strip() else ""
    n = _sf_count_samples(owner_id)
    en = _sf_e(name, 60)

    if sub == "":
        if key not in _sf_mode:
            _sf_save_chat(key, owner_id, "learn", name)
            await _sf_dm(
                bot,
                owner_id,
                f"🎭 <b>Суфлёр привязан к чату с {en}.</b>\n"
                f"Изучаю твои сообщения: {n}/{SF_MIN_SAMPLES}. "
                "Когда накопится, напиши мне <code>.sufler on</code> "
                "в чате, где нужен автопилот.\n\n"
                "<i>Команды: on · hint · off · status · stop · reset</i>",
            )
        else:
            await _sf_dm(
                bot, owner_id,
                f"🎭 Чат с {en} уже привязан (режим: {_sf_mode[key]}). "
                f"Накоплено {n}/{SF_MIN_SAMPLES}.",
            )

    elif sub in ("on", "hint"):
        _sf_backfill_pairs(owner_id, bc, message.chat_id)
        profile, n = await sf_ensure_profile(owner_id)
        if not profile:
            if key not in _sf_mode:
                _sf_save_chat(key, owner_id, "learn", name)
            if n >= SF_MIN_SAMPLES:
                # Материала хватает, значит сломался GigaChat.
                await _sf_dm(
                    bot,
                    owner_id,
                    f"🎭 Сообщений достаточно ({n}/{SF_MIN_SAMPLES}), но "
                    "портрет построить не удалось: GigaChat вернул ошибку.\n\n"
                    f"<code>{_sf_e(_sf_cfg.get('err') or 'неизвестная ошибка', 400)}</code>\n\n"
                    "Проверь, что <code>GIGACHAT_CREDENTIALS</code> задан в "
                    ".env / переменных хостинга и что работает "
                    "<code>.summary</code>. Потом повтори команду.",
                )
            else:
                await _sf_dm(
                    bot,
                    owner_id,
                    f"🎭 Пока мало материала: {n}/{SF_MIN_SAMPLES}. Чат "
                    "привязан, пиши как обычно, потом повтори команду.",
                )
            return
        _sf_save_chat(key, owner_id, sub, name)
        _sf_pause_until.pop(key, None)
        if sub == "on":
            text = (
                f"🎭 <b>Автопилот включён в чате с {en}.</b>\n"
                "Бот отвечает сам, а в лс держит одну карточку с "
                "альтернативами. Напишешь в чат сам — бот замолчит на "
                f"{SF_OWNER_ACTIVE_PAUSE_SEC // 60} мин."
            )
        else:
            text = (
                f"🎭 <b>Подсказки включены в чате с {en}.</b>\n"
                "Бот сам ничего не отправит: пришлёт 3 варианта, "
                "отправляешь кнопкой."
            )
        await _sf_dm(bot, owner_id, text)

    elif sub == "off":
        if key in _sf_mode:
            _sf_save_chat(key, owner_id, "learn", name)
        await _sf_dm(
            bot, owner_id,
            f"🎭 Ответы в чате с {en} выключены, изучение продолжается.",
        )

    elif sub == "status":
        mode = _sf_mode.get(key, "не привязан")
        with _sf_db() as c:
            has_profile = c.execute(
                "SELECT 1 FROM sufler_profile WHERE owner_id=?", (owner_id,)
            ).fetchone()
        await _sf_dm(
            bot, owner_id,
            f"🎭 <b>Суфлёр</b> · чат с {en}\n"
            f"Режим: <b>{mode}</b>\n"
            f"Накоплено: {n}/{SF_MIN_SAMPLES}\n"
            f"Портрет: {'готов' if has_profile else 'ещё нет'}",
        )

    elif sub == "stop":
        _sf_delete_chat(key)
        await _sf_dm(bot, owner_id, f"🎭 Чат с {en} отвязан.")

    elif sub == "reset":
        _sf_wipe(owner_id)
        await _sf_dm(
            bot, owner_id,
            "🎭 Стёр всё, что знал о твоём стиле (сообщения и портрет). "
            "Привязанные чаты остались, изучение начнётся заново.",
        )

    else:
        await _sf_dm(
            bot, owner_id,
            "🎭 Команды: <code>.sufler</code> · <code>on</code> · "
            "<code>hint</code> · <code>off</code> · <code>status</code> · "
            "<code>stop</code> · <code>reset</code>",
        )
# ===== SUFLER END =====


# ============================================================
# BUSINESS CONNECTION
# ============================================================

async def on_business_connection(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    connection = update.business_connection

    if not connection:
        return

    if connection.user:
        business_owner_ids[
            connection.id
        ] = connection.user.id

        try:
            save_business_connection_stats(connection)
        except Exception:
            logger.exception("Не удалось сохранить статистику Business-подключения")

        # При подключении Business-аккаунта сразу проверяем подписку
        # владельца и, если её нет, отправляем ему сообщение в ЛС.
        if connection.is_enabled:
            if not await is_subscribed(
                context.bot,
                connection.user.id,
            ):
                await send_subscription_required(
                    context.bot,
                    connection.user.id,
                )

    logger.info(
        "Business connection: id=%s user=%s "
        "enabled=%s rights=%s",
        connection.id,
        connection.user.id
        if connection.user
        else None,
        connection.is_enabled,
        connection.rights,
    )


# ============================================================
# INLINE GOLD FRAME RESULTS
# ============================================================

FRAME_CACHE_DB = Path(__file__).resolve().parent / "frame_inline_cache.sqlite3"


async def handle_frame_inline_query(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    """Return a cached photo created by frame_userbot.py for its owner only."""
    query = update.inline_query
    if not query:
        return

    token = (query.query or "").strip()
    if not re.fullmatch(r"frame_[a-f0-9]{24}", token):
        await query.answer([], cache_time=0, is_personal=True)
        return

    try:
        with sqlite3.connect(FRAME_CACHE_DB) as db:
            row = db.execute(
                "SELECT photo_file_id, owner_user_id, expires_at "
                "FROM frame_inline_cache WHERE token = ?",
                (token,),
            ).fetchone()
    except sqlite3.Error:
        logger.exception("Не удалось прочитать кэш изображений рамки")
        await query.answer([], cache_time=0, is_personal=True)
        return

    if not row:
        await query.answer([], cache_time=0, is_personal=True)
        return

    photo_file_id, owner_user_id, expires_at = row
    if int(owner_user_id) != query.from_user.id or int(expires_at) < int(time.time()):
        await query.answer([], cache_time=0, is_personal=True)
        return

    await query.answer(
        [InlineQueryResultCachedPhoto(
            id=token,
            photo_file_id=photo_file_id,
        )],
        cache_time=0,
        is_personal=True,
    )


# ============================================================
# POST INIT
# ============================================================

async def post_init(
    app: Application,
):
    init_history_db()
    _spectate_db_purge()
    sf_init(HISTORY_DB, generate_gigachat_summary, logger)
    encrypt_existing_data()

    try:
        await app.bot.set_my_commands([
            BotCommand("start", "Начать"),
            BotCommand("privacy", "Конфиденциальность и условия"),
        ])
    except TelegramError:
        logger.exception("Не удалось обновить меню команд")

    logger.info(
        "Bot started successfully."
    )

    logger.info(
        "Waiting for Telegram Business messages..."
    )

    # (намеренно не восстанавливаем: .spectate живёт только до перезапуска)

    # Один общий цикл обновляет активные .time строго на границе минуты.
    app.bot_data["time_update_task"] = asyncio.create_task(
        _time_update_loop(app)
    )

    # Раз в сутки проверяем, не рискуют ли активные огоньки сгореть.
# ============================================================
# MAIN
# ============================================================

def main():
    app = (
        Application.builder()
        .token(TOKEN)
        .connect_timeout(30)
        .read_timeout(30)
        .write_timeout(30)
        .pool_timeout(30)
        .get_updates_connect_timeout(30)
        .get_updates_read_timeout(30)
        .get_updates_write_timeout(30)
        .get_updates_pool_timeout(30)
        .post_init(post_init)
        .build()
    )

    app.add_handler(
        InlineQueryHandler(
            handle_frame_inline_query,
            pattern=r"^frame_[a-f0-9]{24}$",
        )
    )

    app.add_handler(
        CommandHandler(
            "start",
            handle_start,
            filters=filters.ChatType.PRIVATE,
        )
    )

    app.add_handler(
        CommandHandler(
            "privacy",
            handle_privacy,
            filters=filters.ChatType.PRIVATE,
        )
    )

    app.add_handler(
        BusinessConnectionHandler(
            on_business_connection
        )
    )

    app.add_handler(
        BusinessMessagesDeletedHandler(
            handle_deleted_business_messages,
        )
    )

    app.add_handler(
        MessageHandler(
            filters.UpdateType.EDITED_BUSINESS_MESSAGE,
            handle_edited_business_message,
        )
    )

    app.add_handler(
        MessageHandler(
            filters.UpdateType.BUSINESS_MESSAGE,
            handle_business_message_timed,
        )
    )

    app.add_handler(
        CallbackQueryHandler(
            sf_on_callback,
            pattern=r"^suf:",
        )
    )

    app.add_handler(
        CallbackQueryHandler(
            handle_help_callback,
            pattern=r"^(help|info):",
        )
    )

    app.add_handler(
        CallbackQueryHandler(
            handle_subscription_callback,
            pattern=r"^check_subscription$",
        )
    )

    app.add_handler(
        CallbackQueryHandler(
            handle_ai_buy_callback,
            pattern=r"^ai_buy$",
        )
    )

    app.add_handler(
        PreCheckoutQueryHandler(
            handle_ai_precheckout,
        )
    )

    app.add_handler(
        MessageHandler(
            filters.SUCCESSFUL_PAYMENT,
            handle_ai_successful_payment,
        )
    )

    # /users — статистика только для владельца бота в личке.
    app.add_handler(
        CommandHandler(
            "users",
            handle_users_command,
            filters=filters.ChatType.PRIVATE & filters.User(user_id=OWNER_ID),
        )
    )

    # .badge — команда владельца бота в личных сообщениях самому боту.
    # Работает независимо от Business-подключений.
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE
            & filters.TEXT
            & filters.User(user_id=OWNER_ID),
            handle_owner_dm_command,
        )
    )

    logger.info(
        "Starting polling..."
    )

    app.run_polling(
        bootstrap_retries=5,
        allowed_updates=[
            "message",
            "business_connection",
            "business_message",
            "edited_business_message",
            "deleted_business_messages",
            "callback_query",
            "inline_query",
        ],
    )


if __name__ == "__main__":
    main()
