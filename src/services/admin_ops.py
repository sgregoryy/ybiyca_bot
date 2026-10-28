"""Операции админки. Общий код для бота и мини-аппа: действие + уведомление клиента + запись в журнал."""
import html
import logging
from datetime import datetime
from typing import Optional, Tuple

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from src.config import config
from src.db.DALS.admin_ext import AdminStatsDAL
from src.db.DALS.channel import ChannelDAL
from src.db.DALS.repair import RepairDAL
from src.db.DALS.subscription import SubscriptionDAL
from src.db.DALS.tariff import TariffDAL
from src.db.DALS.user import UserDAL
from src.utils import audit, repair_status
from src.utils.repair_notify import notify_customer

logger = logging.getLogger(__name__)


class OpError(Exception):
    """Ожидаемая ошибка операции (показываем текст администратору)."""


def _app_button(text: str, tab: str):
    base = config.webapp.webhook_base_url.rstrip("/")
    if not base.startswith("https://"):
        return None
    return InlineKeyboardButton(text=text, web_app=WebAppInfo(url=f"{base}/app?tab={tab}"))


# ---------------- подписки ----------------
async def _user(tg_id: int):
    user = await UserDAL.get_by_telegram_id(tg_id)
    if not user:
        raise OpError("Клиент ещё не запускал бота, ему нельзя выдать доступ.")
    return user


async def grant_plan(bot: Bot, actor: int, tg_id: int, plan_id: int, actor_name: str = "") -> Tuple[datetime, str]:
    user = await _user(tg_id)
    plan = await TariffDAL.get_by_id(plan_id)
    if not plan:
        raise OpError("Тариф не найден.")
    result = await SubscriptionDAL.create_subscription(user.id, plan.id, consume_promo=False)
    if not result:
        raise OpError("Не удалось выдать подписку.")
    sub, plan = result
    channel = await ChannelDAL.get_by_id(plan.channel_id)
    rows = []
    if channel and channel.invite_link:
        rows.append([InlineKeyboardButton(text="Открыть канал", url=channel.invite_link)])
    try:
        await bot.send_message(
            tg_id, f"🎁 Вам выдана подписка «{html.escape(plan.name)}».\nДействует до {sub.end_date.strftime('%d.%m.%Y')}.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None)
    except Exception as e:
        logger.error(f"Не удалось уведомить клиента о выдаче: {e}")
    await audit.log(actor, "Выдал подписку", f"{tg_id}", f"{plan.name} до {sub.end_date:%d.%m.%Y}", actor_name)
    return sub.end_date, plan.name


async def extend_days(bot: Bot, actor: int, tg_id: int, days: int, actor_name: str = "") -> datetime:
    if not 1 <= days <= 3650:
        raise OpError("Срок продления должен быть от 1 до 3650 дней.")
    await _user(tg_id)
    data = await SubscriptionDAL.get_by_telegram_id(tg_id)
    if not data:
        raise OpError("У клиента нет активной подписки. Используйте «Выдать тариф».")
    sub = await SubscriptionDAL.extend_subscription(data[0].id, days)
    if not sub:
        raise OpError("Не удалось продлить подписку.")
    try:
        await bot.send_message(tg_id, f"➕ Ваша подписка продлена на {days} дн.\nТеперь она действует до {sub.end_date.strftime('%d.%m.%Y')}.")
    except Exception as e:
        logger.error(f"Не удалось уведомить клиента о продлении: {e}")
    await audit.log(actor, "Продлил подписку", f"{tg_id}", f"+{days} дн., до {sub.end_date:%d.%m.%Y}", actor_name)
    return sub.end_date


async def revoke(bot: Bot, actor: int, tg_id: int, actor_name: str = "") -> None:
    data = await SubscriptionDAL.get_by_telegram_id(tg_id)
    if not data:
        raise OpError("У клиента нет активной подписки.")
    sub, plan, _ = data
    await SubscriptionDAL.deactivate_subscription(sub.id)
    channel = await ChannelDAL.get_by_id(plan.channel_id)
    if channel and channel.is_active:
        try:  # как в cron: бан + разбан = удаление из канала без чёрного списка
            await bot.ban_chat_member(chat_id=channel.channel_id, user_id=tg_id)
            await bot.unban_chat_member(chat_id=channel.channel_id, user_id=tg_id, only_if_banned=True)
        except Exception as e:
            logger.error(f"Не удалось убрать {tg_id} из канала: {e}")
    await audit.log(actor, "Отозвал подписку", f"{tg_id}", plan.name, actor_name)


async def remind_expiring(bot: Bot, actor: int, tg_id: int, plan_name: str, end_date: datetime, actor_name: str = "") -> bool:
    text = (f"⏰ Ваша подписка «{html.escape(plan_name)}» заканчивается {end_date.strftime('%d.%m.%Y')}.\n"
            f"Продлите заранее, чтобы не потерять доступ.")
    btn = _app_button("🔁 Продлить", "tariffs")
    try:
        await bot.send_message(tg_id, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[[btn]]) if btn else None)
    except Exception as e:
        logger.error(f"Не удалось отправить напоминание {tg_id}: {e}")
        return False
    await audit.log(actor, "Напомнил о продлении", f"{tg_id}", plan_name, actor_name)
    return True


