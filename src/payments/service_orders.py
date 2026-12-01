"""Оплата услуг: создание платежей и обработка подтверждений.

Работает отдельно от тарифов подписки: свои заказы (ServiceOrder), своя метка в платёжках.
Подтверждение оплаты всегда перепроверяется в API платёжной системы, а не берётся из тела вебхука.
"""
import asyncio
import html
import logging
import uuid
from typing import Optional

from src.config import config
from src.utils.roles import staff_ids
from src.db.DALS.service import ServiceDAL, ServiceOrderDAL
from src.utils import runtime
from src.utils.access_links import grant_keyboard

logger = logging.getLogger(__name__)


# ---------- общий финал ----------
async def finalize_service_order(order_id: int, external_id: Optional[str] = None) -> bool:
    result = await ServiceOrderDAL.mark_paid(order_id, external_id)
    if not result:
        logger.error(f"Заказ услуги {order_id} не найден")
        return False
    order, newly_paid = result
    if not newly_paid:
        return True  # повторное уведомление — уже обработано

    service = await ServiceDAL.get_by_id(order.service_id)
    name = service.name if service else "услуга"
    bot = runtime.bot
    if not bot:
        logger.error("runtime.bot не задан, уведомления не отправлены")
        return True

    try:
        await bot.send_message(
            order.tg_user_id,
            f"✅ <b>Оплата получена!</b>\n\nУслуга: <b>{html.escape(name)}</b>\n"
            f"Сумма: <b>{order.amount:g} ₽</b>\n\nМастер скоро свяжется с вами и откроет доступ.",
            parse_mode="HTML",
        )
    except Exception as e:
        logger.error(f"Не удалось уведомить клиента {order.tg_user_id}: {e}")

    username = f"@{order.username}" if order.username else "без username"
    text = (
        "💰 <b>Оплачена услуга</b>\n\n"
        f"🧩 {html.escape(name)}\n"
        f"💵 {order.amount:g} ₽ ({html.escape(order.method)})\n"
        f"👤 {html.escape(order.full_name or '')} ({html.escape(username)}), "
        f"<a href=\"tg://user?id={order.tg_user_id}\">написать</a>\n"
        f"🆔 Заказ #{order.id}"
    )
    markup = grant_keyboard(order.tg_user_id, order.service_id) if service else None
    for admin_id in await staff_ids("services"):
        try:
            await bot.send_message(admin_id, text, parse_mode="HTML", reply_markup=markup)
        except Exception as e:
            logger.error(f"Не удалось уведомить админа {admin_id}: {e}")
    return True


# ---------- ЮKassa ----------
def _yookassa_config():
    from yookassa import Configuration
    Configuration.account_id = config.payment.youkassa_shop_id
    Configuration.secret_key = config.payment.youkassa_secret_key


async def create_yookassa_payment(order, service_name: str, email: str) -> Optional[str]:
    """Возвращает ссылку на оплату или None."""
    def _create():
        from yookassa import Payment
        _yookassa_config()
        description = f"Оплата услуги {service_name}"[:128]
        amount = f"{order.amount:.2f}"
        return Payment.create({
            "amount": {"value": amount, "currency": "RUB"},
            "confirmation": {"type": "redirect", "return_url": f"https://t.me/{runtime.bot_username}"},
            "capture": True,
            "description": description,
            "metadata": {"service_order_id": str(order.id)},
            "receipt": {
                "customer": {"email": email},
                "items": [{
                    "description": description[:128], "quantity": "1",
                    "amount": {"value": amount, "currency": "RUB"},
                    "vat_code": 1, "payment_subject": "service", "payment_mode": "full_prepayment",
                }],
            },
        }, str(uuid.uuid4()))

    try:
        payment = await asyncio.to_thread(_create)
        await ServiceOrderDAL.update(order.id, external_id=payment.id)
        return payment.confirmation.confirmation_url
    except Exception as e:
        logger.error(f"Ошибка создания платежа ЮKassa для заказа {order.id}: {e}")
        return None


