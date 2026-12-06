"""Регрессионные тесты Telegram-бота.

Запуск из корня проекта с установленными requirements.txt:
    python -m unittest discover -v

Для полного прогона в PowerShell сначала выполните:
    $env:LOST_FOUND_TEST_POSTGIS = '1'

Для этих сценариев используются настройки PostgreSQL проекта. В базе должен быть
установлен PostGIS, пользователю требуется право TEMP. На каждый тест выделяется
отдельное соединение с временными таблицами. Telegram заменён во всех сценариях.
"""

from __future__ import annotations

import math
import os
import unittest
from collections.abc import Sequence
from contextlib import ExitStack
from datetime import datetime, timedelta
from itertools import count
from typing import Any
from unittest.mock import AsyncMock, patch

from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.fsm.state import State
from aiogram.methods.base import TelegramMethod
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage, SendPhoto
from aiogram.types import Message, Update
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from src.db import repository as db
from src.db.states import BrowseFlow, ClaimFlow, EditFlow, FoundFlow, LostFlow
from src.handlers import handlers, listings
from src.keyboards.main_menu import BOT_COMMANDS
from src.services.channel import sync_found_post


FINDER, LOSER, READER = 51001, 51002, 51003
POINT = {"latitude": 0.0, "longitude": 37.0}
PHOTO = [{"file_id": "test-photo", "file_unique_id": "photo-1", "width": 200, "height": 200}]
VISIBLE = "Три ключа на синем кольце"
SECRET = "На самом маленьком ключе метка 17"
PRIVATE = "Внутри моего чехла записка"
WHEN = datetime(2026, 1, 15, 12)
bot_ids = count(800000)
dispatcher: Dispatcher


def setUpModule() -> None:
    """Подключить маршруты бота к диспетчеру тестов."""
    global dispatcher
    dispatcher = Dispatcher(public_channel_id=None)
    handlers.register_handlers(dispatcher)


def button_data(methods: Sequence[TelegramMethod], label: str) -> str:
    """Берём callback из действительной клавиатуры пользователя."""
    for method in reversed(methods):
        markup = getattr(method, "reply_markup", None)
        for row in getattr(markup, "inline_keyboard", []):
            for button in row:
                if button.text == label:
                    return button.callback_data
    raise AssertionError(f"Отсутствует кнопка «{label}»")


def texts(methods: Sequence[TelegramMethod], user: int) -> str:
    """Объединить сообщения и подписи к фото для указанного получателя."""
    return "\n".join(
        (getattr(method, "text", None) or getattr(method, "caption", None) or "")
        for method in methods if getattr(method, "chat_id", None) == user
    )


def found(**changes: Any) -> db.FoundItem:
    values = dict(category="keys", lat=0.0, lon=37.0, found_at=WHEN,
                  no_photo_description=VISIBLE, hidden_detail=SECRET, status="active")
    return db.FoundItem(**(values | changes))


def lost(**changes: Any) -> db.LostReport:
    values = dict(category="keys", lat=0.0, lon=37.0, lost_at=WHEN,
                  description=PRIVATE, status="searching")
    return db.LostReport(**(values | changes))


