import asyncio
import html
import base64
import hashlib
import re
import logging
import math
import time
from datetime import datetime, timedelta
from pathlib import Path

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import Response, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

from src.config import config
from src.utils.roles import staff_ids
from src.utils import roles
from src.db.DALS.admin_ext import AdminStatsDAL
from src.db.DALS.promo import PromoDAL, apply_discount, describe, blocked, register_fail
from src.db.DALS.channel import ChannelDAL
from src.db.DALS.subscription import SubscriptionDAL
from src.db.DALS.service import ServiceDAL, AccessLinkDAL, ServiceOrderDAL, utcnow
from src.db.DALS.repair import RepairDAL
from src.utils import repair_status
from src.utils.access_links import notify_admins_access_request
from src.utils.crypto import decrypt
from src.webapp.auth import validate_init_data
from src.utils.subscription_clock import subscription_now

logger = logging.getLogger(__name__)

router = APIRouter()

STATIC_DIR = Path(__file__).parent / "static"

# Заполняются в on_startup (src/__main__.py)
bot: Bot | None = None
bot_username: str = ""

_last_request: dict[int, float] = {}
REQUEST_COOLDOWN = 60  # секунд между заявками от одного пользователя
MSK = timedelta(hours=3)  # в БД время хранится в UTC, клиентам показываем московское (МСК без перехода на летнее)


def _prune(store: dict, ttl: float = 3600, ts=lambda v: v) -> None:
    """Чистит старые записи (антиспам, кэш), чтобы словари не росли бесконечно."""
    if len(store) < 500:
        return
    limit = time.time() - ttl
    for k in [k for k, v in store.items() if ts(v) < limit]:
        store.pop(k, None)


# Кэш «состоит ли пользователь в канале»: запрос к Telegram медленный, а статус меняется редко
_member_cache: dict[tuple[int, int], tuple[float, bool]] = {}
MEMBER_TTL = 45  # секунд


async def _in_channel(user_id: int, tg_channel_id: int, fresh: bool) -> bool | None:
    key = (user_id, tg_channel_id)
    hit = _member_cache.get(key)
    if hit and not fresh and time.time() - hit[0] < MEMBER_TTL:
        return hit[1]
    if not bot:
        return None
    try:
        from src.utils.channel_access import check_user_channel_subscription
        value = await check_user_channel_subscription(bot, user_id, tg_channel_id, strict=True)
    except Exception as e:
        logger.error(f"Не удалось проверить участие в канале: {e}")
        return None
    _prune(_member_cache, 600, ts=lambda v: v[0])
    if len(_member_cache) >= 5000:
        _member_cache.pop(next(iter(_member_cache)), None)
    _member_cache[key] = (time.time(), value)
    return value


def _msk(dt: datetime, fmt: str) -> str:
    return (dt + MSK).strftime(fmt)


def _auth(init_data: str) -> dict:
    user = validate_init_data(init_data, config.telegram.token)
    if not user:
        if init_data:
            raise HTTPException(status_code=401, detail="Сессия устарела. Закройте приложение и откройте заново")
        raise HTTPException(status_code=401, detail="Откройте мини-апп из Telegram")
    return user


def _app_csp() -> str:
    """Allow only the known inline JS bundled with our Mini App."""
    page = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script>(.*?)</script>", page, re.DOTALL)
    hashes = ["'sha256-" + base64.b64encode(hashlib.sha256(code.encode()).digest()).decode() + "'"
              for code in scripts]
    return ("default-src 'self'; base-uri 'none'; object-src 'none'; "
            "script-src 'self' https://telegram.org " + " ".join(hashes) + "; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "connect-src 'self' https://telegram.org https://*.telegram.org; "
            "img-src 'self' data: https:; form-action 'self'")


_static_cache: dict[str, tuple[float, object]] = {}


def _cached_by_mtime(key: str, path: Path, build):
    """Результат build() держим в памяти, пока файл не изменился (сравниваем mtime)."""
    mtime = path.stat().st_mtime
    hit = _static_cache.get(key)
    if hit and hit[0] == mtime:
        return hit[1]
    value = build()
    _static_cache[key] = (mtime, value)
    return value


@router.get("/app")
async def app_page():
    # Return a normal response rather than the vulnerable Range parser of old FileResponse.
    index = STATIC_DIR / "index.html"
    page, csp = _cached_by_mtime("index", index, lambda: (index.read_text(encoding="utf-8"), _app_csp()))
    return HTMLResponse(page, headers={"Content-Security-Policy": csp})


