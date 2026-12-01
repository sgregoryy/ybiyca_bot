"""
Data Access Layer для работы с подписками.
"""

from datetime import datetime, timedelta
from src.utils.subscription_clock import subscription_now
from sqlalchemy import select, update, and_, join, func
from src.db.database import get_db
from src.db.models import Subscription, User, TariffPlan
from typing import List, Optional, Tuple, Dict


class SubscriptionDAL:
    """DAL для работы с подписками"""

    db = get_db()

    @staticmethod
    async def get_by_id(subscription_id: int) -> Optional[Subscription]:
        """
        Получить подписку по ID

        Args:
            subscription_id: ID подписки

        Returns:
            Подписка или None если не найдена
        """
        query = select(Subscription).where(Subscription.id == subscription_id)
        result = await SubscriptionDAL.db.fetchrow(query)
        return result[0] if result else None

    @staticmethod
    async def get_active_by_user_id(user_id: int) -> Optional[Tuple[Subscription, TariffPlan]]:
        """
        Получить активную подписку пользователя

        Args:
            user_id: ID пользователя в базе данных

        Returns:
            Кортеж (подписка, тарифный план) или None если подписка не найдена
        """
        query = (
            select(Subscription, TariffPlan)
            .join(TariffPlan, Subscription.plan_id == TariffPlan.id)
            .where(and_(Subscription.user_id == user_id, Subscription.is_active == True, Subscription.end_date >= subscription_now()))
        )

        result = await SubscriptionDAL.db.fetchrow(query)
        return result if result else None

    @staticmethod
    async def get_by_telegram_id(telegram_id: int) -> Optional[Tuple[Subscription, TariffPlan, User]]:
        """
        Получить активную подписку по Telegram ID

        Args:
            telegram_id: ID пользователя в Telegram

        Returns:
            Кортеж (подписка, тарифный план, пользователь) или None если подписка не найдена
        """
        query = (
            select(Subscription, TariffPlan, User)
            .join(TariffPlan, Subscription.plan_id == TariffPlan.id)
            .join(User, Subscription.user_id == User.id)
            .where(and_(User.user_id == telegram_id, Subscription.is_active == True, Subscription.end_date >= subscription_now()))
        )

        result = await SubscriptionDAL.db.fetchrow(query)
        return result if result else None


    @staticmethod
    async def get_all_active_by_telegram_id(telegram_id: int) -> List[Tuple[Subscription, TariffPlan, User]]:
        """Все активные подписки пользователя (в мульти-канальном режиме их может быть несколько)."""
        query = (
            select(Subscription, TariffPlan, User)
            .join(TariffPlan, Subscription.plan_id == TariffPlan.id)
            .join(User, Subscription.user_id == User.id)
            .where(and_(User.user_id == telegram_id, Subscription.is_active == True, Subscription.end_date >= subscription_now()))
        )
        result = await SubscriptionDAL.db.fetch(query)
        return list(result) if result else []

    @staticmethod
    async def _allow_rejoin(user_id: int, plan: TariffPlan) -> None:
        """Снимает бан в канале: при отзыве/истечении пользователя банят насовсем, чтобы старая
        ссылка не пускала его обратно. Новая подписка должна вернуть ему возможность войти."""
        try:
            from src.db.models import Channel
            from src.utils import runtime
            if not runtime.bot:
                return
            tg_id = await SubscriptionDAL.db.fetchval(select(User.user_id).where(User.id == user_id))
            ch_tg = await SubscriptionDAL.db.fetchval(select(Channel.channel_id).where(Channel.id == plan.channel_id))
            if tg_id and ch_tg:
                await runtime.bot.unban_chat_member(chat_id=ch_tg, user_id=tg_id, only_if_banned=True)
        except Exception as e:
            import logging
            logging.getLogger(__name__).error(f"Не удалось снять бан при выдаче подписки: {e}")

    @staticmethod
    async def create_subscription(user_id: int, plan_id: int, consume_promo: bool = True,
                                  days: Optional[int] = None) -> Tuple[Subscription, TariffPlan]:
        """Создать/продлить подписку. days — свой срок вместо срока тарифа (для подарков).
        После оплаты гасит активированный клиентом промокод."""
        result = await SubscriptionDAL._create_subscription(user_id, plan_id, days)
        if result:
            await SubscriptionDAL._allow_rejoin(user_id, result[1])
        if result and consume_promo:
            try:
                from src.db.DALS.promo import PromoDAL
                await PromoDAL.consume_for_db_user(user_id)
            except Exception as e:  # промокод не должен ломать выдачу подписки
                import logging
                logging.getLogger(__name__).error(f"Не удалось погасить промокод: {e}")
        return result

    @staticmethod
    async def _create_subscription(user_id: int, plan_id: int, days: Optional[int] = None) -> Tuple[Subscription, TariffPlan]:
        """
        Создать новую подписку или продлить существующую
        
        Args:
            user_id: ID пользователя в базе данных
            plan_id: ID тарифного плана
            
        Returns:
            Кортеж (созданная или продленная подписка, тарифный план)
        """
        # Lock the user row: concurrent webhook/admin grants for this user cannot create
        # parallel subscriptions for the same channel or lose a renewal. This is one DB tx.
        if days is not None and not 1 <= days <= 3650:
            raise ValueError("Срок должен быть от 1 до 3650 дней")
        async with SubscriptionDAL.db.session() as session:
            async with session.begin():
                locked_user = (await session.execute(
                    select(User).where(User.id == user_id).with_for_update())).scalar_one_or_none()
                if not locked_user:
                    raise ValueError("Пользователь не найден")
                plan = (await session.execute(
                    select(TariffPlan).where(TariffPlan.id == plan_id))).scalar_one_or_none()
                if not plan:
                    raise ValueError("Тариф не найден")
                duration = days if days is not None else plan.duration_days
                if not 1 <= duration <= 3650:
                    raise ValueError("Недопустимая длительность тарифа")
                rows = (await session.execute(
                    select(Subscription)
                    .join(TariffPlan, Subscription.plan_id == TariffPlan.id)
                    .where(Subscription.user_id == user_id,
                           TariffPlan.channel_id == plan.channel_id)
                    .with_for_update(of=Subscription))).scalars().all()
                now = subscription_now()
                active = next((row for row in rows if row.is_active and row.end_date >= now), None)
                if active:
                    # Adding calendar days to a valid subscription; no reset of unused time.
                    active.end_date = (max(active.end_date, now) + timedelta(days=duration)).replace(
                        hour=23, minute=59, second=59, microsecond=0)
                    active.plan_id = plan.id
                    for row in rows:
                        if row.id != active.id:
                            row.is_active = False
                    subscription = active
                else:
                    for row in rows:
                        row.is_active = False
                    start_date = now.replace(hour=0, minute=0, second=0, microsecond=0)
                    end_date = (start_date + timedelta(days=duration)).replace(
                        hour=23, minute=59, second=59, microsecond=0)
                    subscription = Subscription(
                        user_id=user_id, plan_id=plan.id, start_date=start_date,
                        end_date=end_date, is_active=True)
                    session.add(subscription)
                await session.flush()
                # Load scalar fields before expire_on_commit=False detached return.
                _ = subscription.id
        return subscription, plan

    @staticmethod
    async def deactivate_expired() -> int:
        """
        Деактивировать истекшие подписки

        Returns:
            Количество деактивированных подписок
        """
        now = subscription_now()

        query = (
            update(Subscription)
            .where(and_(Subscription.is_active == True, Subscription.end_date < now))
            .values(is_active=False)
            .returning(Subscription.id)
        )

        result = await SubscriptionDAL.db.fetch(query)
        return len(result) if result else 0

    @staticmethod
    async def get_expiring_soon(days: int = 3) -> List[Tuple[Subscription, TariffPlan, User]]:
        """
        Получить подписки, истекающие в ближайшее время

        Args:
            days: Количество дней до истечения

        Returns:
            Список кортежей (подписка, тарифный план, пользователь)
        """
        now = subscription_now()
        expiry_date = now + timedelta(days=days)

        query = (
            select(Subscription, TariffPlan, User)
            .join(TariffPlan, Subscription.plan_id == TariffPlan.id)
            .join(User, Subscription.user_id == User.id)
            .where(
                and_(Subscription.is_active == True, Subscription.end_date <= expiry_date, Subscription.end_date >= now)
            )
        )

        result = await SubscriptionDAL.db.fetch(query)
        return result if result else []

    @staticmethod
    async def extend_subscription(subscription_id: int, days: int) -> Optional[Subscription]:
        """
        Продлить подписку на указанное количество дней.
        Позволяет продлевать как истекшие, так и активные подписки.
        
        Args:
            subscription_id: ID подписки
            days: Количество дней для продления
            
        Returns:
            Обновленная подписка или None если подписка не найдена
        """
        if not 1 <= days <= 3650:
            raise ValueError("Срок должен быть от 1 до 3650 дней")
        async with SubscriptionDAL.db.session() as session:
            async with session.begin():
                subscription = (await session.execute(select(Subscription).where(
                    Subscription.id == subscription_id).with_for_update())).scalar_one_or_none()
                if not subscription:
                    return None
                now = subscription_now()
                subscription.end_date = (max(subscription.end_date, now) + timedelta(days=days)).replace(
                    hour=23, minute=59, second=59, microsecond=0)
                subscription.is_active = True
                await session.flush()
                _ = subscription.id
        return subscription

    @staticmethod
    async def get_plan_statistics() -> Dict[str, int]:
        """
        Получить статистику активных подписок по тарифным планам

        Returns:
            Словарь с названиями тарифных планов в качестве ключей и количеством подписок в качестве значений
        """
        query = (
            select(TariffPlan.name, func.count(Subscription.id).label("count"))
            .join(Subscription, TariffPlan.id == Subscription.plan_id)
            .where(Subscription.is_active == True, Subscription.end_date >= subscription_now())
            .group_by(TariffPlan.name)
        )

        result = await SubscriptionDAL.db.fetch(query)

        stats = {}
        for row in result:
            stats[row[0]] = row[1]

        return stats

    @staticmethod
    async def count_active() -> int:
        """
        Подсчитать количество активных подписок

        Returns:
            Количество активных подписок
        """
        query = select(func.count()).select_from(Subscription).where(
            Subscription.is_active == True, Subscription.end_date >= subscription_now())
        return await SubscriptionDAL.db.fetchval(query) or 0

    @staticmethod
    async def get_expired_active() -> List[Tuple[Subscription, TariffPlan, User]]:
        """
        Получить истекшие активные подписки

        Returns:
            Список кортежей (подписка, тарифный план, пользователь)
        """
        now = subscription_now()

        query = (
            select(Subscription, TariffPlan, User)
            .join(TariffPlan, Subscription.plan_id == TariffPlan.id)
            .join(User, Subscription.user_id == User.id)
            .where(and_(Subscription.is_active == True, Subscription.end_date < now))
        )

        result = await SubscriptionDAL.db.fetch(query)
        return result if result else []

    @staticmethod
    async def deactivate_subscription(subscription_id: int) -> bool:
        """
        Деактивировать подписку

        Args:
            subscription_id: ID подписки

        Returns:
            True если подписка успешно деактивирована, False в противном случае
        """
        query = (
            update(Subscription)
            .where(Subscription.id == subscription_id)
            .values(is_active=False)
            .returning(Subscription.id)
        )

        result = await SubscriptionDAL.db.fetchval(query)
        return result is not None
