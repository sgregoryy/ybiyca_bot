"""Isolated security/regression tests; safe without DB, Telegram or payment credentials."""
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class SubscriptionClockTests(unittest.TestCase):
    def test_clock_always_moscow_and_naive(self):
        mod = load('clock_test', 'src/utils/subscription_clock.py')
        msk = mod.subscription_now()
        self.assertIsNone(msk.tzinfo)
        utc = datetime.now(timezone.utc).replace(tzinfo=None)
        self.assertLess(abs(((msk - utc) - timedelta(hours=3)).total_seconds()), 3)

    def test_clock_no_process_timezone_dependency(self):
        mod = load('clock_test_2', 'src/utils/subscription_clock.py')
        with patch('time.tzname', ('UTC', 'UTC')):
            self.assertLess(abs((mod.subscription_now() - datetime.now(timezone.utc).replace(tzinfo=None)
                                 - timedelta(hours=3)).total_seconds()), 3)


class AccessRestrictionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        user_dal = types.ModuleType('src.db.DALS.user')
        user_dal.UserDAL = type('FakeUserDAL', (), {})
        models = types.ModuleType('src.db.models')
        models.User = type('FakeUser', (), {})
        with patch.dict(sys.modules, {'src.db.DALS.user': user_dal, 'src.db.models': models}):
            cls.mod = load('access_control_test', 'src/utils/access_control.py')

    def u(self, is_blocked=False, blocked_until=None, muted_until=None):
        return types.SimpleNamespace(is_blocked=is_blocked,
                                     blocked_until=blocked_until, muted_until=muted_until)

    def test_permanent_block(self):
        self.assertTrue(self.mod.blocked(self.u(is_blocked=True)))

    def test_expiring_block(self):
        self.assertTrue(self.mod.blocked(self.u(is_blocked=True,
                                                blocked_until=self.mod.utc_now() + timedelta(days=1))))

    def test_expired_block(self):
        self.assertFalse(self.mod.blocked(self.u(is_blocked=True,
                                                 blocked_until=self.mod.utc_now() - timedelta(days=1))))

    def test_block_requires_flag(self):
        self.assertFalse(self.mod.blocked(self.u(is_blocked=False,
                                                 blocked_until=self.mod.utc_now() + timedelta(days=1))))

    def test_mute_ttl(self):
        self.assertTrue(self.mod.muted(self.u(muted_until=self.mod.utc_now() + timedelta(seconds=30))))
        self.assertFalse(self.mod.muted(self.u(muted_until=self.mod.utc_now() - timedelta(seconds=30))))

    def test_null_user_allowed(self):
        self.assertFalse(self.mod.blocked(None))
        self.assertFalse(self.mod.muted(None))


class CryptoQuoteTests(unittest.TestCase):
    def test_env_rate_parsed_and_range_checked(self):
        crypto = types.ModuleType('aiocryptopay')
        crypto.AioCryptoPay = type('FakeCryptoPay', (), {})
        crypto.Networks = types.SimpleNamespace(MAIN_NET='main')
        with patch.dict(sys.modules, {'aiocryptopay': crypto}):
            c = load('config_rate_test', 'src/config.py')
            with patch.dict('os.environ', {'USDT_RUB_RATE': '91.50'}):
                self.assertEqual(c.load_config().payment.usdt_rub_rate, 91.5)
            with patch.dict('os.environ', {'USDT_RUB_RATE': '0'}):
                with self.assertRaises(ValueError):
                    c.load_config()


if __name__ == '__main__':
    unittest.main()
