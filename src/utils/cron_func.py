import logging
from datetime import datetime, timedelta
from src.utils.subscription_clock import subscription_now
from aiogram import Bot
from sqlalchemy import and_, select, update

from src.db.DALS.subscription import SubscriptionDAL
from src.db.DALS.tariff import TariffDAL
from src.db.DALS.channel import ChannelDAL
from src.db.DALS.user import UserDAL
from src.db.models import Subscription, TariffPlan, User
from src.config import config

logger = logging.getLogger(__name__)


async def check_expired_subscriptions(bot: Bot):
    """
    Check for expired subscriptions, notify users, and remove them from channels
    """
    now = subscription_now()

    query = (
        select(Subscription, TariffPlan, User)
        .join(TariffPlan, Subscription.plan_id == TariffPlan.id)
        .join(User, Subscription.user_id == User.id)
        .where(and_(Subscription.is_active == True, Subscription.end_date < now))
    )

    expired_subscriptions = await SubscriptionDAL.db.fetch(query)

    if not expired_subscriptions:
        logger.info("No expired subscriptions found")
        return

    for row in expired_subscriptions:
        subscription, plan, user = row
        try:
            # Renewal may happen after the original expired-subscription SELECT.
            fresh = await SubscriptionDAL.get_by_id(subscription.id)
            if not fresh or not fresh.is_active or fresh.end_date >= subscription_now():
                continue
            other = await SubscriptionDAL.get_all_active_by_telegram_id(user.user_id)
            has_replacement = any(p.channel_id == plan.channel_id for sub, p, u in other)
            if has_replacement:
                await SubscriptionDAL.deactivate_subscription(subscription.id)
                continue

            channel = await ChannelDAL.get_by_id(plan.channel_id)

            if channel and channel.is_active:
                try:
                    # Бан без разбана: иначе постоянная ссылка на канал пускает человека обратно бесплатно.
                    # Бан снимается сам при новой оплате или выдаче тарифа.
                    await bot.ban_chat_member(chat_id=channel.channel_id, user_id=user.user_id)
                    # Recheck after external Telegram API: if a renewal raced with the ban,
                    # restore membership eligibility (paid customers must not remain banned).
                    fresh = await SubscriptionDAL.get_by_id(subscription.id)
                    other = await SubscriptionDAL.get_all_active_by_telegram_id(user.user_id)
                    if (fresh and fresh.end_date >= subscription_now() and fresh.is_active) or any(
                            p.channel_id == plan.channel_id for sub, p, u in other):
                        await bot.unban_chat_member(chat_id=channel.channel_id, user_id=user.user_id,
                                                    only_if_banned=True)
                        continue
                    logger.info(f"User {user.user_id} removed from channel {channel.channel_id}")
                except Exception as e:
                    logger.error(f"Failed to remove user {user.user_id} from channel {channel.channel_id}: {e}")
                    for admin_id in config.telegram.admin_ids:
                        try:
                            await bot.send_message(
                                admin_id,
                                f"⚠️ Подписка клиента {user.user_id} закончилась, но убрать его из канала "
                                f"«{channel.name}» не удалось. Проверьте права бота и удалите вручную.")
                        except Exception:
                            pass
                    continue  # Retry banning next hour rather than hiding an active channel member.

            await SubscriptionDAL.db.execute(
                update(Subscription).where(Subscription.id == subscription.id,
                                           Subscription.is_active.is_(True),
                                           Subscription.end_date < subscription_now())
                .values(is_active=False)
            )

            message_text = (
                f"📅 Ваша подписка на тариф «{plan.name}» истекла.\n\n"
                f"Для продления доступа, пожалуйста, выберите тариф с помощью команды /start или "
                f"нажмите на кнопку «💼 Тарифы» в меню бота."
            )

            await bot.send_message(chat_id=user.user_id, text=message_text)

            logger.info(f"Subscription for user {user.user_id} has expired and been deactivated.")

        except Exception as e:
            logger.error(f"Error processing expired subscription for user {user.user_id}: {e}")


