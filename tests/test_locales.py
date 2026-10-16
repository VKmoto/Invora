"""Каталоги языков: полнота, отсутствие непереведённого, определение языка.

ЗАЧЕМ ЭТИ ПРОВЕРКИ. Каталог легко пополнить на одном языке и забыть на другом:
код спрашивает строку по ключу и не знает, на каком языке его показывают,
поэтому пропущенный ключ выглядел бы как «в английском интерфейсе внезапно
русская строка» — и заметил бы это только мерчант. Здесь проверяется, что
наборы ключей совпадают, что в английском нет кириллицы и что подстановки
в шаблонах одинаковы.
"""

from __future__ import annotations

import ast
import pathlib
import re
import string

import pytest

from invora.bot import locales

ROOT = pathlib.Path(__file__).resolve().parents[1]
BOT_ROOT = ROOT / "src" / "invora" / "bot"
CYRILLIC = re.compile("[А-Яа-яЁё]")


def catalog_names() -> list[str]:
    return sorted(locales.CATALOGS)


def placeholders(text: str) -> set[str]:
    """Имена подстановок в шаблоне: `{count}`, но не `{{` и не `{0}`."""
    return {
        name
        for _, name, _, _ in string.Formatter().parse(text)
        if name is not None and not name.isdigit()
    }


def test_languages_are_declared() -> None:
    assert set(catalog_names()) >= {"ru", "en"}, "русский и английский обязательны"


@pytest.mark.parametrize("name", catalog_names())
def test_catalog_is_not_empty(name: str) -> None:
    assert len(locales.catalog_of(name)) > 50, f"каталог {name} подозрительно мал"


def test_all_catalogs_have_the_same_keys() -> None:
    """Наборы ключей обязаны совпадать: иначе часть интерфейса останется чужой."""
    base = set(locales.catalog_of("ru"))
    problems: list[str] = []
    for name in catalog_names():
        keys = set(locales.catalog_of(name))
        missing = sorted(base - keys)
        extra = sorted(keys - base)
        if missing:
            problems.append(f"{name}: нет ключей {missing[:8]}")
        if extra:
            problems.append(f"{name}: лишние ключи {extra[:8]}")

    assert problems == [], "; ".join(problems)


def test_translations_are_not_empty() -> None:
    problems = [
        f"{name}:{key}"
        for name in catalog_names()
        for key, value in locales.catalog_of(name).items()
        if not value.strip()
    ]

    assert problems == [], "пустые тексты: " + ", ".join(problems)


@pytest.mark.parametrize("name", catalog_names())
def test_placeholders_match_between_languages(name: str) -> None:
    """Шаблон с другими подстановками уронил бы отрисовку на одном языке."""
    base = locales.catalog_of("ru")
    problems = [
        f"{name}:{key}: {sorted(placeholders(value))} против {sorted(placeholders(base[key]))}"
        for key, value in locales.catalog_of(name).items()
        if key in base and placeholders(value) != placeholders(base[key])
    ]

    assert problems == [], "подстановки расходятся: " + "; ".join(problems)


def test_english_catalog_has_no_cyrillic() -> None:
    """Непереведённая строка — самая частая ошибка при добавлении языка."""
    leftovers = [
        f"{key}: {CYRILLIC.search(value).group()!r}"
        for key, value in locales.catalog_of("en").items()
        if CYRILLIC.search(value)
    ]

    assert leftovers == [], "в английском каталоге остался русский текст: " + "; ".join(leftovers)


def test_russian_catalog_has_cyrillic_where_expected() -> None:
    """Обратная проверка: каталог не должен оказаться копией английского.

    Часть строк — только значки и код (`btn.menu`, `code.curl`), поэтому
    проверяется не каждая строка, а общее количество: русских текстов должно
    быть большинство от тех, где вообще есть буквы.
    """
    texts = locales.catalog_of("ru")
    with_letters = [value for value in texts.values() if any(ch.isalpha() for ch in value)]
    russian = [value for value in with_letters if CYRILLIC.search(value)]

    assert len(russian) > len(with_letters) / 2


class TestDetection:
    @pytest.mark.parametrize(
        ("code", "expected"),
        [
            ("ru", "ru"),
            ("ru-RU", "ru"),
            ("RU", "ru"),
            ("ru-BY", "ru"),
            ("en", "en"),
            ("en-US", "en"),
            ("de", "en"),
            ("uk", "en"),
            ("kk", "en"),
            ("", "en"),
            (None, "en"),
        ],
    )
    def test_only_russian_gets_russian(self, code: str | None, expected: str) -> None:
        """Правило заказчика: русский — русский, любой другой — английский."""
        assert locales.language_of(code) == expected


class TestLookup:
    def test_russian_is_the_default(self) -> None:
        """Поведение до появления языков не должно измениться."""
        assert locales.current_language() == "ru"
        assert locales.t("btn.stats") == "📊 Статистика"

    def test_language_can_be_switched(self) -> None:
        with locales.language("en"):
            assert locales.current_language() == "en"
            assert locales.t("btn.stats") == "📊 Statistics"

        assert locales.current_language() == "ru", "язык не вернулся обратно"

    def test_unknown_key_is_visible_but_does_not_crash(self) -> None:
        """Ключ вместо текста читается, а исключение сорвало бы действие."""
        assert locales.t("нет.такого.ключа") == "нет.такого.ключа"

    def test_values_are_substituted(self) -> None:
        assert locales.t("main.paid", count=7) == "Оплачено: <b>7</b>"

    def test_broken_template_does_not_crash(self) -> None:
        """Шаблон и значения могут разойтись: показываем как есть."""
        assert "{count}" in locales.t("main.paid")

    def test_unknown_language_falls_back(self) -> None:
        assert locales.catalog_of("de") == locales.catalog_of("ru")

    def test_package_title_is_localized(self) -> None:
        assert locales.package_title("start") == "Старт"
        with locales.language("en"):
            assert locales.package_title("start") == "Start"

    def test_unknown_package_uses_fallback(self) -> None:
        assert locales.package_title("нет", fallback="Пакет") == "Пакет"


def keys_used_in_code() -> set[str]:
    """Ключи, которые код спрашивает у каталога, — по литералам в вызове `t`."""
    used: set[str] = set()
    for path in BOT_ROOT.rglob("*.py"):
        if "__pycache__" in path.parts or "locales" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name not in {"t", "package_title", "text"} or not node.args:
                continue
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                used.add(first.value)
    return used


def test_code_uses_existing_keys() -> None:
    """Опечатка в ключе иначе дошла бы до мерчанта как `btn.statss`."""
    known = set(locales.catalog_of("ru"))
    unknown = sorted(key for key in keys_used_in_code() if key not in known)

    assert unknown == [], "код спрашивает несуществующие ключи: " + ", ".join(unknown)
