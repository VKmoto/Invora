"""Регистрация обработчиков бота."""

from __future__ import annotations

from aiogram import Router

from invora.bot.handlers import keys, menu, stats, unmatched, wallets, webhook


def build_router() -> Router:
    """Собрать корневой роутер.

    Порядок важен: `menu` идёт первым, чтобы команды не перехватывались
    обработчиками состояний.
    """
    root = Router(name="invora")
    root.include_router(menu.router)
    root.include_router(wallets.router)
    root.include_router(keys.router)
    root.include_router(webhook.router)
    root.include_router(stats.router)
    root.include_router(unmatched.router)
    return root
