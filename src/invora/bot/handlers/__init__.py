"""Регистрация обработчиков бота."""

from __future__ import annotations

from aiogram import Router

from invora.bot.handlers import (
    admin,
    application,
    backup,
    keys,
    menu,
    payments,
    stats,
    support,
    tariff,
    unmatched,
    wallets,
    webhook,
)


def build_router() -> Router:
    """Собрать корневой роутер.

    Порядок важен. `admin` идёт первым: у него команда `/admin` и свои
    callback-данные, и он не должен перехватываться обработчиками состояний.
    `application` — сразу после: у него свои состояния и префикс кнопок `app:`,
    и он единственный, до кого доходит мерчант без доступа (см. middleware).
    Дальше `menu`, чтобы команды не достались сценариям ввода.
    `payments` — перед `stats`: у поиска счёта своё состояние ввода, и оно
    должно обрабатываться раньше общих сценариев.
    `support` — до `tariff`: ответ владельца приходит reply-сообщением,
    и его нельзя отдавать обработчикам платежей.
    `tariff` идёт последним: у него платёжные события Telegram, и они не
    должны перехватывать обычные сообщения сценариев.
    """
    root = Router(name="invora")
    root.include_router(admin.router)
    root.include_router(application.router)
    root.include_router(backup.router)
    root.include_router(menu.router)
    root.include_router(wallets.router)
    root.include_router(keys.router)
    root.include_router(webhook.router)
    root.include_router(payments.router)
    root.include_router(stats.router)
    root.include_router(unmatched.router)
    root.include_router(support.router)
    root.include_router(tariff.router)
    return root
