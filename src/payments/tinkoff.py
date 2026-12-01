import logging
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from hmac import compare_digest
from typing import Dict, List, Optional, Tuple

import aiohttp
from fastapi import HTTPException
from src.db.models import TariffPlan
from src.config import config

from src.db.DALS.payment import PaymentDAL
from src.db.DALS.user import UserDAL
from src.db.DALS.subscription import SubscriptionDAL
from src.db.DALS.payment_method import PaymentMethodDAL
from aiogram import Bot
from aiogram.types import CallbackQuery, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

logger = logging.getLogger(__name__)


def get_token(data: dict) -> str:
    """Генерация токена для запроса Init (Password входит в хэш, в тело запроса не кладём)."""
    data_sorted = sorted(data.keys())
    token_concat = "".join(str(data[field]) for field in data_sorted)
    return sha256(token_concat.encode()).hexdigest()


async def create_payment(
    amount: float, order_id: int, email: str, description: str = "Оплата подписки"
) -> Optional[Dict]:
    """
    Создание платежа в Tinkoff

    Args:
        amount: Сумма платежа
        order_id: ID заказа/платежа в нашей БД
        email: Email пользователя
        description: Описание платежа

    Returns:
        Данные для перенаправления на оплату или None в случае ошибки
    """
    if not config.payment.tinkoff_enabled:
        logger.error("Tinkoff payment method is disabled")
        return None

    moscow_tz = timezone(timedelta(hours=3))
    redirect_due_date = datetime.now(moscow_tz) + timedelta(minutes=10)
    redirect_due_date_str = redirect_due_date.strftime("%Y-%m-%dT%H:%M:%S+03:00")

    amount_kopeks = int(amount * 100)

    # Password только для подписи, в JSON Init не отправляем
    token_data = {
        "TerminalKey": config.payment.tinkoff_terminal_key,
        "Amount": amount_kopeks,
        "OrderId": str(order_id),
        "Description": description,
        "Password": config.payment.tinkoff_secret_key,
        "RedirectDueDate": redirect_due_date_str,
    }

    payment_items = [
        {
            "Name": f"Подписка на {description}",
            "Price": amount_kopeks,
            "Quantity": 1,
            "Amount": amount_kopeks,
            "Tax": "none",
            "PaymentMethod": "full_prepayment",
            "PaymentObject": "service",
            "MeasurementUnit": "0",
        }
    ]

    data = {
        "TerminalKey": config.payment.tinkoff_terminal_key,
        "Amount": amount_kopeks,
        "OrderId": str(order_id),
        "Description": description,
        "RedirectDueDate": redirect_due_date_str,
        "Receipt": {"FfdVersion": "1.2", "Email": email, "Taxation": "patent", "Items": payment_items},
        "Token": get_token(token_data),
    }

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                url="https://securepay.tinkoff.ru/v2/Init", json=data, headers={"Content-Type": "application/json"}
            ) as response:
                if response.status == 200:
                    result = await response.json()

                    if result.get("Status") == "NEW" and result.get("Success"):
                        logger.info("Tinkoff payment created for order %s", order_id)
                        return result
                    else:
                        logger.error("Tinkoff payment init failed for order %s", order_id)
                        return None
                else:
                    logger.error("Tinkoff API response status: %s", response.status)
                    return None
    except Exception as e:
        logger.error(f"Error creating Tinkoff payment: {e}")
        return None


def get_token_verify(data: dict) -> str:
    """
    Генерация токена для проверки подписи уведомления.
    По документации Tinkoff: все корневые поля кроме Token и вложенных объектов + Password.
    """
    password = config.payment.tinkoff_secret_key
    pairs = []
    for key, value in data.items():
        if key == "Token":
            continue
        if isinstance(value, (dict, list)):
            continue
        # bool -> true/false lowercase как в API
        if isinstance(value, bool):
            pairs.append((key, "true" if value else "false"))
        elif value is None:
            continue
        else:
            pairs.append((key, str(value)))
    pairs.append(("Password", password))
    pairs.sort(key=lambda x: x[0])
    values_concat = "".join(v for _, v in pairs)
    return sha256(values_concat.encode()).hexdigest()


async def verify_notification(data: dict) -> bool:
    """
    Проверка подписи уведомления от Tinkoff
    """
    received_token = data.get("Token")
    if not received_token:
        logger.error("Token missing in Tinkoff notification")
        return False

    calculated_token = get_token_verify(data)
    if not compare_digest(str(received_token), calculated_token):
        logger.error("Tinkoff notification signature mismatch")
        return False

    return True


