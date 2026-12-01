"""Запросы для админ-панели: поиск клиентов, сегменты, финансы, фильтры ремонтов, заметки и гарантия."""
import csv
import io
from datetime import datetime, timedelta, timezone
from src.utils.subscription_clock import subscription_now
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import select, and_, or_, func

from src.db.database import get_db
from src.db.models import (
    User, Subscription, TariffPlan, Payment, Currency, PaymentMethod, Service, ServiceOrder,
    RepairOrder, RepairNote, RepairWarranty,
)

MSK = timedelta(hours=3)  # время в БД хранится в UTC; админам показываем московское


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_msk(dt: Optional[datetime]) -> Optional[datetime]:
    return dt + MSK if dt else None


def fmt_msk(dt: Optional[datetime], fmt: str = "%d.%m.%Y %H:%M") -> str:
    return to_msk(dt).strftime(fmt) if dt else "—"


def csv_text(value: str) -> str:
    """Treat user-provided spreadsheet cells as text, never formulas."""
    value = str(value or "")
    if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


def search_number(value: str, max_value: int) -> Optional[int]:
    # PostgreSQL bigint/int columns cannot represent arbitrarily long numeric queries.
    if not value.isdecimal() or len(value) > 19:
        return None
    n = int(value)
    return n if 0 < n <= max_value else None


METHOD_NAMES = {"manual": "Карта (вручную)", "youkassa": "ЮKassa", "cryptobot": "CryptoBot", "tinkoff": "Тинькофф", "stars": "Звёзды Telegram"}

REPAIR_FILTERS = {
    "new": (["new"], "🆕 Новые"),
    "waiting": (["waiting"], "📦 Ждём телефон"),
    "work": (["received", "diag", "approval", "repair"], "🔧 В работе"),
    "ready": (["ready", "shipped"], "✅ Готовы / отправлены"),
    "closed": (["done", "cancelled"], "🏁 Завершённые"),
}


