"""Проверка, принимает ли Amvera логин и пароль для git.

ЗАЧЕМ ОТДЕЛЬНЫЙ СКРИПТ. Вопрос «пароль верный или нет» упирается в то, что
пароль нельзя показывать: ни в переписке, ни в истории команд, ни в списке
процессов. Здесь он спрашивается без отображения на экране (`getpass`),
нигде не сохраняется и никуда не печатается — на выходе только код ответа
сервера и вывод по нему.

ЧТО ПРОВЕРЯЕТСЯ. Тот же адрес, к которому обращается git при push:
`/<пользователь>/<проект>/info/refs?service=git-upload-pack`. Ответ читается
напрямую, минуя помощник учётных данных — а он, как выяснилось, способен
молча подставить не тот пароль и запутать картину.

Ответы и что они значат:
    200  — сервер принял логин и пароль. Значит дело в клиенте git.
    401  — сервер отклонил их. Причины: двухфакторная авторизация
           (Amvera называет её причиной ошибок авторизации в консоли),
           не тот логин, либо адрес репозитория.
    404  — такого репозитория нет: адрес скопирован неточно.

Запуск:
    python scripts/check_amvera_auth.py
    python scripts/check_amvera_auth.py --user vkmoto --project invora
"""

from __future__ import annotations

import argparse
import base64
import getpass
import ssl
import sys

# Два подмодуля из одной посылки, и импортируются ЯВНО под своими именами:
# `import urllib.error` и `import urllib.request` вместе — повторное
# определение имени `urllib` в одной области, что линтер справедливо считает
# ошибкой (F811). А `from urllib import request` делает то же самое, поэтому
# имена разные — по одному на подмодуль.
from urllib import error as urllib_error
from urllib import request as urllib_request

DEFAULT_HOST = "git.mia0.amvera.ru"
DEFAULT_USER = "vkmoto"
DEFAULT_PROJECT = "invora"
TIMEOUT_SECONDS = 20
#: Только латиница. Заголовки HTTP кодируются в latin-1, и русский текст
#: в них падает с UnicodeEncodeError ещё до отправки запроса — проверено
#: на собственном User-Agent, из-за которого проверка не работала.
USER_AGENT = "amvera-auth-check/1.0"


def build_url(host: str, user: str, project: str) -> str:
    return f"https://{host}/{user}/{project}/info/refs?service=git-upload-pack"


def build_request(
    url: str, user: str, password: str, bearer: str | None = None
) -> urllib_request.Request:
    """Собрать запрос с авторизацией.

    Два способа, потому что сервер Amvera требует именно второй: на логин
    с паролем он отвечает `401` с заголовком `Bearer realm="amvera"`.
    Git сам так не умеет — `Basic` это единственное, что он отправляет
    по своей воле. Но заголовок можно задать вручную, и тогда проверяется
    гипотеза «дело в способе, а не в правах».

    Вынесено отдельно, чтобы заголовки можно было проверить тестом:
    ошибка в них стоит целого круга диагностики и выглядит как «связи нет».
    """
    if bearer:
        authorization = f"Bearer {bearer}"
    else:
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        authorization = f"Basic {token}"
    request = urllib_request.Request(
        url, headers={"Authorization": authorization, "User-Agent": USER_AGENT}
    )
    for name, value in request.headers.items():
        try:
            value.encode("latin-1")
        except UnicodeEncodeError as exc:  # pragma: no cover — страховка на будущее
            raise ValueError(
                f"заголовок {name} содержит символы вне latin-1: {exc}"
            ) from exc
    return request


def probe(
    url: str, user: str, password: str, bearer: str | None = None
) -> tuple[int | None, str]:
    """Обратиться к репозиторию с указанными данными.

    Возвращает код ответа и заголовок `WWW-Authenticate` (если сервер его дал):
    по нему видно, какой способ входа сервер вообще предлагает.
    """
    request = build_request(url, user, password, bearer)
    context = ssl.create_default_context()
    try:
        with urllib_request.urlopen(
            request, timeout=TIMEOUT_SECONDS, context=context
        ) as reply:
            return reply.status, reply.headers.get("WWW-Authenticate", "")
    except urllib_error.HTTPError as exc:
        return exc.code, exc.headers.get("WWW-Authenticate", "") if exc.headers else ""
    except Exception as exc:  # noqa: BLE001 — нужен точный класс и текст
        print(f"Не удалось соединиться: {type(exc).__name__}: {exc}")
        return None, ""


def verdict_bearer(status: int | None, challenge: str) -> str:
    """Вывод для попытки с токеном."""
    if status is None:
        return "Связи нет — проверьте интернет или адрес."
    if status in (200, 404):
        return (
            "ТОКЕН ПРИНЯТ ВХОДОМ.\n"
            "Это главное: общий вход пропускает с токеном, значит push возможен —\n"
            "git умеет отправлять свой заголовок, и я дам точную команду.\n"
            "Осталось убедиться, что открыт именно нужный репозиторий:\n"
            "  404 здесь означает, что вход пройден, а репозитория по адресу нет —\n"
            "  тогда адрес надо сверить на вкладке «Репозиторий»."
        )
    if status == 401:
        return (
            "Токен НЕ ПРИНЯТ входом.\n"
            "Этот токен выдан для MCP-сервера, и git-репозиторий им не открывается.\n"
            "Вывод: нужен именно токен доступа к репозиторию, а не MCP-токен.\n"
            "Вопрос в поддержку становится точным: где взять такой токен."
        )
    if status == 403:
        return (
            "Токен принят входом, но прав на репозиторий НЕТ.\n"
            "Значит вход пройден, а доступ к проекту не выдан."
        )
    return f"Неожиданный ответ сервера: {status}."


