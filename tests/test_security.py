"""Секреты: API-ключи, шифрование, подпись вебхуков."""

from __future__ import annotations

import hashlib

import pytest

from invora.core.security import (
    IssuedApiKey,
    SecretBox,
    SecurityError,
    constant_time_equals,
    generate_webhook_secret,
    hash_api_key,
    mask_secret,
    sign_webhook,
    verify_webhook,
)

SECRET = "test-webhook-secret"


class TestApiKeys:
    def test_generated_key_shape(self) -> None:
        issued = IssuedApiKey.generate()
        assert issued.full_key.startswith("inv_live_")
        assert issued.prefix == issued.full_key[:16]
        assert issued.key_hash == hashlib.sha256(issued.full_key.encode()).hexdigest()

    def test_keys_are_unique(self) -> None:
        assert len({IssuedApiKey.generate().full_key for _ in range(100)}) == 100

    def test_hash_is_deterministic_and_not_reversible(self) -> None:
        key = "inv_live_supersecret"
        assert hash_api_key(key) == hash_api_key(key)
        assert key not in hash_api_key(key)  # хеш не должен содержать исходный ключ

    def test_prefix_matches_hash_source(self) -> None:
        issued = IssuedApiKey.generate()
        assert hash_api_key(issued.full_key) == issued.key_hash


class TestSecretBox:
    def test_roundtrip(self) -> None:
        box = SecretBox(SecretBox.generate_key())
        assert box.decrypt(box.encrypt("whsec_12345")) == "whsec_12345"

    def test_ciphertext_is_not_plaintext(self) -> None:
        box = SecretBox(SecretBox.generate_key())
        assert "whsec_12345" not in box.encrypt("whsec_12345")

    def test_same_plaintext_gives_different_ciphertext(self) -> None:
        # Fernet добавляет случайный IV: одинаковые секреты не должны быть видны в БД.
        box = SecretBox(SecretBox.generate_key())
        assert box.encrypt("same") != box.encrypt("same")

    def test_wrong_key_fails(self) -> None:
        encrypted = SecretBox(SecretBox.generate_key()).encrypt("secret")
        other = SecretBox(SecretBox.generate_key())
        with pytest.raises(SecurityError, match="расшифровать"):
            other.decrypt(encrypted)

    def test_empty_key_rejected(self) -> None:
        with pytest.raises(SecurityError, match="не задан"):
            SecretBox("")

    def test_invalid_key_rejected(self) -> None:
        with pytest.raises(SecurityError, match="Fernet"):
            SecretBox("not-a-fernet-key")

    def test_generated_key_is_usable(self) -> None:
        SecretBox(SecretBox.generate_key())


class TestWebhookSignature:
    def test_valid_signature_verifies(self) -> None:
        body = b'{"event":"payment.confirmed"}'
        header = sign_webhook(SECRET, body, timestamp=1_700_000_000)
        assert verify_webhook(SECRET, body, header, now=1_700_000_000) is True

    def test_header_shape(self) -> None:
        header = sign_webhook(SECRET, b"{}", timestamp=1_700_000_000)
        assert header.startswith("t=1700000000,v1=")
        assert len(header.split("v1=")[1]) == 64  # sha256 в hex

    def test_tampered_body_fails(self) -> None:
        header = sign_webhook(SECRET, b'{"amount":1}', timestamp=1_700_000_000)
        assert verify_webhook(SECRET, b'{"amount":2}', header, now=1_700_000_000) is False

    def test_wrong_secret_fails(self) -> None:
        body = b"{}"
        header = sign_webhook(SECRET, body, timestamp=1_700_000_000)
        assert verify_webhook("other-secret", body, header, now=1_700_000_000) is False

    def test_replay_outside_window_fails(self) -> None:
        body = b"{}"
        header = sign_webhook(SECRET, body, timestamp=1_700_000_000)
        # Тот же валидный запрос через час — уже не принимается.
        assert verify_webhook(SECRET, body, header, now=1_700_000_000 + 3600) is False

    def test_replay_inside_window_passes(self) -> None:
        body = b"{}"
        header = sign_webhook(SECRET, body, timestamp=1_700_000_000)
        assert verify_webhook(SECRET, body, header, now=1_700_000_000 + 60) is True

    @pytest.mark.parametrize(
        "header",
        ["", "garbage", "t=abc,v1=deadbeef", "v1=deadbeef", "t=1700000000", "t=1700000000,v1="],
    )
    def test_malformed_header_never_raises(self, header: str) -> None:
        assert verify_webhook(SECRET, b"{}", header) is False

    def test_signature_is_stable_for_fixed_timestamp(self) -> None:
        body = b'{"a":1}'
        assert sign_webhook(SECRET, body, 123) == sign_webhook(SECRET, body, 123)

    def test_timestamp_is_covered_by_signature(self) -> None:
        # Подмена только timestamp должна ломать подпись, иначе replay не закрыт.
        body = b"{}"
        header = sign_webhook(SECRET, body, timestamp=1_700_000_000)
        forged = header.replace("t=1700000000", "t=1700000100")
        assert verify_webhook(SECRET, body, forged, now=1_700_000_100) is False


class TestHelpers:
    def test_constant_time_equals(self) -> None:
        assert constant_time_equals("abc", "abc") is True
        assert constant_time_equals("abc", "abd") is False

    def test_webhook_secret_is_long_and_unique(self) -> None:
        secrets = {generate_webhook_secret() for _ in range(50)}
        assert len(secrets) == 50
        assert all(len(value) >= 32 for value in secrets)

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("", ""), ("ab", "**"), ("abcdefgh", "abcd****")],
    )
    def test_mask_secret(self, value: str, expected: str) -> None:
        assert mask_secret(value) == expected

    def test_mask_hides_most_of_real_key(self) -> None:
        issued = IssuedApiKey.generate()
        masked = mask_secret(issued.full_key)
        assert issued.full_key not in masked
        assert masked.count("*") >= len(issued.full_key) - 4
