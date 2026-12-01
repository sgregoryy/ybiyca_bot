import html
import logging

from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

from src.db.DALS.admin_ext import AdminStatsDAL, REPAIR_FILTERS, fmt_msk, to_msk
from src.db.DALS.repair import RepairDAL
from src.filters.perm import PermFilter
from src.services import admin_ops
from src.services.admin_ops import OpError
from src.utils import audit, repair_status
from src.utils.repair_notify import notify_customer  # noqa: F401  (используется и другими модулями)
from src.utils.states import AdminStates

router = Router()
logger = logging.getLogger(__name__)
router.message.filter(PermFilter("repairs"))
router.callback_query.filter(PermFilter("repairs"))


def btn(t, d): return InlineKeyboardButton(text=t, callback_data=d)
def kb(rows): return InlineKeyboardMarkup(inline_keyboard=rows)


def _payment_label(r) -> str:
    method = getattr(r, "payment_method", None)
    status = getattr(r, "payment_status", None)
    if status == "paid":
        return f"✅ оплачено ({method or '—'})"
    if method == "youkassa" and status == "pending":
        return "⏳ ссылка ЮKassa отправлена"
    if method == "manual" and status == "pending":
        return "⏳ реквизиты отправлены"
    if r.price:
        return "не выставлена"
    return "—"


def _actor(event):
    return audit.who(event.from_user)


async def card(r) -> str:
    warranty = (await AdminStatsDAL.warranties_for([r.id])).get(r.id)
    text = (f"🔧 <b>Ремонт #{r.id}</b> — {repair_status.title(r.status)}\n\n"
            f"👤 {html.escape(r.full_name or '')} (@{html.escape(r.username or '—')}), "
            f"<a href=\"tg://user?id={r.tg_user_id}\">написать</a>\n🏙 {html.escape(r.city)}\n"
            f"📱 {html.escape(r.model)}\n🛠 {html.escape(r.problem)}\n"
            f"💰 Стоимость: {f'{r.price:g} ₽' if r.price else '—'}\n📮 Трек обратно: {html.escape(r.track_out or '—')}\n"
            f"🛡 Гарантия: {('до ' + fmt_msk(warranty, '%d.%m.%Y')) if warranty else '—'}")
    notes = await AdminStatsDAL.get_notes(r.id, 5)
    if notes:
        text += "\n\n📝 <b>Заметки</b> (клиент не видит):"
        for n in reversed(notes):
            text += f"\n• <i>{fmt_msk(n.created_at, '%d.%m %H:%M')}</i> {html.escape(n.text)}"
    return text


async def show(callback: CallbackQuery, repair_id: int):
    r = await RepairDAL.get(repair_id)
    if not r:
        await callback.answer("Не найдено", show_alert=True)
        return
    rows = [
        [btn("🔄 Сменить статус", f"rep:sts:{r.id}")],
        [btn("💰 Стоимость", f"rep:price:{r.id}"), btn("📮 Трек обратно", f"rep:track:{r.id}")],
    ]
    if r.price and getattr(r, "payment_status", None) != "paid":
        rows.append([btn("💳 Выставить оплату", f"rep:pay:{r.id}")])
    if getattr(r, "payment_status", None) == "pending" and getattr(r, "payment_method", None) == "manual":
        rows.append([btn("✅ Отметить оплаченным", f"rep:paid:{r.id}")])
    rows += [
        [btn("📝 Заметка", f"rep:note:{r.id}"), btn("🛡 Гарантия", f"rep:war:{r.id}")],
        [btn("◀️ К списку", "admin:repairs")],
    ]
    await callback.message.edit_text(await card(r), parse_mode="HTML", reply_markup=kb(rows))
    await callback.answer()


