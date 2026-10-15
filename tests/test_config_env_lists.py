"""Проверки чтения списков из переменных окружения.

ПОЧЕМУ ЭТОТ ФАЙЛ ПОЯВИЛСЯ. На живом развёртывании приложение упало при
запуске и перезапускалось по кругу:

    pydantic_core._pydantic_core.ValidationError: 1 validation error for Settings
    solana_rpc_urls
      Input should be a valid list [input_value='https://api.mainnet-beta.solana.com']

Причина: переменная окружения — это всегда строка, а поле объявлено списком.
Разбор строки был написан для трёх списочных полей из четырёх, и забыто было
именно то, которое оказалось нужным на сервере. Глазами такое не ловится:
пока значение не пришло из окружения, поле ведёт себя правильно.

Поэтому проверки здесь двух видов:
  * КАЖДОЕ списочное поле обязано принимать обычную строку — перебором
    по модели, а не по памяти. Забудется четвёртое поле — упадёт тест,
    а не сервер;
  * значение обязано читаться в трёх привычных формах: один адрес, список
    через запятую, JSON. Форма JSON важна отдельно: без её разбора скобки
    и кавычки попали бы внутрь адреса, то есть получилась бы неработающая
    ссылка ВМЕСТО понятной ошибки.
"""

from __future__ import annotations

from typing import get_args, get_origin

import pytest

from invora.core.config import Settings

#: Поля-списки, которые обязаны читаться из окружения.
KNOWN_LIST_FIELDS = [
    "admin_telegram_ids",
    "bsc_rpc_urls",
    "solana_rpc_urls",
    "tron_block_rpc_urls",
    "tron_rpc_urls",
]


def is_list_field(annotation: object) -> bool:
    """Поле объявлено списком? Разбираем и `list[str]`, и `Annotated[list[str], …]`."""
    if get_origin(annotation) is list:
        return True
    if hasattr(annotation, "__metadata__"):
        inner = get_args(annotation)[0]
        return get_origin(inner) is list
    return False


def list_field_names() -> list[str]:
    return sorted(
        name
        for name, field in Settings.model_fields.items()
        if is_list_field(field.annotation)
    )


class TestDiscovery:
    def test_list_fields_are_found(self) -> None:
        """Перечисление полей идёт по модели, поэтому забыть поле нельзя."""
        assert list_field_names() == KNOWN_LIST_FIELDS

    def test_admin_ids_are_not_split_into_digits(self) -> None:
        """Список номеров — это номера целиком, а не цифры по одной."""
        settings = Settings(admin_telegram_ids="123,456")
        assert settings.admin_telegram_ids == [123, 456]


class TestEveryListFieldAcceptsAString:
    """Главная проверка: строка из окружения обязана превращаться в список."""

    @pytest.mark.parametrize("name", KNOWN_LIST_FIELDS)
    def test_single_value(self, name: str) -> None:
        """Одно значение без скобок — ровно тот случай, что уронил сервер."""
        value = "1" if name == "admin_telegram_ids" else "https://one.example"
        settings = Settings(**{name: value})
        parsed = getattr(settings, name)
        assert len(parsed) == 1, f"{name} не разобрал одиночное значение"

    @pytest.mark.parametrize("name", KNOWN_LIST_FIELDS)
    def test_comma_separated(self, name: str) -> None:
        if name == "admin_telegram_ids":
            value = "1,2"
        else:
            value = "https://one.example,https://two.example"
        settings = Settings(**{name: value})
        assert len(getattr(settings, name)) == 2

    @pytest.mark.parametrize("name", KNOWN_LIST_FIELDS)
    def test_with_spaces(self, name: str) -> None:
        if name == "admin_telegram_ids":
            value = " 1 , 2 "
        else:
            value = " https://one.example , https://two.example "
        settings = Settings(**{name: value})
        parsed = getattr(settings, name)
        assert len(parsed) == 2
        if name != "admin_telegram_ids":
            assert parsed[0] == "https://one.example", "пробелы не убраны"

    @pytest.mark.parametrize("name", KNOWN_LIST_FIELDS)
    def test_empty_string_gives_empty_list(self, name: str) -> None:
        settings = Settings(**{name: ""})
        assert getattr(settings, name) == []


class TestJsonFormIsAlsoUnderstood:
    """Кто-то будет задавать значение в форме JSON — она обязана работать."""

    @pytest.mark.parametrize("name", ["bsc_rpc_urls", "solana_rpc_urls", "tron_rpc_urls"])
    def test_json_list_of_urls(self, name: str) -> None:
        settings = Settings(**{name: '["https://one.example", "https://two.example"]'})
        parsed = getattr(settings, name)
        assert parsed == ["https://one.example", "https://two.example"], (
            "скобки и кавычки попали внутрь адреса"
        )

    def test_json_list_of_ids(self) -> None:
        settings = Settings(admin_telegram_ids="[123, 456]")
        assert settings.admin_telegram_ids == [123, 456]

    def test_broken_json_falls_back_to_commas(self) -> None:
        """Порванный JSON не должен ронять запуск: разберём как список."""
        settings = Settings(bsc_rpc_urls="[https://one.example,https://two.example")
        assert settings.bsc_rpc_urls == ["[https://one.example", "https://two.example"]

    def test_real_lists_still_work(self) -> None:
        """Значения, заданные кодом и тестами, продолжают работать как прежде."""
        settings = Settings(
            tron_rpc_urls=["https://a.example"],
            bsc_rpc_urls=["https://b.example"],
            solana_rpc_urls=["https://c.example"],
            admin_telegram_ids=[1, 2],
        )
        assert settings.tron_rpc_urls == ["https://a.example"]
        assert settings.solana_rpc_urls == ["https://c.example"]
        assert settings.admin_telegram_ids == [1, 2]


class TestTheFailureThatHappened:
    """Проверка ровно того случая, который остановил развёртывание."""

    def test_solana_from_a_plain_url(self) -> None:
        value = "https://api.mainnet-beta.solana.com"
        settings = Settings(solana_rpc_urls=value)
        assert settings.solana_rpc_urls == [value]

    def test_first_tron_address_is_still_returned(self) -> None:
        """`tron_primary_rpc` берёт первый адрес — проверяем, что разбор его не сломал."""
        settings = Settings(tron_rpc_urls="https://first.example,https://second.example")
        assert settings.tron_primary_rpc == "https://first.example"
