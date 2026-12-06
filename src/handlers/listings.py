from datetime import datetime
from secrets import randbits

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from src.db.repository import (
    LISTING_MODELS, FoundItem, async_session, delete_listing, get_owned_listing,
    nearby_listings, owned_listings,
)
from src.db.states import BrowseFlow, DeleteFlow, EditFlow
from src.handlers.validation import input_text, request_location, valid_location
from src.keyboards.main_menu import CATEGORIES, AdAction, ad_button, listing_menu
from src.services.channel import sync_found_post

router = Router()
router.callback_query.filter(F.message.chat.type == "private")
PAGE_SIZE = 6
# SQLAlchemy передаёт OFFSET в asyncpg как PostgreSQL INTEGER.
MAX_PAGE = (2**31 - 1) // PAGE_SIZE
TITLES = {"lost": "Потери", "found": "Находки"}
STATUS = {"searching": "идёт поиск", "active": "активно", "matched": "совпадение подтверждено",
          "closed": "закрыто"}
FIELDS = {"category": "Категория", "private": "Личное описание",
          "secret": "Скрытая деталь", "location": "Геолокация", "photo": "Фото или описание", "time": "Дата и время"}
EDITABLE = {"found": ("category", "secret", "location", "time", "photo"),
            "lost": ("category", "private", "location", "time")}
TEXT_FIELDS = {"private": "description", "secret": "hidden_detail"}


@router.message(Command("search", "my"))
async def listing_entry(message: Message, command: CommandObject, state: FSMContext) -> None:
    if message.chat.type != "private":
        await message.answer("Откройте личный чат с ботом для просмотра объявлений.")
        return
    await state.clear()
    mine = command.command == "my"
    title = "Мои объявления" if mine else "Какие объявления искать в радиусе 5 км?"
    await message.answer(title, reply_markup=listing_menu("mine" if mine else "search"))


@router.message(Command("cancel"))
async def cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Действие отменено.")


@router.callback_query(AdAction.filter(F.action.in_({"near", "mine"}) & (F.number > MAX_PAGE)))
async def unavailable_page(callback: CallbackQuery) -> None:
    await callback.answer("Эта страница недоступна. Выберите страницу кнопкой из списка.", show_alert=True)


@router.callback_query(AdAction.filter(F.action == "search"))
async def ask_location(callback: CallbackQuery, callback_data: AdAction, state: FSMContext) -> None:
    await state.set_data({"kind": callback_data.kind})
    await state.set_state(BrowseFlow.location)
    await callback.answer()
    await callback.message.answer(
        "Пришлите геолокацию через скрепку → Геопозиция. Можно выбрать точку на карте. Отмена — /cancel."
    )


async def show_page(
    message: Message, kind: str, page: int, *, user_id: int | None = None,
    center: tuple[float, float] | None = None, token: int = 0,
) -> None:
    model = LISTING_MODELS[kind]
    if center is None:
        query = owned_listings(kind, user_id).order_by(model.created_at.desc(), model.id.desc())
        title, open_action, page_action = "Мои объявления", "owner", "mine"
    else:
        query = nearby_listings(kind, *center)
        title, open_action, page_action = "В радиусе 5 км", "detail", "near"
    async with async_session() as session:
        rows = (await session.execute(query.offset(page * PAGE_SIZE).limit(PAGE_SIZE + 1))).all()
    buttons = []
    for row in rows[:PAGE_SIZE]:
        ad = row[0]
        detail = f"{row.distance_m:.0f} м" if center is not None else STATUS.get(ad.status, ad.status)
        label = f"№{ad.id} · {CATEGORIES.get(ad.category, ad.category)} · {detail}"
        buttons.append([ad_button(label, open_action, kind, ad.id, token)])
    nav = []
    if page:
        nav.append(ad_button("← Назад", page_action, kind, page - 1, token))
    if len(rows) > PAGE_SIZE:
        nav.append(ad_button("Далее →", page_action, kind, page + 1, token))
    if nav:
        buttons.append(nav)
    heading = f"{title} · {TITLES[kind]}"
    if nav:
        heading += f" · стр. {page + 1}"
    if not rows:
        heading += "\nОбъявлений нет."
    await message.answer(heading, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None)


