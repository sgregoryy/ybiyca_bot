"""API админ-панели мини-аппа. Права определяются по Telegram ID из подписанных initData, а не по данным клиента."""
import logging
import math
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field

from src.db.DALS.admin_ext import AdminStatsDAL, REPAIR_FILTERS, fmt_msk
from src.db.DALS.payment import PaymentDAL
from src.db.DALS.repair import RepairDAL
from src.db.DALS.subscription import SubscriptionDAL
from src.db.DALS.tariff import TariffDAL
from src.services import admin_ops
from src.services.admin_ops import OpError
from src.utils import repair_status, roles
from src.webapp import api as base
from src.utils.subscription_clock import subscription_now
from src.utils import access_control, audit

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin", tags=["MiniAppAdmin"])


async def _staff(init_data: str, perm: Optional[str] = None):
    """Возвращает (user, role, actor_name). 401 — не из Telegram, 403 — нет прав."""
    user = base._auth(init_data)
    role = await roles.get_role(user["id"], fresh=True)
    if not role or (perm and not roles.can(role, perm)):
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    name = user.get("first_name", "") + (f" (@{user['username']})" if user.get("username") else "")
    return user, role, name.strip()


def _bot():
    if not base.bot:
        raise HTTPException(status_code=503, detail="Бот ещё запускается")
    return base.bot


async def _run(coro):
    try:
        return await coro
    except OpError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ---------------- сводка ----------------
@router.get("/summary")
async def summary(x_init_data: str = Header(default="")):
    user, role, _ = await _staff(x_init_data)
    out = {"role": role, "perms": roles.perms_of(role)}
    if roles.can(role, "repairs"):
        out["repairs"] = await AdminStatsDAL.repairs_counts()
    if roles.can(role, "users"):
        out["active_subs"] = await SubscriptionDAL.count_active()
        out["expiring_3"] = len(await SubscriptionDAL.get_expiring_soon(3))
        out["new_users_today"] = await AdminStatsDAL.new_users_today()
    if roles.can(role, "finance"):
        income = await AdminStatsDAL.income_rows()  # один проход по платежам на весь запрос
        fin = await AdminStatsDAL.finance_summary(income)
        out["finance"] = {k: fin[k] for k in ("today", "week", "month", "all", "count_month", "subs_month", "svc_month")}
        out["chart"] = [{"d": d, "v": v} for d, v in await AdminStatsDAL.revenue_by_day(14, income)]
        out["pending_payments"] = await PaymentDAL.count_pending()
    return out


# ---------------- ремонты ----------------
def _repair_row(r, warranties=None) -> dict:
    return {
        "id": r.id, "model": r.model, "city": r.city, "client": r.full_name or "", "username": r.username or "",
        "status": r.status, "status_title": repair_status.title(r.status), "price": r.price,
        "updated": fmt_msk(r.updated_at), "warranty": bool(warranties and r.id in warranties),
    }


async def _repair_detail(repair_id: int) -> dict:
    r = await RepairDAL.get(repair_id)
    if not r:
        raise HTTPException(status_code=404, detail="Заявка не найдена")
    notes = await AdminStatsDAL.get_notes(repair_id, 20)
    warranty = (await AdminStatsDAL.warranties_for([repair_id])).get(repair_id)
    row = _repair_row(r, {repair_id: warranty} if warranty else None)
    row.update({
        "tg_user_id": r.tg_user_id, "problem": r.problem, "contact": r.contact or "", "track_out": r.track_out or "",
        "warranty_until": fmt_msk(warranty, "%d.%m.%Y") if warranty else None,
        "notes": [{"at": fmt_msk(n.created_at, "%d.%m %H:%M"), "text": n.text} for n in notes],
        "statuses": [{"code": c, "title": f"{e} {t}"} for c, e, t in repair_status.FLOW + repair_status.EXTRA],
    })
    return row