# ---------------- ремонты ----------------
async def _repair(repair_id: int):
    r = await RepairDAL.get(repair_id)
    if not r:
        raise OpError("Заявка не найдена.")
    return r


async def repair_set_status(bot: Bot, actor: int, repair_id: int, code: str, actor_name: str = ""):
    if code not in repair_status.ALL:
        raise OpError("Неизвестный статус.")
    cur = await _repair(repair_id)
    if cur.status == code:
        raise OpError("Этот статус уже установлен.")
    r = await RepairDAL.update(repair_id, status=code)
    await notify_customer(bot, r)
    await audit.log(actor, "Статус ремонта", f"#{repair_id}", f"{cur.status} → {code}", actor_name)
    return r


async def repair_set_price(bot: Bot, actor: int, repair_id: int, price: float, actor_name: str = ""):
    if price < 0 or price > 10_000_000:
        raise OpError("Некорректная стоимость.")
    await _repair(repair_id)
    r = await RepairDAL.update(repair_id, price=price, status="approval")
    await notify_customer(bot, r, "\nСогласуйте стоимость, напишите мастеру в Telegram.")
    await audit.log(actor, "Цена ремонта", f"#{repair_id}", f"{price:g} ₽", actor_name)
    return r


async def repair_set_track(bot: Bot, actor: int, repair_id: int, track: str, actor_name: str = ""):
    track = (track or "").strip()[:60]
    if not track:
        raise OpError("Введите трек-номер.")
    await _repair(repair_id)
    r = await RepairDAL.update(repair_id, track_out=track, status="shipped")
    await notify_customer(bot, r)
    await audit.log(actor, "Трек ремонта", f"#{repair_id}", track, actor_name)
    return r


async def repair_add_note(actor: int, repair_id: int, text: str, actor_name: str = "") -> None:
    text = (text or "").strip()
    if len(text) < 2:
        raise OpError("Заметка слишком короткая.")
    await _repair(repair_id)
    await AdminStatsDAL.add_note(repair_id, actor, text)
    await audit.log(actor, "Заметка к ремонту", f"#{repair_id}", text[:200], actor_name)


async def repair_set_warranty(actor: int, repair_id: int, days: Optional[int], actor_name: str = ""):
    if days is not None and not 0 <= days <= 3650:
        raise OpError("Срок гарантии от 1 до 3650 дней.")
    await _repair(repair_id)
    until = await AdminStatsDAL.set_warranty(repair_id, days)
    await audit.log(actor, "Гарантия ремонта", f"#{repair_id}", f"{days} дн." if days else "снята", actor_name)
    return until
