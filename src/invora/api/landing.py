"""Лендинг: статика, отдаваемая самим API.

Почему статика, а не отдельное приложение: машина разработки не тянет сборку
Next.js, а один деплой вместо двух дешевле и проще. Страниц две: описание
сервиса на `/` и руководство по API на `/docs`. Машинная схема живёт
на `/openapi.json`, песочница Swagger — на `/swagger`: у документации
и у схемы разные читатели, и держать их в одном адресе неудобно обоим.

Подстановка значений сделана простой заменой плейсхолдеров, без шаблонизатора:
страница одна, а лишняя зависимость на машине с 8 ГБ свободного диска ни к чему.
Ключевое требование — **не остаётся ни одного неподставленного плейсхолдера**;
это проверяется тестом, иначе на странице оказался бы текст вида `{{ bot_url }}`.
"""

from __future__ import annotations

import html
import logging
from decimal import Decimal
from html import escape
from pathlib import Path

from fastapi import FastAPI, Request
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
    "{{ package_rows }}",
    "{{ networks }}",
    "{{ api_base }}",
)


def static_dir() -> Path:
    """Каталог статики внутри пакета."""
    return Path(__file__).resolve().parent.parent / "static"


def render_packages(price: Decimal | None = None) -> str:
    """Карточки пакетов из каталога тарифов.

    Цены берутся из того же места, откуда их берёт биллинг. Вписанные руками
    числа на витрине расходятся с реальностью молча — и человек узнаёт
    о расхождении уже при оплате.
    """
    from invora.core.tariffs import format_price, packages
    from invora.i18n import package_title, t

    cards = []
    for package in packages(price):
        stars = (
            f'<span class="package-alt">'
            f'{escape(t("landing.pkg_stars", stars=package.stars))}</span>'
            if package.stars
            else ""
        )
        cards.append(
            '<li class="package">'
            f'<p class="package-name">'
            f"{escape(package_title(package.id, package.title))}</p>"
            f'<p class="package-size">'
            f'{escape(t("landing.pkg_size", invoices=package.invoices))}</p>'
            f'<p class="package-price">{escape(format_price(package.price_minor))} '
            f"USDT {stars}</p>"
            f'<p class="package-note">'
            f'{escape(t("landing.pkg_per_invoice", price=format_price(package.per_invoice_minor)))}</p>'
            "</li>"
        )
    return "\n".join(cards)


def render_package_rows(price: Decimal | None = None) -> str:
    """Строки таблицы пакетов для учебника.

    Таблица в учебнике — то место, где расхождение цен заметнее всего: её
    читают как справочник, а не как рекламу. Поэтому строки собираются из того
    же каталога, что показывает бот, а не переписываются руками: скидки в нём
    считаются от цены за счёт, и любая правка цены обязана дойти сюда сама.
    """
    from invora.core.tariffs import format_price, packages
    from invora.i18n import package_title

    rows = []
    for package in packages(price):
        invoices = f"{package.invoices:,}".replace(",", " ")
        stars = f"{package.stars} ⭐" if package.stars else "—"
        rows.append(
            f"<tr><th>{escape(package_title(package.id, package.title))}</th>"
            f"<td>{invoices}</td>"
            f"<td>{escape(format_price(package.price_minor))} USDT</td>"
            f"<td>{stars}</td>"
            f"<td>{escape(format_price(package.per_invoice_minor))} USDT</td></tr>"
        )
    return "\n      ".join(rows)


def render_networks(settings: Settings) -> str:
    """Строки таблицы сетей: все четыре включены, с честной подписью.

    ПОЧЕМУ БОЛЬШЕ НЕ СМОТРИМ В НАСТРОЙКИ. Раньше «включена» означало «сеть
    настроена в этом экземпляре»: если в сборке не задан RPC, строка
    становилась «выключенной». На публичной странице это читается как «сеть
    не работает» — хотя речь шла о переменной окружения конкретного деплоя.
    Так и вышло: витрина показывала BSC, TON и Solana выключенными, хотя
    сервис читает все четыре.

    Правда о настройках конкретного экземпляра — в пульте (раздел «Сети»):
    там видно, какие из них действительно включены. Витрина говорит о
    продукте, а не о переменных окружения.

    Честность при этом сохранена и перенесена туда, где ей место — в
    подпись: Tron проверен живыми платежами, остальные пока только кодом.

    `settings` остаётся в подписи ради совместимости вызова; параметр
    намеренно не используется.
    """
    from invora.i18n import t

    rows = [
        ("Tron", "USDT (TRC20)", "landing.net_live"),
        ("BSC", "USDT (BEP20)", "landing.net_ready"),
        ("TON", "USDT (jetton)", "landing.net_ready"),
        ("Solana", "USDT, USDC (SPL)", "landing.net_ready"),
    ]
    lines = []
    for network, asset, note_key in rows:
        lines.append(
            f"<tr><th>{escape(network)}</th><td>{escape(asset)}</td>"
            f'<td class="ok">{escape(t("landing.net_enabled"))} '
            f'<span class="muted">— {escape(t(note_key))}</span></td></tr>'
        )
    lines.append(
        "<tr><th>Telegram</th><td>Stars</td>"
        f'<td class="off">{escape(t("landing.net_stars_off"))} '
        f'<span class="muted">— {escape(t("landing.net_stars_note"))}</span></td></tr>'
    )
    return "\n".join(lines)