class BotCase(unittest.IsolatedAsyncioTestCase):
    """Подаёт обновления в настоящий диспетчер и перехватывает вызовы Telegram."""

    async def asyncSetUp(self) -> None:
        # Идентификатор бота входит в ключ FSM, каждый сценарий получает чистый диалог.
        transport = AsyncMock(spec=BaseSession, side_effect=self.telegram)
        self.bot = Bot(f"{next(bot_ids)}:offline", session=transport)
        self.names: dict[int, str | None] = {FINDER: "finder_test", LOSER: "loser_test", READER: "reader_test"}
        self.sequence = count(1)
        self.calls: list[TelegramMethod] = []
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        # Случайное обращение к рабочему пулу должно уронить тест до подключения.
        for module in (handlers, listings, db):
            self.patches.enter_context(patch.object(
                module, "async_session", side_effect=AssertionError("Не настроена тестовая сессия БД")
            ))

    def envelope(self, user: int) -> dict[str, Any]:
        return {"message_id": next(self.sequence), "date": 1760000000,
                "chat": {"id": user, "type": "private", "username": self.names.get(user)}}

    async def telegram(self, bot: Bot, method: TelegramMethod, timeout: int | None = None) -> Message | bool:
        self.calls.append(method)
        if isinstance(method, AnswerCallbackQuery):
            return True
        if not isinstance(method, (SendMessage, SendPhoto, EditMessageText)):
            raise AssertionError(f"Неожиданный вызов Bot API: {type(method).__name__}")
        return Message.model_validate(self.envelope(method.chat_id), context={"bot": bot})

    async def feed(self, user: int, *, callback: str | None = None, **content: Any) -> list[TelegramMethod]:
        sender = {"id": user, "is_bot": False, "first_name": "Тест", "username": self.names[user]}
        message = self.envelope(user)
        if callback is None:
            payload = {"message": {**message, "from": sender, **content}}
        else:
            payload = {"callback_query": {"id": str(next(self.sequence)), "from": sender,
                                          "chat_instance": str(user), "data": callback,
                                          "message": {**message, "text": "Клавиатура"}}}
        update = Update.model_validate({"update_id": next(self.sequence), **payload},
                                       context={"bot": self.bot})
        start = len(self.calls)
        await dispatcher.feed_update(self.bot, update)
        return self.calls[start:]

    async def click(self, user: int, methods: Sequence[TelegramMethod], label: str) -> list[TelegramMethod]:
        return await self.feed(user, callback=button_data(methods, label))

    async def state(self, user: int) -> str | None:
        context = dispatcher.fsm.get_context(bot=self.bot, chat_id=user, user_id=user)
        return await context.get_state()

    async def start_found(self) -> list[TelegramMethod]:
        menu = await self.feed(FINDER, text="/found")
        return await self.click(FINDER, menu, "Ключи")

    async def found_preview(self) -> list[TelegramMethod]:
        await self.start_found()
        await self.feed(FINDER, text=VISIBLE)
        await self.feed(FINDER, text=SECRET)
        return await self.feed(FINDER, location=POINT)

    def assert_alert(self, methods: Sequence[TelegramMethod]) -> None:
        self.assertTrue(any(isinstance(m, AnswerCallbackQuery) and m.show_alert for m in methods))


