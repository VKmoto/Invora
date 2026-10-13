"""Защита от SSRF: вебхук не должен стать инструментом доступа к внутренней сети."""

from __future__ import annotations

import pytest

from invora.webhooks.ssrf import WebhookUrlRejected, validate_webhook_url

PUBLIC_IP = "93.184.216.34"


def resolver_returning(*addresses: str):
    async def _resolve(_host: str) -> list[str]:
        return list(addresses)

    return _resolve


def resolver_failing(exc: Exception):
    async def _resolve(_host: str) -> list[str]:
        raise exc

    return _resolve


class TestScheme:
    async def test_https_accepted(self) -> None:
        target = await validate_webhook_url(
            "https://example.com/hook", resolver=resolver_returning(PUBLIC_IP)
        )
        assert target.host == "example.com"
        assert target.port == 443
        assert target.resolved_ips == (PUBLIC_IP,)

    @pytest.mark.parametrize(
        "url",
        ["http://example.com/hook", "ftp://example.com/hook", "file:///etc/passwd"],
    )
    async def test_non_https_rejected(self, url: str) -> None:
        with pytest.raises(WebhookUrlRejected, match="https"):
            await validate_webhook_url(url, resolver=resolver_returning(PUBLIC_IP))

    async def test_empty_url_rejected(self) -> None:
        with pytest.raises(WebhookUrlRejected):
            await validate_webhook_url("", resolver=resolver_returning(PUBLIC_IP))

    async def test_overlong_url_rejected(self) -> None:
        with pytest.raises(WebhookUrlRejected, match="длиннее"):
            await validate_webhook_url(
                "https://example.com/" + "a" * 3000, resolver=resolver_returning(PUBLIC_IP)
            )

    async def test_credentials_in_url_rejected(self) -> None:
        with pytest.raises(WebhookUrlRejected, match="учётные данные"):
            await validate_webhook_url(
                "https://user:pass@example.com/hook", resolver=resolver_returning(PUBLIC_IP)
            )


class TestForbiddenHosts:
    @pytest.mark.parametrize(
        "host", ["localhost", "api.localhost", "db.internal", "printer.local"]
    )
    async def test_service_hosts_rejected(self, host: str) -> None:
        with pytest.raises(WebhookUrlRejected, match="служебный хост"):
            await validate_webhook_url(f"https://{host}/hook")

    async def test_metadata_host_rejected(self) -> None:
        with pytest.raises(WebhookUrlRejected, match="служебный хост"):
            await validate_webhook_url("https://metadata.google.internal/hook")


class TestForbiddenAddresses:
    @pytest.mark.parametrize(
        "ip",
        [
            "127.0.0.1",  # петлевой
            "10.0.0.5",  # приватный
            "192.168.1.1",  # приватный
            "172.16.4.4",  # приватный
            "169.254.169.254",  # link-local: metadata-сервис облака
            "0.0.0.0",  # неопределённый
            "::1",  # петлевой IPv6
            "fd00::1",  # приватный IPv6
            "::ffff:127.0.0.1",  # IPv4-mapped IPv6 — обход наивной проверки
        ],
    )
    async def test_literal_ip_rejected(self, ip: str) -> None:
        bracket = f"[{ip}]" if ":" in ip else ip
        with pytest.raises(WebhookUrlRejected, match="запрещён"):
            await validate_webhook_url(f"https://{bracket}/hook")

    async def test_hostname_resolving_to_private_rejected(self) -> None:
        with pytest.raises(WebhookUrlRejected, match="запрещённые адреса"):
            await validate_webhook_url(
                "https://example.com/hook", resolver=resolver_returning("127.0.0.1")
            )

    async def test_mixed_public_and_private_rejected(self) -> None:
        # Атакующий подмешивает приватную A-запись к публичной: проверять надо ВСЕ.
        with pytest.raises(WebhookUrlRejected, match="запрещённые адреса"):
            await validate_webhook_url(
                "https://example.com/hook", resolver=resolver_returning(PUBLIC_IP, "10.0.0.1")
            )

    async def test_public_literal_ip_accepted(self) -> None:
        target = await validate_webhook_url(f"https://{PUBLIC_IP}/hook")
        assert target.resolved_ips == (PUBLIC_IP,)  # резолв не нужен

    async def test_unresolvable_host_rejected(self) -> None:
        import socket

        with pytest.raises(WebhookUrlRejected, match="не удалось разрешить"):
            await validate_webhook_url(
                "https://nope.example/hook", resolver=resolver_failing(socket.gaierror("нет"))
            )

    async def test_empty_resolution_rejected(self) -> None:
        with pytest.raises(WebhookUrlRejected, match="не разрешается"):
            await validate_webhook_url(
                "https://nope.example/hook", resolver=resolver_returning()
            )


class TestPorts:
    async def test_custom_port_preserved(self) -> None:
        target = await validate_webhook_url(
            "https://example.com:8443/hook", resolver=resolver_returning(PUBLIC_IP)
        )
        assert target.port == 8443
