"""Защита от SSRF при доставке вебхуков.

Вебхук — это исходящий HTTP-запрос по URL, который ввёл пользователь.
Без проверок это готовый SSRF: через `http://127.0.0.1:...` или
`http://169.254.169.254/` можно заставить наш сервер обратиться к внутренней
инфраструктуре или к metadata-сервису облака.

Что делаем:
  * только https и только http(s)-схема;
  * резолвим ВСЕ адреса хоста и отвергаем цель, если хоть один приватный
    (иначе атакующий подмешивает приватный A-запись к публичной);
  * запрещаем localhost и служебные домены;
  * без следования редиректам — иначе проверка обходится через 302.

Остаточный риск: между проверкой и соединением DNS может измениться (TOCTOU).
Полное закрытие требует привязки к проверенному IP с подменой SNI, что
выходит за рамки MVP — риск зафиксирован сознательно.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

#: Резолвер инъектируется, чтобы проверки тестировались без сети.
Resolver = Callable[[str], Awaitable[list[str]]]

FORBIDDEN_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
FORBIDDEN_HOSTS = {"localhost", "metadata.google.internal"}
MAX_URL_LENGTH = 2048


class WebhookUrlRejected(Exception):
    """URL не прошёл проверку безопасности."""


@dataclass(frozen=True, slots=True)
class ValidatedTarget:
    url: str
    host: str
    port: int
    resolved_ips: tuple[str, ...]


async def _default_resolver(host: str) -> list[str]:
    """Разрешить имя хоста. Выполняется в потоке, чтобы не блокировать loop."""
    import asyncio

    def _resolve() -> list[str]:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        return sorted({info[4][0] for info in infos})

    return await asyncio.to_thread(_resolve)


def _is_forbidden_ip(raw: str) -> bool:
    """Приватные, петлевые, link-local, multicast и зарезервированные адреса."""
    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        return True
    # IPv4-mapped IPv6 вроде ::ffff:127.0.0.1 нужно разворачивать,
    # иначе петлевой адрес проходит проверку.
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


async def validate_webhook_url(
    url: str, resolver: Resolver | None = None
) -> ValidatedTarget:
    """Проверить URL вебхука. Бросает WebhookUrlRejected с понятной причиной."""
    if not url or len(url) > MAX_URL_LENGTH:
        raise WebhookUrlRejected(f"URL пустой или длиннее {MAX_URL_LENGTH} символов")

    parts = urlsplit(url)
    if parts.scheme.lower() != "https":
        raise WebhookUrlRejected(
            f"разрешён только https, получено {parts.scheme or 'без схемы'!r}"
        )
    host = (parts.hostname or "").lower()
    if not host:
        raise WebhookUrlRejected("в URL нет имени хоста")
    if parts.username or parts.password:
        raise WebhookUrlRejected("учётные данные в URL вебхука запрещены")
    if host in FORBIDDEN_HOSTS or host.endswith(FORBIDDEN_HOST_SUFFIXES):
        raise WebhookUrlRejected(f"служебный хост запрещён: {host}")

    port = parts.port or 443

    # Хост может быть уже IP-адресом — тогда резолв не нужен.
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        if _is_forbidden_ip(str(literal)):
            raise WebhookUrlRejected(f"адрес назначения запрещён: {host}")
        return ValidatedTarget(url=url, host=host, port=port, resolved_ips=(str(literal),))

    resolve = resolver or _default_resolver
    try:
        addresses = await resolve(host)
    except OSError as exc:
        raise WebhookUrlRejected(f"не удалось разрешить имя {host}: {exc}") from exc
    if not addresses:
        raise WebhookUrlRejected(f"имя {host} не разрешается ни в один адрес")

    forbidden = [ip for ip in addresses if _is_forbidden_ip(ip)]
    if forbidden:
        raise WebhookUrlRejected(
            f"хост {host} указывает на запрещённые адреса: {', '.join(forbidden)}"
        )
    return ValidatedTarget(
        url=url, host=host, port=port, resolved_ips=tuple(addresses)
    )
