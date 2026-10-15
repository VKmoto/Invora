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
MANUAL_PATH = ROOT / "src" / "invora" / "static" / "manual.html"

#: Все страницы проекта. Класс без правила ломает вёрстку на любой из них,
#: поэтому проверяются все, а не только главная.
PAGES = (HTML_PATH, GUIDE_PATH, MANUAL_PATH)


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


#: Ширина экрана, для которой считаем каскад: правила внутри
#: `@media (max-width: …)` в неё не попадают.
WIDE_VIEWPORT = 1400
EM_PX = 16.0


def rules(css: str) -> list[tuple[str, str, int, str]]:
    """Правила как (селектор, тело, порядок, условие медиа-запроса).

    Разбор настоящий, а не построчный: тела правил у нас многострочные,
    а медиа-запросы вложены. Построчный разбор этого не видит и молча
    возвращает пустоту — на этом я и споткнулся: проверка проходила,
    ничего не проверяя.
    """
    text = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    found: list[tuple[str, str, int, str]] = []
    order = 0
    media_stack: list[str] = []
    buffer = ""
    index = 0
    while index < len(text):
        char = text[index]
        if char == "{":
            head = buffer.strip()
            buffer = ""
            if head.startswith("@"):
                media_stack.append(head)
                index += 1
                continue
            depth, cursor = 1, index + 1
            while cursor < len(text) and depth:
                if text[cursor] == "{":
                    depth += 1
                elif text[cursor] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                cursor += 1
            found.append(
                (head, text[index + 1 : cursor], order, media_stack[-1] if media_stack else "")
            )
            order += 1
            index = cursor + 1
            continue
        if char == "}":
            if media_stack:
                media_stack.pop()
            buffer = ""
            index += 1
            continue
        buffer += char
        index += 1
    return found


def media_applies(condition: str) -> bool:
    """Применим ли блок при широком экране."""
    if not condition:
        return True
    if "max-width" in condition:
        return False
    match = re.search(r"min-width:\s*(\d+)px", condition)
    return bool(match) and WIDE_VIEWPORT >= int(match.group(1))


def specificity(selector: str) -> tuple[int, int, int]:
    ids = len(re.findall(r"#[\w-]+", selector))
    classes = len(re.findall(r"\.[\w-]+", selector)) + len(
        re.findall(r":(?!:)[\w-]+", selector)
    )
    types = len(re.findall(r"(?:^|[\s>+~])([a-zA-Z][\w-]*)", selector))
    return (ids, classes, types)


def matches(selector: str, tag: str, classes: set[str]) -> bool:
    """Совпадает ли последняя часть селектора с элементом.

    Намеренно упрощено: разбирается правая часть (сам элемент), предки
    игнорируются, псевдоклассы и атрибуты не поддерживаются. Для проверки
    отступов у секций этого достаточно, а сложное правило лучше пропустить,
    чем посчитать неверно.
    """
    if any(marker in selector for marker in (":", "[")):
        return False
    last = re.split(r"[\s>+~]+", selector.strip())[-1]
    if not last:
        return False
    element = re.match(r"^([a-zA-Z][\w-]*)", last)
    element_classes = set(re.findall(r"\.([\w-]+)", last))
    if element and element.group(1) != tag:
        return False
    if not element and not element_classes:
        return False
    return element_classes <= classes


def effective_padding_top(css: str, tag: str, classes: set[str]) -> float | None:
    """Какое значение `padding-top` победит у такого элемента.

    Это мини-каскад: побеждает самое специфичное правило, при равенстве —
    то, что ниже в файле. Именно такой расчёт нужен, чтобы поймать случай,
    когда правило написано верно, но его перебивает другое.
    """
    winner: tuple[tuple[int, int, int], int] | None = None
    top_value: str | None = None
    for selector, body, order, condition in rules(css):
        if not media_applies(condition) or not matches(selector, tag, classes):
            continue
        direct = re.search(r"padding-top:\s*([^;]+)", body)
        if direct is not None:
            value = direct.group(1).strip()
        else:
            shorthand = re.search(r"(?<!-)padding:\s*([^;]+)", body)
            parts = shorthand.group(1).split() if shorthand else []
            value = parts[0] if parts else None
        if value is None:
            continue
        rank = (specificity(selector), order)
        if winner is None or rank > winner:
            winner, top_value = rank, value
    if top_value is None:
        return None
    return evaluate(top_value)


def evaluate(value: str) -> float:
    """Посчитать значение: пиксели, em и наш вид `calc`.

    Разбираются ровно те формы, которые есть в файле: `64px`, `1.62em`
    и `calc(64px + 2 * 1.62em)`. Непонятная форма — это ошибка проверки,
    а не повод вернуть ноль: молча посчитанный ноль скрыл бы как раз то,
    что здесь и проверяется.
    """
    text = value.strip()
    calc = re.match(r"^calc\((.+)\)$", text)
    if calc is None:
        return term(text)
    total = 0.0
    sign = 1.0
    for part in re.split(r"\s*([+-])\s*", calc.group(1).strip()):
        if part in ("+", "-"):
            sign = 1.0 if part == "+" else -1.0
            continue
        total += sign * term(part)
    return total


def term(value: str) -> float:
    """Одно слагаемое: `64px`, `1.62em` или произведение `2 * 1.62em`."""
    if "*" in value:
        product = 1.0
        for factor in value.split("*"):
            product *= term(factor.strip())
        return product
    match = re.match(r"^(\d+(?:\.\d+)?)(px|em)?$", value.strip())
    if match is None:
        raise AssertionError(f"не разобрать значение: {value!r}")
    scale = EM_PX if match.group(2) == "em" else 1.0
    return float(match.group(1)) * scale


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


