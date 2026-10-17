"""Платёжные ссылки кошельков: шаблоны, единицы суммы, вид ссылки.

Проверки написаны на ТОЧНЫЕ строки, а не на «содержит адрес»: ссылка — это
контракт с кошельком покупателя, и ошибка в одном символе означает, что деньги
уйдут не туда или не туда уйдёт не та сумма. Отдельно проверяются единицы:
в EIP-681 сумма атомарная (wei), в Solana Pay — человеческая (токены).
Перепутать их — самая дорогая из возможных ошибок здесь: покупатель увидит
в кошельке сумму в 10^18 раз меньше и либо отправит её, либо не поймёт.
"""

from __future__ import annotations

import pytest

from invora.chains.base import NATIVE_CONTRACT
from invora.core.payment_links import (
    PaymentLink,
    button_links,
    erc20_transfer_calldata,
    links_as_dict,
    payment_links,
)

BSC_USDT = "0x55d398326f99059ff775485246999027b3197955"
TRON_USDT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
TON_USDT = "EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs"
SOL_USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
EVM_ADDRESS = "0x650b5e446edabad7eba7fa7bb2f6119b2630bfbb"
TRON_ADDRESS = "TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ"
TON_ADDRESS = "EQD__________________________________________1"
SOL_ADDRESS = "mvines9iiHiQTysrwkJjGf2gb9Ex9jXJX8ns3qwf2kN"


def only(wallet: str, links: list[PaymentLink]) -> str:
    found = [link.url for link in links if link.wallet == wallet]
    assert len(found) == 1, f"ссылка {wallet} не одна: {found}"
    return found[0]


class TestEvm:
    """BSC: EIP-681 и Trust Wallet."""

    def test_token_transfer_uses_atomic_amount(self) -> None:
        """ERC-20: сумма в `uint256` — атомарные единицы, а не токены."""
        links = payment_links(
            network="bsc",
            contract=BSC_USDT,
            address=EVM_ADDRESS,
            amount_raw=10_500_000_000_000_000_000,  # 10.5 USDT
            decimals=18,
        )
        assert only("eip681", links) == (
            f"ethereum:{BSC_USDT}@56/transfer"
            f"?address={EVM_ADDRESS}&uint256=10500000000000000000"
        )

    def test_native_transfer_uses_value_parameter(self) -> None:
        links = payment_links(
            network="bsc",
            contract=NATIVE_CONTRACT,
            address=EVM_ADDRESS,
            amount_raw=500_000_000_000_000_000,  # 0.5 BNB
            decimals=18,
        )
        assert only("eip681", links) == (
            f"ethereum:{EVM_ADDRESS}@56?value=500000000000000000"
        )

    def test_chain_id_is_always_present(self) -> None:
        """Сеть в ссылке названа всегда — но разными средствами.

        Без chain_id кошелёк возьмёт свою текущую сеть, и платёж уйдёт не
        в BSC. У EIP-681 это `@56`, у Trust Wallet — код актива в UAI
        (`c20000714`): одна и та же мысль, два разных поля.
        """
        links = payment_links(
            network="bsc",
            contract=BSC_USDT,
            address=EVM_ADDRESS,
            amount_raw=1,
            decimals=18,
        )
        for link in links:
            if link.wallet in {"metamask", "eip681"}:
                assert "@56" in link.url
            elif link.wallet in {"trust", "trust_web"}:
                assert "c20000714" in link.url
            else:
                # Coinbase Wallet носит сеть ВНУТРИ нагрузки prolink
                # (`chainId: 0x38`), а не в адресе ссылки: это проверяется
                # отдельно, в TestCoinbase.
                assert link.wallet == "coinbase"

    def test_trust_link_carries_asset_and_human_amount(self) -> None:
        links = payment_links(
            network="bsc",
            contract=BSC_USDT,
            address=EVM_ADDRESS,
            amount_raw=10_500_000_000_000_000_000,
            decimals=18,
        )
        # Схема Trust ведёт на экран отправки, а https-ссылка — на страницу
        # загрузки с попыткой перенаправить. Живая проверка 17.10 показала
        # разницу: https открыла кошелёк на начальном экране.
        assert only("trust", links) == (
            f"trust://send?asset=c20000714_t{BSC_USDT}"
            f"&address={EVM_ADDRESS}&amount=10.500000000000000000"
        )
        assert only("trust_web", links) == (
            "https://link.trustwallet.com/send"
            f"?asset=c20000714_t{BSC_USDT}"
            f"&address={EVM_ADDRESS}&amount=10.500000000000000000"
        )

    def test_metamask_has_its_own_https_link(self) -> None:
        """MetaMask: https-ссылка вместо схемы — её можно поставить кнопкой.

        `ethereum:` (EIP-681) кнопкой не ставится, а официальная
        `link.metamask.io` — ставится, и сама переключает сеть по chainId.
        """
        links = payment_links(
            network="bsc",
            contract=NATIVE_CONTRACT,
            address=EVM_ADDRESS,
            amount_raw=500_000_000_000_000_000,  # 0.5 BNB
            decimals=18,
        )
        assert only("metamask", links) == (
            f"https://link.metamask.io/send/{EVM_ADDRESS}@56"
            "?value=500000000000000000"
        )
        assert only("eip681", links) == (
            f"ethereum:{EVM_ADDRESS}@56?value=500000000000000000"
        )

    def test_metamask_token_link_uses_transfer_path(self) -> None:
        links = payment_links(
            network="bsc",
            contract=BSC_USDT,
            address=EVM_ADDRESS,
            amount_raw=10_500_000_000_000_000_000,
            decimals=18,
        )
        assert only("metamask", links) == (
            f"https://link.metamask.io/send/{BSC_USDT}@56/transfer"
            f"?address={EVM_ADDRESS}&uint256=10500000000000000000"
        )


