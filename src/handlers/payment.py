import html
from aiogram import Router, F
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from src.db.DALS.channel import ChannelDAL
from src.filters.admin import AdminFilter
from src.db.DALS.payment import PaymentDAL
from src.db.DALS.subscription import SubscriptionDAL
from src.config import config
from src.utils import audit
import logging

router = Router()
logger = logging.getLogger(__name__)

router.message.filter(AdminFilter())
router.callback_query.filter(AdminFilter())

@router.callback_query(F.data.startswith("approve_payment:"))
async def approve_payment(callback: CallbackQuery):
    
    
    payment_id = int(callback.data.split(":")[1])
    logger.info(payment_id)
    result = await PaymentDAL.approve_payment(payment_id)
    
    if not result:
        await callback.answer("Платёж не найден или уже обработан", show_alert=True)
        return
    
    payment, user, plan, currency, payment_method = result
    
    try:
        subscription_result = await SubscriptionDAL.create_subscription(user.id, plan.id)
    except Exception:
        logger.exception(f"Ошибка выдачи подписки по платежу {payment.id}")
        subscription_result = None
    
    if not subscription_result:
        # Возвращаем платёж в ожидание, иначе повторное нажатие ответит «уже обработан», а подписки не будет
        await PaymentDAL.revert_approval(payment.id)
        await callback.answer("Ошибка при создании подписки. Платёж возвращён в ожидание, попробуйте ещё раз", show_alert=True)
        return
    
    subscription, plan = subscription_result
    aid, aname = audit.who(callback.from_user)
    await audit.log(aid, "Подтвердил оплату подписки", f"платёж #{payment.id}", f"{html.escape(str(user.full_name or ''))}: {html.escape(str(plan.name or ''))}, {payment.amount:g}", aname)
    
    channel = await ChannelDAL.get_by_id(plan.channel_id)
    
    await callback.bot.send_message(
        chat_id=user.user_id,
        text=(
            f"✅ <b>Ваш платеж подтвержден!</b>\n\n"
            f"Вы успешно оформили подписку на тариф: {html.escape(str(plan.name or ''))}\n"
            f"Срок действия: до {subscription.end_date.strftime('%d.%m.%Y')}\n"
            f"Спасибо за покупку!"
        ),
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text='🔑 Получить ссылку на канал', callback_data='inv:get')]
            ]
        ),
        parse_mode='HTML'
    )
    
    await callback.answer("Платеж подтвержден и подписка активирована", show_alert=True)
    
    await callback.message.edit_caption(
        caption=(
            f"✅ <b>Платеж подтвержден</b>\n\n"
            f"👤 Пользователь: {html.escape(str(user.full_name or ''))} (@{html.escape(str(user.username or ''))})\n"
            f"💰 Сумма: {payment.amount} {html.escape(str(currency.symbol))}\n"
            f"💳 Способ оплаты: {html.escape(str(payment_method.name or ''))}\n"
            f"📋 Тариф: {html.escape(str(plan.name or ''))}\n"
            f"🆔 ID платежа: {payment.id}"
        ), parse_mode='HTML'
    )

@router.callback_query(F.data.startswith("reject_payment:"))
async def reject_payment(callback: CallbackQuery):
    
    
    payment_id = int(callback.data.split(":")[1])
    
    result = await PaymentDAL.reject_payment(payment_id)
    
    if not result:
        await callback.answer("Платеж не найден или уже подтверждён", show_alert=True)
        return
    
    payment, user, plan, currency, payment_method = result
    
    aid, aname = audit.who(callback.from_user)
    await audit.log(aid, "Отклонил оплату подписки", f"платёж #{payment.id}", f"{html.escape(str(user.full_name or ''))}: {html.escape(str(plan.name or ''))}, {payment.amount:g}", aname)
    await callback.bot.send_message(
        chat_id=user.user_id,
        text=(
            f"❌ <b>Ваш платеж отклонен</b>\n\n"
            f"К сожалению, ваш платеж на сумму {payment.amount} {html.escape(str(currency.symbol))} "
            f"за тариф \"{html.escape(str(plan.name or ''))}\" был отклонен.\n"
            f"Пожалуйста, проверьте правильность оплаты или свяжитесь с администратором для уточнения деталей."
        ), parse_mode='HTML'
    )
    
    await callback.answer("Платеж отклонен", show_alert=True)
    
    await callback.message.edit_caption(
        caption=(
            f"❌ <b>Платеж отклонен</b>\n\n"
            f"👤 Пользователь: {html.escape(str(user.full_name or ''))} (@{html.escape(str(user.username or ''))})\n"
            f"💰 Сумма: {payment.amount} {html.escape(str(currency.symbol))}\n"
            f"💳 Способ оплаты: {html.escape(str(payment_method.name or ''))}\n"
            f"📋 Тариф: {html.escape(str(plan.name or ''))}\n"
            f"🆔 ID платежа: {payment.id}"
        ), parse_mode='HTML'
    )