class OfflineTests(BotCase):
    """Сценарии, для которых достаточно имитации Telegram."""

    async def test_help_lists_commands(self) -> None:
        commands = {entry.command for entry in BOT_COMMANDS}
        self.assertTrue({"found", "lost", "search", "my", "cancel", "help", "start"} <= commands)
        reply = texts(await self.feed(FINDER, text="/help"), FINDER)
        for command in commands:
            self.assertIn(f"/{command} ", reply)

    async def test_finder_needs_username_at_start_and_at_publication(self) -> None:
        self.names[FINDER] = None
        self.assertIn("username", texts(await self.feed(FINDER, text="/found"), FINDER))
        self.assertIsNone(await self.state(FINDER))
        self.names[FINDER] = "finder_test"
        preview = await self.found_preview()
        self.names[FINDER] = None
        result = await self.click(FINDER, preview, "Опубликовать")
        self.assert_alert(result)
        self.assertEqual(await self.state(FINDER), FoundFlow.confirm.state)

    async def test_umbrella_absent_and_old_category_buttons_rejected(self) -> None:
        for command in ("found", "lost"):
            with self.subTest(command=command):
                menu = await self.feed(FINDER, text="/" + command)
                labels = [b.text for row in menu[-1].reply_markup.inline_keyboard for b in row]
                self.assertNotIn("Зонт", labels)
                self.assertIn("Другое", labels)
                previous = await self.state(FINDER)
                self.assert_alert(await self.feed(FINDER, callback=f"{command}_cat:umbrella"))
                self.assertEqual(await self.state(FINDER), previous)

    async def test_skip_requires_nonblank_description_before_secret(self) -> None:
        await self.start_found()
        await self.feed(FINDER, text="/skip")
        for payload in ({"text": "   "}, {"location": POINT}, {"text": "/skip"}):
            await self.feed(FINDER, **payload)
            self.assertEqual(await self.state(FINDER), FoundFlow.description.state)
        await self.feed(FINDER, text=VISIBLE)
        self.assertEqual(await self.state(FINDER), FoundFlow.hidden_detail.state)
        await self.feed(FINDER, text="/cancel")
        self.assertIsNone(await self.state(FINDER))

    async def test_photo_can_replace_skipped_photo_without_description(self) -> None:
        await self.start_found()
        await self.feed(FINDER, text="/skip")
        await self.feed(FINDER, photo=PHOTO)
        self.assertEqual(await self.state(FINDER), FoundFlow.hidden_detail.state)
        await self.feed(FINDER, text=SECRET)
        preview = await self.feed(FINDER, location=POINT)
        await self.click(FINDER, preview, "Отмена")
        self.assertIsNone(await self.state(FINDER))

    async def test_photo_card_and_document_privacy(self) -> None:
        for category in ("keys", "documents"):
            with self.subTest(category=category):
                item = found(id=17, category=category, photo_file_id="test-photo")
                card, = handlers.found_item_cards(item, 23, LOSER)
                self.assertIsInstance(card, SendPhoto if category == "keys" else SendMessage)
                if isinstance(card, SendPhoto):
                    self.assertEqual(card.photo, "test-photo")
                self.assertEqual(button_data([card], "Похоже на мою вещь"), "claim:17:23")
                self.assertNotIn(SECRET, texts([card], LOSER))
                self.assertNotIn(VISIBLE, texts([card], LOSER))

    async def test_long_description_reaches_recipient_with_one_claim_button(self) -> None:
        description = "Ключ со следом краски. " * 182
        cards = handlers.found_item_cards(found(id=9, no_photo_description=description), 31, LOSER)
        self.assertGreater(len(cards), 1)
        self.assertTrue(all(c.chat_id == LOSER and len(c.text) <= 4096 for c in cards))
        self.assertIn(description, "".join(c.text for c in cards))
        self.assertTrue(all(c.reply_markup is None for c in cards[:-1]))
        self.assertEqual(button_data(cards[-1:], "Похоже на мою вещь"), "claim:9:31")

    async def test_blocked_recipient_and_rate_limit_do_not_drop_next_notification(self) -> None:
        item = found(id=4)
        reports = [lost(id=i, loser=db.User(tg_id=chat)) for i, chat in [(21, LOSER), (22, READER)]]
        method = SendMessage(chat_id=LOSER, text="test")
        send = AsyncMock(side_effect=[TelegramForbiddenError(method, "blocked"),
                                      TelegramRetryAfter(method, "limit", retry_after=1), True])
        with self.assertLogs(handlers.logger, "WARNING"), patch.object(
            handlers.asyncio, "sleep", new_callable=AsyncMock
        ) as sleep:
            await handlers.notify_losers(send, item, reports)
        calls = [call.args[0] for call in send.await_args_list]
        self.assertEqual([c.chat_id for c in calls], [LOSER, READER, READER])
        self.assertEqual(button_data(calls[-1:], "Похоже на мою вещь"), "claim:4:22")
        sleep.assert_awaited_once_with(1)

    async def test_channel_publishes_description_and_removes_post_for_documents(self) -> None:
        bot = AsyncMock()
        bot.send_message.return_value.message_id = 45
        item = found(id=17)
        self.assertTrue(await sync_found_post(bot, "@test", item))
        self.assertEqual(item.channel_message_id, 45)
        published = bot.send_message.await_args.args[1]
        self.assertIn(VISIBLE, published)
        self.assertNotIn(SECRET, published)
        item.category = "documents"
        item.photo_file_id = "private-photo"
        self.assertTrue(await sync_found_post(bot, "@test", item))
        bot.delete_message.assert_awaited_once_with("@test", 45)
        bot.send_photo.assert_not_awaited()
        self.assertIsNone(item.channel_message_id)


