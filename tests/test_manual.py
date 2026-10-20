"""Проверки учебника — файла справки.

ЗАЧЕМ ОТДЕЛЬНЫЙ НАБОР. У справки свой способ ломаться: текст на месте,
а ссылка ведёт в никуда. Человек нажимает пункт оглавления и попадает
в никуда — и это ровно то, ради чего справка и открывалась. Обычные
проверки «страница отдаётся» такое не ловят: отдаётся-то она нормально.

Поэтому здесь сверяется САМА СТРУКТУРА: каждый пункт оглавления обязан
указывать на существующий раздел, каждый раздел — быть в оглавлении,
а на странице не должно быть ни одной внешней ссылки (учебник читают
и в закрытой сети).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

MANUAL = Path(__file__).resolve().parents[1] / "src" / "invora" / "static" / "manual.html"

#: Главы, которые обязаны быть: это и есть содержание учебника.
REQUIRED_CHAPTERS = (
    "О чём этот учебник",
    "Большая картина",
    "Путь платежа",
    "Четыре сети",
    "API: зачем и как",
    "Панели",
    "Безопасность",
    "Эксплуатация",
    "Словарь терминов",
)

#: Сети, разобранные по отдельности — просили особенно подробно.
REQUIRED_NETWORKS = ("Tron", "BSC", "TON", "Solana")


@pytest.fixture(scope="module")
def page() -> str:
    return MANUAL.read_text(encoding="utf-8")


def anchors(page: str) -> list[str]:
    """Куда ведут ссылки внутри страницы."""
    return re.findall(r'href="#([^"]+)"', page)


def ids(page: str) -> set[str]:
    """Какие разделы на странице существуют."""
    return set(re.findall(r'id="([^"]+)"', page))


class TestStructure:
    """Структура справки: оглавление и разделы должны совпадать."""

    def test_every_toc_link_leads_somewhere(self, page: str) -> None:
        """Пункт оглавления, ведущий в никуда, обесценивает всю справку."""
        existing = ids(page)
        broken = sorted({target for target in anchors(page) if target not in existing})
        assert broken == [], f"ссылки в никуда: {broken}"

    def test_every_chapter_is_in_the_table_of_contents(self, page: str) -> None:
        """Обратная проверка: раздел, которого нет в оглавлении, не найдут."""
        toc = page[page.find('class="toc"') : page.find("help-body")]
        listed = set(re.findall(r'href="#([^"]+)"', toc))
        chapters = set(re.findall(r'class="chapter" id="([^"]+)"', page))
        missing = sorted(chapters - listed - {"toc"})
        assert missing == [], f"разделы не попали в оглавление: {missing}"

    def test_there_is_a_way_back_to_the_contents(self, page: str) -> None:
        """Из каждой главы должен быть возврат к оглавлению."""
        chapters = len(re.findall(r'class="chapter" id="', page))
        returns = len(re.findall(r'href="#toc"', page))
        assert returns >= chapters, f"глав {chapters}, возвратов {returns}"

    def test_required_chapters_are_present(self, page: str) -> None:
        for chapter in REQUIRED_CHAPTERS:
            assert chapter in page, f"нет главы «{chapter}»"

    def test_networks_are_described_separately(self, page: str) -> None:
        body = page[page.find('id="chains"') :]
        for network in REQUIRED_NETWORKS:
            assert network in body, f"сеть {network} не разобрана"


class TestPage:
    """Страница отдаётся и ведёт себя как справка."""

    def test_served_at_manual(self, client: TestClient) -> None:
        response = client.get("/manual")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")

    def test_no_placeholders_left(self, client: TestClient) -> None:
        body = client.get("/manual").text
        assert "{{" not in body and "}}" not in body

    def test_no_external_links(self, client: TestClient) -> None:
        """Наружу учебник ведёт только к нашему боту и за шрифтами.

        Бот — наш собственный адрес, шрифты разрешил владелец. Любой третий
        адрес означал бы, что внутренний документ уводит читателя в сторону.
        """
        body = client.get("/manual").text
        external = re.findall(r'href="(https?://[^"]+)"', body)
        allowed = ("fonts.googleapis.com", "fonts.gstatic.com", "t.me/")
        unexpected = [
            link for link in external if not any(marker in link for marker in allowed)
        ]
        assert unexpected == [], f"внешние ссылки: {unexpected}"

    def test_no_scripts(self, client: TestClient) -> None:
        assert "<script" not in client.get("/manual").text

    def test_no_dead_anchors(self, client: TestClient) -> None:
        body = client.get("/manual").text
        assert 'href="#"' not in body
        assert 'href=""' not in body

    def test_not_linked_from_client_pages(self, client: TestClient) -> None:
        """Учебник — внутренняя база знаний, а не материал для клиентов.

        Ссылок на него с публичных страниц быть не должно: клиент, попавший
        в объяснение внутренних механизмов, — это не то, что ему нужно,
        а сервису не полезно. Доступ остаётся по прямому адресу.
        """
        for source in ("/", "/docs"):
            body = client.get(source).text
            assert 'href="/manual"' not in body, source
            assert "/manual" not in body, source

    def test_not_indexed_by_search_engines(self, client: TestClient) -> None:
        """Страница открыта по адресу, но поисковикам её показывать незачем."""
        body = client.get("/manual").text
        assert 'name="robots"' in body
        assert "noindex" in body

    def test_marked_as_internal(self, client: TestClient) -> None:
        """Читатель должен сразу понимать, что это внутренний документ."""
        assert "Внутренний документ" in client.get("/manual").text

    def test_readme_points_to_the_manual(self) -> None:
        """Единственная ссылка на учебник живёт в README репозитория."""
        readme = (MANUAL.parents[3] / "README.md").read_text(encoding="utf-8")
        assert "manual.html" in readme
        assert "/manual" in readme

    def test_links_from_the_manual_work(self, client: TestClient) -> None:
        """Ссылки на другие страницы приложения тоже должны отвечать."""
        body = client.get("/manual").text
        for path in sorted(set(re.findall(r'href="(/[^"#]*)"', body))):
            assert client.get(path).status_code == 200, path
