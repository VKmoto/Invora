"""Ссылки-редиректы в ответе API: `links_go`.

ЗАЧЕМ ПОЛЕ. Схему (`ethereum:`, `trust://`, `solana:`, `ton://`) бот мерчанта
не может поставить кнопкой: Telegram её не принимает, а в тексте выбрасывает
адрес. Наш `/go/<токен>` — обычный https, кнопкой ставится и уводит в кошелёк.
Без этого поля мерчант получал набор ссылок, из которых рабочую кнопку
не собрать: то, что работает у нашего бота, ему не доставалось.

Проверяется и обратное: адрес берётся тот, по которому мерчант вызвал сервис,
а локальный адрес даёт пустое поле, а не мёртвую ссылку.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from invora.api.schemas import InvoiceResponse
from invora.db.models import Invoice, InvoiceStatus

ADDRESS = "0x650b5e446edabad7eba7fa7bb2f6119b2630bfbb"


def invoice() -> Invoice:
    now = datetime.now(timezone.utc)
    return Invoice(
        public_id="TESTGO1",
        status=InvoiceStatus.PENDING,
        network="bsc",
        asset="USDT",
        amount_raw=5_000_000_000_000_000_000,
        amount_base_raw=5_000_000_000_000_000_000,
        received_raw=0,
        overpaid_raw=0,
        decimals=18,
        confirmations_required=1,
        tolerance_bps=100,
        expires_at=now + timedelta(minutes=30),
        created_at=now,
    )


class TestRedirectLinks:
    def test_go_links_are_built_from_the_request_host(self) -> None:
        payload = InvoiceResponse.from_invoice(
            invoice(), ADDRESS, base_url="https://invora.example", secret="s"
        )

        assert payload.links_go, "ссылки-редиректы не отданы"
        for url in payload.links_go.values():
            assert url.startswith("https://invora.example/go/"), url

    def test_only_schemes_become_redirects(self) -> None:
        """https-ссылки кошельков не дублируются: они и так ставятся кнопкой."""
        payload = InvoiceResponse.from_invoice(
            invoice(), ADDRESS, base_url="https://invora.example", secret="s"
        )

        assert "eip681" in payload.links_go
        assert "trust" in payload.links_go
        assert "metamask" not in payload.links_go
        assert "trust_web" not in payload.links_go

    def test_local_address_gives_empty_field(self) -> None:
        """С телефона покупателя `127.0.0.1` не открывается: пусто честнее."""
        payload = InvoiceResponse.from_invoice(
            invoice(), ADDRESS, base_url="http://127.0.0.1:8000", secret="s"
        )

        assert payload.links_go == {}
        assert payload.links, "сами ссылки должны остаться — ими платят вручную"

    def test_without_base_url_the_field_is_empty(self) -> None:
        payload = InvoiceResponse.from_invoice(invoice(), ADDRESS)

        assert payload.links_go == {}

    def test_redirect_token_is_signed(self) -> None:
        """Подпись обязательна: иначе наш домен станет открытым редиректом."""
        from invora.core.go_links import decode_target

        payload = InvoiceResponse.from_invoice(
            invoice(), ADDRESS, base_url="https://invora.example", secret="s"
        )
        token = payload.links_go["eip681"].rsplit("/go/", 1)[1]

        assert decode_target(token, secret="s").startswith("ethereum:")
        # Чужой секрет — отказ, а не редирект.
        from invora.core.go_links import GoLinkError
        import pytest

        with pytest.raises(GoLinkError):
            decode_target(token, secret="другой")
