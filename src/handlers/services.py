import html
import re
import time

from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

from src.config import config
from src.utils.roles import staff_ids
from src.db.DALS.service import ServiceDAL, ServiceOrderDAL
from src.filters.sub import SubscriptionFilter
from src.payments.service_orders import create_yookassa_payment, create_crypto_invoice
from src.utils.access_links import notify_admins_access_request, notify_admins_buy_intent
from src.utils.states import PaymentStates

router = Router()

if config.telegram.require_subscription:
    router.message.filter(SubscriptionFilter())
    router.callback_query.filter(SubscriptionFilter())

_last_request: dict[tuple[int, int], float] = {}
_last_intent: dict[tuple[int, int], float] = {}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# Текст согласия перед оплатой — при необходимости поменяйте формулировки здесь.
CONSENT_TEXT = (
    "⚠️ <b>Перед оплатой подтвердите:</b>\n\n"
    "• вам исполнилось 18 лет;\n"
    "• доступ к услуге цифровой: после его выдачи возврат средств не производится;\n"
    "• вы согласны на обработку данных, необходимых для выдачи доступа."
)


def price_text(price: float) -> str:
    return f"{price:g} ₽" if price else "цена по запросу"


def btn(text, data=None, url=None):
    return InlineKeyboardButton(text=text, callback_data=data, url=url)


def user_dict(u) -> dict:
    return {"id": u.id, "first_name": u.first_name, "username": u.username}


def enabled_methods() -> list[tuple[str, str]]:
    methods = []
    if config.payment.manual_payment_enabled:
        methods.append(("manual", "💳 Картой (перевод + скриншот)"))
    if config.payment.youkassa_for_services:
        methods.append(("youkassa", "💰 ЮKassa"))
    if config.payment.cryptobot_enabled:
        methods.append(("cryptobot", "💎 CryptoBot (крипта)"))
    return methods


async def services_keyboard() -> InlineKeyboardMarkup | None:
    services = await ServiceDAL.get_active()
    if not services:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[
        [btn(f"{s.name} · {price_text(s.price)}", f"usvc:{s.id}")] for s in services
    ])


def service_text(service) -> str:
    return (f"🧩 <b>{html.escape(service.name)}</b>\n"
            f"💰 {price_text(service.price)}\n\n{html.escape(service.description or '')}")


def service_markup(service) -> InlineKeyboardMarkup:
    action = (btn(f"💳 Оплатить {service.price:g} ₽", f"usbuy:{service.id}") if service.price
              else btn("🔑 Запросить доступ", f"usreq:{service.id}"))
    return InlineKeyboardMarkup(inline_keyboard=[[action], [btn("◀️ Назад", "usvc_back")]])


@router.message(F.text == "🧩 Услуги")
async def show_services(message: Message):
    kb = await services_keyboard()
    if not kb:
        await message.answer("Услуги пока не добавлены.")
        return
    await message.answer("🧩 <b>Наши услуги</b>\nВыберите, чтобы узнать подробнее:", reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("usvc:"))
async def show_service(callback: CallbackQuery):
    service = await ServiceDAL.get_by_id(int(callback.data.split(":")[1]))
    if not service or not service.is_active:
        await callback.answer("Услуга недоступна", show_alert=True)
        return
    await callback.message.edit_text(service_text(service), reply_markup=service_markup(service), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "usvc_back")
async def services_back(callback: CallbackQuery):
    kb = await services_keyboard()
    if kb:
        await callback.message.edit_text("🧩 <b>Наши услуги</b>\nВыберите, чтобы узнать подробнее:",
                                         reply_markup=kb, parse_mode="HTML")
    await callback.answer()


