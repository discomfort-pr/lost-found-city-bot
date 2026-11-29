from aiogram.types import (
    ReplyKeyboardMarkup,
    KeyboardButton
)


def get_main_menu():
    """Главное меню бота."""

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
        resize_keyboard=True,
        input_field_placeholder="Выберите действие"
    )


def get_cancel_keyboard():
    """Клавиатура отмены действия."""

    keyboard = [
        [
            KeyboardButton(text="Отмена")
        ]
    ]

    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True
    )


def get_location_keyboard():
    """Клавиатура отправки геолокации."""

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
