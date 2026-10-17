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

from invora import i18n as locales

ROOT = pathlib.Path(__file__).resolve().parents[1]
#: Весь пакет: каталоги нужны не только боту — сообщения об ошибках в сервисах
#: тоже видит человек, поэтому ключи ищутся по всему исходному коду.
SRC_ROOT = ROOT / "src" / "invora"
BOT_ROOT = SRC_ROOT / "bot"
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


def module_level_calls(path: pathlib.Path) -> list[str]:
    """Вызовы `t(...)` на уровне модуля — их быть не должно.

    ЗАЧЕМ ОТДЕЛЬНАЯ ПРОВЕРКА. Модульные константы вычисляются один раз, при
    импорте, когда язык ещё не выбран. `BAD_AMOUNT_HINT = t("amount.hint")`
    выглядит безобидно, но застывает на языке запуска процесса: английский
    мерчант получил бы русскую подсказку, и это не всплыло бы ни в одной
    проверке каталогов — они смотрят данные, а не порядок вычисления.
    Найдено на себе: два таких места пришлось переделать в функции.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    problems: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for inner in ast.walk(node):
            if isinstance(inner, ast.Call) and getattr(inner.func, "id", None) == "t":
                problems.append(f"{path.name}:{inner.lineno}")
    return problems


def test_no_text_is_frozen_at_import_time() -> None:
    problems = [
        item
        for path in SRC_ROOT.rglob("*.py")
        if "__pycache__" not in path.parts and "i18n" not in path.parts
        for item in module_level_calls(path)
    ]

    assert problems == [], (
        "текст вычисляется при импорте и застынет на одном языке: " + ", ".join(problems)
    )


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


#: Экраны бота: обработчики мерчанта, админ-пульт и сборка экранов пульта.
#: Проверяются именно ФАЙЛЫ ИНТЕРФЕЙСА — всё, что человек видит в чате.
USER_FACING_FILES = (
    "handlers/menu.py",
    "handlers/wallets.py",
    "handlers/keys.py",
    "handlers/webhook.py",
    "handlers/payments.py",
    "handlers/tariff.py",
    "handlers/unmatched.py",
    "handlers/stats.py",
    "handlers/admin.py",
    "handlers/application.py",
    "admin_texts.py",
)


def russian_text_in_code(path: pathlib.Path) -> list[str]:
    """Русские строки, которые может увидеть мерчант.

    Не считаются нарушением: строки документации (они для разработчика),
    сообщения в журнал (их читает владелец сервиса, и они по-русски
    осознанно) и ключи каталога (латиница).
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    problems: list[str] = []

    def collect(node: ast.AST, *, in_log: bool = False) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Call):
                name = getattr(child.func, "attr", None)
                tag = getattr(child.func, "value", None)
                is_log = name in {"info", "warning", "error", "debug"} and getattr(
                    tag, "id", None
                ) == "logger"
                collect(child, in_log=in_log or is_log)
                continue
            if isinstance(child, ast.Constant) and isinstance(child.value, str):
                if not in_log and CYRILLIC.search(child.value):
                    problems.append(f"{path.name}:{child.lineno}")
                continue
            collect(child, in_log=in_log)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            # Первая строка функции — документация, её не считаем.
            body = node.body
            skip = 1 if body and isinstance(body[0], ast.Expr) else 0
            for statement in body[skip:]:
                collect(statement)
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        else:
            collect(node)
    return problems


def test_no_russian_text_in_the_interface() -> None:
    """Русский текст в файле интерфейса — это непереведённая строка.

    Проверка появилась после того, как перевод делался по частям: экраны уже
    были двуязычными, а короткие ответы на нажатия («Недоступно», «Кошелёк
    не найден») оставались русскими, и заметить это можно было только
    глазами — то есть никак. Теперь она охватывает и админ-пульт: он тоже
    интерфейс, просто для одного человека.
    """
    problems = [
        item
        for name in USER_FACING_FILES
        for item in russian_text_in_code(BOT_ROOT / name)
    ]

    assert problems == [], (
        "русский текст остался в интерфейсе: " + ", ".join(problems)
    )


