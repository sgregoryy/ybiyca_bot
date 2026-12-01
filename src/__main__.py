import asyncio
import logging
import platform
import signal
import uvicorn
import aiocron
from aiogram import Bot, Dispatcher
from aiogram.types import MenuButtonWebApp, WebAppInfo
from aiogram.fsm.storage.memory import MemoryStorage
from aiohttp import web
from starlette.middleware.gzip import GZipMiddleware
from fastapi import FastAPI, HTTPException

from src.db.DALS.currency import CurrencyDAL
from src.db.DALS.payment_method import PaymentMethodDAL
from src.db.DALS.channel import ChannelDAL
from src.config import config
from src.db.database import init_db, close_db_connection
from src.db.DALS.tariff import TariffDAL
from src.handlers import start, subscription, payment, admin, admin_tariff, admin_channel, services, admin_services, admin_repairs
from src.handlers import admin_staff, admin_broadcast, promo_user
from src.payments import stars, cryptobot, tinkoff, youkassa
from src.utils import join_request
from src.utils.cron_func import check_expired_subscriptions, check_subscriptions_ending_soon, check_warranty_ending
from src.filters.admin import AdminFilter
from src.filters.sub import SubscriptionFilter
from src.utils.logging import setup_logging
from src.webhook import yoo_router, tinkoff_router, cryptobot_router
from src.webapp import api as webapp_api
from src.webapp import admin_api as webapp_admin_api
from src.utils import runtime
from src.utils.restrictions_middleware import RestrictionMiddleware
from src.utils.access_control import blocked as is_user_blocked, status as restriction_status



logger = logging.getLogger(__name__)

