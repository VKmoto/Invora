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

from invora.chains.base import ChainError
from invora.chains.tron import TronClient

ADDRESS = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
GRID = "https://api.trongrid.io"
PUBLIC = "https://tron-rpc.publicnode.com"


class TestApiKeyGoesOnlyToTronGrid:
    """Ключ TronGrid не уходит на чужие узлы.

    ЗАЧЕМ. Заголовок `TRON-PRO-API-KEY` ставился на ЛЮБОЙ узел из списка.
    Пока в списке был один TronGrid, это было незаметно; как только в блочный
    список добавляются чужие узлы (а без них вечером не обойтись — у бесплатных
    выбирается суточная квота), ключ начал бы уезжать третьим лицам. Ключ
    открывает платную квоту владельца, поэтому это не косметика.
    """

    def test_key_is_sent_to_trongrid(self) -> None:
        client = TronClient([GRID], api_key="secret-key", block_rpc_urls=[PUBLIC])
        headers = client._headers(GRID + "/wallet/getnowblock")  # noqa: SLF001
        assert headers["TRON-PRO-API-KEY"] == "secret-key"

    def test_key_is_not_sent_to_a_third_party_node(self) -> None:
        client = TronClient([GRID], api_key="secret-key", block_rpc_urls=[PUBLIC])
        headers = client._headers(PUBLIC + "/wallet/getnowblock")  # noqa: SLF001
        assert "TRON-PRO-API-KEY" not in headers

    def test_without_a_key_there_is_nothing_to_leak(self) -> None:
        client = TronClient([GRID], block_rpc_urls=[PUBLIC])
        headers = client._headers(GRID + "/wallet/getnowblock")  # noqa: SLF001
        assert "TRON-PRO-API-KEY" not in headers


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


class TestLimitIsNotHiddenByAnotherProvider:
    """Лимит не должен пропадать из-за соседнего узла.

    ЖИВОЙ СЛУЧАЙ, ради которого эта проверка и написана. В списке узлов
    стояли TronGrid и обычный JSON-RPC узел. TronGrid отвечал «слишком много
    запросов», соседний узел на адресный запрос отвечал «не поддерживаю
    такой путь» (404). Перебор узлов перезаписывал последнюю ошибку, и код
    считал причиной «адресный метод недоступен», а не лимит.

    Следствие было дорогим: правило «при лимите блоками не читаем»
    не срабатывало, и один лимит превращался в штурм узла чтением блоков —
    а тот продлевал лимит. Поэтому здесь проверяются оба свойства сразу:
    причина названа верно И блоками не читаем.
    """

    @staticmethod
    def _client(paths: list[str]) -> TronClient:
        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            if "trongrid" in str(request.url):
                return httpx.Response(429, json={"error": "limit"})
            # Обычный JSON-RPC узел: адресные методы TronGrid не поддерживает.
            return httpx.Response(404, json={"error": "not supported"})

        return TronClient(
            ["https://api.trongrid.io", "https://tron-rpc.publicnode.com"],
            transport=httpx.MockTransport(handler),
        )

    async def test_cause_is_named_and_blocks_are_not_read(self) -> None:
        paths: list[str] = []
        client = self._client(paths)

        result = await client.transfers_in_range(100, 110, {ADDRESS})

        assert result.complete is False, "проход должен быть пропущен, а не прочитан"
        assert result.last_block == 99, "курсор не двигается через непрочитанное"
        # Причина названа лимитом, хотя последним отвечал другой узел.
        assert "лимит" in (result.error or ""), result.error
        # И главное: блочного чтения не было.
        assert not any("gettransactioninfobyblocknum" in path for path in paths), paths

    async def test_error_message_survives_the_provider_rotation(self) -> None:
        """Текст ошибки не должен подменяться ответом соседнего узла."""
        client = self._client([])

        with pytest.raises(ChainError) as exc:
            await client.latest_block()

        text = str(exc.value)
        assert "лимит" in text, text
        # Исходная формулировка сохранена: на неё смотрят другие проверки.
        assert text.startswith("все Tron RPC недоступны"), text


