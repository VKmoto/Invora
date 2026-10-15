"""Проверки вёрстки лендинга: разметка и стили должны совпадать.

ПОЧЕМУ ЭТО ПРОВЕРЯЕТСЯ ТЕСТОМ. Лендинг нельзя посмотреть в браузере на этой
машине, а глазами чужая вёрстка читается как «поехало влево» — и причину
ищут в отступах, тогда как причина обычно в одном из двух:

  * класс в разметке назван иначе, чем в стилях, и правило просто не работает.
    Внешне это выглядит как «сломанная вёрстка», а искать приходится долго:
    код на месте, а стиль не применяется;
  * колонка потеряла ограничение ширины, и текст растянулся на весь экран.

Оба случая ловятся формально, без браузера, и первый из них я сам едва
не принял за настоящую причину: список селекторов обрезался, и мне
показалось, что класса `.wrap` в стилях нет. Проверка ниже не даст
ошибиться повторно.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CSS_PATH = ROOT / "src" / "invora" / "static" / "style.css"
HTML_PATH = ROOT / "src" / "invora" / "static" / "index.html"
GUIDE_PATH = ROOT / "src" / "invora" / "static" / "api.html"

#: Все страницы проекта. Класс без правила ломает вёрстку на любой из них,
#: поэтому проверяются обе, а не только главная.
PAGES = (HTML_PATH, GUIDE_PATH)


@pytest.fixture(scope="module")
def css() -> str:
    return CSS_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def html() -> str:
    return HTML_PATH.read_text(encoding="utf-8")


def classes_in_html(html: str) -> set[str]:
    used: set[str] = set()
    for match in re.finditer(r'class="([^"]+)"', html):
        used.update(match.group(1).split())
    return used


def classes_in_css(css: str) -> set[str]:
    return set(re.findall(r"\.([A-Za-z][\w-]*)", css))


class TestClassesMatch:
    @pytest.mark.parametrize("page", PAGES, ids=lambda path: path.name)
    def test_every_class_used_in_html_is_styled(self, css: str, page: Path) -> None:
        """Класс без правила — самая частая причина «поехавшей» вёрстки.

        Стиль в файле есть, разметка его не находит, и выглядит это как
        сломанный макет: искать начинают в отступах.
        """
        body = page.read_text(encoding="utf-8")
        missing = sorted(classes_in_html(body) - classes_in_css(css))
        assert missing == [], f"{page.name}: классы без правил в CSS: {missing}"

    def test_stylesheet_is_linked(self, html: str) -> None:
        assert re.search(r'<link[^>]+href="/static/style\.css"', html), (
            "страница не подключает стили"
        )

    def test_no_external_resources(self, html: str, css: str) -> None:
        """Ни одного внешнего запроса: быстрый старт и никаких утечек."""
        for body, what in ((html, "разметка"), (css, "стили")):
            assert "http://" not in body.replace("http://www.w3.org", ""), what
        assert not re.search(r"<script", html), "на странице появился скрипт"


class TestColumnIsCentred:
    """Контракт колонки: ограниченная ширина и автоматические поля.

    Именно это центрирует содержимое. Пропадёт ограничение — текст
    растянется на весь экран, и вёрстка будет выглядеть «поехавшей».
    """

    def test_wrap_limits_width(self, css: str) -> None:
        rule = re.search(r"\.wrap\s*\{([^}]*)\}", css)
        assert rule, "нет правила .wrap"
        body = rule.group(1)
        assert "max-width" in body, "колонка без ограничения ширины"
        assert "margin: 0 auto" in body, "колонка не центрируется"

    def test_no_viewport_units_for_layout(self, css: str) -> None:
        """`100vw` шире окна из-за полосы прокрутки — появляется сдвиг."""
        assert "100vw" not in css

    def test_narrow_screens_keep_single_column(self, css: str) -> None:
        """Двухколоночные правила обязаны быть только для широкого экрана."""
        columns = [m.start() for m in re.finditer(r"columns:\s*2", css)]
        assert columns, "нет двухколоночных блоков"
        for position in columns:
            # Правило должно лежать внутри медиа-запроса для широкого экрана.
            before = css[:position]
            media_start = before.rfind("@media")
            assert media_start != -1, "columns вне медиа-запроса"
            condition = css[media_start : css.find("{", media_start)]
            assert "min-width" in condition, f"две колонки на узком экране: {condition}"


class TestDesktopLayout:
    """Большой экран использует ширину, но не растягивает строку."""

    def test_there_is_a_wide_screen_block(self, css: str) -> None:
        assert "@media (min-width: 1000px)" in css

    def test_line_length_is_limited(self, css: str) -> None:
        """Без предела строка на широком экране становится нечитаемой."""
        wide = css[css.find("@media (min-width: 1000px)") :]
        assert "72ch" in wide, "ширина строки не ограничена"

    def test_dialog_moves_right(self, css: str) -> None:
        """Сдвиг вправо — осмысленный: слева текст, справа переписка."""
        wide = css[css.find("@media (min-width: 1000px)") :]
        rule = re.search(r"\.phone\s*\{([^}]*)\}", wide)
        assert rule, "макет диалога не описан для большого экрана"
        assert "auto" in rule.group(1), "диалог не сдвинут вправо"


class TestNoOrphanCards:
    """Сетка не должна оставлять карточку одну в целом ряду."""

    def test_four_cards_use_two_columns(self, css: str, html: str) -> None:
        """Именно так и было: четыре карточки, три колонки, сирота внизу.

        `auto-fit` подбирает ЧИСЛО колонок по ширине, и на широком экране
        из четырёх карточек три встают в ряд, а четвёртая остаётся одна.
        Две колонки дают ровный квадрат.
        """
        wide = css[css.find("@media (min-width: 1000px)") :]
        rule = re.search(r"\.grid\.two\s*\{([^}]*)\}", wide)
        assert rule, "для .grid.two нет правила на широком экране"
        assert "repeat(2" in rule.group(1), (
            "число колонок подбирается автоматически — появится сирота"
        )

    def test_grid_two_holds_four_cards(self, html: str) -> None:
        """Проверка, что карточек и правда четыре: иначе правило ни о чём."""
        section = html[html.find("Что вы получаете") :]
        section = section[: section.find("</section>")]
        assert section.count('class="card"') == 4, (
            "число карточек изменилось — пересмотрите раскладку"
        )

    def test_minmax_starts_at_zero(self, css: str) -> None:
        """`1fr` без нуля распирает колонку содержимым (длинным кодом)."""
        wide = css[css.find("@media (min-width: 1000px)") :]
        rule = re.search(r"\.grid\.two\s*\{([^}]*)\}", wide)
        assert "minmax(0" in rule.group(1)


class TestAirBetweenBands:
    """Разноцветные секции не должны слипаться, но и не висеть в пустоте."""

    @staticmethod
    def _rule(css: str, selector: str) -> str:
        wide = css[css.find("@media (min-width: 1000px)") :]
        rule = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", wide)
        assert rule, f"нет правила {selector} для широкого экрана"
        return rule.group(1)

    def test_grey_band_is_tight_at_the_top(self, css: str) -> None:
        """Просьба владельца: сверху серой полосы отступ вдвое меньше."""
        body = self._rule(css, "main > section.alt")
        top = re.search(r"padding-top:\s*(\d+)px", body)
        assert top, "у серой полосы не задан отступ сверху"
        assert int(top.group(1)) == 42, (
            f"сверху серой полосы {top.group(1)}px вместо половины прежних 84px"
        )

    def test_grey_band_keeps_room_below(self, css: str) -> None:
        body = self._rule(css, "main > section.alt")
        bottom = re.search(r"padding-bottom:\s*(\d+)px", body)
        assert bottom and int(bottom.group(1)) == 84

    def test_white_section_gains_two_blank_lines(self, css: str) -> None:
        """Просьба владельца: над белой секцией — пара пустых строк.

        Выражены через межстрочный интервал, а не числом пикселей: тогда
        отступ поедет вместе с размером текста, а не останется случайной
        величиной.
        """
        body = self._rule(css, "main > section")
        assert "2 * 1.62em" in body, "две пустые строки не выражены интервалом"
        assert "64px" in body, "потеряна прежняя отбивка в 64px"

    def test_sections_have_room_to_breathe(self, css: str) -> None:
        body = self._rule(css, "main > section")
        bottom = re.search(r"padding-bottom:\s*(\d+)px", body)
        assert bottom and int(bottom.group(1)) >= 56, "отбивка секций слишком мала"

    def test_hero_has_more_room_than_before(self, css: str) -> None:
        wide = css[css.find("@media (min-width: 1000px)") :]
        rule = re.search(r"\.hero \{([^}]*)\}", wide)
        assert rule, "шапка не описана для широкого экрана"
        assert "88px" in rule.group(1)
