"""Обращения к полям Telegram-объектов должны существовать у настоящих классов.

ЗАЧЕМ ЭТО ПОЯВИЛОСЬ. Обработчик оплаты звёздами читал `callback.message.chat_id`.
У настоящего `aiogram.types.Message` такого поля нет — адрес чата лежит
в `message.chat.id`. В тестах это не всплывало, потому что заглушка сообщения
была ДОБРЕЕ настоящего объекта и отдавала `chat_id`. Ошибка жила с момента
появления звёзд и нашлась только на живой оплате, когда человек нажал кнопку.

Проверка смотрит на код обработчиков и сверяет каждое обращение к полю
с настоящим классом aiogram: объявленные поля берутся из `model_fields`,
методы и свойства — из самого класса. Аннотации типов у обработчиков есть,
поэтому видно, к какому объекту относятся обращения.

ЧЕГО ПРОВЕРКА НЕ ДЕЛАЕТ: не разбирает динамические обращения (`getattr`),
не проверяет типы значений и не заменяет mypy. Её задача — расхождение
«код думает, что поле есть, а его нет»: это расхождение уже дважды стоило
живой аварии.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
#: Проверяется весь слой бота, а не только обработчики: `ui.py` тоже работает
#: с сообщениями, и та же ошибка может спрятаться там.
BOT_ROOT = ROOT / "src" / "invora" / "bot"

#: Классы Telegram, которые встречаются в аннотациях обработчиков.
TELEGRAM_TYPES = (
    "Message",
    "CallbackQuery",
    "Chat",
    "User",
    "PreCheckoutQuery",
    "SuccessfulPayment",
)

#: Поля, ведущие к другому Telegram-объекту: по ним проверка идёт вглубь.
LINKS = {
    ("CallbackQuery", "message"): "Message",
    ("Message", "chat"): "Chat",
    ("Message", "from_user"): "User",
    ("Message", "successful_payment"): "SuccessfulPayment",
}


def telegram_class(name: str):  # noqa: ANN201 — класс aiogram
    import aiogram.types as types

    return getattr(types, name, None)


def allowed_attributes(class_name: str) -> set[str]:
    """Что вообще есть у этого класса: объявленные поля, методы, свойства."""
    cls = telegram_class(class_name)
    if cls is None:
        return set()
    fields = set(getattr(cls, "model_fields", {}) or {})
    members = {name for name in dir(cls) if not name.startswith("_")}
    return fields | members


def parameter_types(function: ast.AST) -> dict[str, str]:
    """Имя параметра → имя класса Telegram (по аннотациям)."""
    found: dict[str, str] = {}
    arguments = getattr(function, "args", None)
    if not isinstance(arguments, ast.arguments):
        return found
    for argument in arguments.posonlyargs + arguments.args + arguments.kwonlyargs:
        annotation = argument.annotation
        name = None
        if isinstance(annotation, ast.Name):
            name = annotation.id
        elif isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
            name = annotation.value
        if name in TELEGRAM_TYPES:
            found[argument.arg] = name
    return found


def bad_attributes(source: str, *, filename: str = "<проверка>") -> list[str]:
    """Обращения к полям, которых у настоящего класса нет."""
    tree = ast.parse(source)
    problems: list[str] = []

    def walk(node: ast.AST, roots: dict[str, str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Attribute):
                owner = resolve_owner(child.value, roots)
                if owner is not None and child.attr not in allowed_attributes(owner):
                    problems.append(
                        f"{filename}:{child.lineno}: {type(child.value).__name__}."
                        f"{child.attr} — у {owner} такого поля нет"
                    )
            walk(child, roots)

    def resolve_owner(value: ast.AST, roots: dict[str, str]) -> str | None:
        """Какой класс Telegram у выражения слева от точки."""
        if isinstance(value, ast.Name):
            return roots.get(value.id)
        if isinstance(value, ast.Attribute):
            parent = resolve_owner(value.value, roots)
            if parent is None:
                return None
            if (parent, value.attr) not in LINKS:
                return None
            return LINKS[(parent, value.attr)]
        return None

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            walk(node, parameter_types(node))
    return problems


def handler_files() -> list[pathlib.Path]:
    return sorted(
        path for path in BOT_ROOT.rglob("*.py") if "__pycache__" not in path.parts
    )


def test_handlers_found() -> None:
    assert handler_files(), "слой бота не найден: проверка ничего не проверила бы"


def test_checker_catches_the_live_bug() -> None:
    """Проверка обязана находить ту ошибку, из-за которой появилась."""
    broken = (
        "from aiogram.types import CallbackQuery\n"
        "\n"
        "async def pay(callback: CallbackQuery) -> None:\n"
        "    print(callback.message.chat_id)\n"
    )

    problems = bad_attributes(broken, filename="tariff.py")

    assert problems, "обращение к несуществующему полю не найдено"
    assert "chat_id" in problems[0]


def test_checker_allows_real_fields_and_methods() -> None:
    """Ложные срабатывания недопустимы: иначе проверку отключат."""
    source = (
        "from aiogram.types import CallbackQuery, Message\n"
        "\n"
        "async def pay(callback: CallbackQuery, message: Message) -> None:\n"
        "    await callback.answer('ок')\n"
        "    await message.answer('ок')\n"
        "    print(message.chat.id, message.message_id, message.text)\n"
        "    print(callback.from_user.id, message.from_user.full_name)\n"
    )

    assert bad_attributes(source) == []


@pytest.mark.parametrize("path", handler_files(), ids=lambda item: item.name)
def test_only_existing_telegram_fields(path: pathlib.Path) -> None:
    problems = bad_attributes(path.read_text(encoding="utf-8"), filename=path.name)

    assert problems == [], "; ".join(problems)
