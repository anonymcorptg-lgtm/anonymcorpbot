#!/usr/bin/env python3
"""
Применяет ускоряющие правки к bot.py.
Запуск:  python patch_bot.py bot.py
Создаёт резервную копию bot.py.bak, правит bot.py на месте.
Каждая правка проверяется: если кусок кода не найден ровно один раз — скрипт
остановится и ничего не запишет.
"""
import re
import shutil
import sys

path = sys.argv[1] if len(sys.argv) > 1 else "bot.py"
src = open(path, encoding="utf-8").read()
orig = src


def replace_once(old, new, label):
    global src
    n = src.count(old)
    if n != 1:
        sys.exit(f"[ОШИБКА] «{label}»: найдено {n} совпадений вместо 1. Файл не изменён.")
    src = src.replace(old, new)
    print(f"[ok] {label}")


# 1. Кэш проверки подписки ---------------------------------------------------
replace_once(
    'async def is_subscribed(bot, user_id):\n'
    '    """Проверяет, состоит ли пользователь в обязательном канале."""\n',
    '_SUB_CACHE = {}\n'
    '_SUB_CACHE_TTL = 600  # положительный результат помним 10 минут\n'
    '\n'
    '\n'
    'async def is_subscribed(bot, user_id):\n'
    '    """Подписка с кэшем: не ходим в Telegram на каждую команду."""\n'
    '    ts = _SUB_CACHE.get(user_id)\n'
    '    if ts and time.time() - ts < _SUB_CACHE_TTL:\n'
    '        return True\n'
    '    ok = await _is_subscribed_uncached(bot, user_id)\n'
    '    if ok:\n'
    '        _SUB_CACHE[user_id] = time.time()\n'
    '    else:\n'
    '        _SUB_CACHE.pop(user_id, None)\n'
    '    return ok\n'
    '\n'
    '\n'
    'async def _is_subscribed_uncached(bot, user_id):\n'
    '    """Проверяет, состоит ли пользователь в обязательном канале."""\n',
    "кэш подписки",
)

# 2. Маленький аватар + кэш + замеры в карточке .help ------------------------
replace_once(
    'async def _help_build_card(bot, user):\n'
    '    """Карточка для .help; при любой ошибке возвращает None (уйдёт старый баннер)."""\n'
    '    avatar = None\n'
    '    try:\n'
    '        avatar = await _download_profile_photo(bot, user.id)\n'
    '    except Exception:\n'
    '        logger.warning("HELP: не удалось скачать аватар %s", user.id, exc_info=True)\n',

    '_AVATAR_CACHE = {}  # user_id -> (file_unique_id, bytes)\n'
    '\n'
    '\n'
    'async def _download_profile_photo_small(bot, user_id, min_side=300):\n'
    '    """Маленький аватар (карточке нужно ~236 px) с кэшем по file_unique_id."""\n'
    '    photos = await bot.get_user_profile_photos(user_id=user_id, limit=1)\n'
    '    if not photos or not photos.photos or not photos.photos[0]:\n'
    '        return None\n'
    '    sizes = photos.photos[0]\n'
    '    photo = next(\n'
    '        (p for p in sorted(sizes, key=lambda p: p.width) if p.width >= min_side),\n'
    '        sizes[-1],\n'
    '    )\n'
    '    cached = _AVATAR_CACHE.get(user_id)\n'
    '    if cached and cached[0] == photo.file_unique_id:\n'
    '        return cached[1]\n'
    '    tg_file = await bot.get_file(photo.file_id)\n'
    '    data = bytes(await tg_file.download_as_bytearray())\n'
    '    _AVATAR_CACHE[user_id] = (photo.file_unique_id, data)\n'
    '    return data\n'
    '\n'
    '\n'
    'async def _help_build_card(bot, user):\n'
    '    """Обёртка с замером общего времени сборки карточки."""\n'
    '    t0 = time.monotonic()\n'
    '    try:\n'
    '        return await _help_build_card_inner(bot, user)\n'
    '    finally:\n'
    '        logger.info("HELP-STEPS card_total=%.1fs user=%s", time.monotonic() - t0, user.id)\n'
    '\n'
    '\n'
    'async def _help_build_card_inner(bot, user):\n'
    '    """Карточка для .help; при любой ошибке возвращает None (уйдёт старый баннер)."""\n'
    '    avatar = None\n'
    '    t_av = time.monotonic()\n'
    '    try:\n'
    '        avatar = await asyncio.wait_for(\n'
    '            _download_profile_photo_small(bot, user.id), timeout=10\n'
    '        )\n'
    '    except Exception:\n'
    '        logger.warning("HELP: не удалось скачать аватар %s", user.id, exc_info=True)\n'
    '    logger.info("HELP-STEPS avatar=%.1fs user=%s", time.monotonic() - t_av, user.id)\n',
    "маленький аватар + кэш + замеры",
)

# 3. Удаление команды — в фоне -----------------------------------------------
pattern = re.compile(
    r'(    # =+\n    # DELETE COMMAND MESSAGE\n    # =+\n\n)'
    r'    try:\n.*?'
    r'"Не удалось удалить сообщение с командой\.",\s*exc_info=True,\s*\)\n',
    re.S,
)
m = list(pattern.finditer(src))
if len(m) != 1:
    sys.exit(f"[ОШИБКА] «удаление команды»: найдено {len(m)} совпадений. Файл не изменён.")
new_block = (
    m[0].group(1)
    + '    async def _delete_cmd():\n'
    '        try:\n'
    '            if hasattr(bot, "delete_business_messages"):\n'
    '                await bot.delete_business_messages(\n'
    '                    business_connection_id=bc_id,\n'
    '                    message_ids=[message.message_id],\n'
    '                )\n'
    '            else:\n'
    '                await bot.delete_message(\n'
    '                    chat_id=message.chat_id,\n'
    '                    message_id=message.message_id,\n'
    '                    business_connection_id=bc_id,\n'
    '                )\n'
    '        except Exception:\n'
    '            logger.warning("Не удалось удалить сообщение с командой.", exc_info=True)\n'
    '\n'
    '    # В фоне: не ждём ответа Telegram перед выполнением команды.\n'
    '    _sf_spawn(_delete_cmd())\n'
)
src = src[: m[0].start()] + new_block + src[m[0].end():]
print("[ok] удаление команды в фоне")

# 4. SQLite-запись активности — не в event loop -------------------------------
replace_once(
    "            record_bot_user_activity(bc_id, owner_id, message.chat_id)",
    "            await asyncio.to_thread(\n"
    "                record_bot_user_activity, bc_id, owner_id, message.chat_id\n"
    "            )",
    "запись активности через to_thread",
)

# 5. Параллельная обработка апдейтов ------------------------------------------
replace_once(
    "        .token(TOKEN)\n        .connect_timeout(30)",
    "        .token(TOKEN)\n        .concurrent_updates(True)\n        .connect_timeout(30)",
    "concurrent_updates",
)

if src == orig:
    sys.exit("Нечего менять.")
compile(src, path, "exec")  # проверка синтаксиса до записи
shutil.copyfile(path, path + ".bak")
open(path, "w", encoding="utf-8").write(src)
print(f"\nГотово. Резервная копия: {path}.bak")