@router.message(BrowseFlow.location, valid_location)
async def browse_location(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    center = (message.location.latitude, message.location.longitude)
    await state.update_data(center=center, token=message.message_id)
    await state.set_state(BrowseFlow.results)
    await show_page(message, data["kind"], 0, center=center, token=message.message_id)


async def show_detail(message: Message, ad, *, own: bool, distance=None) -> None:
    found = isinstance(ad, FoundItem)
    kind = "found" if found else "lost"
    when = ad.found_at if found else ad.lost_at
    lines = [f"{'Находка' if found else 'Пропажа'} №{ad.id} · {CATEGORIES.get(ad.category, ad.category)}",
             f"{when:%d.%m.%Y %H:%M} UTC"]
    if distance is not None:
        lines.append(f"От точки поиска: {distance:.0f} м")
    if found and not ad.photo_file_id and ad.no_photo_description:
        lines.append(ad.no_photo_description)
    keyboard = None
    if own:
        lines += [f"Статус: {STATUS.get(ad.status, ad.status)}", f"Геолокация: {ad.lat}, {ad.lon}"]
        lines.append(f"Скрытая деталь: {ad.hidden_detail}" if found else f"Личное описание: {ad.description}")
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            ad_button("Редактировать", "edit", kind, ad.id), ad_button("Удалить", "askdel", kind, ad.id),
        ]])
    text = "\n".join(lines)
    if found and ad.photo_file_id and (own or ad.category != "documents"):
        if len(text) <= 1024:
            await message.answer_photo(ad.photo_file_id, caption=text, reply_markup=keyboard)
            return
        await message.answer_photo(ad.photo_file_id)
    while len(text) > 4000:
        await message.answer(text[:4000])
        text = text[4000:]
    await message.answer(text, reply_markup=keyboard)


@router.callback_query(AdAction.filter(F.action.in_({"near", "detail"})))
async def browse_result(callback: CallbackQuery, callback_data: AdAction, state: FSMContext) -> None:
    data = await state.get_data()
    a = callback_data
    if (await state.get_state() != BrowseFlow.results.state or a.token != data.get("token")
            or a.kind != data.get("kind")):
        await callback.answer("Начните новый поиск через /search.", show_alert=True)
        return
    if a.action == "near":
        await callback.answer()
        await show_page(callback.message, a.kind, a.number, center=data["center"], token=a.token)
        return
    query = nearby_listings(a.kind, *data["center"]).where(LISTING_MODELS[a.kind].id == a.number)
    async with async_session() as session:
        row = (await session.execute(query)).first()
    if row is None:
        await callback.answer("Объявление уже недоступно.", show_alert=True)
        return
    await callback.answer()
    await show_detail(callback.message, row[0], own=False, distance=row.distance_m)


@router.callback_query(AdAction.filter(F.action == "mine"))
async def my_page(callback: CallbackQuery, callback_data: AdAction, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    await show_page(callback.message, callback_data.kind, callback_data.number, user_id=callback.from_user.id)


@router.callback_query(AdAction.filter(F.action.in_({"owner", "edit", "askdel"})))
async def manage_ad(callback: CallbackQuery, callback_data: AdAction, state: FSMContext) -> None:
    a = callback_data
    async with async_session() as session:
        ad = await get_owned_listing(session, a.kind, a.number, callback.from_user.id)
    if ad is None:
        await callback.answer("Объявление недоступно.", show_alert=True)
        return
    await state.clear()
    await callback.answer()
    if a.action == "owner":
        await show_detail(callback.message, ad, own=True)
    elif a.action == "edit":
        buttons = [[ad_button(FIELDS[field], "set_" + field, a.kind, a.number)]
                   for field in EDITABLE[a.kind]]
        buttons.append([ad_button("Отмена", "owner", a.kind, a.number)])
        await callback.message.answer("Что изменить?", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    else:
        token = randbits(40)
        await state.set_data({"kind": a.kind, "ad_id": a.number, "token": token})
        await state.set_state(DeleteFlow.confirm)
        buttons = [[ad_button("Удалить", "remove", a.kind, a.number, token),
                    ad_button("Оставить", "owner", a.kind, a.number)]]
        await callback.message.answer(
            f"Удалить объявление №{a.number} и связанные с ним отклики?",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        )


@router.callback_query(AdAction.filter(F.action == "remove"))
async def remove_ad(callback: CallbackQuery, callback_data: AdAction, state: FSMContext,
                    public_channel_id: str | None) -> None:
    a = callback_data
    data = await state.get_data()
    if (await state.get_state() != DeleteFlow.confirm.state
            or (a.kind, a.number, a.token) != (data.get("kind"), data.get("ad_id"), data.get("token"))):
        await callback.answer("Откройте объявление и подтвердите удаление заново.", show_alert=True)
        return
    async with async_session() as session:
        ad = await get_owned_listing(session, a.kind, a.number, callback.from_user.id, lock=True)
        if ad is None:
            await state.clear()
            await callback.answer("Объявление недоступно.", show_alert=True)
            return
        synced = True
        if isinstance(ad, FoundItem):
            synced = await sync_found_post(callback.bot, public_channel_id, ad, removing=True)
        await delete_listing(session, ad)
        await session.commit()
    await state.clear()
    await callback.answer()
    await callback.message.edit_text("Объявление удалено." if synced else
                                     "Объявление удалено из бота. Удалить публикацию из канала не удалось.")


@router.callback_query(AdAction.filter(F.action.startswith("set_")))
async def choose_field(callback: CallbackQuery, callback_data: AdAction, state: FSMContext) -> None:
    a = callback_data
    field = a.action.removeprefix("set_")
    async with async_session() as session:
        ad = await get_owned_listing(session, a.kind, a.number, callback.from_user.id)
    if ad is None or field not in EDITABLE[a.kind]:
        await callback.answer("Объявление или поле недоступно.", show_alert=True)
        return
    await state.set_data({"kind": a.kind, "ad_id": a.number, "field": field})
    await state.set_state(EditFlow.value)
    await callback.answer()
    prompts = {"category": "Выберите новую категорию.", "location": "Пришлите новую геопозицию.",
               "photo": "Пришлите новое фото или текстовое описание для объявления без фото. "
                        "Прежнее фото или описание будет заменено после отправки.",
               "private": "Введите личное описание.",
               "secret": "Введите новую скрытую деталь.",
               "time": "Введите дату и время события в UTC в формате ДД.ММ.ГГГГ ЧЧ:ММ."}
    keyboard = None
    if field == "category":
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [ad_button(label, "cat_" + key, a.kind, a.number)] for key, label in CATEGORIES.items()
        ])
    await callback.message.answer(prompts[field] + " Отмена — /cancel.", reply_markup=keyboard)


