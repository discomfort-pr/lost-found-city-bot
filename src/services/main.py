
import asyncio

from aiogram import Bot, Dispatcher
from dotenv import load_dotenv
import os

from db.repository import Database
from handlers.handlers import router


load_dotenv()


async def main():
    token = os.getenv("BOT_TOKEN")

    if not token:
        raise RuntimeError(
            "Не указан BOT_TOKEN в файле .env"
        )

    bot = Bot(token=token)
    dp = Dispatcher()

    db = Database()

    try:
        await db.connect()

        # Передаём объект базы данных обработчикам.
        dp["db"] = db

        # Подключаем обработчики.
        dp.include_router(router)

        print("Telegram-бот запущен.")

        await dp.start_polling(bot)

    finally:
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())