from aiogram.filters import BaseFilter
from aiogram.types import CallbackQuery, Message
from typing import Union

from src.utils import roles


class PermFilter(BaseFilter):
    """Пропускает владельцев и сотрудников, у роли которых есть право perm."""

    def __init__(self, perm: str):
        super().__init__()
        self.perm = perm

    async def __call__(self, event: Union[Message, CallbackQuery]) -> bool:
        return await roles.has_perm(event.from_user.id, self.perm)


class AnyStaffFilter(BaseFilter):
    """Любой сотрудник (владелец или роль из таблицы staff)."""

    async def __call__(self, event: Union[Message, CallbackQuery]) -> bool:
        return await roles.get_role(event.from_user.id) is not None