def _days_word(n: int) -> str:
    """Русское склонение для 1/2-4/5+ (достаточно для наших порогов 1 и 3)."""
    n = abs(int(n)) % 100
    n1 = n % 10
    if 11 <= n <= 14:
        return "дней"
    if n1 == 1:
        return "день"
    if 2 <= n1 <= 4:
        return "дня"
    return "дней"


async def check_subscriptions_ending_soon(bot: Bot, notify_days=(1, 3)):
    """
    Уведомляет пользователей, у которых подписка истекает ровно через N дней.

    Раньше два cron'а с days_threshold=1 и 3 слали текст с параметром порога,
    а не с реальным остатком: при 1 дне до конца уходило «через 3 дня».
    Теперь считаем календарные дни до end_date и шлём только если остаток
    точно совпадает с одним из notify_days (по умолчанию 1 и 3).
    """
    now = subscription_now()
    max_days = max(notify_days) if notify_days else 3
    threshold_date = now + timedelta(days=max_days)

    query = (
        select(Subscription, TariffPlan, User)
        .join(TariffPlan, Subscription.plan_id == TariffPlan.id)
        .join(User, Subscription.user_id == User.id)
        .where(
            and_(Subscription.is_active == True, Subscription.end_date <= threshold_date, Subscription.end_date > now)
        )
    )

    ending_soon = await SubscriptionDAL.db.fetch(query)

    if not ending_soon:
        logger.info("No subscriptions in notification window found")
        return

    notify_set = set(int(d) for d in notify_days)
    for row in ending_soon:
        subscription, plan, user = row
        try:
            days_left = (subscription.end_date.date() - now.date()).days
            if days_left not in notify_set:
                continue

            message_text = (
                f"⚠️ Ваша подписка на тариф «{plan.name}» истечет через {days_left} {_days_word(days_left)}.\n\n"
                f"Чтобы продлить доступ, воспользуйтесь командой /start или "
                f"нажмите на кнопку «💼 Тарифы» в меню бота."
            )

            await bot.send_message(chat_id=user.user_id, text=message_text)

            logger.info(
                f"Notification about subscription expiration sent to user {user.user_id} "
                f"(days_left={days_left})"
            )

        except Exception as e:
            logger.error(f"Error sending expiration notification to user {user.user_id}: {e}")


async def check_warranty_ending(bot: Bot, days: int = 3):
    """За `days` дней до конца гарантии на ремонт напоминаем клиенту и сотрудникам."""
    import html
    from src.db.DALS.admin_ext import AdminStatsDAL, fmt_msk
    from src.utils.roles import staff_ids
    from src.utils.repair_notify import open_app_markup

    due = await AdminStatsDAL.warranty_due(days)
    if not due:
        return
    digest = []
    for repair, warranty in due:
        date = fmt_msk(warranty.until, "%d.%m.%Y")
        try:
            await bot.send_message(
                repair.tg_user_id,
                f"🛡 Гарантия на ремонт #{repair.id} ({html.escape(repair.model)}) заканчивается {date}.\n"
                f"Если телефон ведёт себя странно, напишите мастеру, пока гарантия действует.",
                parse_mode="HTML", reply_markup=open_app_markup("sub"))
        except Exception as e:
            logger.error(f"Не удалось отправить напоминание о гарантии {repair.tg_user_id}: {e}")
        await AdminStatsDAL.mark_warranty_notified(repair.id)
        digest.append(f"• #{repair.id} {html.escape(repair.model)}, до {date}")
    text = "🛡 <b>Гарантия скоро закончится</b>\n" + "\n".join(digest)
    for admin_id in await staff_ids("repairs"):
        try:
            await bot.send_message(admin_id, text, parse_mode="HTML")
        except Exception as e:
            logger.error(f"Не удалось отправить сводку по гарантии {admin_id}: {e}")