async def handle_yookassa_notification(notification: dict) -> Optional[bool]:
    """None — это не наш платёж (пусть обрабатывает подписка); True/False — результат."""
    # Сначала ремонты
    repair_result = await handle_repair_yookassa_notification(notification)
    if repair_result is not None:
        return repair_result

    obj = notification.get("object") or {}
    order_id_raw = (obj.get("metadata") or {}).get("service_order_id")
    if not order_id_raw:
        return None
    if notification.get("event") != "payment.succeeded":
        return True  # отмена/ожидание — подтверждаем получение, чтобы не было повторов
    try:
        order_id = int(order_id_raw)
        order = await ServiceOrderDAL.get(order_id)
        if not order:
            return False

        def _find():
            from yookassa import Payment
            _yookassa_config()
            return Payment.find_one(obj.get("id"))

        real = await asyncio.to_thread(_find)  # проверяем платёж в самой ЮKassa
        meta = real.metadata or {}
        if not (real.status == "succeeded" and real.paid
                and str(meta.get("service_order_id")) == str(order_id)
                and float(real.amount.value) + 0.01 >= order.amount):
            logger.warning(f"ЮKassa: платёж {obj.get('id')} не прошёл проверку для заказа {order_id}")
            return False
        if order.method != "youkassa" or (order.external_id and order.external_id != real.id):
            logger.warning("YooKassa: service order payment method or invoice mismatch")
            return False
        return await finalize_service_order(order_id, real.id)
    except Exception as e:
        logger.exception(f"Ошибка обработки платежа услуги (ЮKassa): {e}")
        return False


# ---------- CryptoBot ----------
async def create_crypto_invoice(order, service_name: str) -> Optional[tuple[str, float]]:
    from src.payments.cryptobot import create_invoice
    usdt_amount = round(order.amount / config.payment.usdt_rub_rate, 2)  # тот же фиксированный курс, что и у подписок
    url = await create_invoice(amount=usdt_amount, desc=f"Оплата услуги {service_name}"[:1024],
                               payload=f"svc:{order.id}")
    if url == "error":
        return None
    return url, usdt_amount


async def handle_crypto_notification(body: dict) -> Optional[bool]:
    inv = body.get("payload") if isinstance(body.get("payload"), dict) else body
    custom = inv.get("payload")
    if not isinstance(custom, str) or not custom.startswith("svc:"):
        return None
    try:
        order_id = int(custom.split(":")[1])
        if inv.get("status") != "paid":
            return False
        crypto = config.payment.cryptobot
        invoice_id = inv.get("invoice_id")
        if not crypto or not invoice_id:
            logger.warning("CryptoBot: нет клиента или invoice_id для проверки")
            return False
        found = await crypto.get_invoices(invoice_ids=[int(invoice_id)])  # проверяем счёт в самом CryptoBot
        real = found[0] if isinstance(found, list) and found else found
        if not real or getattr(real, "status", None) != "paid" or getattr(real, "payload", None) != custom:
            logger.warning(f"CryptoBot: счёт {invoice_id} не прошёл проверку для заказа {order_id}")
            return False
        order = await ServiceOrderDAL.get(order_id)
        if not order or order.method != "cryptobot":
            return False
        expected_amount = round(order.amount / config.payment.usdt_rub_rate, 2)
        try:
            if getattr(real, "asset", None) != "USDT" or abs(float(real.amount) - expected_amount) > 0.011:
                logger.warning("CryptoBot: service invoice asset/amount mismatch")
                return False
        except (ValueError, TypeError, AttributeError):
            return False
        return await finalize_service_order(order_id, str(invoice_id))
    except Exception as e:
        logger.exception(f"Ошибка обработки платежа услуги (CryptoBot): {e}")
        return False


