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


class InvoiceForm(StatesGroup):
    """Поиск счёта по номеру, который видит покупатель."""

    search = State()
    #: Сумма для счёта, выставленного вручную: ждём число от мерчанта.
    amount = State()


class AdminForm(StatesGroup):
    """Состояния админ-пульта.

    Своя группа, а не переиспользование мерчантской: владелец сервиса может
    быть одновременно и мерчантом, и одна незакрытая форма не должна
    подменять другую.
    """

    bind_invoice = State()
    search_invoice = State()
    #: Причина отклонения заявки: отказ без неё необъясним, поэтому текст
    #: спрашивается отдельным шагом, а не выводится из нажатия кнопки.
    reject_reason = State()
    #: Добавление запоминаемого адреса: сеть, адрес, подпись.
    vault_network = State()
    vault_address = State()
    vault_label = State()


class SupportForm(StatesGroup):
    """Обращение в поддержку: ждём текст, который уйдёт владельцу сервиса."""

    message = State()