class TestCascade:
    """Проверка не текста правил, а того, какое из них ПОБЕДИТ.

    ПОЧЕМУ ЭТО ОТДЕЛЬНЫЙ НАБОР. Правило может быть написано верно и не
    работать: его перебивает другое, более специфичное. Именно так и вышло
    с белыми секциями: отступы им задавались, но `.wrap` с шорткатом
    `padding: 0 20px` (класс сильнее селектора из элементов) обнулял их.
    По коду всё выглядело правильно, а на странице отступов не было — и
    нашлось это только глазами владельца.

    Здесь считается мини-каскад: для элемента подбирается победившее
    правило, и проверяется уже его значение.
    """

    WHITE = {"wrap"}
    GREY = {"wrap", "alt"}

    def test_white_section_really_has_room_above(self, css: str) -> None:
        """У белой секции отступ не обнулён — это и была та ошибка.

        Пока `.wrap` задавал вертикальные отступы, здесь получался ровно
        ноль: правило было написано, но его перебивал класс. Значение
        не важно, важно, что оно вообще есть.
        """
        top = effective_padding_top(css, "section", self.WHITE)
        assert top is not None, "у белой секции отступ сверху не задан никем"
        assert top >= 40, f"у белой секции сверху {top:.0f}px — правило перебито"

    def test_grey_band_keeps_its_own_padding(self, css: str) -> None:
        top = effective_padding_top(css, "section", self.GREY)
        assert top is not None
        assert abs(top - 42) < 0.5, f"сверху серой полосы {top:.0f}px вместо 42px"

    def test_footer_keeps_its_padding(self, css: str) -> None:
        """У подвала была та же беда: `.wrap` на нём обнулял его отступы."""
        top = effective_padding_top(css, "footer", self.WHITE)
        assert top is not None and top > 20, f"у подвала сверху {top}px"

    def test_mobile_sections_have_padding(self, css: str) -> None:
        """На узком экране секции тоже должны дышать, а не стоять вплотную.

        Телефон — главный случай, и он держится на базовом правиле:
        медиа-запросы для широкого экрана там не применяются.
        """
        base = re.search(r"(?m)^main > section \{([^}]*)\}", css)
        assert base, "нет базового правила для секций"
        padding = re.search(r"padding:\s*(\d+)px", base.group(1))
        assert padding, f"у базового правила секций нет вертикального отступа: {base.group(1)}"
        assert int(padding.group(1)) >= 40, (
            f"на телефоне отступ секций всего {padding.group(1)}px"
        )

    def test_wrap_does_not_touch_vertical_padding(self, css: str) -> None:
        """Корень той ошибки: оболочка не должна задавать вертикаль.

        `.wrap` стоит на секциях, а класс сильнее селектора из элементов.
        Пока здесь был шорткат `padding`, он перебивал отступы у всех
        секций и у подвала сразу.
        """
        rule = re.search(r"(?m)^\.wrap \{([^}]*)\}", css)
        assert rule, "нет правила .wrap"
        body = rule.group(1)
        assert "padding-top" not in body
        assert "padding-bottom" not in body
        assert not re.search(r"(?<!-)padding:\s", body), (
            "шорткат `padding` в .wrap обнулит вертикальные отступы секций"
        )
        assert "padding-left" in body and "padding-right" in body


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

    def test_white_and_grey_breathe_the_same(self, css: str) -> None:
        """Отбивка одна на оба вида секций — так решил владелец.

        Разный воздух у соседних блоков читается как небрежность, а не как
        ритм. Проверяется каскадом: у белой и у серой секции должно
        победить ОДНО и то же значение.
        """
        white = effective_padding_top(css, "section", TestCascade.WHITE)
        grey = effective_padding_top(css, "section", TestCascade.GREY)
        assert white is not None and grey is not None
        assert abs(white - grey) < 0.5, (
            f"белая секция {white:.0f}px, серая {grey:.0f}px — отбивки разошлись"
        )

    def test_grey_band_is_tight_at_the_top(self, css: str) -> None:
        """Сверху отступ вдвое меньше нижнего: заголовок прижат к тому, что выше."""
        body = self._rule(css, "main > section")
        top = re.search(r"padding-top:\s*(\d+)px", body)
        assert top, "у секций не задан отступ сверху"
        assert int(top.group(1)) == 42

    def test_grey_band_keeps_room_below(self, css: str) -> None:
        body = self._rule(css, "main > section")
        bottom = re.search(r"padding-bottom:\s*(\d+)px", body)
        assert bottom and int(bottom.group(1)) == 84

    def test_padding_is_set_in_one_place(self, css: str) -> None:
        """Два одинаковых числа в двух местах разъедутся при первой правке."""
        wide = css[css.find("@media (min-width: 1000px)") :]
        assert "main > section.alt" not in wide, (
            "появилось отдельное правило отбивки для серых полос"
        )

    def test_sections_have_room_to_breathe(self, css: str) -> None:
        body = self._rule(css, "main > section")
        bottom = re.search(r"padding-bottom:\s*(\d+)px", body)
        assert bottom and int(bottom.group(1)) >= 56, "отбивка секций слишком мала"

    def test_hero_has_more_room_than_before(self, css: str) -> None:
        wide = css[css.find("@media (min-width: 1000px)") :]
        rule = re.search(r"\.hero \{([^}]*)\}", wide)
        assert rule, "шапка не описана для широкого экрана"
        assert "88px" in rule.group(1)
