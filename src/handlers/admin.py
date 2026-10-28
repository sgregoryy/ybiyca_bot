from aiogram import Router, F
from aiogram.types import Message, CallbackQuery
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton
from src.filters.admin import AdminFilter
from src.keyboards.inline import AdminKeyboard
from src.utils.states import AdminStates
from src.db.DALS.user import UserDAL
from src.db.DALS.subscription import SubscriptionDAL
from src.db.DALS.tariff import TariffDAL
from src.db.DALS.payment import PaymentDAL
from src.db.DALS.channel import ChannelDAL
from src.config import config
import datetime
import logging
import asyncio
import json
import os
import re

router = Router()
logger = logging.getLogger(__name__)

router.message.filter(AdminFilter())
router.callback_query.filter(AdminFilter())

# Путь к файлу с данными спонсорского канала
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

def save_sponsor_channel_data(data):
    """Сохраняет данные спонсорских каналов в файл (всегда список)"""
    try:
        # Убеждаемся что сохраняем список
        if not isinstance(data, list):
            data = [data] if data else []
        
        with open(SPONSOR_CHANNEL_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True
    except Exception as e:
        logger.error(f"Ошибка сохранения данных спонсорских каналов: {e}")
        return False

def get_current_sponsor_channel():
    """Получает текущие данные спонсорского канала"""
    return load_sponsor_channel_data()

@router.message(Command("admin"))
async def cmd_admin(message: Message):
    await message.answer("👑 Панель администратора", reply_markup=AdminKeyboard.admin_menu())


@router.callback_query(F.data == "admin:statistics")
async def show_statistics(callback: CallbackQuery):
    total_users = len(await UserDAL.get_all())

    active_users = await SubscriptionDAL.count_active()

    new_users_today = len(await UserDAL.get_new_users_today())

    pending_payments = await PaymentDAL.count_pending()
    approved_payments = await PaymentDAL.get_revenue_stats()
    total_revenue = approved_payments.get("total_rub", 0)
    payment_count = approved_payments.get("payment_count", 0)

    plan_stats = {}
    if config.admin.manage_tariffs_enabled:
        plan_stats = await SubscriptionDAL.get_plan_statistics()

    stats_text = (
        f"📊 <b>Статистика бота</b>\n\n"
        f"👥 Всего пользователей: {total_users}\n"
        f"✅ Активных подписок: {active_users}\n"
        f"🆕 Новых пользователей сегодня: {new_users_today}\n\n"
        f"💰 <b>Статистика платежей:</b>\n"
        f"💸 Всего платежей: {payment_count}\n"
        f"💵 Общий доход: {total_revenue}₽\n"
        f"⏳ Ожидающих проверки: {pending_payments}\n\n"
    )

    if config.admin.manage_tariffs_enabled and plan_stats:
        stats_text += f"📋 <b>Подписки по тарифам:</b>\n"
        for plan_name, count in plan_stats.items():
            stats_text += f"- {plan_name}: {count}\n"

    await callback.message.edit_text(stats_text, reply_markup=AdminKeyboard.admin_menu(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "admin:manage_tariffs")
async def manage_tariffs(callback: CallbackQuery):

    if not config.admin.manage_tariffs_enabled:
        await callback.answer("Функция управления тарифами отключена", show_alert=True)
        return

    tariff_plans = await TariffDAL.get_all_plans()

    tariffs_text = f"📝 <b>Управление тарифами</b>\n\n"

    MAX_TEXT_LEN = 3800  # запас от лимита Telegram в 4096 символов
    shown_count = 0
    for i, plan in enumerate(tariff_plans, 1):
        entry = (
            f"{i}. <b>{plan.name}</b>\n"
            f"   Цена: {plan.price}₽\n"
            f"   Длительность: {plan.duration_days} дней\n"
            f"   Активен: {'✅' if plan.is_active else '❌'}\n\n"
        )
        if len(tariffs_text) + len(entry) > MAX_TEXT_LEN:
            break
        tariffs_text += entry
        shown_count += 1

    remaining = len(tariff_plans) - shown_count
    if remaining > 0:
        tariffs_text += f"… и ещё {remaining} тариф(ов). Полный список — в разделе редактирования."

    await callback.message.edit_text(tariffs_text, reply_markup=AdminKeyboard.manage_tariffs_menu(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "admin:manage_channels")
async def manage_channels(callback: CallbackQuery):
    if not config.admin.manage_channels_enabled or not config.channels.multi_channel_mode:
        await callback.answer(
            "Функция управления каналами отключена или бот не настроен на мультиканальный режим", show_alert=True
        )
        return

    channels_with_plans = await ChannelDAL.get_channels_with_plans()

    channels_text = f"📝 <b>Управление каналами доступа</b>\n\n"

    MAX_TEXT_LEN = 3800  # запас от лимита Telegram в 4096 символов
    if not channels_with_plans:
        channels_text += "Каналы не найдены. Добавьте первый канал."
    else:
        shown_count = 0
        for i, (channel, plans) in enumerate(channels_with_plans, 1):
            plan_names = [plan.name for plan in plans]
            plans_text = ", ".join(plan_names) if plan_names else "Нет тарифов"

            entry = (
                f"{i}. <b>{channel.name}</b>\n"
                f"   ID: {channel.channel_id}\n"
                f"   Активен: {'✅' if channel.is_active else '❌'}\n"
                f"   Тарифы: {plans_text}\n\n"
            )
            if len(channels_text) + len(entry) > MAX_TEXT_LEN:
                break
            channels_text += entry
            shown_count += 1

        remaining = len(channels_with_plans) - shown_count
        if remaining > 0:
            channels_text += f"… и ещё {remaining} канал(ов). Полный список — в разделе редактирования."

    await callback.message.edit_text(
        channels_text, reply_markup=AdminKeyboard.manage_channels_menu(), parse_mode="HTML"
    )
    await callback.answer()


@router.callback_query(F.data == "admin:sponsor_channel")
async def manage_sponsor_channel(callback: CallbackQuery):
    """Управление спонсорскими каналами"""
    sponsor_data = load_sponsor_channel_data()  # Теперь всегда список
    
    sponsor_text = f"📺 <b>Управление спонсорскими каналами</b>\n\n"
    
    if not sponsor_data:
        sponsor_text += "Спонсорские каналы не найдены."
    else:
        for i, channel in enumerate(sponsor_data, 1):
            sponsor_text += (
                f"{i}. <b>{channel.get('channel_name', 'Без названия')}</b>\n"
                f"   ID: {channel.get('channel_id', 'Не указан')}\n"
                f"   Ссылка: {channel.get('channel_link', 'Не указана')}\n\n"
            )
    
    await callback.message.edit_text(
        sponsor_text, 
        reply_markup=AdminKeyboard.sponsor_channels_menu(), 
        parse_mode="HTML"
    )
    await callback.answer()


@router.callback_query(F.data == "sponsor:add")
async def add_sponsor_channel(callback: CallbackQuery, state: FSMContext):
    """Добавление спонсорского канала"""
    await state.set_state(AdminStates.waiting_for_sponsor_name)
    await callback.message.answer("📝 Введите название спонсорского канала:")
    await callback.answer()

@router.message(AdminStates.waiting_for_sponsor_name)
async def process_sponsor_name_new(message: Message, state: FSMContext):
    if message.from_user.id not in config.telegram.admin_ids:
        return
    
    await state.update_data(channel_name=message.text.strip())
    await state.set_state(AdminStates.waiting_for_sponsor_id_new)
    await message.answer("🆔 Введите ID канала (с -100 в начале \nПример id 1111111, ввести -1001111111):")

@router.message(AdminStates.waiting_for_sponsor_id_new)
async def process_sponsor_id_new(message: Message, state: FSMContext):
    if message.from_user.id not in config.telegram.admin_ids:
        return
    
    try:
        channel_id = int(message.text.strip())
        await state.update_data(channel_id=channel_id)
        await state.set_state(AdminStates.waiting_for_sponsor_link_new)
        await message.answer("🔗 Введите ссылку на канал:")
    except ValueError:
        await message.answer("❌ ID должен быть числом:")

@router.message(AdminStates.waiting_for_sponsor_link_new)
async def process_sponsor_link_new(message: Message, state: FSMContext):
    if message.from_user.id not in config.telegram.admin_ids:
        return
    
    link = message.text.strip()
    if not link.startswith(('https://t.me/', 'http://t.me/', 't.me/')):
        await message.answer("❌ Ссылка должна начинаться с t.me/")
        return
    
    if not link.startswith('http'):
        link = 'https://' + link
    
    # Сохраняем канал
    data = await state.get_data()
    sponsor_data = load_sponsor_channel_data()  # Уже список
    
    new_channel = {
        "channel_name": data['channel_name'],
        "channel_id": data['channel_id'],
        "channel_link": link
    }
    
    sponsor_data.append(new_channel)
    
    if save_sponsor_channel_data(sponsor_data):
        await state.clear()
        await message.answer(f"✅ Спонсорский канал '{new_channel['channel_name']}' добавлен!")
    else:
        await message.answer("❌ Ошибка при сохранении")
        

@router.callback_query(F.data == "sponsor:list_delete")
async def list_sponsors_for_delete(callback: CallbackQuery):
    """Список спонсорских каналов для удаления"""
    sponsor_data = load_sponsor_channel_data()  # Уже список
    
    if not sponsor_data:
        await callback.answer("Нет каналов для удаления", show_alert=True)
        return
    
    text = "🗑 <b>Выберите канал для удаления:</b>\n\n"
    
    await callback.message.edit_text(
        text,
        reply_markup=AdminKeyboard.delete_sponsors_list(sponsor_data),
        parse_mode="HTML"
    )
    await callback.answer()

@router.callback_query(F.data.startswith("delete_sponsor:"))
async def delete_sponsor_channel(callback: CallbackQuery):
    """Удаление спонсорского канала"""
    channel_index = int(callback.data.split(":")[1])
    sponsor_data = load_sponsor_channel_data()  # Уже список
    
    if 0 <= channel_index < len(sponsor_data):
        deleted_channel = sponsor_data.pop(channel_index)
        if save_sponsor_channel_data(sponsor_data):
            await callback.answer(f"Канал '{deleted_channel['channel_name']}' удален", show_alert=True)
            await manage_sponsor_channel(callback)
        else:
            await callback.answer("Ошибка при удалении", show_alert=True)


@router.callback_query(F.data == "admin:back_to_menu")
async def back_to_admin_menu(callback: CallbackQuery):
    await callback.message.edit_text("👑 Панель администратора", reply_markup=AdminKeyboard.admin_menu())
    await callback.answer()


@router.callback_query(F.data == "edit_welcome_message")
async def edit_welcome_message_cmd(callback: CallbackQuery, state: FSMContext):
    """Handler for editing welcome message"""
    # Check if user is admin
    if callback.from_user.id not in config.telegram.admin_ids:
        await callback.answer("У вас нет доступа к этой функции", show_alert=True)
        return
    
    # Read current welcome message from config file
    try:
        with open("welcome_message.txt", "r", encoding="utf-8") as f:
            current_msg = f.read().strip()
    except:
        current_msg = "👋 Добро пожаловать, {first_name}!\n\nВыберите действие из меню"
    
    await state.set_state(AdminStates.waiting_for_welcome_message)
    
    await callback.message.answer(
        f"Текущее приветственное сообщение:\n\n"
        f"{current_msg}\n\n"
        f"Отправьте новое приветственное сообщение.\n"
    )
    
    await callback.answer()
    
    
@router.message(AdminStates.waiting_for_welcome_message)
async def save_welcome_message(message: Message, state: FSMContext):
    """Save the new welcome message"""
    # Check if user is admin
    if message.from_user.id not in config.telegram.admin_ids:
        return
    
    new_message = message.text
    
    if not new_message:
        await message.answer("Сообщение не может быть пустым. Пожалуйста, отправьте текст сообщения.")
        return
    
    # Save to file
    with open("welcome_message.txt", "w", encoding="utf-8") as f:
        f.write(new_message)
    
    await state.clear()
    
    await message.answer(
        f"✅ Приветственное сообщение успешно изменено!\n\n"
        f"Новое сообщение:\n{new_message}"
    )