def verdict(status: int | None, challenge: str) -> str:
    if status is None:
        return "Связи нет — проверьте интернет или адрес."
    if status == 200:
        return (
            "Логин и пароль ПРИНЯТЫ.\n"
            "Значит помощник учётных данных подставлял не тот пароль.\n"
            "Дальше: сохранить пароль явно (git credential approve) "
            "или отключить помощник на одну команду (git -c credential.helper=)."
        )
    if status == 401:
        extra = f"\nСервер предлагает способ входа: {challenge}" if challenge else ""
        if challenge.lower().startswith("bearer"):
            return (
                "Логин и пароль тут НЕ ПРИ ЧЁМ: сервер требует вход по токену\n"
                "(Bearer), а git умеет отправлять только логин с паролем (Basic).\n"
                "Значит push по HTTPS с паролем невозможен в принципе, сколько бы\n"
                "раз его ни вводить.\n"
                "Что делать:\n"
                "  1. искать в личном кабинете токен доступа (раздел Безопасность);\n"
                "  2. писать в поддержку support@amvera.ru с этим заголовком —\n"
                "     вопрос к ним точный: как отправлять код при требовании Bearer\n"
                "     и для чего предназначены SSH-ключи кабинета;\n"
                "  3. собирать из GitHub, а прямой push отложить." + extra
            )
        return (
            "Логин или пароль ОТКЛОНЕНЫ сервером.\n"
            "Проверьте по порядку:\n"
            "  1. двухфакторную авторизацию — Amvera называет её причиной\n"
            "     ошибок авторизации в консоли, её советуют отключить;\n"
            "  2. логин: в адресе стоит ник, но для входа иногда нужен e-mail;\n"
            "  3. адрес репозитория — сверьте на вкладке «Репозиторий»." + extra
        )
    if status == 404:
        return (
            "Репозиторий НЕ НАЙДЕН, хотя данные могли быть верными.\n"
            "Сверьте адрес на вкладке «Репозиторий» приложения."
        )
    return f"Неожиданный ответ сервера: {status}."


def main() -> int:
    parser = argparse.ArgumentParser(description="Проверка доступа к git-репозиторию Amvera")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--user", default=DEFAULT_USER, help="логин учётной записи Amvera")
    parser.add_argument("--project", default=DEFAULT_PROJECT, help="имя проекта в адресе")
    parser.add_argument(
        "--bearer",
        action="store_true",
        help="вместо пары логин-пароль отправить токен заголовком Authorization: Bearer",
    )
    parser.add_argument(
        "--paths",
        action="store_true",
        help="сравнить ответы для верного адреса, несуществующего проекта и корня сайта",
    )
    args = parser.parse_args()

    url = build_url(args.host, args.user, args.project)
    print(f"Проверяю: {url}")
    print(f"Пользователь: {args.user}")
    if args.bearer:
        print("Способ входа: токен в заголовке (Bearer).")
        print("Токен вводится без отображения и нигде не сохраняется.")
    else:
        print("Способ входа: логин и пароль (Basic), как это делает git.")
        print("Пароль вводится без отображения и нигде не сохраняется.")
    print()

    secret = getpass.getpass("Токен: " if args.bearer else "Пароль Amvera: ")
    if not secret:
        print("Ничего не введено — проверка отменена.")
        return 2

    password = "" if args.bearer else secret
    bearer = secret if args.bearer else None
    status, challenge = probe(url, args.user, password, bearer)
    print()
    print(f"Ответ сервера: {status if status is not None else 'нет ответа'}")
    if challenge:
        print(f"Сервер требует: {challenge}")
    print(verdict_bearer(status, challenge) if args.bearer else verdict(status, challenge))

    if args.paths:
        print()
        print("=== Сравнение адресов ===")
        variants = [
            ("верный адрес", url),
            ("несуществующий проект", build_url(args.host, args.user, "net-takogo-proekta")),
            ("несуществующий пользователь", build_url(args.host, "net-takogo-polzovatelya", "x")),
            ("корень сайта", f"https://{args.host}/"),
        ]
        for title, candidate in variants:
            code, header = probe(candidate, args.user, password, bearer)
            shown = code if code is not None else "нет ответа"
            print(f"  {title}: {shown}   {header}")
        print()
        print(
            "Если у всех адресов одинаковый ответ, значит отвечает общий вход\n"
            "и по ответу нельзя судить, существует ли репозиторий.\n"
            "Если у несуществующих 404 — адрес верный, дело только в способе входа."
        )

    return 0 if (status == 200 or (args.bearer and status == 404)) else 1


if __name__ == "__main__":
    sys.exit(main())
