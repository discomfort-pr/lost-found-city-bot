import asyncio
import datetime as dt
import logging
from collections.abc import Sequence

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.methods import SendMessage, SendPhoto
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select

from src.db.repository import (
    FoundItem,
    LostReport,
    Match,
    User,
    async_session,
    find_candidates_for_found_item,
    find_candidates_for_lost_report,
    get_or_create_user,
)
from src.db.states import BrowseFlow, ClaimFlow, DeleteFlow, FoundFlow, LostFlow
from src.handlers import listings
from src.handlers.validation import input_text, request_location, valid_location
from src.services.channel import sync_found_post
from src.keyboards.main_menu import (
    BOT_COMMANDS,
    CATEGORIES,
    ClaimAction,
    FinderDecision,
    categories_kb,
    claim_kb,
    finder_decision_kb,
    found_confirmation_kb,
    lost_confirmation_kb,
)

finder_router = Router()
loser_router = Router()
fallback_router = Router()
logger = logging.getLogger(__name__)
USERNAME_PROMPT = "Чтобы потерявший мог с вами связаться, укажите username в настройках Telegram."
DESCRIPTION_PROMPT = (
    "Опишите находку текстом. Это описание увидит потерявший. "
    "Секретную примету бот спросит отдельно."
)


def found_item_cards(
    item: FoundItem, report_id: int, chat_id: int, *, notification: bool = False
) -> list[SendMessage | SendPhoto]:
    text = f"Находка №{item.id} · {CATEGORIES[item.category]}\nНайдено: {item.found_at:%d.%m %H:%M}"
    if notification:
        text = f"По вашей заявке №{report_id} появилась похожая находка.\n\n{text}"
    photo = item.photo_file_id if item.category != "documents" else None
    keyboard = claim_kb(item.id, report_id)
    if photo:
        return [SendPhoto(chat_id=chat_id, photo=photo, caption=text, reply_markup=keyboard)]
    if not item.photo_file_id and item.no_photo_description:
        text += f"\n\n{item.no_photo_description}"
    cards = []
    while len(text) > 4096:
        cards.append(SendMessage(chat_id=chat_id, text=text[:4096]))
        text = text[4096:]
    cards.append(SendMessage(chat_id=chat_id, text=text, reply_markup=keyboard))
    return cards


async def notify_losers(bot: Bot, item: FoundItem, reports: Sequence[LostReport]) -> None:
    for report in reports:
        try:
            for card in found_item_cards(item, report.id, report.loser.tg_id, notification=True):
                try:
                    await bot(card)
                except TelegramRetryAfter as exc:
                    await asyncio.sleep(exc.retry_after)
                    await bot(card)
        except TelegramAPIError as exc:
            logger.warning(
                "Не удалось отправить находку №%s по заявке №%s: %s", item.id, report.id, exc
            )


COMMAND_LIST = "\n".join(f"/{cmd.command} — {cmd.description}" for cmd in BOT_COMMANDS)


async def cmd_start(message: Message) -> None:
    await message.answer(
        "Привет! Я помогаю находить потерянные вещи по городу. "
        "Я ищу совпадения по категории, месту и времени. Владение проверяет нашедший по скрытой детали.\n\n"
        + COMMAND_LIST
    )


async def cmd_help(message: Message) -> None:
    await message.answer(
        "Команды бота\n\n" + COMMAND_LIST
        + "\n\nДля публикации находки нужен username. Если фото нет, пришлите описание. "
        "Команда /skip на шаге фотографии тоже переводит к вводу описания."
    )


async def cmd_found(message: Message, state: FSMContext) -> None:
    await state.clear()
    if not message.from_user.username:
        await message.answer(USERNAME_PROMPT + " Затем повторите /found.")
        return
    await state.set_state(FoundFlow.category)
    await message.answer(
        "Что вы нашли? Выберите категорию:",
        reply_markup=categories_kb("found_cat"),
    )


@finder_router.callback_query(FoundFlow.category, F.data.startswith("found_cat:"))
async def found_category_chosen(callback: CallbackQuery, state: FSMContext) -> None:
    category = callback.data.split(":", 1)[1]
    if category not in CATEGORIES:
        await callback.answer("Эта категория недоступна. Выберите другую.", show_alert=True)
        return
    await state.update_data(category=category)

    if category == "documents":
        await callback.message.answer(
            "Фото документа доступно только вам. Пришлите фото для приватного хранения "
            "или опишите документ без персональных данных. Описание увидит потерявший."
        )
    else:
        await callback.message.answer("Пришлите фото находки или текст для объявления. Описание увидит потерявший.")

    await state.set_state(FoundFlow.photo)
    await callback.answer()


