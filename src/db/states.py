from aiogram.fsm.state import State, StatesGroup


class ReportStates(StatesGroup):
    waiting_for_title = State()
    waiting_for_description = State()
    waiting_for_category = State()
    waiting_for_date = State()
    waiting_for_location = State()


class SearchStates(StatesGroup):
    waiting_for_type = State()
    waiting_for_category = State()
    waiting_for_location = State()
    waiting_for_radius = State()
    waiting_for_date_from = State()
    waiting_for_date_to = State()