# ---------- «по запросу» (цена 0) ----------
@router.callback_query(F.data.startswith("usreq:"))
async def request_access(callback: CallbackQuery):
    service_id = int(callback.data.split(":")[1])
    service = await ServiceDAL.get_by_id(service_id)
    if not service or not service.is_active:
        await callback.answer("Услуга недоступна", show_alert=True)
        return
    key = (callback.from_user.id, service_id)
    if time.time() - _last_request.get(key, 0) < 60:
        await callback.answer("Запрос уже отправлен, подождите минуту", show_alert=True)
        return
    _last_request[key] = time.time()
    sent = await notify_admins_access_request(callback.bot, user_dict(callback.from_user), service)
    await callback.answer("✅ Запрос отправлен! Мастер свяжется с вами." if sent
                          else "Не удалось отправить запрос, попробуйте позже", show_alert=True)


# ---------- покупка ----------
@router.callback_query(F.data.startswith("usbuy:"))
async def consent_screen(callback: CallbackQuery):
    service = await ServiceDAL.get_by_id(int(callback.data.split(":")[1]))
    if not service or not service.is_active or not service.price:
        await callback.answer("Услуга недоступна", show_alert=True)
        return
    if not enabled_methods():
        await callback.answer("Оплата сейчас недоступна. Напишите администратору.", show_alert=True)
        return

    # Сообщаем админам в ЛС, что клиент хочет купить (не чаще раза в 5 минут на услугу)
    key = (callback.from_user.id, service.id)
    if time.time() - _last_intent.get(key, 0) > 300:
        _last_intent[key] = time.time()
        await notify_admins_buy_intent(callback.bot, user_dict(callback.from_user), service)

    await callback.message.edit_text(
        f"🧩 <b>{html.escape(service.name)}</b>\nК оплате: <b>{service.price:g} ₽</b>\n\n{CONSENT_TEXT}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [btn("✅ Согласен, выбрать способ оплаты", f"usok:{service.id}")],
            [btn("◀️ Назад", f"usvc:{service.id}")],
        ]),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("usok:"))
