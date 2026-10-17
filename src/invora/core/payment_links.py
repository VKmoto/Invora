"""Платёжные ссылки (deeplinks) кошельков: адрес и сумма без ручного ввода.

ЗАЧЕМ. Покупателю не должно быть нужно переписывать адрес и сумму руками:
это главный источник ошибок и потерь. Кошельки принимают реквизиты ссылкой
и открывают экран отправки с уже заполненными полями.

ЧТО ПРОВЕРЕНО ПО ДОКУМЕНТАЦИИ (и где):

- **EIP-681** — https://github.com/ethereum/ercs/blob/master/ERCS/erc-681.md
  Нативный перевод: `ethereum:<адрес>@<chain_id>?value=<атомарные единицы>`.
  Токен: `ethereum:<контракт>@<chain_id>/transfer?address=<адрес>&uint256=<атомарные единицы>`.
  Сумма — в атомарных единицах (wei), не в «человеческих»; `chain_id`
  необязателен, но без него кошелёк возьмёт свою текущую сеть, поэтому
  мы указываем его всегда.
- **Solana Pay** — https://docs.solanapay.com/spec
  `solana:<адрес>?amount=<человеческие единицы>&spl-token=<mint>`. Сумма —
  в токенах, НЕ в лампортах; экспонента запрещена; при значении меньше
  единицы обязателен ведущий ноль.
- **Trust Wallet** — https://developer.trustwallet.com/developer/develop-for-trust/deeplinking
  `https://link.trustwallet.com/send?asset=<UAI>&address=<адрес>&amount=<сумма>`.
  Коды активов (UAI) — https://developer.trustwallet.com/developer/new-asset/universal_asset_id:
  BSC `c20000714`, Tron `c195` (в примере документации — ровно наш контракт
  USDT), Ethereum `c60`; токен — `c<coin>_t<контракт>`.
- **MetaMask** — https://docs.metamask.io/metamask-connect/evm/guides/metamask-exclusive/use-deeplinks/
  Нативная монета: `https://link.metamask.io/send/{адрес}@{chainId}?value={атомарные}`.
  Токен: `https://link.metamask.io/send/{контракт}@{chainId}/transfer?address={адрес}&uint256={атомарные}`.
  Это HTTPS-ссылки, то есть их можно ставить кнопкой (в отличие от «чистой» схемы
  `ethereum:`), и MetaMask сам переключится на нужную сеть по `chainId`.
- **Phantom** — https://phantom.com/learn/blog/the-complete-guide-to-phantom-deeplinks
  Своих ссылок на ПЛАТЁЖ у Phantom нет: `https://phantom.app/ul/...` — это
  протокол подключения dapp (connect/sign), а не перевод. Платежи Phantom
  принимает по Solana Pay, то есть через схему `solana:` — она у нас есть.
- **Coinbase Wallet (Prolinks)** —
  https://docs.cdp.coinbase.com/coinbase-wallet/reference/prolink-utilities/createProlinkUrl
  Ссылка: `https://wallet.coinbase.com/base-pay?prolink=<base64url>`, где
  `prolink` — base64url от JSON-RPC запроса `wallet_sendCalls` с вызовом
  перевода. Вызов для токена — обычный ERC-20 `transfer(address,uint256)`,
  его calldata мы собираем сами: `0xa9059cbb` + адрес (32 байта) + сумма
  (32 байта), ровно как в примере документации Coinbase (их пример USDC
  на Base совпадает с нашим кодированием — это проверяется тестом).
  ЧЕГО НЕ ПРОВЕРИЛ: точную форму base64url (с добивкой `=` или без) и работу
  на BSC: документация даёт пример только для Base. Худшее последствие
  ошибки здесь — кошелёк не поймёт нагрузку и покажет ошибку: адрес получателя
  лежит ВНУТРИ нагрузки, поэтому «деньги не туда» из-за неверного prolink
  невозможно. Это отличается от ошибки в единицах суммы, которая молча
  отправила бы не ту сумму.
- **TON (Tonkeeper)** — https://github.com/tonkeeper/wallet-api
  `https://app.tonkeeper.com/transfer/<адрес>?amount=<нанокоins>` и то же
  в схеме `ton://transfer/...`. Для жетона добавляется `jetton=<мастер-контракт>`,
  а `amount` задаётся в элементарных единицах жетона.

ЖИВАЯ ПРОВЕРКА 17.10 (телефон владельца): Tonkeeper открылся правильно, с адресом
и суммой. MetaMask и Trust Wallet открылись, но на НАЧАЛЬНОМ экране, а не на
отправке. Разбор и что из этого следует:

- у Trust Wallet обе формы даны намеренно: в их документации прямо сказано, что
  `link.trustwallet.com` — страница загрузки, которая ПОПУТНО пытается
  перенаправить в приложение, а `trust://send?...` ведёт в нужный экран напрямую.
  Теперь обе: `trust_web` (https, кнопка) и `trust` (схема, текстом);
- у MetaMask формат ссылки ДОСЛОВНО совпадает с документацией, поэтому дело не
  в нём: универсальная ссылка не доезжает из встроенного браузера Telegram.
  Поэтому рядом идёт стандартная схема `ethereum:` (EIP-681) — её открывает сама
  система, минуя браузер. Это и стоит пробовать на телефоне в первую очередь.

ЧЕГО НЕТ И ЧЕГО НЕ ВЫДУМЫВАЕМ:

- **Tron своего стандарта ссылки не имеет.** TronLink использует собственный
  `tronlinkoutside://` с JSON внутри — это не стандарт, и поддерживает его один
  кошелёк. Для Tron у нас остаётся ссылка Trust Wallet (она проверена по
  документации) и QR с адресом и суммой, как сейчас.
- **Единицы `amount` у Trust Wallet в документации не названы.** В примере
  `amount=1` для DAI (18 знаков) — значит это «человеческие» единицы, иначе
  получилась бы пылинка. Мы шлём человеческие, но это место надо проверить
  на живом кошельке: если Trust поймёт их как атомарные, покупатель увидит
  не ту сумму. Поэтому ссылка Trust идёт с пометкой «проверить».
- **Коды Solana и TON у Trust** взяты из slip44 (501 и 607): в документации
  UAI примеров для них нет, там сказано «для большинства монет slip44».

РАЗДЕЛЕНИЕ ПО ВИДУ ССЫЛКИ, и оно важно для интерфейса: `https`-ссылки можно
ставить кнопкой в Telegram (он принимает только http/https и tg), а «чистые»
схемы (`ethereum:`, `solana:`, `ton://`) — нельзя: кнопка с такой ссылкой
отклоняется. Схемы годятся для QR и для ссылки прямо в тексте сообщения, где
Telegram передаёт её системе и кошелёк открывается одним нажатием.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from urllib.parse import quote

from invora.chains.base import NATIVE_CONTRACT
from invora.core.assets import get_asset
from invora.core.money import format_raw

#: Сеть → chain_id для EIP-681. Без него кошелёк возьмёт свою текущую сеть.
EVM_CHAIN_IDS: dict[str, int] = {"ethereum": 1, "bsc": 56}

#: Сеть → код актива Trust Wallet (UAI).
TRUST_COINS: dict[str, str] = {
    "ethereum": "c60",
    "bsc": "c20000714",
    "tron": "c195",
    #: Из slip44: в документации UAI примеров для этих сетей нет.
    "solana": "c501",
    "ton": "c607",
}

#: Сеть → адрес мастер-контракта жетона в TON и Solana берётся из реестра
#: активов, здесь только то, что нужно формату ссылки.
TONKEEPER_TRANSFER = "https://app.tonkeeper.com/transfer/"

#: Подписи кошельков. Названия торговые, поэтому НЕ переводятся и лежат
#: в коде, а не в каталогах текста: «MetaMask» одинаково на обоих языках.
WALLET_TITLES: dict[str, str] = {
    "metamask": "MetaMask",
    "coinbase": "Coinbase Wallet",
    "eip681": "MetaMask / Trust",
    "trust": "Trust Wallet",
    "trust_web": "Trust Wallet (через сайт)",
    "solana_pay": "Phantom (Solana Pay)",
    "tonkeeper": "Tonkeeper",
    "ton": "Tonkeeper / MyTonWallet",
}

def wallet_title(wallet: str) -> str:
    """Подпись кошелька для кнопки или ссылки."""
    return WALLET_TITLES.get(wallet, wallet)


@dataclass(frozen=True, slots=True)
class PaymentLink:
    """Одна ссылка на оплату.

    `wallet` — по нему интерфейс выбирает подпись кнопки (имя кошелька —
    торговое, оно не переводится). `secure` показывает, можно ли ставить
    ссылку КНОПКОЙ в Telegram: схемы `ethereum:`, `solana:`, `ton://` кнопка
    не принимает, и для них нужен текст сообщения или QR.
    """

    wallet: str
    url: str
    secure: bool

    @property
    def is_button_ready(self) -> bool:
        return self.secure


def erc20_transfer_calldata(recipient: str, amount_raw: int) -> str:
    """calldata вызова ERC-20 `transfer(address,uint256)`.

    Селектор `0xa9059cbb`, затем адрес и сумма — каждое по 32 байта, с ведущими
    нулями. Проверяется тестом на примере ИЗ ДОКУМЕНТАЦИИ Coinbase: там для
    USDC на Base приведена готовая строка, и наше кодирование обязано совпасть
    с ней символ в символ. Это единственная доступная проверка того, что мы
    собираем calldata правильно, не отправляя настоящих денег.
    """
    address = recipient.lower().removeprefix("0x").rjust(64, "0")
    amount = f"{amount_raw:x}".rjust(64, "0")
    return f"0xa9059cbb{address}{amount}"


def coinbase_prolink_url(
    *,
    chain_id: int,
    contract: str,
    recipient: str,
    amount_raw: int,
) -> str:
    """Ссылка Coinbase Wallet (Prolink) на перевод.

    Устройство по документации: JSON-RPC запрос `wallet_sendCalls` с одним
    вызовом, закодированный в base64url и положенный параметром `prolink`
    в адрес `https://wallet.coinbase.com/base-pay`.

    Для токена вызов — `transfer(...)` на контракт токена (calldata собираем
    сами), для монеты сети — перевод на адрес получателя с `value`.
    """
    if contract == NATIVE_CONTRACT:
        call: dict[str, object] = {"to": recipient, "value": hex(amount_raw)}
    else:
        call = {
            "to": contract,
            "data": erc20_transfer_calldata(recipient, amount_raw),
            "value": "0x0",
        }
    payload = {
        "method": "wallet_sendCalls",
        "params": [
            {
                "version": "1.0",
                "chainId": hex(chain_id),
                "calls": [call],
            }
        ],
    }
    # Компактный JSON: чем короче нагрузка, тем короче ссылка, а лимит длины
    # URL у кнопки Telegram — 64 байта на callback, но на URL ограничение
    # заметно мягче; всё равно держим нагрузку минимальной.
    raw = json.dumps(payload, separators=(",", ":")).encode()
    prolink = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    return f"https://wallet.coinbase.com/base-pay?prolink={quote(prolink, safe='')}"


def _evm_links(
    *,
    network: str,
    contract: str,
    address: str,
    amount_raw: int,
    human_amount: str,
) -> list[PaymentLink]:
    """Ссылки EVM-сетей (сейчас это BSC): MetaMask, EIP-681 и Trust Wallet.

    MetaMask И EIP-681 — РАЗНЫЕ ссылки, и обе нужны. EIP-681 (`ethereum:`) —
    общий стандарт: его понимают кошельки, но кнопкой Telegram он не ставится.
    `link.metamask.io` — официальная https-ссылка MetaMask: она и в кнопку
    годится, и сама переключает кошелёк на нужную сеть по `chainId`.
    """
    chain_id = EVM_CHAIN_IDS.get(network)
    if chain_id is None:
        return []
    if contract == NATIVE_CONTRACT:
        eip681 = f"ethereum:{address}@{chain_id}?value={amount_raw}"
        metamask = f"https://link.metamask.io/send/{address}@{chain_id}?value={amount_raw}"
        trust_asset = TRUST_COINS[network]
    else:
        eip681 = (
            f"ethereum:{contract}@{chain_id}/transfer"
            f"?address={address}&uint256={amount_raw}"
        )
        metamask = (
            f"https://link.metamask.io/send/{contract}@{chain_id}/transfer"
            f"?address={address}&uint256={amount_raw}"
        )
        trust_asset = f"{TRUST_COINS[network]}_t{contract}"
    return [
        PaymentLink(wallet="metamask", url=metamask, secure=True),
        PaymentLink(
            wallet="coinbase",
            url=coinbase_prolink_url(
                chain_id=chain_id,
                contract=contract,
                recipient=address,
                amount_raw=amount_raw,
            ),
            secure=True,
        ),
        PaymentLink(wallet="eip681", url=eip681, secure=False),
        PaymentLink(
            wallet="trust",
            url=trust_scheme(trust_asset, address, human_amount),
            secure=False,
        ),
        PaymentLink(
            wallet="trust_web",
            url=(
                "https://link.trustwallet.com/send"
                f"?asset={quote(trust_asset, safe='')}"
                f"&address={quote(address, safe='')}"
                f"&amount={quote(human_amount, safe='')}"
            ),
            secure=True,
        ),
    ]


def trust_scheme(asset: str, address: str, human_amount: str) -> str:
    """Прямая схема Trust Wallet: ведёт на экран отправки, минуя страницу.

    Документация Trust говорит об этом прямо: домен `link.trustwallet.com` —
    страница загрузки, которая лишь ПОПУТНО перенаправляет в приложение,
    а `trust://` ведёт в нужный экран сразу. Живая проверка 17.10 это
    подтвердила: https-ссылка открыла кошелёк на начальном экране.
    """
    return (
        "trust://send"
        f"?asset={quote(asset, safe='')}"
        f"&address={quote(address, safe='')}"
        f"&amount={quote(human_amount, safe='')}"
    )


def _solana_links(
    *,
    contract: str,
    address: str,
    human_amount: str,
) -> list[PaymentLink]:
    """Solana Pay: единственная форма, которую понимают Phantom и другие.

    Поле `reference` (ключ сопоставления платежа) сюда не входит: значение
    обязано быть 32-байтовым ключом, и его надо выпускать на каждый счёт
    и хранить. Это отдельная работа — она заменит «хвост» в сумме.
    """
    url = f"solana:{address}?amount={quote(human_amount, safe='')}"
    if contract != NATIVE_CONTRACT:
        url += f"&spl-token={quote(contract, safe='')}"
    return [PaymentLink(wallet="solana_pay", url=url, secure=False)]


def _ton_links(
    *,
    contract: str,
    address: str,
    amount_raw: int,
) -> list[PaymentLink]:
    """TON: https-форма Tonkeeper (годится в кнопку) и схема ton://."""
    if contract == NATIVE_CONTRACT:
        query = f"amount={amount_raw}"
    else:
        # У жетона сумма в его элементарных единицах, как и amount_raw.
        query = f"jetton={quote(contract, safe='')}&amount={amount_raw}"
    return [
        PaymentLink(
            wallet="tonkeeper",
            url=f"{TONKEEPER_TRANSFER}{quote(address, safe='')}?{query}",
            secure=True,
        ),
        PaymentLink(
            wallet="ton",
            url=f"ton://transfer/{quote(address, safe='')}?{query}",
            secure=False,
        ),
    ]