def test_checker_catches_a_stray_russian_string() -> None:
    """Проверка обязана находить именно то, ради чего написана."""
    source = (
        "async def handler(callback):\n"
        '    """Документация — не нарушение."""\n'
        '    await callback.answer("Недоступно")\n'
    )
    path = BOT_ROOT / "handlers" / "проверка.py"
    path.write_text(source, encoding="utf-8")
    try:
        assert russian_text_in_code(path), "русский ответ не найден"
    finally:
        path.unlink()


def test_checker_ignores_logs_and_docstrings() -> None:
    source = (
        '"""Модуль: русский текст здесь законен."""\n'
        "async def handler(callback):\n"
        '    """И здесь."""\n'
        '    logger.warning("русское сообщение в журнал")\n'
        '    return t("alert.unavailable")\n'
    )
    path = BOT_ROOT / "handlers" / "проверка.py"
    path.write_text(source, encoding="utf-8")
    try:
        assert russian_text_in_code(path) == []
    finally:
        path.unlink()


#: Исключения, которые бот показывает человеку дословно
#: (`texts.error_text(str(exc))` в обработчиках). Их текст — интерфейс.
USER_FACING_ERRORS = frozenset(
    {
        "MerchantError",
        "BillingError",
        "WebhookError",
        "AdminError",
        "InvoiceError",
        "AlreadyGrantedError",
        "UnsupportedAddress",
        "UnknownAsset",
        "WebhookUrlRejected",
    }
)

#: Признаки служебного сообщения: имена переменных окружения и путь к
#: документации. Такое сообщение адресовано тому, кто настраивает сервис,
#: а не мерчанту, и переводить его не нужно.
DIAGNOSTIC_MARKERS = ("INVORA_", "docs/")


def russian_error_texts(path: pathlib.Path) -> list[str]:
    """Русский текст в исключениях, которые видит человек."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    problems: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Raise) or not isinstance(node.exc, ast.Call):
            continue
        name = getattr(node.exc.func, "id", None) or getattr(
            node.exc.func, "attr", None
        )
        if name not in USER_FACING_ERRORS:
            continue
        texts = " ".join(
            part.value
            for part in ast.walk(node.exc)
            if isinstance(part, ast.Constant) and isinstance(part.value, str)
        )
        if CYRILLIC.search(texts) and not any(
            marker in texts for marker in DIAGNOSTIC_MARKERS
        ):
            problems.append(f"{path.name}:{node.lineno}")
    return problems


def test_errors_shown_to_people_come_from_the_catalog() -> None:
    """Отказ, который читает мерчант, обязан быть в каталоге.

    ЗАЧЕМ. Бот показывает сообщения сервисов в чате дословно. Английский
    мерчант, добавив неверный адрес, читал «адрес не принят: не похоже на
    адрес Tron» — русский текст в английском интерфейсе. Проверка нашла 34
    таких сообщения в сервисах и 24 в проверке адреса; при этом диагностика
    (недоступный узел, неожиданный ответ) намеренно осталась русской: она
    адресована нам, а не мерчанту, и в чате выглядит как отказ сервиса.
    """
    problems = [
        item
        for path in SRC_ROOT.rglob("*.py")
        if "__pycache__" not in path.parts and "i18n" not in path.parts
        for item in russian_error_texts(path)
    ]

    assert problems == [], (
        "русский текст в отказах, которые видит человек: " + ", ".join(problems)
    )


def test_checker_catches_a_russian_error() -> None:
    """Проверка обязана находить то, ради чего написана."""
    source = 'async def add():\n    raise MerchantError("кошелёк не найден")\n'
    path = SRC_ROOT / "services" / "проверка.py"
    path.write_text(source, encoding="utf-8")
    try:
        assert russian_error_texts(path), "русский отказ не найден"
    finally:
        path.unlink()


def test_checker_allows_operator_diagnostics() -> None:
    """Сообщение про переменную окружения — не для мерчанта."""
    source = (
        "async def add():\n"
        '    raise UnknownAsset("задайте INVORA_TRON_TEST_TOKEN_CONTRACT")\n'
    )
    path = SRC_ROOT / "services" / "проверка.py"
    path.write_text(source, encoding="utf-8")
    try:
        assert russian_error_texts(path) == []
    finally:
        path.unlink()


#: Поля записей, которые ПОКАЗЫВАЮТСЯ человеку позже: описание движения
#: в учёте, ошибка доставки, подробности в журнале пульта, причина отказа.
STORED_FIELDS = ("description", "error", "details")

#: Модули, где такие записи создаются для показа. Список явный, и вот почему:
#: причина события инвойса (`InvoiceEvent.reason` в `matching.py`, `invoices.py`,
#: `confirmer.py`, `reaper.py`) не читается НИ ОДНИМ экраном — проверено
#: поиском по коду. Это след в базе, как строка журнала, и он по-русски
#: осознанно; переводить его значило бы переводить логи.
STORED_TEXT_MODULES = (
    "services/billing.py",
    "services/vault.py",
    "services/admin.py",
    "webhooks/dispatcher.py",
    "workers/delivery.py",
)


def russian_stored_texts(path: pathlib.Path) -> list[str]:
    """Русский текст, который сохраняется в запись и потом показывается."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    problems: list[str] = []
    for node in ast.walk(tree):
        targets: list[tuple[int, ast.AST]] = []
        if isinstance(node, ast.Call):
            targets = [
                (node.lineno, keyword.value)
                for keyword in node.keywords
                if keyword.arg in STORED_FIELDS
            ]
        elif isinstance(node, ast.Assign):
            targets = [
                (node.lineno, node.value)
                for target in node.targets
                if (getattr(target, "attr", None) or getattr(target, "id", None))
                in STORED_FIELDS
            ]
        for lineno, value in targets:
            text = "".join(
                part.value
                for part in ast.walk(value)
                if isinstance(part, ast.Constant) and isinstance(part.value, str)
            )
            if CYRILLIC.search(text):
                problems.append(f"{path.name}:{lineno}")
    return problems