# ---------- Ремонты: ЮKassa по решению админа ----------
async def create_repair_yookassa_payment(repair, email: str = "client@telegram.bot") -> Optional[str]:
    """Создаёт платёж ЮKassa на сумму ремонта. Возвращает URL или None."""
    if not repair.price or repair.price <= 0:
        return None

    def _create():
        from yookassa import Payment
        _yookassa_config()
        description = f"Ремонт #{repair.id}: {repair.model}"[:128]
        amount = f"{float(repair.price):.2f}"
        return Payment.create({
            "amount": {"value": amount, "currency": "RUB"},
            "confirmation": {"type": "redirect", "return_url": f"https://t.me/{runtime.bot_username}"},
            "capture": True,
            "description": description,
            "metadata": {"repair_order_id": str(repair.id)},
            "receipt": {
                "customer": {"email": email},
                "items": [{
                    "description": description[:128], "quantity": "1",
                    "amount": {"value": amount, "currency": "RUB"},
                    "vat_code": 1, "payment_subject": "service", "payment_mode": "full_prepayment",
                }],
            },
        }, str(uuid.uuid4()))

    try:
        from src.db.DALS.repair import RepairDAL
        payment = await asyncio.to_thread(_create)
        await RepairDAL.update(
            repair.id,
            payment_method="youkassa",
            payment_status="pending",
            payment_external_id=payment.id,
        )
        return payment.confirmation.confirmation_url
    except Exception as e:
        logger.error(f"Ошибка создания платежа ЮKassa для ремонта #{repair.id}: {e}")
        return None


async def finalize_repair_payment(repair_id: int, external_id: Optional[str] = None) -> bool:
    """Отмечает ремонт оплаченным и уведомляет клиента и админов."""
    from src.db.DALS.repair import RepairDAL
    result = await RepairDAL.mark_paid(repair_id, external_id)
    if not result:
        return False
    r, newly_paid = result
    if not newly_paid:
        return True  # webhook retry: notification already handled
    bot = runtime.bot
    if not bot:
        return True

    try:
        await bot.send_message(
            r.tg_user_id,
            f"✅ <b>Оплата получена!</b>\n\nРемонт #{r.id}, {html.escape(r.model)}\n"
            f"Сумма: <b>{r.price:g} ₽</b>\n\nСпасибо! Мастер продолжит работу.",
            parse_mode="HTML",
        )
    except Exception as e:
        logger.error(f"Не удалось уведомить клиента о оплате ремонта {repair_id}: {e}")

    username = f"@{r.username}" if r.username else "без username"
    text = (
        "💰 <b>Оплачен ремонт</b>\n\n"
        f"🔧 #{r.id} {html.escape(r.model)}\n"
        f"💵 {r.price:g} ₽ ({html.escape(r.payment_method or 'youkassa')})\n"
        f"👤 {html.escape(r.full_name or '')} ({html.escape(username)}), "
        f"<a href=\"tg://user?id={r.tg_user_id}\">написать</a>"
    )
    for admin_id in await staff_ids("repairs"):
        try:
            await bot.send_message(admin_id, text, parse_mode="HTML")
        except Exception as e:
            logger.error(f"Не удалось уведомить админа {admin_id} об оплате ремонта: {e}")
    return True


async def handle_repair_yookassa_notification(notification: dict) -> Optional[bool]:
    """None — не платёж ремонта; True/False — результат обработки."""
    obj = notification.get("object") or {}
    repair_id_raw = (obj.get("metadata") or {}).get("repair_order_id")
    if not repair_id_raw:
        return None
    if notification.get("event") != "payment.succeeded":
        return True
    try:
        from src.db.DALS.repair import RepairDAL
        repair_id = int(repair_id_raw)
        r = await RepairDAL.get(repair_id)
        if not r:
            return False

        def _find():
            from yookassa import Payment
            _yookassa_config()
            return Payment.find_one(obj.get("id"))

        real = await asyncio.to_thread(_find)
        meta = real.metadata or {}
        if not (real.status == "succeeded" and real.paid
                and r.payment_method == "youkassa"
                and (not r.payment_external_id or real.id == r.payment_external_id)
                and str(meta.get("repair_order_id")) == str(repair_id)
                and r.price and r.price > 0
                and float(real.amount.value) + 0.01 >= float(r.price)):
            logger.warning(f"ЮKassa: платёж {obj.get('id')} не прошёл проверку для ремонта {repair_id}")
            return False
        return await finalize_repair_payment(repair_id, real.id)
    except Exception as e:
        logger.exception(f"Ошибка обработки платежа ремонта (ЮKassa): {e}")
        return False
