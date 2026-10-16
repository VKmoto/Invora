"""Файлы сборки должны быть валидным YAML.

ЭТА ПРОВЕРКА ПОЯВИЛАСЬ ПОСЛЕ КРАСНОЙ СБОРКИ. Шаг проверок назвали
«Линтер: несуществующие имена», а двоеточие внутри значения YAML читает как
вложенный словарь: GitHub отказался читать файл ЦЕЛИКОМ — «Invalid workflow
file», и не запустился ни один шаг. Ошибка в одной строке отменяет все
проверки, поэтому цена у неё выше, чем кажется.

Парсера YAML в зависимостях нет (и заводить его ради одной проверки не
хочется), поэтому ищется ровно тот случай, который случился: значение
в строке вида `ключ: значение`, внутри которого есть ещё одно двоеточие
с пробелом и которое не взято в кавычки. Это и есть самая частая ошибка
рукописного YAML — и единственная, которая уже стоила нам сборки.
"""

from __future__ import annotations

import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
EXTRA_YAML = [ROOT / "amvera.yaml"]

#: Строка вида `ключ: значение` (возможно, элемент списка).
KEY_LINE = re.compile(r"^(?P<indent>\s*)(?:-\s+)?(?P<key>[A-Za-z_][\w.\-]*):\s+(?P<value>.+?)\s*$")
#: Начало блочного текста: `run: |`, `options: >-` и подобное.
BLOCK_START = re.compile(r"^(\s*)(?:-\s+)?[A-Za-z_][\w.\-]*:\s*[|>][+-]?\s*$")


def colon_inside_value(line: str) -> bool:
    """Есть ли внутри значения двоеточие с пробелом, не взятое в кавычки."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return False
    match = KEY_LINE.match(line)
    if match is None:
        return False
    value = match.group("value")
    if value[:1] in {"'", '"', "|", ">"}:
        return False
    # Достаточно двоеточия, за которым идёт пробел: именно так YAML начинает
    # видеть в строке словарь вместо строки.
    return ": " in value or value.endswith(":")


def yaml_problems(path: pathlib.Path) -> list[str]:
    problems: list[str] = []
    block_indent: int | None = None
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if block_indent is not None:
            # Внутри блочного текста (скрипты шагов) двоеточия законны,
            # поэтому его содержимое не разбирается: выход — отступ меньше.
            if not line.strip() or len(line) - len(line.lstrip()) > block_indent:
                continue
            block_indent = None
        if BLOCK_START.match(line):
            block_indent = len(line) - len(line.lstrip())
            continue
        if colon_inside_value(line):
            problems.append(f"{path.name}:{number}: {line.strip()}")
    return problems


def test_workflows_found() -> None:
    assert WORKFLOWS, "файлы сборки не найдены: проверка ничего бы не проверила"


def test_checker_catches_the_real_breakage() -> None:
    """Проверка обязана находить именно ту ошибку, из-за которой появилась."""
    broken = '      - name: Линтер: несуществующие имена (блокирует)\n'

    assert colon_inside_value(broken), "ошибка не найдена"


def test_checker_allows_legal_colons() -> None:
    """Ложные срабатывания недопустимы: иначе проверку отключат."""
    legal = [
        "      image: postgres:17\n",
        '      - name: "Линтер: несуществующие имена"\n',
        "      options: >-\n",
        "  # комментарий: с двоеточием\n",
        "        run: |\n",
    ]

    assert [line for line in legal if colon_inside_value(line)] == []


@pytest.mark.parametrize("path", WORKFLOWS + EXTRA_YAML, ids=lambda item: item.name)
def test_yaml_values_with_colons_are_quoted(path: pathlib.Path) -> None:
    problems = yaml_problems(path)

    assert problems == [], "значение с двоеточием не в кавычках: " + "; ".join(problems)
