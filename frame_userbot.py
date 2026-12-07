"""User-account listener: reply 'юз бота' to render the replied message as a framed image."""
from __future__ import annotations

import asyncio
import io
import logging
import os
import secrets
import sqlite3
import time
from pathlib import Path

import requests
from dotenv import load_dotenv
from telethon import TelegramClient, events

from frame_art import render_message_frame

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
BOT_USERNAME = os.getenv("BOT_USERNAME", "").strip().lstrip("@")
FRAME_STORAGE_CHAT_ID = os.getenv("FRAME_STORAGE_CHAT_ID", "").strip()
API_ID = os.getenv("TELEGRAM_API_ID", "").strip()
API_HASH = os.getenv("TELEGRAM_API_HASH", "").strip()
SESSION_NAME = os.getenv("TELEGRAM_SESSION_NAME", "frame_user_session").strip()
CACHE_DB = BASE_DIR / "frame_inline_cache.sqlite3"
INLINE_TIMEOUT = 15
STORAGE_TIMEOUT = 30

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("frame-userbot")


def validate_config():
    missing = [name for name, value in {
        "BOT_TOKEN": BOT_TOKEN,
        "TELEGRAM_API_ID": API_ID,
        "TELEGRAM_API_HASH": API_HASH,
    }.items() if not value]
    if missing:
        raise RuntimeError("Заполни в .env параметры: " + ", ".join(missing))


