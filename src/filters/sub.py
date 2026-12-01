import json
import os
from aiogram.types import CallbackQuery, Message, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters import BaseFilter
from aiogram.utils.i18n import lazy_gettext as __
from typing import Union, Dict, Any
from src.keyboards.inline import SubscriptionKeyboard
from src.config import config
import logging

logger = logging.getLogger(__name__)

SPONSOR_CHANNEL_FILE = "sponsor_channel.json"

def load_sponsor_channel_data():
    """Загружает данные спонсорских каналов из файла"""
    try:
        if os.path.exists(SPONSOR_CHANNEL_FILE):
            with open(SPONSOR_CHANNEL_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                # Если старый формат (один канал) - преобразуем в список
                if isinstance(data, dict) and data.get('channel_id'):
                    return [data]
                elif isinstance(data, list):
                    return data
                else:
                    return []
        else:
            # Возвращаем данные из конфига по умолчанию как список
            if config.telegram.sponsor_channel_id:
                return [{
                    "channel_id": config.telegram.sponsor_channel_id,
                    "channel_link": config.telegram.sponsor_channel_link,
                    "channel_name": "Спонсорский канал"
                }]
            else:
                return []
    except Exception as e:
        logger.error(f"Ошибка загрузки данных спонсорских каналов: {e}")
        return []

class SubscriptionFilter(BaseFilter):
    """
    Фильтр для проверки подписки пользователя на спонсорский канал.
    Используется только если config.telegram.require_subscription=True
    """
    async def __call__(self, event: Union[Message, CallbackQuery]) -> bool:
        if not config.telegram.require_subscription:
            return True 

        # Загружаем актуальные данные спонсорских каналов
        sponsor_data = load_sponsor_channel_data()
        
        if not sponsor_data:
            return True

        if isinstance(event, Message):
            bot = event.bot
            user_id = event.from_user.id
        elif isinstance(event, CallbackQuery):
            bot = event.bot
            user_id = event.from_user.id
        else:
            return False
            
        if user_id in config.telegram.admin_ids:
            return True
        from src.utils.roles import get_role
        if await get_role(user_id):  # сотрудникам с ролью спонсорская подписка не нужна
            return True
        
        # Проверяем подписку на все спонсорские каналы
        for channel in sponsor_data:
            channel_id = channel.get('channel_id')
            if not channel_id:
                continue
                
            try:
                member = await bot.get_chat_member(chat_id=channel_id, user_id=user_id)
                if member.status in ('left', 'kicked', 'banned') or (
                        member.status == 'restricted' and not getattr(member, 'is_member', False)):
                    # Если не подписан хотя бы на один канал
                    if isinstance(event, Message):
                        # Загружаем приветственное сообщение
                        try:
                            with open("welcome_message.txt", "r", encoding="utf-8") as f:
                                welcome_template = f.read().strip()
                        except:
                            welcome_template = "👋 Добро пожаловать!"
                        
                        text = welcome_template + '\n\nДля использования бота нужно подписаться на каналы:'
                        
                        # Создаем клавиатуру со всеми каналами
                        channels_list = []
                        for ch in sponsor_data:
                            if ch.get('channel_id') and ch.get('channel_link'):
                                channels_list.append({
                                    'name': ch.get('channel_name', 'Канал'),
                                    'invite_link': ch.get('channel_link')
                                })
                        
                        keyboard = SubscriptionKeyboard.channels_list(channels_list) if channels_list else None
                        
                        await bot.send_message(
                            chat_id=user_id,
                            text=text,
                            reply_markup=keyboard
                        )
                    if isinstance(event, CallbackQuery):
                        await event.answer("Сначала подпишитесь на спонсорский канал", show_alert=True)
                    return False
            except Exception as e:
                logger.error(f"Ошибка при проверке подписки на канал {channel_id}: {e}")
                if isinstance(event, CallbackQuery):
                    await event.answer("Не удалось проверить подписку. Повторите позже", show_alert=True)
                elif isinstance(event, Message):
                    await event.answer("Проверка подписки временно недоступна. Повторите позже.")
                return False
                
        return True