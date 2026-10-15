"""Проверки вспомогательного скрипта доступа к Amvera.

ПОЧЕМУ ЭТОТ ФАЙЛ ПОЯВИЛСЯ. Скрипт проверки доступа не работал по причине,
которую видно только в момент отправки запроса: в заголовке `User-Agent`
стоял русский текст, а заголовки HTTP кодируются в latin-1. Запрос падал
с `UnicodeEncodeError` ещё до соединения, а выглядело это как «связи нет» —
и увело диагностику в сторону сети вместо собственного кода.

Проверка ловит именно этот класс ошибок: заголовки обязаны быть
латиницей, и это утверждается тестом, а не внимательностью.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_amvera_auth.py"


def load_module():
    """Загрузить скрипт как модуль: он лежит вне пакета."""
    spec = importlib.util.spec_from_file_location("check_amvera_auth", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def module():
    return load_module()


class TestHeaders:
    def test_request_headers_are_latin1(self, module) -> None:
        """Заголовки должны кодироваться в latin-1 — иначе запрос не уйдёт.

        Ровно на этом скрипт и споткнулся: русский User-Agent не проходит
        кодирование заголовков и падает ДО отправки.
        """
        request = module.build_request(
            module.build_url("example.invalid", "user", "project"),
            "user",
            "пароль-с-кириллицей",
        )
        for name, value in request.headers.items():
            value.encode("latin-1")  # не должно бросить исключение

    def test_user_agent_is_ascii(self, module) -> None:
        assert module.USER_AGENT.isascii(), "User-Agent обязан быть латиницей"

    def test_authorization_is_base64_ascii(self, module) -> None:
        request = module.build_request(
            module.build_url("example.invalid", "user", "secret"), "user", "secret"
        )
        auth = request.get_header("Authorization")
        assert auth is not None
        assert auth.startswith("Basic ")
        assert auth.isascii()

    def test_password_with_cyrillic_does_not_break_building(self, module) -> None:
        """Пароль может быть любым: в заголовок он попадает уже в base64."""
        request = module.build_request(
            module.build_url("example.invalid", "user", "project"),
            "user",
            "Пароль-Ёж-123",
        )
        assert request.get_header("Authorization").isascii()


class TestUrl:
    def test_url_points_at_git_smart_http(self, module) -> None:
        url = module.build_url("git.example.ru", "vkmoto", "invora")
        assert url == (
            "https://git.example.ru/vkmoto/invora/info/refs?service=git-upload-pack"
        )


class TestVerdicts:
    def test_bearer_challenge_is_named_as_the_real_cause(self, module) -> None:
        """Ответ Amvera: Bearer. Пароль тут ни при чём — и скрипт обязан это сказать.

        Именно этот заголовок объяснил всё: git умеет только Basic, сервер
        требует Bearer, поэтому push с паролем не проходит ни с каким паролем.
        """
        monkey = 'Bearer realm="amvera", error="no_token"'
        text = module.verdict(401, monkey)
        lowered = text.lower()
        assert "токен" in lowered
        assert "не при чём" in lowered
        assert "support@amvera.ru" in text
        assert monkey in text

    def test_401_without_bearer_still_checks_password(self, module) -> None:
        text = module.verdict(401, "Basic realm='git'")
        assert "ОТКЛОНЕНЫ" in text

    def test_401_names_two_factor_and_login(self, module) -> None:
        text = module.verdict(401, "Basic realm='git'")
        assert "ОТКЛОНЕНЫ" in text
        assert "двухфакторную" in text
        assert "Basic realm='git'" in text

    def test_200_points_at_credential_helper(self, module) -> None:
        text = module.verdict(200, "")
        assert "ПРИНЯТЫ" in text
        assert "credential" in text

    def test_404_points_at_the_address(self, module) -> None:
        assert "НЕ НАЙДЕН" in module.verdict(404, "")

    def test_no_answer_does_not_blame_credentials(self, module) -> None:
        text = module.verdict(None, "")
        assert "Связи нет" in text

    def test_unknown_code_is_reported(self, module) -> None:
        assert "500" in module.verdict(500, "")
