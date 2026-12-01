from src.utils.subscription_clock import subscription_now
"""Админ-панель: клиенты, истекающие подписки, промокоды, финансы, команда, журнал."""
import asyncio
import html
import logging
import random
import re
import string
from datetime import datetime

from aiogram import Router, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, BufferedInputFile,
)

from src.config import config
from src.db.DALS.admin_ext import AdminStatsDAL, fmt_msk, utc_now
from src.db.DALS.promo import PromoDAL, describe, normalize
from src.db.DALS.staff import StaffDAL, AuditDAL
from src.db.DALS.subscription import SubscriptionDAL
from src.db.DALS.tariff import TariffDAL
from src.filters.perm import PermFilter, AnyStaffFilter
from src.keyboards.inline import AdminKeyboard
from src.services import admin_ops
from src.services.admin_ops import OpError
from src.utils import audit, roles, repair_status
from src.utils.states import AdminStates

router = Router()
logger = logging.getLogger(__name__)

USERS, PROMO, FIN, TEAM, AUDIT = (PermFilter(p) for p in ("users", "promo", "finance", "team", "audit"))


def btn(t, d): return InlineKeyboardButton(text=t, callback_data=d)
def kb(rows): return InlineKeyboardMarkup(inline_keyboard=rows)
def esc(s) -> str: return html.escape(str(s or ""))
def rub(v: float) -> str: return f"{v:,.0f}".replace(",", " ") + " ₽"


def staff_menu(role: str) -> InlineKeyboardMarkup:
    rows = []
    if roles.can(role, "repairs"):
        rows.append([btn("🔧 Ремонты", "admin:repairs")])
    if roles.can(role, "users"):
        rows.append([btn("🔍 Клиенты", "usr:menu"), btn("⏳ Истекающие", "exp:menu")])
    if roles.can(role, "promo"):
        rows.append([btn("🎟 Промокоды", "promo:menu")])
    if roles.can(role, "services"):
        rows.append([btn("🧩 Услуги и доступы", "admin:services")])
    if roles.can(role, "broadcast"):
        rows.append([btn("📨 Рассылка", "admin:broadcast")])
    return kb(rows)


async def show_menu(target, role: str):
    title = f"{roles.ROLE_TITLES.get(role, role)} · панель"
    markup = AdminKeyboard.admin_menu() if role == "owner" else staff_menu(role)
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(title, reply_markup=markup)
        await target.answer()
    else:
        await target.answer(title, reply_markup=markup)


@router.message(Command("admin"), AnyStaffFilter())
async def cmd_admin_staff(message: Message, state: FSMContext):
    await state.clear()
    await show_menu(message, await roles.get_role(message.from_user.id))


