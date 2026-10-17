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
    #: Текст сообщения мерчанту. Владелец пишет его сам, а доставка идёт
    #: через бота: второго канала нет, и заводить его ради одного письма
    #: значило бы держать переписку в двух местах.
    write_merchant = State()
    #: Причина отклонения заявки: отказ без неё необъясним, поэтому текст
    #: спрашивается отдельным шагом, а не выводится из нажатия кнопки.
    reject_reason = State()
    #: Добавление запоминаемого адреса: сеть, адрес, подпись.
    vault_network = State()
    vault_address = State()
    vault_label = State()


class ApplicationForm(StatesGroup):
    """Заявка на проверку: три поля, по одному вопросу на поле.

    СВОЯ ГРУППА, а не переиспользование чужих: заявку заполняет человек,
    который ещё не получил доступ, и его диалог не должен пересекаться
    ни с одним сценарием мерчанта или пульта.
    """

    what = State()
    link = State()
    flow = State()


class SupportForm(StatesGroup):
    """Обращение в поддержку: ждём текст, который уйдёт владельцу сервиса."""

    message = State()


def state_name(value: object) -> str:
    """Полное имя состояния строкой: `ApplicationForm:what`.

    АИОГРАМ ХРАНИТ СОСТОЯНИЕ СТРОКОЙ (`FSMContext.get_state`), а проверки
    подсовывают объект `State`. Функция приводит к одному виду: по имени
    группы решается, пускать ли апдейт к форме заявки (см. middleware),
    и от этого зависит, увидит человек экран или отказ.
    """
    name = getattr(value, "state", None)
    if isinstance(name, str):
        return name
    return value if isinstance(value, str) else ""