def init_cache():
    with sqlite3.connect(CACHE_DB) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS frame_inline_cache (
            token TEXT PRIMARY KEY,
            photo_file_id TEXT NOT NULL,
            owner_user_id INTEGER NOT NULL,
            expires_at INTEGER NOT NULL
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS idx_frame_expiry ON frame_inline_cache(expires_at)")


def save_cache(token: str, file_id: str, owner_id: int):
    now = int(time.time())
    with sqlite3.connect(CACHE_DB) as db:
        db.execute("DELETE FROM frame_inline_cache WHERE expires_at < ?", (now,))
        db.execute(
            "INSERT OR REPLACE INTO frame_inline_cache(token, photo_file_id, owner_user_id, expires_at) VALUES (?, ?, ?, ?)",
            (token, file_id, owner_id, now + 600),
        )


def upload_to_storage(image_bytes: bytes) -> str:
    if not FRAME_STORAGE_CHAT_ID:
        raise RuntimeError("FRAME_STORAGE_CHAT_ID не задан")
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
    response = requests.post(
        url,
        data={"chat_id": FRAME_STORAGE_CHAT_ID},
        files={"photo": ("framed_message.png", image_bytes, "image/png")},
        timeout=STORAGE_TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError("Telegram не принял изображение в хранилище: " + str(payload))
    photos = payload.get("result", {}).get("photo") or []
    if not photos:
        raise RuntimeError("Telegram не вернул file_id фотографии")
    return photos[-1]["file_id"]


def message_text(message) -> str:
    text = (getattr(message, "message", None) or "").strip()
    if text:
        return text
    media = getattr(message, "media", None)
    if media:
        if getattr(media, "photo", None):
            return "[Фотография]"
        document = getattr(media, "document", None)
        if document:
            mime = getattr(document, "mime_type", "") or ""
            if mime.startswith("video/"):
                return "[Видео]"
            if mime.startswith("audio/"):
                return "[Аудио]"
            return "[Файл или стикер]"
        return "[Медиа-сообщение]"
    return "[Сообщение без текста]"


async def avatar_for(client: TelegramClient, sender) -> bytes | None:
    if not sender:
        return None
    buffer = io.BytesIO()
    try:
        await client.download_profile_photo(sender, file=buffer)
        data = buffer.getvalue()
        return data or None
    except Exception:
        log.info("У автора нет доступной аватарки")
        return None


async def send_direct_reply(client: TelegramClient, event, image_bytes: bytes):
    """Guaranteed fallback: send the finished PNG directly as a reply from the user account."""
    stream = io.BytesIO(image_bytes)
    stream.name = "framed_message.png"
    return await client.send_file(
        event.chat_id,
        stream,
        force_document=False,
        reply_to=event.message.reply_to_msg_id,
    )


async def send_via_inline(client: TelegramClient, event, original, image_bytes: bytes, me_id: int) -> bool:
    """Try the requested inline-bot route. Return False instead of hanging forever."""
    if not BOT_USERNAME or not FRAME_STORAGE_CHAT_ID:
        log.warning("Inline route skipped: BOT_USERNAME or FRAME_STORAGE_CHAT_ID is empty")
        return False

    try:
        log.info("[1/3] Загружаю PNG в storage...")
        file_id = await asyncio.wait_for(
            asyncio.to_thread(upload_to_storage, image_bytes),
            timeout=STORAGE_TIMEOUT + 5,
        )
        token = "frame_" + secrets.token_hex(12)
        save_cache(token, file_id, me_id)

        log.info("[2/3] Запрашиваю inline-результат у @%s...", BOT_USERNAME)
        results = await asyncio.wait_for(
            client.inline_query(BOT_USERNAME, token),
            timeout=INLINE_TIMEOUT,
        )
        if not results:
            raise RuntimeError("inline-бот вернул 0 результатов")

        log.info("[3/3] Вставляю inline-результат ответом на %s...", original.id)
        await asyncio.wait_for(
            results[0].click(entity=event.chat_id, reply_to=original.id),
            timeout=INLINE_TIMEOUT,
        )
        return True
    except Exception:
        log.exception("Inline-маршрут не сработал; переключаюсь на прямую отправку")
        return False


async def main():
    validate_config()
    init_cache()
    client = TelegramClient(str(BASE_DIR / SESSION_NAME), int(API_ID), API_HASH)
    await client.start()
    me = await client.get_me()
    log.info(
        "Авторизован как %s (id=%s). Ожидаю Reply-команду «юз бота».",
        getattr(me, "username", None) or me.first_name,
        me.id,
    )

    @client.on(events.NewMessage(outgoing=True))
    async def on_outgoing_message(event):
        if (event.raw_text or "").strip().casefold() != "юз бота":
            return
        if not event.is_group:
            return
        if not event.message.reply_to_msg_id:
            await event.reply("Ответь командой «юз бота» на сообщение, которое нужно поместить в рамку.")
            return

        original = await event.get_reply_message()
        if not original:
            await event.reply("Не удалось получить исходное сообщение. Попробуй ещё раз.")
            return

        try:
            log.info("Получил команду: chat=%s command=%s original=%s", event.chat_id, event.id, original.id)
            sender = await original.get_sender()
            sender_name = (
                " ".join(filter(None, [getattr(sender, "first_name", None), getattr(sender, "last_name", None)]))
                or getattr(sender, "username", None)
                or "Пользователь"
            ) if sender else "Пользователь"
            avatar = await avatar_for(client, sender)
            original_date = getattr(original, "date", None)
            time_text = original_date.astimezone().strftime("%H:%M") if original_date else ""
            image_bytes = render_message_frame(sender_name, message_text(original), time_text, avatar)
            log.info("PNG готов: %d байт", len(image_bytes))

            sent = await send_via_inline(client, event, original, image_bytes, me.id)
            if sent:
                log.info("Готово: изображение отправлено через inline-бота")
            else:
                log.info("Отправляю изображение напрямую reply_to=%s", original.id)
                await send_direct_reply(client, event, image_bytes)
                log.info("Готово: изображение отправлено напрямую")

            try:
                await event.delete()
            except Exception:
                log.info("Не удалось удалить текст команды; оставляю его в чате.")
        except Exception as exc:
            log.exception("Ошибка создания рамки")
            try:
                await event.reply(f"Не получилось создать рамку: {str(exc)[:250]}")
            except Exception:
                pass

    await client.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())