@router.get("/repairs")
async def repairs(f: str = Query(default="open", max_length=40), q: str = Query(default="", max_length=100), x_init_data: str = Header(default="")):
    await _staff(x_init_data, "repairs")
    items = await (AdminStatsDAL.repairs_search(q) if q.strip() else AdminStatsDAL.repairs_by_filter(f))
    warranties = await AdminStatsDAL.warranties_for([r.id for r in items])
    counts = await AdminStatsDAL.repairs_counts()
    return {"items": [_repair_row(r, warranties) for r in items], "counts": counts,
            "filters": [{"key": "open", "title": "Открытые"}] + [{"key": k, "title": t} for k, (_, t) in REPAIR_FILTERS.items()]}


@router.get("/repairs/{repair_id}")
async def repair_detail(repair_id: int, x_init_data: str = Header(default="")):
    await _staff(x_init_data, "repairs")
    return await _repair_detail(repair_id)


class StatusBody(BaseModel):
    status: str = Field(max_length=20)


class PriceBody(BaseModel):
    price: float = Field(ge=0, le=10_000_000, allow_inf_nan=False)


class TrackBody(BaseModel):
    track: str = Field(min_length=1, max_length=60)


class NoteBody(BaseModel):
    text: str = Field(min_length=2, max_length=1500)


class DaysBody(BaseModel):
    days: int = Field(ge=0, le=3650)


@router.post("/repairs/{repair_id}/status")
async def repair_status_set(repair_id: int, body: StatusBody, x_init_data: str = Header(default="")):
    user, _, name = await _staff(x_init_data, "repairs")
    await _run(admin_ops.repair_set_status(_bot(), user["id"], repair_id, body.status, name))
    return await _repair_detail(repair_id)


@router.post("/repairs/{repair_id}/price")
async def repair_price_set(repair_id: int, body: PriceBody, x_init_data: str = Header(default="")):
    user, _, name = await _staff(x_init_data, "repairs")
    await _run(admin_ops.repair_set_price(_bot(), user["id"], repair_id, body.price, name))
    return await _repair_detail(repair_id)


@router.post("/repairs/{repair_id}/track")
async def repair_track_set(repair_id: int, body: TrackBody, x_init_data: str = Header(default="")):
    user, _, name = await _staff(x_init_data, "repairs")
    await _run(admin_ops.repair_set_track(_bot(), user["id"], repair_id, body.track, name))
    return await _repair_detail(repair_id)


@router.post("/repairs/{repair_id}/note")
async def repair_note_add(repair_id: int, body: NoteBody, x_init_data: str = Header(default="")):
    user, _, name = await _staff(x_init_data, "repairs")
    await _run(admin_ops.repair_add_note(user["id"], repair_id, body.text, name))
    return await _repair_detail(repair_id)


@router.post("/repairs/{repair_id}/warranty")
async def repair_warranty_set(repair_id: int, body: DaysBody, x_init_data: str = Header(default="")):
    user, _, name = await _staff(x_init_data, "repairs")
    await _run(admin_ops.repair_set_warranty(user["id"], repair_id, body.days or None, name))
    return await _repair_detail(repair_id)


# ---------------- клиенты ----------------
async def _client_card(tg_id: int) -> dict:
    ov = await AdminStatsDAL.user_overview(tg_id)
    if not ov:
        raise HTTPException(status_code=404, detail="Клиент не найден")
    u, sub, plan = ov["user"], ov["sub"], ov["plan"]
    return {
        "tg_id": u.user_id, "name": u.full_name or "", "username": u.username or "",
        "blocked": access_control.blocked(u),
        "blocked_until": (u.blocked_until.strftime("%d.%m.%Y %H:%M UTC") if u.blocked_until else None),
        "block_reason": u.block_reason or "", "muted": access_control.muted(u),
        "muted_until": (u.muted_until.strftime("%d.%m.%Y %H:%M UTC") if u.muted_until else None),
        "since": u.created_at.strftime("%d.%m.%Y") if u.created_at else "",
        "sub": ({"plan": plan.name, "end": sub.end_date.strftime("%d.%m.%Y"), "active": ov["sub_active"],
                 "days_left": max(math.ceil((sub.end_date - subscription_now()).total_seconds() / 86400), 0)}
                if sub else None),
        "total_rub": ov["total_rub"],
        "payments": [{"d": fmt_msk(p.processed_at or p.created_at, "%d.%m.%y"), "amount": p.amount, "cur": cur} for p, cur in ov["payments"]],
        "orders": [{"d": fmt_msk(o.paid_at or o.created_at, "%d.%m.%y"), "name": n, "amount": o.amount} for o, n in ov["orders"]],
        "repairs": [{"id": r.id, "model": r.model, "status_title": repair_status.title(r.status)} for r in ov["repairs"]],
    }


