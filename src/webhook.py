"""Payment webhooks: validate input before invoking any payment processing code.

Crypto Pay signs the raw request body with HMAC-SHA256 using SHA256(api_token)
as the HMAC key (see https://help.send.tg/en/articles/10279948-crypto-pay-api).
YooKassa notifications are authenticated by fetching the payment in the YooKassa
API in src/payments, and Tinkoff notifications by their Token signature.
"""
import hashlib
import hmac
import json
import logging

from fastapi import APIRouter, Request, Response, HTTPException
from fastapi.responses import RedirectResponse

from src.payments.youkassa import process_payment_notification as process_youkassa_notification
from src.payments.tinkoff import process_payment_notification as process_tinkoff_notification
from src.payments.cryptobot import process_crypto_payment as process_cryptobot_notification
from src.config import config

logger = logging.getLogger(__name__)
MAX_WEBHOOK_BODY = 64 * 1024  # Avoid unbounded memory use for public endpoints

yoo_router = APIRouter()
tinkoff_router = APIRouter()
cryptobot_router = APIRouter()


async def _json_body(request: Request) -> tuple[bytes, dict]:
    """Read a small JSON object; never trust payment webhook input."""
    if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/json':
        raise HTTPException(status_code=415, detail='Content-Type must be application/json')
    try:
        size_hint = int(request.headers.get('content-length', '0'))
    except ValueError:
        raise HTTPException(status_code=400, detail='Invalid Content-Length')
    if size_hint > MAX_WEBHOOK_BODY:
        raise HTTPException(status_code=413, detail='Payload too large')
    parts = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_WEBHOOK_BODY:
            raise HTTPException(status_code=413, detail='Payload too large')
        parts.append(chunk)
    raw = b''.join(parts)
    try:
        obj = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail='Invalid JSON')
    if not isinstance(obj, dict):
        raise HTTPException(status_code=400, detail='Expected JSON object')
    return raw, obj


def verify_crypto_signature(raw_body: bytes, received_signature: str, api_token: str) -> bool:
    """Fail closed on missing/malformed Crypto Pay signature or token."""
    if not api_token or not isinstance(received_signature, str) or len(received_signature) != 64:
        return False
    try:
        int(received_signature, 16)
    except ValueError:
        return False
    key = hashlib.sha256(api_token.encode('utf-8')).digest()
    expected = hmac.new(key, raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, received_signature.lower())


@yoo_router.get('/check-yoo')
async def check_yoo():
    return Response(content='YOOKASSA OK')


@yoo_router.get('/return')
async def yoo_return():
    """Страница, на которую ЮKassa возвращает клиента после оплаты: ведём обратно в бота."""
    from src.utils import runtime
    if runtime.bot_username:
        return RedirectResponse(f'https://t.me/{runtime.bot_username}', status_code=302)
    return Response(content='Оплата принята. Вернитесь в Telegram.', media_type='text/plain; charset=utf-8')


@yoo_router.post('/yoo-notification')
async def yoo_notify(req: Request):
    _, notification = await _json_body(req)
    # Only the *verified* status retrieved from YooKassa API may trigger fulfillment.
    try:
        result = await process_youkassa_notification(notification)
    except Exception:
        logger.exception('YooKassa webhook processing error')
        raise HTTPException(status_code=500, detail='Payment processing failed')
    if not result:
        raise HTTPException(status_code=500, detail='Payment processing failed')
    return Response(content='OK')


@tinkoff_router.get('/check-tinkoff')
async def check_tinkoff():
    return Response(content='Tinkoff OK')


@tinkoff_router.post('/tinkoff-notification')
async def tinkoff_notify(req: Request):
    _, notification = await _json_body(req)
    try:
        result = await process_tinkoff_notification(notification)
    except Exception:
        logger.exception('Tinkoff webhook processing error')
        raise HTTPException(status_code=500, detail='Payment processing failed')
    if not result:
        raise HTTPException(status_code=400, detail='Notification not accepted')
    return Response(content='OK')


@cryptobot_router.get('/check-cryptobot')
async def check_cryptobot():
    return Response(content='Cryptobot OK')


@cryptobot_router.post('/cryptobot-notification')
async def cryptobot_notify(req: Request):
    raw, notification = await _json_body(req)
    signature = req.headers.get('crypto-pay-api-signature', '')
    if not verify_crypto_signature(raw, signature, config.payment.cryptobot_token or ''):
        logger.warning('Rejected Crypto Pay webhook with invalid signature')
        raise HTTPException(status_code=403, detail='Invalid webhook signature')
    if notification.get('update_type') != 'invoice_paid':
        return Response(content='OK')  # valid but unrelated event
    try:
        result = await process_cryptobot_notification(notification)
    except Exception:
        logger.exception('Crypto Pay webhook processing error')
        raise HTTPException(status_code=500, detail='Payment processing failed')
    if not result:
        raise HTTPException(status_code=500, detail='Payment processing failed')
    return Response(content='OK')
