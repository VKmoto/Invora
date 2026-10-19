"""Rich-сообщения: сообщение из блоков вместо строки с HTML.

ЗАЧЕМ. Bot API 10.1 (июнь 2026) добавил сообщения из блоков: заголовки,
таблицы, списки, код, сворачиваемые разделы. В HTML ничего этого нет —
таблица превращается в строки «пакет · счетов · цена», а длинное объяснение
не спрятать в «подробнее». Для двух наших экранов это ровно то, чего не
хватало: у «Тарифа» пакеты — таблица по своей природе, у «Помощи» есть
кусок кода и подробности, которые нужны не всем.

ГДЕ ПРИМЕНЯЕМ И ГДЕ НЕТ. Rich-сообщения идут в уведомления владельцу
(сводка, заявка, новый мерчант) и на два экрана бота — «Тариф» и «Помощь».
Платёжные экраны (счёт, карточка оплаты) остаются на HTML: формат новый,
на старых клиентах поведение не проверено, а сломанная карточка счёта
дороже красивой.

ЧТО ЭТО ЗНАЧИТ ДЛЯ МОДЕЛИ ЭКРАНОВ. Rich-сообщение можно ИЗМЕНИТЬ
(`editMessageText` с `rich_message`), поэтому правило «экран один и правится
на месте» сохраняется. `ui` помнит вид экрана, чтобы не пытаться править
rich-сообщение простым текстом и наоборот: такая правка отклоняется, и без
памяти мы платили бы лишним запросом на каждый переход между видами.

ГРАНИЦА АБСТРАКЦИИ. Здесь только сборка блоков: ни базы, ни текстов, ни
решений «что показать». Текст приходит из каталога, как и раньше.
"""

from __future__ import annotations

import html
import re

from aiogram.types import (
    InputRichBlockDetails,
    InputRichBlockParagraph,
    InputRichBlockPreformatted,
    InputRichBlockSectionHeading,
    InputRichBlockTable,
    InputRichMessage,
    RichBlockTableCell,
    RichTextBold,
    RichTextCode,
    RichTextItalic,
)

#: Содержимое экрана или сообщения: обычный текст либо rich-сообщение.
#: Именно этот тип принимают `ui.show_screen`, `ui.safe_edit`, `ui.restart_screen`
#: и рассылка владельцам.
RichContent = InputRichMessage

#: Вид содержимого — им `ui` помнит, чем является текущий экран.
KIND_TEXT = "text"
KIND_RICH = "rich"

#: Теги, которые наши тексты действительно используют. Всё остальное
#: (ссылки, span, br) вырезается: в rich-сообщении у них другая механика,
#: и выдумывать её здесь нельзя — на экранах бота таких тегов нет.
_TAG = re.compile(r"(<[^>]+>)")
_OPEN = {"b": "bold", "strong": "bold", "i": "italic", "em": "italic", "code": "code"}


def kind_of(content: object) -> str:
    """Вид содержимого: rich-сообщение или обычный текст."""
    return KIND_RICH if isinstance(content, InputRichMessage) else KIND_TEXT


def message(*blocks: object) -> InputRichMessage:
    """Собрать rich-сообщение из блоков."""
    return InputRichMessage(blocks=list(blocks))


def heading(text: str, *, size: int = 3) -> InputRichBlockSectionHeading:
    """Заголовок раздела. `size` — уровень, как у заголовков markdown (1–6)."""
    return InputRichBlockSectionHeading(text=text, size=size)


def paragraph(text: object) -> InputRichBlockParagraph:
    """Абзац. Текст может быть строкой или списком кусков разметки."""
    return InputRichBlockParagraph(text=text)  # type: ignore[arg-type]


def preformatted(text: str, *, language: str | None = None) -> InputRichBlockPreformatted:
    """Кусок кода. `language` — подсказка клиенту для подсветки."""
    return InputRichBlockPreformatted(text=text, language=language)


def bold(value: str) -> RichTextBold:
    return RichTextBold(text=value)


def italic(value: str) -> RichTextItalic:
    return RichTextItalic(text=value)


def code(value: str) -> RichTextCode:
    return RichTextCode(text=value)


def strip_tags(text: str) -> str:
    """Текст без разметки — для заголовков и сравнений."""
    return html.unescape(_TAG.sub("", text)).strip()


def from_html(text: str) -> list[object]:
    """Разметку нашего вида — в набор кусков rich-текста.

    ЗАЧЕМ. Каталог текстов написан под HTML: `<b>`, `<i>`, `<code>`. Чтобы
    показать те же строки rich-экран, их не надо переводить заново — надо
    превратить разметку в куски. Иначе каждый экран пришлось бы дублировать
    в каталоге, и две копии одного текста разошлись бы при первой правке.

    ЧТО ПОНИМАЕТ: `b`/`strong`, `i`/`em`, `code`, в том числе вложенные.
    Чего не понимает — вырезает (теги ссылок, span, br): на экранах бота
    их нет, а притворяться, что мы их поддерживаем, опаснее, чем убрать.
    """
    runs: list[object] = []
    stack: list[tuple[str, str]] = []
    buffer: list[str] = []

    def flush() -> None:
        if not buffer:
            return
        chunk = "".join(buffer)
        buffer.clear()
        value: object = html.unescape(chunk)
        if not value:
            return
        for style in reversed([style for _, style in stack]):
            value = _wrap(style, value)
        runs.append(value)

    for token in _TAG.split(text):
        if not token:
            continue
        if token.startswith("<") and token.endswith(">"):
            flush()
            name = token[1:-1].strip().lower()
            if name.startswith("/"):
                closing = name[1:]
                if stack and stack[-1][0] == closing:
                    stack.pop()
            elif name in _OPEN:
                stack.append((name, _OPEN[name]))
            # Неизвестный тег — просто вырезаем, текст внутри остаётся.
        else:
            buffer.append(token)
    flush()
    return runs