def test_records_shown_later_are_in_the_catalog() -> None:
    """Запись, которую покажут позже, обязана быть в каталоге.

    ЗАЧЕМ ОТДЕЛЬНАЯ ПРОВЕРКА. Такие тексты не отправляются в чат сразу,
    поэтому проверка интерфейса их не видит: строка ложится в базу и
    показывается потом — в учёте, в очереди доставки, в журнале пульта.
    И перевести её потом НЕЛЬЗЯ, текст уже сохранён: либо он записан
    на языке мерчанта сразу, либо останется русским навсегда.
    """
    problems = [
        item
        for name in STORED_TEXT_MODULES
        for item in russian_stored_texts(SRC_ROOT / name)
    ]

    assert problems == [], (
        "русский текст сохраняется в запись, которую покажут позже: "
        + ", ".join(problems)
    )


def test_stored_checker_catches_a_russian_record() -> None:
    source = 'entry = LedgerEntry(description="счёт 123")\n'
    path = SRC_ROOT / "services" / "проверка.py"
    path.write_text(source, encoding="utf-8")
    try:
        assert russian_stored_texts(path), "русская запись не найдена"
    finally:
        path.unlink()


def keys_used_in_code() -> set[str]:
    """Ключи, которые код спрашивает у каталога, — по литералам в вызове `t`.

    Ищется по всему пакету, а не только по боту: сообщения об ошибках в
    сервисах и в цепочках тоже берутся из каталога, и опечатка в ключе там
    дошла бы до человека так же, как в кнопке.
    """
    used: set[str] = set()
    for path in SRC_ROOT.rglob("*.py"):
        if "__pycache__" in path.parts or "i18n" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            # Берутся только вызовы каталога: `t(...)`, `package_title(...)`
            # и то же самое через модуль (`texts.t(...)`). Голое имя `text`
            # сюда НЕ входит: так называется помощник SQLAlchemy, и его
            # `text("SELECT 1")` проверка однажды приняла за ключ каталога —
            # ошибка вылезла, как только поиск расширился на весь пакет.
            name = getattr(node.func, "id", None)
            if name is None:
                owner = getattr(getattr(node.func, "value", None), "id", None)
                name = (
                    getattr(node.func, "attr", None)
                    if owner in {"texts", "i18n", "locales"}
                    else None
                )
            if name not in {"t", "package_title"} or not node.args:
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
