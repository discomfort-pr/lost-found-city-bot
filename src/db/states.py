from aiogram.fsm.state import State, StatesGroup


class FoundFlow(StatesGroup):
    category = State()
    photo = State()
    description = State()
    hidden_detail = State()
    location = State()
    confirm = State()


class LostFlow(StatesGroup):
    category = State()
    description = State()
    location = State()
    confirm = State()


class ClaimFlow(StatesGroup):
    waiting_claim_text = State()


class BrowseFlow(StatesGroup):
    location = State()
    results = State()


class EditFlow(StatesGroup):
    value = State()


class DeleteFlow(StatesGroup):
    confirm = State()
