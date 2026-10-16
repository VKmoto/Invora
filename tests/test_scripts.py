"""Тесты вспомогательных скриптов.

Скрипты не покрыты основным набором, но у них есть свойства, ошибка в которых
дорого стоит: маскировка пароля в выводе и нормализация URL перед подключением.
Пароль, попавший в лог или в переписку, — это утечка.
"""

from __future__ import annotations

import pytest

from scripts.check_database import (
    describe_url,
    normalize_url,
)
from scripts.inspect_indexes import CRITICAL, dialect_of

from invora.core.config import Settings

SECRET = "not-a-real-password"
HOST = "db.example.tech"
DSN = f"postgresql://invora_user:{SECRET}@{HOST}:5432/invora"
#: Пример с заведомо ненастоящим хостом: сканер секретов в тестах упаковки
#: считает подозрительным DSN с паролем на реалистичном хосте, и это правильно.
OTHER_DSN = f"postgres://invora_user:{SECRET}@{HOST}:5432/invora"


class TestNormalizeUrl:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (DSN, f"postgresql+asyncpg://invora_user:{SECRET}@{HOST}:5432/invora"),
            (
                OTHER_DSN,
                f"postgresql+asyncpg://invora_user:{SECRET}@{HOST}:5432/invora",
            ),
            ("sqlite:///./.dev/x.db", "sqlite+aiosqlite:///./.dev/x.db"),
        ],
    )
    def test_adds_async_driver(self, raw: str, expected: str) -> None:
        assert normalize_url(raw) == expected

    def test_already_async_url_untouched(self) -> None:
        url = f"postgresql+asyncpg://invora_user:{SECRET}@{HOST}:5432/invora"
        assert normalize_url(url) == url

    def test_unknown_scheme_untouched(self) -> None:
        assert normalize_url("mysql://u@h/d") == "mysql://u@h/d"


class TestDescribeUrl:
    def test_password_is_masked(self) -> None:
        """Пароль не должен попадать в логи и в переписку."""
        described = describe_url(DSN)
        assert SECRET not in described
        assert "***" in described
        assert "invora_user" in described  # пользователь виден
        assert HOST in described

    def test_url_without_credentials_untouched(self) -> None:
        url = "sqlite+aiosqlite:///./.dev/x.db"
        assert describe_url(url) == url

    def test_host_only_url_untouched(self) -> None:
        assert describe_url("postgresql://host/db") == "postgresql://host/db"


class TestDialectDetection:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            (f"postgresql+asyncpg://invora_user:{SECRET}@{HOST}/d", "postgresql"),
            (f"postgresql://invora_user:{SECRET}@{HOST}/d", "postgresql"),
            ("sqlite+aiosqlite:///:memory:", "sqlite"),
        ],
    )
    def test_dialect(self, url: str, expected: str) -> None:
        assert dialect_of(url) == expected


class TestSmokeTestGuard:
    """Сквозная проверка конвейера не должна запускаться на проде.

    Она создаёт временного мерчанта, откатывает курсор цепи и поднимает
    локальный приёмник. В проде это означало бы перечитывание блоков чужим
    воркером и правку боевых данных.
    """

    def test_refuses_in_production(self) -> None:
        from scripts.smoke_test import production_refusal

        settings = Settings(
            secret_key="x" * 44,
            env="production",
            database_url="postgresql+asyncpg://u:p@db.example.tech:5432/db",
        )
        refusal = production_refusal(settings)
        assert refusal is not None
        assert "production" in refusal

    def test_allows_local_and_staging(self) -> None:
        from scripts.smoke_test import production_refusal

        for env in ("local", "staging"):
            settings = Settings(secret_key="x" * 44, env=env)
            assert production_refusal(settings) is None, env


