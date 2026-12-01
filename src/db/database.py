import logging
from typing import Any, Optional, Sequence, Dict, TypeVar, Type
from sqlalchemy import select, Row
from sqlalchemy.ext.asyncio import create_async_engine, AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.ext.declarative import declarative_base

from src.config import config

Base = declarative_base()


logger = logging.getLogger(__name__)


URL_DATABASE = config.db.url


class Database:
    """
    Класс для работы с базой данных через SQLAlchemy.
    """
    
    _engine: AsyncEngine
    session: async_sessionmaker[AsyncSession]
    _database_url: str

    def __init__(self, base_url: str = None):
        """Инициализация соединения с базой данных."""
        if not base_url:
            base_url = URL_DATABASE
            
        self._database_url = base_url
        

        engine = create_async_engine(
            base_url,
            echo=config.debug,
            future=True,
            pool_pre_ping=True,
            pool_recycle=3600,
            pool_size=10,
            max_overflow=20,
        )
        
        self._engine = engine
        

        self.session = async_sessionmaker(engine, expire_on_commit=False)

    def __await__(self):
        """Создание таблиц при инициализации"""
        return self._reset_all_tables().__await__()

    async def _reset_all_tables(self):
        """Создание всех таблиц, описанных в моделях + мягкие ALTER для новых колонок"""
        async with self._engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            # Существующие БД: create_all не добавляет колонки — докидываем вручную
            for stmt in (
                "ALTER TABLE repair_orders ADD COLUMN IF NOT EXISTS payment_method VARCHAR",
                "ALTER TABLE repair_orders ADD COLUMN IF NOT EXISTS payment_status VARCHAR",
                "ALTER TABLE repair_orders ADD COLUMN IF NOT EXISTS payment_external_id VARCHAR",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_blocked BOOLEAN NOT NULL DEFAULT FALSE",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS blocked_until TIMESTAMP NULL",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS block_reason TEXT NULL",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS muted_until TIMESTAMP NULL",
                # Индексы под частые запросы (подписка пользователя, cron, вебхуки по external_id, статусы платежей).
                # Только добавление, IF NOT EXISTS: данные и существующие индексы не затрагиваются.
                "CREATE INDEX IF NOT EXISTS ix_subscriptions_user_active ON subscriptions (user_id, is_active, end_date)",
                "CREATE INDEX IF NOT EXISTS ix_subscriptions_active_end ON subscriptions (is_active, end_date)",
                "CREATE INDEX IF NOT EXISTS ix_payments_status ON payments (status)",
                "CREATE INDEX IF NOT EXISTS ix_payments_user_id ON payments (user_id)",
                "CREATE INDEX IF NOT EXISTS ix_payments_external_id ON payments (external_id)",
                "CREATE INDEX IF NOT EXISTS ix_service_orders_external_id ON service_orders (external_id)",
                "CREATE INDEX IF NOT EXISTS ix_service_orders_tg_user_id ON service_orders (tg_user_id)",
                "CREATE INDEX IF NOT EXISTS ix_tariff_plans_channel_id ON tariff_plans (channel_id)",
            ):
                try:
                    # SAVEPOINT: сбой одной команды не должен отменять остальные в этой же транзакции
                    async with conn.begin_nested():
                        await conn.execute(__import__("sqlalchemy").text(stmt))
                except Exception as e:
                    logger.debug(f"migrate skip: {e}")
        return self

    @staticmethod
    def _is_write(query: Any) -> bool:
        """INSERT/UPDATE/DELETE (в т.ч. с RETURNING) нужно фиксировать, иначе сессия откатит их при закрытии."""
        return bool(getattr(query, "is_dml", False))

    async def fetchval(self, query: Any) -> Any | None:
        """Получить одно значение из первой строки результата запроса."""
        async with self.session() as session:
            res = await session.execute(query)
            try:
                value = res.scalar()
            except (TypeError, IndexError):
                value = None
            if self._is_write(query):
                await session.commit()
            return value

    async def fetchrow(self, query: Any) -> Row[Any] | None:
        """Получить первую строку результата запроса."""
        async with self.session() as session:
            res = await session.execute(query)
            row = res.first()
            if self._is_write(query):
                await session.commit()
            return row

    async def fetch(self, query: Any) -> Sequence[Row[Any]]:
        """Получить все строки результата запроса."""
        async with self.session() as session:
            res = await session.execute(query)
            rows = res.all()
            if self._is_write(query):
                await session.commit()
            return rows

    async def execute(self, query: Any, **kwargs):
        """Выполнить запрос и зафиксировать изменения."""
        async with self.session() as session:
            result = await session.execute(query, **kwargs)
            await session.commit()
            return result


_db_instance = None

def get_db(url: str = None) -> Database:
    """Получить экземпляр базы данных."""
    global _db_instance
    if _db_instance is None:
        _db_instance = Database(base_url=url)
    return _db_instance


async def init_db() -> Database:
    """Инициализировать базу данных и создать таблицы."""
    db = get_db()
    await db._reset_all_tables()
    return db


async def close_db_connection():
    """Закрыть соединение с базой данных."""
    global _db_instance
    if _db_instance is not None:
        await _db_instance._engine.dispose()
        _db_instance = None
        logger.info("Database connection closed")