@router.get("/clients")
async def clients(q: str = Query(default="", max_length=100), x_init_data: str = Header(default="")):
    await _staff(x_init_data, "users")
    if len(q.strip()) < 2:
        return {"items": []}
    found = await AdminStatsDAL.search_users(q, 12)
    return {"items": [{"tg_id": u.user_id, "name": u.full_name or "", "username": u.username or ""} for u in found]}


@router.get("/clients/{tg_id}")
async def client_card(tg_id: int, x_init_data: str = Header(default="")):
    await _staff(x_init_data, "users")
    return await _client_card(tg_id)


@router.get("/plans")
async def plans(x_init_data: str = Header(default="")):
    await _staff(x_init_data, "users")
    return {"items": [{"id": p.id, "name": p.name, "price": p.price, "days": p.duration_days} for p in await TariffDAL.get_active_plans()]}


class GrantBody(BaseModel):
    plan_id: int = Field(gt=0)
    days: Optional[int] = Field(default=None, ge=1, le=3650)  # свой срок подарка; пусто = срок тарифа


@router.post("/clients/{tg_id}/extend")
async def client_extend(tg_id: int, body: DaysBody, x_init_data: str = Header(default="")):
    user, _, name = await _staff(x_init_data, "users")
    await _run(admin_ops.extend_days(_bot(), user["id"], tg_id, body.days, name))
    return await _client_card(tg_id)


@router.post("/clients/{tg_id}/grant")
async def client_grant(tg_id: int, body: GrantBody, x_init_data: str = Header(default="")):
    user, _, name = await _staff(x_init_data, "users")
    await _run(admin_ops.grant_plan(_bot(), user["id"], tg_id, body.plan_id, name, body.days))
    return await _client_card(tg_id)


class SwitchBody(BaseModel):
    plan_id: int = Field(gt=0)
    preserve_until: bool = True


@router.post("/clients/{tg_id}/switch")
async def client_switch(tg_id: int, body: SwitchBody, x_init_data: str = Header(default="")):
    actor, _, name = await _staff(x_init_data, "users")
    await _run(admin_ops.switch_plan(_bot(), actor["id"], tg_id, body.plan_id,
                                     body.preserve_until, name))
    return await _client_card(tg_id)


@router.post("/clients/{tg_id}/revoke")
async def client_revoke(tg_id: int, x_init_data: str = Header(default="")):
    user, _, name = await _staff(x_init_data, "users")
    failed = await _run(admin_ops.revoke(_bot(), user["id"], tg_id, name))
    card = await _client_card(tg_id)
    if failed:
        card["warning"] = ("Подписка отозвана, но убрать клиента из канала не удалось: " + ", ".join(failed)
                           + ". Проверьте, что бот админ канала, и удалите клиента вручную.")
    return card


# ---------------- ограничения доступа: только владелец ----------------
class RestrictionBody(BaseModel):
    days: Optional[int] = Field(default=None, ge=1, le=3650)
    reason: str = Field(default="", max_length=500)


async def _target_for_restriction(actor_id: int, tg_id: int):
    if actor_id == tg_id or await roles.get_role(tg_id, fresh=True):
        raise HTTPException(status_code=403, detail="Нельзя ограничивать доступ владельца или сотрудника")
    from src.db.DALS.user import UserDAL
    user = await UserDAL.get_by_telegram_id(tg_id)
    if not user:
        raise HTTPException(status_code=404, detail="Клиент не найден")
    return user


