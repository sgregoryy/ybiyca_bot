"""DAL для услуг и временных ссылок доступа."""
import secrets
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

from sqlalchemy import select, delete, and_, func

from src.db.database import get_db
from src.db.models import Service, AccessLink, ServiceOrder


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ServiceDAL:
    db = get_db()

    @staticmethod
    async def get_by_id(service_id: int) -> Optional[Service]:
        row = await ServiceDAL.db.fetchrow(select(Service).where(Service.id == service_id))
        return row[0] if row else None

    @staticmethod
    async def get_all() -> List[Service]:
        rows = await ServiceDAL.db.fetch(select(Service).order_by(Service.display_order, Service.id))
        return [r[0] for r in rows]

    @staticmethod
    async def get_active() -> List[Service]:
        rows = await ServiceDAL.db.fetch(
            select(Service).where(Service.is_active == True).order_by(Service.display_order, Service.id)
        )
        return [r[0] for r in rows]

    @staticmethod
    async def create(**fields) -> Service:
        async with ServiceDAL.db.session() as session:
            max_order = await session.scalar(select(func.max(Service.display_order)))
            service = Service(display_order=(max_order or 0) + 1, **fields)
            session.add(service)
            await session.commit()
            return service

    @staticmethod
    async def update(service_id: int, **fields) -> Optional[Service]:
        async with ServiceDAL.db.session() as session:
            service = await session.get(Service, service_id)
            if not service:
                return None
            for k, v in fields.items():
                setattr(service, k, v)
            await session.commit()
            return service

    @staticmethod
    async def toggle_active(service_id: int) -> Optional[Service]:
        service = await ServiceDAL.get_by_id(service_id)
        if not service:
            return None
        return await ServiceDAL.update(service_id, is_active=not service.is_active)

    @staticmethod
    async def delete(service_id: int) -> bool:
        async with ServiceDAL.db.session() as session:
            await session.execute(delete(AccessLink).where(AccessLink.service_id == service_id))
            result = await session.execute(delete(Service).where(Service.id == service_id))
            await session.commit()
            return result.rowcount > 0


class AccessLinkDAL:
    db = get_db()

    @staticmethod
    async def create(service_id: int, hours: int, tg_user_id: Optional[int] = None,
                     max_uses: Optional[int] = None) -> AccessLink:
        now = utcnow()
        link = AccessLink(
            token=secrets.token_urlsafe(24),
            service_id=service_id,
            tg_user_id=tg_user_id,
            expires_at=now + timedelta(hours=hours),
            max_uses=max_uses,
            created_at=now,
        )
        async with AccessLinkDAL.db.session() as session:
            session.add(link)
            await session.commit()
            return link

    @staticmethod
    async def get_by_token(token: str) -> Optional[Tuple[AccessLink, Service]]:
        row = await AccessLinkDAL.db.fetchrow(
            select(AccessLink, Service)
            .join(Service, AccessLink.service_id == Service.id)
            .where(AccessLink.token == token)
        )
        return (row[0], row[1]) if row else None

    @staticmethod
    def is_valid(link: AccessLink, service: Service) -> bool:
        if link.revoked or not service.is_active:
            return False
        if link.expires_at <= utcnow():
            return False
        if link.max_uses is not None and (link.uses or 0) >= link.max_uses:
            return False
        return True

    @staticmethod
    async def register_use(link_id: int) -> bool:
        """Атомарно увеличивает счётчик открытий; False если лимит исчерпан."""
        async with AccessLinkDAL.db.session() as session:
            link = await session.get(AccessLink, link_id, with_for_update=True)
            if (not link or link.revoked or link.expires_at <= utcnow()
                    or (link.max_uses is not None and (link.uses or 0) >= link.max_uses)):
                return False
            link.uses = (link.uses or 0) + 1
            await session.commit()
            return True

    @staticmethod
    async def get_active() -> List[Tuple[AccessLink, Service]]:
        rows = await AccessLinkDAL.db.fetch(
            select(AccessLink, Service)
            .join(Service, AccessLink.service_id == Service.id)
            .where(and_(AccessLink.revoked == False, AccessLink.expires_at > utcnow()))
            .order_by(AccessLink.expires_at)
        )
        return [(r[0], r[1]) for r in rows]

    @staticmethod
    async def revoke(link_id: int) -> bool:
        async with AccessLinkDAL.db.session() as session:
            link = await session.get(AccessLink, link_id)
            if not link:
                return False
            link.revoked = True
            await session.commit()
            return True


class ServiceOrderDAL:
    db = get_db()

    @staticmethod
    async def create(service_id: int, tg_user: dict, amount: float, method: str) -> ServiceOrder:
        order = ServiceOrder(
            service_id=service_id,
            tg_user_id=tg_user["id"],
            username=tg_user.get("username"),
            full_name=tg_user.get("first_name"),
            amount=amount,
            method=method,
            status="pending",
            created_at=utcnow(),
        )
        async with ServiceOrderDAL.db.session() as session:
            session.add(order)
            await session.commit()
            return order

    @staticmethod
    async def get(order_id: int) -> Optional[ServiceOrder]:
        row = await ServiceOrderDAL.db.fetchrow(select(ServiceOrder).where(ServiceOrder.id == order_id))
        return row[0] if row else None

    @staticmethod
    async def update(order_id: int, **fields) -> Optional[ServiceOrder]:
        async with ServiceOrderDAL.db.session() as session:
            order = await session.get(ServiceOrder, order_id)
            if not order:
                return None
            for k, v in fields.items():
                setattr(order, k, v)
            await session.commit()
            return order

    @staticmethod
    async def mark_paid(order_id: int, external_id: Optional[str] = None) -> Optional[Tuple[ServiceOrder, bool]]:
        """Отмечает заказ оплаченным. Возвращает (заказ, впервые_оплачен) или None, если заказа нет.
        Повторные уведомления от платёжки не создают дублей."""
        async with ServiceOrderDAL.db.session() as session:
            order = await session.get(ServiceOrder, order_id, with_for_update=True)
            if not order:
                return None
            if order.status == "paid":
                return order, False
            order.status = "paid"
            order.paid_at = utcnow()
            if external_id:
                order.external_id = external_id
            await session.commit()
            return order, True

    @staticmethod
    async def get_recent_paid(limit: int = 10) -> List[Tuple[ServiceOrder, Service]]:
        rows = await ServiceOrderDAL.db.fetch(
            select(ServiceOrder, Service)
            .join(Service, ServiceOrder.service_id == Service.id)
            .where(ServiceOrder.status == "paid")
            .order_by(ServiceOrder.paid_at.desc())
            .limit(limit)
        )
        return [(r[0], r[1]) for r in rows]

    @staticmethod
    async def get_stats() -> Tuple[int, float]:
        """(количество оплаченных заказов, общая сумма)"""
        async with ServiceOrderDAL.db.session() as session:
            row = (await session.execute(
                select(func.count(ServiceOrder.id), func.coalesce(func.sum(ServiceOrder.amount), 0.0))
                .where(ServiceOrder.status == "paid")
            )).one()
            return int(row[0]), float(row[1])

    @staticmethod
    async def get_paid_by_user(tg_id: int) -> List[Tuple[ServiceOrder, Service]]:
        rows = await ServiceOrderDAL.db.fetch(
            select(ServiceOrder, Service).join(Service, ServiceOrder.service_id == Service.id)
            .where(and_(ServiceOrder.tg_user_id == tg_id, ServiceOrder.status == "paid"))
            .order_by(ServiceOrder.paid_at.desc()).limit(20))
        return [(r[0], r[1]) for r in rows]
