"""Проверка конфигурации перед запуском.

Смысл — поймать опасные сочетания настроек **до** первого платежа, а не после.
Два случая стоят особенно дорого:

* **production и тестовая сеть.** Платежи пойдут в Nile, где нет настоящих
  денег: клиент «оплатит», товар будет выдан, а средств не придёт.
* **production и SQLite.** SQLite не хранит суммы 18-значных активов и не умеет
  `SKIP LOCKED`, поэтому очередь вебхуков начнёт дублировать доставки.

Проверки не бросают исключений: один и тот же набор используется ботом
(который обязан отказаться стартовать) и воркером (который обязан хотя бы
кричать в лог).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from invora.core.assets import assets_for_network
from invora.core.config import Settings
from invora.core.security import SecretBox


class Level(str, enum.Enum):
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True, slots=True)
class Issue:
    level: Level
    code: str
    message: str

    def __str__(self) -> str:
        return self.message


def _secret_key_issue(settings: Settings) -> Issue | None:
    if not settings.secret_key:
        return Issue(
            level=Level.ERROR,
            code="secret_key_missing",
            message=(
                "INVORA_SECRET_KEY не задан — без него нельзя хранить "
                "webhook-секреты. Сгенерировать: python -c \"from cryptography.fernet "
                'import Fernet; print(Fernet.generate_key().decode())"'
            ),
        )
    try:
        SecretBox(settings.secret_key)
    except Exception as exc:  # noqa: BLE001
        return Issue(
            level=Level.ERROR,
            code="secret_key_invalid",
            message=f"INVORA_SECRET_KEY непригоден: {exc}",
        )
    return None


def collect_issues(settings: Settings, *, needs_telegram: bool = False) -> list[Issue]:
    """Собрать проблемы конфигурации.

    `needs_telegram=True` для бота и воркера-нотификатора: им токен обязателен.
    """
    issues: list[Issue] = []

    if needs_telegram and not settings.telegram_bot_token:
        issues.append(
            Issue(
                level=Level.ERROR,
                code="bot_token_missing",
                message="INVORA_TELEGRAM_BOT_TOKEN не задан — получить у @BotFather",
            )
        )

    secret_issue = _secret_key_issue(settings)
    if secret_issue is not None:
        issues.append(secret_issue)

    # --- Опасные сочетания, которые не видно до первого платежа ---
    if settings.is_production and settings.is_testnet_tron:
        issues.append(
            Issue(
                level=Level.ERROR,
                code="production_on_testnet",
                message=(
                    f"INVORA_ENV=production, но INVORA_TRON_NETWORK="
                    f"{settings.tron_network}: платежи уйдут в тестовую сеть, "
                    "где нет настоящих денег. Товар будет выдан, средств не придёт."
                ),
            )
        )

    if settings.is_production and settings.is_sqlite:
        issues.append(
            Issue(
                level=Level.ERROR,
                code="production_on_sqlite",
                message=(
                    "INVORA_ENV=production, но база — SQLite: суммы 18-значных "
                    "активов не сохранятся точно, а SKIP LOCKED недоступен, "
                    "поэтому очередь вебхуков начнёт дублировать доставки. "
                    "Нужен PostgreSQL."
                ),
            )
        )

    if settings.is_production and settings.webhook_allow_local_targets:
        issues.append(
            Issue(
                level=Level.ERROR,
                code="production_with_local_webhooks",
                message=(
                    "INVORA_ENV=production вместе с INVORA_WEBHOOK_ALLOW_LOCAL_TARGETS: "
                    "вебхуки разрешены на http и в локальную сеть, то есть любой "
                    "мерчант может заставить сервер обратиться к внутренней "
                    "инфраструктуре. Это готовый SSRF."
                ),
            )
        )

    if not settings.tron_rpc_urls and not settings.bsc_rpc_urls and not (
        settings.ton_api_url or settings.solana_rpc_urls
    ):
        issues.append(
            Issue(
                level=Level.WARNING,
                code="no_networks",
                message=(
                    "не включено ни одной сети: задайте INVORA_TRON_RPC_URLS, "
                    "INVORA_BSC_RPC_URLS, INVORA_TON_API_URL или "
                    "INVORA_SOLANA_RPC_URLS, иначе воркеры не будут читать цепь"
                ),
            )
        )

    # Сеть включена, а принимать по ней нечего. Это опаснее, чем кажется:
    # кошелёк такой сети доступен в интерфейсе, клиент может по нему заплатить,
    # а искать платёж негде — неизвестно, какой токен считать оплатой.
    # Наружу это выглядит как «оплатил, а товар не пришёл».
    for network, enabled, configured in (
        ("tron", bool(settings.tron_rpc_urls), True),
        ("bsc", bool(settings.bsc_rpc_urls), True),
        ("ton", bool(settings.ton_api_url), True),
        ("solana", bool(settings.solana_rpc_urls), True),
    ):
        if not enabled:
            continue
        if not assets_for_network(network):
            issues.append(
                Issue(
                    level=Level.ERROR,
                    code="network_without_asset",
                    message=(
                        f"сеть {network} включена, но в реестре нет ни одного "
                        "пригодного актива: адрес этой сети можно будет добавить, "
                        "а платёж по нему искать нечем"
                    ),
                )
            )

    # TON без ключа: у TON Center лимит 1 запрос в секунду против 10 с ключом.
    # Проверено на живой сети: без ключа чтение истории упирается в ограничитель,
    # запросы обрываются по таймауту, и платежи находятся с большой задержкой.
    if settings.ton_api_url and not settings.ton_api_key:
        issues.append(
            Issue(
                level=Level.WARNING,
                code="ton_without_api_key",
                message=(
                    "INVORA_TON_API_URL задан без INVORA_TON_API_KEY: у TON Center "
                    "без ключа лимит 1 запрос в секунду вместо 10, из-за чего "
                    "чтение переводов заметно запаздывает. Ключ бесплатный"
                ),
            )
        )

    # Проверяем только когда бот действительно будет запущен: без токена
    # бота пульта нет и подавно, а локальной разработке это предупреждение
    # ничего не сообщает — там и токена нет.
    if settings.telegram_bot_token and not settings.admin_telegram_ids:
        issues.append(
            Issue(
                level=Level.WARNING,
                code="no_admin",
                message=(
                    "INVORA_ADMIN_TELEGRAM_IDS не задан: админ-пульт недоступен "
                    "никому. Мерчантов нельзя будет ни посмотреть, ни "
                    "приостановить — только через прямой запрос к базе"
                ),
            )
        )

    if settings.is_testnet_tron and not settings.tron_test_token_contract:
        issues.append(
            Issue(
                level=Level.WARNING,
                code="test_token_missing",
                message=(
                    f"сеть {settings.tron_network} без INVORA_TRON_TEST_TOKEN_CONTRACT: "
                    "в тестнете нет настоящего USDT, платежи не будут находиться. "
                    "См. docs/TESTNET.md"
                ),
            )
        )

    return issues


def errors(issues: list[Issue]) -> list[Issue]:
    return [issue for issue in issues if issue.level is Level.ERROR]


def format_issues(issues: list[Issue]) -> str:
    return "; ".join(f"[{issue.code}] {issue.message}" for issue in issues)
