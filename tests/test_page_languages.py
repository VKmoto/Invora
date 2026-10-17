"""Два языка страниц: русский и английский, переключение тумблером.

Проверяется три вещи, и третья — главная:

1. `?lang=en` отдаёт английский файл, без параметра — русский;
2. если английского файла нет, страница всё равно открывается (русская);
3. **перевод не разъезжается с оригиналом**: у пары файлов одинаковый набор
   CSS-классов, одинаковые плейсхолдеры и ни одной кириллической буквы
   в английском. Разъезд ловится здесь, а не глазами через месяц: страницы
   живут отдельными файлами, и правку легко внести только в одну из них.
"""

from __future__ import annotations

import pathlib
import re

import pytest

from invora.api.landing import localized_page, request_language, static_dir

CLEAN = re.compile(r"\{\{\s*\w+\s*\}\}")
CLASSES = re.compile(r'class="([^"]+)"')
CYRILLIC = re.compile("[а-яА-ЯёЁ]")


def pages() -> list[pathlib.Path]:
    return sorted(static_dir().glob("*.html"))


def pairs() -> list[tuple[pathlib.Path, pathlib.Path]]:
    """Пары «русский файл — английский файл», которые существуют."""
    result = []
    for path in pages():
        if path.name.endswith(".en.html"):
            continue
        english = path.with_suffix(".en.html")
        if english.is_file():
            result.append((path, english))
    return result


def read(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8")


class TestLanguageChoice:
    def test_english_file_when_asked(self) -> None:
        index = static_dir() / "index.html"
        chosen = localized_page(index, "en")
        if (static_dir() / "index.en.html").is_file():
            assert chosen.name == "index.en.html"
        else:
            pytest.skip("английской версии ещё нет")

    def test_russian_by_default(self) -> None:
        index = static_dir() / "index.html"
        assert localized_page(index, "ru") == index

    def test_missing_translation_falls_back(self) -> None:
        """Нет перевода — страница обязана открыться, а не отдать 404."""
        missing = static_dir() / "нет-такого-файла.html"
        assert localized_page(missing, "en") == missing

    def test_language_from_query(self) -> None:
        from types import SimpleNamespace

        def request(query: str):  # noqa: ANN202
            params = dict(item.split("=") for item in query.split("&") if item)
            return SimpleNamespace(query_params=params)

        assert request_language(request("lang=en")) == "en"
        assert request_language(request("lang=ru")) == "ru"
        assert request_language(request("")) == "ru"
        assert request_language(None) == "ru"


class TestRenderedPages:
    """Проверка ПОСЛЕ подстановки: в английской странице не должно остаться
    русских кусков, которые рождает Python (пакеты, таблица сетей).

    Именно этот случай прозевали: файл переведён, а `{{ packages }}` и
    `{{ networks }}` приходили из кода на русском, и английская страница
    показывала «500 счетов ... за счёт».
    """

    def test_english_render_has_no_cyrillic(self) -> None:
        from types import SimpleNamespace

        from invora.api.landing import render_page
        from invora.core.config import Settings

        for name in ("index", "api", "manual"):
            ru_path = static_dir() / f"{name}.html"
            en_path = static_dir() / f"{name}.en.html"
            if not en_path.is_file():
                continue
            request = SimpleNamespace(
                query_params={"lang": "en"},
                url=SimpleNamespace(scheme="https", netloc="invora.example"),
                headers={},
                base_url="https://invora.example/",
            )
            rendered = render_page(
                read(en_path), Settings(secret_key=""), request  # type: ignore[arg-type]
            )
            leftover = CYRILLIC.findall(rendered)
            assert not leftover, (
                f"{en_path.name}: после подстановки осталась кириллица "
                f"({len(leftover)} букв) — значит часть текста рождается в Python"
            )
    def test_there_is_at_least_one_pair(self) -> None:
        assert pairs(), "ни одной английской версии страницы нет"

    def test_same_classes(self) -> None:
        for ru, en in pairs():
            assert set(CLASSES.findall(read(ru))) == set(CLASSES.findall(read(en))), (
                f"{en.name}: набор CSS-классов разошёлся с {ru.name} — "
                "перевод должен пользоваться теми же классами"
            )

    def test_same_placeholders(self) -> None:
        for ru, en in pairs():
            assert set(CLEAN.findall(read(ru))) == set(CLEAN.findall(read(en))), (
                f"{en.name}: плейсхолдеры разошлись с {ru.name} — "
                "Python подставляет их по имени, забытый даст пустоту на странице"
            )

    def test_no_cyrillic_in_english(self) -> None:
        for _, en in pairs():
            leftover = CYRILLIC.findall(read(en))
            assert not leftover, f"{en.name}: осталась кириллица ({len(leftover)} букв)"