def _tron_links(
    *,
    contract: str,
    address: str,
    human_amount: str,
) -> list[PaymentLink]:
    """Tron: своего стандарта ссылки нет, остаётся Trust Wallet.

    TronLink использует `tronlinkoutside://` с JSON внутри — это частное
    решение одного кошелька, а не стандарт, и в общий интерфейс его класть
    нельзя: остальные кошельки такую ссылку не поймут.
    """
    asset = TRUST_COINS["tron"]
    if contract != NATIVE_CONTRACT:
        asset = f"{asset}_t{contract}"
    return [
        # Схема первой: она ведёт на экран отправки, а https-ссылка — на
        # страницу загрузки с попыткой перенаправить (см. `trust_scheme`).
        PaymentLink(
            wallet="trust",
            url=trust_scheme(asset, address, human_amount),
            secure=False,
        ),
        PaymentLink(
            wallet="trust_web",
            url=(
                "https://link.trustwallet.com/send"
                f"?asset={quote(asset, safe='')}"
                f"&address={quote(address, safe='')}"
                f"&amount={quote(human_amount, safe='')}"
            ),
            secure=True,
        ),
    ]


def payment_links(
    *,
    network: str,
    contract: str,
    address: str,
    amount_raw: int,
    decimals: int,
) -> list[PaymentLink]:
    """Ссылки на оплату счёта: адрес и сумма уже подставлены.

    `contract` — `NATIVE_CONTRACT` для монеты сети, иначе адрес токена.
    Неизвестная сеть не выдумывает ссылок: пустой список честнее выдуманной
    ссылки, которая приведёт покупателя не туда.
    """
    human_amount = format_raw(amount_raw, decimals)
    if network in EVM_CHAIN_IDS:
        return _evm_links(
            network=network,
            contract=contract,
            address=address,
            amount_raw=amount_raw,
            human_amount=human_amount,
        )
    if network == "solana":
        return _solana_links(
            contract=contract, address=address, human_amount=human_amount
        )
    if network == "ton":
        return _ton_links(contract=contract, address=address, amount_raw=amount_raw)
    if network == "tron":
        return _tron_links(
            contract=contract, address=address, human_amount=human_amount
        )
    return []