@finder_router.message(FoundFlow.photo, F.photo)
@finder_router.message(FoundFlow.description, F.photo)
async def found_photo_received(message: Message, state: FSMContext) -> None:
    file_id = message.photo[-1].file_id
    await state.update_data(photo_file_id=file_id, no_photo_description=None)
    await ask_hidden_detail(message, state)


@finder_router.message(FoundFlow.photo, Command("skip"))
async def found_photo_skipped(message: Message, state: FSMContext) -> None:
    await state.set_state(FoundFlow.description)
    await message.answer(DESCRIPTION_PROMPT)


@finder_router.message(FoundFlow.photo)
@finder_router.message(FoundFlow.description)
async def found_description(message: Message, state: FSMContext) -> None:
    description = input_text(message)
    if not description:
        await message.answer("Пришлите фотографию или опишите находку текстом. Отмена — /cancel.")
        return
    await state.update_data(photo_file_id=None, no_photo_description=description)
    await ask_hidden_detail(message, state)


async def ask_hidden_detail(message: Message, state: FSMContext) -> None:
    await state.set_state(FoundFlow.hidden_detail)
    await message.answer(
        "Теперь укажите скрытую деталь, которую знаете только вы "
        "(царапина, гравировка, что лежит внутри). "
        "Это НЕ будет опубликовано — по ней вы проверите того, кто откликнется."
    )


@finder_router.message(FoundFlow.hidden_detail)
async def found_hidden_detail(message: Message, state: FSMContext) -> None:
    detail = input_text(message)
    if not detail:
        await message.answer("Пришлите скрытую деталь текстом.")
        return
    await state.update_data(hidden_detail=detail)
    await state.set_state(FoundFlow.location)
    await message.answer(
        "Пришлите геолокацию места находки (скрепка → Геопозиция)."
    )


@finder_router.message(FoundFlow.location, valid_location)
async def found_location(message: Message, state: FSMContext) -> None:
    await state.update_data(
        lat=message.location.latitude,
        lon=message.location.longitude,
        found_at=dt.datetime.utcnow().isoformat(),
    )
    data = await state.get_data()
    description = data.get("no_photo_description")
    description_line = f"Описание для потерявшего: {description}\n" if description else ""
    summary = (
        f"Проверьте объявление:\n\n"
        f"Категория: {CATEGORIES[data['category']]}\n"
        f"{description_line}"
        f"Скрытая деталь (не публикуется): {data['hidden_detail']}\n\n"
        f"Всё верно?"
    )
    kb = found_confirmation_kb()
    await state.set_state(FoundFlow.confirm)
    while len(summary) > 4000:
        await message.answer(summary[:4000])
        summary = summary[4000:]
    await message.answer(summary, reply_markup=kb)


@finder_router.callback_query(FoundFlow.confirm, F.data.in_({"found_confirm:yes", "found_confirm:no"}))
async def found_confirm(
    callback: CallbackQuery, state: FSMContext, public_channel_id: str | None
) -> None:
    decision = callback.data.split(":", 1)[1]
    if decision == "no":
        await state.clear()
        await callback.message.edit_text("Отменено.")
        await callback.answer()
        return

    if not callback.from_user.username:
        await callback.answer(USERNAME_PROMPT + " Затем снова нажмите «Опубликовать».", show_alert=True)
        return
    data = await state.get_data()
    if not data.get("photo_file_id") and not data.get("no_photo_description"):
        await state.set_state(FoundFlow.description)
        await callback.answer()
        await callback.message.answer(DESCRIPTION_PROMPT)
        return
    async with async_session() as session:
        user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
        item = FoundItem(
            finder_id=user.id,
            category=data["category"],
            photo_file_id=data.get("photo_file_id"),
            no_photo_description=data.get("no_photo_description"),
            hidden_detail=data["hidden_detail"],
            lat=data["lat"],
            lon=data["lon"],
            found_at=dt.datetime.fromisoformat(data["found_at"]),
        )
        session.add(item)
        await session.commit()
        await session.refresh(item)

        if public_channel_id and item.category != "documents":
            await sync_found_post(callback.bot, public_channel_id, item)
            await session.commit()

        # Реверс-поиск: вдруг кто-то уже подавал заявку о пропаже этой вещи
        candidates = await find_candidates_for_found_item(session, item)

    await state.clear()
    try:
        await callback.message.edit_text(
            f"Готово! Находка опубликована (ID #{item.id}).\n"
            f"Найдено {len(candidates)} потенциальных заявок о пропаже — "
            f"мы сообщим, если кто-то откликнется."
        )
        await callback.answer()
    finally:
        await notify_losers(callback.bot, item, candidates)