@router.get("/app/admin.js")
async def admin_script():
    script = STATIC_DIR / "admin.js"
    return Response(_cached_by_mtime("admin.js", script, script.read_bytes), media_type="application/javascript")


@router.post("/api/app/invite")
async def create_personal_invite(x_init_data: str = Header(default="")):
    """Персональная ссылка-заявка на 10 минут, только при активной подписке."""
    from src.utils.channel_access import create_personal_invite as make, InviteError, INVITE_TTL
    user = _auth(x_init_data)
    if not bot:
        raise HTTPException(status_code=503, detail="Бот временно недоступен. Попробуйте позже")
    try:
        link, _ = await make(bot, user["id"])
    except InviteError as e:
        raise HTTPException(status_code=403, detail=str(e))
    return {"invite_link": link, "expires_in": INVITE_TTL}


@router.get("/api/app/data")
async def app_data(fresh: int = 0, x_init_data: str = Header(default="")):
    user = _auth(x_init_data)

    # Подписка пользователя (просроченную, которую cron ещё не деактивировал, не показываем)
    # Независимые запросы к БД выполняем параллельно (у каждого своя сессия), а не по очереди
    data, promo, channel_rows, repair_rows, paid_orders, role = await asyncio.gather(
        SubscriptionDAL.get_by_telegram_id(user["id"]),
        PromoDAL.get_active_for_user(user["id"]),
        ChannelDAL.get_channels_with_plans(),
        RepairDAL.list_by_user(user["id"]),
        ServiceOrderDAL.get_paid_by_user(user["id"]),
        roles.get_role(user["id"], fresh=True),
    )

    subscription = None
    if data and data[0].end_date >= subscription_now():
        sub, plan, _ = data
        channel = await ChannelDAL.get_by_id(plan.channel_id)
        in_channel = await _in_channel(user["id"], channel.channel_id, bool(fresh)) if channel else None
        seconds_left = (sub.end_date - subscription_now()).total_seconds()
        subscription = {
            "plan": plan.name,
            "end_date": sub.end_date.strftime("%d.%m.%Y"),
            "days_left": max(math.ceil(seconds_left / 86400), 0),
            "in_channel": in_channel,
            # Постоянную ссылку не отдаём в Mini App: её можно сохранить и переслать.
            # Временная одноразовая ссылка создаётся отдельным авторизованным endpoint.
            "invite_link": None,
            "channel": channel.name if channel else None,
        }

    # Каналы и тарифы (subscribed: в этом канале у пользователя уже есть подписка, покупка её продлит)
    subscribed_channel_id = data[1].channel_id if subscription and data else None
    channels = []
    for channel, plans in channel_rows:
        if not channel.is_active or not plans:
            continue
        channels.append({
            "name": channel.name,
            "subscribed": channel.id == subscribed_channel_id,
            "tariffs": [
                {"id": p.id, "name": p.name, "price": p.price, "days": p.duration_days,
                 "final_price": apply_discount(promo, p.price) if promo else p.price}
                for p in plans
            ],
        })

    warranties = await AdminStatsDAL.warranties_for([r.id for r in repair_rows])
    repairs = [
        {"warranty": _msk(warranties[r.id], "%d.%m.%Y") if r.id in warranties else None, "id": r.id, "model": r.model, "city": r.city, "status": r.status, "status_title": repair_status.title(r.status),
         "progress": repair_status.progress(r.status), "price": r.price, "track_out": r.track_out,
         "updated": _msk(r.updated_at, "%d.%m.%Y %H:%M")}
        for r in repair_rows
    ]
    purchases = [
        {"service": svc.name, "amount": o.amount, "date": _msk(o.paid_at, "%d.%m.%Y") if o.paid_at else ""}
        for o, svc in paid_orders
    ]
    return {
        "admin": {"role": role, "perms": roles.perms_of(role)} if role else None,
        "promo": {"code": promo.code, "text": describe(promo)} if promo else None,
        "user": {"first_name": user.get("first_name", "")},
        "repairs": repairs,
        "purchases": purchases,
        "subscription": subscription,
        "channels": channels,
        "bot_username": bot_username,
        "payment_methods": [
            name for name, on in [
                ("💳 Банковская карта (перевод и скриншот)", config.payment.manual_payment_enabled),
                ("💰 ЮKassa", config.payment.youkassa_enabled),
                ("💎 CryptoBot (криптовалюта)", config.payment.cryptobot_enabled),
                ("⭐️ Звёзды Telegram (подписки)", config.payment.stars_enabled),
            ] if on
        ],
    }