async def init_payment_methods():
    """Инициализация методов оплаты"""
    from src.db.DALS.currency import CurrencyDAL
    from src.db.DALS.payment_method import PaymentMethodDAL
    
    logger.info("Инициализация методов оплаты и валют...")
    

    default_currencies = [
        {"code": "RUB", "name": "Российский рубль", "symbol": "₽", "requires_manual_confirmation": True}
    ]
    

    for currency_data in default_currencies:
        try:
            currency = await CurrencyDAL.get_by_code(currency_data["code"])
            if not currency:
                currency = await CurrencyDAL.create_currency(
                    code=currency_data["code"],
                    name=currency_data["name"],
                    symbol=currency_data["symbol"],
                    requires_manual_confirmation=currency_data["requires_manual_confirmation"]
                )
                logger.info(f"Валюта {currency_data['code']} создана")
            else:
                logger.info(f"Валюта {currency_data['code']} уже существует")
        except Exception as e:
            logger.error(f"Ошибка при создании валюты {currency_data['code']}: {e}")
    
    # Получаем валюту RUB (будет по умолчанию для большинства методов)
    rub_currency = await CurrencyDAL.get_by_code("RUB")
    if not rub_currency:
        logger.error("Не удалось получить валюту RUB")
        return
    
    # Дополнительно создаем валюту STARS, если включена оплата звездами
    stars_currency = None
    if config.payment.stars_enabled:
        try:
            stars_currency = await CurrencyDAL.get_by_code("STARS")
            if not stars_currency:
                stars_currency = await CurrencyDAL.create_currency(
                    code="STARS",
                    name="Telegram Stars",
                    symbol="⭐",
                    requires_manual_confirmation=False
                )
                logger.info("Валюта STARS создана")
            else:
                logger.info("Валюта STARS уже существует")
        except Exception as e:
            logger.error(f"Ошибка при создании валюты STARS: {e}")
    
    # Ручной платеж (карта)
    if config.payment.manual_payment_enabled:
        try:
            manual_method = await PaymentMethodDAL.get_by_code("manual")
            if not manual_method:
                await PaymentMethodDAL.create_method(
                    name="Банковская карта (вручную)",
                    code="manual",
                    default_currency_id=rub_currency.id,
                    price_modifier=0,
                    fixed_fee=0
                )
                logger.info("Метод оплаты 'manual' создан")
            else:
                logger.info("Метод оплаты 'manual' уже существует")
        except Exception as e:
            logger.error(f"Ошибка при создании метода оплаты 'manual': {e}")
    
    # ЮKassa
    if config.payment.youkassa_enabled:
        try:
            youkassa_method = await PaymentMethodDAL.get_by_code("youkassa")
            if not youkassa_method:
                await PaymentMethodDAL.create_method(
                    name="Банковская карта (ЮKassa)",
                    code="youkassa",
                    default_currency_id=rub_currency.id,
                    price_modifier=0,
                    fixed_fee=0
                )
                logger.info("Метод оплаты 'youkassa' создан")
            else:
                logger.info("Метод оплаты 'youkassa' уже существует")
        except Exception as e:
            logger.error(f"Ошибка при создании метода оплаты 'youkassa': {e}")
    
    # Tinkoff
    if config.payment.tinkoff_enabled:
        try:
            tinkoff_method = await PaymentMethodDAL.get_by_code("tinkoff")
            if not tinkoff_method:
                await PaymentMethodDAL.create_method(
                    name="Банковская карта (Tinkoff)",
                    code="tinkoff",
                    default_currency_id=rub_currency.id,
                    price_modifier=0,
                    fixed_fee=0
                )
                logger.info("Метод оплаты 'tinkoff' создан")
            else:
                logger.info("Метод оплаты 'tinkoff' уже существует")
        except Exception as e:
            logger.error(f"Ошибка при создании метода оплаты 'tinkoff': {e}")
    
    # Звезды Telegram
    if config.payment.stars_enabled and stars_currency:
        try:
            stars_method = await PaymentMethodDAL.get_by_code("stars")
            if not stars_method:
                await PaymentMethodDAL.create_method(
                    name="Звезды Telegram",
                    code="stars",
                    default_currency_id=stars_currency.id,
                    price_modifier=0,
                    fixed_fee=0
                )
                logger.info("Метод оплаты 'stars' создан")
            else:
                logger.info("Метод оплаты 'stars' уже существует")
        except Exception as e:
            logger.error(f"Ошибка при создании метода оплаты 'stars': {e}")
    
    # CryptoBot
    if config.payment.cryptobot_enabled:
        try:
            usdt_currency = await CurrencyDAL.get_by_code("USDT")
            crypto_currency_id = usdt_currency.id if usdt_currency else rub_currency.id
            
            crypto_method = await PaymentMethodDAL.get_by_code("cryptobot")
            if not crypto_method:
                await PaymentMethodDAL.create_method(
                    name="Криптовалюта",
                    code="cryptobot",
                    default_currency_id=crypto_currency_id,
                    price_modifier=0,
                    fixed_fee=0
                )
                logger.info("Метод оплаты 'cryptobot' создан")
            else:
                logger.info("Метод оплаты 'cryptobot' уже существует")
        except Exception as e:
            logger.error(f"Ошибка при создании метода оплаты 'cryptobot': {e}")
    
    logger.info("Методы оплаты инициализированы")

def is_webapp_enabled() -> bool:
    """Мини-апп работает только по HTTPS (требование Telegram)"""
    return config.webapp.webhook_base_url.startswith("https://")


def is_web_service_needed() -> bool:
    """Проверяет, нужен ли веб-сервис на основе конфигурации"""
    return any([
        is_webapp_enabled(),
        config.payment.youkassa_enabled,
        config.payment.tinkoff_enabled,
        config.payment.cryptobot_enabled,
    ])


