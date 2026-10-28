import html
import logging

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from src.config import config
from src.utils import repair_status

logger = logging.getLogger(__name__)


def open_app_markup(tab: str = "sub"):
    """Кнопка «Открыть в приложении» (мини-апп работает только по HTTPS)."""
    base = config.webapp.webhook_base_url.rstrip("/")
    if not base.startswith("https://"):
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="📱 Открыть статус", web_app=WebAppInfo(url=f"{base}/app?tab={tab}"))
    ]])


async def notify_customer(bot, r, extra: str = ""):
    text = f"{repair_status.title(r.status)}\nРемонт #{r.id}, {html.escape(r.model)}"
    if r.status in ("approval", "repair", "ready", "shipped") and r.price:
        text += f"\nСтоимость: <b>{r.price:g} ₽</b>"
    if r.status == "shipped" and r.track_out:
        text += f"\nТрек СДЭК: <code>{html.escape(r.track_out)}</code>"
    try:
        await bot.send_message(r.tg_user_id, text + extra, parse_mode="HTML", reply_markup=open_app_markup())
    except Exception as e:
        logger.error(f"Не удалось уведомить клиента {r.tg_user_id}: {e}")