async def save_edit(message, state, tg_id, data, changes, public_channel_id):
    async with async_session() as session:
        ad = await get_owned_listing(session, data["kind"], data["ad_id"], tg_id, lock=True)
        if ad is None:
            await state.clear()
            await message.answer("Объявление уже недоступно.")
            return
        found = isinstance(ad, FoundItem)
        previous_photo = ad.photo_file_id if found else None
        for key, value in changes.items():
            setattr(ad, key, value)
        synced = True
        if found and changes.keys() & {"photo_file_id", "no_photo_description", "category", "found_at"}:
            synced = await sync_found_post(message.bot, public_channel_id, ad, previous_photo)
        await session.commit()
    await state.clear()
    await message.answer("Изменения сохранены." if synced else
                         "Изменения сохранены в боте. Обновить публикацию в канале не удалось.")
    await show_detail(message, ad, own=True)


@router.callback_query(AdAction.filter(F.action.startswith("cat_")))
async def edit_category(callback: CallbackQuery, callback_data: AdAction, state: FSMContext,
                        public_channel_id: str | None) -> None:
    a = callback_data
    category = a.action.removeprefix("cat_")
    data = await state.get_data()
    if (await state.get_state() != EditFlow.value.state or data.get("field") != "category"
            or (data["kind"], data["ad_id"]) != (a.kind, a.number) or category not in CATEGORIES):
        await callback.answer("Выберите поле заново через /my.", show_alert=True)
        return
    await callback.answer()
    await save_edit(callback.message, state, callback.from_user.id, data, {"category": category}, public_channel_id)


@router.message(EditFlow.value, F.chat.type == "private")
async def edit_value(message: Message, state: FSMContext, public_channel_id: str | None) -> None:
    data = await state.get_data()
    field = data["field"]
    text = input_text(message)
    if field == "location":
        if not valid_location(message):
            await request_location(message)
            return
        changes = {"lat": message.location.latitude, "lon": message.location.longitude}
    elif field == "photo" and message.photo:
        changes = {"photo_file_id": message.photo[-1].file_id, "no_photo_description": None}
    elif field == "photo":
        if not text:
            await message.answer("Чтобы сохранить находку без фото, пришлите текстовое описание для потерявшего.")
            return
        changes = {"photo_file_id": None, "no_photo_description": text}
    elif field == "time":
        try:
            when = datetime.strptime(text, "%d.%m.%Y %H:%M")
        except ValueError:
            await message.answer("Введите дату и время в UTC, например 29.11.2026 15:30.")
            return
        changes = {"found_at" if data["kind"] == "found" else "lost_at": when}
    elif field in TEXT_FIELDS:
        if not text:
            await message.answer(f"Введите текст для поля «{FIELDS[field]}» или команду /cancel.")
            return
        changes = {TEXT_FIELDS[field]: text}
    else:
        await message.answer("Выберите категорию кнопкой под сообщением бота или введите /cancel.")
        return
    await save_edit(message, state, message.from_user.id, data, changes, public_channel_id)