async def cmd_lost(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(LostFlow.category)
    await message.answer(
        "Что вы потеряли? Выберите категорию:",
        reply_markup=categories_kb("lost_cat"),
    )


@loser_router.callback_query(LostFlow.category, F.data.startswith("lost_cat:"))
async def lost_category_chosen(callback: CallbackQuery, state: FSMContext) -> None:
    category = callback.data.split(":", 1)[1]
    if category not in CATEGORIES:
        await callback.answer("Эта категория недоступна. Выберите другую.", show_alert=True)
        return
    await state.update_data(category=category)
    await state.set_state(LostFlow.description)
    await callback.message.answer(
        "Опишите вещь как можно подробнее (это увидит только бот, "
        "публично не публикуется)."
    )
    await callback.answer()


@loser_router.message(LostFlow.description)
async def lost_description(message: Message, state: FSMContext) -> None:
    description = input_text(message)
    if not description:
        await message.answer("Опишите потерянную вещь текстом. Отмена — /cancel.")
        return
    await state.update_data(description=description)
    await state.set_state(LostFlow.location)
    await message.answer("Пришлите геолокацию места, где примерно потеряли вещь.")


@loser_router.message(LostFlow.location, valid_location)
async def lost_location(message: Message, state: FSMContext) -> None:
    await state.update_data(
        lat=message.location.latitude,
        lon=message.location.longitude,
        lost_at=dt.datetime.utcnow().isoformat(),  # MVP: считаем "потеряно примерно сейчас"
    )
    data = await state.get_data()
    summary = (
        f"Проверьте заявку:\n\n"
        f"Категория: {CATEGORIES[data['category']]}\n"
        f"Личное описание: {data['description'][:1800]}\n\n"
        f"Всё верно?"
    )
    kb = lost_confirmation_kb()
    await state.set_state(LostFlow.confirm)
    await message.answer(summary, reply_markup=kb)


@loser_router.callback_query(LostFlow.confirm, F.data.in_({"lost_confirm:yes", "lost_confirm:no"}))
async def lost_confirm(callback: CallbackQuery, state: FSMContext) -> None:
    decision = callback.data.split(":", 1)[1]
    if decision == "no":
        await state.clear()
        await callback.message.edit_text("Отменено.")
        await callback.answer()
        return

    data = await state.get_data()
    async with async_session() as session:
        user = await get_or_create_user(session, callback.from_user.id, callback.from_user.username)
        report = LostReport(
            loser_id=user.id,
            category=data["category"],
            description=data["description"],
            lat=data["lat"],
            lon=data["lon"],
            lost_at=dt.datetime.fromisoformat(data["lost_at"]),
        )
        session.add(report)
        await session.commit()
        await session.refresh(report)

        candidates = await find_candidates_for_lost_report(session, report)

    await state.clear()

    if not candidates:
        await callback.message.edit_text(
            "Пока совпадений нет. Мы сообщим, если кто-то опубликует похожую находку."
        )
        await callback.answer()
        return

    message = callback.message
    await message.edit_text(f"Найдено {len(candidates)} похожих находок:")
    for item in candidates[:5]:
        for card in found_item_cards(item, report.id, message.chat.id):
            card.message_thread_id = message.message_thread_id if message.is_topic_message else None
            card.business_connection_id = message.business_connection_id
            await callback.bot(card)


async def open_claim_pair(session, item_id: int, report_id: int, *, lock: bool = False):
    item = await session.get(FoundItem, item_id, with_for_update=lock)
    query = select(LostReport).where(LostReport.id == report_id)
    if lock:
        query = query.with_for_update(of=LostReport)
    report = await session.scalar(query)
    if item is None or item.status != "active" or report is None or report.status != "searching":
        return None
    return item, report


@loser_router.callback_query(ClaimAction.filter())
async def claim_item(callback: CallbackQuery, callback_data: ClaimAction, state: FSMContext) -> None:
    async with async_session() as session:
        pair = await open_claim_pair(session, callback_data.item_id, callback_data.report_id)
        if pair is None or pair[1].loser.tg_id != callback.from_user.id:
            await callback.answer("Отклик по этой паре объявлений недоступен.", show_alert=True)
            return
    await state.update_data(found_item_id=callback_data.item_id, lost_report_id=callback_data.report_id)
    await state.set_state(ClaimFlow.waiting_claim_text)
    await callback.message.answer(
        "Опишите вещь своими словами максимально подробно — "
        "это увидит только нашедший, он сверит с деталями, известными лишь ему."
    )
    await callback.answer()


@loser_router.message(ClaimFlow.waiting_claim_text)
async def claim_text_received(message: Message, state: FSMContext) -> None:
    claim = input_text(message)
    if not claim:
        await message.answer("Опишите вещь текстом или введите /cancel.")
        return
    data = await state.get_data()
    async with async_session() as session:
        pair = await open_claim_pair(session, data["found_item_id"], data["lost_report_id"], lock=True)
        if pair is None or pair[1].loser.tg_id != message.from_user.id:
            await state.clear()
            await message.answer("Объявление уже недоступно для отклика.")
            return
        item, report = pair
        report.loser.username = message.from_user.username
        match = Match(
            found_item_id=data["found_item_id"],
            lost_report_id=data["lost_report_id"],
            loser_claim_text=claim,
            status="pending",
        )
        session.add(match)
        await session.commit()
        await session.refresh(match)

        finder = await session.get(User, item.finder_id)

    kb = finder_decision_kb(match.id)
    notice = (
        f"По вашей находке (#{item.id}, {CATEGORIES[item.category]}) откликнулся человек.\n\n"
        f"Его описание вещи:\n«{match.loser_claim_text}»\n\n"
        f"Ваша скрытая деталь: «{item.hidden_detail}»\n"
        "Совпадает ли описание с деталью, известной только вам?"
    )
    while len(notice) > 4096:
        await message.bot.send_message(finder.tg_id, notice[:4096])
        notice = notice[4096:]
    await message.bot.send_message(finder.tg_id, notice, reply_markup=kb)
    await state.clear()
    await message.answer("Ваш ответ отправлен нашедшему. Ждите подтверждения.")


@loser_router.callback_query(FinderDecision.filter())
async def finder_confirm(callback: CallbackQuery, callback_data: FinderDecision) -> None:
    async with async_session() as session:
        match = await session.get(Match, callback_data.match_id)
        pair = await open_claim_pair(session, match.found_item_id, match.lost_report_id, lock=True) if match else None
        if pair is None:
            await callback.answer("Отклик уже недоступен.", show_alert=True)
            return
        item, report = pair
        loser = report.loser
        finder = await session.get(User, item.finder_id)
        await session.refresh(match)
        if finder.tg_id != callback.from_user.id or match.status != "pending":
            await callback.answer("Отклик уже недоступен.", show_alert=True)
            return

        if callback_data.decision == "yes":
            finder_username = callback.from_user.username
            if not finder_username:
                await callback.answer(USERNAME_PROMPT + " Затем повторите подтверждение.", show_alert=True)
                return
            finder.username = finder_username
            match.finder_confirmed = True
            match.status = "confirmed"
            item.status = "matched"
            report.status = "matched"
            await session.commit()

            sent = await callback.bot.send_message(
                loser.tg_id,
                f"Нашедший подтвердил совпадение! Свяжитесь: @{finder_username}"
            )
            contact = (f"Контакт потерявшего: @{sent.chat.username}" if sent.chat.username
                       else "Потерявший скрыл свой username, ожидайте связи")
            await callback.message.edit_text(f"Вы подтвердили совпадение. {contact}")
        else:
            match.finder_confirmed = False
            match.status = "rejected"
            await session.commit()
            await callback.bot.send_message(
                loser.tg_id,
                "Нашедший не подтвердил совпадение по этой находке. "
                "Попробуйте другой вариант из списка или подождите новых объявлений."
            )
            await callback.message.edit_text("Вы отклонили совпадение.")

    await callback.answer()


fallback_router.message.register(
    request_location, StateFilter(FoundFlow.location, LostFlow.location, BrowseFlow.location)
)


@fallback_router.message(StateFilter(FoundFlow.category, LostFlow.category))
async def category_required(message: Message, raw_state: str) -> None:
    prefix = "found_cat" if raw_state == FoundFlow.category.state else "lost_cat"
    await message.answer("Выберите категорию кнопкой или введите /cancel.", reply_markup=categories_kb(prefix))


@fallback_router.message(StateFilter(FoundFlow.confirm, LostFlow.confirm, DeleteFlow.confirm, BrowseFlow.results))
async def button_required(message: Message) -> None:
    await message.answer("Выберите действие кнопкой под сообщением бота или введите /cancel.")


@fallback_router.message(F.chat.type == "private")
async def unknown_message(message: Message) -> None:
    await message.answer("Выберите команду в меню или нажмите кнопку под сообщением бота. Список команд — /help.")


@fallback_router.callback_query()
async def unavailable_button(callback: CallbackQuery) -> None:
    await callback.answer("Эта кнопка недоступна. Используйте последнее сообщение бота или /help.", show_alert=True)


def register_handlers(dispatcher: Dispatcher) -> None:
    dispatcher.message.register(cmd_start, Command("start"))
    dispatcher.message.register(cmd_help, Command("help"))
    dispatcher.message.register(cmd_found, Command("found"))
    dispatcher.message.register(cmd_lost, Command("lost"))
    dispatcher.callback_query.register(unavailable_button, lambda query: not isinstance(query.message, Message))
    dispatcher.include_router(listings.router)
    dispatcher.include_router(finder_router)
    dispatcher.include_router(loser_router)
    dispatcher.include_router(fallback_router)
