"""Лимит узла (429) не должен превращаться в чтение по блокам.

ЗАЧЕМ. На живом запуске один ответ «слишком много запросов» обернулся
восемью такими же за секунду: проход падал, а следующий переходил на чтение
по блокам — то есть на запрос к каждому блоку. Лимит от этого продлевался
сам собой. Здесь проверяется не «стало меньше запросов», а само правило:
при лимите блоками не читаем вовсе, а проход пропускаем.

Пропуск прохода безопасен по устройству: курсор не сдвигается, значит
платежи из непрочитанных блоков не теряются — их прочитают позже.
"""

from __future__ import annotations

import httpx
import pytest

from invora.chains.tron import TronClient

ADDRESS = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"


def limited_client(paths: list[str]) -> TronClient:
    """Клиент, узел которого отвечает только «слишком много запросов»."""

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(429, json={"error": "Too Many Requests"})

    return TronClient(
        ["https://rpc.example"],
        transport=httpx.MockTransport(handler),
    )


class TestRateLimitIsNotABlockScan:
    async def test_pass_is_skipped_instead_of_read_by_blocks(self) -> None:
        paths: list[str] = []
        client = limited_client(paths)

        result = await client.transfers_in_range(100, 110, {ADDRESS})

        # Проход не прочитан — и это честно сказано наружу.
        assert result.complete is False
        assert result.events == []
        assert result.last_block == 99, "курсор не должен сдвинуться"
        assert result.error

        # Главное: чтения по блокам не было вовсе.
        assert not any("gettransactioninfobyblocknum" in path for path in paths), paths

    async def test_reading_mode_is_not_changed(self) -> None:
        """Лимит — не повод навсегда уходить на медленный путь."""
        client = limited_client([])

        await client.transfers_in_range(100, 110, {ADDRESS})

        assert client.scan_mode == TronClient.SCAN_ADDRESS

    async def test_limit_is_retried_before_giving_up(self) -> None:
        """Короткий лимит пережидается: запрос повторяется, а не падает сразу."""
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            return httpx.Response(429, json={"error": "Too Many Requests"})

        client = TronClient(
            ["https://rpc.example"], transport=httpx.MockTransport(handler)
        )

        with pytest.raises(Exception):
            await client.latest_block()

        # Три попытки на один адрес узла — это и есть «подожди и повтори».
        assert len(paths) == 3, paths

    async def test_other_errors_still_have_the_block_fallback(self) -> None:
        """Обратная сторона: незнакомый сбой по-прежнему пробует блоками.

        Правило сужено до лимита осознанно: если узел сломан иначе, чтение
        блоками остаётся единственным способом что-то прочитать.
        """
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            if "gettransactioninfobyblocknum" in request.url.path:
                return httpx.Response(200, json=[])
            return httpx.Response(500, json={"error": "boom"})

        client = TronClient(
            ["https://rpc.example"], transport=httpx.MockTransport(handler)
        )
        result = await client.transfers_in_range(100, 110, {ADDRESS})

        assert any("gettransactioninfobyblocknum" in path for path in paths), paths
        # И блочное чтение здесь ДОШЛО до конца: подделанный узел на блоках
        # отвечает успешно. Так и должно быть — правило сужено до лимита,
        # а не до «любой сбой».
        assert result.complete is True
