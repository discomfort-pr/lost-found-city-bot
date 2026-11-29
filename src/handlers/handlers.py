from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from keyboards.main_menu import get_main_menu


router = Router()


@router.message(Command("start"))
async def start_handler(message: Message, db):
    """Начало работы с ботом."""

    user = message.from_user

    await db.register_user(
        telegram_id=user.id,
        username=user.username
    )

    await message.answer(
        "Здравствуйте!\n\n"
        "Добро пожаловать в Lost & Found City Bot!\n\n"
        "С помощью этого бота вы можете:\n"
        "• Сообщать о потерянных вещах.\n"
        "• Публиковать найденные вещи.\n"
        "• Искать объявления других пользователей.\n"
        "• Просматривать свои объявления.\n\n"
        "Выберите действие в меню.",
        reply_markup=get_main_menu()
    )


@router.message(Command("help"))
async def help_handler(message: Message):
    """Информация о командах."""

    await message.answer(
        "Доступные команды:\n\n"
        "/start — главное меню\n"
        "/help — справка\n"
        "/lost — сообщить о потере\n"
        "/found — сообщить о находке\n"
        "/search — поиск объявлений"
    )


@router.message()
async def menu_handler(message: Message):
    """Обработка кнопок главного меню."""

    if message.text == "Потерял вещь":
        await message.answer(
            "Создание объявления о потерянной вещи "
            "будет доступно на следующем этапе."
        )

    elif message.text == "Нашёл вещь":
        await message.answer(
            "Создание объявления о найденной вещи "
            "будет доступно на следующем этапе."
        )

    elif message.text == "Найти вещь":
        await message.answer(
            "Поиск объявлений будет доступен на следующем этапе."
        )

    elif message.text == "Мои объявления":
        await message.answer(
            "Просмотр ваших объявлений будет доступен позже."
        )
