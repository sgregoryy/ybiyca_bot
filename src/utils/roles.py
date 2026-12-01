"""Роли сотрудников. Владельцы — ID из ADMIN_IDS (.env), остальные хранятся в таблице staff."""
import time
from typing import List, Optional

from src.config import config

ROLE_TITLES = {"owner": "👑 Владелец", "manager": "🧑‍💼 Менеджер", "master": "🔧 Мастер"}

# Что разрешено ролям (владелец может всё)
PERMS = {
    "manager": {"users", "promo", "broadcast", "repairs", "services"},
    "master": {"repairs"},
}
ASSIGNABLE_ROLES = ["manager", "master"]

_CACHE: dict[int, tuple[float, Optional[str]]] = {}
_TTL = 30


def invalidate() -> None:
    _CACHE.clear()


def can(role: Optional[str], perm: str) -> bool:
    if role == "owner":
        return True
    return bool(role) and perm in PERMS.get(role, set())


def perms_of(role: Optional[str]) -> List[str]:
    if role == "owner":
        return ["users", "promo", "broadcast", "repairs", "services", "finance", "team", "audit", "settings", "manage_access"]
    return sorted(PERMS.get(role, set())) if role else []


async def get_role(user_id: int, *, fresh: bool = False) -> Optional[str]:
    if user_id in config.telegram.admin_ids:
        return "owner"
    hit = _CACHE.get(user_id)
    if hit and not fresh and time.monotonic() - hit[0] < _TTL:
        return hit[1]
    from src.db.DALS.staff import StaffDAL
    member = await StaffDAL.get(user_id)
    role = member.role if member and member.role in ASSIGNABLE_ROLES else None
    if len(_CACHE) >= 5000:
        now = time.monotonic()
        for key in [key for key, value in _CACHE.items() if now - value[0] >= _TTL]:
            _CACHE.pop(key, None)
        if len(_CACHE) >= 5000:
            _CACHE.pop(next(iter(_CACHE)), None)
    _CACHE[user_id] = (time.monotonic(), role)
    return role


async def has_perm(user_id: int, perm: str) -> bool:
    return can(await get_role(user_id), perm)


async def staff_ids(perm: str) -> List[int]:
    """Кому слать уведомления по теме: владельцы + сотрудники с нужным правом."""
    ids = list(config.telegram.admin_ids)
    from src.db.DALS.staff import StaffDAL
    for m in await StaffDAL.list_all():
        if perm in PERMS.get(m.role, set()) and m.user_id not in ids:
            ids.append(m.user_id)
    return ids
