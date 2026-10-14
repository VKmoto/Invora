"""Тесты SDK проверки подписи вебхука.

Этот файл — то, что копирует к себе бот мерчанта. Поэтому проверяется не
только «работает», но и два свойства, из-за которых SDK вообще имеет смысл:

  * в нём нет внутренних импортов — файл копируется целиком;
  * он не расходится с серверной реализацией подписи. Две реализации одного
    алгоритма неизбежно разъедутся, если их не сверять тестом.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

from invora.core.security import sign_webhook, verify_webhook
from invora.sdk.webhooks import (
    DEFAULT_TOLERANCE_SECONDS,
    SIGNATURE_VERSION,
    SignatureError,
    compute_signature,
    parse_signature_header,
    verify_signature,
)

SDK_SOURCE = Path(__file__).resolve().parents[1] / "src" / "invora" / "sdk" / "webhooks.py"
SECRET = "whsec_example_not_a_real_secret"
BODY = b'{"event":"payment.confirmed","data":{"amount_raw":10004271}}'


class TestRoundTrip:
    def test_correct_signature_verifies(self) -> None:
        header = sign_webhook(SECRET, BODY, timestamp=1_700_000_000)
        assert verify_signature(SECRET, BODY, header, now=1_700_000_000) is True

    def test_compute_signature_matches_server(self) -> None:
        ts = 1_700_000_000
        assert compute_signature(SECRET, BODY, ts) == sign_webhook(SECRET, BODY, ts).split(
            f"{SIGNATURE_VERSION}="
        )[1]

    def test_wrong_secret_rejected(self) -> None:
        header = sign_webhook(SECRET, BODY, timestamp=1_700_000_000)
        assert verify_signature("другой", BODY, header, now=1_700_000_000) is False

    def test_tampered_body_rejected(self) -> None:
        header = sign_webhook(SECRET, BODY, timestamp=1_700_000_000)
        changed = BODY.replace(b"10004271", b"99999999")
        assert verify_signature(SECRET, changed, header, now=1_700_000_000) is False

    def test_reserialized_body_rejected(self) -> None:
        """Разобрали JSON и собрали заново — подпись перестаёт сходиться.

        Это самая частая ошибка у мерчантов, поэтому она зафиксирована тестом:
        подписывается сырое тело, а не его повторная сериализация.
        """
        header = sign_webhook(SECRET, BODY, timestamp=1_700_000_000)
        reserialized = b'{"event": "payment.confirmed", "data": {"amount_raw": 10004271}}'
        assert verify_signature(SECRET, reserialized, header, now=1_700_000_000) is False


class TestTimestamps:
    def test_stale_signature_rejected(self) -> None:
        header = sign_webhook(SECRET, BODY, timestamp=1_700_000_000)
        assert (
            verify_signature(SECRET, BODY, header, now=1_700_000_000 + 3600) is False
        )

    def test_within_tolerance_accepted(self) -> None:
        header = sign_webhook(SECRET, BODY, timestamp=1_700_000_000)
        assert (
            verify_signature(SECRET, BODY, header, now=1_700_000_000 + 60) is True
        )

    def test_boundary_of_tolerance(self) -> None:
        header = sign_webhook(SECRET, BODY, timestamp=1_700_000_000)
        edge = 1_700_000_000 + DEFAULT_TOLERANCE_SECONDS
        assert verify_signature(SECRET, BODY, header, now=edge) is True
        assert verify_signature(SECRET, BODY, header, now=edge + 1) is False

    def test_far_future_timestamp_rejected(self) -> None:
        """Часы получателя могут отставать — но не на сутки."""
        header = sign_webhook(SECRET, BODY, timestamp=1_700_000_000 + 86_400)
        assert verify_signature(SECRET, BODY, header, now=1_700_000_000) is False

    def test_tolerance_is_configurable(self) -> None:
        header = sign_webhook(SECRET, BODY, timestamp=1_700_000_000)
        assert (
            verify_signature(
                SECRET, BODY, header, tolerance_seconds=10, now=1_700_000_100
            )
            is False
        )


class TestMalformedHeaders:
    @pytest.mark.parametrize(
        "header",
        [
            "",
            "мусор",
            "t=1700000000",
            "v1=abc",
            "t=не-число,v1=abc",
            "t=,v1=",
            "1700000000:abc",
        ],
    )
    def test_verify_returns_false(self, header: str) -> None:
        assert verify_signature(SECRET, BODY, header) is False

    @pytest.mark.parametrize("header", ["", "мусор", "t=1700000000", "v1=abc"])
    def test_parse_explains_the_problem(self, header: str) -> None:
        """Причина отказа важнее факта: иначе мерчант не поймёт, что чинить."""
        with pytest.raises(SignatureError):
            parse_signature_header(header)

    def test_parse_accepts_extra_fields(self) -> None:
        """Лишние поля в заголовке — не повод отказывать."""
        parsed = parse_signature_header("t=1700000000,v1=abc,v2=будущее")
        assert parsed.timestamp == 1_700_000_000
        assert parsed.mac == "abc"

    def test_parse_tolerates_spaces(self) -> None:
        parsed = parse_signature_header(" t=1700000000 , v1=abc ")
        assert parsed.mac == "abc"

    def test_wrong_length_mac_rejected(self) -> None:
        header = sign_webhook(SECRET, BODY, timestamp=1_700_000_000)
        shortened = header[:-1]
        assert verify_signature(SECRET, BODY, shortened, now=1_700_000_000) is False


class TestAgreementWithServer:
    """Главная защита от расхождения: обе реализации сверяются между собой."""

    @pytest.mark.parametrize("timestamp", [1_700_000_000, 1, 2_000_000_000])
    def test_same_verdict(self, timestamp: int) -> None:
        header = sign_webhook(SECRET, BODY, timestamp=timestamp)
        assert verify_signature(SECRET, BODY, header, now=timestamp) == verify_webhook(
            SECRET, BODY, header, now=timestamp
        )

    @pytest.mark.parametrize(
        "header",
        ["", "мусор", "t=1700000000", "t=1700000000,v1=", "t=1700000000,v1=00"],
    )
    def test_same_rejection(self, header: str) -> None:
        assert verify_signature(SECRET, BODY, header, now=1_700_000_000) == verify_webhook(
            SECRET, BODY, header, now=1_700_000_000
        )

    def test_same_tolerance_default(self) -> None:
        from invora.core.security import SIGNATURE_TOLERANCE_SECONDS

        assert DEFAULT_TOLERANCE_SECONDS == SIGNATURE_TOLERANCE_SECONDS

    def test_same_version_marker(self) -> None:
        from invora.core.security import SIGNATURE_VERSION as SERVER_VERSION

        assert SIGNATURE_VERSION == SERVER_VERSION


class TestStandalone:
    """SDK обязан оставаться копируемым одним файлом."""

    def _imports(self) -> set[str]:
        tree = ast.parse(SDK_SOURCE.read_text(encoding="utf-8"))
        modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
        return modules

    def test_no_internal_imports(self) -> None:
        offenders = sorted(
            name for name in self._imports() if name.split(".")[0] == "invora"
        )
        assert offenders == [], f"SDK потянул внутренние зависимости: {offenders}"

    def test_only_stdlib(self) -> None:
        roots = {name.split(".")[0] for name in self._imports()}
        third_party = {name for name in roots if name not in sys.stdlib_module_names}
        assert third_party == set(), f"лишние зависимости SDK: {third_party}"

    def test_module_is_importable_alone(self) -> None:
        """Файл должен работать без остального пакета."""
        source = SDK_SOURCE.read_text(encoding="utf-8")
        namespace: dict = {}
        exec(compile(source, str(SDK_SOURCE), "exec"), namespace)  # noqa: S102
        assert namespace["verify_signature"](
            SECRET, BODY, sign_webhook(SECRET, BODY, timestamp=1_700_000_000),
            now=1_700_000_000,
        )
