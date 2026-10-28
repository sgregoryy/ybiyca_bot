import html
import logging

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from src.config import config
from src.utils.roles import staff_ids
from src.db.models import Service

logger = logging.getLogger(__name__)

GRANT_OPTIONS = [(1, "1 ч"), (24, "24 ч"), (168, "7 дн")]


def webapp_enabled() -> bool:
    return config.webapp.webhook_base_url.startswith("https://")


def access_url(token: str) -> str:
    return f"{config.webapp.webhook_base_url.rstrip('/')}/access/{token}"


def hours_text(hours: int) -> str:
    if hours % 24 == 0 and hours >= 24:
        return f"{hours // 24} дн."
    return f"{hours} ч."


async def notify_admins_access_request(bot: Bot, tg_user: dict, service: Service) -> int:
    """Отправляет админам запрос на доступ с кнопками выдачи. Возвращает, скольким дошло."""
    username = f"@{tg_user['username']}" if tg_user.get("username") else "без username"
    text = (
        "🔑 <b>Запрос доступа к услуге</b>\n\n"
        f"🧩 {html.escape(service.name)}\n"
        f"👤 {html.escape(tg_user.get('first_name') or '')} ({html.escape(username)}), "
        f"<a href=\"tg://user?id={tg_user['id']}\">написать</a>"
    )
    rows = [[InlineKeyboardButton(text=f"✅ Выдать на {label}",
                                  callback_data=f"svc:grant:{tg_user['id']}:{service.id}:{h}")]
            for h, label in GRANT_OPTIONS]
    rows.append([InlineKeyboardButton(text="❌ Отказать",
                                      callback_data=f"svc:deny:{tg_user['id']}:{service.id}")])
    markup = InlineKeyboardMarkup(inline_keyboard=rows)

    sent = 0
    for admin_id in await staff_ids("services"):
        try:
            await bot.send_message(admin_id, text, reply_markup=markup, parse_mode="HTML")
            sent += 1
        except Exception as e:
            logger.error(f"Не удалось отправить запрос доступа админу {admin_id}: {e}")
    return sent


def grant_keyboard(tg_user_id: int, service_id: int, with_deny: bool = False) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=f"🔓 Выдать ссылку на {label}",
                                  callback_data=f"svc:grant:{tg_user_id}:{service_id}:{h}")]
            for h, label in GRANT_OPTIONS]
    if with_deny:
        rows.append([InlineKeyboardButton(text="❌ Отказать", callback_data=f"svc:deny:{tg_user_id}:{service_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def notify_admins_buy_intent(bot: Bot, tg_user: dict, service: Service) -> None:
    """Сообщает админам в ЛС, что клиент нажал «Оплатить» (ещё до оплаты)."""
    username = f"@{tg_user['username']}" if tg_user.get("username") else "без username"
    text = (
        "👀 <b>Клиент хочет купить услугу</b>\n\n"
        f"🧩 {html.escape(service.name)} — {service.price:g} ₽\n"
        f"👤 {html.escape(tg_user.get('first_name') or '')} ({html.escape(username)}), "
        f"<a href=\"tg://user?id={tg_user['id']}\">написать</a>"
    )
    for admin_id in await staff_ids("services"):
        try:
            await bot.send_message(admin_id, text, parse_mode="HTML")
        except Exception as e:
            logger.error(f"Не удалось отправить уведомление админу {admin_id}: {e}")