class PromoRequest(BaseModel):
    code: str = Field(min_length=2, max_length=40)


@router.post("/api/app/promo")
async def apply_promo(req: PromoRequest, x_init_data: str = Header(default="")):
    user = _auth(x_init_data)
    if blocked(user["id"]):
        raise HTTPException(status_code=429, detail="Слишком много неверных попыток. Попробуйте через час")
    ok, reason, promo = await PromoDAL.activate(user["id"], req.code)
    if not ok:
        register_fail(user["id"])
        raise HTTPException(status_code=400, detail=reason)
    return {"ok": True, "code": promo.code, "text": describe(promo)}


class RepairRequest(BaseModel):
    city: str = Field(min_length=2, max_length=80)
    model: str = Field(min_length=2, max_length=100)
    problem: str = Field(min_length=3, max_length=1000)
    contact: str = Field(default="", max_length=100)

    @field_validator("city", "model", "problem", "contact", mode="before")
    @classmethod
    def strip_fields(cls, value):
        return value.strip() if isinstance(value, str) else value


# Повтор идентичной заявки в период кулдауна возвращает сохранённый результат,
# в том числе если ответ потерялся. Только память процесса, без миграций БД.
_repair_results: dict[int, tuple[float, str, dict]] = {}
_repair_inflight: set[int] = set()


@router.post("/api/app/repair")
async def repair_request(req: RepairRequest, x_init_data: str = Header(default="")):
    user = _auth(x_init_data)
    uid = user["id"]
    now = time.time()
    fingerprint = hashlib.sha256(req.model_dump_json().encode()).hexdigest()
    previous = _repair_results.get(uid)
    if previous and now - previous[0] < REQUEST_COOLDOWN and previous[1] == fingerprint:
        return previous[2]
    if uid in _repair_inflight or now - _last_request.get(uid, 0) < REQUEST_COOLDOWN:
        raise HTTPException(status_code=429, detail="Подождите минуту перед следующей заявкой")
    if not bot:
        raise HTTPException(status_code=503, detail="Бот временно недоступен. Попробуйте позже")
    _prune(_last_request)
    _prune(_repair_results, REQUEST_COOLDOWN, ts=lambda v: v[0])
    _last_request[uid] = now
    _repair_inflight.add(uid)
    try:
        admins = await staff_ids("repairs")
        r = await RepairDAL.create(user, req.city, req.model, req.problem, req.contact)
        # Запись уже зафиксирована. Не удаляем её из-за недоставленного сообщения.
        result = {"ok": True, "id": r.id, "warning": "Заявка сохранена. Доставка уведомления пока не подтверждена."}
        _repair_results[uid] = (time.time(), fingerprint, result)
        sent = await _notify_repair(r, user, admins)
        if sent:
            result = {"ok": True, "id": r.id}
            _repair_results[uid] = (time.time(), fingerprint, result)
        return result
    finally:
        _repair_inflight.discard(uid)