def _wrap(style: str, value: object) -> object:
    if style == "bold":
        return RichTextBold(text=value)  # type: ignore[arg-type]
    if style == "italic":
        return RichTextItalic(text=value)  # type: ignore[arg-type]
    return RichTextCode(text=value)  # type: ignore[arg-type]


def paragraph_html(text: str) -> InputRichBlockParagraph:
    """Абзац из строки с нашей разметкой."""
    return paragraph(from_html(text) or "")


def heading_text(text: str, *, size: int = 3) -> InputRichBlockSectionHeading:
    """Заголовок из строки: разметка снимается, заголовок и так выделен."""
    return heading(strip_tags(text), size=size)


def blocks_from_text(text: str) -> list[object]:
    """Готовый текст каталога — в абзацы по пустой строке.

    Нужен там, где текст уже собран целиком (уведомление из одного шаблона):
    разбивать его на блоки руками значило бы повторять разбиение в каждом
    сообщении. Одиночные переводы строк остаются внутри абзаца — так
    «подпись: значение» на следующей строке и задумывалась.
    """
    return [
        paragraph_html(part)
        for part in text.split("\n\n")
        if part.strip()
    ]


def table(
    rows: list[tuple[str, ...]],
    *,
    headers: tuple[str, ...] | None = None,
    caption: str | None = None,
    compact: bool = True,
) -> InputRichBlockTable:
    """Таблица «строка — кортеж ячеек».

    Заголовки — отдельная строка сверху и помечены `is_header`: без этого
    клиент не отличит шапку от данных, и таблица читается как список.
    """
    cells: list[list[RichBlockTableCell]] = []
    if headers:
        cells.append([_cell(value, header=True) for value in headers])
    for row in rows:
        cells.append([_cell(value) for value in row])
    return InputRichBlockTable(
        cells=cells,
        is_bordered=True,
        is_striped=True,
        is_compact=compact,
        caption=caption,
    )


def _cell(value: str, *, header: bool = False) -> RichBlockTableCell:
    return RichBlockTableCell(
        align="left",
        valign="middle",
        text=value,
        is_header=header,
    )


def details(
    summary: str, *blocks: object, open: bool = False
) -> InputRichBlockDetails:
    """Сворачиваемый раздел: заголовок виден, содержимое — по нажатию.

    Ровно то, чего не хватало «Помощи»: порядок подключения нужен всем, а
    разбор подписи — только тем, кто уже пишет обработчик.
    """
    return InputRichBlockDetails(
        summary=summary, blocks=list(blocks), is_open=open  # type: ignore[arg-type]
    )


def plain_text(content: object) -> str:
    """Весь текст сообщения, без разметки и без структуры.

    Нужен там, где содержимое надо СРАВНИТЬ ЦЕЛИКОМ, а не показать: в
    проверках («в сообщении есть название сервиса и ссылка») и в журнале,
    когда rich-сообщение попадает в строку лога.

    ВАЖНА ГРАНИЦА СТРОК. Куски внутри одного абзаца («С заполненной
    заявкой: » и «2») — это ОДНА строка, а блоки и строки таблицы — разные.
    Поэтому куски склеиваются без разделителя, а блоки идут через перевод
    строки: иначе «…: 2» распадалось бы на две строки, и проверка не нашла бы
    очевидного текста.
    """
    blocks = getattr(content, "blocks", None)
    if blocks is None:
        return _inline_text(content)
    return "\n".join(_block_text(block) for block in blocks)


def _block_text(block: object) -> str:
    """Текст одного блока. Таблица — строки через перевод, ячейки через « | »."""
    cells = getattr(block, "cells", None)
    if cells:
        return "\n".join(
            " | ".join(_inline_text(cell.text) for cell in row) for row in cells
        )
    items = getattr(block, "items", None)
    if items:
        return "\n".join(_block_text(item) for item in items)
    summary = getattr(block, "summary", None)
    if summary is not None:
        nested = getattr(block, "blocks", None) or []
        parts = [_inline_text(summary)]
        parts.extend(_block_text(item) for item in nested)
        return "\n".join(part for part in parts if part)
    return _inline_text(getattr(block, "text", ""))


def _inline_text(value: object) -> str:
    """Текст внутри строки: куски склеиваются без разделителя."""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return "".join(_inline_text(item) for item in value)
    text = getattr(value, "text", None)
    if text is not None:
        return _inline_text(text)
    return ""
