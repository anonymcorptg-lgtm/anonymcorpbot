#!/usr/bin/env python3
"""
Добавляет в бота команду /users (статистика для владельца, только в лс).

Использование:
    python patch_users.py            # патчит bot.py рядом со скриптом
    python patch_users.py путь/к/файлу.py

Перед правкой создаётся резервная копия <файл>.bak
"""
import shutil
import sys
from pathlib import Path

path = Path(sys.argv[1] if len(sys.argv) > 1 else "bot.py")
src = path.read_text(encoding="utf-8")

if "async def handle_users(" in src:
    print("Уже пропатчено: handle_users найден в файле.")
    sys.exit(0)

shutil.copyfile(path, str(path) + ".bak")


def replace_once(text, old, new, label):
    if text.count(old) != 1:
        print(f"ОШИБКА: якорь «{label}» найден {text.count(old)} раз (нужно 1). "
              "Файл не изменён.")
        sys.exit(1)
    return text.replace(old, new)


# ------------------------------------------------------------------
# 1. Блок статистики + хендлер /users
# ------------------------------------------------------------------
STATS_BLOCK = r'''# ============================================================
# STATS (/users — статистика для владельца бота)
# ============================================================

def init_stats_tables():
    with sqlite3.connect(STREAK_DB) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS bot_connections (
                business_connection_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                username TEXT,
                full_name TEXT,
                is_enabled INTEGER NOT NULL DEFAULT 1,
                first_seen REAL NOT NULL,
                updated_at REAL NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS bot_chats (
                business_connection_id TEXT NOT NULL,
                chat_id INTEGER NOT NULL,
                first_seen REAL NOT NULL,
                last_seen REAL NOT NULL,
                msg_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (business_connection_id, chat_id)
            )
        """)
        conn.commit()


def stats_save_connection(connection):
    """Сохраняет/обновляет Business-подключение (владельца аккаунта)."""
    user = getattr(connection, "user", None)
    if not user:
        return
    now = time.time()
    try:
        with sqlite3.connect(STREAK_DB) as conn:
            conn.execute(
                """
                INSERT INTO bot_connections
                    (business_connection_id, user_id, username, full_name,
                     is_enabled, first_seen, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(business_connection_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    username = excluded.username,
                    full_name = excluded.full_name,
                    is_enabled = excluded.is_enabled,
                    updated_at = excluded.updated_at
                """,
                (
                    connection.id,
                    user.id,
                    encrypt_text(user.username or ""),
                    encrypt_text(user.full_name or ""),
                    1 if getattr(connection, "is_enabled", True) else 0,
                    now,
                    now,
                ),
            )
            conn.commit()
    except Exception:
        logger.exception("STATS: не удалось сохранить подключение")


def stats_record_chat(bc_id, chat_id):
    """Отмечает, что бот видит этот чат (+1 сообщение)."""
    if not bc_id or chat_id is None:
        return
    now = time.time()
    try:
        with sqlite3.connect(STREAK_DB) as conn:
            conn.execute(
                """
                INSERT INTO bot_chats
                    (business_connection_id, chat_id, first_seen, last_seen, msg_count)
                VALUES (?, ?, ?, ?, 1)
                ON CONFLICT(business_connection_id, chat_id) DO UPDATE SET
                    last_seen = excluded.last_seen,
                    msg_count = msg_count + 1
                """,
                (bc_id, chat_id, now, now),
            )
            conn.commit()
    except Exception:
        logger.exception("STATS: не удалось записать чат")


def _stats_dt(ts):
    if not ts:
        return "—"
    return datetime.fromtimestamp(float(ts), AI_USAGE_TIMEZONE).strftime("%d.%m %H:%M")


async def handle_users(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/users — статистика бота (только владелец, только лс)."""
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user

    if not message or not chat or chat.type != "private":
        return
    if not user or user.id != OWNER_ID:
        return

    bot = context.bot

    # Подключения, которые бот видел в чатах, но не успел сохранить
    # (например, подключены до этого обновления) — добираем через API.
    try:
        with sqlite3.connect(STREAK_DB) as conn:
            known = {
                r[0] for r in conn.execute(
                    "SELECT business_connection_id FROM bot_connections"
                )
            }
            seen = [
                r[0] for r in conn.execute(
                    "SELECT DISTINCT business_connection_id FROM bot_chats"
                )
            ]
    except Exception:
        logger.exception("STATS: не удалось прочитать таблицы")
        await message.reply_text("⚠️ Не удалось прочитать статистику.")
        return

    for bc_id in seen:
        if bc_id in known:
            continue
        try:
            connection = await bot.get_business_connection(bc_id)
            stats_save_connection(connection)
        except TelegramError:
            logger.warning("STATS: не удалось получить подключение %s", bc_id)

    now = time.time()
    day_ago, week_ago = now - 86400, now - 7 * 86400

    with sqlite3.connect(STREAK_DB) as conn:
        rows = conn.execute(
            """
            SELECT c.user_id, c.username, c.full_name, c.is_enabled,
                   COUNT(ch.chat_id),
                   COALESCE(SUM(ch.msg_count), 0),
                   COALESCE(MAX(ch.last_seen), 0),
                   COALESCE(SUM(CASE WHEN ch.last_seen >= ? THEN 1 ELSE 0 END), 0)
            FROM bot_connections c
            LEFT JOIN bot_chats ch
                   ON ch.business_connection_id = c.business_connection_id
            GROUP BY c.business_connection_id
            ORDER BY 7 DESC
            """,
            (day_ago,),
        ).fetchall()

        chats_total = conn.execute("SELECT COUNT(*) FROM bot_chats").fetchone()[0]
        chats_day = conn.execute(
            "SELECT COUNT(*) FROM bot_chats WHERE last_seen >= ?", (day_ago,)
        ).fetchone()[0]
        chats_week = conn.execute(
            "SELECT COUNT(*) FROM bot_chats WHERE last_seen >= ?", (week_ago,)
        ).fetchone()[0]
        msgs_total = conn.execute(
            "SELECT COALESCE(SUM(msg_count), 0) FROM bot_chats"
        ).fetchone()[0]
        streaks_active = conn.execute(
            "SELECT COUNT(*) FROM streaks WHERE stopped_at IS NULL"
        ).fetchone()[0]

    try:
        with RUNTIME_DB as rconn:
            premium_active = rconn.execute(
                "SELECT COUNT(*) FROM ai_subscriptions WHERE expires_at > ?",
                (now,),
            ).fetchone()[0]
    except Exception:
        premium_active = 0

    unique_users = len({r[0] for r in rows})
    enabled_users = len({r[0] for r in rows if r[3]})
    active_day_users = len({r[0] for r in rows if r[7] > 0})

    try:
        sufler_chats = len(_sf_mode)
    except NameError:
        sufler_chats = 0

    header = [
        "📊 <b>Статистика бота</b>",
        "",
        "<b>Business-подключения</b>",
        f"👥 Подключили бота: <b>{unique_users}</b>",
        f"✅ Подключение активно: <b>{enabled_users}</b>",
        f"🔌 Отключили: <b>{unique_users - enabled_users}</b>",
        f"🟢 Были активны за 24 ч: <b>{active_day_users}</b>",
        "",
        "<b>Чаты</b>",
        f"💬 Всего чатов (с сообщениями): <b>{chats_total}</b>",
        f"🕐 Активны за 24 ч: <b>{chats_day}</b>",
        f"📅 Активны за 7 дней: <b>{chats_week}</b>",
        f"✉️ Сообщений обработано: <b>{msgs_total}</b>",
        "",
        "<b>Функции</b>",
        f"⭐ Активных AI Premium: <b>{premium_active}</b>",
        f"👁 Активных слежек .spectate: <b>{len(spectate_meta)}</b>",
        f"🔥 Активных огоньков: <b>{streaks_active}</b>",
        f"🎭 Чатов с суфлёром: <b>{sufler_chats}</b>",
        "",
        "<i>Учёт ведётся с момента обновления бота: старые чаты "
        "появятся после первого нового сообщения в них.</i>",
    ]

    lines = ["", "<b>Пользователи</b> (по активности):"]
    if not rows:
        lines.append("пока никого нет.")
    for i, (uid, uname, fname, enabled, n_chats, n_msgs, last_seen, _d) in enumerate(rows, 1):
        uname = (decrypt_text(uname) or "").strip() if uname else ""
        fname = (decrypt_text(fname) or "").strip() if fname else ""
        label = f"@{uname}" if uname else (fname or "без username")
        status = "✅" if enabled else "🔌"
        lines.append(
            f"{i}. {status} {html.escape(label)} · <code>{uid}</code>\n"
            f"    чатов: {n_chats} · сообщений: {n_msgs} · "
            f"последняя активность: {_stats_dt(last_seen)}"
        )

    text = "\n".join(header + lines)

    for start in range(0, len(text), 3900):
        await message.reply_text(text[start:start + 3900], parse_mode="HTML")


'''