async def _notify_repair(r, user, admins) -> int:
    username = f"@{user['username']}" if user.get("username") else "нет username"
    text = (
        f"🔧 <b>Новая заявка на ремонт #{r.id}</b> (отправка СДЭК)\n\n"
        f"👤 {html.escape(user.get('first_name', ''))} ({html.escape(username)}), "
        f"<a href=\"tg://user?id={user['id']}\">написать</a>\n"
        f"🏙 Город: {html.escape(r.city)}\n📱 Модель: <b>{html.escape(r.model)}</b>\n"
        f"🛠 Проблема: {html.escape(r.problem)}\n"
        + (f"📞 Контакт: {html.escape(r.contact)}\n" if r.contact else "")
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Открыть заявку", callback_data=f"rep:view:{r.id}")]])
    sent = 0
    for admin_id in admins:
        try:
            await bot.send_message(admin_id, text, parse_mode="HTML", reply_markup=markup)
            sent += 1
        except Exception as e:
            logger.error(f"Не удалось отправить заявку админу {admin_id}: {e}")
    if not sent:
        logger.warning("Заявка #%s сохранена, уведомление сотрудникам не доставлено", r.id)
    return sent


# ---------------- Услуги ----------------
_last_svc_request: dict[tuple[int, int], float] = {}


@router.get("/api/app/services")
async def app_services(x_init_data: str = Header(default="")):
    _auth(x_init_data)
    return [
        {"id": s.id, "name": s.name, "description": s.description or "", "price": s.price}
        for s in await ServiceDAL.get_active()
    ]


@router.post("/api/app/services/{service_id}/request")
async def request_service_access(service_id: int, x_init_data: str = Header(default="")):
    user = _auth(x_init_data)
    if not bot:
        raise HTTPException(status_code=503, detail="Бот временно недоступен. Попробуйте позже")
    service = await ServiceDAL.get_by_id(service_id)
    if not service or not service.is_active:
        raise HTTPException(status_code=404, detail="Услуга недоступна")

    key = (user["id"], service_id)
    if time.time() - _last_svc_request.get(key, 0) < 60:
        raise HTTPException(status_code=429, detail="Запрос уже отправлен, подождите минуту")
    _prune(_last_svc_request)
    _last_svc_request[key] = time.time()

    try:
        sent = await notify_admins_access_request(bot, user, service)
    except Exception:
        _last_svc_request.pop(key, None)
        raise
    if not sent:
        _last_svc_request.pop(key, None)
        raise HTTPException(status_code=500, detail="Не удалось отправить запрос, попробуйте позже")
    return {"ok": True}


# ---------------- Страница временной ссылки ----------------
_NO_CACHE = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
}

_ACCESS_PAGE = """<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="robots" content="noindex">
<meta name="color-scheme" content="dark"><title>MOBION — доступ</title>
<style>
:root{--bg:#08090d;--line:rgba(194,163,255,.13);--text:#f7f6fc;--muted:#a09caf;--violet:#b99aff;--red:#ff7b8a;--field:#0e0d16;--grad:linear-gradient(110deg,#65ff9b 0%,#a6f7c1 28%,#b69aff 58%,#8b66ff 100%)}
*{box-sizing:border-box}
html{background:var(--bg)}
body{margin:0;background:radial-gradient(60% 50% at 15% 0%,rgba(143,109,255,.30),transparent 70%),var(--bg);background-repeat:no-repeat;background-size:100% 360px,auto;color:var(--text);font:15px/1.45 -apple-system,system-ui,"Segoe UI",Roboto,sans-serif;display:flex;min-height:100vh;align-items:center;justify-content:center;padding:16px;-webkit-font-smoothing:antialiased}
.box{background:linear-gradient(145deg,rgba(27,25,40,.94),rgba(15,15,23,.96));border:1px solid var(--line);border-radius:22px;padding:22px;max-width:420px;width:100%;box-shadow:0 12px 38px rgba(0,0,0,.42)}
h1{margin:0 0 4px;font-size:21px;font-weight:800;letter-spacing:-.02em}.m{color:var(--muted);font-size:14px}
.btn{display:block;width:100%;border:0;border-radius:16px;padding:15px;font:800 15px/1.25 inherit;background:var(--grad);color:#101014;cursor:pointer;text-align:center;text-decoration:none;margin-top:14px}
.btn:active{transform:scale(.975)}.btn:disabled{opacity:.5}
.f{background:var(--field);border:1px solid var(--line);border-radius:14px;padding:11px 12px;margin-top:10px;display:flex;justify-content:space-between;align-items:center;gap:8px;word-break:break-all}
.f small{display:block;color:var(--muted)}.f button{flex:none;background:none;border:1px solid var(--line);color:var(--violet);border-radius:10px;padding:8px 12px;cursor:pointer;font:inherit;font-size:13px}
.e{color:var(--red)}
</style></head><body><div class="box">__BODY__</div>__SCRIPT__</body></html>"""


def _page(body: str, script: str = "", status: int = 200) -> HTMLResponse:
    # Access links may contain credentials. The page must not execute injected JS.
    headers = dict(_NO_CACHE)
    inline_code = script.removeprefix("<script>").removesuffix("</script>") if script else ""
    script_hash = (" 'sha256-" + base64.b64encode(hashlib.sha256(inline_code.encode()).digest()).decode() + "'") if script else ""
    headers["Content-Security-Policy"] = (
        "default-src 'none'; base-uri 'none'; object-src 'none'; "
        "script-src 'self'" + script_hash + "; style-src 'unsafe-inline'; connect-src 'self'; "
        "form-action 'none'; img-src data:"
    )
    return HTMLResponse(_ACCESS_PAGE.replace("__BODY__", body).replace("__SCRIPT__", script),
                        status_code=status, headers=headers)


