"""Рассылка с выбором аудитории (сегмента)."""
import asyncio
import logging

from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

from src.db.DALS.admin_ext import AdminStatsDAL
from src.db.DALS.user import UserDAL
from src.filters.perm import PermFilter
from src.utils import audit
from src.utils.states import AdminStates

router = Router()
logger = logging.getLogger(__name__)
PERM = PermFilter("broadcast")


def btn(t, d): return InlineKeyboardButton(text=t, callback_data=d)
def kb(rows): return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "admin:broadcast", PERM)
async def pick_segment(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    counts = await AdminStatsDAL.segment_counts()
    rows = [[btn(f"{title} · {counts[key]}", f"seg:{key}")] for key, title in AdminStatsDAL.SEGMENTS.items()]
    rows.append([btn("◀️ В меню", "staff:menu")])
    await callback.message.edit_text("📨 <b>Рассылка</b>\nКому отправить? (в скобках число получателей)",
                                     parse_mode="HTML", reply_markup=kb(rows))
    await callback.answer()


@router.callback_query(F.data.startswith("seg:"), PERM)
async def segment_chosen(callback: CallbackQuery, state: FSMContext):
    key = callback.data.split(":")[1]
    if key not in AdminStatsDAL.SEGMENTS:
        await callback.answer("Неизвестная аудитория", show_alert=True)
        return
    await state.set_state(AdminStates.waiting_for_broadcast_message)
    await state.update_data(segment=key)
    await callback.message.answer(f"Аудитория: {AdminStatsDAL.SEGMENTS[key]}\n\n"
                                  "📨 Отправьте сообщение для рассылки (можно с форматированием: жирный, курсив, ссылки).")
    await callback.answer()


@router.message(AdminStates.waiting_for_broadcast_message, PERM)
async def got_message(message: Message, state: FSMContext):
    text = message.html_text
    if not message.text:
        await message.answer("Пока поддерживается только текст. Отправьте текстовое сообщение.")
        return
    data = await state.get_data()
    key = data.get("segment", "all")
    ids = await AdminStatsDAL.segment_ids(key)
    await state.update_data(broadcast_text=text)
    await message.answer("📋 Предпросмотр:")
    await message.answer(text, parse_mode="HTML")
    await message.answer(f"Получателей: <b>{len(ids)}</b> ({AdminStatsDAL.SEGMENTS[key]})", parse_mode="HTML",
                         reply_markup=kb([[btn(f"✅ Отправить ({len(ids)})", "broadcast:confirm")],
                                          [btn("❌ Отменить", "broadcast:cancel")]]))


@router.callback_query(F.data == "broadcast:confirm", PERM)
async def confirm(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    text, key = data.get("broadcast_text"), data.get("segment", "all")
    if not text:
        await callback.answer("Ошибка: текст рассылки не найден", show_alert=True)
        await state.clear()
        return
    await state.clear()
    await callback.answer("Начинаем рассылку…")
    ids = await AdminStatsDAL.segment_ids(key)
    total = len(ids)
    progress = await callback.message.answer("📨 Отправка…")
    ok = 0
    for i, uid in enumerate(ids, 1):
        try:
            if i % 20 == 0 or i == total:
                await progress.edit_text(f"📨 Отправка… {i}/{total} ({i / total * 100:.0f}%)")
            await callback.bot.send_message(uid, text, parse_mode="HTML")
            ok += 1
        except Exception as e:
            err = str(e)
            if "Forbidden" in err:
                await UserDAL.mark_inactive(uid)
            elif "retry after" in err.lower():
                digits = "".join(c for c in err.split("retry after")[-1] if c.isdigit())
                await asyncio.sleep(int(digits or 5))
                try:
                    await callback.bot.send_message(uid, text, parse_mode="HTML")
                    ok += 1
                except Exception as inner:
                    logger.error(f"Рассылка: повтор для {uid} не удался: {inner}")
            else:
                logger.error(f"Рассылка: не удалось отправить {uid}: {e}")
        await asyncio.sleep(0.05)
    await progress.edit_text(f"✅ Рассылка завершена. Доставлено {ok} из {total}.")
    aid, aname = audit.who(callback.from_user)
    await audit.log(aid, "Рассылка", AdminStatsDAL.SEGMENTS[key], f"доставлено {ok}/{total}: {text[:120]}", aname)
    await callback.message.answer("Готово.", reply_markup=kb([[btn("◀️ В меню", "staff:menu")]]))


@router.callback_query(F.data == "broadcast:cancel", PERM)
async def cancel(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.answer("Рассылка отменена")
    await callback.message.edit_text("Рассылка отменена.", reply_markup=kb([[btn("◀️ В меню", "staff:menu")]]))
