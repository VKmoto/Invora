"""Языки интерфейса: каталоги текстов, выбор языка, определение по клиенту.

ЗАЧЕМ ОТДЕЛЬНЫЙ СЛОЙ. Раньше весь текст бота лежал прямо в коде: в функциях
сборки сообщений, в подписях кнопок, в ответах на нажатия. Добавить второй
язык в таком виде нельзя — пришлось бы переписать каждое место, и не было бы
способа проверить, что перевод полный. Теперь текст живёт отдельно от логики:
в `ru.py` и `en.py` лежат каталоги «ключ → строка», а код спрашивает строку
по ключу.

КАК ДОБАВИТЬ ТРЕТИЙ ЯЗЫК. Положить рядом файл `de.py` с тем же набором
ключей и дописать язык в `CATALOGS`. Больше ничего: проверки полноты
и отсутствия русского текста в чужом каталоге подхватят новый язык сами,
потому что перебирают `CATALOGS`.

ПОЧЕМУ КОНТЕКСТ, А НЕ ПАРАМЕТР. Язык нужен и текстам, и подписям кнопок,
и коротким ответам на нажатия — то есть почти каждой функции интерфейса.
Протаскивать его параметром через все двадцать с лишним обработчиков значило
бы менять каждую подпись и каждый вызов, а забытое место дало бы «русскую
кнопку в английском меню». Язык ставится один раз на апдейт (см.
`bot.middlewares.LanguageMiddleware`) и читается здесь через `ContextVar`:
это безопасно для одновременных задач, потому что у каждой задачи своё
значение контекста.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterator
from contextvars import ContextVar, Token
from importlib import import_module

logger = logging.getLogger(__name__)

#: Язык, который используется, если ни один не определён.
#:
#: Русский, а не английский, по двум причинам: интерфейс писался по-русски,
#: и до появления этой настройки все тексты были русскими — поведение
#: не должно измениться на пустом месте. Английский выбирается ЯВНО,
#: когда язык клиента не русский (см. `language_of`).
DEFAULT_LANGUAGE = "ru"

#: Поддерживаемые языки: код → каталог. Третий язык добавляется сюда же.
CATALOGS = {
    "ru": "invora.i18n.ru",
    "en": "invora.i18n.en",
}

_current: ContextVar[str] = ContextVar("invora_language", default=DEFAULT_LANGUAGE)
_catalogs: dict[str, dict[str, str]] = {}


def catalog_of(code: str | None = None) -> dict[str, str]:
    """Каталог языка. Неизвестный код → язык по умолчанию.

    Каталоги читаются один раз и запоминаются: это статические данные,
    а обращение к тексту происходит на каждое сообщение.
    """
    name = (code or current_language()).strip().lower()
    if name not in CATALOGS:
        name = DEFAULT_LANGUAGE
    if name not in _catalogs:
        module = import_module(CATALOGS[name])
        _catalogs[name] = dict(module.MESSAGES)
    return _catalogs[name]


def current_language() -> str:
    """Язык текущего апдейта."""
    return _current.get()


def set_language(code: str | None) -> Token[str]:
    """Поставить язык обработки. Возвращает признак для отката (для проверок)."""
    name = (code or "").strip().lower()
    return _current.set(name if name in CATALOGS else DEFAULT_LANGUAGE)


def reset_language(token: Token[str]) -> None:
    """Вернуть язык, который был до `set_language`.

    Нужно затем, что апдейты обрабатываются последовательно в одной задаче:
    не вернув значение, английский язык достался бы следующему мерчанту,
    который пишет по-русски.
    """
    _current.reset(token)


@contextlib.contextmanager
def language(code: str | None) -> Iterator[str]:
    """Временно работать на другом языке: `with language("en"): ...`."""
    token = set_language(code)
    try:
        yield current_language()
    finally:
        _current.reset(token)


def language_of(language_code: str | None) -> str:
    """Язык интерфейса по языку клиента Telegram.

    Правило заказчика: русский — русский, любой другой — английский. Код
    клиента приходит вида `ru`, `ru-RU`, `en-GB`, `uk`, и разбирается только
    начало строки: региональные уточнения на выбор языка не влияют.

    Отсутствие кода — тоже «не русский»: Telegram передаёт язык почти всегда,
    но если его нет, международный вариант безопаснее. Украинец или казах
    с пустым кодом получит английский, а не русский наугад.
    """
    return "ru" if (language_code or "").strip().lower().startswith("ru") else "en"


def recipient(stored: str | None) -> str:
    """Язык получателя записи: запомненный у него, а если неизвестен — текущий.

    Нужен там, где текст СОХРАНЯЕТСЯ в базу и показывается потом: описание
    движения в учёте, причина отказа, ошибка доставки. Взять просто текущий
    язык нельзя (запись может делаться воркером, у которого апдейта нет),
    а взять просто запомненный тоже нельзя: у мерчанта, который ещё не писал
    боту, его нет, и тогда правильнее язык того, кто действует сейчас —
    в апдейте это язык клиента.
    """
    name = (stored or "").strip().lower()
    return name if name in CATALOGS else current_language()


def t(key: str, /, **values: object) -> str:
    """Текст по ключу на текущем языке.

    Порядок поиска: текущий язык → русский → сам ключ. Ключ вместо текста
    выглядит в чате как `btn.stats`, и это лучше исключения в обработчике:
    опечатку в ключе находят проверки, а не мерчант в момент оплаты.
    """
    text = catalog_of().get(key)
    if text is None:
        logger.warning("нет текста по ключу %s на языке %s", key, current_language())
        text = catalog_of(DEFAULT_LANGUAGE).get(key)
    if text is None:
        return key
    if not values:
        return text
    try:
        return text.format(**values)
    except (KeyError, IndexError):
        # Шаблон и значения разошлись — показываем как есть и говорим в журнал:
        # текст с фигурными скобками читается, а исключение сорвало бы действие.
        logger.error("шаблон %s не заполнился значениями %s", key, sorted(values))
        return text


def package_title(package_id: str, fallback: str = "") -> str:
    """Название пакета на текущем языке.

    Названия пакетов — тоже текст интерфейса («Старт» / «Start»), поэтому
    лежат в каталоге, а не в расчётах тарифов. В `core/tariffs.py` остаётся
    техническое имя: цены и размеры пакетов не зависят от языка.
    """
    return t(f"package.{package_id}.title") if _has(f"package.{package_id}.title") else fallback


def _has(key: str) -> bool:
    return key in catalog_of()
