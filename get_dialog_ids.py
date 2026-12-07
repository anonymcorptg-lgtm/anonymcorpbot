"""Print Telegram dialog IDs so the private frame-storage channel ID can be copied."""
import asyncio
import os
from pathlib import Path
from dotenv import load_dotenv
from telethon import TelegramClient

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / '.env')

async def main():
    api_id = os.getenv('TELEGRAM_API_ID', '').strip()
    api_hash = os.getenv('TELEGRAM_API_HASH', '').strip()
    if not api_id or not api_hash:
        raise SystemExit('Сначала заполни TELEGRAM_API_ID и TELEGRAM_API_HASH в .env')
    client = TelegramClient(str(BASE_DIR / os.getenv('TELEGRAM_SESSION_NAME', 'frame_user_session')), int(api_id), api_hash)
    await client.start()
    async for dialog in client.iter_dialogs():
        if dialog.is_channel:
            print(f'{dialog.name}\t{dialog.id}\tusername={getattr(dialog.entity, "username", None)}')
    await client.disconnect()

if __name__ == '__main__':
    asyncio.run(main())
