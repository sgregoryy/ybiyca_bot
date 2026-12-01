from aiogram import Router, Bot
from aiogram.types import ChatJoinRequest
from src.utils.channel_access import check_user_channel_subscription
from src.db.DALS.channel import ChannelDAL
from src.db.DALS.subscription import SubscriptionDAL
from src.utils.channel_access import process_join_request
from src.utils.access_control import status
import logging
import re
import time
from src.utils.channel_access import INVITE_TTL

logger = logging.getLogger(__name__)

router = Router()


@router.chat_join_request()
async def handle_join_request(chat_join_request: ChatJoinRequest, bot: Bot):
    """
    Обрабатывает запрос на вступление в канал.
    Проверяет, имеет ли пользователь доступ к каналу согласно своей подписке.
    """
    user_id = chat_join_request.from_user.id
    requested_channel_id = chat_join_request.chat.id
    try:
        is_blocked, _ = await status(user_id)
    except Exception:
        logger.exception("Не удалось проверить блокировку при запросе вступления")
        is_blocked = True
    if is_blocked:
        await chat_join_request.decline()
        return

    invite = getattr(chat_join_request, "invite_link", None)
    # Проверяем только персональные ссылки, созданные нашим ботом. Обычные
    # ссылки администраторов сохраняют действующую проверку подписки.
    personal = (re.fullmatch(r"u(\d+)-(\d+)", invite.name or "")
                if invite and invite.creator.id == bot.id else None)
    if personal and (int(personal[1]) != user_id or
                     int(personal[2]) + INVITE_TTL <= int(time.time())):
        await chat_join_request.decline()
        return

    channel = await ChannelDAL.get_by_telegram_id(requested_channel_id)

    if not channel or not channel.is_active:
        logger.warning(f"Канал {requested_channel_id} не найден в базе данных")

        try:
            await chat_join_request.decline()
        except Exception as e:
            logger.error(f"Ошибка при отклонении запроса на вступление: {e}")
        return

    all_subs = await SubscriptionDAL.get_all_active_by_telegram_id(user_id)
    subscription_data = None
    for row in all_subs:  # в мульти-канальном режиме подписок может быть несколько
        if subscription_data is None:
            subscription_data = row
        if row[1].channel_id == channel.id:
            subscription_data = row
            break

    if not subscription_data:

        try:
            await chat_join_request.decline()

            await bot.send_message(
                chat_id=user_id,
                text=(
                    "❌ Для доступа к этому каналу требуется активная подписка.\n\n"
                    "Пожалуйста, оформите подписку через бота, используя команду /start или "
                    "кнопку «💼 Тарифы» в меню бота."
                ),
            )
            logger.info(f"Отклонен запрос на вступление в канал {requested_channel_id}: нет активной подписки")
        except Exception as e:
            logger.error(f"Ошибка при отклонении запроса на вступление: {e}")
        return

    subscription, plan, _ = subscription_data

    if plan.channel_id == channel.id:
        try:

            await chat_join_request.approve()
            logger.info(f"Принят запрос на вступление в канал {requested_channel_id} от пользователя {user_id}")
            if personal:
                try:
                    await bot.revoke_chat_invite_link(chat_id=requested_channel_id, invite_link=invite.invite_link)
                except Exception:
                    logger.exception("Не удалось отозвать персональную ссылку; она истечёт по TTL")
        except Exception as e:
            logger.error(f"Ошибка при принятии запроса на вступление: {e}")
    else:
        try:

            await chat_join_request.decline()

            available_channel = await ChannelDAL.get_by_id(plan.channel_id)

            message = (
                "❌ Ваша текущая подписка не дает доступ к этому каналу.\n\n"
                f"У вас активна подписка на тариф «{plan.name}», который дает доступ "
                f"к каналу {available_channel.name if available_channel else 'неизвестный канал'}.\n\n"
                "Для доступа к выбранному каналу, пожалуйста, приобретите соответствующий тариф "
                "через команду /start или кнопку «💼 Тарифы» в меню бота."
            )

            await bot.send_message(chat_id=user_id, text=message)
            logger.info(
                f"Отклонен запрос на вступление в канал {requested_channel_id}: нет доступа с текущей подпиской"
            )
        except Exception as e:
            logger.error(f"Ошибка при отклонении запроса на вступление: {e}")
