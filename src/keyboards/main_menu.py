from typing import Annotated, Literal

from aiogram.filters.callback_data import CallbackData
from aiogram.types import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup
from pydantic import Field


CATEGORIES = {
    "keys": "Ключи",
    "phone": "Телефон",
    "documents": "Документы",
    "other": "Другое",
}

BOT_COMMANDS = [
    BotCommand(command="found", description="Сообщить о находке"),
    BotCommand(command="lost", description="Сообщить о пропаже"),
    BotCommand(command="search", description="Найти объявления в радиусе 5 км"),
    BotCommand(command="my", description="Посмотреть и изменить свои объявления"),
    BotCommand(command="cancel", description="Отменить текущее действие"),
    BotCommand(command="help", description="Показать список команд"),
    BotCommand(command="start", description="Показать приветствие"),
]


class AdAction(CallbackData, prefix="ad"):
    action: str
    kind: Literal["lost", "found"]
    number: int = Field(default=0, ge=0, le=2**63 - 1)
    token: int = 0


RecordId = Annotated[int, Field(gt=0, le=2**63 - 1)]


class ClaimAction(CallbackData, prefix="claim"):
    item_id: RecordId
    report_id: RecordId


class FinderDecision(CallbackData, prefix="finder_confirm"):
    match_id: RecordId
    decision: Literal["yes", "no"]


def ad_button(label, action, kind, number=0, token=0) -> InlineKeyboardButton:
    data = AdAction(action=action, kind=kind, number=number, token=token)
    return InlineKeyboardButton(text=label, callback_data=data.pack())


def listing_menu(action: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        ad_button("Потери", action, "lost"), ad_button("Находки", action, "found"),
    ]])


def categories_kb(prefix: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=f"{prefix}:{key}")]
        for key, label in CATEGORIES.items()
    ])


def found_confirmation_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Опубликовать", callback_data="found_confirm:yes"),
        InlineKeyboardButton(text="Отмена", callback_data="found_confirm:no"),
    ]])


def lost_confirmation_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Начать поиск", callback_data="lost_confirm:yes"),
        InlineKeyboardButton(text="Отмена", callback_data="lost_confirm:no"),
    ]])


def claim_kb(item_id: int, report_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="Похоже на мою вещь",
            callback_data=ClaimAction(item_id=item_id, report_id=report_id).pack(),
        )
    ]])


def finder_decision_kb(match_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="Это моя находка совпадает",
            callback_data=FinderDecision(match_id=match_id, decision="yes").pack(),
        ),
        InlineKeyboardButton(
            text="Не похоже",
            callback_data=FinderDecision(match_id=match_id, decision="no").pack(),
        ),
    ]])
