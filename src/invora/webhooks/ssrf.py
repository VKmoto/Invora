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

Есть и режим разработки (`allow_local`): он разрешает http и адреса локальной
сети, чтобы приёмник вебхуков можно было держать на `127.0.0.1`. Без него
главную ценность сервиса — доставку событий — нельзя проверить, не выводя
приёмник в интернет. Режим **запрещён в проде**, и это отдельно проверяет
`core/preflight.py`: иначе одна переменная окружения превратила бы вебхуки
в готовый инструмент SSRF.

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

from invora.i18n import t

#: Резолвер инъектируется, чтобы проверки тестировались без сети.
Resolver = Callable[[str], Awaitable[list[str]]]

FORBIDDEN_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
FORBIDDEN_HOSTS = {"localhost", "metadata.google.internal"}
#: Запрещено даже в режиме разработки: это облачные metadata-сервисы,
#: и обращаться к ним с сервера нет ни одной законной причины.
ALWAYS_FORBIDDEN_HOSTS = {"metadata.google.internal"}
ALWAYS_FORBIDDEN_SUFFIXES = (".internal", ".home.arpa")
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
    url: str,
    resolver: Resolver | None = None,
    *,
    allow_local: bool = False,
) -> ValidatedTarget:
    """Проверить URL вебхука. Бросает WebhookUrlRejected с понятной причиной.

    `allow_local` включает режим разработки: разрешает http и адреса локальной
    сети. Включать его в проде нельзя — это проверяет preflight, а не только
    комментарий здесь.
    """
    if not url or len(url) > MAX_URL_LENGTH:
        raise WebhookUrlRejected(t("err.url.length", limit=MAX_URL_LENGTH))

    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    allowed = ("https", "http") if allow_local else ("https",)
    if scheme not in allowed:
        expected = "http или https" if allow_local else "https"
        raise WebhookUrlRejected(
                    t(
                        "err.url.scheme",
                        expected=expected,
                        actual=repr(parts.scheme or t("err.url.no_scheme")),
                    )
                )
    host = (parts.hostname or "").lower()
    if not host:
        raise WebhookUrlRejected(t("err.url.no_host"))
    if parts.username or parts.password:
        raise WebhookUrlRejected(t("err.url.credentials"))
    if host in ALWAYS_FORBIDDEN_HOSTS or host.endswith(ALWAYS_FORBIDDEN_SUFFIXES):
        raise WebhookUrlRejected(t("err.url.service_host", host=host))
    if not allow_local and (
        host in FORBIDDEN_HOSTS or host.endswith(FORBIDDEN_HOST_SUFFIXES)
    ):
        raise WebhookUrlRejected(t("err.url.service_host", host=host))

    port = parts.port or (443 if scheme == "https" else 80)

    resolve = resolver or _default_resolver
    if allow_local:
        # Цель — приёмник разработчика. Адрес назначения не проверяем
        # осознанно: в этом и смысл режима. Всё остальное проверено выше.
        try:
            addresses = await resolve(host)
        except OSError:
            # Локальный приёмник может быть ещё не поднят: это не причина
            # отказывать в настройке, доставка всё равно перепроверит URL.
            addresses = []
        return ValidatedTarget(
            url=url, host=host, port=port, resolved_ips=tuple(addresses)
        )

    # Хост может быть уже IP-адресом — тогда резолв не нужен.
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        if _is_forbidden_ip(str(literal)):
            raise WebhookUrlRejected(t("err.url.forbidden_target", host=host))
        return ValidatedTarget(url=url, host=host, port=port, resolved_ips=(str(literal),))

    try:
        addresses = await resolve(host)
    except OSError as exc:
        raise WebhookUrlRejected(
                    t("err.url.resolve_failed", host=host, reason=exc)
                ) from exc
    if not addresses:
        raise WebhookUrlRejected(t("err.url.no_address", host=host))

    forbidden = [ip for ip in addresses if _is_forbidden_ip(ip)]
    if forbidden:
        raise WebhookUrlRejected(
                    t(
                        "err.url.forbidden_addresses",
                        host=host,
                        addresses=", ".join(forbidden),
                    )
                )
    return ValidatedTarget(
        url=url, host=host, port=port, resolved_ips=tuple(addresses)
    )