async def create_fastapi_app() -> FastAPI:
    """Создание FastAPI приложения"""
    app = FastAPI(
        title="Subscription Bot API",
        description="API for Telegram subscription bot",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    # Mini App открывается в мобильном WebView: сжатие заметно ускоряет загрузку страницы, admin.js и JSON
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.scope["path"].startswith("/access/"):
            response.headers["X-Frame-Options"] = "DENY"
        # User, admin and access-token pages must not be stored in proxy caches.
        if request.scope["path"].startswith(("/app", "/api/", "/access/", "/payments/")):
            response.headers["Cache-Control"] = "no-store"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        return response

    if config.payment.youkassa_enabled:
        app.include_router(yoo_router, prefix="/payments/youkassa", tags=["YouKassa"])
        logger.info("YouKassa платежный роутер подключен")
    
    if config.payment.tinkoff_enabled:
        app.include_router(tinkoff_router, prefix="/payments/tinkoff", tags=["Tinkoff"])
        logger.info("Tinkoff платежный роутер подключен")
    
    if config.payment.cryptobot_enabled:
        app.include_router(cryptobot_router, prefix="/payments/cryptobot", tags=["CryptoBot"])
        logger.info("CryptoBot платежный роутер подключен")

    @app.middleware("http")
    async def deny_blocked_miniapp(request, call_next):
        from fastapi.responses import JSONResponse
        path = request.url.path
        if path.startswith(("/api/app/", "/api/admin/")):
            raw = request.headers.get("x-init-data", "")
            try:
                user = webapp_api._auth(raw)  # HMAC verified; ID from client body is not trusted
            except HTTPException as exc:
                return JSONResponse({"detail": exc.detail}, status_code=exc.status_code,
                                    headers={"Cache-Control": "no-store"})
            if user["id"] not in config.telegram.admin_ids:
                try:
                    is_blocked, _ = await restriction_status(user["id"])
                except Exception:
                    logger.exception("Could not check restriction before Mini App request")
                    return JSONResponse({"detail": "Доступ временно недоступен"}, status_code=503,
                                        headers={"Cache-Control": "no-store"})
                if is_blocked:
                    return JSONResponse({"detail": "Доступ ограничен"}, status_code=403,
                                        headers={"Cache-Control": "no-store"})
        return await call_next(request)

    if is_webapp_enabled():
        app.include_router(webapp_api.router, tags=["MiniApp"])
        app.include_router(webapp_admin_api.router)
        logger.info("Мини-апп подключен: /app")

    @app.get("/health")
    async def health_check():
        return {"status": "ok"}
        
    return app


async def init_channels():
    logger.info(f"{config.channels.multi_channel_mode} {config.channels.content_channel_id}")
    if not config.channels.multi_channel_mode and config.channels.content_channel_id:
        content_channel = await ChannelDAL.get_by_telegram_id(config.channels.content_channel_id)
        
        if not content_channel:
            await ChannelDAL.create_channel(
                name=config.channels.content_channel_name,
                channel_id=config.channels.content_channel_id,
                invite_link=config.channels.content_channel_link
            )
            logger.info(f"Контент-канал '{config.channels.content_channel_name}' инициализирован для моно-канального режима")
    
    logger.info("Каналы инициализированы")


async def init_tariff_plans():
    """Инициализация тарифных планов"""
    default_plans = [
        {"name": "1 месяц", "code": "1_month", "price": 999, "duration_days": 30, "display_order": 1},
        {"name": "3 месяца", "code": "3_months", "price": 2900, "duration_days": 90, "display_order": 2},
        {"name": "6 месяцев", "code": "6_months", "price": 5500, "duration_days": 180, "display_order": 3},
        {"name": "1 год", "code": "1_year", "price": 7000, "duration_days": 365, "display_order": 4},
    ]
    
    if config.channels.multi_channel_mode:
        channels = await ChannelDAL.get_active_channels()
        if channels:
            default_channel_id = channels[0].id
            await TariffDAL.initialize_default_plans(default_plans, default_channel_id)
    else:
        await TariffDAL.initialize_default_plans(default_plans, default_channel_id=config.channels.content_channel_id)
    
    logger.info("Тарифные планы инициализированы")


async def on_startup(bot: Bot):
    """Действия при запуске бота"""
    logger.info("Инициализация базы данных...")
    await init_db()
    
    logger.info("Инициализация каналов...")
    await init_channels()
    
    logger.info("Инициализация тарифных планов...")
    await init_tariff_plans()
    
    logger.info("Инициализация методов оплаты...")
    await init_payment_methods()

    runtime.bot = bot
    runtime.bot_username = (await bot.get_me()).username
    webapp_api.bot = bot
    webapp_api.bot_username = runtime.bot_username

    if is_webapp_enabled():
        base = config.webapp.webhook_base_url.rstrip("/")
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="MOBION", web_app=WebAppInfo(url=f"{base}/app"))
        )
        logger.info(f"Кнопка меню мини-аппа установлена: {base}/app")
    
    # Проверка просроченных сразу после запуска, без ожидания следующего часа.
    await check_expired_subscriptions(bot)
    # Настройка cron-задач
    aiocron.crontab('5 * * * *', func=lambda: check_expired_subscriptions(bot), start=True)
    # Одно задание: внутри считаются реальные дни до конца (1 и 3), без дублей и «3 дня при 1».
    aiocron.crontab('57 14 * * *', func=lambda: check_subscriptions_ending_soon(bot), start=True)
    aiocron.crontab('30 3 * * *', func=lambda: check_warranty_ending(bot), start=True)
    
    logger.info("Cron-задачи настроены")
    logger.info("Бот успешно запущен!")


