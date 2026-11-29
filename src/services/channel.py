import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import InputMediaPhoto

from src.db.repository import FoundItem
from src.keyboards.main_menu import CATEGORIES

logger = logging.getLogger(__name__)


async def sync_found_post(
    bot: Bot, channel: str | None, item: FoundItem, previous_photo: str | None = None,
    *, removing: bool = False,
) -> bool:
    """Обновить публикацию в канале и сохранить её актуальный ID в объекте находки."""
    post = item.channel_message_id
    if not channel:
        return post is None
    visible = not removing and item.category != "documents"
    try:
        if post is not None and (not visible or bool(previous_photo) != bool(item.photo_file_id)):
            try:
                await bot.delete_message(channel, post)
            except TelegramBadRequest as exc:
                if "message to delete not found" not in exc.message.lower():
                    raise
            item.channel_message_id = post = None
        if not visible:
            return True

        text = (
            f"{CATEGORIES[item.category]}\n"
            f"Найдено: {item.found_at:%d.%m %H:%M}\nID находки: #{item.id}"
        )
        if not item.photo_file_id and item.no_photo_description:
            available = 4096 - len(text) - 2
            description = item.no_photo_description
            if len(description) > available:
                description = description[:available - 1] + "…"
            text += f"\n\n{description}"
        if post is None:
            if item.photo_file_id:
                sent = await bot.send_photo(channel, item.photo_file_id, caption=text)
            else:
                sent = await bot.send_message(channel, text)
            item.channel_message_id = sent.message_id
        elif item.photo_file_id and item.photo_file_id != previous_photo:
            await bot.edit_message_media(
                chat_id=channel, message_id=post,
                media=InputMediaPhoto(media=item.photo_file_id, caption=text),
            )
        elif item.photo_file_id:
            await bot.edit_message_caption(chat_id=channel, message_id=post, caption=text)
        else:
            await bot.edit_message_text(text, chat_id=channel, message_id=post)
    except TelegramAPIError as exc:
        if isinstance(exc, TelegramBadRequest) and "message is not modified" in exc.message.lower():
            return True
        logger.warning("Не удалось обновить публикацию находки №%s: %s", item.id, exc)
        return False
    return True
