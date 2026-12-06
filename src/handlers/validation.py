from aiogram.types import Message


def input_text(message: Message) -> str:
    """Вернуть текст поля или пустую строку, если сообщение не подходит."""
    text = (message.text or "").strip()
    if text.startswith("/") or "\x00" in text:
        return ""
    return text


def valid_location(message: Message) -> bool:
    point = message.location
    return point is not None and -90 <= point.latitude <= 90 and -180 <= point.longitude <= 180


async def request_location(message: Message) -> None:
    await message.answer("Пришлите точку на карте через скрепку → Геопозиция. Отмена — /cancel.")
