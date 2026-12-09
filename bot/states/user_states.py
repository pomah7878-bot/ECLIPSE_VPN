from aiogram.fsm.state import State, StatesGroup

class UserStates(StatesGroup):
    # Example state
    waiting_for_vpn_key = State()

class SupportUserStates(StatesGroup):
    waiting_for_message = State()

class RenameKey(StatesGroup):
    waiting_for_name = State()

class ReplaceKey(StatesGroup):
    users_server = State()
    users_inbound = State()
    confirm = State()

class NewKeyConfig(StatesGroup):
    waiting_for_server = State()
    waiting_for_inbound = State()

class PromoInput(StatesGroup):
    waiting_for_code = State()
class BalanceTopupCustom(StatesGroup):
    waiting_for_amount = State()
class StartStates(StatesGroup):
    choosing_language = State()
class GateSettings(StatesGroup):
    waiting_for_channel = State()

class TrialPhoneVerification(StatesGroup):
    waiting_for_contact = State()

class PhoneLinking(StatesGroup):
    waiting_for_contact = State()


class SiteLinkStates(StatesGroup):
    confirm = State()