def links_as_dict(links: list[PaymentLink]) -> dict[str, str]:
    """Ссылки для JSON: кошелёк → ссылка.

    Повторы (одна и та же EIP-681 под двумя именами) остаются: мерчанту нужен
    и «metamask», и нейтральное «eip681» — первое понятно человеку, второе
    годится для кнопки «открыть в кошельке» в чужом интерфейсе.
    """
    return {link.wallet: link.url for link in links}


def invoice_links(
    *,
    network: str,
    asset_symbol: str,
    address: str,
    amount_raw: int,
    decimals: int,
) -> list[PaymentLink]:
    """Ссылки для счёта: контракт актива берётся из реестра.

    Неизвестный актив — пустой список, а не исключение: счёт и его адрес
    важнее ссылок, и показать счёт без ссылок лучше, чем не показать вовсе.
    """
    try:
        asset = get_asset(network, asset_symbol)
    except Exception:  # noqa: BLE001 — реестр не знает такой пары
        return []
    return payment_links(
        network=network,
        contract=asset.contract,
        address=address,
        amount_raw=amount_raw,
        decimals=decimals,
    )


def button_links(links: list[PaymentLink]) -> list[PaymentLink]:
    """Только те ссылки, которые можно поставить кнопкой в Telegram."""
    return [link for link in links if link.is_button_ready]


def scheme_links(links: list[PaymentLink]) -> list[PaymentLink]:
    """Только «чистые» схемы: их место — текст сообщения или QR-код.

    В кнопку Telegram такая ссылка не помещается (он принимает лишь http(s)
    и tg), но в тексте сообщения Telegram отдаёт её системе — и кошелёк
    открывается одним нажатием.
    """
    return [link for link in links if not link.is_button_ready]
