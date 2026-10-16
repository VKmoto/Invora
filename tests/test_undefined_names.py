"""Несуществующее имя в коде не должно доживать до сервера.

ЭТОТ ФАЙЛ ПОЯВИЛСЯ ПОСЛЕ РЕАЛЬНОЙ АВАРИИ. В `workers/main.py` добавили вызов
функции и забыли импорт. Роль воркеров на сервере падала и перезапускалась
каждые три секунды: API отвечал, бот работал, а платежи никто не искал.
Ни одна проверка этого не увидела — все они вызывают отдельные функции,
а точка входа исполняется только на сервере. Линтер в CI настроен, но
не блокирует сборку, значит полагаться на него нельзя.

Проверка намеренно простая и ищет ровно одно: имя, которое в коде читается,
но нигде не определено — ни в своей области, ни во внешней, ни в модуле,
ни среди встроенных. Области видимости учитываются по-настоящему: вложенная
функция видит имена внешней, метод видит имена класса. Поэтому ложных
срабатываний почти не бывает, а ошибка, которая доходит до боевого сервера,
закрывается целиком.

ЧЕГО ПРОВЕРКА НЕ ДЕЛАЕТ: не проверяет стиль, не ищет неиспользуемые импорты
и не заменяет линтер. Её задача — одна авария, которая уже случилась.
"""

from __future__ import annotations

import ast
import builtins
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
#: Проверяется и код ролей, и вспомогательные скрипты: ошибка в супервизоре
#: (`scripts/run_all.py`) роняет сразу все роли, и цена у неё выше, чем у кода
#: приложения. Тесты сюда не входят: сломанная проверка видна и без этого.
ROOTS = (ROOT / "src" / "invora", ROOT / "scripts")
BUILTIN_NAMES = set(dir(builtins)) | {
    "__name__",
    "__file__",
    "__doc__",
    "__package__",
    "__builtins__",
}


def bound_names(node: ast.AST) -> set[str]:
    """Имена, которые связывает эта область: аргументы, присваивания, импорты, def.

    Собираются ВСЕ связывания внутри области, включая вложенные: для внешней
    области это безопаснее (лишнее имя не даст ложного срабатывания), а для
    искомой ошибки безразлично — забытый импорт не связывается нигде.
    """
    names: set[str] = set()

    def add_target(target: ast.AST) -> None:
        if isinstance(target, ast.Name):
            names.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                add_target(item)
        elif isinstance(target, ast.Starred):
            add_target(target.value)

    for inner in ast.walk(node):
        if isinstance(inner, ast.arg):
            names.add(inner.arg)
        elif isinstance(inner, ast.Name) and isinstance(inner.ctx, (ast.Store, ast.Del)):
            names.add(inner.id)
        elif isinstance(inner, (ast.Import, ast.ImportFrom)):
            for alias in inner.names:
                names.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(inner.name)
        elif isinstance(inner, ast.ExceptHandler) and inner.name:
            names.add(inner.name)
        elif isinstance(inner, (ast.Global, ast.Nonlocal)):
            names.update(inner.names)
        elif isinstance(inner, ast.Assign):
            for target in inner.targets:
                add_target(target)
        elif isinstance(inner, ast.AnnAssign):
            add_target(inner.target)
        elif isinstance(inner, (ast.For, ast.AsyncFor)):
            add_target(inner.target)
        elif isinstance(inner, (ast.With, ast.AsyncWith)):
            for item in inner.items:
                if item.optional_vars is not None:
                    add_target(item.optional_vars)
    return names


def undefined_names(source: str, *, filename: str = "<проверка>") -> list[str]:
    """Имена, которые читаются, но нигде не определены."""
    tree = ast.parse(source)
    problems: list[str] = []

    def check(node: ast.AST, known: set[str], *, inside_scope: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                # Внутри функции или класса видно всё, что связано в ней самой
                # и во всех внешних областях: так работает замыкание, и так же
                # метод видит константы своего класса.
                check(child, known | bound_names(child), inside_scope=True)
                continue
            if (
                inside_scope
                and isinstance(child, ast.Name)
                and isinstance(child.ctx, ast.Load)
                and child.id not in known
            ):
                problems.append(f"{filename}:{child.lineno}: {child.id}")
            check(child, known, inside_scope=inside_scope)

    check(tree, BUILTIN_NAMES | bound_names(tree), inside_scope=True)
    return problems


def source_files() -> list[pathlib.Path]:
    found: list[pathlib.Path] = []
    for root in ROOTS:
        found += [
            path for path in sorted(root.rglob("*.py")) if "__pycache__" not in path.parts
        ]
    return found


def test_source_files_found() -> None:
    assert source_files(), "исходники не найдены: проверка ничего не проверила бы"


def test_checker_actually_catches_the_bug() -> None:
    """Проверка, которая не умеет падать, ничего не проверяет.

    Здесь ровно та ошибка, из-за которой всё это появилось: вызов функции,
    которую забыли импортировать.
    """
    broken = (
        "async def run() -> None:\n"
        "    task = asyncio.create_task(beat_forever())\n"
        "    await task\n"
    )

    assert undefined_names(broken, filename="сломанный.py"), "ошибка не найдена"


def test_checker_understands_nested_scopes() -> None:
    """Ложные срабатывания недопустимы: иначе проверку отключат."""
    source = (
        "CONST = 1\n"
        "class Holder:\n"
        "    LIMIT = 100\n"
        "    def __init__(self, size: int = LIMIT) -> None:\n"
        "        self.size = size\n"
        "def outer(path: str) -> None:\n"
        "    def inner(value: int) -> int:\n"
        "        return value + CONST + len(path)\n"
        "    total, extra = 1, 2\n"
        "    print(inner(total), extra)\n"
    )

    assert undefined_names(source) == []


@pytest.mark.parametrize("path", source_files(), ids=lambda item: item.name)
def test_no_undefined_names(path: pathlib.Path) -> None:
    problems = undefined_names(path.read_text(encoding="utf-8"), filename=path.name)

    assert problems == [], "используются неопределённые имена: " + "; ".join(problems)
