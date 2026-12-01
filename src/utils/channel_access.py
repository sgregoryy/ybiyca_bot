import logging
import time
from datetime import datetime
from typing import List, Dict, Any, Optional, Tuple
from aiogram import Bot

from src.db.DALS.subscription import SubscriptionDAL
from src.db.DALS.channel import ChannelDAL
from src.db.models import Channel
from src.utils.access_control import status
from src.utils.subscription_clock import subscription_now

logger = logging.getLogger(__name__)


async def check_user_channel_subscription(bot: Bot, user_id: int, channel_id: int, *, strict: bool = False) -> bool:
    """
    Проверяет, подписан ли пользователь на указанный канал

    Args:
        bot: Объект бота
        user_id: ID пользователя в Telegram
        channel_id: ID канала в Telegram

    Returns:
        True если пользователь подписан на канал, False в противном случае
    """
    try:
        member = await bot.get_chat_member(chat_id=channel_id, user_id=user_id)
        if member.status == "restricted":
            return bool(getattr(member, "is_member", False))
        return member.status not in ["left", "kicked", "banned"]
    except Exception as e:
        logger.error(f"Ошибка при проверке подписки пользователя {user_id} на канал {channel_id}: {e}")
        if strict:
            raise
        return False


async def get_user_available_channel(telegram_user_id: int) -> Optional[Channel]:
    """
    Получает канал, к которому пользователь имеет доступ согласно его подписке

    Args:
        telegram_user_id: ID пользователя в Telegram

    Returns:
        Канал, к которому пользователь имеет доступ, или None
    """

    if (await status(telegram_user_id))[0]:
        return None
    subscription_data = await SubscriptionDAL.get_by_telegram_id(telegram_user_id)
    if not subscription_data:
        return None

    subscription, plan, _ = subscription_data

    channel = await ChannelDAL.get_by_id(plan.channel_id)

    return channel


async def check_user_channel_access(telegram_user_id: int, channel_id: int) -> bool:
    """
    Проверяет, имеет ли пользователь доступ к каналу согласно его подписке

    Args:
        telegram_user_id: ID пользователя в Telegram
        channel_id: ID канала в базе данных

    Returns:
        True если пользователь имеет доступ к каналу, False в противном случае
    """

    if (await status(telegram_user_id))[0]:
        return False
    subscription_data = await SubscriptionDAL.get_by_telegram_id(telegram_user_id)
    if not subscription_data:
        return False

    subscription, plan, _ = subscription_data

    return plan.channel_id == channel_id


async def get_user_channel_invite(telegram_user_id: int) -> Optional[Dict[str, Any]]:
    """
    Информация о канале по активной подписке.
    Постоянную invite_link из БД не отдаём — только через create_personal_invite.
    """
    channel = await get_user_available_channel(telegram_user_id)

    if not channel:
        return None

    return {
        "id": channel.id,
        "name": channel.name,
        "telegram_id": channel.channel_id,
        "invite_link": None,  # одноразовая ссылка — только через create_personal_invite
    }


async def check_and_invite_to_channel(bot: Bot, telegram_user_id: int) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """
    Проверяет подписку пользователя на доступный ему канал.
    Постоянную ссылку не отдаём.
    """
    channel = await get_user_available_channel(telegram_user_id)

    if not channel:
        return False, None

    is_subscribed = await check_user_channel_subscription(bot, telegram_user_id, channel.channel_id)

    channel_info = {
        "id": channel.id,
        "name": channel.name,
        "telegram_id": channel.channel_id,
        "invite_link": None,
    }

    return is_subscribed, channel_info


async def process_join_request(bot: Bot, user_id: int, requested_channel_id: int) -> bool:
    """
    Проверяет, имеет ли пользователь право на доступ к запрашиваемому каналу

    Args:
        bot: Объект бота
        user_id: ID пользователя в Telegram
        requested_channel_id: ID канала в Telegram

    Returns:
        True если пользователь имеет доступ, False иначе
    """
    try:

        channel = await ChannelDAL.get_by_telegram_id(requested_channel_id)
        if not channel:
            logger.warning(f"Канал {requested_channel_id} не найден в базе данных")
            return False

        has_access = await check_user_channel_access(user_id, channel.id)

        if has_access:
            logger.info(f"Пользователь {user_id} имеет доступ к каналу {requested_channel_id}")
        else:
            logger.info(f"Пользователь {user_id} не имеет доступа к каналу {requested_channel_id}")

        return has_access
    except Exception as e:
        logger.error(f"Ошибка при проверке доступа к каналу: {e}")
        return False


INVITE_TTL = 600  # секунд
INVITE_COOLDOWN = 20  # секунд между созданием ссылок одним пользователем
_last_invite: Dict[int, float] = {}
_invite_inflight: set[int] = set()


class InviteError(Exception):
    """Ссылку выдать нельзя (текст можно показывать пользователю)."""


async def create_personal_invite(bot: Bot, tg_id: int) -> Tuple[str, Channel]:
    """Персональная ссылка-заявка на 10 минут; отзыв после успешного входа."""
    if tg_id in _invite_inflight:
        raise InviteError("Ссылка уже создаётся. Подождите несколько секунд")
    _invite_inflight.add(tg_id)
    try:
        return await _create_invite(bot, tg_id)
    finally:
        _invite_inflight.discard(tg_id)


async def _create_invite(bot: Bot, tg_id: int) -> Tuple[str, Channel]:
    now = time.monotonic()
    if len(_last_invite) > 500:
        for k in [k for k, v in _last_invite.items() if now - v > 3600]:
            _last_invite.pop(k, None)
    if tg_id in _last_invite and now - _last_invite[tg_id] < INVITE_COOLDOWN:
        raise InviteError("Подождите несколько секунд перед новой ссылкой")

    if (await status(tg_id))[0]:
        raise InviteError("Доступ ограничен")
    data = await SubscriptionDAL.get_by_telegram_id(tg_id)
    if not data:
        raise InviteError("Нет активной подписки. Доступ закрыт")
    sub, plan, _ = data
    if sub.end_date.replace(tzinfo=None) < subscription_now():
        raise InviteError("Подписка закончилась. Доступ закрыт")
    channel = await ChannelDAL.get_by_id(plan.channel_id)
    if not channel or not channel.is_active:
        raise InviteError("Канал временно недоступен")
    try:
        # Telegram запрещает member_limit вместе с creates_join_request.
        # Имя привязывает ссылку к клиенту; обработчик заявки проверяет подписку
        # и отзывает персональную ссылку после одобрения.
        issued = int(time.time())
        invite = await bot.create_chat_invite_link(
            chat_id=channel.channel_id,
            expire_date=issued + INVITE_TTL,
            creates_join_request=True,
            name=f"u{tg_id}-{issued}",
        )
    except Exception as e:
        logger.error(f"Не удалось создать ссылку для {tg_id} в канале {channel.channel_id}: {e}")
        raise InviteError("Не удалось создать ссылку. Обратитесь к администратору")
    _last_invite[tg_id] = time.monotonic()
    return invite.invite_link, channel
