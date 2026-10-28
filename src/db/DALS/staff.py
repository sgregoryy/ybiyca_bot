from datetime import datetime
from typing import List, Optional

from sqlalchemy import select, delete, update, func

from src.db.database import get_db
from src.db.models import Staff, AdminAudit


class StaffDAL:
    db = get_db()

    @staticmethod
    async def get(user_id: int) -> Optional[Staff]:
        row = await StaffDAL.db.fetchrow(select(Staff).where(Staff.user_id == user_id))
        return row[0] if row else None

    @staticmethod
    async def list_all() -> List[Staff]:
        rows = await StaffDAL.db.fetch(select(Staff).order_by(Staff.id))
        return [r[0] for r in rows]

    @staticmethod
    async def add(user_id: int, role: str, name: Optional[str], added_by: int) -> Staff:
        existing = await StaffDAL.get(user_id)
        if existing:
            await StaffDAL.db.execute(update(Staff).where(Staff.user_id == user_id).values(role=role, name=name or existing.name))
            return await StaffDAL.get(user_id)
        async with StaffDAL.db.session() as session:
            m = Staff(user_id=user_id, role=role, name=name, added_by=added_by, added_at=datetime.now())
            session.add(m)
            await session.commit()
            return m

    @staticmethod
    async def set_role(user_id: int, role: str) -> None:
        await StaffDAL.db.execute(update(Staff).where(Staff.user_id == user_id).values(role=role))

    @staticmethod
    async def remove(user_id: int) -> bool:
        res = await StaffDAL.db.execute(delete(Staff).where(Staff.user_id == user_id))
        return res.rowcount > 0


class AuditDAL:
    db = get_db()

    @staticmethod
    async def add(admin_id: int, admin_name: Optional[str], action: str, target: str = "", details: str = "") -> None:
        async with AuditDAL.db.session() as session:
            session.add(AdminAudit(admin_id=admin_id, admin_name=admin_name, action=action,
                                   target=(target or "")[:200], details=(details or "")[:1000],
                                   created_at=datetime.now()))
            await session.commit()

    @staticmethod
    async def list(limit: int = 15, offset: int = 0) -> List[AdminAudit]:
        rows = await AuditDAL.db.fetch(select(AdminAudit).order_by(AdminAudit.id.desc()).limit(limit).offset(offset))
        return [r[0] for r in rows]

    @staticmethod
    async def count() -> int:
        return await AuditDAL.db.fetchval(select(func.count()).select_from(AdminAudit)) or 0
