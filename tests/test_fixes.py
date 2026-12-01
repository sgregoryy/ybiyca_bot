"""Регрессионные тесты исправлений (аудит 2026-10-30).

Тесты не требуют Telegram, ЮKassa, Postgres и установленных aiogram/SQLAlchemy: внешние библиотеки и DAL
подменяются заглушками внутри теста. Это проверка логики обработчиков, а не интеграционный тест с реальными сервисами.
Запуск:  python -m unittest tests.test_fixes -v
(переменная TEST_ROOT позволяет прогнать те же тесты на другой копии проекта).
"""
import asyncio
import importlib.util
import logging
import os
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(os.environ.get("TEST_ROOT") or Path(__file__).resolve().parents[1])


def stub(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    return mod


def load(name, rel, stubs):
    with mock.patch.dict(sys.modules, stubs):
        spec = importlib.util.spec_from_file_location(name, ROOT / rel)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


class _Generic:
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, *a, **k):
        pass


# ---------------------------------------------------------------- БД: commit для DML
class DatabaseCommitTests(unittest.TestCase):
    def setUp(self):
        stubs = {
            "sqlalchemy": stub("sqlalchemy", select=lambda *a: None, Row=_Generic, text=lambda s: s),
            "sqlalchemy.ext": stub("sqlalchemy.ext"),
            "sqlalchemy.ext.asyncio": stub(
                "sqlalchemy.ext.asyncio", create_async_engine=_Generic, AsyncEngine=_Generic,
                AsyncSession=_Generic, async_sessionmaker=_Generic),
            "sqlalchemy.ext.declarative": stub("sqlalchemy.ext.declarative", declarative_base=lambda: object),
            "src": stub("src"),
            "src.config": stub("src.config", config=NS(db=NS(url="x"), debug=False)),
        }
        self.mod = load("db_under_test", "src/db/database.py", stubs)
        self.log = []
        log = self.log

        class Res:
            def scalar(s): return 7
            def first(s): return ("row",)
            def all(s): return [("a",), ("b",)]

        class Sess:
            async def __aenter__(s): return s
            async def __aexit__(s, *a): log.append("close")
            async def execute(s, q): log.append("exec"); return Res()
            async def commit(s): log.append("commit")

        self.db = self.mod.Database.__new__(self.mod.Database)
        self.db.session = lambda: Sess()

    def test_write_is_committed(self):
        write = NS(is_dml=True)
        self.assertEqual(asyncio.run(self.db.fetchval(write)), 7)
        self.assertEqual(self.log, ["exec", "commit", "close"])
        self.log.clear()
        self.assertEqual(asyncio.run(self.db.fetchrow(write)), ("row",))
        self.assertIn("commit", self.log)
        self.log.clear()
        self.assertEqual(len(asyncio.run(self.db.fetch(write))), 2)
        self.assertIn("commit", self.log)

    def test_select_is_not_committed(self):
        read = NS(is_dml=False)
        asyncio.run(self.db.fetchval(read))
        asyncio.run(self.db.fetchrow(read))
        asyncio.run(self.db.fetch(read))
        self.assertNotIn("commit", self.log)


# ---------------------------------------------------------------- crypto: молчаливая потеря ключа
class CryptoTests(unittest.TestCase):
    def test_wrong_key_is_logged_and_returns_empty(self):
        from cryptography.fernet import Fernet
        crypto = load("crypto_under_test", "src/utils/crypto.py", {
            "src": stub("src"), "src.config": stub("src.config", config=NS(telegram=NS(token="123:abc")))})
        with mock.patch.dict(os.environ, {"ACCESS_SECRET_KEY": Fernet.generate_key().decode()}):
            token = crypto.encrypt("secret")
        with mock.patch.dict(os.environ, {"ACCESS_SECRET_KEY": Fernet.generate_key().decode()}):
            with self.assertLogs(crypto.logger, level=logging.ERROR):
                self.assertEqual(crypto.decrypt(token), "")


