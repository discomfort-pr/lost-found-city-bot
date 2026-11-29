
from datetime import datetime, timezone

from aiogram import Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, ReplyKeyboardRemove

from db.states import ReportStates
from keyboards.main_menu import (
    get_main_menu,
    get_cancel_keyboard,
    get_location_keyboard
)


router = Router()


@router.message(Command("start"))
async def start_handler(message: Message, db, state: FSMContext):
    await state.clear()

    user = message.from_user

    await db.register_user(
        telegram_id=user.id,
        username=user.username
    )

    await message.answer(
        "Здравствуйте! Добро пожаловать в Lost & Found City Bot.\n\n"
        "С помощью бота можно сообщать о потерянных и найденных вещах.",
        reply_markup=get_main_menu()
    )


@router.message(Command("help"))
async def help_handler(message: Message):
    await message.answer(
        "Доступные команды:\n\n"
        "/start — главное меню\n"
        "/help — справка\n"
        "/lost — потерял вещь\n"
        "/found — нашёл вещь\n"
        "/cancel — отменить действие"
    )


async def begin_report(
    message: Message,
    state: FSMContext,
    report_type: str
):
    await state.clear()

    await state.update_data(report_type=report_type)

    await state.set_state(ReportStates.waiting_for_title)

    await message.answer(
        "Введите название вещи:",
        reply_markup=get_cancel_keyboard()
    )


@router.message(Command("lost"))
async def lost_command(message: Message, state: FSMContext):
    await begin_report(message, state, "lost")


@router.message(Command("found"))
async def found_command(message: Message, state: FSMContext):
    await begin_report(message, state, "found")


@router.message(lambda m: m.text == "Потерял вещь")
async def lost_button(message: Message, state: FSMContext):
    await begin_report(message, state, "lost")


@router.message(lambda m: m.text == "Нашёл вещь")
async def found_button(message: Message, state: FSMContext):
    await begin_report(message, state, "found")


@router.message(Command("cancel"))
@router.message(lambda m: m.text == "Отмена")
async def cancel_handler(message: Message, state: FSMContext):
    await state.clear()

    await message.answer(
        "Действие отменено.",
        reply_markup=get_main_menu()
    )


@router.message(ReportStates.waiting_for_title)
async def report_title_handler(
    message: Message,
    state: FSMContext
):
    if not message.text or not message.text.strip():
        await message.answer("Введите корректное название.")
        return

    title = message.text.strip()

    if len(title) > 200:
        await message.answer("Название не должно превышать 200 символов.")
        return

    await state.update_data(title=title)

    await state.set_state(ReportStates.waiting_for_description)

    await message.answer("Опишите вещь подробнее:")


@router.message(ReportStates.waiting_for_description)
async def report_description_handler(
    message: Message,
    state: FSMContext
):
    if not message.text or not message.text.strip():
        await message.answer("Описание не должно быть пустым.")
        return

    await state.update_data(
        description=message.text.strip()
    )

    await state.set_state(ReportStates.waiting_for_category)

    await message.answer(
        "Выберите категорию.\n\n"
        "Введите номер нужной категории:\n\n"
        "1 — Документы\n"
        "2 — Ключи\n"
        "3 — Электроника\n"
        "4 — Одежда\n"
        "5 — Сумки\n"
        "6 — Другое"
    )


@router.message(ReportStates.waiting_for_category)
async def report_category_handler(
    message: Message,
    state: FSMContext,
    db
):
    if not message.text or not message.text.isdigit():
        await message.answer("Введите номер категории от 1 до 6.")
        return

    category_id = int(message.text)

    categories = await db.get_categories()

    category_ids = {category["id"] for category in categories}

    if category_id not in category_ids:
        await message.answer("Такой категории нет. Попробуйте снова.")
        return

    await state.update_data(category_id=category_id)

    await state.set_state(ReportStates.waiting_for_date)

    await message.answer(
        "Введите дату потери или находки в формате ГГГГ-ММ-ДД.\n"
        "Например: 2026-11-15"
    )


@router.message(ReportStates.waiting_for_date)
async def report_date_handler(
    message: Message,
    state: FSMContext
):
    try:
        event_date = datetime.strptime(
            message.text.strip(),
            "%Y-%m-%d"
        ).replace(tzinfo=timezone.utc)

    except (ValueError, AttributeError):
        await message.answer(
            "Неверный формат даты. Используйте ГГГГ-ММ-ДД."
        )
        return

    if event_date > datetime.now(timezone.utc):
        await message.answer("Дата не может быть в будущем.")
        return

    await state.update_data(event_date=event_date)

    await state.set_state(ReportStates.waiting_for_location)

    await message.answer(
        "Теперь отправьте своё местоположение с помощью кнопки.",
        reply_markup=get_location_keyboard()
    )


@router.message(ReportStates.waiting_for_location)
async def report_location_handler(
    message: Message,
    state: FSMContext,
    db
):
    if message.location is None:
        await message.answer(
            "Пожалуйста, отправьте именно геолокацию через кнопку."
        )
        return

    latitude = message.location.latitude
    longitude = message.location.longitude

    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        await message.answer("Некорректные координаты.")
        return

    data = await state.get_data()

    try:
        report = await db.create_report(
            telegram_id=message.from_user.id,
            category_id=data["category_id"],
            report_type=data["report_type"],
            title=data["title"],
            description=data["description"],
            event_date=data["event_date"],
            latitude=latitude,
            longitude=longitude
        )

    except Exception:
        await message.answer(
            "Не удалось сохранить объявление. "
            "Попробуйте ещё раз позже.",
            reply_markup=get_main_menu()
        )
        await state.clear()
        return

    await state.clear()

    await message.answer(
        f"Объявление успешно создано!\n\n"
        f"Номер: {report['id']}\n"
        f"Название: {report['title']}\n\n"
        f"Спасибо за использование нашего бота!",
        reply_markup=ReplyKeyboardRemove()
    )

    await message.answer(
        "Выберите следующее действие:",
        reply_markup=get_main_menu()
    )
