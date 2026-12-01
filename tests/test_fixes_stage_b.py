"""Регрессионные тесты Этапа Б (2026-11-08): выход из промокода, /start, «Назад» оплаты, Тинькофф (копейки), Stars (сбой выдачи).

Как и tests/test_fixes.py: без Telegram/Postgres/aiogram — внешние модули подменяются заглушками.
Это проверка логики хендлеров, а не интеграционный тест. Запуск: python -m unittest tests.test_fixes_stage_b -v
"""
import ast
import asyncio
import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(os.environ.get("TEST_ROOT") or Path(__file__).resolve().parents[1])


class _M(type):
    def __getattr__(cls, n):
        return D()


class D(metaclass=_M):
    """Всеядная заглушка: любые атрибуты, вызовы и операторы возвращают её же."""
    def __init__(self, *a, **k): pass
    def __getattr__(self, n): return D()
    def __call__(self, *a, **k): return D()
    def __eq__(self, o): return D()
    def __hash__(self): return 1
    def __invert__(self): return D()
    def __and__(self, o): return D()
    def __or__(self, o): return D()
    def __class_getitem__(cls, i): return cls
    def __bool__(self): return True


class Obs:
    def __call__(self, *a, **k): return lambda f: f
    def filter(self, *a, **k): return None
    def outer_middleware(self, *a, **k): return None


class Router:
    def __init__(self, *a, **k):
        self.message = Obs(); self.callback_query = Obs(); self.chat_join_request = Obs()

    def __getattr__(self, n):
        return Obs()


class SkipHandler(Exception):
    pass


def dmod(name):
    m = types.ModuleType(name)
    m.__getattr__ = lambda n: D
    return m


def load(rel, extra=None):
    """Импортирует файл проекта, подменяя все его внешние импорты (кроме указанных в extra)."""
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.module and n.level == 0:
            names.add(n.module)
        elif isinstance(n, ast.Import):
            names.update(a.name for a in n.names)
    stubs = {}
    for name in names:
        parts = name.split(".")
        for i in range(1, len(parts) + 1):
            stubs.setdefault(".".join(parts[:i]), dmod(".".join(parts[:i])))
    stubs["aiogram"].Router = Router
    stubs["aiogram"].F = D()
    stubs["aiogram"].Bot = D
    stubs.setdefault("aiogram.dispatcher.event.bases", dmod("x")).SkipHandler = SkipHandler
    states = types.ModuleType("src.utils.states")
    spec_s = importlib.util.spec_from_file_location("src.utils.states", ROOT / "src/utils/states.py")
    with mock.patch.dict(sys.modules, {"aiogram.fsm.state": types.SimpleNamespace(StatesGroup=object, State=D)}):
        spec_s.loader.exec_module(states := importlib.util.module_from_spec(spec_s)) if False else None
        states = importlib.util.module_from_spec(spec_s)
        spec_s.loader.exec_module(states)
    stubs["src.utils.states"] = states
    stubs.update(extra or {})
    with mock.patch.dict(sys.modules, stubs):
        spec = importlib.util.spec_from_file_location("under_test_" + rel.replace("/", "_"), ROOT / rel)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    return mod


def run(coro):
    return asyncio.run(coro)


class FakeState:
    def __init__(self, data=None):
        self.data = data or {}; self.cleared = 0; self.state = "set"
    async def clear(self): self.cleared += 1; self.state = None; self.data = {}
    async def get_data(self): return dict(self.data)
    async def set_state(self, s): self.state = s
    async def update_data(self, **kw): self.data.update(kw)


