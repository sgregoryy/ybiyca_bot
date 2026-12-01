"""Global aiogram outer middleware: applies to messages and callbacks.

No exception for untrusted callbacks. Admin owner account can always recover access.
"""
import logging
from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message
from src.config import config
from src.utils.access_control import status

logger = logging.getLogger(__name__)


class RestrictionMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        sender = getattr(event, 'from_user', None)
        if sender and sender.id not in config.telegram.admin_ids:
            try:
                is_blocked, is_muted = await status(sender.id)
            except Exception:
                logger.exception('Unable to verify user restrictions; refusing event')
                return None  # fail closed for user requests when DB is offline
            if is_blocked:
                if isinstance(event, CallbackQuery):
                    await event.answer('Доступ ограничен', show_alert=True)
                elif isinstance(event, Message):
                    await event.answer('Доступ ограничен. Обратитесь к администратору.')
                return None
            if is_muted:
                if isinstance(event, CallbackQuery):
                    await event.answer('Сообщения временно ограничены', show_alert=True)
                return None
        return await handler(event, data)
