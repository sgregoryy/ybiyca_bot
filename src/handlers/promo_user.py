"""Ввод промокода клиентом: /promo КОД или кнопка «У меня есть промокод» на экране оплаты."""
import html
import logging

from aiogram import Router, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from src.config import config
from src.db.DALS.promo import PromoDAL, describe, blocked, register_fail
from src.utils.states import PromoStates

router = Router()
logger = logging.getLogger(__name__)


def _after_markup(plan_id):
    rows = []
    if plan_id:
        rows.append([InlineKeyboardButton(text="💳 Перейти к оплате", callback_data=f"plan:{plan_id}")])
    else:
        base = config.webapp.webhook_base_url.rstrip("/")
        if base.startswith("https://"):
            from aiogram.types import WebAppInfo
            rows.append([InlineKeyboardButton(text="💼 Выбрать тариф", web_app=WebAppInfo(url=f"{base}/app?tab=tariffs"))])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def _apply(message: Message, state: FSMContext, code: str, plan_id):
    uid = message.from_user.id
    if blocked(uid):
        await state.clear()
        await message.answer("Слишком много неверных попыток. Попробуйте через час.")
        return
    ok, reason, promo = await PromoDAL.activate(uid, code)
    if not ok:
        register_fail(uid)
        await message.answer(f"❌ {reason}\nПроверьте код и отправьте ещё раз или нажмите /start, чтобы выйти.")
        return
    await state.clear()
    await message.answer(f"🎟 Промокод <b>{html.escape(promo.code)}</b> применён: <b>{describe(promo)}</b>.\n"
                         f"Скидка действует 24 часа и учтётся при оплате подписки.",
                         parse_mode="HTML", reply_markup=_after_markup(plan_id))


@router.message(Command("promo"))
async def cmd_promo(message: Message, state: FSMContext):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) > 1:
        await _apply(message, state, parts[1], None)
        return
    await state.set_state(PromoStates.waiting_code)
    await state.update_data(plan_id=None)
    await message.answer("🎟 Введите промокод:")


@router.callback_query(F.data.startswith("promo:ask:"))
async def ask_code(callback: CallbackQuery, state: FSMContext):
    await state.set_state(PromoStates.waiting_code)
    await state.update_data(plan_id=int(callback.data.split(":")[2]))
    await callback.message.answer("🎟 Введите промокод:")
    await callback.answer()


@router.message(PromoStates.waiting_code, F.text, ~F.text.startswith("/"))
async def got_code(message: Message, state: FSMContext):
    plan_id = (await state.get_data()).get("plan_id")
    await _apply(message, state, message.text, plan_id)