class InputValidationTests(BotCase):
    """Проверить, что после ошибки можно продолжить ввод с того же шага."""

    async def assert_retry(
        self, user: int, step: State, hint: str, **content: Any
    ) -> list[TelegramMethod]:
        context = dispatcher.fsm.get_context(bot=self.bot, chat_id=user, user_id=user)
        draft = await context.get_data()
        reply = await self.feed(user, **content)
        self.assertIn(hint, texts(reply, user))
        self.assertEqual(await self.state(user), step.state)
        self.assertEqual(await context.get_data(), draft)
        return reply

    async def test_lost_draft_survives_invalid_inputs_until_cancel(self) -> None:
        await self.feed(LOSER, text="/lost")
        menu = await self.assert_retry(LOSER, LostFlow.category, "категорию", text="ключи")
        await self.click(LOSER, menu, "Ключи")
        for payload in ({"photo": PHOTO}, {"text": "  "}, {"text": "/unknown"}, {"text": "а\x00б"}):
            with self.subTest(payload=payload):
                await self.assert_retry(LOSER, LostFlow.description, "текстом", **payload)
        await self.feed(LOSER, text=PRIVATE)
        await self.assert_retry(LOSER, LostFlow.location, "Геопозиция", text="Москва")
        preview = await self.feed(LOSER, location=POINT)
        self.assertIn(PRIVATE, texts(preview, LOSER))
        await self.assert_retry(LOSER, LostFlow.confirm, "кнопкой", text="да")
        self.assert_alert(await self.feed(LOSER, callback="lost_confirm:maybe"))
        self.assertEqual(await self.state(LOSER), LostFlow.confirm.state)
        await self.click(LOSER, preview, "Отмена")
        self.assertIsNone(await self.state(LOSER))

    async def test_found_draft_survives_wrong_media_and_location(self) -> None:
        await self.start_found()
        await self.assert_retry(FINDER, FoundFlow.photo, "фотографию", location=POINT)
        await self.feed(FINDER, photo=PHOTO)
        await self.assert_retry(FINDER, FoundFlow.hidden_detail, "текстом", text="/unknown")
        await self.feed(FINDER, text=SECRET)
        await self.assert_retry(FINDER, FoundFlow.location, "Геопозиция", photo=PHOTO)
        await self.feed(FINDER, location=POINT)
        self.assert_alert(await self.feed(FINDER, callback="found_confirm:maybe"))
        self.assertEqual(await self.state(FINDER), FoundFlow.confirm.state)

    async def test_caption_commands_and_search_location(self) -> None:
        own = await self.feed(READER, photo=PHOTO, caption="/my")
        self.assertIn("Мои объявления", texts(own, READER))
        menu = await self.feed(READER, photo=PHOTO, caption="/search")
        await self.click(READER, menu, "Находки")
        for point in ({"latitude": 91, "longitude": 37}, {"latitude": 55, "longitude": -181}):
            await self.assert_retry(READER, BrowseFlow.location, "Геопозиция", location=point)
        await self.feed(READER, text="/cancel")
        self.assertIn("/help", texts(await self.feed(READER, text="/unknown"), READER))

    async def test_stale_buttons_leave_current_draft_intact(self) -> None:
        await self.start_found()
        for callback in ("claim:", "claim:a:2", "finder_confirm:2:maybe", "lost_confirm:yes", "old_button"):
            with self.subTest(callback=callback):
                self.assert_alert(await self.feed(FINDER, callback=callback))
                self.assertEqual(await self.state(FINDER), FoundFlow.photo.state)

    async def test_claim_and_edit_reprompt_for_expected_type(self) -> None:
        context = dispatcher.fsm.get_context(bot=self.bot, chat_id=READER, user_id=READER)
        await context.set_state(ClaimFlow.waiting_claim_text)
        await self.assert_retry(READER, ClaimFlow.waiting_claim_text, "текстом", photo=PHOTO)
        await context.set_state(EditFlow.value)
        for field, content, hint in (
            ("time", {"text": "31.02.2026 25:99"}, "дату"),
            ("location", {"text": "Москва"}, "Геопозиция"),
            ("photo", {"text": "  "}, "описание"),
            ("secret", {"text": "/unknown"}, "текст"),
            ("private", {"photo": PHOTO}, "текст"),
            ("category", {"text": "ключи"}, "кнопкой"),
        ):
            with self.subTest(field=field):
                await context.set_data({"field": field})
                await self.assert_retry(READER, EditFlow.value, hint, **content)