# ---------------- список с фильтрами и поиском ----------------
@router.callback_query(F.data == "admin:repairs")
async def repairs_menu(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    counts = await AdminStatsDAL.repairs_counts()
    rows = [[btn(f"{title} · {counts.get(key, 0)}", f"rep:f:{key}")] for key, (_, title) in REPAIR_FILTERS.items() if key != "closed"]
    rows.insert(0, [btn(f"📋 Все открытые · {counts.get('open', 0)}", "rep:f:open")])
    rows.append([btn(f"{REPAIR_FILTERS['closed'][1]} · {counts.get('closed', 0)}", "rep:f:closed")])
    rows.append([btn("🔍 Поиск (номер, модель, имя, город)", "rep:search")])
    rows.append([btn("◀️ Назад", "staff:menu")])
    await callback.message.edit_text("🔧 <b>Ремонты</b>\nВыберите раздел:", parse_mode="HTML", reply_markup=kb(rows))
    await callback.answer()


async def _show_list(target, title: str, items, empty: str = "Пока пусто."):
    warranties = await AdminStatsDAL.warranties_for([r.id for r in items])
    rows = [[btn(f"#{r.id} {r.model} · {repair_status.title(r.status)}" + (" 🛡" if r.id in warranties else ""),
                 f"rep:view:{r.id}")] for r in items]
    rows.append([btn("◀️ К разделам", "admin:repairs")])
    text = f"{title}" + ("" if items else f"\n\n{empty}")
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(text, parse_mode="HTML", reply_markup=kb(rows))
        await target.answer()
    else:
        await target.answer(text, parse_mode="HTML", reply_markup=kb(rows))


@router.callback_query(F.data.startswith("rep:f:"))
async def repairs_filtered(callback: CallbackQuery):
    key = callback.data.split(":")[2]
    title = REPAIR_FILTERS[key][1] if key in REPAIR_FILTERS else "📋 Все открытые"
    items = await AdminStatsDAL.repairs_by_filter(key)
    await _show_list(callback, f"<b>{title}</b>", items)


@router.callback_query(F.data == "rep:search")
async def repairs_search_ask(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_for_repair_search)
    await callback.message.answer("🔍 Введите номер заявки, модель, имя, @username или город:")
    await callback.answer()


@router.message(AdminStates.waiting_for_repair_search)
async def repairs_search_do(message: Message, state: FSMContext):
    await state.clear()
    items = await AdminStatsDAL.repairs_search(message.text or "")
    await _show_list(message, f"🔍 <b>Поиск:</b> {html.escape((message.text or '')[:40])}", items, "Ничего не найдено.")


@router.callback_query(F.data.startswith("rep:view:"))
async def view(callback: CallbackQuery):
    await show(callback, int(callback.data.split(":")[2]))


# ---------------- статус / цена / трек ----------------
@router.callback_query(F.data.startswith("rep:sts:"))
async def pick_status(callback: CallbackQuery):
    rid = callback.data.split(":")[2]
    rows = [[btn(f"{e} {t}", f"rep:set:{rid}:{c}")] for c, e, t in repair_status.FLOW + repair_status.EXTRA]
    rows.append([btn("◀️ Назад", f"rep:view:{rid}")])
    await callback.message.edit_text("Выберите новый статус (клиент получит уведомление):", reply_markup=kb(rows))
    await callback.answer()


@router.callback_query(F.data.startswith("rep:set:"))
async def set_status(callback: CallbackQuery):
    _, _, rid, code = callback.data.split(":")
    aid, aname = _actor(callback)
    try:
        r = await admin_ops.repair_set_status(callback.bot, aid, int(rid), code, aname)
    except OpError as e:
        await callback.answer(str(e), show_alert=True)
        return
    await show(callback, r.id)


@router.callback_query(F.data.startswith("rep:price:"))
async def ask_price(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_for_repair_price)
    await state.update_data(repair_id=int(callback.data.split(":")[2]))
    await callback.message.answer("Стоимость ремонта в рублях (число). Клиент получит уведомление:")
    await callback.answer()


@router.message(AdminStates.waiting_for_repair_price)
async def got_price(message: Message, state: FSMContext):
    try:
        price = float((message.text or "").replace(",", ".").strip())
        if price < 0:
            raise ValueError
    except ValueError:
        await message.answer("Введите число, например 3500")
        return
    rid = (await state.get_data())["repair_id"]
    await state.clear()
    aid, aname = _actor(message)
    try:
        r = await admin_ops.repair_set_price(message.bot, aid, rid, price, aname)
    except OpError as e:
        await message.answer(f"❌ {e}")
        return
    await message.answer("✅ Стоимость сохранена, статус «Согласование», клиент уведомлён.\n\n" + await card(r),
                         parse_mode="HTML", reply_markup=kb([[btn("◀️ К заявке", f"rep:view:{rid}")]]))


@router.callback_query(F.data.startswith("rep:track:"))
async def ask_track(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_for_repair_track)
    await state.update_data(repair_id=int(callback.data.split(":")[2]))
    await callback.message.answer("Трек-номер СДЭК для отправки клиенту. Статус станет «Отправлен вам»:")
    await callback.answer()


@router.message(AdminStates.waiting_for_repair_track)
async def got_track(message: Message, state: FSMContext):
    rid = (await state.get_data())["repair_id"]
    await state.clear()
    aid, aname = _actor(message)
    try:
        r = await admin_ops.repair_set_track(message.bot, aid, rid, message.text or "", aname)
    except OpError as e:
        await message.answer(f"❌ {e}")
        return
    await message.answer("✅ Трек сохранён, клиент уведомлён.\n\n" + await card(r), parse_mode="HTML",
                         reply_markup=kb([[btn("◀️ К заявке", f"rep:view:{rid}")]]))


# ---------------- заметки и гарантия ----------------
@router.callback_query(F.data.startswith("rep:note:"))
async def ask_note(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_for_repair_note)
    await state.update_data(repair_id=int(callback.data.split(":")[2]))
    await callback.message.answer("📝 Напишите заметку (что меняли, какая деталь и т.п.). Клиент её не увидит:")
    await callback.answer()


@router.message(AdminStates.waiting_for_repair_note)
async def got_note(message: Message, state: FSMContext):
    rid = (await state.get_data())["repair_id"]
    await state.clear()
    aid, aname = _actor(message)
    try:
        await admin_ops.repair_add_note(aid, rid, message.text or "", aname)
    except OpError as e:
        await message.answer(f"❌ {e}")
        return
    r = await RepairDAL.get(rid)
    await message.answer("✅ Заметка сохранена.\n\n" + await card(r), parse_mode="HTML",
                         reply_markup=kb([[btn("◀️ К заявке", f"rep:view:{rid}")]]))


@router.callback_query(F.data.startswith("rep:war:"))
async def pick_warranty(callback: CallbackQuery):
    rid = callback.data.split(":")[2]
    rows = [[btn("14 дней", f"rep:wset:{rid}:14"), btn("30 дней", f"rep:wset:{rid}:30")],
            [btn("90 дней", f"rep:wset:{rid}:90"), btn("180 дней", f"rep:wset:{rid}:180")],
            [btn("✏️ Своё число дней", f"rep:wown:{rid}"), btn("🚫 Убрать", f"rep:wset:{rid}:0")],
            [btn("◀️ Назад", f"rep:view:{rid}")]]
    await callback.message.edit_text("🛡 На сколько дней гарантия? Отсчёт идёт с сегодняшнего дня. "
                                     "За 3 дня до конца клиент получит напоминание.", reply_markup=kb(rows))
    await callback.answer()


@router.callback_query(F.data.startswith("rep:wset:"))
async def set_warranty(callback: CallbackQuery):
    _, _, rid, days = callback.data.split(":")
    aid, aname = _actor(callback)
    try:
        await admin_ops.repair_set_warranty(aid, int(rid), int(days) or None, aname)
    except OpError as e:
        await callback.answer(str(e), show_alert=True)
        return
    await show(callback, int(rid))


@router.callback_query(F.data.startswith("rep:wown:"))
async def ask_warranty_days(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_for_repair_warranty)
    await state.update_data(repair_id=int(callback.data.split(":")[2]))
    await callback.message.answer("Сколько дней гарантии? Введите число:")
    await callback.answer()


@router.message(AdminStates.waiting_for_repair_warranty)
async def got_warranty_days(message: Message, state: FSMContext):
    try:
        days = int((message.text or "").strip())
    except ValueError:
        await message.answer("Введите целое число дней, например 45")
        return
    rid = (await state.get_data())["repair_id"]
    await state.clear()
    aid, aname = _actor(message)
    try:
        await admin_ops.repair_set_warranty(aid, rid, days or None, aname)
    except OpError as e:
        await message.answer(f"❌ {e}")
        return
    r = await RepairDAL.get(rid)
    await message.answer("✅ Гарантия сохранена.\n\n" + await card(r), parse_mode="HTML",
                         reply_markup=kb([[btn("◀️ К заявке", f"rep:view:{rid}")]]))


# ---------------- выставление оплаты клиенту ----------------
@router.callback_query(F.data.startswith("rep:pay:"))
async def ask_pay_method(callback: CallbackQuery):
    """Админ выбирает, как клиент должен оплатить ремонт."""
    rid = int(callback.data.split(":")[2])
    r = await RepairDAL.get(rid)
    if not r or not r.price:
        await callback.answer("Сначала укажите стоимость", show_alert=True)
        return
    if getattr(r, "payment_status", None) == "paid":
        await callback.answer("Уже оплачено", show_alert=True)
        return

    from src.config import config
    rows = []
    if config.payment.youkassa_enabled:
        rows.append([btn("💰 ЮKassa (ссылка клиенту)", f"rep:paym:{rid}:youkassa")])
    if config.payment.manual_payment_enabled and config.payment.manual_card_number:
        rows.append([btn("💳 Перевод на карту", f"rep:paym:{rid}:manual")])
    if not rows:
        await callback.answer("Нет доступных способов оплаты (проверьте .env)", show_alert=True)
        return
    rows.append([btn("◀️ Назад", f"rep:view:{rid}")])
    await callback.message.edit_text(
        f"💳 <b>Как клиент оплатит ремонт #{rid}?</b>\n\n"
        f"Сумма: <b>{r.price:g} ₽</b>\n"
        f"Клиент: {html.escape(r.full_name or '')}\n\n"
        f"Выберите способ — клиенту уйдёт сообщение с ссылкой или реквизитами.",
        parse_mode="HTML",
        reply_markup=kb(rows),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("rep:paym:"))
async def send_pay_request(callback: CallbackQuery):
    """Отправляет клиенту ссылку ЮKassa или реквизиты перевода."""
    parts = callback.data.split(":")
    rid = int(parts[2])
    method = parts[3]
    r = await RepairDAL.get(rid)
    if not r or not r.price:
        await callback.answer("Заявка не найдена или нет цены", show_alert=True)
        return

    from src.config import config
    aid, aname = _actor(callback)

    if method == "youkassa":
        if not config.payment.youkassa_enabled:
            await callback.answer("ЮKassa выключена", show_alert=True)
            return
        from src.payments.service_orders import create_repair_yookassa_payment
        url = await create_repair_yookassa_payment(r)
        if not url:
            await callback.answer("Не удалось создать ссылку ЮKassa", show_alert=True)
            return
        try:
            await callback.bot.send_message(
                r.tg_user_id,
                f"💳 <b>Оплата ремонта #{r.id}</b>\n\n"
                f"📱 {html.escape(r.model)}\n"
                f"Сумма: <b>{r.price:g} ₽</b>\n\n"
                f"Нажмите кнопку ниже, чтобы оплатить онлайн:",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text=f"💰 Оплатить {r.price:g} ₽", url=url)]
                ]),
            )
        except Exception as e:
            logger.error(f"Не удалось отправить ссылку оплаты клиенту {r.tg_user_id}: {e}")
            await callback.answer("Клиенту не удалось отправить сообщение", show_alert=True)
            return
        await audit.log(aid, "Оплата ремонта", f"#{rid}", "выставлена ЮKassa", aname)
        await callback.answer("Ссылка ЮKassa отправлена клиенту")
        await show(callback, rid)
        return

    if method == "manual":
        bank = config.payment.manual_bank_name
        bank_line = f"🏦 <b>Банк:</b> {html.escape(bank)}\n" if bank else ""
        req = config.payment.manual_card_number or ""
        req_label = "📱 <b>Телефон:</b>" if req.startswith("+") or (req.isdigit() and len(req) >= 10) else "💳 <b>Номер карты:</b>"
        text = (
            f"💳 <b>Оплата ремонта #{r.id}</b>\n\n"
            f"📱 {html.escape(r.model)}\n"
            f"Сумма: <b>{r.price:g} ₽</b>\n\n"
            f"{bank_line}"
            f"{req_label} <code>{html.escape(req)}</code>\n"
            f"👤 <b>Получатель:</b> {html.escape(config.payment.manual_recipient_name)}\n\n"
            f"Переведите указанную сумму и напишите мастеру — он подтвердит оплату."
        )
        try:
            await callback.bot.send_message(r.tg_user_id, text, parse_mode="HTML")
        except Exception as e:
            logger.error(f"Не удалось отправить реквизиты клиенту {r.tg_user_id}: {e}")
            await callback.answer("Клиенту не удалось отправить сообщение", show_alert=True)
            return
        await RepairDAL.update(rid, payment_method="manual", payment_status="pending")
        await audit.log(aid, "Оплата ремонта", f"#{rid}", "выставлен перевод на карту", aname)
        await callback.answer("Реквизиты отправлены клиенту")
        await show(callback, rid)
        return

    await callback.answer("Неизвестный способ", show_alert=True)


@router.callback_query(F.data.startswith("rep:paid:"))
async def mark_repair_paid(callback: CallbackQuery):
    """Админ вручную подтверждает перевод по карте."""
    rid = int(callback.data.split(":")[2])
    r = await RepairDAL.get(rid)
    if not r:
        await callback.answer("Не найдено", show_alert=True)
        return
    if getattr(r, "payment_status", None) == "paid":
        await callback.answer("Уже оплачено")
        await show(callback, rid)
        return
    from src.payments.service_orders import finalize_repair_payment
    aid, aname = _actor(callback)
    await finalize_repair_payment(rid)
    await audit.log(aid, "Оплата ремонта", f"#{rid}", "отмечена вручную", aname)
    await callback.answer("Отмечено оплаченным")
    await show(callback, rid)
