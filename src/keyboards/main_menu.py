
from aiogram.types import (
    ReplyKeyboardMarkup,
    KeyboardButton
)


def get_main_menu():
    keyboard = [
        [
            KeyboardButton(text="Потерял вещь"),
            KeyboardButton(text="Нашёл вещь")
        ],
        [
            KeyboardButton(text="Найти вещь")
        ],
        [
            KeyboardButton(text="Мои объявления")
        ]
    ]

    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True
    )


def get_cancel_keyboard():
    keyboard = [
        [KeyboardButton(text="Отмена")]
    ]

    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True
    )


def get_location_keyboard():
    keyboard = [
        [
            KeyboardButton(
                text="Отправить местоположение",
                request_location=True
            )
        ],
        [
            KeyboardButton(text="Отмена")
        ]
    ]

    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True
    )
