"""Несуществующее имя в коде не должно доживать до сервера.

ЭТОТ ФАЙЛ ПОЯВИЛСЯ ПОСЛЕ РЕАЛЬНОЙ АВАРИИ. В `workers/main.py` добавили вызов
функции и забыли импорт. Роль воркеров на сервере падала и перезапускалась
каждые три секунды: API отвечал, бот работал, а платежи никто не искал.
Ни одна проверка этого не увидела — все они вызывают отдельные функции,
а точка входа исполняется только на сервере. Линтер в CI настроен, но
не блокирует сборку, значит полагаться на него нельзя.

ВТОРОЙ СЛУЧАЙ, И ОН ЖЕ — ПРИЧИНА, ПОЧЕМУ ПЕРВАЯ ВЕРСИЯ ЭТОЙ ПРОВЕРКИ
НЕ ГОДИЛАСЬ. В `billing.py` осталась строка `return wallet` там, где такой
переменной нет: мёртвый код от прежней реализации. Проверка его пропустила,
потому что считала имя определённым, если оно связано ГДЕ УГОДНО в модуле,
в том числе в соседней функции. Такую проверку легко принять за рабочую,
а она молчит именно на тех ошибках, ради которых написана.

ПОЭТОМУ ОБЛАСТИ ВИДИМОСТИ СЧИТАЮТСЯ ТОЧНО: имена, связанные в ТЕЛЕ функции,
не видны её соседям. Наружу видны только вложенные функции (замыкание),
методы видят имена своего класса, а модуль — то, что связано на его уровне.
Ложных срабатываний при таком правиле не бывает, и это проверено
на собственном коде: он проходит насквозь.

ЧЕГО ПРОВЕРКА НЕ ДЕЛАЕТ: не проверяет стиль, не ищет неиспользуемые импорты
и не заменяет линтер. Её задача — один класс ошибок, который уже дважды
дошёл до сервера.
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

SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def add_target(target: ast.AST, names: set[str]) -> None:
    """Имя или распаковка в цели присваивания."""
    if isinstance(target, ast.Name):
        names.add(target.id)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for item in target.elts:
            add_target(item, names)
    elif isinstance(target, ast.Starred):
        add_target(target.value, names)


def arguments_of(node: ast.AST) -> set[str]:
    """Аргументы функции, включая позиционные-только и оба вида звёздочек."""
    arguments = getattr(node, "args", None)
    if not isinstance(arguments, ast.arguments):
        return set()
    names = {item.arg for item in arguments.posonlyargs + arguments.args + arguments.kwonlyargs}
    if arguments.vararg is not None:
        names.add(arguments.vararg.arg)
    if arguments.kwarg is not None:
        names.add(arguments.kwarg.arg)
    return names


def bindings_in(node: ast.AST, names: set[str]) -> None:
    """Что связывает область САМА, не заходя в тела вложенных функций и классов.

    Вложенная функция добавляет к внешней области только своё ИМЯ: её
    внутренние переменные наружу не видны, и именно на этом различии
    ловится «переменная из соседней функции».
    """
    for child in ast.iter_child_nodes(node):
        if isinstance(child, SCOPES):
            names.add(child.name) if hasattr(child, "name") else None
            continue
        if isinstance(child, ast.arg):
            names.add(child.arg)
        elif isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)):
            names.add(child.id)
        elif isinstance(child, (ast.Import, ast.ImportFrom)):
            for alias in child.names:
                names.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(child, ast.ExceptHandler):
            if child.name:
                names.add(child.name)
        elif isinstance(child, (ast.Global, ast.Nonlocal)):
            names.update(child.names)
        elif isinstance(child, ast.Assign):
            for target in child.targets:
                add_target(target, names)
        elif isinstance(child, ast.AnnAssign):
            add_target(child.target, names)
        elif isinstance(child, (ast.For, ast.AsyncFor)):
            add_target(child.target, names)
        elif isinstance(child, (ast.With, ast.AsyncWith)):
            for item in child.items:
                if item.optional_vars is not None:
                    add_target(item.optional_vars, names)
        elif isinstance(child, ast.NamedExpr):
            add_target(child.target, names)
        elif isinstance(child, ast.MatchAs) and child.name:
            names.add(child.name)
        elif isinstance(child, ast.MatchStar) and child.name:
            names.add(child.name)
        elif isinstance(child, ast.MatchMapping) and child.rest:
            names.add(child.rest)
        bindings_in(child, names)


def scope_names(node: ast.AST) -> set[str]:
    """Всё, что видно внутри области: её собственные имена плюс аргументы."""
    names = arguments_of(node)
    if isinstance(node, ast.Lambda):
        return names | {
            item.id
            for item in ast.walk(node.body)
            if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store)
        }
    bindings_in(node, names)
    return names


def undefined_names(source: str, *, filename: str = "<проверка>") -> list[str]:
    """Имена, которые читаются, но в своей области не определены."""
    tree = ast.parse(source)
    problems: list[str] = []

    def check_reads(node: ast.AST, known: set[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, SCOPES):
                visit(child, known)
                continue
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
                if child.id not in known:
                    problems.append(f"{filename}:{child.lineno}: {child.id}")
            check_reads(child, known)

    def visit(node: ast.AST, outer: set[str]) -> None:
        # Свои имена плюс всё, что видно снаружи: замыкание и имена модуля.
        known = outer | scope_names(node)
        check_reads(node, known)

    visit(tree, set(BUILTIN_NAMES))
    return problems


def duplicate_module_imports(source: str, *, filename: str = "<проверка>") -> list[str]:
    """Имена, которые один и тот же модуль связывает дважды импортом.

    `import urllib.error` и `import urllib.request` в одном модуле связывают
    имя `urllib` ДВАЖДЫ — линтер считает это повторным определением (F811)
    и справедливо: одно из имён перекрывает другое. Найдено на живой сборке:
    из-за этого упал шаг линтера. Лечится явными именами подмодулей.
    """
    tree = ast.parse(source)
    seen: dict[str, tuple[str, int]] = {}
    problems: list[str] = []
    for node in tree.body:
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        for alias in node.names:
            name = (alias.asname or alias.name).split(".")[0]
            full = alias.name
            previous = seen.get(name)
            if previous is not None and previous[0] != full:
                problems.append(
                    f"{filename}:{node.lineno}: {name} уже связан "
                    f"«{previous[0]}» в строке {previous[1]}"
                )
            seen[name] = (full, node.lineno)
    return problems


def undefined_all_names(source: str, *, filename: str = "<проверка>") -> list[str]:
    """Имена из `__all__`, которых в модуле нет.

    Линтер называет это F822. Ошибка тихая: `from module import *` упадёт
    не у нас, а у того, кто импортирует, — то есть у мерчанта в его боте.
    """
    tree = ast.parse(source)
    declared: list[str] = []
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == "__all__"
            for target in node.targets
        ):
            continue
        if isinstance(node.value, (ast.List, ast.Tuple)):
            declared += [
                item.value
                for item in node.value.elts
                if isinstance(item, ast.Constant) and isinstance(item.value, str)
            ]
    if not declared:
        return []
    known = set(BUILTIN_NAMES) | scope_names(tree)
    return [
        f"{filename}: {name} объявлен в __all__, но в модуле не определён"
        for name in declared
        if name not in known
    ]


def source_files() -> list[pathlib.Path]:
    found: list[pathlib.Path] = []
    for root in ROOTS:
        found += [
            path for path in sorted(root.rglob("*.py")) if "__pycache__" not in path.parts
        ]
    return found


def test_source_files_found() -> None:
    assert source_files(), "исходники не найдены: проверка ничего не проверила бы"


def test_checker_catches_a_missing_import() -> None:
    """Проверка обязана находить ту ошибку, из-за которой появилась."""
    broken = (
        "async def run() -> None:\n"
        "    task = asyncio.create_task(beat_forever())\n"
        "    await task\n"
    )

    assert undefined_names(broken, filename="сломанный.py"), "ошибка не найдена"


def test_checker_catches_a_name_from_a_neighbour_function() -> None:
    """Второй настоящий случай: имя из СОСЕДНЕЙ функции не видно.

    Именно эту ошибку первая версия проверки пропускала: она считала имя
    определённым, если оно связано где угодно в модуле.
    """
    broken = (
        "async def ensure(session):\n"
        "    wallet = await session.scalar(None)\n"
        "    return wallet\n"
        "\n"
        "async def pick(session):\n"
        "    await session.flush()\n"
        "    return wallet\n"
    )

    problems = undefined_names(broken, filename="billing.py")

    assert problems, "имя из соседней функции принято за определённое"
    assert any("wallet" in item for item in problems)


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
        "    items = [x for x in range(3)]\n"
        "    print(items)\n"
    )

    assert undefined_names(source) == []


def test_double_submodule_import_is_caught() -> None:
    """Проверка обязана находить ту ошибку, из-за которой появилась."""
    broken = "import urllib.error\nimport urllib.request\n"

    assert duplicate_module_imports(broken, filename="сломанный.py")


def test_same_import_twice_is_allowed() -> None:
    """Повтор ТОГО ЖЕ импорта линтер не считает ошибкой, и мы не считаем."""
    assert duplicate_module_imports("import os\nimport os\n") == []
    assert duplicate_module_imports("import a.b\nimport a.b\n") == []


@pytest.mark.parametrize("path", source_files(), ids=lambda item: item.name)
def test_no_undefined_names(path: pathlib.Path) -> None:
    problems = undefined_names(path.read_text(encoding="utf-8"), filename=path.name)

    assert problems == [], "используются неопределённые имена: " + "; ".join(problems)


@pytest.mark.parametrize("path", source_files(), ids=lambda item: item.name)
def test_no_double_module_imports(path: pathlib.Path) -> None:
    problems = duplicate_module_imports(
        path.read_text(encoding="utf-8"), filename=path.name
    )

    assert problems == [], "имя связывается дважды: " + "; ".join(problems)


def test_broken_dunder_all_is_caught() -> None:
    broken = '__all__ = ["есть", "нет_такого"]\nесть = 1\n'

    problems = undefined_all_names(broken, filename="сломанный.py")

    assert problems and "нет_такого" in problems[0]


@pytest.mark.parametrize("path", source_files(), ids=lambda item: item.name)
def test_dunder_all_declares_real_names(path: pathlib.Path) -> None:
    problems = undefined_all_names(path.read_text(encoding="utf-8"), filename=path.name)

    assert problems == [], "; ".join(problems)
