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
    "Сейчас сервис бесплатен: мы набираем первых клиентов и дорабатываем "
    "по обратной связи. Платные тарифы появятся позже, и действующие "
    "подключения останутся бесплатными."
)

#: Плейсхолдеры, которые обязаны быть подставлены все до одного.
PLACEHOLDERS = ("{{ bot_url }}", "{{ bot_attrs }}", "{{ beta_note }}")


def static_dir() -> Path:
    """Каталог статики внутри пакета."""
    return Path(__file__).resolve().parent.parent / "static"


def render_landing(template: str, settings: Settings) -> str:
    """Подставить значения в шаблон лендинга."""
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
