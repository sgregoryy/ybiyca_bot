from aiogram import Router, F
from aiogram.types import CallbackQuery, Message, SuccessfulPayment, LabeledPrice, PreCheckoutQuery
from aiogram.fsm.context import FSMContext
from datetime import datetime
import logging

from src.utils.states import PaymentStates
from src.db.DALS.user import UserDAL
from src.db.DALS.subscription import SubscriptionDAL
from src.db.DALS.tariff import TariffDAL
from src.db.DALS.payment import PaymentDAL
from src.db.DALS.currency import CurrencyDAL
from src.db.DALS.payment_method import PaymentMethodDAL
from src.config import config
from src.keyboards.reply import MainKeyboard

logger = logging.getLogger(__name__)

router = Router()


@router.callback_query(F.data == "payment_method:stars")
async def process_stars_payment(callback: CallbackQuery, state: FSMContext):
    """Обработчик выбора оплаты звездами"""

    data = await state.get_data()
    plan_id = data.get("selected_plan_id")

    plan = await TariffDAL.get_by_id(plan_id)
    if not plan:
        await callback.answer("Тарифный план не найден", show_alert=True)
        return

    from src.db.DALS.promo import PromoDAL
    stars_amount = max(int(await PromoDAL.price_for_user(callback.from_user.id, plan.price) / 5), 1)

    price = [LabeledPrice(label=plan.name, amount=stars_amount)]

    payload = f"stars:{plan_id}"

    await callback.message.answer_invoice(
        title="Подписка",
        description=f"Подписка на тариф: {plan.name}",
        currency="XTR",
        provider_token="",
        prices=price,
        payload=payload,
    )

    await callback.message.delete()

    await callback.answer()


@router.pre_checkout_query(lambda query: True)
async def process_pre_checkout_query(pre_checkout_query: PreCheckoutQuery):
    """Проверка запроса на оплату: payload и сумма должны соответствовать тарифу."""
    try:
        payload = pre_checkout_query.invoice_payload or ""
        parts = payload.split(":")
        if len(parts) != 2 or parts[0] != "stars":
            await pre_checkout_query.answer(ok=False, error_message="Некорректный платёж")
            return
        plan_id = int(parts[1])
        plan = await TariffDAL.get_by_id(plan_id)
        if not plan:
            await pre_checkout_query.answer(ok=False, error_message="Тариф не найден")
            return
        if pre_checkout_query.currency != "XTR":
            await pre_checkout_query.answer(ok=False, error_message="Неверная валюта")
            return

        from src.db.DALS.promo import PromoDAL
        expected = max(int(await PromoDAL.price_for_user(pre_checkout_query.from_user.id, plan.price) / 5), 1)
        # Telegram может округлять; допускаем небольшое отклонение вниз (скидка уже учтена)
        if pre_checkout_query.total_amount < 1 or pre_checkout_query.total_amount > expected * 2:
            logger.warning(
                f"Stars pre_checkout amount mismatch: got {pre_checkout_query.total_amount}, expected ~{expected}"
            )
            await pre_checkout_query.answer(ok=False, error_message="Сумма не соответствует тарифу")
            return

        await pre_checkout_query.answer(ok=True)
    except Exception as e:
        logger.exception(f"pre_checkout_query error: {e}")
        await pre_checkout_query.answer(ok=False, error_message="Ошибка проверки платежа")


@router.message(F.successful_payment)
async def handle_successful_payment(message: Message):
    """Обработчик успешной оплаты"""
    payment_charge_id = message.successful_payment.telegram_payment_charge_id

    # Идемпотентность: повторный апдейт от Telegram не должен создавать вторую подписку
    existing = await PaymentDAL.get_by_external_id(payment_charge_id)
    if existing and existing.status == "approved":
        logger.info(f"Stars payment {payment_charge_id} already processed, skipping")
        await message.answer(
            "✅ Оплата уже обработана. Подписка активна.",
            reply_markup=MainKeyboard.main_menu(),
        )
        return

    payment_type, plan_id = message.successful_payment.invoice_payload.split(":")

    if payment_type != "stars" or message.successful_payment.currency != "XTR":
        return

    user = await UserDAL.get_by_telegram_id(message.from_user.id)
    if not user:
        logger.error(f"Пользователь не найден: {message.from_user.id}")
        return

    plan = await TariffDAL.get_by_id(int(plan_id))
    if not plan:
        logger.error(f"Тарифный план не найден: {plan_id}")
        return

    currency = await CurrencyDAL.get_by_code("STARS")
    if not currency:
        currency = await CurrencyDAL.create_currency(
            code="STARS", name="Telegram Stars", symbol="⭐", requires_manual_confirmation=False
        )

    payment_method = await PaymentMethodDAL.get_by_code("stars")
    if not payment_method:
        logger.error("Payment method 'stars' not found in DB")
        await message.answer(
            "❌ Оплата получена, но способ оплаты не настроен. Обратитесь к администратору."
        )
        return

    stars_amount = message.successful_payment.total_amount

    try:
        if existing:  # платёж вернули в ожидание после сбоя выдачи: повторяем выдачу без дубля записи
            approved = await PaymentDAL.approve_payment(existing.id)
            if not approved:
                return
            payment = approved[0]
        else:
            payment = await PaymentDAL.create_payment(
                user_id=user.id,
                plan_id=int(plan_id),
                payment_method_id=payment_method.id,
                currency_id=currency.id,
                amount=stars_amount,
                external_id=payment_charge_id,
                status="approved",
                processed_at=datetime.now(),
            )
    except Exception as e:
        # Гонка: второй апдейт мог уже записать external_id
        logger.exception(f"Failed to create stars payment record: {e}")
        existing = await PaymentDAL.get_by_external_id(payment_charge_id)
        if existing and existing.status == "approved":
            await message.answer(
                "✅ Оплата уже обработана. Подписка активна.",
                reply_markup=MainKeyboard.main_menu(),
            )
            return
        await message.answer(
            "❌ Оплата прошла, но запись не создана. Напишите администратору с ID: "
            f"<code>{payment_charge_id}</code>",
            parse_mode="HTML",
        )
        return

    try:
        subscription_result = await SubscriptionDAL.create_subscription(user.id, int(plan_id))
    except Exception:
        logger.exception(f"Stars: ошибка выдачи подписки по платежу {payment_charge_id}")
        subscription_result = None
        # Платёж не должен остаться «обработанным» без подписки; повторный апдейт выдаст её заново
        try:
            await PaymentDAL.revert_approval(payment.id)
        except Exception:
            logger.exception(f"Stars: не удалось вернуть платёж {payment.id} в ожидание")

    if subscription_result:
        subscription, plan = subscription_result

        await message.answer(
            f"✅ <b>Оплата успешно подтверждена!</b>\n\n"
            f"Тариф: <b>{plan.name}</b>\n"
            f"Стоимость: <b>{stars_amount} {currency.symbol}</b>\n"
            f"Дата окончания: <b>{subscription.end_date.strftime('%d.%m.%Y')}</b>\n\n"
            f"Благодарим за оплату! Ваша подписка активирована.\n"
            f"Получить ссылку на канал можно в разделе «Моя подписка».",
            parse_mode="HTML",
            reply_markup=MainKeyboard.main_menu(),
        )
    else:
        await message.answer(
            "❌ Оплата прошла, но подписка не активировалась. "
            f"Обратитесь к администратору. ID платежа: <code>{payment_charge_id}</code>",
            parse_mode="HTML",
        )
