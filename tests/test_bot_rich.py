"""Rich-сообщения: сборка блоков, разбор разметки и память вида экрана.

ЗАЧЕМ ОТДЕЛЬНЫЕ ПРОВЕРКИ. Rich-сообщения — новый способ показать экран
(Bot API 10.1), и ошибка здесь видна только глазами в Telegram: собранное
сообщение просто не отправится или отправится пустым. Поэтому проверяется
три вещи, каждая из которых уже стоила бы разбора:

  * наша разметка (`<b>`, `<code>`, `<i>`) превращается в куски, а не
    остаётся текстом с тегами;
  * текст сообщения можно получить ЦЕЛИКОМ — для сравнений и журнала;
  * `ui` помнит, какого вида экран сейчас на месте, и не пытается править
    rich-сообщение простым текстом.
"""

from __future__ import annotations

from aiogram.types import (
    InputRichBlockParagraph,
    InputRichBlockSectionHeading,
    InputRichMessage,
    RichBlockTableCell,
    RichTextBold,
    RichTextCode,
)

from invora.bot import rich, ui
from tests.bot_fakes import FakeMessage


class TestFromHtml:
    """Разметка каталога — в куски rich-текста."""

    def test_plain_text_stays_one_run(self) -> None:
        assert rich.from_html("просто текст") == ["просто текст"]

    def test_bold_and_code_become_runs(self) -> None:
        runs = rich.from_html("Тариф: <b>1 из 50</b> и <code>X-Invora</code>")

        assert runs[0] == "Тариф: "
        assert isinstance(runs[1], RichTextBold)
        assert runs[1].text == "1 из 50"
        assert isinstance(runs[3], RichTextCode)
        assert runs[3].text == "X-Invora"

    def test_entities_are_unescaped(self) -> None:
        """В каталоге `&lt;ключ&gt;` — это символы `<ключ>`, а не тег."""
        assert rich.from_html("&lt;ключ&gt; &amp; всё") == ["<ключ> & всё"]

    def test_nested_tags_are_wrapped_inside(self) -> None:
        """Вложенность сохраняется: курсив внутри жирного — не два куска жирного."""
        runs = rich.from_html("<b>важно: <i>очень</i></b>")

        assert isinstance(runs[0], RichTextBold)
        assert runs[0].text == "важно: "
        assert isinstance(runs[1], RichTextBold)
        inner = runs[1].text
        assert isinstance(inner, type(rich.italic("x")))
        assert inner.text == "очень"

    def test_unknown_tags_are_dropped_but_text_survives(self) -> None:
        assert rich.from_html('<a href="https://x">ссылка</a>') == ["ссылка"]


class TestBlocks:
    def test_heading_from_a_bold_line(self) -> None:
        """Заголовок снимает разметку: он и так выделен."""
        block = rich.heading_text("<b>Как это работает</b>")

        assert isinstance(block, InputRichBlockSectionHeading)
        assert block.text == "Как это работает"
        assert block.size == 3

    def test_paragraph_keeps_code_runs(self) -> None:
        block = rich.paragraph_html("событие <code>payment.reverted</code>")

        assert isinstance(block, InputRichBlockParagraph)
        assert isinstance(block.text, list)
        assert any(isinstance(run, RichTextCode) for run in block.text)

    def test_table_marks_the_header_row(self) -> None:
        block = rich.table(
            [("Старт", "500", "5 USDT")],
            headers=("Пакет", "Счетов", "Цена"),
        )

        assert len(block.cells) == 2
        assert all(cell.is_header for cell in block.cells[0])
        assert isinstance(block.cells[1][0], RichBlockTableCell)
        assert block.cells[1][0].text == "Старт"
        assert block.cells[1][0].align == "left"

    def test_blocks_from_text_splits_on_a_blank_line(self) -> None:
        blocks = rich.blocks_from_text("Заголовок\n\nпервый абзац\n\nвторой")

        assert len(blocks) == 3
        assert rich.plain_text(rich.message(*blocks)) == (
            "Заголовок\nпервый абзац\nвторой"
        )


class TestPlainText:
    def test_inline_runs_are_joined_without_a_separator(self) -> None:
        """Куски одного абзаца — одна строка, иначе «…: 2» рассыпается."""
        message = rich.message(
            rich.paragraph(["С заполненной заявкой: ", rich.bold("2")])
        )

        assert rich.plain_text(message) == "С заполненной заявкой: 2"

    def test_blocks_are_separated_by_a_newline(self) -> None:
        message = rich.message(rich.paragraph("первый"), rich.paragraph("второй"))

        assert rich.plain_text(message) == "первый\nвторой"

    def test_table_rows_and_cells_are_readable(self) -> None:
        message = rich.message(rich.table([("Старт", "5")], headers=("Пакет", "Цена")))

        text = rich.plain_text(message)

        assert text.splitlines()[0] == "Пакет | Цена"
        assert text.splitlines()[1] == "Старт | 5"


class TestScreenKindMemory:
    """`ui` помнит вид экрана: rich правится иначе, чем текст."""

    async def test_rich_screen_is_edited_in_place(self) -> None:
        message = FakeMessage()
        first = rich.message(rich.paragraph("раз"))
        second = rich.message(rich.paragraph("два"))

        await ui.show_screen(message, first)
        await ui.show_screen(message, second)

        # Отправлено одно rich-сообщение, второе — правка того же.
        assert len(message.bot.rich) == 1
        assert message.bot.edited[-1][2] is second
        assert ui.known_screen_kind(message.chat.id) == rich.KIND_RICH

    async def test_switch_between_kinds_shows_a_new_screen(self) -> None:
        """Править rich обычным текстом нельзя — показываем новый экран."""
        message = FakeMessage()
        await ui.show_screen(message, rich.message(rich.paragraph("богато")))
        rich_screen_id = ui.known_screen(message.chat.id)

        await ui.show_screen(message, "обычный текст")

        assert ui.known_screen_kind(message.chat.id) == rich.KIND_TEXT
        assert message.sent[-1].text == "обычный текст"
        assert (message.chat.id, rich_screen_id) in message.bot.deleted

    async def test_rich_screen_has_its_own_kind_after_a_text_edit(self) -> None:
        message = FakeMessage()
        await ui.safe_edit(message, "текст")
        assert ui.known_screen_kind(message.chat.id) == rich.KIND_TEXT

        await ui.safe_edit(message, rich.message(rich.paragraph("богато")))

        assert ui.known_screen_kind(message.chat.id) == rich.KIND_RICH
        assert isinstance(message.bot.rich[-1][1], InputRichMessage)
