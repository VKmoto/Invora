"""Состояния диалогов бота."""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class WalletForm(StatesGroup):
    network = State()
    asset = State()
    address = State()


class WebhookForm(StatesGroup):
    url = State()


class UnmatchedForm(StatesGroup):
    invoice = State()