# ---------------------------------------------------------------- кэш статуса блокировки
class StatusCacheTests(unittest.TestCase):
    def build(self, user):
        self.calls = 0
        outer = self

        class UserDAL:
            db = NS(execute=None)

            @staticmethod
            async def get_by_telegram_id(tg_id):
                outer.calls += 1
                return outer.user

        self.user = user

        class Res:
            def scalar_one_or_none(s): return 1

        async def execute(q):
            return Res()

        UserDAL.db = NS(execute=execute)
        stubs = {
            "sqlalchemy": stub("sqlalchemy", update=lambda *a: NS(
                where=lambda *a: NS(values=lambda **k: NS(returning=lambda *a: None))), select=lambda *a: None),
            "src": stub("src"), "src.db": stub("src.db"), "src.db.DALS": stub("src.db.DALS"),
            "src.db.DALS.user": stub("src.db.DALS.user", UserDAL=UserDAL),
            "src.db.models": stub("src.db.models", User=type("User", (), {"id": 1, "user_id": 1})),
        }
        self.mod = load("access_under_test", "src/utils/access_control.py", stubs)

    def test_repeated_calls_hit_db_once(self):
        self.build(NS(is_blocked=False, blocked_until=None, muted_until=None))
        for _ in range(5):
            self.assertEqual(asyncio.run(self.mod.status(1)), (False, False))
        self.assertEqual(self.calls, 1)

    def test_expiry_is_evaluated_on_every_call_not_cached(self):
        from datetime import timedelta
        self.build(NS(is_blocked=True, blocked_until=None, muted_until=None))
        self.assertEqual(asyncio.run(self.mod.status(1))[0], True)
        # срок блокировки истёк, а запись всё ещё в кэше: статус обязан измениться без обращения к БД
        self.user.blocked_until = self.mod.utc_now() - timedelta(seconds=1)
        self.assertEqual(asyncio.run(self.mod.status(1))[0], False)
        self.assertEqual(self.calls, 1)

    def test_block_and_unblock_take_effect_immediately(self):
        user = NS(is_blocked=False, blocked_until=None, muted_until=None)
        self.build(user)
        self.assertEqual(asyncio.run(self.mod.status(1)), (False, False))
        user.is_blocked = True  # как будто админ заблокировал в БД
        asyncio.run(self.mod.set_block(1, None, "test"))  # сбрасывает кэш
        self.assertEqual(asyncio.run(self.mod.status(1))[0], True)
        self.assertEqual(self.calls, 2)


# ---------------------------------------------------------------- платежи
class FakePayments:
    """Минимальная in-memory замена PaymentDAL."""

    def __init__(self, payments=None):
        self.items = {p.id: p for p in (payments or [])}
        self.by_ext = {}
        self.next_id = 100
        self.revert_calls = []
        self.create_calls = 0

    async def get_by_id(self, pid):
        return self.items.get(pid)

    async def get_by_external_id(self, eid):
        await asyncio.sleep(0.01)
        return self.by_ext.get(eid)

    async def create_payment(self, **kw):
        await asyncio.sleep(0.01)
        self.create_calls += 1
        self.next_id += 1
        p = NS(id=self.next_id, amount=kw["amount"], status=kw.get("status", "pending"))
        self.items[p.id] = p
        if kw.get("external_id"):
            self.by_ext[kw["external_id"]] = p
        return p

    async def approve_payment(self, pid):
        p = self.items.get(pid)
        if not p or p.status == "approved":
            return None
        p.status = "approved"
        return p, NS(id=1, user_id=555), NS(id=2, name="plan"), NS(id=1, symbol="₽"), NS(id=1, name="m")

    async def revert_approval(self, pid):
        self.revert_calls.append(pid)
        self.items[pid].status = "pending"
        return True

    async def update_payment(self, **kw):
        return None


class FakeSubs:
    def __init__(self, fail=False):
        self.calls = 0
        self.fail = fail

    async def create_subscription(self, user_id, plan_id, *a, **k):
        await asyncio.sleep(0.01)
        self.calls += 1
        if self.fail:
            raise RuntimeError("db down")
        return NS(end_date=datetime(2030, 1, 1)), NS(name="plan")


class FakeBot:
    def __init__(self, *a, **k):
        self.session = NS(close=self._close)

    async def _close(self):
        pass

    async def send_message(self, *a, **k):
        pass


def common_stubs(payments, subs):
    cls = lambda **kw: type("X", (), kw)
    return {
        "src": stub("src"), "src.db": stub("src.db"), "src.db.DALS": stub("src.db.DALS"),
        "src.payments": stub("src.payments"),
        "src.db.models": stub("src.db.models", TariffPlan=object),
        "src.config": stub("src.config", config=NS(
            telegram=NS(token="123:abc"),
            webapp=NS(webhook_base_url="https://example.org"),
            payment=NS(tinkoff_enabled=True, tinkoff_terminal_key="t", tinkoff_secret_key="secret",
                       youkassa_shop_id="s", youkassa_secret_key="k"))),
        "src.db.DALS.payment": stub("src.db.DALS.payment", PaymentDAL=payments),
        "src.db.DALS.subscription": stub("src.db.DALS.subscription", SubscriptionDAL=subs),
        "src.db.DALS.user": stub("src.db.DALS.user", UserDAL=cls(
            get_by_id=staticmethod(lambda i: _coro(NS(id=int(i), user_id=555))))),
        "src.db.DALS.payment_method": stub("src.db.DALS.payment_method", PaymentMethodDAL=cls(
            get_by_code=staticmethod(lambda c: _coro(NS(id=1))))),
        "src.db.DALS.currency": stub("src.db.DALS.currency", CurrencyDAL=cls(
            get_by_code=staticmethod(lambda c: _coro(NS(id=1))))),
        "aiohttp": stub("aiohttp"),
        "fastapi": stub("fastapi", HTTPException=Exception),
        "aiogram": stub("aiogram", Bot=FakeBot),
        "aiogram.types": stub("aiogram.types", CallbackQuery=object, InlineKeyboardButton=object, Message=object),
        "aiogram.utils": stub("aiogram.utils"),
        "aiogram.utils.keyboard": stub("aiogram.utils.keyboard", InlineKeyboardBuilder=object),
        "yookassa": stub("yookassa", Configuration=type("C", (), {}), Payment=type("P", (), {
            "find_one": staticmethod(lambda pid: NS(
                status="succeeded", paid=True, metadata={"user_id": "1", "plan_id": "2"},
                amount=NS(value="100.00")))})),
        "src.payments.service_orders": stub("src.payments.service_orders",
                                            handle_yookassa_notification=lambda n: _coro(None)),
    }


