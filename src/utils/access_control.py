"""Enforce owner-managed restrictions against bot & Mini App.

Restriction timestamps are naive UTC and independent of subscription civil dates.
"""
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import update, select
from src.db.DALS.user import UserDAL
from src.db.models import User


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def blocked(user: User | None) -> bool:
    return bool(user and user.is_blocked and (user.blocked_until is None or user.blocked_until > utc_now()))


def muted(user: User | None) -> bool:
    return bool(user and user.muted_until is not None and user.muted_until > utc_now())


# status() вызывается на КАЖДОЕ сообщение/нажатие в боте и каждый запрос Mini App, поэтому пользователя
# кэшируем на пару секунд. Срок блокировки/мута считается заново при каждом вызове (по времени),
# а set_block/unblock/set_mute/unmute сбрасывают кэш сразу.
_STATUS_TTL = 5.0
_STATUS_CACHE: dict[int, tuple[float, User | None]] = {}


def invalidate_status(tg_id: int | None = None) -> None:
    if tg_id is None:
        _STATUS_CACHE.clear()
    else:
        _STATUS_CACHE.pop(tg_id, None)


async def status(tg_id: int) -> tuple[bool, bool]:
    now = time.monotonic()
    hit = _STATUS_CACHE.get(tg_id)
    if hit and now - hit[0] < _STATUS_TTL:
        user = hit[1]
    else:
        user = await UserDAL.get_by_telegram_id(tg_id)  # при ошибке БД исключение уходит наверх, кэш не трогаем
        if len(_STATUS_CACHE) > 5000:
            _STATUS_CACHE.clear()
        _STATUS_CACHE[tg_id] = (now, user)
    return blocked(user), muted(user)


async def set_block(tg_id: int, days: int | None, reason: str) -> bool:
    until = None if days is None else utc_now() + timedelta(days=days)
    res = await UserDAL.db.execute(
        update(User).where(User.user_id == tg_id)
        .values(is_blocked=True, blocked_until=until, block_reason=reason)
        .returning(User.id))
    invalidate_status(tg_id)
    return res.scalar_one_or_none() is not None


async def unblock(tg_id: int) -> bool:
    res = await UserDAL.db.execute(
        update(User).where(User.user_id == tg_id)
        .values(is_blocked=False, blocked_until=None, block_reason=None)
        .returning(User.id))
    invalidate_status(tg_id)
    return res.scalar_one_or_none() is not None


async def set_mute(tg_id: int, days: int) -> bool:
    res = await UserDAL.db.execute(
        update(User).where(User.user_id == tg_id)
        .values(muted_until=utc_now() + timedelta(days=days))
        .returning(User.id))
    invalidate_status(tg_id)
    return res.scalar_one_or_none() is not None


async def unmute(tg_id: int) -> bool:
    res = await UserDAL.db.execute(
        update(User).where(User.user_id == tg_id)
        .values(muted_until=None).returning(User.id))
    invalidate_status(tg_id)
    return res.scalar_one_or_none() is not None
