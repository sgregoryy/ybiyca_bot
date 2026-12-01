from aiogram.fsm.state import StatesGroup, State


class PaymentStates(StatesGroup):
    waiting_for_payment_screenshot = State()
    waiting_for_admin_approval = State()
    waiting_for_payment_method = State()
    waiting_for_payment_confirmation = State()
    waiting_for_email = State()
    waiting_for_service_email = State()
    waiting_for_service_screenshot = State()


class AdminStates(StatesGroup):

    waiting_for_broadcast_message = State()

    waiting_for_tariff_name = State()
    waiting_for_tariff_price = State()
    waiting_for_tariff_duration = State()
    waiting_for_tariff_edit_id = State()
    waiting_for_tariff_field = State()
    waiting_for_tariff_new_value = State()

    waiting_for_payment_method_name = State()
    waiting_for_payment_method_code = State()
    waiting_for_payment_method_modifier = State()
    waiting_for_payment_method_fee = State()
    waiting_for_payment_method_field = State()
    waiting_for_payment_method_new_value = State()

    waiting_for_channel_name = State()
    waiting_for_channel_id = State()
    waiting_for_channel_link = State()
    waiting_for_channel_field = State()
    waiting_for_channel_new_value = State()

    waiting_for_confirmation = State()
    
    waiting_for_welcome_message = State()

    waiting_for_sponsor_name = State()
    waiting_for_sponsor_id = State()
    waiting_for_sponsor_link = State()
    waiting_for_sponsor_id_new = State()
    waiting_for_sponsor_link_new = State()

    waiting_for_svc_name = State()
    waiting_for_svc_description = State()
    waiting_for_svc_price = State()
    waiting_for_svc_url = State()
    waiting_for_svc_login = State()
    waiting_for_svc_password = State()
    waiting_for_svc_value = State()
    waiting_for_repair_price = State()
    waiting_for_repair_track = State()
    waiting_for_repair_search = State()
    waiting_for_repair_note = State()
    waiting_for_repair_warranty = State()

    waiting_for_user_query = State()
    waiting_for_ext_days = State()
    waiting_for_gift_days = State()

    waiting_for_promo_code = State()
    waiting_for_promo_value = State()
    waiting_for_promo_limit = State()
    waiting_for_promo_days = State()

    waiting_for_staff_id = State()


class PromoStates(StatesGroup):
    waiting_code = State()


# Тексты кнопок главного меню (reply-клавиатура): в состояниях ввода их нельзя принимать за введённый текст
MENU_BUTTON_TEXTS = ("💼 Тарифы", "📺 Подписки", "📺 Подписка", "🧩 Услуги", "ℹ️ Информация")