async def process_payment_notification(notification_data: dict) -> bool:
    """
    Обработка уведомления о платеже от Tinkoff
    """
    try:
        if not await verify_notification(notification_data):
            logger.error("Invalid Tinkoff notification signature")
            return False

        order_id = int(notification_data.get("OrderId", 0))
        payment_id = notification_data.get("PaymentId", "")
        status = notification_data.get("Status", "")
        success = notification_data.get("Success", False)
        amount_kopeks = notification_data.get("Amount")

        logger.info(f"Processing Tinkoff payment notification: OrderId={order_id}, Status={status}, Success={success}")

        if success and status == "CONFIRMED":
            payment = await PaymentDAL.get_by_id(order_id)

            if not payment:
                logger.error(f"Payment {order_id} not found")
                return False

            if payment.status == "approved":
                logger.info(f"Tinkoff payment {order_id} already processed, skipping duplicate notification")
                return True

            # Сверка суммы (копейки)
            if amount_kopeks is None:
                logger.warning("Tinkoff: notification missing amount")
                return False
            if amount_kopeks is not None:
                try:
                    expected = round(float(payment.amount) * 100)
                    if int(amount_kopeks) != expected:
                        logger.warning(
                            f"Tinkoff amount mismatch order={order_id}: got {amount_kopeks}, expected {expected}"
                        )
                        return False
                except (TypeError, ValueError):
                    logger.warning("Tinkoff: invalid amount")
                    return False

            # Атомарное одобрение
            payment_result = await PaymentDAL.approve_payment(order_id)
            if not payment_result:
                # Уже обработан параллельным вебхуком
                logger.info(f"Tinkoff payment {order_id} already approved concurrently")
                return True

            payment, user, plan, currency, payment_method = payment_result

            if payment_id:
                try:
                    await PaymentDAL.update_payment(payment_id=order_id, external_id=str(payment_id))
                except Exception:
                    logger.exception(f"Tinkoff: не удалось сохранить external_id для платежа {order_id}")

            try:
                subscription_result = await SubscriptionDAL.create_subscription(user.id, plan.id)
            except Exception:
                logger.exception(f"Tinkoff: ошибка выдачи подписки по платежу {order_id}")
                subscription_result = None

            if subscription_result:
                subscription, plan = subscription_result

                try:
                    bot = Bot(token=config.telegram.token)
                    try:
                        await bot.send_message(
                            chat_id=user.user_id,
                            text=(
                                f"✅ <b>Оплата успешно подтверждена!</b>\n\n"
                                f"Тариф: <b>{plan.name}</b>\n"
                                f"Сумма: <b>{payment.amount}₽</b>\n"
                                f"Дата окончания: <b>{subscription.end_date.strftime('%d.%m.%Y')}</b>\n\n"
                                f"Благодарим за оплату! Ваша подписка активирована.\n"
                                f"Получить ссылку на канал можно в разделе «Моя подписка»."
                            ),
                            parse_mode="HTML",
                        )
                    finally:
                        await bot.session.close()
                except Exception as e:
                    logger.error(f"Error sending notification to user {user.user_id}: {e}")

                logger.info(f"Successfully processed Tinkoff payment {order_id} for user {user.user_id}")
                return True
            else:
                logger.error(f"Failed to create subscription for payment {order_id}")
                # Оплата не должна остаться «обработанной» без подписки: следующее уведомление повторит выдачу
                await PaymentDAL.revert_approval(order_id)
                return False
        else:
            # Подпись уже проверена: это штатный статус (NEW, AUTHORIZED, REJECTED...), подтверждаем получение,
            # чтобы Tinkoff не слал повторы. Доступ при этом не выдаётся.
            logger.info(f"Tinkoff payment {order_id} not confirmed: Status={status}, Success={success}")
            return True

    except Exception as e:
        logger.error(f"Error processing Tinkoff payment notification: {e}")
        return False


async def tinkoff_payment_route(callback: CallbackQuery, plan: TariffPlan, default_currency, final_price):
    """
    Обработка платежа через Тинькофф
    """
    if not config.payment.tinkoff_enabled:
        await callback.answer("Оплата через Тинькофф временно недоступна", show_alert=True)
        return

    user = await UserDAL.get_or_create(
        telegram_id=callback.from_user.id,
        username=callback.from_user.username,
        full_name=f"{callback.from_user.first_name} {callback.from_user.last_name or ''}",
    )

    payment_method = await PaymentMethodDAL.get_by_code("tinkoff")
    if not payment_method:
        logger.error("Payment method 'tinkoff' not found in DB")
        await callback.answer("Способ оплаты не настроен", show_alert=True)
        return

    payment_record = await PaymentDAL.create_payment(
        user_id=user.id,
        plan_id=plan.id,
        payment_method_id=payment_method.id,
        currency_id=default_currency.id,
        amount=final_price,
    )

    description = f"Оплата тарифа {plan.name}"
    # Email обязателен для чека; заглушка, если у пользователя нет
    email = "user@telegram.bot"

    payment_data = await create_payment(
        amount=final_price,
        order_id=payment_record.id,
        email=email,
        description=description,
    )

    if not payment_data:
        await callback.answer("Ошибка при создании платежа. Попробуйте позже.", show_alert=True)
        await PaymentDAL.cancel_payment(payment_record.id)
        return

    payment_url = payment_data.get("PaymentURL")
    if not payment_url:
        await callback.answer("Ошибка при получении ссылки на оплату", show_alert=True)
        await PaymentDAL.cancel_payment(payment_record.id)
        return

    tinkoff_payment_id = payment_data.get("PaymentId")
    if tinkoff_payment_id:
        await PaymentDAL.update_payment(payment_id=payment_record.id, external_id=str(tinkoff_payment_id))

    builder = InlineKeyboardBuilder()
    builder.add(InlineKeyboardButton(text=f"💰 Оплатить {final_price}₽", url=payment_url))
    builder.add(InlineKeyboardButton(text="❌ Отменить", callback_data="cancel_payment"))
    builder.adjust(1)

    await callback.message.edit_text(
        f"💰 <b>Оплата через Тинькофф</b>\n\n"
        f"Тариф: <b>{plan.name}</b>\n"
        f"Сумма к оплате: <b>{final_price}₽</b>\n\n"
        f"Для оплаты нажмите на кнопку ниже. После успешной оплаты подписка будет активирована автоматически.",
        reply_markup=builder.as_markup(),
        parse_mode="HTML",
    )