async def choose_method(callback: CallbackQuery):
    service = await ServiceDAL.get_by_id(int(callback.data.split(":")[1]))
    if not service or not service.is_active or not service.price:
        await callback.answer("Услуга недоступна", show_alert=True)
        return
    methods = enabled_methods()
    if not methods:
        await callback.answer("Оплата сейчас недоступна. Напишите администратору.", show_alert=True)
        return
    rows = [[btn(label, f"uspay:{service.id}:{code}")] for code, label in methods]
    rows.append([btn("◀️ Назад", f"usvc:{service.id}")])
    await callback.message.edit_text(
        f"🧩 <b>{html.escape(service.name)}</b>\nК оплате: <b>{service.price:g} ₽</b>\n\nВыберите способ оплаты:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("uspay:"))
async def start_payment(callback: CallbackQuery, state: FSMContext):
    _, sid, method = callback.data.split(":")
    service = await ServiceDAL.get_by_id(int(sid))
    if not service or not service.is_active or not service.price or method not in dict(enabled_methods()):
        await callback.answer("Способ оплаты недоступен", show_alert=True)
        return

    if method == "youkassa":
        await state.set_state(PaymentStates.waiting_for_service_email)
        await state.update_data(service_id=service.id)
        await callback.message.answer("Введите e-mail для отправки чека:")
        await callback.answer()
        return

    order = await ServiceOrderDAL.create(service.id, user_dict(callback.from_user), service.price, method)

    if method == "manual":
        await state.set_state(PaymentStates.waiting_for_service_screenshot)
        await state.update_data(order_id=order.id)
        await callback.message.edit_text(
            f"Вы выбрали: <b>{html.escape(service.name)}</b>\nСумма к оплате: <b>{service.price:g} ₽</b>\n\n"
            f"{'📱 <b>Телефон:</b>' if str(config.payment.manual_card_number).startswith('+') else '💳 <b>Номер карты:</b>'} <code>{html.escape(config.payment.manual_card_number)}</code>\n"
            f"{('🏦 <b>Банк:</b> ' + html.escape(config.payment.manual_bank_name) + '\n') if config.payment.manual_bank_name else ''}"
            f"👤 <b>Получатель:</b> {html.escape(config.payment.manual_recipient_name)}\n\n"
            "После оплаты отправьте сюда скриншот или фото чека. Мастер проверит и откроет доступ.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[btn("❌ Отмена", "usbuy_cancel")]]),
        )
    elif method == "cryptobot":
        created = await create_crypto_invoice(order, service.name)
        if not created:
            await callback.answer("Ошибка при создании платежа. Попробуйте позже.", show_alert=True)
            return
        url, usdt = created
        await callback.message.edit_text(
            f"💎 <b>Оплата через CryptoBot</b>\n\nУслуга: <b>{html.escape(service.name)}</b>\n"
            f"К оплате: <b>{usdt} USDT</b>\n\nПосле оплаты придёт подтверждение автоматически.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[btn(f"💰 Оплатить {usdt} USDT", url=url)]]),
        )
    await callback.answer()


@router.callback_query(F.data == "usbuy_cancel")
async def cancel_buy(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text("Оплата отменена.")
    await callback.answer()


@router.message(PaymentStates.waiting_for_service_email)
async def got_email(message: Message, state: FSMContext):
    email = (message.text or "").strip()
    if not EMAIL_RE.match(email):
        await message.answer("Похоже, e-mail указан неверно. Введите ещё раз:")
        return
    data = await state.get_data()
    service = await ServiceDAL.get_by_id(data.get("service_id", 0))
    await state.clear()
    if not service or not service.is_active:
        await message.answer("Услуга недоступна")
        return
    order = await ServiceOrderDAL.create(service.id, user_dict(message.from_user), service.price, "youkassa")
    url = await create_yookassa_payment(order, service.name, email)
    if not url:
        await message.answer("Ошибка при создании платежа. Попробуйте позже.")
        return
    await message.answer(
        f"💰 <b>Оплата через ЮKassa</b>\n\nУслуга: <b>{html.escape(service.name)}</b>\n"
        f"Сумма: <b>{service.price:g} ₽</b>\n\nПосле оплаты придёт подтверждение автоматически.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[btn(f"💰 Оплатить {service.price:g} ₽", url=url)]]),
    )


@router.message(PaymentStates.waiting_for_service_screenshot, F.photo)
async def got_screenshot(message: Message, state: FSMContext):
    data = await state.get_data()
    order = await ServiceOrderDAL.get(data.get("order_id", 0))
    await state.clear()
    if not order or order.status != "pending":
        await message.answer("Заказ не найден или уже обработан.")
        return
    await ServiceOrderDAL.update(order.id, screenshot_file_id=message.photo[-1].file_id)
    service = await ServiceDAL.get_by_id(order.service_id)

    username = f"@{order.username}" if order.username else "без username"
    caption = (f"💳 <b>Оплата услуги картой</b>\n\n🧩 {html.escape(service.name if service else '?')}\n"
               f"💵 {order.amount:g} ₽\n👤 {html.escape(order.full_name or '')} ({html.escape(username)})\n"
               f"🆔 Заказ #{order.id}")
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        btn("✅ Подтвердить", f"svco:ok:{order.id}"), btn("❌ Отклонить", f"svco:no:{order.id}")]])
    sent = 0
    for admin_id in await staff_ids("services"):
        try:
            await message.bot.send_photo(admin_id, order.screenshot_file_id, caption=caption,
                                         parse_mode="HTML", reply_markup=markup)
            sent += 1
        except Exception:
            pass
    await message.answer("✅ Скриншот получен. Мастер проверит оплату и откроет доступ." if sent
                         else "Не удалось передать чек мастеру. Напишите администратору.")


@router.message(PaymentStates.waiting_for_service_screenshot)
async def screenshot_expected(message: Message):
    await message.answer("Отправьте, пожалуйста, скриншот или фото чека (изображением).")