class TestSendToolGuards:
    """Инструмент отправки умеет подписывать настоящие переводы.

    Ошибка в его защите означала бы отправку реальных денег, поэтому проверки
    вынесены в функции и покрыты тестами, а не условиями посреди кода.
    """

    def test_refuses_on_mainnet(self) -> None:
        from scripts.send_test_usdt import network_refusal

        settings = Settings(secret_key="x" * 44, tron_network="mainnet")
        refusal = network_refusal(settings)
        assert refusal is not None
        assert "mainnet" in refusal

    def test_allows_nile(self) -> None:
        from scripts.send_test_usdt import network_refusal

        settings = Settings(secret_key="x" * 44, tron_network="nile")
        assert network_refusal(settings) is None

    def test_decodes_hex_message_from_node(self) -> None:
        """Узел присылает текст ошибки в hex — без расшифровки он нечитаем."""
        from scripts.send_test_usdt import decode_node_message

        hexed = "436f6e74726163742076616c6964617465206572726f72"  # "Contract validate error"
        assert decode_node_message(hexed) == "Contract validate error"

    def test_decodes_real_node_error(self) -> None:
        """Настоящий ответ узла про несуществующий аккаунт."""
        from scripts.send_test_usdt import decode_node_message

        hexed = (
            "436f6e74726163742076616c6964617465206572726f72203a206163636f756e7420"
            "5b54447665465165655359364272686b6a613971536b6d42487265757a565856327132"
            "5d20646f6573206e6f74206578697374"
        )
        decoded = decode_node_message(hexed)
        assert "does not exist" in decoded
        assert "TDveFQeeSY6Brhkja9qSkmBHreuzVXV2q2" in decoded

    def test_non_hex_message_passes_through(self) -> None:
        from scripts.send_test_usdt import decode_node_message

        assert decode_node_message("обычный текст") == "обычный текст"

    def test_empty_message(self) -> None:
        from scripts.send_test_usdt import decode_node_message

        assert decode_node_message("") == ""


class TestTronGridLimitsScript:
    """Проба квоты TronGrid: заголовки ищутся по НЕСКОЛЬКИМ именам.

    Почему это проверяется тестом. Смысл скрипта — прочитать настоящую квоту
    нашего ключа, а имя заголовка у провайдера может быть любым из привычных.
    Ошибка здесь ничего не роняет: скрипт молча печатает «узел не сообщил
    о квоте», и человек делает вывод, что лимитов нет, вместо того чтобы
    искать их в панели.
    """

    def test_finds_headers_by_any_usual_name(self) -> None:
        import httpx

        from scripts.check_trongrid_limits import quota_headers

        found = quota_headers(
            httpx.Headers(
                {
                    "X-RateLimit-Remaining": "42",
                    "X-RateLimit-Reset": "1700000000",
                    "Retry-After": "1",
                    "Content-Type": "application/json",
                }
            )
        )

        # Имена сравниваются в нижнем регистре: HTTP-заголовки регистронезависимы,
        # и httpx приводит их именно к нижнему регистру.
        assert {name.lower(): value for name, value in found.items()} == {
            "x-ratelimit-remaining": "42",
            "x-ratelimit-reset": "1700000000",
            "retry-after": "1",
        }, found

    def test_ignores_unrelated_headers(self) -> None:
        import httpx

        from scripts.check_trongrid_limits import quota_headers

        assert quota_headers(httpx.Headers({"Server": "nginx"})) == {}


class TestCriticalIndexes:
    def test_list_covers_correctness_not_speed(self) -> None:
        """В списке — индексы, без которых ломается смысл, а не быстродействие."""
        assert "uq_invoice_active_amount" in CRITICAL
        assert "uq_invoice_idempotency" in CRITICAL
        assert "uq_webhook_dedup" in CRITICAL
        assert "uq_notification_dedup" in CRITICAL

    def test_no_performance_only_indexes(self) -> None:
        # ix_webhook_due стоит в списке не ради скорости: без него выборка
        # очереди вырождается в полный скан, но корректность сохраняется.
        # Поэтому он единственный «не уникальный» в списке.
        non_unique = {name for name in CRITICAL if not name.startswith("uq_")}
        assert non_unique == {"ix_webhook_due"}