@router.post("/clients/{tg_id}/block")
async def client_block(tg_id: int, body: RestrictionBody, x_init_data: str = Header(default="")):
    actor, _, name = await _staff(x_init_data, "manage_access")
    await _target_for_restriction(actor["id"], tg_id)
    await access_control.set_block(tg_id, body.days, body.reason)
    await audit.log(actor["id"], "Заблокировал клиента", str(tg_id),
                    f"На {body.days or 'неограниченно'} дней. {body.reason}", name)
    return await _client_card(tg_id)


@router.post("/clients/{tg_id}/unblock")
async def client_unblock(tg_id: int, x_init_data: str = Header(default="")):
    actor, _, name = await _staff(x_init_data, "manage_access")
    await _target_for_restriction(actor["id"], tg_id)
    await access_control.unblock(tg_id)
    await audit.log(actor["id"], "Разблокировал клиента", str(tg_id), "", name)
    return await _client_card(tg_id)


@router.post("/clients/{tg_id}/mute")
async def client_mute(tg_id: int, body: RestrictionBody, x_init_data: str = Header(default="")):
    actor, _, name = await _staff(x_init_data, "manage_access")
    await _target_for_restriction(actor["id"], tg_id)
    if body.days is None:
        raise HTTPException(status_code=400, detail="Для мута укажите количество дней")
    await access_control.set_mute(tg_id, body.days)
    await audit.log(actor["id"], "Ограничил сообщения клиента", str(tg_id), f"На {body.days} дней", name)
    return await _client_card(tg_id)


@router.post("/clients/{tg_id}/unmute")
async def client_unmute(tg_id: int, x_init_data: str = Header(default="")):
    actor, _, name = await _staff(x_init_data, "manage_access")
    await _target_for_restriction(actor["id"], tg_id)
    await access_control.unmute(tg_id)
    await audit.log(actor["id"], "Снял мут клиента", str(tg_id), "", name)
    return await _client_card(tg_id)


# ---------------- истекающие подписки ----------------
@router.get("/expiring")
async def expiring(days: int = 3, x_init_data: str = Header(default="")):
    await _staff(x_init_data, "users")
    days = min(max(days, 1), 30)
    items = sorted(await SubscriptionDAL.get_expiring_soon(days), key=lambda x: x[0].end_date)
    return {"items": [{"tg_id": u.user_id, "name": u.full_name or str(u.user_id), "username": u.username or "",
                       "plan": p.name, "end": s.end_date.strftime("%d.%m.%Y"),
                       "days_left": max(math.ceil((s.end_date - subscription_now()).total_seconds() / 86400), 0)}
                      for s, p, u in items[:100]]}


@router.post("/expiring/{tg_id}/remind")
async def expiring_remind(tg_id: int, x_init_data: str = Header(default="")):
    user, _, name = await _staff(x_init_data, "users")
    data = await SubscriptionDAL.get_by_telegram_id(tg_id)
    if not data:
        raise HTTPException(status_code=400, detail="Подписка уже неактивна")
    sub, plan, _u = data
    ok = await admin_ops.remind_expiring(_bot(), user["id"], tg_id, plan.name, sub.end_date, name)
    if not ok:
        raise HTTPException(status_code=400, detail="Не удалось отправить (клиент мог заблокировать бота)")
    return {"ok": True}


# ---------------- финансы ----------------
@router.get("/finance")
async def finance(x_init_data: str = Header(default="")):
    await _staff(x_init_data, "finance")
    income = await AdminStatsDAL.income_rows()  # один проход по платежам на весь запрос
    s = await AdminStatsDAL.finance_summary(income)
    rows = income[:25]
    return {
        "summary": {k: s[k] for k in ("today", "week", "month", "all", "count_month", "subs_month", "svc_month")},
        "by_method": [{"name": k, "v": v} for k, v in sorted(s["by_method"].items(), key=lambda x: -x[1])],
        "chart": [{"d": d, "v": v} for d, v in await AdminStatsDAL.revenue_by_day(30, income)],
        "rows": [{"d": fmt_msk(r["when"], "%d.%m %H:%M"), "kind": r["kind"], "title": r["title"], "user": r["user"],
                  "amount": r["amount"], "cur": r["cur"]} for r in rows],
    }