class TestCoinbase:
    """Coinbase Wallet: Prolinks — base64url от JSON-RPC `wallet_sendCalls`."""

    #: Пример ИЗ ДОКУМЕНТАЦИИ Coinbase: перевод 5 USDC на Base
    #: (контракт 0x8335…2913, получатель 0xfe21…6e51). Наше кодирование
    #: обязано совпасть с их строкой символ в символ.
    DOC_TOKEN = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
    DOC_RECIPIENT = "0xfe21034794a5a574b94fe4fdfd16e005f1c96e51"
    DOC_CALLDATA = (
        "0xa9059cbb"
        "000000000000000000000000fe21034794a5a574b94fe4fdfd16e005f1c96e51"
        "00000000000000000000000000000000000000000000000000000000004c4b40"
    )

    def test_calldata_matches_the_documented_example(self) -> None:
        from invora.core.payment_links import erc20_transfer_calldata

        assert (
            erc20_transfer_calldata(self.DOC_RECIPIENT, 5_000_000)
            == self.DOC_CALLDATA
        )

    def test_prolink_is_base64url_of_the_payload(self) -> None:
        import base64
        import json
        from urllib.parse import parse_qs, urlsplit

        links = payment_links(
            network="bsc",
            contract=BSC_USDT,
            address=EVM_ADDRESS,
            amount_raw=10_500_000_000_000_000_000,
            decimals=18,
        )
        url = only("coinbase", links)
        assert url.startswith("https://wallet.coinbase.com/base-pay?prolink=")

        payload = parse_qs(urlsplit(url).query)["prolink"][0]
        # Добивка `=` не шлётся: так строка короче, а декодер обязан её принять.
        raw = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        body = json.loads(raw)

        assert body["method"] == "wallet_sendCalls"
        call = body["params"][0]
        assert call["version"] == "1.0"
        assert call["chainId"] == "0x38"  # BSC
        assert call["calls"][0]["to"] == BSC_USDT
        assert call["calls"][0]["data"] == erc20_transfer_calldata(
            EVM_ADDRESS, 10_500_000_000_000_000_000
        )

    def test_native_transfer_uses_value_without_data(self) -> None:
        import base64
        import json
        from urllib.parse import parse_qs, urlsplit

        links = payment_links(
            network="bsc",
            contract=NATIVE_CONTRACT,
            address=EVM_ADDRESS,
            amount_raw=500_000_000_000_000_000,
            decimals=18,
        )
        url = only("coinbase", links)
        payload = parse_qs(urlsplit(url).query)["prolink"][0]
        body = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        transfer = body["params"][0]["calls"][0]

        assert transfer == {
            "to": EVM_ADDRESS,
            "value": hex(500_000_000_000_000_000),
        }
        assert "data" not in transfer


class TestSolana:
    def test_amount_is_human_not_lamports(self) -> None:
        """Solana Pay принимает токены, а не лампорты: иначе сумма в 10^6 раз меньше."""
        links = payment_links(
            network="solana",
            contract=SOL_USDC,
            address=SOL_ADDRESS,
            amount_raw=10_004_271,  # 10.004271 USDC
            decimals=6,
        )
        assert only("solana_pay", links) == (
            f"solana:{SOL_ADDRESS}?amount=10.004271&spl-token={SOL_USDC}"
        )

    def test_native_sol_has_no_mint(self) -> None:
        links = payment_links(
            network="solana",
            contract=NATIVE_CONTRACT,
            address=SOL_ADDRESS,
            amount_raw=1_500_000_000,  # 1.5 SOL
            decimals=9,
        )
        assert only("solana_pay", links) == f"solana:{SOL_ADDRESS}?amount=1.500000000"


