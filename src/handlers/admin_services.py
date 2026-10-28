import html
import logging

from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

from src.db.DALS.service import ServiceDAL, AccessLinkDAL, ServiceOrderDAL, utcnow
from src.payments.service_orders import finalize_service_order
from src.filters.perm import PermFilter
from src.utils import audit
from src.utils.access_links import access_url, webapp_enabled, hours_text
from src.utils.crypto import encrypt
from src.utils.states import AdminStates

router = Router()
logger = logging.getLogger(__name__)

router.message.filter(PermFilter("services"))
router.callback_query.filter(PermFilter("services"))

ISSUE_HOURS = [1, 6, 24, 72, 168]
FIELDS = {
    "name": "Название",
    "description": "Описание",
    "price": "Цена",
    "access_url": "Ссылка на сервис",
    "login": "Логин",
    "password": "Пароль",
}
SECRET_FIELDS = {"login", "password"}


def btn(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def services_menu() -> tuple[str, InlineKeyboardMarkup]:
    services = await ServiceDAL.get_all()
    rows = [[btn(f"{'✅' if s.is_active else '⛔'} {s.name}", f"svc:view:{s.id}")] for s in services]
    rows.append([btn("➕ Добавить услугу", "svc:add")])
    rows.append([btn("💰 Оплаченные заказы", "svc:orders")])
    rows.append([btn("🔗 Активные ссылки", "svc:links")])
    rows.append([btn("◀️ Назад", "staff:menu")])
    text = "🧩 <b>Услуги и доступы</b>" + ("" if services else "\n\nУслуг пока нет — добавьте первую.")
    return text, kb(rows)


def service_card(s) -> str:
    return (
        f"🧩 <b>{html.escape(s.name)}</b> {'✅' if s.is_active else '⛔ скрыта'}\n\n"
        f"📝 {html.escape(s.description or '—')}\n"
        f"💰 {f'{s.price:g} ₽' if s.price else 'цена по запросу'}\n"
        f"🌐 {html.escape(s.access_url or '—')}\n"
        f"👤 Логин: {'задан' if s.login_enc else '—'}\n"
        f"🔑 Пароль: {'задан' if s.password_enc else '—'}"
    )


@router.callback_query(F.data == "admin:services")
async def open_services(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    text, markup = await services_menu()
    await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    await callback.answer()


async def render_service(callback: CallbackQuery, service_id: int):
    s = await ServiceDAL.get_by_id(service_id)
    if not s:
        await callback.answer("Не найдено", show_alert=True)
        return
    markup = kb([
        [btn("🔗 Выдать ссылку", f"svc:issue:{s.id}")],
        [btn("✏️ Изменить", f"svc:edit:{s.id}"), btn("👁 Вкл/выкл", f"svc:toggle:{s.id}")],
        [btn("🗑 Удалить", f"svc:delask:{s.id}")],
        [btn("◀️ К списку", "admin:services")],
    ])
    await callback.message.edit_text(service_card(s), reply_markup=markup, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("svc:view:"))
async def view_service(callback: CallbackQuery):
    await render_service(callback, int(callback.data.split(":")[2]))


@router.callback_query(F.data.startswith("svc:toggle:"))
async def toggle_service(callback: CallbackQuery):
    s = await ServiceDAL.toggle_active(int(callback.data.split(":")[2]))
    if not s:
        await callback.answer("Не найдено", show_alert=True)
        return
    aid, aname = audit.who(callback.from_user)
    await audit.log(aid, "Услуга вкл/выкл", s.name, "включена" if s.is_active else "выключена", aname)
    await render_service(callback, s.id)


@router.callback_query(F.data.startswith("svc:delask:"))
async def delete_ask(callback: CallbackQuery):
    sid = callback.data.split(":")[2]
    await callback.message.edit_text(
        "Удалить услугу и все её ссылки? Это нельзя отменить.",
        reply_markup=kb([[btn("🗑 Да, удалить", f"svc:del:{sid}"), btn("Отмена", f"svc:view:{sid}")]]),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("svc:del:"))
async def delete_service(callback: CallbackQuery):
    sid_ = int(callback.data.split(":")[2])
    svc_ = await ServiceDAL.get_by_id(sid_)
    await ServiceDAL.delete(sid_)
    aid, aname = audit.who(callback.from_user)
    await audit.log(aid, "Удалил услугу", svc_.name if svc_ else str(sid_), "", aname)
    await callback.answer("Удалено")
    text, markup = await services_menu()
    await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")


# ---------- добавление услуги ----------
@router.callback_query(F.data == "svc:add")
async def add_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_for_svc_name)
    await callback.message.answer("Название услуги:")
    await callback.answer()


@router.message(AdminStates.waiting_for_svc_name)
async def add_name(message: Message, state: FSMContext):
    await state.update_data(name=message.text.strip()[:100])
    await state.set_state(AdminStates.waiting_for_svc_description)
    await message.answer("Описание для клиентов:")


@router.message(AdminStates.waiting_for_svc_description)
async def add_description(message: Message, state: FSMContext):
    await state.update_data(description=message.text.strip()[:1000])
    await state.set_state(AdminStates.waiting_for_svc_price)
    await message.answer("Цена в рублях (число). 0 — «цена по запросу»:")


@router.message(AdminStates.waiting_for_svc_price)
async def add_price(message: Message, state: FSMContext):
    try:
        price = float(message.text.replace(",", ".").strip())
        if price < 0:
            raise ValueError
    except ValueError:
        await message.answer("Введите число, например 500 или 0:")
        return
    await state.update_data(price=price)
    await state.set_state(AdminStates.waiting_for_svc_url)
    await message.answer("Ссылка на сервис, куда попадёт клиент (https://…). «-» — пропустить:")


@router.message(AdminStates.waiting_for_svc_url)
async def add_url(message: Message, state: FSMContext):
    url = message.text.strip()
    if url != "-" and not url.startswith(("http://", "https://")):
        await message.answer("Ссылка должна начинаться с http:// или https://. Или «-», чтобы пропустить:")
        return
    await state.update_data(access_url=None if url == "-" else url)
    await state.set_state(AdminStates.waiting_for_svc_login)
    await message.answer("Логин для входа. «-» — не нужен:")


@router.message(AdminStates.waiting_for_svc_login)
async def add_login(message: Message, state: FSMContext):
    value = message.text.strip()
    await state.update_data(login=None if value == "-" else value)
    try:
        await message.delete()
    except Exception:
        pass
    await state.set_state(AdminStates.waiting_for_svc_password)
    await message.answer("Пароль. «-» — не нужен (сообщение с паролем я удалю):")


@router.message(AdminStates.waiting_for_svc_password)
async def add_password(message: Message, state: FSMContext):
    value = message.text.strip()
    data = await state.get_data()
    await state.clear()
    try:
        await message.delete()
    except Exception:
        pass
    service = await ServiceDAL.create(
        name=data["name"], description=data.get("description"), price=data.get("price", 0),
        access_url=data.get("access_url"),
        login_enc=encrypt(data.get("login")),
        password_enc=encrypt(None if value == "-" else value),
    )
    await message.answer("✅ Услуга добавлена и уже видна клиентам.\n\n" + service_card(service),
                         parse_mode="HTML",
                         reply_markup=kb([[btn("🔗 Выдать ссылку", f"svc:issue:{service.id}")],
                                          [btn("◀️ К услугам", "admin:services")]]))


# ---------- редактирование ----------
@router.callback_query(F.data.startswith("svc:edit:"))
async def edit_pick_field(callback: CallbackQuery):
    sid = callback.data.split(":")[2]
    rows = [[btn(label, f"svc:ef:{sid}:{key}")] for key, label in FIELDS.items()]
    rows.append([btn("◀️ Назад", f"svc:view:{sid}")])
    await callback.message.edit_text("Что изменить?", reply_markup=kb(rows))
    await callback.answer()


@router.callback_query(F.data.startswith("svc:ef:"))
async def edit_field(callback: CallbackQuery, state: FSMContext):
    _, _, sid, field = callback.data.split(":")
    await state.set_state(AdminStates.waiting_for_svc_value)
    await state.update_data(service_id=int(sid), field=field)
    hint = " «-» — очистить." if field in ("access_url", "login", "password", "description") else ""
    await callback.message.answer(f"Новое значение: {FIELDS[field]}.{hint}")
    await callback.answer()


@router.message(AdminStates.waiting_for_svc_value)
async def edit_value(message: Message, state: FSMContext):
    data = await state.get_data()
    field, sid = data["field"], data["service_id"]
    raw = message.text.strip()
    if field in SECRET_FIELDS:
        try:
            await message.delete()
        except Exception:
            pass

    if field == "price":
        try:
            value = float(raw.replace(",", "."))
            if value < 0:
                raise ValueError
        except ValueError:
            await message.answer("Введите число:")
            return
        update = {"price": value}
    elif field == "access_url":
        if raw != "-" and not raw.startswith(("http://", "https://")):
            await message.answer("Ссылка должна начинаться с http:// или https://:")
            return
        update = {"access_url": None if raw == "-" else raw}
    elif field in SECRET_FIELDS:
        update = {f"{field}_enc": None if raw == "-" else encrypt(raw)}
    elif field == "name":
        update = {"name": raw[:100]}
    else:
        update = {"description": None if raw == "-" else raw[:1000]}

    await state.clear()
    service = await ServiceDAL.update(sid, **update)
    if not service:
        await message.answer("Услуга не найдена")
        return
    aid, aname = audit.who(message.from_user)
    shown = "(скрыто)" if field in SECRET_FIELDS else str(update.get(field, update))[:100]
    await audit.log(aid, "Изменил услугу", service.name, f"{field}: {shown}", aname)
    await message.answer("✅ Сохранено\n\n" + service_card(service), parse_mode="HTML",
                         reply_markup=kb([[btn("◀️ К услуге", f"svc:view:{sid}")]]))


# ---------- выдача ссылок ----------
@router.callback_query(F.data.startswith("svc:issue:"))
async def issue_pick_time(callback: CallbackQuery):
    if not webapp_enabled():
        await callback.answer("Не настроен WEB_URL (нужен https), ссылки работать не будут", show_alert=True)
        return
    sid = callback.data.split(":")[2]
    rows = [[btn(f"⏱ {hours_text(h)}", f"svc:mk:{sid}:{h}") for h in ISSUE_HOURS[:3]],
            [btn(f"⏱ {hours_text(h)}", f"svc:mk:{sid}:{h}") for h in ISSUE_HOURS[3:]],
            [btn("◀️ Назад", f"svc:view:{sid}")]]
    await callback.message.edit_text("На какой срок выдать ссылку?", reply_markup=kb(rows))
    await callback.answer()


@router.callback_query(F.data.startswith("svc:mk:"))
async def issue_link(callback: CallbackQuery):
    _, _, sid, hours = callback.data.split(":")
    service = await ServiceDAL.get_by_id(int(sid))
    if not service:
        await callback.answer("Не найдено", show_alert=True)
        return
    link = await AccessLinkDAL.create(service.id, int(hours))
    await callback.message.edit_text(
        f"🔗 <b>Ссылка доступа</b> — {html.escape(service.name)}\n"
        f"Действует {hours_text(int(hours))}\n\n"
        f"<code>{access_url(link.token)}</code>\n\n"
        "Перешлите её клиенту. Ссылку можно отозвать в «Активные ссылки».",
        parse_mode="HTML",
        reply_markup=kb([[btn("◀️ К услуге", f"svc:view:{service.id}")]]),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("svc:grant:"))
async def grant_request(callback: CallbackQuery):
    _, _, uid, sid, hours = callback.data.split(":")
    service = await ServiceDAL.get_by_id(int(sid))
    if not service or not webapp_enabled():
        await callback.answer("Услуга не найдена или не настроен WEB_URL", show_alert=True)
        return
    link = await AccessLinkDAL.create(service.id, int(hours), tg_user_id=int(uid))
    try:
        await callback.bot.send_message(
            int(uid),
            f"🔑 <b>Доступ выдан: {html.escape(service.name)}</b>\nСсылка действует {hours_text(int(hours))}.",
            parse_mode="HTML",
            reply_markup=kb([[InlineKeyboardButton(text="🔓 Открыть доступ", url=access_url(link.token))]]),
        )
        note = "✅ Выдано, ссылка отправлена клиенту"
    except Exception as e:
        logger.error(f"Не удалось отправить ссылку {uid}: {e}")
        note = f"⚠️ Клиент недоступен. Ссылка: {access_url(link.token)}"
    aid, aname = audit.who(callback.from_user)
    await audit.log(aid, "Выдал доступ к услуге", f"{uid}", f"{service.name}, {hours_text(int(hours))}", aname)
    await callback.message.edit_text(f"{callback.message.html_text}\n\n{note} на {hours_text(int(hours))}",
                                     parse_mode="HTML", reply_markup=None)
    await callback.answer()


@router.callback_query(F.data.startswith("svc:deny:"))
async def deny_request(callback: CallbackQuery):
    _, _, uid, sid = callback.data.split(":")
    try:
        await callback.bot.send_message(int(uid), "К сожалению, доступ сейчас выдать не получится. "
                                                  "Свяжитесь с администратором.")
    except Exception:
        pass
    aid, aname = audit.who(callback.from_user)
    await audit.log(aid, "Отказал в доступе к услуге", uid, "", aname)
    await callback.message.edit_text(f"{callback.message.html_text}\n\n❌ Отказано",
                                     parse_mode="HTML", reply_markup=None)
    await callback.answer()


# ---------- активные ссылки ----------
@router.callback_query(F.data == "svc:links")
async def list_links(callback: CallbackQuery):
    links = await AccessLinkDAL.get_active()
    if not links:
        await callback.message.edit_text("Активных ссылок нет.",
                                         reply_markup=kb([[btn("◀️ Назад", "admin:services")]]))
        await callback.answer()
        return
    now = utcnow()
    rows, lines = [], []
    for link, service in links[:20]:
        left = int((link.expires_at - now).total_seconds() // 60)
        left_text = f"{left // 60} ч {left % 60} мин" if left >= 60 else f"{left} мин"
        who = f" · id {link.tg_user_id}" if link.tg_user_id else ""
        lines.append(f"#{link.id} {html.escape(service.name)}{who} — осталось {left_text}, открытий: {link.uses}")
        rows.append([btn(f"🚫 Отозвать #{link.id}", f"svc:rev:{link.id}")])
    rows.append([btn("◀️ Назад", "admin:services")])
    await callback.message.edit_text("🔗 <b>Активные ссылки</b>\n\n" + "\n".join(lines),
                                     parse_mode="HTML", reply_markup=kb(rows))
    await callback.answer()


@router.callback_query(F.data.startswith("svc:rev:"))
async def revoke_link(callback: CallbackQuery):
    await AccessLinkDAL.revoke(int(callback.data.split(":")[2]))
    await callback.answer("Ссылка отозвана")
    await list_links(callback)


# ---------- оплаты услуг картой и список заказов ----------
@router.callback_query(F.data.startswith("svco:ok:"))
async def order_approve(callback: CallbackQuery):
    order_id = int(callback.data.split(":")[2])
    order = await ServiceOrderDAL.get(order_id)
    if not order:
        await callback.answer("Заказ не найден", show_alert=True)
        return
    await finalize_service_order(order_id)
    aid, aname = audit.who(callback.from_user)
    await audit.log(aid, "Подтвердил оплату услуги", f"заказ #{order_id}", f"{order.amount:g} ₽", aname)
    await callback.message.edit_caption(caption=f"{callback.message.html_text}\n\n✅ Подтверждено",
                                        parse_mode="HTML", reply_markup=None)
    await callback.answer("Подтверждено")


@router.callback_query(F.data.startswith("svco:no:"))
async def order_reject(callback: CallbackQuery):
    order_id = int(callback.data.split(":")[2])
    order = await ServiceOrderDAL.get(order_id)
    if not order or order.status == "paid":
        await callback.answer("Заказ не найден или уже оплачен", show_alert=True)
        return
    await ServiceOrderDAL.update(order_id, status="rejected")
    aid, aname = audit.who(callback.from_user)
    await audit.log(aid, "Отклонил оплату услуги", f"заказ #{order_id}", f"{order.amount:g} ₽", aname)
    try:
        await callback.bot.send_message(order.tg_user_id, "❌ Оплата не подтверждена. "
                                        "Проверьте перевод или свяжитесь с администратором.")
    except Exception:
        pass
    await callback.message.edit_caption(caption=f"{callback.message.html_text}\n\n❌ Отклонено",
                                        parse_mode="HTML", reply_markup=None)
    await callback.answer("Отклонено")


@router.callback_query(F.data == "svc:orders")
async def list_orders(callback: CallbackQuery):
    orders = await ServiceOrderDAL.get_recent_paid(10)
    total_count, total_sum = await ServiceOrderDAL.get_stats()
    if not orders:
        text = "Оплаченных заказов пока нет."
    else:
        lines = []
        for o, service in orders:
            who = f"@{o.username}" if o.username else f"id {o.tg_user_id}"
            lines.append(f"#{o.id} {html.escape(service.name)} — {o.amount:g} ₽ — {html.escape(who)} "
                         f"({o.paid_at.strftime('%d.%m %H:%M')})")
        text = (f"💰 <b>Оплаты услуг</b>\nВсего оплат: <b>{total_count}</b> на <b>{total_sum:g} ₽</b>\n\n"
                "Последние 10:\n" + "\n".join(lines))
    await callback.message.edit_text(text, parse_mode="HTML",
                                     reply_markup=kb([[btn("◀️ Назад", "admin:services")]]))
    await callback.answer()
