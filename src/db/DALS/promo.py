from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from sqlalchemy import select, update, delete, and_, func

from src.db.database import get_db
from src.db.models import PromoCode, PromoRedemption, User

RESERVE_HOURS = 24  # сколько часов держится скидка после ввода кода

# защита от подбора кодов: не более 8 неудачных попыток в час на пользователя
_fails: dict = {}


def blocked(tg_id: int, limit: int = 8, window: int = 3600) -> bool:
    import time
    now = time.time()
    _fails[tg_id] = [t for t in _fails.get(tg_id, []) if now - t < window]
    if len(_fails) > 2000:
        for k in [k for k, v in _fails.items() if not v or now - v[-1] > window]:
            _fails.pop(k, None)
    return len(_fails[tg_id]) >= limit


def register_fail(tg_id: int) -> None:
    import time
    _fails.setdefault(tg_id, []).append(time.time())


def normalize(code: str) -> str:
    return (code or "").strip().upper().replace(" ", "")


def apply_discount(promo: PromoCode, price: float) -> float:
    """Цена со скидкой (минимум 1 ₽)."""
    if promo.kind == "percent":
        new = price * (1 - promo.value / 100.0)
    else:
        new = price - promo.value
    return max(round(new, 2), 1.0)


def describe(promo: PromoCode) -> str:
    return f"−{promo.value:g}%" if promo.kind == "percent" else f"−{promo.value:g} ₽"


class PromoDAL:
    db = get_db()

    @staticmethod
    async def create(code: str, kind: str, value: float, max_uses: Optional[int], valid_days: Optional[int]) -> Optional[PromoCode]:
        code = normalize(code)
        if await PromoDAL.get_by_code(code):
            return None
        now = datetime.now()
        async with PromoDAL.db.session() as session:
            p = PromoCode(code=code, kind=kind, value=value, max_uses=max_uses or None,
                          valid_until=(now + timedelta(days=valid_days)) if valid_days else None,
                          is_active=True, created_at=now)
            session.add(p)
            await session.commit()
            return p

    @staticmethod
    async def get_by_code(code: str) -> Optional[PromoCode]:
        row = await PromoDAL.db.fetchrow(select(PromoCode).where(PromoCode.code == normalize(code)))
        return row[0] if row else None

    @staticmethod
    async def get_by_id(promo_id: int) -> Optional[PromoCode]:
        row = await PromoDAL.db.fetchrow(select(PromoCode).where(PromoCode.id == promo_id))
        return row[0] if row else None

    @staticmethod
    async def list_all(limit: int = 30) -> List[PromoCode]:
        rows = await PromoDAL.db.fetch(select(PromoCode).order_by(PromoCode.id.desc()).limit(limit))
        return [r[0] for r in rows]

    @staticmethod
    async def toggle(promo_id: int) -> Optional[PromoCode]:
        p = await PromoDAL.get_by_id(promo_id)
        if not p:
            return None
        await PromoDAL.db.execute(update(PromoCode).where(PromoCode.id == promo_id).values(is_active=not p.is_active))
        return await PromoDAL.get_by_id(promo_id)

    @staticmethod
    async def delete(promo_id: int) -> None:
        await PromoDAL.db.execute(delete(PromoRedemption).where(PromoRedemption.promo_id == promo_id))
        await PromoDAL.db.execute(delete(PromoCode).where(PromoCode.id == promo_id))

    @staticmethod
    async def usage(promo_id: int, exclude_tg: Optional[int] = None) -> Tuple[int, int]:
        """(использовано, зарезервировано сейчас)"""
        now = datetime.now()
        used_q = select(func.count()).select_from(PromoRedemption).where(
            and_(PromoRedemption.promo_id == promo_id, PromoRedemption.status == "used"))
        res_q = select(func.count()).select_from(PromoRedemption).where(
            and_(PromoRedemption.promo_id == promo_id, PromoRedemption.status == "active", PromoRedemption.expires_at > now))
        if exclude_tg is not None:
            res_q = res_q.where(PromoRedemption.tg_user_id != exclude_tg)
        used = await PromoDAL.db.fetchval(used_q) or 0
        reserved = await PromoDAL.db.fetchval(res_q) or 0
        return int(used), int(reserved)

    @staticmethod
    async def activate(tg_user_id: int, code: str) -> Tuple[bool, str, Optional[PromoCode]]:
        """Проверяет код и резервирует скидку для клиента на RESERVE_HOURS часов."""
        code = normalize(code)
        now = datetime.now()
        async with PromoDAL.db.session() as session:
            async with session.begin():
                # Serialize activations of this promo, including all of its reserved slots.
                promo = (await session.execute(select(PromoCode).where(
                    PromoCode.code == code).with_for_update())).scalar_one_or_none()
                if not promo or not promo.is_active:
                    return False, "Такого промокода нет или он отключён.", None
                if promo.valid_until and promo.valid_until < now:
                    return False, "Срок действия промокода истёк.", None
                already = (await session.execute(select(func.count()).select_from(PromoRedemption).where(
                    PromoRedemption.promo_id == promo.id, PromoRedemption.tg_user_id == tg_user_id,
                    PromoRedemption.status == "used"))).scalar_one()
                if already:
                    return False, "Вы уже использовали этот промокод.", None
                if promo.max_uses:
                    used = (await session.execute(select(func.count()).select_from(PromoRedemption).where(
                        PromoRedemption.promo_id == promo.id, PromoRedemption.status == "used"))).scalar_one()
                    reserved = (await session.execute(select(func.count()).select_from(PromoRedemption).where(
                        PromoRedemption.promo_id == promo.id, PromoRedemption.status == "active",
                        PromoRedemption.expires_at > now,
                        PromoRedemption.tg_user_id != tg_user_id))).scalar_one()
                    if used + reserved >= promo.max_uses:
                        return False, "Лимит использований этого промокода исчерпан.", None
                await session.execute(delete(PromoRedemption).where(
                    PromoRedemption.tg_user_id == tg_user_id,
                    PromoRedemption.status == "active"))
                session.add(PromoRedemption(promo_id=promo.id, tg_user_id=tg_user_id,
                                            status="active", created_at=now,
                                            expires_at=now + timedelta(hours=RESERVE_HOURS)))
        return True, "ok", promo

    @staticmethod
    async def get_active_for_user(tg_user_id: int) -> Optional[PromoCode]:
        now = datetime.now()
        row = await PromoDAL.db.fetchrow(
            select(PromoCode).join(PromoRedemption, PromoRedemption.promo_id == PromoCode.id).where(and_(
                PromoRedemption.tg_user_id == tg_user_id, PromoRedemption.status == "active",
                PromoRedemption.expires_at > now, PromoCode.is_active == True))
            .order_by(PromoRedemption.id.desc()))
        if not row:
            return None
        promo = row[0]
        if promo.valid_until and promo.valid_until < now:
            return None
        return promo

    @staticmethod
    async def price_for_user(tg_user_id: int, price: float) -> float:
        promo = await PromoDAL.get_active_for_user(tg_user_id)
        return apply_discount(promo, price) if promo else price

    @staticmethod
    async def consume_for_db_user(db_user_id: int) -> None:
        """Подписка оплачена: активированный промокод считается использованным."""
        row = await PromoDAL.db.fetchrow(select(User.user_id).where(User.id == db_user_id))
        if not row:
            return
        await PromoDAL.db.execute(
            update(PromoRedemption)
            .where(and_(PromoRedemption.tg_user_id == row[0], PromoRedemption.status == "active",
                        PromoRedemption.expires_at > datetime.now()))
            .values(status="used", used_at=datetime.now()))
