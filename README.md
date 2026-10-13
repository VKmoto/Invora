# Invora

Некастодиальный криптоплатёжный шлюз для Telegram-ботов.

Приоритеты: **скорость разработки → безопасность → доступность в РФ → минимальные вложения**.

> **Некастодиальность.** Invora не хранит приватные ключи и не принимает средства.
> Платежи идут напрямую в кошелёк мерчанта. Прямое следствие: мы не можем брать процент
> с оборота и не можем делать возвраты — см. `docs/ARCHITECTURE.md` §1.

## Документы

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — архитектура, решения и их обоснование, схема БД, безопасность, открытые вопросы.
- [`docs/PLAN.md`](docs/PLAN.md) — план работ по этапам.

## Стек

| Слой | Технология |
|---|---|
| API | FastAPI + uvicorn |
| Бот | aiogram 3.x |
| БД | PostgreSQL (прод) / SQLite (локально и тесты) |
| Очередь | PostgreSQL `SKIP LOCKED` + `LISTEN/NOTIFY` — **Redis не используется** |
| Лендинг | статика, отдаётся тем же FastAPI — **Node.js не используется** |

Docker в проекте не используется намеренно: см. `docs/ARCHITECTURE.md` §10.

## Состояние

Этапы 0–1: код готов, покрыто тестами (453). Этап 2 в работе: адаптеры BSC и
учёт Telegram Stars готовы, оба ещё не проверены живыми платежами. Solana
и TON — впереди.

| Слой | Что сделано |
|---|---|
| Деньги | Точность по активам, уникальные суммы с хвостом, допуски недоплаты, тип для сумм свыше `BIGINT` |
| Безопасность | Хеширование API-ключей, шифрование секретов, HMAC-подпись вебхуков с timestamp |
| Tron | Нормализация адресов (base58 ↔ hex), разбор `Transfer`-логов, сканирование блоков с failover по RPC |
| BSC | Нормализация hex-адресов, разбор логов, `eth_getLogs` с пачкой адресов и дроблением диапазона |
| Telegram Stars | Учёт платежей и возвратов, идемпотентность по `telegram_payment_charge_id`, SDK-хелпер для бота мерчанта |
| Атрибуция | Стратегия уникальной суммы за интерфейсом `AttributionStrategy` |
| БД | Модели, частичные уникальные индексы, Alembic с самодостаточными типами |
| Сервисы | Создание инвойса с идемпотентностью, сопоставление платежей, очередь несопоставленных, управление кошельками и ключами |
| Вебхуки | Подпись с timestamp, защита от SSRF, повторы только на 5xx и таймаут, идемпотентность через уникальный индекс |
| Воркеры | Матчер с курсором на каждую сеть, конфирмер с откатом по реоргу, очередь доставки вебхуков с арендой строк, уборщик |
| Бот | Онбординг, кошельки, API-ключи, вебхук, статистика (крипта и звёзды), привязка несопоставленных платежей |
| API | FastAPI: инвойсы, учёт звёзд, аутентификация по ключу, OpenAPI |

Не сделано: проверка живым платежом (Tron и Stars), Solana, TON, наша подписка
за звёзды и лендинг — см. [`docs/PLAN.md`](docs/PLAN.md).

### Приём платежей в звёздах

Stars нельзя провести через Invora: `sendInvoice` с `currency=XTR` работает
только с токеном самого бота. Invora здесь — учётный слой: бот мерчанта ловит
`successful_payment` и передаёт событие SDK-хелпером.

```python
from invora.sdk import StarsReporter

reporter = StarsReporter(api_base_url="https://api.invora.example", api_key="inv_live_...")

@router.message(F.successful_payment)
async def on_paid(message: Message, payment: SuccessfulPayment) -> None:
    await reporter.report(payment, telegram_user_id=message.from_user.id)
    await message.answer("Спасибо! Доступ открыт.")
```

`src/invora/sdk/stars.py` не имеет внутренних зависимостей — файл можно просто
скопировать в свой проект, не устанавливая весь стек Invora.

## Разработка

```powershell
# 1. Виртуальное окружение
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Зависимости. Extra `bot` нужен только для работы над Telegram-ботом;
#    для API и воркеров достаточно ".[dev]".
python -m pip install -e ".[dev,bot]"

# 3. Конфигурация
Copy-Item .env.example .env
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# вставить полученный ключ в INVORA_SECRET_KEY
# вписать токен от @BotFather в INVORA_TELEGRAM_BOT_TOKEN

# 4. Схема БД (локально SQLite создаётся автоматически при старте)
alembic upgrade head

# 5. Первый мерчант и API-ключ — если не хотите идти через бота
python scripts\bootstrap_merchant.py --telegram-id 123456 --address <адрес кошелька>

# 6. Тесты
pytest -q

# 7. Три процесса (каждый в своём окне)
invora-api          # http://127.0.0.1:8000/docs
invora-worker       # матчер, конфирмер, доставка вебхуков, уборщик
invora-bot          # панель управления в Telegram
```

Без `INVORA_TELEGRAM_BOT_TOKEN` или `INVORA_SECRET_KEY` бот не запустится —
это сделано намеренно: «полуработающий» платёжный сервис опаснее неработающего.

Проверить окружение: `python scripts\check_deps.py`.
Проверить, что критичные индексы на месте: `python scripts\inspect_indexes.py`.
Проверить накатанную миграцию: `python scripts\inspect_indexes.py --db sqlite:///./.dev/invora.db`.

## Установка зависимостей

Сеть из шелла может быть закрыта песочницей DSH — тогда `pip install` нужно выполнить
в обычном терминале вне агента. Это ограничение окружения, а не проекта.