class TestTon:
    def test_native_transfer_uses_nanocoins(self) -> None:
        links = payment_links(
            network="ton",
            contract=NATIVE_CONTRACT,
            address=TON_ADDRESS,
            amount_raw=1_500_000_000,  # 1.5 TON
            decimals=9,
        )
        assert only("tonkeeper", links) == (
            f"https://app.tonkeeper.com/transfer/{TON_ADDRESS}?amount=1500000000"
        )
        assert only("ton", links) == (
            f"ton://transfer/{TON_ADDRESS}?amount=1500000000"
        )

    def test_jetton_transfer_names_the_master_contract(self) -> None:
        links = payment_links(
            network="ton",
            contract=TON_USDT,
            address=TON_ADDRESS,
            amount_raw=10_500_000,  # 10.5 USDT
            decimals=6,
        )
        assert only("tonkeeper", links) == (
            f"https://app.tonkeeper.com/transfer/{TON_ADDRESS}"
            f"?jetton={TON_USDT}&amount=10500000"
        )


class TestTron:
    def test_trust_link_uses_tron_asset_code(self) -> None:
        """`c195` — код Tron у Trust Wallet; в их документации он на нашем же USDT."""
        links = payment_links(
            network="tron",
            contract=TRON_USDT,
            address=TRON_ADDRESS,
            amount_raw=10_004_271,  # 10.004271 USDT
            decimals=6,
        )
        assert only("trust", links) == (
            f"trust://send?asset=c195_t{TRON_USDT}"
            f"&address={TRON_ADDRESS}&amount=10.004271"
        )
        assert only("trust_web", links) == (
            "https://link.trustwallet.com/send"
            f"?asset=c195_t{TRON_USDT}"
            f"&address={TRON_ADDRESS}&amount=10.004271"
        )

    def test_no_standard_scheme_is_invented(self) -> None:
        """Своего стандарта ссылки у Tron нет — выдумывать его мы не будем.

        Остаются две формы одного кошелька: схема Trust (ведёт на отправку)
        и https-ссылка (страница загрузки). Ничего третьего не изобретаем.
        """
        links = payment_links(
            network="tron",
            contract=TRON_USDT,
            address=TRON_ADDRESS,
            amount_raw=1,
            decimals=6,
        )
        assert [link.wallet for link in links] == ["trust", "trust_web"]


class TestLinkKind:
    """Что можно кнопкой, а что только текстом или QR."""

    def test_schemes_are_not_button_ready(self) -> None:
        """Telegram отклоняет кнопку с `ethereum:` или `solana:`.

        Признак берётся из самого объекта (`is_button_ready`), а не из вида
        строки: `ton://transfer/...` тоже содержит «://», но кнопкой не
        ставится — Telegram принимает лишь http(s) и tg. Ровно на этой
        ошибке я и споткнулся, написав проверку по подстроке.
        """
        for network, contract in (
            ("bsc", NATIVE_CONTRACT),
            ("solana", NATIVE_CONTRACT),
            ("ton", NATIVE_CONTRACT),
        ):
            links = payment_links(
                network=network,
                contract=contract,
                address=EVM_ADDRESS,
                amount_raw=1,
                decimals=18,
            )
            schemes = [link for link in links if not link.is_button_ready]
            assert schemes, f"в сети {network} нет ни одной схемы"
            for link in schemes:
                assert not link.url.startswith("https://")

    def test_every_network_has_a_button_link(self) -> None:
        """Там, где мы принимаем крипту, должна быть хотя бы одна кнопка.

        Кроме Tron: у него нет ни своего стандарта ссылки, ни https-формы
        от производителя — там остаётся Trust Wallet, и это тоже кнопка.
        """
        for network in ("bsc", "ton", "tron"):
            links = payment_links(
                network=network,
                contract=NATIVE_CONTRACT,
                address=EVM_ADDRESS,
                amount_raw=1,
                decimals=18,
            )
            assert button_links(links), f"в сети {network} нет ссылки для кнопки"

    def test_button_links_are_https_only(self) -> None:
        links = payment_links(
            network="bsc",
            contract=BSC_USDT,
            address=EVM_ADDRESS,
            amount_raw=1,
            decimals=18,
        )
        for link in button_links(links):
            assert link.url.startswith("https://")

    def test_unknown_network_gives_nothing(self) -> None:
        """Пустой список честнее выдуманной ссылки, ведущей не туда."""
        assert (
            payment_links(
                network="что-то-новое",
                contract=NATIVE_CONTRACT,
                address=EVM_ADDRESS,
                amount_raw=1,
                decimals=6,
            )
            == []
        )