class AdminStatsDAL:
    db = get_db()

    # ---------------- клиенты ----------------
    @staticmethod
    async def search_users(q: str, limit: int = 8) -> List[User]:
        q = (q or "").strip().lstrip("@")
        if not q:
            return []
        conds = []
        number = search_number(q, 2**63 - 1)
        if number is not None:
            conds.append(User.user_id == number)
        like = f"%{q}%"
        conds += [User.username.ilike(like), User.full_name.ilike(like)]
        rows = await AdminStatsDAL.db.fetch(
            select(User).where(or_(*conds)).order_by(User.created_at.desc()).limit(limit))
        return [r[0] for r in rows]

    @staticmethod
    async def user_overview(tg_id: int) -> Optional[Dict[str, Any]]:
        db = AdminStatsDAL.db
        row = await db.fetchrow(select(User).where(User.user_id == tg_id))
        if not row:
            return None
        user = row[0]
        sub_row = await db.fetchrow(
            select(Subscription, TariffPlan).join(TariffPlan, Subscription.plan_id == TariffPlan.id)
            .where(Subscription.user_id == user.id).order_by(Subscription.is_active.desc(), Subscription.end_date.desc()))
        pays = await db.fetch(
            select(Payment, Currency.code).join(Currency, Payment.currency_id == Currency.id)
            .where(and_(Payment.user_id == user.id, Payment.status == "approved"))
            .order_by(Payment.id.desc()).limit(5))
        repairs = await db.fetch(select(RepairOrder).where(RepairOrder.tg_user_id == tg_id).order_by(RepairOrder.id.desc()).limit(5))
        orders = await db.fetch(
            select(ServiceOrder, Service.name).join(Service, ServiceOrder.service_id == Service.id)
            .where(and_(ServiceOrder.tg_user_id == tg_id, ServiceOrder.status == "paid"))
            .order_by(ServiceOrder.id.desc()).limit(5))
        paid_rub = await db.fetchval(
            select(func.coalesce(func.sum(Payment.amount), 0.0)).select_from(Payment)
            .join(Currency, Payment.currency_id == Currency.id)
            .where(and_(Payment.user_id == user.id, Payment.status == "approved", Currency.code == "RUB"))) or 0
        svc_rub = await db.fetchval(
            select(func.coalesce(func.sum(ServiceOrder.amount), 0.0))
            .where(and_(ServiceOrder.tg_user_id == tg_id, ServiceOrder.status == "paid"))) or 0
        sub, plan = (sub_row[0], sub_row[1]) if sub_row else (None, None)
        return {
            "user": user, "sub": sub, "plan": plan,
            "sub_active": bool(sub and sub.is_active and sub.end_date >= subscription_now()),
            "payments": [(r[0], r[1]) for r in pays],
            "repairs": [r[0] for r in repairs],
            "orders": [(r[0], r[1]) for r in orders],
            "total_rub": float(paid_rub) + float(svc_rub),
        }

    # ---------------- сегменты рассылки ----------------
    SEGMENTS = {
        "all": "👥 Все пользователи",
        "subs_active": "✅ С активной подпиской",
        "subs_expired": "⌛ Подписка закончилась",
        "repair": "🔧 Клиенты ремонта",
        "buyers": "🧩 Покупатели услуг",
        "no_purchase": "🆕 Ещё ничего не покупали",
    }

    @staticmethod
    async def segment_ids(segment: str) -> List[int]:
        db = AdminStatsDAL.db
        active_rows = await db.fetch(select(User.user_id).where(User.is_active == True))
        base: Set[int] = {r[0] for r in active_rows}
        if segment == "all":
            return sorted(base)

        now = subscription_now()
        active_subs = {r[0] for r in await db.fetch(
            select(User.user_id).join(Subscription, Subscription.user_id == User.id)
            .where(and_(Subscription.is_active == True, Subscription.end_date >= now)))}
        if segment == "subs_active":
            return sorted(base & active_subs)

        ever_subs = {r[0] for r in await db.fetch(
            select(User.user_id).join(Subscription, Subscription.user_id == User.id))}
        if segment == "subs_expired":
            return sorted(base & (ever_subs - active_subs))

        repair_ids = {r[0] for r in await db.fetch(select(RepairOrder.tg_user_id).distinct())}
        if segment == "repair":
            return sorted(base & repair_ids)

        buyer_ids = {r[0] for r in await db.fetch(
            select(ServiceOrder.tg_user_id).where(ServiceOrder.status == "paid").distinct())}
        if segment == "buyers":
            return sorted(base & buyer_ids)

        if segment == "no_purchase":
            paid_ids = {r[0] for r in await db.fetch(
                select(User.user_id).join(Payment, Payment.user_id == User.id).where(Payment.status == "approved"))}
            return sorted(base - ever_subs - paid_ids - buyer_ids)
        return []

    @staticmethod
    async def segment_counts() -> Dict[str, int]:
        return {k: len(await AdminStatsDAL.segment_ids(k)) for k in AdminStatsDAL.SEGMENTS}

    # ---------------- финансы ----------------
    @staticmethod
    async def income_rows() -> List[Dict[str, Any]]:
        """Все оплаченные платежи за подписки и услуги одним списком (новые первыми)."""
        db = AdminStatsDAL.db
        out: List[Dict[str, Any]] = []
        pays = await db.fetch(
            select(Payment, Currency.code, PaymentMethod.name, TariffPlan.name, User)
            .join(Currency, Payment.currency_id == Currency.id)
            .join(PaymentMethod, Payment.payment_method_id == PaymentMethod.id)
            .join(TariffPlan, Payment.plan_id == TariffPlan.id)
            .join(User, Payment.user_id == User.id)
            .where(Payment.status == "approved"))
        for p, cur, method, plan_name, user in pays:
            out.append({"when": p.processed_at or p.created_at, "kind": "Подписка", "title": plan_name,
                        "user": user.full_name or str(user.user_id), "username": user.username or "",
                        "amount": float(p.amount), "cur": cur, "method": method})
        orders = await db.fetch(
            select(ServiceOrder, Service.name).join(Service, ServiceOrder.service_id == Service.id)
            .where(ServiceOrder.status == "paid"))
        for o, name in orders:
            out.append({"when": o.paid_at or o.created_at, "kind": "Услуга", "title": name,
                        "user": o.full_name or str(o.tg_user_id), "username": o.username or "",
                        "amount": float(o.amount), "cur": "RUB", "method": METHOD_NAMES.get(o.method, o.method)})
        out = [r for r in out if r["when"]]
        out.sort(key=lambda r: r["when"], reverse=True)
        return out

    @staticmethod
    async def finance_summary(rows: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        if rows is None:
            rows = await AdminStatsDAL.income_rows()
        now_local = utc_now() + MSK
        today = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        week, month = today - timedelta(days=6), today - timedelta(days=29)
        res = {"today": 0.0, "week": 0.0, "month": 0.0, "all": 0.0, "count_all": 0, "count_month": 0,
               "subs_month": 0.0, "svc_month": 0.0, "by_method": {}, "other_cur": {}}
        for r in rows:
            if r["cur"] != "RUB":
                res["other_cur"][r["cur"]] = res["other_cur"].get(r["cur"], 0) + r["amount"]
                continue
            local = r["when"] + MSK
            res["all"] += r["amount"]; res["count_all"] += 1
            if local >= today: res["today"] += r["amount"]
            if local >= week: res["week"] += r["amount"]
            if local >= month:
                res["month"] += r["amount"]; res["count_month"] += 1
                res["subs_month" if r["kind"] == "Подписка" else "svc_month"] += r["amount"]
                res["by_method"][r["method"]] = res["by_method"].get(r["method"], 0) + r["amount"]
        return res

    @staticmethod
    async def revenue_by_day(days: int = 14, rows: Optional[List[Dict[str, Any]]] = None) -> List[Tuple[str, float]]:
        if rows is None:
            rows = await AdminStatsDAL.income_rows()
        today = (utc_now() + MSK).replace(hour=0, minute=0, second=0, microsecond=0)
        buckets = {(today - timedelta(days=i)).date(): 0.0 for i in range(days - 1, -1, -1)}
        for r in rows:
            if r["cur"] == "RUB":
                d = (r["when"] + MSK).date()
                if d in buckets:
                    buckets[d] += r["amount"]
        return [(d.strftime("%d.%m"), v) for d, v in buckets.items()]

    @staticmethod
    async def export_csv(days: Optional[int]) -> str:
        rows = await AdminStatsDAL.income_rows()
        if days:
            limit = utc_now() - timedelta(days=days)
            rows = [r for r in rows if r["when"] >= limit]
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(["Дата (МСК)", "Тип", "Что", "Клиент", "Username", "Сумма", "Валюта", "Способ оплаты"])
        for r in rows:
            w.writerow([fmt_msk(r["when"]), csv_text(r["kind"]), csv_text(r["title"]), csv_text(r["user"]), csv_text(r["username"]),
                        f"{r['amount']:g}".replace(".", ","), csv_text(r["cur"]), csv_text(r["method"])])
        return "\ufeff" + buf.getvalue()  # BOM, чтобы Excel открыл кириллицу

    # ---------------- ремонты ----------------
    @staticmethod
    async def repairs_by_filter(key: str, limit: int = 40) -> List[RepairOrder]:
        q = select(RepairOrder)
        if key in REPAIR_FILTERS:
            q = q.where(RepairOrder.status.in_(REPAIR_FILTERS[key][0]))
        else:  # open
            q = q.where(RepairOrder.status.notin_(["done", "cancelled"]))
        rows = await AdminStatsDAL.db.fetch(q.order_by(RepairOrder.updated_at.desc()).limit(limit))
        return [r[0] for r in rows]

    @staticmethod
    async def repairs_counts() -> Dict[str, int]:
        out = {}
        rows = await AdminStatsDAL.db.fetch(select(RepairOrder.status, func.count()).group_by(RepairOrder.status))
        by_status = {r[0]: r[1] for r in rows}
        for key, (codes, _) in REPAIR_FILTERS.items():
            out[key] = sum(by_status.get(c, 0) for c in codes)
        out["open"] = sum(v for k, v in by_status.items() if k not in ("done", "cancelled"))
        return out

    @staticmethod
    async def repairs_search(q: str, limit: int = 20) -> List[RepairOrder]:
        q = (q or "").strip().lstrip("@#")
        if not q:
            return []
        conds = []
        number = search_number(q, 2**63 - 1)
        if number is not None:
            conds.append(RepairOrder.tg_user_id == number)
            if number <= 2**31 - 1:
                conds.append(RepairOrder.id == number)
        like = f"%{q}%"
        conds += [RepairOrder.model.ilike(like), RepairOrder.city.ilike(like), RepairOrder.full_name.ilike(like),
                  RepairOrder.username.ilike(like), RepairOrder.problem.ilike(like)]
        rows = await AdminStatsDAL.db.fetch(
            select(RepairOrder).where(or_(*conds)).order_by(RepairOrder.id.desc()).limit(limit))
        return [r[0] for r in rows]

    # ---------------- заметки и гарантия ----------------
    @staticmethod
    async def add_note(repair_id: int, author_id: int, text: str) -> None:
        async with AdminStatsDAL.db.session() as session:
            session.add(RepairNote(repair_id=repair_id, author_id=author_id, text=text.strip()[:1500],
                                   created_at=utc_now()))
            await session.commit()

    @staticmethod
    async def get_notes(repair_id: int, limit: int = 8) -> List[RepairNote]:
        rows = await AdminStatsDAL.db.fetch(
            select(RepairNote).where(RepairNote.repair_id == repair_id).order_by(RepairNote.id.desc()).limit(limit))
        return [r[0] for r in rows]

    @staticmethod
    async def get_warranty(repair_id: int) -> Optional[RepairWarranty]:
        row = await AdminStatsDAL.db.fetchrow(select(RepairWarranty).where(RepairWarranty.repair_id == repair_id))
        return row[0] if row else None

    @staticmethod
    async def set_warranty(repair_id: int, days: Optional[int]) -> Optional[datetime]:
        """days=None/0 — убрать гарантию. Возвращает дату окончания (UTC)."""
        db = AdminStatsDAL.db
        existing = await AdminStatsDAL.get_warranty(repair_id)
        if not days:
            if existing:
                from sqlalchemy import delete
                await db.execute(delete(RepairWarranty).where(RepairWarranty.repair_id == repair_id))
            return None
        until = utc_now() + timedelta(days=days)
        if existing:
            from sqlalchemy import update
            await db.execute(update(RepairWarranty).where(RepairWarranty.repair_id == repair_id)
                             .values(until=until, notified=False))
        else:
            async with db.session() as session:
                session.add(RepairWarranty(repair_id=repair_id, until=until, notified=False))
                await session.commit()
        return until

    @staticmethod
    async def warranties_for(repair_ids: List[int]) -> Dict[int, datetime]:
        if not repair_ids:
            return {}
        rows = await AdminStatsDAL.db.fetch(select(RepairWarranty).where(RepairWarranty.repair_id.in_(repair_ids)))
        return {r[0].repair_id: r[0].until for r in rows}

    @staticmethod
    async def warranty_due(days: int = 3) -> List[Tuple[RepairOrder, RepairWarranty]]:
        now = utc_now()
        rows = await AdminStatsDAL.db.fetch(
            select(RepairOrder, RepairWarranty).join(RepairWarranty, RepairWarranty.repair_id == RepairOrder.id)
            .where(and_(RepairWarranty.until >= now, RepairWarranty.until <= now + timedelta(days=days),
                        RepairWarranty.notified == False)))
        return [(r[0], r[1]) for r in rows]

    @staticmethod
    async def mark_warranty_notified(repair_id: int) -> None:
        from sqlalchemy import update
        await AdminStatsDAL.db.execute(update(RepairWarranty).where(RepairWarranty.repair_id == repair_id).values(notified=True))

    # ---------------- сводка ----------------
    @staticmethod
    async def new_users_today() -> int:
        start = (utc_now() + MSK).replace(hour=0, minute=0, second=0, microsecond=0) - MSK
        return await AdminStatsDAL.db.fetchval(select(func.count()).select_from(User).where(User.created_at >= start)) or 0
