"""Isolated regression tests: do not need a Telegram token or payment gateways."""
import hashlib
import hmac
import importlib.util
import json
from pathlib import Path
import sys
import time
import types
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


def load_source(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TelegramAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.auth = load_source('security_auth', 'src/webapp/auth.py')

    def signed(self, user=None, auth_date=None, extra=None):
        params = {
            'auth_date': str(int(time.time()) if auth_date is None else auth_date),
            'user': json.dumps(user if user is not None else {'id': 123, 'first_name': 'Test'}, separators=(',', ':')),
        }
        if extra:
            params.update(extra)
        data = '\n'.join(f'{k}={v}' for k, v in sorted(params.items()))
        key = hmac.new(b'WebAppData', b'123:sample-token', hashlib.sha256).digest()
        digest = hmac.new(key, data.encode(), hashlib.sha256).hexdigest()
        return urlencode({**params, 'hash': digest})

    def test_valid_signature(self):
        self.assertEqual(self.auth.validate_init_data(self.signed(), '123:sample-token')['id'], 123)

    def test_wrong_token(self):
        self.assertIsNone(self.auth.validate_init_data(self.signed(), 'wrong'))

    def test_stale_and_future_sessions(self):
        now = int(time.time())
        self.assertIsNone(self.auth.validate_init_data(self.signed(auth_date=now-3601), '123:sample-token'))
        self.assertIsNone(self.auth.validate_init_data(self.signed(auth_date=now+3600), '123:sample-token'))

    def test_duplicate_hash_rejected(self):
        self.assertIsNone(self.auth.validate_init_data(self.signed() + '&hash=another', '123:sample-token'))

    def test_duplicate_user_rejected(self):
        self.assertIsNone(self.auth.validate_init_data(self.signed() + '&user=%7B%22id%22%3A999%7D', '123:sample-token'))

    def test_invalid_user_and_oversized_data(self):
        self.assertIsNone(self.auth.validate_init_data(self.signed(user={'id': '123'}), '123:sample-token'))
        self.assertIsNone(self.auth.validate_init_data('a' * 8193, '123:sample-token'))


class WebhookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Only import the public HTTP entry points; gateway clients/DB must never be contacted.
        modules = {}
        cfg = types.ModuleType('src.config')
        cfg.config = types.SimpleNamespace(payment=types.SimpleNamespace(cryptobot_token='test-secret'))
        modules['src.config'] = cfg
        cls.called = []
        for name in ('youkassa', 'tinkoff', 'cryptobot'):
            module = types.ModuleType('src.payments.' + name)
            async def process(payload, label=name):
                cls.called.append((label, payload))
                return True
            module.process_payment_notification = process
            module.process_crypto_payment = process
            modules['src.payments.' + name] = module
        with patch.dict(sys.modules, modules):
            cls.webhook = load_source('security_webhook', 'src/webhook.py')
        app = FastAPI()
        app.include_router(cls.webhook.yoo_router)
        app.include_router(cls.webhook.tinkoff_router)
        app.include_router(cls.webhook.cryptobot_router)
        cls.client = TestClient(app)

    def setUp(self):
        self.called.clear()

    def signature(self, body):
        return hmac.new(hashlib.sha256(b'test-secret').digest(), body, hashlib.sha256).hexdigest()

    def test_crypto_signed_webhook_passes(self):
        raw = b'{"update_type":"invoice_paid","payload":{"status":"paid"}}'
        response = self.client.post('/cryptobot-notification', content=raw,
            headers={'content-type': 'application/json', 'crypto-pay-api-signature': self.signature(raw)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.called), 1)

    def test_crypto_unsigned_and_bad_signature_blocked(self):
        raw = b'{"update_type":"invoice_paid"}'
        for sig in ('', '0'*64):
            r = self.client.post('/cryptobot-notification', content=raw,
                headers={'content-type': 'application/json', 'crypto-pay-api-signature': sig})
            self.assertEqual(r.status_code, 403)
        self.assertEqual(self.called, [])

    def test_modified_body_fails_signature(self):
        raw = b'{"update_type":"invoice_paid"}'
        bad = raw.replace(b'paid', b'void')
        self.assertEqual(self.client.post('/cryptobot-notification', content=bad,
            headers={'content-type':'application/json', 'crypto-pay-api-signature':self.signature(raw)}).status_code, 403)

    def test_invalid_types_and_oversized_requests(self):
        for body in (b'not-json', b'[]', b'null'):
            self.assertEqual(self.client.post('/yoo-notification', content=body,
                headers={'content-type':'application/json'}).status_code, 400)
        self.assertEqual(self.client.post('/yoo-notification', content=b'{}',
            headers={'content-type':'text/plain'}).status_code, 415)
        self.assertEqual(self.client.post('/yoo-notification', content=b'{' + b'x'*70000 + b'}',
            headers={'content-type':'application/json'}).status_code, 413)
        self.assertEqual(self.called, [])

    def test_valid_other_gateway_body(self):
        self.assertEqual(self.client.post('/yoo-notification', json={'event':'payment.succeeded'}).status_code, 200)
        self.assertEqual(self.client.post('/tinkoff-notification', json={'Status':'CONFIRMED'}).status_code, 200)
        self.assertEqual(len(self.called), 2)


class ConfigurationSafetyTests(unittest.TestCase):
    def test_database_url_escapes_password(self):
        crypto = types.ModuleType('aiocryptopay')
        crypto.AioCryptoPay = type('FakeCryptoPay', (), {})
        crypto.Networks = types.SimpleNamespace(MAIN_NET='main')
        with patch.dict(sys.modules, {'aiocryptopay': crypto}):
            cfg = load_source('security_config', 'src/config.py')
        connection = cfg.DatabaseConfig(host='localhost', port='5432', user='app',
                                        password='pa@ss:/#?', database='testdb')
        self.assertEqual(connection.url.password, 'pa@ss:/#?')
        rendered = connection.url.render_as_string(hide_password=False)
        self.assertIn('pa%40ss%3A%2F%23%3F', rendered)

    def test_main_app_csp_hash_matches_inline_script(self):
        import ast
        import base64
        import re
        source = (ROOT / 'src/webapp/api.py').read_text()
        funcs = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == '_app_csp']
        ns = {'re': re, 'hashlib': hashlib, 'base64': base64,
              'STATIC_DIR': ROOT / 'src/webapp/static'}
        exec(compile(ast.Module(body=funcs, type_ignores=[]), str(ROOT / 'src/webapp/api.py'), 'exec'), ns)
        csp = ns['_app_csp']()
        self.assertIn('script-src', csp)
        self.assertNotIn("script-src 'self' 'unsafe-inline'", csp)
        inline = re.findall(r'<script>(.*?)</script>', (ROOT / 'src/webapp/static/index.html').read_text(), re.S)
        self.assertEqual(len(inline), 1)
        expected = base64.b64encode(hashlib.sha256(inline[0].encode()).digest()).decode()
        self.assertIn("'sha256-" + expected + "'", csp)



if __name__ == '__main__':
    unittest.main()