class TestApiResponse:
    """Ссылки попадают в JSON ответа API — это то, ради чего всё и делается."""

    @staticmethod
    def _invoice(**overrides):  # noqa: ANN202, ANN003 — ORM-объект в памяти
        from datetime import datetime, timedelta, timezone

        from invora.db.models import Invoice, InvoiceStatus

        now = datetime.now(timezone.utc)
        fields = {
            "public_id": "inv_test",
            "status": InvoiceStatus.PENDING,
            "network": "bsc",
            "asset": "USDT",
            "amount_raw": 10_500_000_000_000_000_000,
            "amount_base_raw": 10_500_000_000_000_000_000,
            "received_raw": 0,
            "overpaid_raw": 0,
            "decimals": 18,
            "confirmations_required": 15,
            "tolerance_bps": 100,
            #: created_at и expires_at заполняются базой при вставке, а объект
            #: здесь в памяти — значит их надо задать руками, иначе схема
            #: ответа отвергнет пустое значение.
            "created_at": now,
            "expires_at": now + timedelta(minutes=30),
        }
        fields.update(overrides)
        return Invoice(**fields)

    def test_links_are_in_the_response(self) -> None:
        from invora.api.schemas import InvoiceResponse

        payload = InvoiceResponse.from_invoice(self._invoice(), EVM_ADDRESS)
        assert payload.links["eip681"].startswith("ethereum:")
        assert payload.links["metamask"].startswith("https://link.metamask.io/send")
        assert payload.links["trust"].startswith("trust://send")
        assert payload.links["trust_web"].startswith("https://link.trustwallet.com/send")

    def test_response_survives_an_unknown_asset(self) -> None:
        """Счёт важнее ссылок: неизвестный актив не должен ломать ответ."""
        from invora.api.schemas import InvoiceResponse

        payload = InvoiceResponse.from_invoice(
            self._invoice(asset="НЕСУЩЕСТВУЮЩИЙ"), EVM_ADDRESS
        )
        assert payload.links == {}
        assert payload.address == EVM_ADDRESS


class TestTextLinks:
    """Схемы уходят ТЕКСТОМ сообщения: кнопкой Telegram их не примет."""

    def test_bsc_text_carries_the_scheme_anchor(self) -> None:
        from invora.bot import texts
        from invora.core.payment_links import invoice_links

        links = invoice_links(
            network="bsc",
            asset_symbol="USDT",
            address=EVM_ADDRESS,
            amount_raw=1,
            decimals=18,
        )
        text = texts.wallet_links_text(links)

        assert 'href="ethereum:' in text
        assert "MetaMask" in text
        # Схема Trust теперь тоже в тексте: она ведёт на экран отправки,
        # а https-ссылка — на страницу загрузки. В тексте её быть не должно.
        assert "trust://send" in text
        assert "link.trustwallet.com" not in text

    def test_tron_text_has_the_trust_scheme(self) -> None:
        """У Tron своего стандарта нет, но схема Trust — есть.

        Живая проверка 17.10: https-ссылка Trust открыла кошелёк на начальном
        экране. Поэтому схема `trust://send` показывается текстом — она ведёт
        прямо на отправку.
        """
        from invora.bot import texts
        from invora.core.payment_links import invoice_links

        links = invoice_links(
            network="tron",
            asset_symbol="USDT",
            address=TRON_ADDRESS,
            amount_raw=1,
            decimals=6,
        )
        text = texts.wallet_links_text(links)

        assert "trust://send" in text
        # И https-ссылка тоже остаётся — кнопкой, для тех, у кого нет приложения.
        assert any(link.is_button_ready for link in links)


class TestJsonShape:
    def test_dict_is_wallet_to_url(self) -> None:
        links = payment_links(
            network="bsc",
            contract=BSC_USDT,
            address=EVM_ADDRESS,
            amount_raw=1,
            decimals=18,
        )
        payload = links_as_dict(links)
        assert set(payload) == {
            "metamask",
            "coinbase",
            "eip681",
            "trust",
            "trust_web",
        }
        assert all(isinstance(value, str) for value in payload.values())

    @pytest.mark.parametrize("network", ["bsc", "tron", "ton", "solana"])
    def test_every_network_gives_at_least_one_link(self, network: str) -> None:
        links = payment_links(
            network=network,
            contract=NATIVE_CONTRACT,
            address=EVM_ADDRESS,
            amount_raw=1,
            decimals=6,
        )
        assert links, f"для сети {network} нет ни одной ссылки"