ANCHOR_1 = "# Выданные владельцем временные Premium-доступы живут только до перезапуска.\n"
src = replace_once(src, ANCHOR_1, STATS_BLOCK + ANCHOR_1, "блок TEMP_PREMIUM_USERS")

# ------------------------------------------------------------------
# 2. Создание таблиц при старте
# ------------------------------------------------------------------
src = replace_once(
    src,
    "    init_badges_table()\n    load_badges_into_memory()\n",
    "    init_badges_table()\n    load_badges_into_memory()\n    init_stats_tables()\n",
    "init_badges_table() в init_history_db",
)

# ------------------------------------------------------------------
# 3. Сохраняем подключение при business_connection
# ------------------------------------------------------------------
src = replace_once(
    src,
    "    if connection.user:\n"
    "        business_owner_ids[\n"
    "            connection.id\n"
    "        ] = connection.user.id\n",
    "    stats_save_connection(connection)\n\n"
    "    if connection.user:\n"
    "        business_owner_ids[\n"
    "            connection.id\n"
    "        ] = connection.user.id\n",
    "on_business_connection",
)

# ------------------------------------------------------------------
# 4. Считаем чаты в handle_business_message
# ------------------------------------------------------------------
src = replace_once(
    src,
    "    sender = message.from_user\n"
    "    bot = message.get_bot()\n\n"
    "    if not text.startswith(\".\"):\n"
    "        try:\n"
    "            save_chat_message(\n",
    "    sender = message.from_user\n"
    "    bot = message.get_bot()\n\n"
    "    stats_record_chat(bc_id, message.chat_id)\n\n"
    "    if not text.startswith(\".\"):\n"
    "        try:\n"
    "            save_chat_message(\n",
    "handle_business_message",
)

# ------------------------------------------------------------------
# 5. Регистрация хендлера /users в main()
# ------------------------------------------------------------------
PRIVACY_HANDLER = (
    "    app.add_handler(\n"
    "        CommandHandler(\n"
    "            \"privacy\",\n"
    "            handle_privacy,\n"
    "            filters=filters.ChatType.PRIVATE,\n"
    "        )\n"
    "    )\n"
)
src = replace_once(
    src,
    PRIVACY_HANDLER,
    PRIVACY_HANDLER
    + "\n"
    "    # /users — статистика, только владелец и только в лс.\n"
    "    app.add_handler(\n"
    "        CommandHandler(\n"
    "            \"users\",\n"
    "            handle_users,\n"
    "            filters=filters.ChatType.PRIVATE & filters.User(user_id=OWNER_ID),\n"
    "        )\n"
    "    )\n",
    "регистрация /privacy",
)

path.write_text(src, encoding="utf-8")
print(f"Готово: /users добавлена в {path} (резервная копия: {path}.bak)")
