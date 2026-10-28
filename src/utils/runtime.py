"""Общие объекты, доступные из вебхуков (заполняются в on_startup)."""
from typing import Optional
from aiogram import Bot

bot: Optional[Bot] = None
bot_username: str = ""