class TestLimitOnTheAddressEndpointOnly:
    """Лимит может прийти ТОЛЬКО от адресных методов — и обязан быть узнан.

    ЗАЧЕМ ОТДЕЛЬНАЯ ПРОВЕРКА. Квота TronGrid считается по методам: обычный
    запрос узла (`getblockbynum`) ещё отвечает, а `/v1/accounts/…` уже просит
    подождать. В этом случае до правила «при лимите блоками не читаем» дело
    не доходило: ответ на GET выглядел обычным сбоем, проход уходил читать
    блоки, и лимит продлевался сам собой — то есть ровно то, ради чего
    правило и написано.

    Проверяются оба свойства сразу: причина названа лимитом И блоками не читаем.
    """

    @staticmethod
    def _client(paths: list[str]) -> TronClient:
        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            if request.url.path.startswith("/v1/accounts/"):
                return httpx.Response(429, json={"error": "limit"})
            if request.url.path.endswith("getblockbynum"):
                # Границы окна читаются: именно поэтому до адресного запроса
                # дело доходит, а лимит приходит уже от него.
                return httpx.Response(
                    200,
                    json={
                        "block_header": {"raw_data": {"timestamp": 1_700_000_000_000}},
                        "blockID": "ab" * 32,
                    },
                )
            return httpx.Response(200, json=[])

        return TronClient(
            ["https://api.trongrid.io"], transport=httpx.MockTransport(handler)
        )

    async def test_pass_is_skipped_and_blocks_are_not_read(self) -> None:
        paths: list[str] = []
        client = self._client(paths)

        result = await client.transfers_in_range(100, 110, {ADDRESS})

        assert result.complete is False, "проход должен быть пропущен"
        assert result.last_block == 99, "курсор не двигается через непрочитанное"
        assert "лимит" in (result.error or ""), result.error
        assert not any("gettransactioninfobyblocknum" in path for path in paths), paths
        # Адресный запрос был — иначе проверять нечего.
        assert any(path.startswith("/v1/accounts/") for path in paths), paths


class TestBlockModeAvoidsTheLimitedEndpoint:
    """В блочном режиме адресные методы TronGrid не вызываются вовсе.

    На этом основан рабочий обход исчерпанной суточной квоты: квота считается
    по методам `/v1/accounts/…`, а обычные методы узла (`getblockbynum`,
    `gettransactioninfobyblocknum`) публичные узлы отдают без ключа. Поэтому
    `INVORA_TRON_SCAN_MODE=block` возвращает приём платежей, пока квота
    восстанавливается.

    Проверка закрепляет именно это: ни одного обращения к адресному пути.
    Иначе совет «поставьте block» однажды перестанет работать, а мы узнаем
    об этом от клиента.
    """

    async def test_no_address_requests_in_block_mode(self) -> None:
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            if request.url.path.startswith("/v1/accounts/"):
                return httpx.Response(429, json={"error": "limit"})
            if request.url.path.endswith("gettransactioninfobyblocknum"):
                return httpx.Response(200, json=[])
            return httpx.Response(200, json={})

        client = TronClient(
            ["https://api.trongrid.io"],
            transport=httpx.MockTransport(handler),
            scan_mode=TronClient.SCAN_BLOCK,
        )

        result = await client.transfers_in_range(100, 110, {ADDRESS})

        assert client.scan_mode == TronClient.SCAN_BLOCK
        assert not any(path.startswith("/v1/accounts/") for path in paths), paths
        assert any("gettransactioninfobyblocknum" in path for path in paths), paths
        # Диапазон прочитан: блочный путь доступен, несмотря на лимит адресного.
        assert result.complete is True

    async def test_coin_search_does_not_touch_the_limited_node(self) -> None:
        """Поиск монеты сети в блочном режиме к адресному узлу не ходит.

        Полнота поиска монеты сети здесь сознательно принесена в жертву:
        блочный режим включают, когда адресные методы упёрлись в квоту,
        и стучаться туда за дополнительной функцией — значит продлевать
        лимит, из-за которого режим и переключили.
        """
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            return httpx.Response(200, json={})

        client = TronClient(
            ["https://api.trongrid.io"],
            transport=httpx.MockTransport(handler),
            scan_mode=TronClient.SCAN_BLOCK,
        )

        events = await client.native_transfers_in_range(100, 110, {ADDRESS})

        assert events == []
        assert paths == [], f"в блочном режиме узел опрошен зря: {paths}"

    async def test_block_reading_uses_only_the_block_nodes(self) -> None:
        """Блочное чтение не обращается к адресному узлу вовсе.

        Правило «в блочный список уходит всё, кроме `/v1/…`» появилось не
        сразу: сначала туда уходил только `gettransactioninfobyblocknum`,
        а `getblockbynum` продолжал выбивать квоту адресного узла. В живом
        логе это выглядело как десятки ответов 429 на `getblockbynum` при
        работающем втором узле — то есть блочный режим не помогал от того,
        ради чего его включали.

        Здесь проверяется не отдельный метод, а САМО ПРАВИЛО: у адресного
        узла в блочном режиме не должно быть ни одного запроса.
        """
        seen: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.url.host, request.url.path))
            if request.url.path.endswith("gettransactioninfobyblocknum"):
                return httpx.Response(200, json=[])
            return httpx.Response(200, json={})

        client = TronClient(
            ["https://api.trongrid.io"],
            block_rpc_urls=["https://tron-rpc.publicnode.com"],
            transport=httpx.MockTransport(handler),
        )

        await client.transfers_in_range(100, 110, {ADDRESS})

        assert seen, "ни одного запроса — проверять нечего"
        address_node = [path for host, path in seen if "trongrid" in host]
        assert address_node == [], f"блочное чтение ушло в адресный узел: {address_node}"
        assert any(
            "getblockbynum" in path for _host, path in seen
        ), f"границы окна не читались: {seen}"
