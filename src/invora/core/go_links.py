"""Ссылки-редиректы: https-адрес, который уводит в кошелёк по схеме.

ЗАЧЕМ ЭТО ВООБЩЕ НУЖНО. Telegram в кнопку принимает только `http(s)` и `tg`,
а схемы кошельков (`ethereum:`, `solana:`, `ton://`, `trust://`) в кнопку
не ставит и в тексте ссылкой не делает — выбрасывает адрес, оставляя подпись.
Проверено дважды на живом телефоне. Единственный оставшийся путь: дать
https-адрес, который отвечает `302` на нужную схему. Телеграм открывает его
в браузере, браузер передаёт ссылку системе, кошелёк открывается.

ПОЧЕМУ САМ АДРЕС ЗАШИФРОВАН ПОДПИСЬЮ, А НЕ ЛЕЖИТ В ОТКРЫТОМ ВИДЕ.
Наш редирект — это открытый редирект, если адрес не проверять: кто угодно
подставит свой и получит ссылку с нашим доменом. Поэтому адрес едет в токене
вместе с подписью HMAC на нашем секрете, а при разборе подпись проверяется.
Плюс белый список схем: даже с валидной подписью увести на `https://` через
наш редирект нельзя — только в кошелёк по известной схеме.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging

logger = logging.getLogger(__name__)

#: Схемы, которые разрешено ставить в редирект. Только кошельки: если сюда
#: попадёт http(s), наш домен превратится в открытый редирект на что угодно.
ALLOWED_SCHEMES: tuple[str, ...] = (
    "ethereum:",
    "solana:",
    "ton:",
    "trust:",
    "bitcoin:",
    "tronlinkoutside:",
)

#: Длина подписи в байтах. 16 байт (128 бит) — с запасом: токен живёт в
#: сообщении, секрет не перебирают, а короткий токен легче читается в ссылке.
SIGNATURE_BYTES = 16


class GoLinkError(ValueError):
    """Ссылку нельзя ни собрать, ни разобрать."""


def _signature(payload: bytes, secret: str) -> bytes:
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()[
        :SIGNATURE_BYTES
    ]


def encode_target(url: str, *, secret: str) -> str:
    """Собрать токен для адреса. Обратная операция — `decode_target`."""
    scheme_ok = url.lower().startswith(ALLOWED_SCHEMES)
    if not scheme_ok:
        raise GoLinkError(f"схема не разрешена для редиректа: {url[:20]}")
    payload = url.encode("utf-8")
    token = payload + _signature(payload, secret)
    return base64.urlsafe_b64encode(token).decode("ascii").rstrip("=")


def decode_target(token: str, *, secret: str) -> str:
    """Проверить подпись и вернуть адрес. Ошибка — исключение, а не догадка."""
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    except Exception as exc:  # noqa: BLE001 — мусор в токене
        raise GoLinkError("токен не читается") from exc
    if len(raw) <= SIGNATURE_BYTES:
        raise GoLinkError("токен слишком короткий")
    payload, signature = raw[:-SIGNATURE_BYTES], raw[-SIGNATURE_BYTES:]
    # Сравнение постоянного времени: иначе по времени ответа можно подбирать.
    if not hmac.compare_digest(signature, _signature(payload, secret)):
        raise GoLinkError("подпись не сходится")
    url = payload.decode("utf-8", errors="strict")
    if not url.lower().startswith(ALLOWED_SCHEMES):
        raise GoLinkError(f"схема не разрешена для редиректа: {url[:20]}")
    return url


def go_url(base_url: str, url: str, *, secret: str) -> str:
    """Полный https-адрес редиректа для схемы кошелька."""
    base = base_url.rstrip("/")
    return f"{base}/go/{encode_target(url, secret=secret)}"


#: Хосты, которые НЕ годятся для редиректа: с телефона покупателя они ведут
#: в никуда. Живой случай: на сервере остался `127.0.0.1` — кнопки появились
#: и вели на локальный адрес. Лучше не показать кнопку, чем показать мёртвую.
_UNUSABLE_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]"}


def is_usable_base(base_url: str) -> bool:
    """Годится ли адрес сервиса для ссылок, которые откроет чужой телефон."""
    candidate = base_url.strip()
    if not candidate:
        return False
    if not candidate.lower().startswith(("http://", "https://")):
        return False
    rest = candidate.split("://", 1)[1]
    host = rest.split("/", 1)[0].split(":", 1)[0].strip().lower()
    return host not in _UNUSABLE_HOSTS


def go_links_map(
    links, *, base_url: str, secret: str
) -> dict[str, str]:  # noqa: ANN001 — список PaymentLink
    """Ссылки-редиректы «кошелёк → адрес» для ответа API.

    Отдельно от `redirect_buttons`: там пары (подпись, адрес) для кнопок,
    а интеграции нужен словарь по ключу кошелька — ТЕ ЖЕ ключи, что в `links`,
    чтобы мерчант брал `links[key]` и `links_go[key]` одним именем.

    Базовый адрес приходит снаружи и должен быть тем, по которому мерчант
    реально вызвал сервис (см. `api_base_url`): ссылка с локальным адресом
    не откроется у покупателя, а починить это мерчант не может.
    Непригодный адрес — пустой словарь, а не мёртвые ссылки.
    """
    from invora.core.payment_links import scheme_links

    if not is_usable_base(base_url):
        logger.warning(
            "ссылки-редиректы не отданы: адрес сервиса непригоден (%r)", base_url
        )
        return {}
    return {
        link.wallet: go_url(base_url, link.url, secret=secret)
        for link in scheme_links(list(links))
    }


def redirect_buttons(
    links, *, base_url: str, secret: str
) -> list[tuple[str, str]]:  # noqa: ANN001 — список PaymentLink
    """Кнопки «открыть в кошельке» для схем — через наш редирект.

    ЗАЧЕМ ЧЕРЕЗ РЕДИРЕКТ. Схему Telegram в кнопку не принимает, а в тексте
    выбрасывает адрес. Но https-адрес нашего редиректа кнопкой ставится,
    а он уже уводит в кошелёк.

    ПОЧЕМУ ПРОВЕРЯЕТСЯ АДРЕС. Если `public_base_url` не настроен и остался
    `http://127.0.0.1:8000`, кнопка ведёт на локальный адрес сервера — с
    телефона это никуда не ведёт. Показать такую кнопку хуже, чем не показать:
    человек нажимает и получает пустоту. Поэтому при непригодном адресе
    кнопок нет вообще, а в журнал пишется предупреждение владельцу.
    """
    from invora.core.payment_links import scheme_links, wallet_title

    if not is_usable_base(base_url):
        logger.warning(
            "редирект-кнопки не показаны: адрес сервиса непригоден (%r). "
            "Задайте INVORA_PUBLIC_BASE_URL с настоящим доменом",
            base_url,
        )
        return []
    return [
        (wallet_title(link.wallet), go_url(base_url, link.url, secret=secret))
        for link in scheme_links(list(links))
    ]
