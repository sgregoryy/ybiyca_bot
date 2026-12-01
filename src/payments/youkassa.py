import asyncio
import uuid
import logging
from typing import Optional, Dict, Tuple

from src.db.DALS.payment_method import PaymentMethodDAL
from src.config import config

from src.db.models import TariffPlan
from src.db.DALS.payment import PaymentDAL
from src.db.DALS.user import UserDAL
from src.db.DALS.subscription import SubscriptionDAL
from src.db.DALS.currency import CurrencyDAL

from datetime import datetime
from aiogram import Bot
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from yookassa import Configuration, Payment

bot = Bot(token=config.telegram.token)

logger = logging.getLogger(__name__)


def _return_url() -> str:
    """Куда ЮKassa вернёт клиента после оплаты. Нужен абсолютный URL со схемой."""
    base = (config.webapp.webhook_base_url or "").rstrip("/")
    if base.startswith(("http://", "https://")):
        return f"{base}/payments/youkassa/return"
    from src.utils import runtime
    return f"https://t.me/{runtime.bot_username}" if runtime.bot_username else "https://t.me/"


async def create_payment(
    amount: float, user_id: int, plan_id: int, email: str = 'example@mail.com', description: str = "Оплата подписки"
) -> Optional[Dict]:
    """
    Создание платежа в YooKassa

    Args:
        amount: Сумма платежа
        user_id: ID пользователя в базе данных
        plan_id: ID тарифного плана
        email: Email пользователя (опционально)
        description: Описание платежа

    Returns:
        Данные для перенаправления на оплату или None в случае ошибки
    """
    try:
        Configuration.account_id = config.payment.youkassa_shop_id
        Configuration.secret_key = config.payment.youkassa_secret_key

        idempotence_key = str(uuid.uuid4())

        payment_data = {
            "amount": {"value": str(amount), "currency": "RUB"},
            "confirmation": {
                "type": "redirect",
                "return_url": _return_url(),
            },
            "capture": True,
            "description": description,
            "metadata": {"user_id": user_id, "plan_id": plan_id},
        }


        payment_data["receipt"] = {
            "customer": {"email": email},
            "items": [
                {
                    "description": description,
                    "quantity": "1",
                    "amount": {"value": str(amount), "currency": "RUB"},
                    "vat_code": 1,
                    "payment_subject": "service",
                    "payment_mode": "full_prepayment",
                }
            ],
        }
        payment_response = Payment.create(payment_data, idempotence_key)
        logger.info(payment_response.id)
        if payment_response.confirmation and payment_response.confirmation.confirmation_url:
            return {
                "confirmation_url": payment_response.confirmation.confirmation_url,
                "payment_id": payment_response.id,
            }
        else:
            logger.error(f"No confirmation URL in YooKassa response: {payment_response}")
            return None

    except Exception as e:
        logger.error(f"Error creating YooKassa payment: {e}")
        return None


_notification_locks: Dict[str, asyncio.Lock] = {}


async def process_payment_notification(notification_data: dict) -> bool:
    """Повторные/параллельные уведомления об одном платеже обрабатываются строго по очереди,
    иначе два одновременных вебхука могут оба не найти локальный платёж и дважды выдать подписку."""
    obj = notification_data.get("object") if isinstance(notification_data, dict) else None
    key = str((obj or {}).get("id") or "")
    if not key:
        return await _process_payment_notification(notification_data)
    lock = _notification_locks.setdefault(key, asyncio.Lock())
    try:
        async with lock:
            return await _process_payment_notification(notification_data)
    finally:
        if not lock.locked() and len(_notification_locks) > 200:
            _notification_locks.pop(key, None)