class PromoExitTests(unittest.TestCase):
    def setUp(self):
        self.mod = load("src/handlers/promo_user.py")

    def test_menu_button_clears_state_and_skips(self):
        st = FakeState({"plan_id": 5})
        with self.assertRaises(SkipHandler):
            run(self.mod.menu_button_in_promo(NS(text="💼 Тарифы"), st))
        self.assertEqual(st.cleared, 1)

    def test_menu_button_is_not_a_failed_attempt(self):
        fails = []
        self.mod.register_fail = lambda uid: fails.append(uid)
        st = FakeState()
        with self.assertRaises(SkipHandler):
            run(self.mod.menu_button_in_promo(NS(text="🧩 Услуги", from_user=NS(id=1)), st))
        self.assertEqual(fails, [])

    def test_menu_texts_cover_main_keyboard(self):
        texts = set(self.mod.MENU_BUTTON_TEXTS)
        src = (ROOT / "src/keyboards/reply.py").read_text(encoding="utf-8")
        import re
        for t in re.findall(r'KeyboardButton\(text="([^"]+)"\)', src):
            self.assertIn(t, texts)

    def test_back_markup_targets(self):
        self.mod.InlineKeyboardButton = lambda **k: NS(**k)
        self.mod.InlineKeyboardMarkup = lambda **k: NS(**k)
        self.assertEqual(self.mod._back_markup(7).inline_keyboard[0][0].callback_data, "plan:7")
        self.assertEqual(self.mod._back_markup(None).inline_keyboard[0][0].callback_data, "promo:cancel")

    def test_cancel_clears_state(self):
        st = FakeState()
        answered = []
        async def edit_text(t): answered.append(t)
        async def answer(): answered.append("ans")
        cb = NS(message=NS(edit_text=edit_text), answer=answer)
        run(self.mod.cancel_code(cb, st))
        self.assertEqual(st.cleared, 1)
        self.assertIn("ans", answered)

    def test_real_wrong_code_still_counts_and_blocks(self):
        """Защита от перебора сохранена: неверный код по-прежнему регистрирует попытку."""
        fails = []
        self.mod.blocked = lambda uid: False
        self.mod.register_fail = lambda uid: fails.append(uid)
        async def activate(uid, code): return False, "Неверный код", None
        self.mod.PromoDAL = NS(activate=activate)
        replies = []
        async def answer(t, **k): replies.append(t)
        msg = NS(from_user=NS(id=9), answer=answer)
        run(self.mod._apply(msg, FakeState(), "XXX", None))
        self.assertEqual(fails, [9])

    def test_blocked_user_state_cleared(self):
        self.mod.blocked = lambda uid: True
        st = FakeState()
        async def answer(t, **k): pass
        run(self.mod._apply(NS(from_user=NS(id=9), answer=answer), st, "X", None))
        self.assertEqual(st.cleared, 1)


class StartResetTests(unittest.TestCase):
    def test_start_clears_state(self):
        mod = load("src/handlers/start.py")
        async def get_or_create(**k): return NS()
        mod.UserDAL = NS(get_or_create=get_or_create)
        mod.config = NS(telegram=NS(require_subscription=False), webapp=NS(webhook_base_url=""))
        async def noop(*a, **k): pass
        mod.show_main_menu = noop; mod.offer_plan_from_payload = noop
        st = FakeState({"plan_id": 1})
        msg = NS(text="/start", from_user=NS(id=1, username="u", first_name="A", last_name=None))
        run(mod.cmd_start(msg, st))
        self.assertEqual(st.cleared, 1)


class BackToPlanSelectionTests(unittest.TestCase):
    def setUp(self):
        self.mod = load("src/handlers/subscription.py")

    def test_back_returns_to_channel_tariffs(self):
        calls = []
        async def get_by_id(i): return NS(id=i, channel_id=42)
        async def show(cb, c_id=None): calls.append(c_id)
        self.mod.TariffDAL = NS(get_by_id=get_by_id)
        self.mod.show_channel_tariffs = show
        async def answer(): pass
        st = FakeState({"selected_plan_id": 3})
        run(self.mod.back_to_plan_selection(NS(answer=answer), st))
        self.assertEqual(calls, [42])
        self.assertEqual(st.cleared, 1)

    def test_back_without_state_goes_to_channels(self):
        calls = []
        async def back(cb): calls.append("channels")
        self.mod.back_to_channels_list = back
        async def answer(): pass
        run(self.mod.back_to_plan_selection(NS(answer=answer), FakeState()))
        self.assertEqual(calls, ["channels"])

    def test_menu_button_in_email_state_exits(self):
        st = FakeState()
        with self.assertRaises(SkipHandler):
            run(self.mod.menu_button_in_email(NS(text="📺 Подписка"), st))
        self.assertEqual(st.cleared, 1)


