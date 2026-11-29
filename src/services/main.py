import asyncio
import logging
import os
import sys
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommandScopeAllPrivateChats, MenuButtonCommands
from dotenv import load_dotenv

if __package__ != "src.services":
    # При запуске файла напрямую Python добавляет в путь только src/services.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.db.repository import init_db
from src.handlers.handlers import register_handlers
from src.keyboards.main_menu import BOT_COMMANDS


async def main() -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO)
    await init_db()

    dispatcher = Dispatcher(public_channel_id=os.getenv("PUBLIC_CHANNEL_ID"))
    register_handlers(dispatcher)
    async with Bot(token=os.getenv("BOT_TOKEN", "PUT_YOUR_TOKEN_HERE")) as bot:
        await bot.set_my_commands(BOT_COMMANDS, scope=BotCommandScopeAllPrivateChats())
        await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
        await dispatcher.start_polling(bot, close_bot_session=False)


if __name__ == "__main__":
    asyncio.run(main())