def api_base_url(settings: Settings, request: Request | None = None) -> str:
    """Адрес сервиса для примеров в документации.

    ЗАЧЕМ. Пример запроса с выдуманным доменом скопировать некуда, а с
    локальным (`http://127.0.0.1:8000`) — вредно: человек вставит его
    в свой бот и будет искать, почему не работает. Поэтому берём адрес,
    по которому пришёл сам запрос, — он всегда настоящий. Явная настройка
    `public_base_url` имеет приоритет: API могут проксировать через другой
    домен, и тогда правильнее он.
    """
    configured = settings.public_base_url.strip().rstrip("/")
    local = ("127.0.0.1", "localhost", "0.0.0.0")
    if configured and not any(marker in configured for marker in local):
        return escape(configured)
    if request is not None:
        return escape(str(request.base_url).rstrip("/"))
    return "https://ваш-домен"


def render_page(
    template: str, settings: Settings, request: Request | None = None
) -> str:
    """Подставить значения в страницу: лендинг или документация API.

    ЯЗЫК РЕНДЕРА. Часть текста страницы рождается здесь — карточки пакетов,
    таблица сетей, — и берётся из каталога сообщений. Поэтому весь рендер идёт
    внутри `language(...)`: без этого английская вёрстка показывала бы русские
    «счетов» и «за счёт», потому что эти строки приходят не из файла страницы,
    а из кода. Язык определяется один раз, по адресу запроса.
    """
    from invora.i18n import language

    with language(request_language(request)):
        return _render_page(template, settings, request)


def _render_page(
    template: str, settings: Settings, request: Request | None = None
) -> str:
    from invora.i18n import t

    from invora.core.tariffs import (
        FREE_INVOICES_PER_MONTH,
        format_price,
        price_per_invoice_minor,
    )

    username = settings.telegram_bot_username.strip().lstrip("@")
    if username:
        bot_url = f"https://t.me/{escape(username, quote=True)}"
        bot_attrs = ' target="_blank" rel="noopener"'
    else:
        # Имя бота не задано — выдумывать ссылку нельзя, ведём к документации.
        bot_url = "/docs"
        bot_attrs = ""

    note = settings.landing_note.strip() or t("landing.beta")

    rendered = template
    for placeholder, value in (
        ("{{ bot_url }}", bot_url),
        ("{{ bot_attrs }}", bot_attrs),
        ("{{ beta_note }}", html.escape(note, quote=False)),
        ("{{ free_invoices }}", str(FREE_INVOICES_PER_MONTH)),
        ("{{ price_per_invoice }}", html.escape(
            format_price(price_per_invoice_minor(settings.price_per_invoice))
        )),
        ("{{ packages }}", render_packages(settings.price_per_invoice)),
        ("{{ package_rows }}", render_package_rows(settings.price_per_invoice)),
        ("{{ networks }}", render_networks(settings)),
        ("{{ api_base }}", api_base_url(settings, request)),
    ):
        rendered = rendered.replace(placeholder, value)
    return rendered


def render_landing(template: str, settings: Settings) -> str:
    """Подставить значения в шаблон лендинга (совместимая обёртка)."""
    return render_page(template, settings)


def localized_page(path: Path, language: str) -> Path:
    """Файл страницы для нужного языка.

    ДВА ВАРИАНТА ОДНОЙ СТРАНИЦЫ, а не подстановка строк на лету. Перевод
    лежит рядом отдельным файлом (`index.en.html`), потому что страницы —
    это разметка с текстом, а не набор ключей: машинная подстановка сделала бы
    шаблон нечитаемым, а перевод — хрупким. Если английского файла нет,
    отдаём русский: страница обязана открыться в любом случае.
    """
    if language != "en":
        return path
    candidate = path.with_suffix(".en.html")
    return candidate if candidate.is_file() else path


def request_language(request: Request | None) -> str:
    """Язык страницы из адреса: `?lang=en`. По умолчанию русский."""
    if request is None:
        return "ru"
    return "en" if request.query_params.get("lang") == "en" else "ru"


def register_landing(app: FastAPI) -> bool:
    """Подключить страницы: лендинг, документацию API, учебник и статику.

    Возвращает False, если главной страницы нет: приложение обязано
    подниматься и без страниц — они не часть обработки платежей.
    """
    directory = static_dir()
    index = directory / "index.html"
    if not index.is_file():
        logger.warning("лендинг не подключён: нет файла %s", index)
        return False

    app.mount("/static", StaticFiles(directory=directory), name="static")

    def page(path: Path):
        async def handler(request: Request) -> HTMLResponse:
            from invora.core.config import get_settings

            source = localized_page(path, request_language(request))
            return HTMLResponse(
                render_page(source.read_text(encoding="utf-8"), get_settings(), request)
            )

        return handler

    # У документации и у схемы разные читатели, поэтому Swagger живёт
    # на /swagger, а руководство — на /docs. Учебник — третья страница:
    # он объясняет устройство, а не порядок вызовов.
    for route, path in (
        ("/", index),
        ("/docs", directory / "api.html"),
        ("/manual", directory / "manual.html"),
    ):
        if not path.is_file():
            logger.warning("страница %s не подключена: нет файла %s", route, path)
            continue
        app.add_api_route(
            route, page(path), include_in_schema=False, response_class=HTMLResponse
        )
    return True