@router.callback_query(F.data == "staff:menu", AnyStaffFilter())
async def cb_menu(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_menu(callback, await roles.get_role(callback.from_user.id))


def _actor(event):
    return audit.who(event.from_user)


# =====================================================================
#                              КЛИЕНТЫ
# =====================================================================
@router.callback_query(F.data == "usr:menu", USERS)
async def users_menu(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_for_user_query)
    await callback.message.answer("🔍 Введите @username, Telegram ID или часть имени клиента:",
                                  reply_markup=kb([[btn("◀️ В меню", "staff:menu")]]))
    await callback.answer()


@router.message(AdminStates.waiting_for_user_query, USERS)
async def users_search(message: Message, state: FSMContext):
    found = await AdminStatsDAL.search_users(message.text or "")
    if not found:
        await message.answer("Никого не нашёл. Попробуйте другое имя, @username или ID.")
        return
    await state.clear()
    if len(found) == 1:
        text, markup = await _user_card(found[0].user_id)
        await message.answer(text, parse_mode="HTML", reply_markup=markup)
        return
    rows = [[btn(f"{u.full_name or u.user_id}" + (f" (@{u.username})" if u.username else ""), f"usr:v:{u.user_id}")] for u in found]
    rows.append([btn("◀️ В меню", "staff:menu")])
    await message.answer("Найдено несколько, выберите:", reply_markup=kb(rows))


async def _user_card(tg_id: int):
    ov = await AdminStatsDAL.user_overview(tg_id)
    if not ov:
        return "Клиент не найден.", kb([[btn("◀️ В меню", "staff:menu")]])
    u, sub, plan = ov["user"], ov["sub"], ov["plan"]
    lines = [f"👤 <b>{esc(u.full_name)}</b>" + (f" (@{esc(u.username)})" if u.username else ""),
             f"🆔 <code>{u.user_id}</code> · <a href=\"tg://user?id={u.user_id}\">написать</a>",
             f"📅 В боте с {u.created_at.strftime('%d.%m.%Y') if u.created_at else '—'}"]
    if ov["sub_active"]:
        left = max((sub.end_date - subscription_now()).days, 0)
        lines.append(f"✅ Подписка: <b>{esc(plan.name)}</b> до {sub.end_date.strftime('%d.%m.%Y')} (ещё {left} дн.)")
    elif sub:
        lines.append(f"⌛ Подписка «{esc(plan.name)}» закончилась {sub.end_date.strftime('%d.%m.%Y')}")
    else:
        lines.append("➖ Подписки не было")
    lines.append(f"💰 Всего оплатил: <b>{rub(ov['total_rub'])}</b>")
    if ov["payments"]:
        lines.append("\n💳 <b>Последние оплаты</b>")
        lines += [f"• {fmt_msk(p.processed_at or p.created_at, '%d.%m.%y')} — {p.amount:g} {cur}" for p, cur in ov["payments"]]
    if ov["orders"]:
        lines.append("\n🧩 <b>Услуги</b>")
        lines += [f"• {fmt_msk(o.paid_at or o.created_at, '%d.%m.%y')} — {esc(name)}, {o.amount:g} ₽" for o, name in ov["orders"]]
    if ov["repairs"]:
        lines.append("\n🔧 <b>Ремонты</b>")
        lines += [f"• #{r.id} {esc(r.model)} — {repair_status.title(r.status)}" for r in ov["repairs"]]
    rows = []
    if ov["sub_active"]:
        rows.append([btn("➕7 дн.", f"usr:ext:{tg_id}:7"), btn("➕30 дн.", f"usr:ext:{tg_id}:30"), btn("➕90 дн.", f"usr:ext:{tg_id}:90")])
        rows.append([btn("✏️ Своё число дней", f"usr:extown:{tg_id}")])
    rows.append([btn("🎁 Выдать тариф", f"usr:plans:{tg_id}")])
    if ov["sub_active"]:
        rows.append([btn("⛔️ Отозвать подписку", f"usr:rev:{tg_id}")])
    for r in ov["repairs"][:3]:
        rows.append([btn(f"🔧 Открыть ремонт #{r.id}", f"rep:view:{r.id}")])
    rows.append([btn("🔍 Другой клиент", "usr:menu"), btn("◀️ В меню", "staff:menu")])
    return "\n".join(lines), kb(rows)


async def _refresh_card(callback: CallbackQuery, tg_id: int):
    text, markup = await _user_card(tg_id)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(F.data.startswith("usr:v:"), USERS)
async def user_view(callback: CallbackQuery):
    await _refresh_card(callback, int(callback.data.split(":")[2]))
    await callback.answer()


@router.callback_query(F.data.startswith("usr:ext:"), USERS)
async def user_extend(callback: CallbackQuery):
    _, _, tg, days = callback.data.split(":")
    aid, aname = _actor(callback)
    try:
        end = await admin_ops.extend_days(callback.bot, aid, int(tg), int(days), aname)
    except OpError as e:
        await callback.answer(str(e), show_alert=True)
        return
    await callback.answer(f"Продлено до {end.strftime('%d.%m.%Y')}")
    await _refresh_card(callback, int(tg))


@router.callback_query(F.data.startswith("usr:extown:"), USERS)
async def user_extend_ask(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_for_ext_days)
    await state.update_data(tg=int(callback.data.split(":")[2]))
    await callback.message.answer("На сколько дней продлить? Введите число:")
    await callback.answer()


@router.message(AdminStates.waiting_for_ext_days, USERS)
async def user_extend_own(message: Message, state: FSMContext):
    try:
        days = int((message.text or "").strip())
    except ValueError:
        await message.answer("Введите целое число дней, например 14")
        return
    tg = (await state.get_data())["tg"]
    await state.clear()
    aid, aname = _actor(message)
    try:
        await admin_ops.extend_days(message.bot, aid, tg, days, aname)
    except OpError as e:
        await message.answer(f"❌ {e}")
        return
    text, markup = await _user_card(tg)
    await message.answer("✅ Продлено.\n\n" + text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(F.data.startswith("usr:plans:"), USERS)
async def user_plans(callback: CallbackQuery):
    tg = callback.data.split(":")[2]
    plans = await TariffDAL.get_active_plans()
    rows = [[btn(f"{p.name} · {p.price:g} ₽ · {p.duration_days} дн.", f"usr:give:{tg}:{p.id}")] for p in plans]
    rows.append([btn("◀️ Назад", f"usr:v:{tg}")])
    await callback.message.edit_text("🎁 Какой тариф выдать бесплатно? Если подписка уже есть, срок добавится.",
                                     reply_markup=kb(rows))
    await callback.answer()


@router.callback_query(F.data.startswith("usr:give:"), USERS)
async def user_give_days(callback: CallbackQuery):
    """Шаг 2 выдачи подарка: выбор срока."""
    _, _, tg, plan_id = callback.data.split(":")
    plan = await TariffDAL.get_by_id(int(plan_id))
    if not plan:
        await callback.answer("Тариф не найден", show_alert=True)
        return
    rows = [[btn(f"По тарифу ({plan.duration_days} дн.)", f"usr:giveD:{tg}:{plan_id}:0")],
            [btn("7 дн.", f"usr:giveD:{tg}:{plan_id}:7"), btn("14 дн.", f"usr:giveD:{tg}:{plan_id}:14"),
             btn("30 дн.", f"usr:giveD:{tg}:{plan_id}:30")],
            [btn("✏️ Своё число дней", f"usr:giveown:{tg}:{plan_id}")],
            [btn("◀️ Назад", f"usr:plans:{tg}")]]
    await callback.message.edit_text(f"🎁 «{esc(plan.name)}» — на сколько дней выдать?", parse_mode="HTML",
                                     reply_markup=kb(rows))
    await callback.answer()


async def _do_give(bot, aid: int, aname: str, tg: int, plan_id: int, days):
    end, name = await admin_ops.grant_plan(bot, aid, tg, plan_id, aname, days or None)
    return end, name


@router.callback_query(F.data.startswith("usr:giveD:"), USERS)
async def user_give(callback: CallbackQuery):
    _, _, tg, plan_id, days = callback.data.split(":")
    aid, aname = _actor(callback)
    try:
        end, name = await _do_give(callback.bot, aid, aname, int(tg), int(plan_id), int(days))
    except OpError as e:
        await callback.answer(str(e), show_alert=True)
        return
    await callback.answer(f"Выдано «{name}» до {end.strftime('%d.%m.%Y')}", show_alert=True)
    await _refresh_card(callback, int(tg))


@router.callback_query(F.data.startswith("usr:giveown:"), USERS)
async def user_give_own_ask(callback: CallbackQuery, state: FSMContext):
    _, _, tg, plan_id = callback.data.split(":")
    await state.set_state(AdminStates.waiting_for_gift_days)
    await state.update_data(tg=int(tg), plan_id=int(plan_id))
    await callback.message.answer("На сколько дней выдать подарок? Введите число от 1 до 3650:")
    await callback.answer()


@router.message(AdminStates.waiting_for_gift_days, USERS)
async def user_give_own(message: Message, state: FSMContext):
    try:
        days = int((message.text or "").strip())
    except ValueError:
        await message.answer("Введите целое число дней, например 14")
        return
    if not 1 <= days <= 3650:
        await message.answer("Срок должен быть от 1 до 3650 дней. Введите число ещё раз:")
        return
    data = await state.get_data()
    await state.clear()
    aid, aname = _actor(message)
    try:
        await _do_give(message.bot, aid, aname, data["tg"], data["plan_id"], days)
    except OpError as e:
        await message.answer(f"❌ {e}")
        return
    text, markup = await _user_card(data["tg"])
    await message.answer(f"✅ Выдано на {days} дн.\n\n" + text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(F.data.startswith("usr:rev:"), USERS)
async def user_revoke_ask(callback: CallbackQuery):
    tg = callback.data.split(":")[2]
    await callback.message.edit_text("⛔️ Отозвать подписку? Клиент будет удалён из канала и не сможет вернуться по ссылке, пока ему не выдадут или не оплатят подписку заново.",
                                     reply_markup=kb([[btn("Да, отозвать", f"usr:revy:{tg}")], [btn("Отмена", f"usr:v:{tg}")]]))
    await callback.answer()


@router.callback_query(F.data.startswith("usr:revy:"), USERS)
async def user_revoke(callback: CallbackQuery):
    tg = int(callback.data.split(":")[2])
    aid, aname = _actor(callback)
    try:
        failed = await admin_ops.revoke(callback.bot, aid, tg, aname)
    except OpError as e:
        await callback.answer(str(e), show_alert=True)
        return
    if failed:
        await callback.answer("Подписка отозвана, но убрать клиента из канала не удалось: " + ", ".join(failed)
                              + ". Проверьте права бота и удалите вручную.", show_alert=True)
    else:
        await callback.answer("Подписка отозвана, клиент удалён из канала")
    await _refresh_card(callback, tg)


# =====================================================================
#                          ИСТЕКАЮЩИЕ ПОДПИСКИ
# =====================================================================
@router.callback_query(F.data == "exp:menu", USERS)
async def expiring_menu(callback: CallbackQuery):
    rows = [[btn("Ближайшие 1 день", "exp:l:1"), btn("3 дня", "exp:l:3"), btn("7 дней", "exp:l:7")],
            [btn("◀️ В меню", "staff:menu")]]
    await callback.message.edit_text("⏳ <b>Истекающие подписки</b>\nНа какой срок показать?", parse_mode="HTML", reply_markup=kb(rows))
    await callback.answer()


@router.callback_query(F.data.startswith("exp:l:"), USERS)
async def expiring_list(callback: CallbackQuery):
    days = int(callback.data.split(":")[2])
    items = await SubscriptionDAL.get_expiring_soon(days)
    items = sorted(items, key=lambda x: x[0].end_date)
    rows = [[btn(f"📩 {(u.full_name or u.user_id)} · {p.name} · до {s.end_date.strftime('%d.%m')}"[:60], f"exp:n:{u.user_id}")]
            for s, p, u in items[:25]]
    if items:
        rows.append([btn(f"📩 Напомнить всем ({min(len(items), 200)})", f"exp:all:{days}")])
    rows.append([btn("◀️ Назад", "exp:menu")])
    text = f"⏳ Заканчиваются в ближайшие {days} дн.: <b>{len(items)}</b>" + ("" if items else "\n\nНикого, всё спокойно 👍")
    if len(items) > 25:
        text += "\nПоказаны первые 25. Кнопка «Напомнить всем» отправит всем."
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb(rows))
    await callback.answer()


@router.callback_query(F.data.startswith("exp:n:"), USERS)
async def expiring_one(callback: CallbackQuery):
    tg = int(callback.data.split(":")[2])
    data = await SubscriptionDAL.get_by_telegram_id(tg)
    if not data:
        await callback.answer("Подписка уже неактивна", show_alert=True)
        return
    sub, plan, _ = data
    aid, aname = _actor(callback)
    ok = await admin_ops.remind_expiring(callback.bot, aid, tg, plan.name, sub.end_date, aname)
    await callback.answer("Напоминание отправлено" if ok else "Не удалось отправить (клиент заблокировал бота?)", show_alert=not ok)


@router.callback_query(F.data.startswith("exp:all:"), USERS)
async def expiring_all(callback: CallbackQuery):
    days = int(callback.data.split(":")[2])
    items = (await SubscriptionDAL.get_expiring_soon(days))[:200]
    await callback.answer("Отправляю…")
    aid, aname = _actor(callback)
    sent = 0
    for sub, plan, user in items:
        if await admin_ops.remind_expiring(callback.bot, aid, user.user_id, plan.name, sub.end_date, aname):
            sent += 1
        await asyncio.sleep(0.05)
    await callback.message.answer(f"✅ Напоминания отправлены: {sent} из {len(items)}.",
                                  reply_markup=kb([[btn("◀️ В меню", "staff:menu")]]))


# =====================================================================
#                              ПРОМОКОДЫ
# =====================================================================
async def _promo_line(p) -> str:
    used, reserved = await PromoDAL.usage(p.id)
    limit = f"/{p.max_uses}" if p.max_uses else ""
    state = "✅" if p.is_active and not (p.valid_until and p.valid_until < datetime.now()) else "⏸"
    return f"{state} {p.code} · {describe(p)} · исп. {used}{limit}"


@router.callback_query(F.data == "promo:menu", PROMO)
async def promo_menu(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    promos = await PromoDAL.list_all()
    rows = [[btn(await _promo_line(p), f"promo:v:{p.id}")] for p in promos]
    rows.append([btn("➕ Создать промокод", "promo:new")])
    rows.append([btn("◀️ В меню", "staff:menu")])
    await callback.message.edit_text(
        "🎟 <b>Промокоды</b>\nКлиент вводит код в боте командой /promo или кнопкой при оплате. "
        "Скидка действует на подписки, держится 24 часа и гасится после оплаты.",
        parse_mode="HTML", reply_markup=kb(rows))
    await callback.answer()


async def _promo_card(p):
    used, reserved = await PromoDAL.usage(p.id)
    text = (f"🎟 <b>{esc(p.code)}</b>\nСкидка: <b>{describe(p)}</b>\n"
            f"Использовано: {used}" + (f" из {p.max_uses}" if p.max_uses else " (без лимита)") +
            (f", сейчас в корзинах: {reserved}" if reserved else "") + "\n"
            f"Действует до: {p.valid_until.strftime('%d.%m.%Y') if p.valid_until else 'бессрочно'}\n"
            f"Статус: {'включён ✅' if p.is_active else 'выключен ⏸'}")
    markup = kb([[btn("⏸ Выключить" if p.is_active else "▶️ Включить", f"promo:t:{p.id}")],
                 [btn("🗑 Удалить", f"promo:del:{p.id}")], [btn("◀️ К списку", "promo:menu")]])
    return text, markup


@router.callback_query(F.data.startswith("promo:v:"), PROMO)
async def promo_view(callback: CallbackQuery):
    p = await PromoDAL.get_by_id(int(callback.data.split(":")[2]))
    if not p:
        await callback.answer("Не найден", show_alert=True)
        return
    text, markup = await _promo_card(p)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    await callback.answer()


@router.callback_query(F.data.startswith("promo:t:"), PROMO)
async def promo_toggle(callback: CallbackQuery):
    p = await PromoDAL.toggle(int(callback.data.split(":")[2]))
    if not p:
        await callback.answer("Не найден", show_alert=True)
        return
    aid, aname = _actor(callback)
    await audit.log(aid, "Промокод вкл/выкл", p.code, "включён" if p.is_active else "выключен", aname)
    text, markup = await _promo_card(p)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    await callback.answer()


@router.callback_query(F.data.startswith("promo:del:"), PROMO)
async def promo_delete_ask(callback: CallbackQuery):
    pid = callback.data.split(":")[2]
    await callback.message.edit_text("Удалить промокод? История его использований тоже удалится.",
                                     reply_markup=kb([[btn("Да, удалить", f"promo:delok:{pid}")], [btn("Отмена", f"promo:v:{pid}")]]))
    await callback.answer()


@router.callback_query(F.data.startswith("promo:delok:"), PROMO)
async def promo_delete(callback: CallbackQuery):
    pid = int(callback.data.split(":")[2])
    p = await PromoDAL.get_by_id(pid)
    if p:
        await PromoDAL.delete(pid)
        aid, aname = _actor(callback)
        await audit.log(aid, "Удалил промокод", p.code, "", aname)
    await callback.answer("Удалён")
    promos = await PromoDAL.list_all()
    rows = [[btn(await _promo_line(x), f"promo:v:{x.id}")] for x in promos]
    rows += [[btn("➕ Создать промокод", "promo:new")], [btn("◀️ В меню", "staff:menu")]]
    await callback.message.edit_text("🎟 <b>Промокоды</b>", parse_mode="HTML", reply_markup=kb(rows))


@router.callback_query(F.data == "promo:new", PROMO)
async def promo_new(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_for_promo_code)
    await callback.message.answer("Введите код (латиница и цифры, 3–20 символов), например SPRING20.\n"
                                  "Или напишите «авто», и я придумаю сам:")
    await callback.answer()


@router.message(AdminStates.waiting_for_promo_code, PROMO)
async def promo_code(message: Message, state: FSMContext):
    raw = (message.text or "").strip()
    code = "".join(random.choices(string.ascii_uppercase + string.digits, k=7)) if raw.lower() == "авто" else normalize(raw)
    if not re.fullmatch(r"[A-Z0-9_-]{3,20}", code):
        await message.answer("Код: 3–20 символов, латинские буквы, цифры, - или _.")
        return
    if await PromoDAL.get_by_code(code):
        await message.answer("Такой код уже есть, придумайте другой.")
        return
    await state.update_data(code=code)
    await state.set_state(AdminStates.waiting_for_promo_value)
    await message.answer(f"Код: <b>{code}</b>\nКакая скидка? Напишите <b>20%</b> (процент) или <b>500</b> (рублей):", parse_mode="HTML")


@router.message(AdminStates.waiting_for_promo_value, PROMO)
async def promo_value(message: Message, state: FSMContext):
    t = (message.text or "").strip().replace(",", ".").replace(" ", "")
    try:
        if t.endswith("%"):
            kind, value = "percent", float(t[:-1])
            if not 1 <= value <= 99:
                raise ValueError
        else:
            kind, value = "fixed", float(t.rstrip("₽рР"))
            if value <= 0:
                raise ValueError
    except ValueError:
        await message.answer("Не понял. Примеры: 20% или 500")
        return
    await state.update_data(kind=kind, value=value)
    await state.set_state(AdminStates.waiting_for_promo_limit)
    await message.answer("Сколько раз можно использовать в сумме? (0 = без ограничений)")


@router.message(AdminStates.waiting_for_promo_limit, PROMO)
async def promo_limit(message: Message, state: FSMContext):
    try:
        n = int((message.text or "").strip())
        if n < 0:
            raise ValueError
    except ValueError:
        await message.answer("Введите целое число, 0 — без лимита")
        return
    await state.update_data(max_uses=n)
    await state.set_state(AdminStates.waiting_for_promo_days)
    await message.answer("Сколько дней действует код? (0 = бессрочно)")


@router.message(AdminStates.waiting_for_promo_days, PROMO)
async def promo_days(message: Message, state: FSMContext):
    try:
        d = int((message.text or "").strip())
        if d < 0:
            raise ValueError
    except ValueError:
        await message.answer("Введите целое число дней, 0 — бессрочно")
        return
    data = await state.get_data()
    await state.clear()
    p = await PromoDAL.create(data["code"], data["kind"], data["value"], data.get("max_uses") or None, d or None)
    if not p:
        await message.answer("Не удалось создать: такой код уже существует.")
        return
    aid, aname = _actor(message)
    await audit.log(aid, "Создал промокод", p.code, describe(p), aname)
    text, markup = await _promo_card(p)
    await message.answer("✅ Создан.\n\n" + text, parse_mode="HTML", reply_markup=markup)


# =====================================================================
#                               ФИНАНСЫ
# =====================================================================
@router.callback_query(F.data == "fin:menu", FIN)
async def fin_menu(callback: CallbackQuery):
    s = await AdminStatsDAL.finance_summary()
    text = (f"💰 <b>Финансы</b> (время МСК)\n\n"
            f"Сегодня: <b>{rub(s['today'])}</b>\n7 дней: <b>{rub(s['week'])}</b>\n"
            f"30 дней: <b>{rub(s['month'])}</b> ({s['count_month']} платежей)\nВсего: <b>{rub(s['all'])}</b> ({s['count_all']})\n\n"
            f"За 30 дней: подписки {rub(s['subs_month'])}, услуги {rub(s['svc_month'])}")
    if s["by_method"]:
        text += "\n\n<b>По способам (30 дн.)</b>"
        for m, v in sorted(s["by_method"].items(), key=lambda x: -x[1]):
            text += f"\n• {esc(m)}: {rub(v)}"
    if s["other_cur"]:
        text += "\n\n<b>Другие валюты (всего)</b>" + "".join(f"\n• {c}: {v:g}" for c, v in s["other_cur"].items())
    rows = [[btn("🧾 Последние платежи", "fin:l:0")],
            [btn("📥 CSV за 30 дней", "fin:csv:30"), btn("📥 CSV за всё время", "fin:csv:0")],
            [btn("◀️ В меню", "staff:menu")]]
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb(rows))
    await callback.answer()


@router.callback_query(F.data.startswith("fin:l:"), FIN)
async def fin_list(callback: CallbackQuery):
    offset = int(callback.data.split(":")[2])
    rows_all = await AdminStatsDAL.income_rows()
    page = rows_all[offset:offset + 10]
    text = "🧾 <b>Последние платежи</b>\n" + ("\n".join(
        f"\n<i>{fmt_msk(r['when'], '%d.%m %H:%M')}</i> · {r['amount']:g} {r['cur']}\n{esc(r['kind'])}: {esc(r['title'])} — {esc(r['user'])}"
        for r in page) or "\nПусто.")
    nav = []
    if offset > 0:
        nav.append(btn("◀️", f"fin:l:{max(offset - 10, 0)}"))
    if offset + 10 < len(rows_all):
        nav.append(btn("▶️", f"fin:l:{offset + 10}"))
    markup = kb([nav, [btn("◀️ К финансам", "fin:menu")]] if nav else [[btn("◀️ К финансам", "fin:menu")]])
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    await callback.answer()


@router.callback_query(F.data.startswith("fin:csv:"), FIN)
async def fin_csv(callback: CallbackQuery):
    days = int(callback.data.split(":")[2]) or None
    data = await AdminStatsDAL.export_csv(days)
    name = f"payments_{(utc_now()).strftime('%Y%m%d')}_{days or 'all'}.csv"
    await callback.message.answer_document(BufferedInputFile(data.encode("utf-8"), filename=name),
                                           caption="📥 Платежи за подписки и услуги (откроется в Excel)")
    aid, aname = _actor(callback)
    await audit.log(aid, "Выгрузил CSV платежей", "", f"{days or 'всё время'}", aname)
    await callback.answer()


# =====================================================================
#                          КОМАНДА И РОЛИ
# =====================================================================
@router.callback_query(F.data == "team:menu", TEAM)
async def team_menu(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    staff = await StaffDAL.list_all()
    text = "👥 <b>Команда</b>\n\n👑 Владельцы (из .env): " + (", ".join(f"<code>{i}</code>" for i in config.telegram.admin_ids) or "—")
    text += "\n\n<b>Менеджер</b>: клиенты, подписки, промокоды, рассылка, ремонты, услуги.\n<b>Мастер</b>: только ремонты."
    rows = [[btn(f"{roles.ROLE_TITLES[m.role]} · {m.name or m.user_id}"[:60], f"team:v:{m.user_id}")] for m in staff]
    rows += [[btn("➕ Добавить сотрудника", "team:add")], [btn("◀️ В меню", "staff:menu")]]
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb(rows))
    await callback.answer()


@router.callback_query(F.data == "team:add", TEAM)
async def team_add(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_for_staff_id)
    await callback.message.answer("Перешлите сюда любое сообщение сотрудника или отправьте его Telegram ID.\n"
                                  "Он должен хотя бы раз написать боту.")
    await callback.answer()


@router.message(AdminStates.waiting_for_staff_id, TEAM)
async def team_got_id(message: Message, state: FSMContext):
    uid, name = None, None
    # aiogram 3: forward_origin (MessageOriginUser / MessageOriginHiddenUser / ...)
    origin = getattr(message, "forward_origin", None)
    if origin is not None:
        sender = getattr(origin, "sender_user", None)
        if sender is not None:
            uid, name = sender.id, sender.full_name
        else:
            # Закрытый профиль: Telegram не отдаёт id при пересылке
            await message.answer(
                "У этого пользователя закрытый профиль — из пересылки id не видно.\n"
                "Попросите его написать боту /start, затем отправьте его числовой Telegram ID "
                "(или @username, если он уже есть в базе)."
            )
            return
    # Старый формат (на всякий случай)
    if uid is None and getattr(message, "forward_from", None) is not None:
        uid, name = message.forward_from.id, message.forward_from.full_name
    if uid is None:
        t = (message.text or "").strip().lstrip("@")
        if t.isdigit():
            uid = int(t)
        elif t:
            found = await AdminStatsDAL.search_users(t, 1)
            if found:
                uid, name = found[0].user_id, found[0].full_name
    if not uid:
        await message.answer(
            "Не получилось определить пользователя.\n"
            "Перешлите сообщение от открытого профиля, либо отправьте числовой Telegram ID / @username."
        )
        return
    if uid in config.telegram.admin_ids:
        await message.answer("Этот человек уже владелец.")
        await state.clear()
        return
    await state.clear()
    await state.update_data(staff_name=name)
    rows = [[btn(roles.ROLE_TITLES[r], f"team:role:{uid}:{r}")] for r in roles.ASSIGNABLE_ROLES]
    rows.append([btn("Отмена", "team:menu")])
    await message.answer(f"Какая роль для <code>{uid}</code>{(' (' + esc(name) + ')') if name else ''}?", parse_mode="HTML", reply_markup=kb(rows))


@router.callback_query(F.data.startswith("team:role:"), TEAM)
async def team_set_role(callback: CallbackQuery, state: FSMContext):
    _, _, uid, role = callback.data.split(":")
    if role not in roles.ASSIGNABLE_ROLES:
        await callback.answer("Неизвестная роль", show_alert=True)
        return
    name = (await state.get_data()).get("staff_name")
    if not name:
        found = await AdminStatsDAL.search_users(uid, 1)
        name = found[0].full_name if found else None
    aid, aname = _actor(callback)
    await StaffDAL.add(int(uid), role, name, aid)
    roles.invalidate()
    await audit.log(aid, "Назначил роль", uid, roles.ROLE_TITLES[role], aname)
    try:
        await callback.bot.send_message(int(uid), f"Вам выдана роль: {roles.ROLE_TITLES[role]}.\nОткройте панель: /admin")
    except Exception:
        pass
    await state.clear()
    await team_menu(callback, state)


@router.callback_query(F.data.startswith("team:v:"), TEAM)
async def team_view(callback: CallbackQuery):
    uid = int(callback.data.split(":")[2])
    m = await StaffDAL.get(uid)
    if not m:
        await callback.answer("Не найден", show_alert=True)
        return
    other = [r for r in roles.ASSIGNABLE_ROLES if r != m.role][0]
    rows = [[btn(f"Сделать: {roles.ROLE_TITLES[other]}", f"team:role:{uid}:{other}")],
            [btn("🗑 Убрать из команды", f"team:rm:{uid}")], [btn("◀️ Назад", "team:menu")]]
    await callback.message.edit_text(f"{roles.ROLE_TITLES[m.role]}\n{esc(m.name or '')} <code>{uid}</code>\n"
                                     f"С {m.added_at.strftime('%d.%m.%Y')}", parse_mode="HTML", reply_markup=kb(rows))
    await callback.answer()


@router.callback_query(F.data.startswith("team:rm:"), TEAM)
async def team_remove(callback: CallbackQuery, state: FSMContext):
    uid = int(callback.data.split(":")[2])
    await StaffDAL.remove(uid)
    roles.invalidate()
    aid, aname = _actor(callback)
    await audit.log(aid, "Убрал из команды", str(uid), "", aname)
    await team_menu(callback, state)


# =====================================================================
#                                ЖУРНАЛ
# =====================================================================
@router.callback_query(F.data.startswith("audit:l:"), AUDIT)
async def audit_list(callback: CallbackQuery):
    page = int(callback.data.split(":")[2])
    per = 10
    items = await AuditDAL.list(per, page * per)
    total = await AuditDAL.count()
    text = f"📜 <b>Журнал действий</b> ({total})\n"
    for a in items:
        who_ = esc((a.admin_name or str(a.admin_id)).split(" (")[0])
        text += (f"\n<i>{fmt_msk(a.created_at, '%d.%m %H:%M')}</i> · <b>{who_}</b>\n{esc(a.action)}"
                 f"{(' · ' + esc(a.target)) if a.target else ''}{(' — ' + esc(a.details[:120])) if a.details else ''}\n")
    if not items:
        text += "\nПока пусто."
    nav = []
    if page > 0:
        nav.append(btn("◀️ Новее", f"audit:l:{page - 1}"))
    if (page + 1) * per < total:
        nav.append(btn("Старее ▶️", f"audit:l:{page + 1}"))
    rows = ([nav] if nav else []) + [[btn("◀️ В меню", "staff:menu")]]
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb(rows))
    await callback.answer()
