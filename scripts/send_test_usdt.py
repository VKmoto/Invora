"""Отправить тестовые USDT в сети Nile — для проверки приёма платежей.

Зачем отдельный инструмент: чтобы проверить платёжный конвейер, нужно уметь
отправить ровно ту сумму, которую выставил сервис. Вручную это копирование
числа в кошелёк, и ошибка в одной цифре превращает проверку в отладку
недоплаты. Здесь сумма передаётся как есть, в младших единицах.

Инструмент **только для тестовых сетей**: он отказывается работать, если
`INVORA_TRON_NETWORK=mainnet`. Скрипт, которым можно случайно отправить
настоящие деньги, — плохой скрипт.

Приватный ключ берётся **из переменной окружения**, а не из аргумента: то,
что попало в командную строку, попадает в историю шелла. Ключ не печатается
и не сохраняется.

Запуск:
    $env:INVORA_PAYER_KEY="<приватный ключ>"
    python scripts/send_test_usdt.py --to <адрес> --amount-raw 1004271
    python scripts/send_test_usdt.py --to <адрес> --amount-raw 1004271 --broadcast

Без `--broadcast` выполняется пробный прогон: транзакция собирается, но не
уходит. Так видно энергию, комиссию и итоговую сумму, но ничего не тратится.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from invora.core.assets import get_asset  # noqa: E402
from invora.core.config import get_settings  # noqa: E402
from invora.core.money import format_raw  # noqa: E402

KEY_VARIABLE = "INVORA_PAYER_KEY"
#: Потолок комиссии в TRX (в SUN). Перевод TRC20 стоит заметно дешевле,
#: но потолок нужен: без него узел откажется собирать транзакцию.
DEFAULT_FEE_LIMIT_SUN = 100_000_000  # 100 TRX


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Отправить тестовые USDT (только тестовая сеть)")
    parser.add_argument("--to", required=True, help="адрес получателя")
    parser.add_argument(
        "--amount-raw",
        required=True,
        type=int,
        help="сумма в младших единицах токена (для 6 знаков 1 USDT = 1000000)",
    )
    parser.add_argument("--broadcast", action="store_true", help="действительно отправить")
    parser.add_argument(
        "--fee-limit",
        type=int,
        default=DEFAULT_FEE_LIMIT_SUN,
        help=f"потолок комиссии в SUN (по умолчанию {DEFAULT_FEE_LIMIT_SUN})",
    )
    return parser.parse_args()


def build_client(network: str, api_key: str):
    """Клиент tronpy на нужную сеть. Импорт внутри: без библиотеки скрипт
    должен объяснить, чего не хватает, а не падать на импорте."""
    try:
        from tronpy import Tron
        from tronpy.providers import HTTPProvider
    except ImportError as exc:  # pragma: no cover
        raise SystemExit(
            "нужна библиотека tronpy: python -m pip install tronpy"
        ) from exc

    provider = HTTPProvider(
        endpoint_uri=f"https://{'nile' if network == 'nile' else 'api'}.trongrid.io",
        # Щедрый таймаут: сборка транзакции — это несколько запросов подряд,
        # а публичный узел из российской сети отвечает медленно и неровно.
        timeout=90.0,
        api_key=api_key or None,
    )
    return Tron(provider=provider, network=network)


def network_refusal(settings) -> str | None:
    """Причина не отправлять, если она есть.

    Инструмент умеет подписывать и отправлять настоящие TRC20-переводы.
    На mainnet это означало бы отправку реальных денег, поэтому сеть
    проверяется отдельной функцией, а не условием посреди кода.
    """
    if settings.tron_network != "nile":
        return (
            f"сеть в настройках — {settings.tron_network}. Инструмент только для "
            "Nile: им нельзя случайно отправить настоящие деньги."
        )
    return None


def decode_node_message(raw: str) -> str:
    """Узел присылает текст ошибки в hex. Без этого он нечитаем."""
    if not raw:
        return ""
    try:
        return bytes.fromhex(raw).decode("utf-8", "replace")
    except ValueError:
        return raw


def broadcast(signed: dict, api_key: str, network: str) -> tuple[bool, str]:
    """Отправить подписанную транзакцию. Возвращает (успех, причина отказа).

    Отправляем через httpx, а **не** через `tronpy`. У него сессия
    переиспользует соединения, и после любой ошибки следующий запрос на том же
    клиенте виснет до таймаута: проверено — свежее соединение отвечает за
    2.8 с, тот же запрос через `tronpy` не отвечает вовсе. Наш собственный
    клиент (`chains/tron.py`) создаёт соединение на каждый запрос и потому
    этой болезнью не страдает.

    Побочная выгода: виден настоящий ответ узла. `SIGERROR` означает проблему
    с подписью, `CONTRACT_VALIDATE_ERROR` — что подпись принята, а до
    исполнения дело не дошло.
    """
    import httpx

    host = "nile" if network == "nile" else "api"
    url = f"https://{host}.trongrid.io/wallet/broadcasttransaction"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["TRON-PRO-API-KEY"] = api_key

    try:
        with httpx.Client(timeout=45.0) as client:
            response = client.post(url, json=signed, headers=headers)
        response.raise_for_status()
        body = response.json()
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {str(exc)[:200]}"

    if body.get("result") is True:
        return True, ""
    code = body.get("code", "неизвестный код")
    return False, f"{code}: {decode_node_message(body.get('message', ''))}"


def main() -> int:
    args = parse_args()
    settings = get_settings()

    if settings.tron_network != "nile":
        print(f"ОТКАЗ: {network_refusal(settings)}")
        return 1

    raw_key = os.environ.get(KEY_VARIABLE, "").strip()
    if not raw_key:
        print(f"ОТКАЗ: не задан {KEY_VARIABLE}. Пример:")
        print(f'  $env:{KEY_VARIABLE}="<приватный ключ>"')
        return 1

    asset = get_asset("tron", "USDT")
    amount = args.amount_raw
    print(f"сеть:      {settings.tron_network}")
    print(f"токен:     {asset.key}  {asset.contract}")
    print(f"получатель: {args.to}")
    print(f"сумма:     {amount} младших единиц = {format_raw(amount, asset.decimals)} USDT")
    print()

    from tronpy.keys import PrivateKey

    try:
        private_key = PrivateKey(bytes.fromhex(raw_key))
    except Exception as exc:  # noqa: BLE001
        print(f"ОТКАЗ: ключ не разобран: {type(exc).__name__}")
        return 1

    sender = private_key.public_key.to_base58check_address()
    client = build_client(settings.tron_network, settings.trongrid_api_key)
    print(f"отправитель: {sender}")

    # Диагностические чтения идут ПОСЛЕ сборки и на отдельном клиенте.
    #
    # У tronpy есть неприятное свойство: чтение баланса несуществующего
    # аккаунта бросает AddressNotFound и оставляет соединение сломанным —
    # следующий запрос на том же клиенте висит до таймаута. Проверено:
    # свежий клиент собирает транзакцию за 0.5 с, а тот же клиент после
    # AddressNotFound не отвечает 20 с. Диагностика не должна ломать отправку.
    print("\nсобираю транзакцию…")
    contract = client.get_contract(asset.contract)
    try:
        txn = (
            contract.functions.transfer(args.to, amount)
            .with_owner(sender)
            .fee_limit(args.fee_limit)
            .build()
        )
    except Exception as exc:  # noqa: BLE001
        print(f"не удалось собрать: {type(exc).__name__}: {str(exc)[:200]}")
        return 1

    print(f"  txID: {txn.txid}")

    try:
        probe = build_client(settings.tron_network, settings.trongrid_api_key)
        probe_contract = probe.get_contract(asset.contract)
        token_balance = probe_contract.functions.balanceOf(sender)
        print(
            f"  баланс токена: {token_balance} младших единиц "
            f"= {format_raw(token_balance, asset.decimals)} USDT"
        )
        if token_balance < amount:
            print(
                f"  ВНИМАНИЕ: токенов меньше, чем отправляется "
                f"({format_raw(token_balance, asset.decimals)} < "
                f"{format_raw(amount, asset.decimals)}). Узел откажет."
            )
        try:
            print(f"  баланс TRX: {probe.get_account_balance(sender)} (на комиссию)")
        except Exception as exc:  # noqa: BLE001
            # Аккаунт ещё не создан в цепи — это не ошибка отправки.
            print(f"  баланс TRX: не прочитан ({type(exc).__name__})")
    except Exception as exc:  # noqa: BLE001
        print(f"  диагностика недоступна: {type(exc).__name__}")

    if not args.broadcast:
        print("\nПРОБНЫЙ ПРОГОН: транзакция не отправлена.")
        print("Повторите с --broadcast, когда убедитесь в сумме и получателе.")
        return 0

    print("\nподписываю и отправляю…")
    try:
        signed = txn.sign(private_key)
    except Exception as exc:  # noqa: BLE001
        print(f"не удалось подписать: {type(exc).__name__}: {str(exc)[:200]}")
        return 1

    accepted, error = broadcast(
        signed.to_json(), settings.trongrid_api_key, settings.tron_network
    )
    if not accepted:
        print(f"ОТКАЗ УЗЛА: {error}")
        print("\nРасшифровка кодов:")
        print("  SIGERROR                    — подпись не принята (проблема в ключе)")
        print("  CONTRACT_VALIDATE_ERROR     — подпись принята, но исполнение невозможно:")
        print("                                обычно счёт отправителя не создан или нет токенов")
        print("  BANDWITH_ERROR / OUT_OF_ENERGY — не хватает TRX на комиссию")
        return 1

    print("  транзакция принята сетью")
    print(f"  txID: {signed.txid}")
    print("\nПроверить: https://nile.tronscan.org/#/transaction/" + signed.txid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