async def _coro(value):
    return value


class TinkoffTests(unittest.TestCase):
    def build(self, fail=False, status="pending"):
        self.payments = FakePayments([NS(id=5, amount=100.0, status=status)])
        self.subs = FakeSubs(fail=fail)
        self.mod = load("tinkoff_under_test", "src/payments/tinkoff.py", common_stubs(self.payments, self.subs))

    def notification(self, status="CONFIRMED", success=True):
        data = {"TerminalKey": "t", "OrderId": "5", "Success": success, "Status": status,
                "PaymentId": 123, "Amount": 10000}
        data["Token"] = self.mod.get_token_verify(data)
        return data

    def run_notification(self, data):
        with mock.patch.object(self.mod, "Bot", FakeBot):
            return asyncio.run(self.mod.process_payment_notification(data))

    def test_confirmed_grants_subscription_once(self):
        self.build()
        self.assertTrue(self.run_notification(self.notification()))
        self.assertTrue(self.run_notification(self.notification()))  # повтор уведомления
        self.assertEqual(self.subs.calls, 1)

    def test_failed_subscription_reverts_approval_so_retry_works(self):
        self.build(fail=True)
        self.assertFalse(self.run_notification(self.notification()))
        self.assertEqual(self.payments.revert_calls, [5])
        self.assertEqual(self.payments.items[5].status, "pending")
        self.subs.fail = False
        self.assertTrue(self.run_notification(self.notification()))  # повтор от Tinkoff выдаёт подписку
        self.assertEqual(self.subs.calls, 2)

    def test_non_confirmed_status_is_acknowledged_without_access(self):
        self.build()
        self.assertTrue(self.run_notification(self.notification(status="AUTHORIZED")))
        self.assertEqual(self.subs.calls, 0)

    def test_bad_signature_rejected(self):
        self.build()
        data = self.notification()
        data["Token"] = "0" * 64
        self.assertFalse(self.run_notification(data))
        self.assertEqual(self.subs.calls, 0)


class YooKassaTests(unittest.TestCase):
    def build(self, fail=False):
        self.payments = FakePayments()
        self.subs = FakeSubs(fail=fail)
        self.mod = load("yoo_under_test", "src/payments/youkassa.py", common_stubs(self.payments, self.subs))
        self.stubs = common_stubs(self.payments, self.subs)

    def notification(self, event="payment.succeeded"):
        return {"event": event, "object": {
            "id": "y1", "status": "succeeded", "paid": True, "amount": {"value": "100.00"},
            "metadata": {"user_id": 1, "plan_id": 2}}}

    def run_many(self, *notifications):
        async def go():
            with mock.patch.dict(sys.modules, self.stubs):
                return await asyncio.gather(*(self.mod.process_payment_notification(n) for n in notifications))
        return asyncio.run(go())

    def test_parallel_duplicate_notifications_grant_once(self):
        self.build()
        results = self.run_many(self.notification(), self.notification())
        self.assertEqual(results, [True, True])
        self.assertEqual(self.subs.calls, 1)
        self.assertEqual(self.payments.create_calls, 1)

    def test_canceled_event_is_acknowledged_without_access(self):
        self.build()
        self.assertEqual(self.run_many(self.notification("payment.canceled")), [True])
        self.assertEqual(self.subs.calls, 0)

    def test_failed_subscription_reverts_approval(self):
        self.build(fail=True)
        self.assertEqual(self.run_many(self.notification()), [False])
        self.assertEqual(len(self.payments.revert_calls), 1)

    def test_return_url_is_absolute(self):
        self.build()
        self.assertEqual(self.mod._return_url(), "https://example.org/payments/youkassa/return")


if __name__ == "__main__":
    unittest.main()