class TinkoffAmountTests(unittest.TestCase):
    def _run(self, amount, kopeks):
        mod = load("src/payments/tinkoff.py")
        events = []
        async def verify(d): return True
        mod.verify_notification = verify
        pay = NS(id=1, status="pending", amount=amount)
        async def get_by_id(i): return pay
        async def approve(i):
            events.append("approve"); return (pay, NS(id=1, user_id=5), NS(id=2, name="p"), None, None)
        async def update_payment(**k): pass
        async def revert(i): events.append("revert")
        mod.PaymentDAL = NS(get_by_id=get_by_id, approve_payment=approve, update_payment=update_payment, revert_approval=revert)
        async def create_sub(u, p): return NS(end_date=__import__("datetime").datetime(2026, 12, 1)), NS(name="p")
        mod.SubscriptionDAL = NS(create_subscription=create_sub)
        mod.Bot = lambda token: NS(send_message=(lambda **k: asyncio.sleep(0)), session=NS(close=lambda: asyncio.sleep(0)))
        mod.config = NS(telegram=NS(token="t"))
        data = {"OrderId": "1", "PaymentId": "99", "Status": "CONFIRMED", "Success": True, "Amount": kopeks}
        return run(mod.process_payment_notification(data)), events

    def test_price_with_kopeks_is_accepted(self):
        for amount, kopeks in ((299.9, 29990), (19.99, 1999), (424.15, 42415), (499.0, 49900)):
            ok, ev = self._run(amount, kopeks)
            self.assertTrue(ok, amount); self.assertEqual(ev, ["approve"], amount)

    def test_wrong_amount_still_rejected(self):
        ok, ev = self._run(299.9, 29900)
        self.assertFalse(ok); self.assertEqual(ev, [])


class StarsGrantFailureTests(unittest.TestCase):
    def test_failed_grant_reverts_payment(self):
        mod = load("src/payments/stars.py")
        events = []
        pay = NS(id=11)
        async def by_ext(x): return None
        async def create(**k): return pay
        async def revert(i): events.append(("revert", i))
        mod.PaymentDAL = NS(get_by_external_id=by_ext, create_payment=create, revert_approval=revert)
        async def get_user(i): return NS(id=1)
        mod.UserDAL = NS(get_by_telegram_id=get_user)
        async def plan(i): return NS(id=i, name="p")
        mod.TariffDAL = NS(get_by_id=plan)
        async def cur(c): return NS(id=1, symbol="⭐")
        mod.CurrencyDAL = NS(get_by_code=cur)
        async def meth(c): return NS(id=1)
        mod.PaymentMethodDAL = NS(get_by_code=meth)
        async def boom(u, p): raise RuntimeError("db down")
        mod.SubscriptionDAL = NS(create_subscription=boom)
        said = []
        async def answer(t, **k): said.append(t)
        sp = NS(telegram_payment_charge_id="ch1", invoice_payload="stars:3", currency="XTR", total_amount=50)
        msg = NS(successful_payment=sp, from_user=NS(id=1), answer=answer)
        run(mod.handle_successful_payment(msg))
        self.assertEqual(events, [("revert", 11)])
        self.assertTrue(any("не активировалась" in t for t in said))


if __name__ == "__main__":
    unittest.main()
