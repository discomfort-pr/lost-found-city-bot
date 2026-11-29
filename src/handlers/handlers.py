from datetime import datetime, timezone

from aiogram import Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, ReplyKeyboardRemove

from db.states import ReportStates, SearchStates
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
        "Вы можете сообщать о потерянных вещах, публиковать находки "
        "и искать объявления поблизости.",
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
        "/search — поиск объявлений\n"
        "/cancel — отменить действие"
    )


async def begin_report(message, state, report_type):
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
async def report_title_handler(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Введите корректное название.")
        return

    title = message.text.strip()

    if len(title) > 200:
        await message.answer("Название слишком длинное.")
        return

    await state.update_data(title=title)
    await state.set_state(ReportStates.waiting_for_description)

    await message.answer("Введите описание вещи:")


@router.message(ReportStates.waiting_for_description)
async def report_description_handler(
    message: Message,
    state: FSMContext
):
    if not message.text or not message.text.strip():
        await message.answer("Описание не должно быть пустым.")
        return

    await state.update_data(description=message.text.strip())
    await state.set_state(ReportStates.waiting_for_category)

    await message.answer(
        "Введите номер категории:\n\n"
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
        await message.answer("Введите номер категории.")
        return

    category_id = int(message.text)
    categories = await db.get_categories()

    if category_id not in {c["id"] for c in categories}:
        await message.answer("Такой категории нет.")
        return

    await state.update_data(category_id=category_id)
    await state.set_state(ReportStates.waiting_for_date)

    await message.answer("Введите дату в формате ГГГГ-ММ-ДД:")


@router.message(ReportStates.waiting_for_date)
async def report_date_handler(message: Message, state: FSMContext):
    try:
        event_date = datetime.strptime(
            message.text.strip(),
            "%Y-%m-%d"
        ).replace(tzinfo=timezone.utc)

    except (ValueError, AttributeError):
        await message.answer("Используйте формат ГГГГ-ММ-ДД.")
        return

    if event_date > datetime.now(timezone.utc):
        await message.answer("Дата не может быть в будущем.")
        return

    await state.update_data(event_date=event_date)
    await state.set_state(ReportStates.waiting_for_location)

    await message.answer(
        "Отправьте геолокацию:",
        reply_markup=get_location_keyboard()
    )


@router.message(ReportStates.waiting_for_location)
async def report_location_handler(
    message: Message,
    state: FSMContext,
    db
):
    if message.location is None:
        await message.answer("Необходимо отправить геолокацию.")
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
            latitude=message.location.latitude,
            longitude=message.location.longitude
        )

    except Exception:
        await message.answer("Не удалось сохранить объявление.")
        await state.clear()
        return

    await state.clear()

    await message.answer(
        f"Объявление №{report['id']} успешно создано!",
        reply_markup=get_main_menu()
    )


async def begin_search(message, state):
    await state.clear()
    await state.set_state(SearchStates.waiting_for_type)

    await message.answer(
        "Что вы хотите найти?\n\n"
        "1 — Найти потерянную вещь\n"
        "2 — Найти найденную вещь",
        reply_markup=get_cancel_keyboard()
    )


@router.message(Command("search"))
async def search_command(message: Message, state: FSMContext):
    await begin_search(message, state)


@router.message(lambda m: m.text == "Найти вещь")
async def search_button(message: Message, state: FSMContext):
    await begin_search(message, state)


@router.message(SearchStates.waiting_for_type)
async def search_type_handler(message: Message, state: FSMContext):
    if message.text not in ("1", "2"):
        await message.answer("Введите 1 или 2.")
        return

    report_type = "lost" if message.text == "1" else "found"

    await state.update_data(report_type=report_type)
    await state.set_state(SearchStates.waiting_for_category)

    await message.answer(
        "Выберите категорию:\n\n"
        "1 — Документы\n"
        "2 — Ключи\n"
        "3 — Электроника\n"
        "4 — Одежда\n"
        "5 — Сумки\n"
        "6 — Другое"
    )


@router.message(SearchStates.waiting_for_category)
async def search_category_handler(
    message: Message,
    state: FSMContext,
    db
):
    if not message.text or not message.text.isdigit():
        await message.answer("Введите номер категории.")
        return

    category_id = int(message.text)
    categories = await db.get_categories()

    if category_id not in {c["id"] for c in categories}:
        await message.answer("Такой категории нет.")
        return

    await state.update_data(category_id=category_id)
    await state.set_state(SearchStates.waiting_for_location)

    await message.answer(
        "Отправьте геолокацию для поиска:",
        reply_markup=get_location_keyboard()
    )


@router.message(SearchStates.waiting_for_location)
async def search_location_handler(
    message: Message,
    state: FSMContext
):
    if message.location is None:
        await message.answer("Отправьте геолокацию через кнопку.")
        return

    await state.update_data(
        latitude=message.location.latitude,
        longitude=message.location.longitude
    )

    await state.set_state(SearchStates.waiting_for_radius)

    await message.answer(
        "Укажите радиус поиска в метрах.\n"
        "Допустимый диапазон: от 100 до 50000."
    )


@router.message(SearchStates.waiting_for_radius)
async def search_radius_handler(
    message: Message,
    state: FSMContext
):
    if not message.text or not message.text.isdigit():
        await message.answer("Введите радиус числом.")
        return

    radius = int(message.text)

    if not 100 <= radius <= 50000:
        await message.answer("Радиус должен быть от 100 до 50000 метров.")
        return

    await state.update_data(radius=radius)

    await state.set_state(SearchStates.waiting_for_date_from)

    await message.answer(
        "Введите начальную дату поиска в формате ГГГГ-ММ-ДД "
        "или отправьте 0, чтобы не ограничивать дату."
    )


@router.message(SearchStates.waiting_for_date_from)
async def search_date_from_handler(
    message: Message,
    state: FSMContext
):
    if message.text == "0":
        date_from = None
    else:
        try:
            date_from = datetime.strptime(
                message.text.strip(),
                "%Y-%m-%d"
            ).replace(tzinfo=timezone.utc)
        except (ValueError, AttributeError):
            await message.answer("Неверный формат даты.")
            return

    await state.update_data(date_from=date_from)
    await state.set_state(SearchStates.waiting_for_date_to)

    await message.answer(
        "Введите конечную дату в формате ГГГГ-ММ-ДД "
        "или отправьте 0, чтобы не ограничивать дату."
    )


@router.message(SearchStates.waiting_for_date_to)
async def search_date_to_handler(
    message: Message,
    state: FSMContext,
    db
):
    if message.text == "0":
        date_to = None
    else:
        try:
            date_to = datetime.strptime(
                message.text.strip(),
                "%Y-%m-%d"
            ).replace(
                hour=23,
                minute=59,
                second=59,
                tzinfo=timezone.utc
            )
        except (ValueError, AttributeError):
            await message.answer("Неверный формат даты.")
            return

    data = await state.get_data()

    if (
        data["date_from"] is not None
        and date_to is not None
        and data["date_from"] > date_to
    ):
        await message.answer(
            "Начальная дата не может быть позже конечной."
        )
        return

    try:
        results = await db.search_reports(
            telegram_id=message.from_user.id,
            category_id=data["category_id"],
            report_type=data["report_type"],
            latitude=data["latitude"],
            longitude=data["longitude"],
            radius_meters=data["radius"],
            date_from=data["date_from"],
            date_to=date_to
        )

    except Exception:
        await message.answer("Ошибка при выполнении поиска.")
        await state.clear()
        return

    await state.clear()

    if not results:
        await message.answer(
            "Подходящих объявлений не найдено.",
            reply_markup=get_main_menu()
        )
        return

    await message.answer(
        f"Найдено объявлений: {len(results)}",
        reply_markup=ReplyKeyboardRemove()
    )

    for report in results:
        distance = report["distance_meters"]

        await message.answer(
            f"Объявление №{report['id']}\n\n"
            f"Название: {report['title']}\n"
            f"Категория: {report['category']}\n"
            f"Описание: {report['description']}\n"
            f"Дата события: {report['event_date']:%d.%m.%Y}\n"
            f"Расстояние: {distance:.0f} м\n"
            f"Адрес: {report['address'] or 'Не указан'}"
        )

    await message.answer(
        "Поиск завершён.",
        reply_markup=get_main_menu()
    )


@router.message()
async def unknown_handler(message: Message):
    await message.answer(
        "Не понимаю эту команду. Используйте /help."
    )