async def on_shutdown(bot: Bot):
    """Действия при остановке бота"""
    logger.info("Закрытие соединений с базой данных...")
    await close_db_connection()
    
    logger.info("Бот остановлен")


async def start_polling(bot: Bot, dp: Dispatcher):
    """Запуск бота в режиме long polling"""
    logger.info("Запуск бота в режиме long polling...")
    await dp.start_polling(bot)


async def start_bot_with_web_service(bot: Bot, dp: Dispatcher):
    """Запуск бота в режиме long polling с отдельным веб-сервисом"""
    fastapi_app = await create_fastapi_app()
    
    bot_task = asyncio.create_task(start_polling(bot, dp))
    
    web_config = uvicorn.Config(
        app=fastapi_app,
        host=config.webapp.host,
        port=config.webapp.port,
        log_level="debug" if config.debug else "info"
    )
    web_server = uvicorn.Server(web_config)
    web_task = asyncio.create_task(web_server.serve())
    
    logger.info(f"Запуск бота в режиме long polling с отдельным веб-сервисом на {config.webapp.host}:{config.webapp.port}...")
    
    try:
        done, pending = await asyncio.wait(
            [bot_task, web_task],
            return_when=asyncio.FIRST_COMPLETED
        )
        
        for task in pending:
            task.cancel()
            
        await asyncio.gather(*pending, return_exceptions=True)
        
    except asyncio.CancelledError:
        bot_task.cancel()
        web_task.cancel()
        await asyncio.gather(bot_task, web_task, return_exceptions=True)


async def main():
    """Точка входа в приложение"""

    bot = Bot(token=config.telegram.token)
    storage = MemoryStorage()
    dp = Dispatcher(storage=storage)
    setup_logging()
    
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    

    if config.telegram.require_subscription:
        dp.message.filter(SubscriptionFilter())
        dp.callback_query.filter(SubscriptionFilter())
    

    dp.message.outer_middleware(RestrictionMiddleware())
    dp.callback_query.outer_middleware(RestrictionMiddleware())

    dp.include_router(start.router)
    dp.include_router(promo_user.router)
    dp.include_router(subscription.router)
    dp.include_router(payment.router)
    dp.include_router(services.router)
    dp.include_router(join_request.router)
    

    if config.payment.stars_enabled:
        dp.include_router(stars.router)
    

    admin_router = admin.router
    dp.include_router(admin_router)
    dp.include_router(admin_staff.router)
    dp.include_router(admin_broadcast.router)
    dp.include_router(admin_services.router)
    dp.include_router(admin_repairs.router)
    

    if config.admin.manage_tariffs_enabled:
        dp.include_router(admin_tariff.router)
    
    if config.admin.manage_channels_enabled and config.channels.multi_channel_mode:
        dp.include_router(admin_channel.router)
    

    loop = asyncio.get_running_loop()
    
    stop_event = asyncio.Event()
    
    def signal_handler(signum):
        logger.info(f"Получен сигнал {signum.name}, завершение работы...")
        if not stop_event.is_set():
            stop_event.set()
    

    if platform.system() != "Windows":
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(
                sig, lambda sig=sig: signal_handler(sig)
            )
    
    try:
        if is_web_service_needed():
            await start_bot_with_web_service(bot, dp)
        else:
            await start_polling(bot, dp)
            
    except Exception as e:
        logger.error(f"Необработанное исключение: {e}")
    finally:
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Бот был остановлен вручную")
    except Exception as e:
        logger.error(f"Необработанное исключение: {e}")