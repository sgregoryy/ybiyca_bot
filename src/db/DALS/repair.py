from typing import List, Optional

from sqlalchemy import select, delete

from src.db.database import get_db
from src.db.DALS.service import utcnow
from src.db.models import RepairOrder


class RepairDAL:
    db = get_db()

    @staticmethod
    async def create(tg_user: dict, city: str, model: str, problem: str, contact: str = "") -> RepairOrder:
        now = utcnow()
        r = RepairOrder(tg_user_id=tg_user["id"], username=tg_user.get("username"),
                        full_name=tg_user.get("first_name"), city=city, model=model, problem=problem,
                        contact=contact or None, status="new", created_at=now, updated_at=now)
        async with RepairDAL.db.session() as session:
            session.add(r)
            await session.commit()
            return r

    @staticmethod
    async def get(repair_id: int) -> Optional[RepairOrder]:
        row = await RepairDAL.db.fetchrow(select(RepairOrder).where(RepairOrder.id == repair_id))
        return row[0] if row else None

    @staticmethod
    async def update(repair_id: int, **fields) -> Optional[RepairOrder]:
        async with RepairDAL.db.session() as session:
            r = await session.get(RepairOrder, repair_id)
            if not r:
                return None
            for k, v in fields.items():
                setattr(r, k, v)
            r.updated_at = utcnow()
            await session.commit()
            return r

    @staticmethod
    async def mark_paid(repair_id: int, external_id: Optional[str] = None) -> Optional[tuple[RepairOrder, bool]]:
        """Atomically mark a repair paid. Prevent duplicate webhook notifications."""
        async with RepairDAL.db.session() as session:
            repair = await session.get(RepairOrder, repair_id, with_for_update=True)
            if not repair:
                return None
            if repair.payment_status == "paid":
                return repair, False
            repair.payment_status = "paid"
            if external_id:
                repair.payment_external_id = external_id
            repair.updated_at = utcnow()
            await session.commit()
            return repair, True

    @staticmethod
    async def list_open(limit: int = 30) -> List[RepairOrder]:
        rows = await RepairDAL.db.fetch(
            select(RepairOrder).where(RepairOrder.status.notin_(["done", "cancelled"]))
            .order_by(RepairOrder.updated_at.desc()).limit(limit))
        return [r[0] for r in rows]

    @staticmethod
    async def list_by_user(tg_id: int) -> List[RepairOrder]:
        rows = await RepairDAL.db.fetch(
            select(RepairOrder).where(RepairOrder.tg_user_id == tg_id).order_by(RepairOrder.id.desc()).limit(20))
        return [r[0] for r in rows]

    @staticmethod
    async def delete(repair_id: int) -> bool:
        async with RepairDAL.db.session() as session:
            result = await session.execute(delete(RepairOrder).where(RepairOrder.id == repair_id))
            await session.commit()
            return result.rowcount > 0
