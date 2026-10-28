"""Запись действий администраторов в журнал. Ошибки журнала никогда не ломают основное действие."""
import logging
from typing import Optional

logger = logging.getLogger(__name__)


def who(user) -> tuple[int, str]:
    """(id, имя) из aiogram User."""
    name = user.full_name or ""
    if getattr(user, "username", None):
        name += f" (@{user.username})"
    return user.id, name.strip()


async def log(actor_id: int, action: str, target: str = "", details: str = "", name: Optional[str] = None) -> None:
    try:
        from src.db.DALS.staff import AuditDAL
        await AuditDAL.add(actor_id, name, action, target, details)
    except Exception as e:
        logger.error(f"Не удалось записать в журнал ({action}): {e}")
