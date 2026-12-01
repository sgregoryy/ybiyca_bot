"""Moscow calendar time for legacy naive subscription timestamps.

All subscriptions in this version use Europe/Moscow civil time in naive DB columns.
Legacy rows entered under a server in another timezone require a reviewed migration.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

MOSCOW = ZoneInfo("Europe/Moscow")


def subscription_now() -> datetime:
    return datetime.now(MOSCOW).replace(tzinfo=None)
