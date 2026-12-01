"""Offline regression tests for the 2026-11-28 audit (no live integrations)."""
import asyncio
import ast
import hashlib
import html
import logging
import math
import re
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Dict, Optional, Tuple
from unittest.mock import AsyncMock, patch

from fastapi import Header, HTTPException
from pydantic import BaseModel, Field, ValidationError, field_validator

ROOT = Path(__file__).resolve().parents[1]


def definitions(path, names, ns):
    """Load selected real definitions; use doubles only for external dependencies."""
    tree = ast.parse((ROOT / path).read_text())
    nodes = [n for n in tree.body if getattr(n, 'name', None) in names]
    for node in nodes:
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
            node.decorator_list = []
    exec(compile(ast.Module(body=nodes, type_ignores=[]), path, 'exec'), ns)
    return ns


class InviteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from datetime import datetime, timedelta
        self.channel = NS(channel_id=-100123, id=1, is_active=True)
        self.bot = NS(create_chat_invite_link=AsyncMock(return_value=NS(invite_link='https://t.me/+test')),
                      get_chat_member=AsyncMock(return_value=NS(status='member')))
        self.ns = definitions('src/utils/channel_access.py', {'InviteError', 'create_personal_invite', '_create_invite', 'check_user_channel_subscription'}, {
            'Bot': object, 'Channel': object, 'Tuple': Tuple, 'time': time, 'logger': logging.getLogger(__name__),
            'status': AsyncMock(return_value=(False, False)), 'SubscriptionDAL': NS(get_by_telegram_id=AsyncMock(return_value=(NS(end_date=datetime.now()+timedelta(days=1)), NS(channel_id=1), None))),
            'ChannelDAL': NS(get_by_id=AsyncMock(return_value=self.channel)), 'subscription_now': datetime.now,
            'INVITE_TTL': 600, 'INVITE_COOLDOWN': 20, '_last_invite': {}, '_invite_inflight': set()})

    async def test_valid_bot_api_parameters_and_cooldown(self):
        link, _ = await self.ns['create_personal_invite'](self.bot, 123)
        self.assertEqual(link, 'https://t.me/+test')
        kwargs = self.bot.create_chat_invite_link.call_args.kwargs
        self.assertTrue(kwargs['creates_join_request']); self.assertNotIn('member_limit', kwargs)
        self.assertTrue(kwargs['name'].startswith('u123-'))
        self.assertLessEqual(abs(kwargs['expire_date'] - int(time.time()) - 600), 1)
        with self.assertRaises(self.ns['InviteError']): await self.ns['create_personal_invite'](self.bot, 123)

    async def test_parallel_invites_create_only_one_link(self):
        gate = asyncio.Event()
        async def delayed(**kw):
            await gate.wait(); return NS(invite_link='test')
        self.bot.create_chat_invite_link.side_effect = delayed
        task = asyncio.create_task(self.ns['create_personal_invite'](self.bot, 123))
        await asyncio.sleep(0)
        with self.assertRaises(self.ns['InviteError']): await self.ns['create_personal_invite'](self.bot, 123)
        gate.set(); await task
        self.bot.create_chat_invite_link.assert_awaited_once()

    async def test_restricted_and_network_error(self):
        self.bot.get_chat_member.return_value = NS(status='restricted', is_member=False)
        check = self.ns['check_user_channel_subscription']
        self.assertFalse(await check(self.bot, 123, 1))
        self.bot.get_chat_member.side_effect = RuntimeError('offline')
        with self.assertRaises(RuntimeError): await check(self.bot, 123, 1, strict=True)


class JoinTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = NS(id=99, revoke_chat_invite_link=AsyncMock(), send_message=AsyncMock())
        self.channel = NS(id=1, is_active=True)
        self.subs = AsyncMock(return_value=[(None, NS(channel_id=1), None)])
        self.ns = definitions('src/utils/join_request.py', {'handle_join_request'}, {
            'ChatJoinRequest': object, 'Bot': object, 'logger': logging.getLogger(__name__), 'status': AsyncMock(return_value=(False, False)),
            'ChannelDAL': NS(get_by_telegram_id=AsyncMock(return_value=self.channel)),
            'SubscriptionDAL': NS(get_all_active_by_telegram_id=self.subs), 're': re, 'time': time, 'INVITE_TTL': 600})

    def request(self, uid, owner):
        return NS(from_user=NS(id=uid), chat=NS(id=-100123), approve=AsyncMock(), decline=AsyncMock(),
                  invite_link=NS(name=f'u{owner}-{int(time.time())}', creator=NS(id=99), invite_link='https://t.me/+test'))

    async def test_forwarded_personal_link_declined(self):
        request = self.request(5, 6); await self.ns['handle_join_request'](request, self.bot)
        request.decline.assert_awaited_once(); request.approve.assert_not_awaited(); self.subs.assert_not_awaited()

    async def test_valid_personal_link_approved_and_revoked(self):
        request = self.request(5, 5); await self.ns['handle_join_request'](request, self.bot)
        request.approve.assert_awaited_once(); self.bot.revoke_chat_invite_link.assert_awaited_once()

    async def test_disabled_channel_declined(self):
        self.channel.is_active = False
        request = self.request(5, 5); await self.ns['handle_join_request'](request, self.bot)
        request.decline.assert_awaited_once(); request.approve.assert_not_awaited()


class RepairTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.create = AsyncMock(return_value=NS(id=42))
        self.notify = AsyncMock(return_value=0)
        self.ns = definitions('src/webapp/api.py', {'RepairRequest', 'repair_request', '_prune'}, {
            'BaseModel': BaseModel, 'Field': Field, 'field_validator': field_validator, 'Header': Header, 'HTTPException': HTTPException,
            '_auth': lambda _: {'id': 12}, 'time': time, 'hashlib': hashlib, 'REQUEST_COOLDOWN': 60,
            '_last_request': {}, '_repair_results': {}, '_repair_inflight': set(), 'bot': object(),
            'staff_ids': AsyncMock(return_value=[1]), 'RepairDAL': NS(create=self.create), '_notify_repair': self.notify})
        self.req = self.ns['RepairRequest'](city='  Москва ', model='iPhone', problem='экран')

    async def test_whitespace_invalid(self):
        with self.assertRaises(ValidationError): self.ns['RepairRequest'](city='  ', model='  ', problem='   ')
        self.assertEqual(self.req.city, 'Москва')

    async def test_failed_notification_keeps_order_and_retry_returns_same_id(self):
        request = self.ns['repair_request']
        first = await request(self.req, 'test'); second = await request(self.req, 'test')
        self.assertEqual(first, second); self.assertEqual(first['id'], 42); self.assertIn('warning', first)
        self.create.assert_awaited_once(); self.notify.assert_awaited_once()

    async def test_bot_not_ready_does_not_create(self):
        self.ns['bot'] = None
        with self.assertRaises(HTTPException) as e: await self.ns['repair_request'](self.req, 'test')
        self.assertEqual(e.exception.status_code, 503); self.create.assert_not_awaited()

    async def test_different_request_during_cooldown_rejected(self):
        await self.ns['repair_request'](self.req, 'test')
        other = self.ns['RepairRequest'](city='Москва', model='iPhone', problem='батарея')
        with self.assertRaises(HTTPException) as e: await self.ns['repair_request'](other, 'test')
        self.assertEqual(e.exception.status_code, 429)


class ValidationTests(unittest.TestCase):
    def test_numeric_search_and_csv(self):
        ns = definitions('src/db/DALS/admin_ext.py', {'csv_text','search_number'}, {'Optional': Optional})
        self.assertEqual(ns['search_number']('123', 2**31-1), 123)
        self.assertIsNone(ns['search_number']('9'*100, 2**63-1)); self.assertIsNone(ns['search_number']('²', 2**63-1))
        self.assertIsNone(ns['search_number']('2147483648', 2**31-1))
        for x in ('=1+1', ' +1', '-1', '@SUM(1)', '\t=1'):
            self.assertTrue(ns['csv_text'](x).startswith("'"))
        self.assertEqual(ns['csv_text']('Иван'), 'Иван')

    def test_price_and_grant_models(self):
        ns = definitions('src/webapp/admin_api.py', {'PriceBody','GrantBody'}, {'BaseModel':BaseModel, 'Field':Field, 'Optional':Optional})
        for value in (float('nan'), float('inf'), -1, 10000001):
            with self.assertRaises(ValidationError): ns['PriceBody'](price=value)
        self.assertEqual(ns['PriceBody'](price=123.45).price, 123.45)
        with self.assertRaises(ValidationError): ns['GrantBody'](plan_id=0)


if __name__ == '__main__': unittest.main()