def _link_error() -> HTMLResponse:
    return _page('<h1 class="e">Ссылка недействительна</h1><p class="m">Срок действия истёк, '
                 'лимит открытий исчерпан или ссылка отозвана. Запросите новую у администратора.</p>', status=410)


@router.get("/access/{token}")
async def access_page(token: str):
    if not 16 <= len(token) <= 128:
        return _link_error()
    # Страница ничего секретного не показывает и счётчик не трогает —
    # так предпросмотр ссылки в Telegram не «сжигает» доступ.
    found = await AccessLinkDAL.get_by_token(token)
    if not found or not AccessLinkDAL.is_valid(*found):
        return _link_error()
    link, service = found
    left = int((link.expires_at - utcnow()).total_seconds() // 60)
    left_text = f"{left // 60} ч {left % 60} мин" if left >= 60 else f"{max(left, 1)} мин"
    body = (
        f'<h1>{html.escape(service.name)}</h1>'
        f'<p class="m">Ссылка действует ещё {left_text}</p>'
        '<button class="btn" id="show">🔓 Показать доступ</button><div id="out"></div>'
    )
    script = """<script>
const out=document.getElementById('out');
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function field(label,val){return '<div class="f"><span><small>'+label+'</small>'+esc(val)+'</span><button data-v="'+esc(val)+'">Копировать</button></div>'}
document.getElementById('show').onclick=async()=>{
  const b=document.getElementById('show');b.disabled=true;
  try{
    const r=await fetch(location.pathname+'/reveal',{method:'POST'});
    const d=await r.json().catch(()=>({}));
    if(!r.ok){out.innerHTML='<p class="e">'+esc(d.detail||'Ошибка')+'</p>';return}
    b.remove();let h='';
    if(d.login)h+=field('Логин',d.login);
    if(d.password)h+=field('Пароль',d.password);
    if(d.url&&/^https?:/i.test(d.url))h+='<a class="btn" href="'+esc(d.url)+'" target="_blank" rel="noopener noreferrer">Перейти в сервис</a>';
    out.innerHTML=h||'<p class="m">Доступ открыт, обратитесь к администратору за деталями.</p>';
    out.querySelectorAll('button[data-v]').forEach(x=>x.onclick=async()=>{
      const t=x.textContent;
      try{await navigator.clipboard.writeText(x.dataset.v);x.textContent='Скопировано'}
      catch(e){const r=document.createRange();r.selectNodeContents(x.previousElementSibling);const g=getSelection();g.removeAllRanges();g.addRange(r);x.textContent='Выделено — скопируйте'}
      setTimeout(()=>x.textContent=t,2000);
    });
  }catch(e){out.innerHTML='<p class="e">Ошибка сети</p>';b.disabled=false}
};
</script>"""
    return _page(body, script)


@router.post("/access/{token}/reveal")
async def access_reveal(token: str):
    if not 16 <= len(token) <= 128:
        return JSONResponse({"detail": "Ссылка недействительна"}, status_code=410, headers=_NO_CACHE)
    found = await AccessLinkDAL.get_by_token(token)
    if not found or not AccessLinkDAL.is_valid(*found):
        return JSONResponse({"detail": "Ссылка недействительна или истекла"}, status_code=410, headers=_NO_CACHE)
    link, service = found
    # Сначала расшифровываем: если ключ шифрования не подходит, открытие ссылки не списываем
    try:
        login = decrypt(service.login_enc)
        password = decrypt(service.password_enc)
    except Exception:
        logger.exception("Не удалось расшифровать доступ услуги %s", service.id)
        login = password = ""
    if (service.login_enc and not login) or (service.password_enc and not password):
        return JSONResponse({"detail": "Не удалось открыть доступ. Сообщите администратору, ссылка не потрачена"},
                            status_code=503, headers=_NO_CACHE)
    if not await AccessLinkDAL.register_use(link.id):
        return JSONResponse({"detail": "Лимит открытий исчерпан"}, status_code=410, headers=_NO_CACHE)
    return JSONResponse(
        {"login": login, "password": password, "url": service.access_url or ""},
        headers=_NO_CACHE,
    )
