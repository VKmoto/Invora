"""Проверки документации API: страница, ссылки, примеры.

ЗАЧЕМ. Документация — такая же часть сервиса, как код, и ломается она
тихо: ссылка уводит в никуда, пример содержит выдуманный домен, плейсхолдер
остался неподставленным. Всё это видит только читатель, и обычно — уже
после того, как не смог подключиться.

Проверяется то, на чём спотыкается читатель:
  * страница вообще отдаётся и содержит нужные разделы;
  * примеры указывают на настоящий адрес сервиса, а не на `localhost`;
  * в схеме есть те запросы, которые описаны в тексте;
  * «документация» и «песочница» — разные адреса и обе живые.
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from invora.api.app import create_app

#: Разделы, без которых руководство бесполезно.
REQUIRED_SECTIONS = (
    "Авторизация",
    "Создание счёта",
    "Статусы счёта",
    "Вебхуки",
    "Звёзды Telegram",
    "Ошибки",
    "Служебные адреса",
)


class TestGuidePage:
    def test_served_at_docs(self, client: TestClient) -> None:
        response = client.get("/docs")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")

    def test_has_required_sections(self, client: TestClient) -> None:
        body = client.get("/docs").text
        for section in REQUIRED_SECTIONS:
            assert section in body, f"в документации нет раздела «{section}»"

    def test_no_placeholders_left(self, client: TestClient) -> None:
        """Незаполненный плейсхолдер на странице — это позор, а не мелочь."""
        body = client.get("/docs").text
        assert "{{" not in body and "}}" not in body

    def test_examples_use_the_real_address(self, client: TestClient) -> None:
        """Локальный адрес в примере вреден: его вставят и будут искать причину."""
        body = client.get("/docs").text
        assert "127.0.0.1" not in body
        assert "localhost" not in body
        assert "http://testserver" in body, "адрес сервиса не подставлен в примеры"

    def test_endpoints_from_the_text_are_documented(self, client: TestClient) -> None:
        body = client.get("/docs").text
        for endpoint in (
            "POST /v1/invoices",
            "POST /v1/invoices/{public_id}/cancel",
            "GET /v1/invoices/{public_id}",
            "POST /v1/stars/payments",
            "POST /v1/stars/refunds",
            "GET /v1/webhooks/deliveries",
        ):
            assert endpoint in body, f"не описан запрос {endpoint}"

    def test_signature_is_explained(self, client: TestClient) -> None:
        """Подпись — то место, где ошибаются чаще всего, и молчать о ней нельзя."""
        body = client.get("/docs").text
        assert "X-Invora-Signature" in body
        assert "HMAC-SHA256" in body
        assert "compare_digest" in body, "не сказано про безопасное сравнение"
        assert "сырое тело" in body, "не сказано, что подписывается сырое тело"

    def test_webhook_events_are_named(self, client: TestClient) -> None:
        body = client.get("/docs").text
        assert "payment.confirmed" in body
        assert "payment.reverted" in body
        assert "X-Invora-Delivery" in body, "не описан ключ идемпотентности"

    def test_no_scripts_or_external_resources(self, client: TestClient) -> None:
        body = client.get("/docs").text
        assert "<script" not in body
        assert "http://" not in body.replace("http://testserver", "")

    def test_links_lead_somewhere_real(self, client: TestClient) -> None:
        """Каждая внутренняя ссылка обязана отвечать, а не уводить в 404."""
        body = client.get("/docs").text
        internal = set(re.findall(r'href="(/[^"#]*)"', body))
        assert internal, "на странице нет внутренних ссылок"
        for path in sorted(internal):
            response = client.get(path)
            assert response.status_code == 200, f"ссылка {path} не работает"

    def test_bot_link_is_present(self, client: TestClient) -> None:
        assert "https://t.me/IamInvora_bot" in client.get("/docs").text


class TestSwaggerMoved:
    """`/docs` — руководство для человека, `/swagger` — схема для машин."""

    def test_swagger_is_alive(self, client: TestClient) -> None:
        response = client.get("/swagger")
        assert response.status_code == 200
        assert "swagger" in response.text.lower()

    def test_docs_is_not_swagger(self, client: TestClient) -> None:
        body = client.get("/docs").text
        assert "swagger-ui" not in body.lower(), "на /docs отдалась песочница"

    def test_schema_is_available(self, client: TestClient) -> None:
        schema = client.get("/openapi.json").json()
        assert "/v1/invoices" in schema["paths"]
        assert schema["info"]["title"] == "Invora API"


class TestLandingLinks:
    """Ссылки на лендинге должны вести туда, где что-то есть."""

    def test_api_link_points_to_the_guide(self, client: TestClient) -> None:
        body = client.get("/").text
        # В шапке — короткая ссылка, в подвале — название раздела.
        assert '<a href="/docs">API</a>' in body
        assert '<a href="/docs">Справочник</a>' in body

    def test_bot_button_points_to_the_bot(self, client: TestClient) -> None:
        body = client.get("/").text
        assert 'href="https://t.me/IamInvora_bot"' in body

    def test_state_link_shows_something_readable(self, client: TestClient) -> None:
        """«Состояние» ведёт на /readyz, а не на /healthz.

        `/healthz` отвечает `{"status":"ok"}` — это для автоматических
        проверок. Человеку полезнее `/readyz`: там видно и состояние базы.
        """
        body = client.get("/").text
        assert '<a href="/readyz">Состояние</a>' in body
        assert "/healthz" not in body

    def test_machine_schema_is_not_offered_as_a_button(self, client: TestClient) -> None:
        """`/openapi.json` — JSON для программ: кнопкой человеку его не даём.

        Нажав кнопку и увидев стену JSON, человек решит, что документации
        нет. Поэтому машинная схема упоминается только там, где её ищут
        осознанно, — текстовой ссылкой в подвале, рядом со «Состоянием».
        """
        import re

        landing = client.get("/").text
        assert not re.search(
            r'<a class="[^"]*(?:button|btn)[^"]*" href="/openapi\.json"', landing
        ), "машинная схема предложена кнопкой"
        guide = client.get("/docs").text
        assert '<a class="button ghost" href="/openapi.json">' not in guide
        assert "человеку читать нечего" in guide

    def test_openapi_and_health_links_work(self, client: TestClient) -> None:
        for path in ("/openapi.json", "/readyz", "/docs", "/swagger"):
            assert client.get(path).status_code == 200, path


class TestLinkAudit:
    """Каждая внутренняя ссылка обязана отвечать 200 — на обеих страницах."""

    @pytest.mark.parametrize("page", ["/", "/docs"])
    def test_every_internal_link_responds(self, client: TestClient, page: str) -> None:
        body = client.get(page).text
        internal = sorted(set(re.findall(r'href="(/[^"#]*)"', body)))
        assert internal, f"{page}: внутренних ссылок не найдено"
        broken = [
            path for path in internal if client.get(path).status_code != 200
        ]
        assert broken == [], f"{page}: ссылки в никуда: {broken}"

    @pytest.mark.parametrize("page", ["/", "/docs"])
    def test_external_links_are_expected_ones(self, client: TestClient, page: str) -> None:
        """Наружу ведут только бот и шрифты.

        Бот — единственная внешняя ССЫЛКА. Шрифты — не ссылка для человека,
        а ресурс оформления: их разрешил владелец, потому что типографика
        часть дизайна. Любой другой адрес означал бы, что страница уводит
        клиента к третьим лицам.
        """
        body = client.get(page).text
        external = sorted(set(re.findall(r'href="(https?://[^"]+)"', body)))
        allowed = ("https://t.me/IamInvora_bot", "fonts.googleapis.com", "fonts.gstatic.com")
        unexpected = [
            link for link in external if not any(marker in link for marker in allowed)
        ]
        assert unexpected == [], unexpected

    @pytest.mark.parametrize("page", ["/", "/docs"])
    def test_no_anchors_to_nowhere(self, client: TestClient, page: str) -> None:
        body = client.get(page).text
        assert 'href="#"' not in body, f"{page}: ссылка-заглушка"
        assert "href=\"\"" not in body