@unittest.skipUnless(os.getenv("LOST_FOUND_TEST_POSTGIS") == "1", "нужен LOST_FOUND_TEST_POSTGIS=1")
class PostgisTests(BotCase):
    """Диалоги с настоящими транзакциями PostgreSQL и географическими запросами PostGIS."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        engine = create_async_engine(db.database_url(), poolclass=NullPool, connect_args={"timeout": 5})
        self.addAsyncCleanup(engine.dispose)
        connection = await engine.connect()
        self.addAsyncCleanup(connection.close)
        transaction = await connection.begin()
        self.addAsyncCleanup(transaction.rollback)
        # Все ORM-запросы, в том числе из обработчиков, идут в pg_temp этого соединения.
        await connection.exec_driver_sql("CREATE TEMP TABLE test_session_marker (id integer)")
        await connection.execution_options(schema_translate_map={db.Base.metadata.schema: "pg_temp"})
        await connection.run_sync(lambda conn: db.Base.metadata.create_all(conn, checkfirst=False))
        # location создаёт schema.sql при старте бота. В ORM это вычисляемое поле не объявлено.
        for table in ("found_items", "lost_reports"):
            await connection.exec_driver_sql(
                f"ALTER TABLE pg_temp.{table} ADD COLUMN location geography(Point, 4326) "
                "GENERATED ALWAYS AS (ST_SetSRID(ST_MakePoint(lon, lat), 4326)::geography) STORED"
            )
        self.sessions = async_sessionmaker(connection, expire_on_commit=False,
                                          join_transaction_mode="create_savepoint")
        for module in (handlers, listings):
            self.patches.enter_context(patch.object(module, "async_session", self.sessions))

    async def seed(self, *ads: db.FoundItem | db.LostReport) -> None:
        async with self.sessions() as session:
            finder = await db.get_or_create_user(session, FINDER, self.names[FINDER])
            loser = await db.get_or_create_user(session, LOSER, self.names[LOSER])
            for ad in ads:
                if isinstance(ad, db.FoundItem):
                    ad.finder_id = finder.id
                else:
                    ad.loser_id = loser.id
            session.add_all(ads)
            await session.commit()

    async def publish_lost(self) -> list[TelegramMethod]:
        menu = await self.feed(LOSER, text="/lost")
        await self.click(LOSER, menu, "Ключи")
        await self.feed(LOSER, text=PRIVATE)
        preview = await self.feed(LOSER, location=POINT)
        return await self.click(LOSER, preview, "Начать поиск")

    async def publish_found(self) -> list[TelegramMethod]:
        preview = await self.found_preview()
        return await self.click(FINDER, preview, "Опубликовать")

    async def submit_claim(self, delivery: Sequence[TelegramMethod]) -> list[TelegramMethod]:
        claim = button_data([m for m in delivery if getattr(m, "chat_id", None) == LOSER],
                            "Похоже на мою вещь")
        self.assertIn(VISIBLE, texts(delivery, LOSER))
        self.assertNotIn(SECRET, texts(delivery, LOSER))
        self.assert_alert(await self.feed(READER, callback=claim))
        await self.feed(LOSER, callback=claim)
        reply = await self.feed(LOSER, text="Моя примета: метка 17")
        self.assertIn("Моя примета: метка 17", texts(reply, FINDER))
        self.assertIn(SECRET, texts(reply, FINDER))
        return reply

    async def statuses(self) -> tuple[str, str, str]:
        async with self.sessions() as session:
            item = (await session.scalars(select(db.FoundItem.status))).one()
            report = (await session.scalars(select(db.LostReport.status))).one()
            match = (await session.scalars(select(db.Match.status))).one()
            return item, report, match

    async def test_lost_first_notifies_loser_and_confirm_uses_current_contacts(self) -> None:
        no_match = await self.publish_lost()
        self.assertIn("Пока совпадений нет", texts(no_match, LOSER))
        delivery = await self.publish_found()
        self.assertIn("появилась похожая находка", texts(delivery, LOSER))
        claim = await self.submit_claim(delivery)
        confirm = button_data(claim, "Это моя находка совпадает")
        self.assert_alert(await self.feed(READER, callback=confirm))
        self.names[FINDER] = None
        self.assert_alert(await self.feed(FINDER, callback=confirm))
        self.assertEqual(await self.statuses(), ("active", "searching", "pending"))
        self.names[FINDER] = "current_finder"
        self.names[LOSER] = None  # Контакт изменился после отклика.
        reply = await self.feed(FINDER, callback=confirm)
        self.assertIn("@current_finder", texts(reply, LOSER))
        self.assertIn("Потерявший скрыл свой username, ожидайте связи", texts(reply, FINDER))
        self.assertNotIn("@loser_test", texts(reply, FINDER))
        self.assertEqual(await self.statuses(), ("matched", "matched", "confirmed"))
        duplicate = await self.feed(FINDER, callback=confirm)
        self.assert_alert(duplicate)
        self.assertEqual(texts(duplicate, LOSER), "")

    async def test_found_first_sends_claim_card_and_shares_visible_username(self) -> None:
        await self.publish_found()
        claim = await self.submit_claim(await self.publish_lost())
        self.names[LOSER] = "current_loser"
        result = await self.click(FINDER, claim, "Это моя находка совпадает")
        self.assertIn("@finder_test", texts(result, LOSER))
        self.assertIn("Контакт потерявшего: @current_loser", texts(result, FINDER))
        self.assertEqual(await self.statuses(), ("matched", "matched", "confirmed"))

    async def test_long_claim_reaches_finder_in_full_with_buttons_at_end(self) -> None:
        await self.publish_found()
        delivery = await self.publish_lost()
        await self.click(LOSER, delivery, "Похоже на мою вещь")
        claim = "я" * 4096
        reply = await self.feed(LOSER, text=claim)
        messages = [m for m in reply if isinstance(m, SendMessage) and m.chat_id == FINDER]
        self.assertGreater(len(messages), 1)
        self.assertTrue(all(len(m.text) <= 4096 for m in messages))
        self.assertIn(claim, "".join(m.text for m in messages))
        self.assertTrue(all(m.reply_markup is None for m in messages[:-1]))
        self.assertTrue(button_data(messages[-1:], "Не похоже"))

    async def test_rejection_keeps_both_listings_open(self) -> None:
        await self.publish_found()
        claim = await self.submit_claim(await self.publish_lost())
        result = await self.click(FINDER, claim, "Не похоже")
        self.assertIn("не подтвердил", texts(result, LOSER))
        self.assertNotIn("@finder_test", texts(result, LOSER))
        self.assertEqual(await self.statuses(), ("active", "searching", "rejected"))

    async def test_match_filters_category_status_time_and_two_km_in_both_directions(self) -> None:
        # На экваторе длину дуги задаём независимо от функций репозитория.
        def longitude(km: float) -> float:
            return 37.0 + math.degrees(km / 6371.0)

        for kind in ("found", "lost"):
            with self.subTest(kind=kind):
                factory = found if kind == "found" else lost
                time_field = "found_at" if kind == "found" else "lost_at"
                ad_a = factory(lon=longitude(1.9999), **{time_field: WHEN + timedelta(hours=2)})
                ad_b = factory(lon=longitude(0.1), **{time_field: WHEN - timedelta(hours=2)})
                await self.seed(ad_a, ad_b, factory(lon=longitude(2.0001)), factory(category="phone"),
                                factory(status="matched"),
                                factory(**{time_field: WHEN - timedelta(hours=2, seconds=1)}),
                                factory(**{time_field: WHEN + timedelta(hours=2, seconds=1)}))
                async with self.sessions() as session:
                    if kind == "found":
                        hits = await db.find_candidates_for_lost_report(session, lost())
                    else:
                        hits = await db.find_candidates_for_found_item(session, found())
                self.assertEqual([ad.id for ad in hits], [ad_b.id, ad_a.id])

    async def test_search_separates_types_and_applies_five_km_to_chosen_point(self) -> None:
        # На экваторе PostGIS geography использует большую полуось WGS84.
        for kind in ("found", "lost"):
            factory = found if kind == "found" else lost
            await self.seed(factory(lon=37 + math.degrees(4999.9 / 6378137), category="phone"),
                            factory(lon=37 + math.degrees(5000.1 / 6378137), category="other"),
                            factory(status="matched"), factory())
        for label in ("Находки", "Потери"):
            with self.subTest(label=label):
                menu = await self.feed(READER, text="/search")
                await self.click(READER, menu, label)
                page = await self.feed(READER, location=POINT)
                self.assertIn(label, texts(page, READER))
                buttons = page[-1].reply_markup.inline_keyboard
                self.assertEqual(len(buttons), 2)
                self.assertIn("Ключи", buttons[0][0].text)
                self.assertIn("Телефон", buttons[1][0].text)
                detail = await self.click(READER, page, buttons[0][0].text)
                body = texts(detail, READER)
                self.assertNotIn(SECRET, body)
                self.assertNotIn(PRIVATE, body)
                if label == "Находки":
                    self.assertIn(VISIBLE, body)
                else:
                    self.assertIn("Пропажа", body)
                    self.assertNotIn(VISIBLE, body)
                await self.feed(READER, text="/cancel")
                self.assert_alert(await self.click(READER, page, buttons[0][0].text))
                menu = await self.feed(READER, text="/search")
                await self.click(READER, menu, label)
                remote = await self.feed(READER, location={"latitude": 51.5, "longitude": -0.1})
                self.assertIn("Объявлений нет", texts(remote, READER))

    async def test_owner_can_edit_and_remove_lost_report(self) -> None:
        report = lost()
        await self.seed(report)
        menu = await self.feed(LOSER, text="/my")
        page = await self.click(LOSER, menu, "Потери")
        detail = await self.click(LOSER, page, page[-1].reply_markup.inline_keyboard[0][0].text)
        self.assertIn(PRIVATE, texts(detail, LOSER))
        fields = await self.click(LOSER, detail, "Редактировать")
        self.assert_alert(await self.click(READER, fields, "Личное описание"))
        await self.click(LOSER, fields, "Личное описание")
        updated_text = "На кольце с обратной стороны есть номер"
        changed = await self.feed(LOSER, text=updated_text)
        async with self.sessions() as session:
            saved = await session.get(db.LostReport, report.id)
            self.assertEqual(saved.description, updated_text)
        prompt = await self.click(LOSER, changed, "Удалить")
        await self.click(LOSER, prompt, "Удалить")
        async with self.sessions() as session:
            self.assertIsNone(await session.get(db.LostReport, report.id))

    async def test_owner_edits_photo_and_deletes_only_after_confirmation(self) -> None:
        item = found(photo_file_id="old-photo", no_photo_description=None)
        report = lost()
        await self.seed(item, report)
        async with self.sessions() as session:
            session.add(db.Match(found_item_id=item.id, lost_report_id=report.id))
            await session.commit()

        menu = await self.feed(READER, text="/my")
        others = await self.click(READER, menu, "Находки")
        self.assertIn("Объявлений нет", texts(others, READER))
        menu = await self.feed(FINDER, text="/my")
        page = await self.click(FINDER, menu, "Находки")
        detail = await self.click(FINDER, page, page[-1].reply_markup.inline_keyboard[0][0].text)
        self.assertIn(SECRET, texts(detail, FINDER))
        for label in ("Редактировать", "Удалить"):
            self.assert_alert(await self.click(READER, detail, label))

        fields = await self.click(FINDER, detail, "Редактировать")
        await self.click(FINDER, fields, "Фото или описание")
        await self.feed(FINDER, text="/skip")
        async with self.sessions() as session:
            saved = await session.get(db.FoundItem, item.id)
            self.assertEqual(saved.photo_file_id, "old-photo")
        changed = await self.feed(FINDER, text=VISIBLE)
        async with self.sessions() as session:
            saved = await session.get(db.FoundItem, item.id)
            self.assertIsNone(saved.photo_file_id)
            self.assertEqual(saved.no_photo_description, VISIBLE)

        prompt = await self.click(FINDER, changed, "Удалить")
        await self.click(FINDER, prompt, "Оставить")
        self.assert_alert(await self.click(FINDER, prompt, "Удалить"))
        prompt = await self.click(FINDER, changed, "Удалить")
        self.assert_alert(await self.click(READER, prompt, "Удалить"))
        await self.click(FINDER, prompt, "Удалить")
        async with self.sessions() as session:
            self.assertIsNone(await session.get(db.FoundItem, item.id))
            self.assertEqual((await session.scalars(select(db.Match))).all(), [])
            self.assertIsNotNone(await session.get(db.LostReport, report.id))


if __name__ == "__main__":
    unittest.main()
