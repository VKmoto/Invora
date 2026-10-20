"""Проверки вёрстки: разметка, стили и системные правила дизайна.

ЗАЧЕМ ЭТО НУЖНО. Страницы не смотрим в браузере на каждой правке, а глазами
чужая вёрстка читается как «поехало влево» — и причину ищут в отступах, тогда
как причина обычно одна из двух: класс в разметке назван иначе, чем в стилях
(правило просто не работает), или колонка потеряла ограничение ширины.

ПОЧЕМУ НЕ ПРОВЕРЯЮТСЯ КОНКРЕТНЫЕ ОТСТУПЫ. Прежняя версия этой проверки
требовала 42 px сверху и 84 px снизу у серой полосы — то есть закрепляла
ОДИН макет. Смена дизайна ломала проверки, хотя вёрстка оставалась верной.
Здесь проверяются правила системы, а не числа одного варианта:

  * каждый класс из разметки описан в стилях;
  * колонка центрируется и не растягивается на весь экран;
  * двухколоночные блоки складываются в один на узком экране;
  * у секций есть вертикальный ритм, у шапки — липкость и высота;
  * текст не растягивается на строку длиннее ~800 px;
  * контраст основного текста и акцента достаточен;
  * кнопки не меньше 44 px — палец должен попадать.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "invora" / "static"
CSS_PATH = STATIC / "style.css"
PAGES = (STATIC / "index.html", STATIC / "api.html", STATIC / "manual.html")


@pytest.fixture(scope="module")
def css() -> str:
    return CSS_PATH.read_text(encoding="utf-8")


def classes_in_html(html: str) -> set[str]:
    used: set[str] = set()
    for match in re.finditer(r'class="([^"]+)"', html):
        used.update(match.group(1).split())
    return used


def classes_in_css(css: str) -> set[str]:
    return set(re.findall(r"\.([A-Za-z][\w-]*)", css))


def rule_body(css: str, selector: str) -> str | None:
    """Тело правила по точному селектору (в том числе внутри медиа-запросов)."""
    flat = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    pattern = re.escape(selector) + r"\s*\{([^}]*)\}"
    match = re.search(pattern, flat)
    return match.group(1) if match else None


def media_block(css: str, condition: str) -> str:
    """Тело медиа-запроса по условию."""
    flat = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    start = flat.find(condition)
    if start == -1:
        return ""
    depth, cursor = 0, flat.find("{", start)
    begin = cursor + 1
    while cursor < len(flat):
        if flat[cursor] == "{":
            depth += 1
        elif flat[cursor] == "}":
            depth -= 1
            if depth == 0:
                return flat[begin:cursor]
        cursor += 1
    return ""


def token(css: str, name: str) -> str:
    match = re.search(rf"--{name}\s*:\s*([^;]+);", css)
    assert match, f"в стилях нет токена --{name}"
    return match.group(1).strip()


def px(value: str) -> float:
    match = re.match(r"([\d.]+)px", value.strip())
    assert match, f"не пиксельное значение: {value!r}"
    return float(match.group(1))


def luminance(hex_color: str) -> float:
    hex_color = hex_color.lstrip("#")
    channels = [int(hex_color[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [
        channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(first: str, second: str) -> float:
    light, dark = sorted((luminance(first), luminance(second)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


class TestClassesMatch:
    """Класс без правила — это молча не работающий стиль."""

    def test_every_class_in_markup_is_styled(self, css: str) -> None:
        defined = classes_in_css(css)
        missing: dict[str, list[str]] = {}
        for page in PAGES:
            used = classes_in_html(page.read_text(encoding="utf-8"))
            absent = sorted(used - defined)
            if absent:
                missing[page.name] = absent
        assert missing == {}, f"классы без правил: {missing}"

    def test_stylesheet_is_linked(self) -> None:
        for page in PAGES:
            html = page.read_text(encoding="utf-8")
            assert re.search(r'<link[^>]+href="/static/style\.css"', html), page.name

    def test_landing_has_no_scripts(self) -> None:
        html = PAGES[0].read_text(encoding="utf-8")
        assert "<script" not in html.lower(), "на витрине появился скрипт"


class TestShell:
    """Общая оболочка: колонка, шапка, подвал."""

    def test_column_is_centred(self, css: str) -> None:
        body = rule_body(css, ".wrap")
        assert body, "нет правила .wrap"
        assert "max-width" in body, "колонка без ограничения ширины"
        assert "margin: 0 auto" in body, "колонка не центрируется"

    def test_header_is_sticky_and_tall(self, css: str) -> None:
        header = rule_body(css, ".site-header")
        assert header, "нет правила .site-header"
        assert "sticky" in header, "шапка не липнет к экрану"

        inner = rule_body(css, ".site-header .wrap")
        assert inner, "нет правила высоты шапки"
        assert "72px" in inner, "высота шапки не 72 px"

    def test_no_full_width_units(self, css: str) -> None:
        """`100vw` шире экрана на ширину полосы прокрутки — появляется скролл."""
        assert "100vw" not in css


class TestRhythm:
    def test_sections_have_vertical_rhythm(self, css: str) -> None:
        body = rule_body(css, "section.wrap")
        assert body, "нет правила section.wrap"
        match = re.search(r"padding:\s*([^;]+);", body)
        assert match, f"у секций нет отступа: {body}"
        parts = match.group(1).split()
        assert len(parts) >= 2, f"отступ задан не по вертикали и горизонтали: {parts}"
        step = token(css, "s-8")
        assert px(step) >= 40, "вертикальный шаг секций меньше 40 px"
        assert parts[0] in (step, "var(--s-8)"), (
            f"вертикальный отступ секций {parts[0]!r} не из шкалы"
        )

    def test_bands_alternate_by_colour_not_by_border(self, css: str) -> None:
        body = rule_body(css, "section.wrap.alt")
        assert body, "нет правила серой полосы"
        assert "background" in body, "полоса не отличается фоном"


class TestLayout:
    """Двухколоночные блоки обязаны складываться на узком экране."""

    @pytest.mark.parametrize(
        "selector",
        [".grid", ".grid.two", "ol.steps", ".packages", ".help.wrap"],
    )
    def test_two_column_blocks_collapse(self, css: str, selector: str) -> None:
        narrow = media_block(css, "@media (max-width: 1000px)")
        assert narrow, "нет медиа-запроса для узкого экрана"
        flat = re.sub(r"\s+", " ", narrow)
        assert re.search(re.escape(selector) + r"[^{}]*\{[^}]*1fr", flat), (
            f"{selector} не складывается в одну колонку"
        )

    def test_text_measure_is_limited(self, css: str) -> None:
        for selector in (".help-body", ".hero .lead"):
            body = rule_body(css, selector)
            assert body, f"нет правила {selector}"
            match = re.search(r"max-width:\s*([\d.]+)px", body)
            assert match, f"{selector}: ширина строки не ограничена"
            assert float(match.group(1)) <= 800, (
                f"{selector}: строка шире 800 px — читать тяжело"
            )


class TestColours:
    def test_body_uses_tokens(self, css: str) -> None:
        body = rule_body(css, "body")
        assert body, "нет правила body"
        assert "var(--paper)" in body, "фон не из токенов"
        assert "var(--ink)" in body, "текст не из токенов"

    def test_contrast_is_enough(self, css: str) -> None:
        paper = token(css, "paper")
        ink = token(css, "ink")
        accent = token(css, "accent")
        assert contrast(ink, paper) >= 7, "основной текст бледнее 7:1"
        assert contrast(accent, paper) >= 4.5, "акцент бледнее 4.5:1"

    def test_palette_is_green(self, css: str) -> None:
        """Изумруд выбран владельцем; смена палитры — осознанное решение."""
        accent = token(css, "accent")
        assert accent == "#0e6b52", f"акцент не изумрудный: {accent}"


class TestControls:
    @pytest.mark.parametrize("selector", [".btn", ".button"])
    def test_buttons_are_touchable(self, css: str, selector: str) -> None:
        body = rule_body(css, selector)
        assert body, f"нет правила {selector}"
        match = re.search(r"min-height:\s*(\d+)px", body)
        assert match, f"{selector}: нет минимальной высоты"
        assert int(match.group(1)) >= 44, f"{selector}: цель меньше 44 px"

    def test_tables_do_not_double_borders(self, css: str) -> None:
        body = rule_body(css, "table")
        assert body, "нет правила table"
        assert "border-collapse: collapse" in body, "у таблиц двойные рамки"
