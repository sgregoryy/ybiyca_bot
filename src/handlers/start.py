from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters import Command
from src.handlers.admin import load_sponsor_channel_data
from src.keyboards.inline import SubscriptionKeyboard, WebAppKeyboard
from src.db.DALS.tariff import TariffDAL
from src.keyboards.reply import MainKeyboard
from src.db.DALS.user import UserDAL
from src.config import config
import html
import logging

router = Router()
logger = logging.getLogger(__name__)


async def check_all_channels_subscription(bot: Bot, user_id):
    """Проверяет подписку на все спонсорские каналы"""
    sponsor_data = load_sponsor_channel_data()  # Уже всегда список
    
    if not sponsor_data:
        return True  # Если каналов нет, считаем что подписан
    
    for channel in sponsor_data:
        channel_id = channel.get('channel_id')
        if channel_id:
            try:
                member = await bot.get_chat_member(chat_id=channel_id, user_id=user_id)
                if member.status in ["left", "kicked", "banned"]:
                    return False
            except Exception as e:
                logger.error(f"Ошибка при проверке подписки на канал {channel_id}: {e}")
                return False
    
    return True

def get_sponsor_channels_keyboard():
    """Создает клавиатуру со всеми спонсорскими каналами"""
    sponsor_data = load_sponsor_channel_data()  # Уже всегда список
    
    if not sponsor_data:
        return None
    
    # Создаем список каналов для клавиатуры
    channels_list = []
    for channel in sponsor_data:
        if channel.get('channel_id') and channel.get('channel_link'):
            channels_list.append({
                'name': channel.get('channel_name', 'Канал'),
                'invite_link': channel.get('channel_link')
            })
    
    return SubscriptionKeyboard.channels_list(channels_list) if channels_list else None

async def offer_plan_from_payload(message: Message, payload: str):
    """Deep link из мини-аппа: /start plan_<id> -> показываем тариф и кнопку оплаты"""
    if payload.startswith("buy_"):
        from src.db.DALS.service import ServiceDAL
        try:
            service = await ServiceDAL.get_by_id(int(payload[4:]))
        except ValueError:
            return
        if service and service.is_active and service.price:
            await message.answer(
                f"🧩 <b>{html.escape(service.name)}</b>\nК оплате: <b>{service.price:g} ₽</b>",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="💳 Оплатить", callback_data=f"usbuy:{service.id}")]]),
                parse_mode="HTML",
            )
        return
    if not payload.startswith("plan_"):
        return
    try:
        plan = await TariffDAL.get_by_id(int(payload[5:]))
    except ValueError:
        return
    if not plan or not plan.is_active:
        return
    await message.answer(
        f"Вы выбрали тариф: <b>{plan.name}</b>\nСумма: <b>{plan.price}₽</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="💳 Перейти к оплате", callback_data=f"plan:{plan.id}")
        ]]),
        parse_mode="HTML",
    )


@router.message(Command("start"))
async def cmd_start(message: Message):
    parts = (message.text or "").split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""
    user = await UserDAL.get_or_create(
        telegram_id=message.from_user.id,
        username=message.from_user.username,
        full_name=f"{message.from_user.first_name} {message.from_user.last_name or ''}",
    )

    if not config.telegram.require_subscription:
        await show_main_menu(message)
        await offer_plan_from_payload(message, payload)
        return

    is_subscribed = await check_all_channels_subscription(message.bot, message.from_user.id)

    if not is_subscribed:
        try:
            with open("welcome_message.txt", "r", encoding="utf-8") as f:
                welcome_template = f.read().strip()
        except:
            welcome_template = "👋 Добро пожаловать!"
        
        text = welcome_template + '\n\nДля использования бота нужно подписаться на каналы:'
        
        keyboard = get_sponsor_channels_keyboard()
        if keyboard:
            await message.answer(text, reply_markup=keyboard)
        else:
            await show_main_menu(message)
            await offer_plan_from_payload(message, payload)
    else:
        await show_main_menu(message)
        await offer_plan_from_payload(message, payload)

@router.callback_query(F.data == "check_subscription")
async def check_subscription_callback(callback: CallbackQuery):
    if not config.telegram.require_subscription:
        await callback.message.delete()
        await show_main_menu(callback.message)
        await callback.answer("Теперь вы можете пользоваться ботом")
        return

    is_subscribed = await check_all_channels_subscription(callback.bot, callback.from_user.id)

    if is_subscribed:
        await callback.message.delete()
        await show_main_menu(callback.message)
        await callback.answer("Спасибо за подписку! Теперь вы можете пользоваться ботом")
    else:
        await callback.answer("Вы подписаны не на все каналы. Пожалуйста, подпишитесь на все каналы", show_alert=True)

@router.callback_query(F.data == "update_channel_subscriptions")
async def update_subscriptions_callback(callback: CallbackQuery):
    """Обновление статуса подписок на каналы"""
    if not config.telegram.require_subscription:
        await callback.message.delete()
        await show_main_menu(callback.message)
        await callback.answer("Теперь вы можете пользоваться ботом")
        return

    is_subscribed = await check_all_channels_subscription(callback.bot, callback.from_user.id)

    if is_subscribed:
        await callback.message.delete()
        await show_main_menu(callback.message)
        await callback.answer("Отлично! Вы подписаны на все каналы")
    else:
        await callback.answer("Вы подписаны не на все каналы", show_alert=True)
        

async def show_main_menu(message: Message):
    # Try to read custom welcome message from file
    try:
        with open("welcome_message.txt", "r", encoding="utf-8") as f:
            welcome_template = f.read().strip()
            text =  welcome_template
    except:
        welcome_template = "👋 Добро пожаловать, {first_name}!\n\nВыберите действие из меню"
        text = welcome_template.format(first_name=message.from_user.first_name)
    
    # Insert user's first name
    
    
    await message.answer(text, reply_markup=MainKeyboard.main_menu())

    if config.webapp.webhook_base_url.startswith("https://"):
        await message.answer("👇 Тарифы, подписка и заявка на ремонт — в мини-аппе", reply_markup=WebAppKeyboard.open_app())