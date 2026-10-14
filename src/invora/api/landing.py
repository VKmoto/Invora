"""Лендинг: статика, отдаваемая самим API.

Почему статика, а не отдельное приложение: машина разработки не тянет сборку
Next.js, а один деплой вместо двух дешевле и проще. Страница здесь — это
описание сервиса, тарифы и кнопка «Подключить»; документация API и так
отдаётся FastAPI на `/docs`.

Подстановка значений сделана простой заменой плейсхолдеров, без шаблонизатора:
страница одна, а лишняя зависимость на машине с 8 ГБ свободного диска ни к чему.
Ключевое требование — **не остаётся ни одного неподставленного плейсхолдера**;
это проверяется тестом, иначе на странице оказался бы текст вида `{{ bot_url }}`.
"""

from __future__ import annotations

import html
import logging
from html import escape
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from invora.core.config import Settings

logger = logging.getLogger(__name__)

DEFAULT_NOTE = (
    "Первым подключившимся — пакет «Старт» в подарок: 500 счетов. "
    "Просим взамен одно: сказать, что не работает."
)

#: Плейсхолдеры, которые обязаны быть подставлены все до одного.
PLACEHOLDERS = (
    "{{ bot_url }}",
    "{{ bot_attrs }}",
    "{{ beta_note }}",
    "{{ free_invoices }}",
    "{{ price_per_invoice }}",
    "{{ packages }}",
    "{{ networks }}",
)


def static_dir() -> Path:
    """Каталог статики внутри пакета."""
    return Path(__file__).resolve().parent.parent / "static"


def render_packages() -> str:
    """Карточки пакетов из каталога тарифов.

    Цены берутся из того же места, откуда их берёт биллинг. Вписанные руками
    числа на витрине расходятся с реальностью молча — и человек узнаёт
    о расхождении уже при оплате.
    """
    from invora.core.tariffs import PACKAGES, format_amount

    cards = []
    for package in PACKAGES:
        stars = (
            f'<span class="package-alt">или {package.stars} ⭐</span>'
            if package.stars
            else ""
        )
        cards.append(
            '<li class="package">'
            f'<p class="package-name">{escape(package.title)}</p>'
            f'<p class="package-size">{package.invoices} счетов</p>'
            f'<p class="package-price">{escape(format_amount(package.price_minor))} '
            f"USDT {stars}</p>"
            f'<p class="package-note">'
            f"{escape(format_amount(package.per_invoice_minor))} USDT за счёт</p>"
            "</li>"
        )
    return "\n".join(cards)


def render_networks(settings: Settings) -> str:
    """Строки таблицы сетей с честными состояниями.

    Состояние «включена» означает, что сеть настроена в этом экземпляре
    сервиса, а не что мы её «поддерживаем» вообще. Разница существенная:
    обещать поддержку сети, которая у нас выключена, значит обещать чужую
    работу.
    """
    rows = [
        ("Tron", "USDT (TRC20)", True, "проверена живыми платежами"),
        (
            "BSC",
            "USDT (BEP20)",
            bool(settings.bsc_rpc_urls),
            "код готов, живых платежей не проводили",
        ),
        (
            "TON",
            "USDT (jetton)",
            bool(settings.ton_api_url),
            "код готов, живых платежей не проводили",
        ),
        (
            "Solana",
            "USDT, USDC (SPL)",
            bool(settings.solana_rpc_urls),
            "код готов, живых платежей не проводили",
        ),
    ]
    lines = []
    for network, asset, enabled, note in rows:
        if enabled:
            lines.append(
                f"<tr><th>{escape(network)}</th><td>{escape(asset)}</td>"
                f'<td class="ok">включена <span class="muted">— {escape(note)}</span></td></tr>'
            )
        else:
            lines.append(
                f"<tr><th>{escape(network)}</th><td>{escape(asset)}</td>"
                f'<td class="off">выключена <span class="muted">— {escape(note)}</span></td></tr>'
            )
    lines.append(
        "<tr><th>Telegram</th><td>Stars</td>"
        '<td class="off">не проводим <span class="muted">— звёзды принимает ваш бот, '
        "а мы их учитываем</span></td></tr>"
    )
    return "\n".join(lines)


def render_landing(template: str, settings: Settings) -> str:
    """Подставить значения в шаблон лендинга."""
    from invora.core.tariffs import FREE_INVOICES_PER_MONTH, format_amount
    from invora.core.tariffs import PRICE_PER_INVOICE_MINOR

    username = settings.telegram_bot_username.strip().lstrip("@")
    if username:
        bot_url = f"https://t.me/{escape(username, quote=True)}"
        bot_attrs = ' target="_blank" rel="noopener"'
    else:
        # Имя бота не задано — выдумывать ссылку нельзя, ведём к документации.
        bot_url = "/docs"
        bot_attrs = ""

    note = settings.landing_note.strip() or DEFAULT_NOTE

    rendered = template
    for placeholder, value in (
        ("{{ bot_url }}", bot_url),
        ("{{ bot_attrs }}", bot_attrs),
        ("{{ beta_note }}", html.escape(note, quote=False)),
        ("{{ free_invoices }}", str(FREE_INVOICES_PER_MONTH)),
        ("{{ price_per_invoice }}", html.escape(format_amount(PRICE_PER_INVOICE_MINOR))),
        ("{{ packages }}", render_packages()),
        ("{{ networks }}", render_networks(settings)),
    ):
        rendered = rendered.replace(placeholder, value)
    return rendered


def register_landing(app: FastAPI) -> bool:
    """Подключить лендинг и статику. Возвращает False, если файлов нет."""
    directory = static_dir()
    index = directory / "index.html"
    if not index.is_file():
        logger.warning("лендинг не подключён: нет файла %s", index)
        return False

    app.mount("/static", StaticFiles(directory=directory), name="static")

    @app.get("/", include_in_schema=False, response_class=HTMLResponse)
    async def landing() -> HTMLResponse:
        from invora.core.config import get_settings

        template = index.read_text(encoding="utf-8")
        return HTMLResponse(render_landing(template, get_settings()))

    return True