async def _process_payment_notification(notification_data: dict) -> bool:
    """
    Обработка уведомления о платеже от YooKassa

    Args:
        notification_data: Данные уведомления

    Returns:
        True если платеж успешно обработан, False в противном случае
    """
    try:
        from src.payments.service_orders import handle_yookassa_notification
        service_result = await handle_yookassa_notification(notification_data)
        if service_result is not None:  # это оплата услуги, а не подписки
            return service_result

        if notification_data.get("event") != "payment.succeeded":
            # Штатное событие (payment.canceled, refund.succeeded...): подтверждаем получение, чтобы не было повторов
            logger.info(f"Ignoring YooKassa event: {notification_data.get('event')}")
            return True

        payment_data = notification_data.get("object")
        if not payment_data:
            logger.error("No payment data in YooKassa notification")
            return False

        if payment_data.get("status") != "succeeded" or not payment_data.get("paid"):
            logger.info("YooKassa payment not succeeded")
            return False

        metadata = payment_data.get("metadata", {})
        user_id = metadata.get("user_id")
        plan_id = metadata.get("plan_id")

        if not user_id or not plan_id:
            logger.error(f"Missing user_id or plan_id in YooKassa payment metadata: {metadata}")
            return False

        user = await UserDAL.get_by_id(int(user_id))
        if not user:
            logger.error(f"User {user_id} not found")
            return False

        amount = float(payment_data.get("amount", {}).get("value", 0))
        payment_id = payment_data.get("id", "")

        # Подписи у уведомлений ЮKassa нет, поэтому перепроверяем платёж в самой ЮKassa
        try:
            import asyncio
            Configuration.account_id = config.payment.youkassa_shop_id
            Configuration.secret_key = config.payment.youkassa_secret_key
            real = await asyncio.to_thread(Payment.find_one, payment_id)
            real_meta = dict(getattr(real, "metadata", None) or {})
            if (getattr(real, "status", None) != "succeeded" or not getattr(real, "paid", False)
                    or str(real_meta.get("user_id")) != str(user_id) or str(real_meta.get("plan_id")) != str(plan_id)):
                logger.warning(f"YooKassa: платёж {payment_id} не прошёл проверку в API, уведомление игнорируем")
                return False
            amount = float(real.amount.value)
        except Exception as e:
            logger.error(f"YooKassa: не удалось проверить платёж {payment_id}: {e}")
            return False

        payment = await PaymentDAL.get_by_external_id(payment_id)

        if payment and payment.status == "approved":
            logger.info(f"YooKassa payment {payment_id} already processed, skipping duplicate notification")
            return True

        if payment:
            # Сверка суммы с локальной записью
            if abs(float(payment.amount) - amount) > 0.01:
                logger.warning(
                    f"YooKassa amount mismatch payment={payment.id}: local={payment.amount} got={amount}"
                )
                return False
            # Атомарное одобрение (не продлевает подписку дважды)
            approved = await PaymentDAL.approve_payment(payment.id)
            if not approved:
                logger.info(f"YooKassa payment {payment_id} already approved concurrently")
                return True
        else:
            currency = await CurrencyDAL.get_by_code("RUB")
            if not currency:
                logger.error("RUB currency not found")
                return False

            payment_method = await PaymentMethodDAL.get_by_code("youkassa")
            if not payment_method:
                logger.error("Payment method 'youkassa' not found in DB")
                return False

            payment = await PaymentDAL.create_payment(
                user_id=int(user.id),
                plan_id=int(plan_id),
                payment_method_id=payment_method.id,
                currency_id=currency.id,
                amount=amount,
                external_id=payment_id,
                status="approved",
                processed_at=datetime.now(),
            )

        try:
            subscription_result = await SubscriptionDAL.create_subscription(int(user.id), int(plan_id))
        except Exception:
            logger.exception(f"YooKassa: ошибка выдачи подписки по платежу {payment_id}")
            subscription_result = None

        if subscription_result:
            subscription, plan = subscription_result

            try:
                await bot.send_message(
                    chat_id=user.user_id,
                    text=(
                        f"✅ <b>Оплата успешно подтверждена!</b>\n\n"
                        f"Тариф: <b>{plan.name}</b>\n"
                        f"Сумма: <b>{amount}₽</b>\n"
                        f"Дата окончания: <b>{subscription.end_date.strftime('%d.%m.%Y')}</b>\n\n"
                        f"Благодарим за оплату! Ваша подписка активирована.\n"
                        f"Получить ссылку на канал можно в разделе «Моя подписка»."
                    ),
                    parse_mode="HTML",
                )
            except Exception as e:
                logger.error(f"Error sending notification to user {user.user_id}: {e}")

            logger.info(f"Successfully processed YooKassa payment {payment_id} for user {user.user_id}")
            return True
        else:
            logger.error(f"Failed to create subscription for YooKassa payment {payment_id}")
            # Следующее уведомление повторит выдачу, а не ответит «уже обработан»
            await PaymentDAL.revert_approval(payment.id)
            return False

    except Exception as e:
        logger.error(f"Error processing YooKassa payment notification: {e}")
        return False


async def yookassa_payment_route(callback: Message, plan: TariffPlan, default_currency, final_price, email):
    user = await UserDAL.get_or_create(
        telegram_id=callback.from_user.id,
        username=callback.from_user.username,
        full_name=f"{callback.from_user.first_name} {callback.from_user.last_name or ''}",
    )

    payment_method = await PaymentMethodDAL.get_by_code('youkassa')
    
    payment_record = await PaymentDAL.create_payment(
        user_id=user.id, plan_id=plan.id, currency_id=default_currency.id, amount=final_price, payment_method_id=payment_method.id
    )

    payment_result = await create_payment(
        amount=final_price,
        user_id=user.id,  # DB id, not Telegram id — metadata используется в вебхуке
        plan_id=plan.id,
        description=f"Оплата тарифа {plan.name}",
        email=email
    )

    if not payment_result:
        await callback.answer("Ошибка при создании платежа. Попробуйте позже.", show_alert=True)
        await PaymentDAL.cancel_payment(payment_record.id)
        return

    # Properly handle the result as a dictionary
    if "payment_id" in payment_result:
        r = await PaymentDAL.update_payment(payment_id=payment_record.id, external_id=payment_result['payment_id'])
        logger.info(f'result {r.external_id}')
        payment_url = payment_result["confirmation_url"]
        
    else:
        logger.error(f"Error creating YouKassa payment: {payment_result}")
        await callback.answer("Ошибка при создании платежа. Попробуйте позже.", show_alert=True)
        await PaymentDAL.cancel_payment(payment_record.id)
        return
    builder = InlineKeyboardBuilder()
    builder.add(InlineKeyboardButton(text=f"💰 Оплатить {final_price}₽", url=payment_url))
    builder.add(InlineKeyboardButton(text="❌ Отменить", callback_data="cancel_payment"))

    builder.adjust(1)

    await callback.answer(
        f"💰 <b>Оплата через ЮKassa</b>\n\n"
        f"Тариф: <b>{plan.name}</b>\n"
        f"Сумма к оплате: <b>{final_price}₽</b>\n\n"
        f"Для оплаты нажмите на кнопку ниже. После успешной оплаты подписка будет активирована автоматически.",
        reply_markup=builder.as_markup(),
        parse_mode="HTML",
    )
