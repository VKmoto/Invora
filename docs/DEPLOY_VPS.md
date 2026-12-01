# Развёртывание Invora на своём VPS

Документ описывает то развёртывание, которое реально работает: сервер
`152.228.115.141`, домен `invora.aikeybot.ru`, PostgreSQL на том же сервере,
TLS — через уже стоящий Nginx Proxy Manager.

Он не заменяет [`DEPLOY.md`](DEPLOY.md) (там общие правила: переменные,
миграции, грабли Amvera), а дополняет его тем, что специфично для этого
сервера.

## 1. Что где лежит

Сервер — Ubuntu 26.04, 2 vCPU, 3.4 ГБ RAM, 79 ГБ диска. На нём уже живёт
другое приложение, и Invora встроена в ту же схему, а не строит свою:

| Что | Где |
|---|---|
| Код Invora | `/home/deploy/apps/invora` (git-клон, владелец `deploy`) |
| Секреты и настройки | `/home/deploy/apps/invora/.env` (в git не попадает) |
| PostgreSQL | контейнер `postgres` (`/home/deploy/apps/infra`), база `invora` |
| Nginx Proxy Manager | контейнер `npm` (`/home/deploy/apps/proxy`), порты 80/443/81 |
| Контейнер Invora | `invora`, порт 8000 внутри сетей `internal` и `proxy` |
| Логи приложения | `docker compose logs invora` (ротация 10 МБ × 5) |
| Логи NPM по хосту | `/home/deploy/apps/proxy/data/logs/invora_{access,error}.log` |

Две внешние docker-сети уже созданы другими приложениями:

* `internal` — там PostgreSQL; Invora видит его по имени `postgres`;
* `proxy` — там NPM; он видит Invora по имени `invora:8000`.

Приложение **не занимает 80/443** и не имеет своего nginx. Единственный
владелец портов — NPM: он же держит сертификаты, и второго места, где можно
ошибиться с TLS, нет.

## 2. Почему поддомен, а не `aikeybot.ru/invora`

Путь под каталогом выглядит дешевле, но приложение к нему не приспособлено:
все адреса в нём абсолютные (`/docs`, `/manual`, `/static/…`, ссылки в боте
и в письмах). Чтобы жить под `/invora`, пришлось бы:

* задать приложению `root_path` и научить его строить ссылки с префиксом;
* продублировать это в лендинге, в статике и в текстах бота;
* поставить в NPM `rewrite`, который срезает префикс, — и следить, чтобы он
  не срезал его дважды.

Это постоянный источник ошибок ради экономии одной DNS-записи. Поддомен
`invora.aikeybot.ru` — один блок в nginx, ноль правок в коде, отдельный
сертификат и отдельные логи. Поэтому выбран он.

## 3. База данных

База — отдельная, в существующем PostgreSQL. Роль и база создаются один раз:

```bash
# на сервере, от root
docker exec -it postgres psql -U app -d botdb -c \
  "CREATE ROLE invora LOGIN PASSWORD '<ПАРОЛЬ>';"
docker exec -it postgres psql -U app -d botdb -c \
  "CREATE DATABASE invora OWNER invora;"
```

Пароль придумывается один раз и попадает только в `.env`:

```
INVORA_DATABASE_URL=postgresql+asyncpg://invora:<ПАРОЛЬ>@postgres:5432/invora
```

Схему создаёт Alembic, а не приложение: в `production` автосоздание таблиц
намеренно отключено (`src/invora/api/app.py`). Порядок — миграции, потом код
(см. `DEPLOY.md` §2).

Проверить связь и что схема накатана:

```bash
cd /home/deploy/apps/invora
docker compose run --rm --no-deps invora python scripts/check_database.py
docker compose run --rm --no-deps invora python scripts/inspect_indexes.py --from-settings
```

Второй скрипт должен ответить «Все критичные индексы на месте (5)». Без
`uq_invoice_active_amount` атрибуция по уникальной сумме не работает, и это
не проявляется до первого платежа.

## 4. Первый запуск

```bash
# 1. код (владелец — deploy; клон уже сделан при развёртывании)
cd /home/deploy/apps/invora

# 2. конфигурация
cp deploy/env.production.example .env
chmod 600 .env
# заполнить: DATABASE_URL, SECRET_KEY, TELEGRAM_BOT_TOKEN,
# ADMIN_TELEGRAM_IDS, TRONGRID_API_KEY, TON_API_KEY, BACKUP_PASSPHRASE

# 3. выкладка: сборка → миграции → запуск → проверки
bash scripts/deploy_vps.sh
```

`deploy_vps.sh` не просто перезапускает контейнер: он приводит код к
`origin/main`, собирает образ, накатывает миграции **до** запуска нового кода,
поднимает контейнер, ждёт `healthy` и проверяет `/healthz`, `/readyz`,
`/version`. Если что-то из этого не сошлось — выкладка падает и печатает
хвост логов, а не «успешно завершена».

Проверка снаружи:

```bash
curl https://invora.aikeybot.ru/healthz   # {"status":"ok"} — процесс жив
curl https://invora.aikeybot.ru/readyz    # {"status":"ready","database":"ok"}
curl https://invora.aikeybot.ru/version   # отпечаток кода и коммит
```

`/readyz` возвращает 503, если база недоступна, — на мониторинг вешать надо
именно его. `/healthz` отвечает «ok» даже при мёртвой базе.

Сверить, что на сервере ровно тот код, который отправлен:

```bash
python scripts/code_fingerprint.py     # локально
curl https://invora.aikeybot.ru/version # на сервере
```

## 5. Публикация через NPM

### 5.1. Почему не через панель

Пароль администратора NPM утерян (это же случилось и на прежнем сервере,
см. комментарий в `/home/deploy/apps/proxy/data/nginx/custom/http.conf`).
Поэтому хосты добавляются **поддерживаемым каналом NPM** — файлом
`/data/nginx/custom/http.conf`, который NPM не перезаписывает и подключает
внутрь `http{}` при каждом reload.

Это ровно то же решение, которым на прежнем сервере опубликованы
`voice.letit.bond` и `tasks.letit.bond`.

### 5.2. Порядок (важен)

Сначала DNS: A-запись `invora.aikeybot.ru → 152.228.115.141`. Без неё
Let's Encrypt не подтвердит домен.

Затем — **двумя шагами**, потому что nginx не переживёт сертификат, которого
ещё нет: если добавить блок `:443` раньше файла сертификата, `nginx -s reload`
упадёт и вместе с Invora ляжет `aikeybot.ru`.

```bash
# шаг 1: только блок :80 (ACME-challenge + редирект)
#   взять из deploy/nginx/invora.aikeybot.ru.conf первый server{} и дописать
#   в конец /home/deploy/apps/proxy/data/nginx/custom/http.conf
docker exec npm nginx -t && docker exec npm nginx -s reload

# шаг 2: выпуск сертификата certbot'ом, который уже лежит в образе NPM
docker exec npm /opt/certbot/bin/certbot certonly \
  --webroot -w /data/letsencrypt-acme-challenge \
  -d invora.aikeybot.ru \
  --email vkmoto@gmail.com --agree-tos --non-interactive

# шаг 3: теперь можно добавить блок :443 из того же файла и перезагрузить
docker exec npm nginx -t && docker exec npm nginx -s reload
```

`nginx -t` перед каждым reload — не формальность: он ловит опечатку до того,
как она станет простоем всего сервера.

### 5.3. Автопродление

Сертификат живёт 90 дней. Продление — тот же certbot внутри NPM и systemd-таймер
(копия решения с прежнего сервера):

```bash
cat /etc/systemd/system/invora-cert-renew.service
cat /etc/systemd/system/invora-cert-renew.timer
systemctl enable --now invora-cert-renew.timer
systemctl list-timers | grep invora
```

Служба выполняет:

```
docker exec npm /opt/certbot/bin/certbot renew --quiet --deploy-hook "nginx -s reload"
```

Проверить, что renewal-конфиг создан и указывает на верный webroot:

```bash
docker exec npm cat /etc/letsencrypt/renewal/invora.aikeybot.ru.conf
```

Пробное продление без расхода лимитов:

```bash
docker exec npm /opt/certbot/bin/certbot renew --dry-run
```

## 6. CI/CD

Выкладка — как у соседнего проекта: пуш в `main` → GitHub Actions по SSH
заходит на сервер и запускает `scripts/deploy_vps.sh`.

Нужно один раз:

1. **Deploy key на сервере** — чтобы сервер мог читать приватный репозиторий:

   ```bash
   su - deploy -c 'ssh-keygen -t ed25519 -N "" -f ~/.ssh/invora_github -C "invora-vps"'
   cat /home/deploy/.ssh/invora_github.pub
   ```

   Публичный ключ добавить в GitHub: репозиторий → **Settings → Deploy keys →
   Add deploy key** (доступ на чтение достаточно, запись не нужна).

   > **`Host github.com` перебивать нельзя.** На этом же сервере в
   > `~deploy/.ssh/config` уже есть блок `Host github.com` с ключом соседнего
   > проекта (`VKmoto/AiKeyBot`). Если дописать туда `IdentityFile` от Invora,
   > git начнёт предлагать чужой репозиторий ключ Invora, GitHub ответит
   > `Permission denied`, и **деплой AiKeyBot сломается молча** — упадёт только
   > на `git fetch`.
   >
   > Поэтому у Invora свой адрес-алиас, а глобальный блок остаётся нетронутым:
   >
   > ```
   > Host github-invora
   >     HostName github.com
   >     User git
   >     IdentityFile ~/.ssh/invora_github
   >     IdentitiesOnly yes
   > ```
   >
   > И `origin` репозитория указывает на алиас, а не на `github.com`:
   >
   > ```bash
   > git remote set-url origin git@github-invora:VKmoto/Invora.git
   > ```

2. **Секреты репозитория** — Settings → Secrets and variables → Actions:

   | Секрет | Значение |
   |---|---|
   | `DEPLOY_HOST` | `152.228.115.141` |
   | `DEPLOY_USER` | `deploy` |
   | `DEPLOY_SSH_KEY` | приватный ключ, публичная часть которого в `~deploy/.ssh/authorized_keys` |
   | `DEPLOY_PORT` | не обязателен, по умолчанию 22 |

3. Workflow — [`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml):
   запускается на изменения `src/**`, `alembic/**`, `Dockerfile`,
   `docker-compose.yml`, `scripts/**`, `deploy/**` и вручную
   (**Actions → Deploy to VPS → Run workflow**).

> **Почему токену нужен scope `workflow`.** Если пушить из скрипта, а в коммите
> есть файл из `.github/workflows/`, GitHub отклоняет пуш целиком:
> `refusing to allow a Personal Access Token to create or update workflow
> '.github/workflows/deploy.yml' without 'workflow' scope`. Для classic-токена
> это scope `workflow`, для fine-grained — **Repository permissions → Workflows:
> Read and write** (рядом с Contents и Secrets).
>
> Это ограничение не касается обычной работы сервера: deploy key остаётся
> только на чтение, сервер код не отправляет, а забирает.

Выкладка вручную, без GitHub:

```bash
su - deploy -c 'cd ~/apps/invora && bash scripts/deploy_vps.sh'
```

## 7. Резервные копии

Работают на двух уровнях, и это не дублирование:

* **Копия приложения** — ежедневно в 02:00 МСК бот собирает дамп базы и список
  переменных, шифрует парольной фразой `INVORA_BACKUP_PASSPHRASE` и отправляет
  админам в Telegram (`src/invora/services/backup.py`). Восстановление — по
  `RESTORE.md` из архива, скриптом `scripts/restore_dump.py`, на любом сервере
  и без доступа к хостингу. Кнопка «💾 Сделать копию» в админ-пульте делает то
  же вручную.
* **Копия базы средствами PostgreSQL** — на случай, когда файл в Telegram
  потерян или нужен «откат на вчера»:

  ```bash
  docker exec postgres pg_dump -U invora -d invora -Fc \
    > /home/deploy/backups/invora-$(date +%F-%H%M).dump
  ```

  Каталог `/home/deploy/backups` уже существует; класть туда же, что и копии
  соседнего проекта, и скачивать с сервера (или в объектное хранилище) —
  копия на том же диске от потери диска не спасает.

## 8. Переезд с Amvera

Порядок продуман, а не «сначала выключим старое, потом включим новое»:

1. Поднять VPS **без роли бота**: `INVORA_ROLES=api,worker` в `.env`.
   API и воркеры уже читают цепь, но Telegram ещё не опрашивается.
2. Убедиться, что `/readyz` — `ready`, а в логе воркера нет ошибок.
3. Остановить приложение в панели Amvera.
4. Убрать `INVORA_ROLES` (или поставить `api,worker,bot`) и выполнить
   `bash scripts/deploy_vps.sh` — бот переезжает на VPS.

**Почему именно так.** Telegram отдаёт обновления по длинному опросу только
одному получателю. Два сервера с одним токеном начинают отбирать апдейты друг
у друга, и бот отвечает через раз — это выглядит как «сервис сломался», хотя
сломаны только права на опрос.

**Курсор цепи.** Позиция чтения хранится в базе и переживает перезапуски.
На новой пустой базе курсор создаётся с нуля и подтягивается к вершине
(`INVORA_MATCHER_MAX_LOOKBACK_BLOCKS`), в лог идёт предупреждение — это
нормально и ожидаемо, сканировать старые блоки незачем: счёт живёт минуты.

## 9. Откат

```bash
cd /home/deploy/apps/invora

# откатить код и пересобрать (миграции назад обычно НЕ нужны:
# новые колонки старый код не ломают — см. DEPLOY.md §2)
git reset --hard <коммит>
docker compose up -d --build

# проверить, что вернулась именно та версия
curl -s http://127.0.0.1:8001/version
```

Если миграция всё-таки несовместима — восстанавливать базу из дампа
(`scripts/restore_dump.py`), а не откатывать Alembic вручную.

## 10. Диагностика

```bash
cd /home/deploy/apps/invora

docker compose ps                  # статус и healthcheck
docker compose logs -f invora      # живой лог всех трёх ролей
docker compose logs --tail 200 invora | grep -E "ERROR|WARNING"

# проверка настроек ДО запуска (тот же заслон, что при старте)
docker compose run --rm --no-deps invora python -c \
  "from invora.core.preflight import collect_issues; from invora.core.config import get_settings; \
   print('\n'.join(str(i) for i in collect_issues(get_settings())))"

# цепи читаются и переводы разбираются
docker compose run --rm --no-deps invora python scripts/verify_tron.py --blocks 5
docker compose run --rm --no-deps invora python scripts/verify_evm.py --network bsc --blocks 2000
docker compose run --rm --no-deps invora python scripts/verify_ton.py
docker compose run --rm --no-deps invora python scripts/verify_solana.py
```

Типичные причины «снаружи 502»:

| Симптом | Причина |
|---|---|
| 502 от NPM, контейнер `running` | Invora не в сети `proxy` (проверить `docker network inspect proxy`) |
| 502, контейнер перезапускается | заслон отказался стартовать: смотреть `docker compose logs` — причина печатается первой строкой |
| `/readyz` 503 | база: неверный пароль в `.env`, или контейнер `postgres` не в сети `internal` |
| сертификат не выпускается | A-запись ещё не разошлась, или блок `:80` в `custom/http.conf` не подхвачен (`nginx -t`) |
| бот молчит | второй опрос того же токена (Amvera/локальная копия), не задан `INVORA_ADMIN_TELEGRAM_IDS`, или лёг SOCKS-туннель — см. §12 |

## 11. Отличия от развёртывания в Amvera

| | Amvera | VPS |
|---|---|---|
| База | управляемый PostgreSQL в том же регионе | PostgreSQL в контейнере на том же хосте |
| TLS | выдаёт платформа | NPM + certbot |
| Миграции | вручную с машины | `scripts/deploy_vps.sh`, перед запуском |
| Логи | панель хостинга | `docker compose logs`, ротация в compose |
| Порты | `containerPort: 80` | внутренний 8000, наружу — только через NPM |
| Файлы `amvera.yaml`/`amvera.yml` | нужны | не используются (в репозитории остаются) |

`amvera.yaml` и `amvera.yml` из репозитория не удалены: пока Amvera жива как
страховка, они должны оставаться рабочими.

## 12. Telegram: на этом сервере он доступен только через туннель

Это не настройка проекта, а свойство площадки, и его надо знать до того, как
бот начнёт «молча не работать».

**Симптом.** Контейнер жив, `/healthz` отвечает, воркеры читают цепи, но бот в
Telegram не реагирует, а в логе одно и то же:

```
aiogram.exceptions.TelegramNetworkError: HTTP Client says - Request timeout error
ERROR invora.supervisor: процесс bot завершился, перезапускаю
```

**Причина.** `api.telegram.org` резолвится в адрес, до которого с этого сервера
пакеты не доходят: `curl -4 https://api.telegram.org/` заканчивается таймаутом,
а прямой TCP до `149.154.166.110:443` — «недоступен». При этом соседний адрес
того же Bot API открыт, то есть заблокирован не Telegram целиком, а маршрут до
конкретного адреса.

**Решение.** На сервере уже работает `tg-tunnel.service` — SSH с динамическим
SOCKS на прежний сервер, порт `18888`. Через него Telegram открывается за
десятые доли секунды (проверено `curl --proxy socks5h://127.0.0.1:18888`).
Соседний проект на этом же сервере ходит в Telegram так же.

```bash
systemctl status tg-tunnel.service          # сам туннель
systemctl status tg-tunnel-healthcheck.service
curl -sS -o /dev/null -w "%{http_code}\n" \
  --proxy socks5h://127.0.0.1:18888 https://api.telegram.org/   # ждём 302
```

Invora использует его через две настройки:

| Где | Что |
|---|---|
| `.env` | `INVORA_TELEGRAM_PROXY=socks5://host.docker.internal:18888` |
| `docker-compose.yml` | `extra_hosts: host.docker.internal:host-gateway` — иначе имя хоста внутри контейнера не резолвится |

Одна настройка на все роли: бот опрашивает Telegram, уведомитель отправляет
сообщения мерчантам — оба обязаны идти одним маршрутом. Это и есть причина,
по которой в коде появилась отдельная настройка прокси, а не только подмена
адреса Bot API: адрес меняет, куда идти, а прокси — каким маршрутом.

**Проверить, что бот действительно видит Telegram** (токен в вывод не попадает):

```bash
docker exec invora python -c "
import json, os, urllib.request
token = os.environ['INVORA_TELEGRAM_BOT_TOKEN']
print(json.load(urllib.request.urlopen(
    f'https://api.telegram.org/bot{token}/getMe', timeout=10))['result']['username'])"
```

**Чего делать не надо.** Прибивать `api.telegram.org` к конкретному IP через
`extra_hosts`: сегодня он отвечает, завтра этот адрес могут вывести из
обслуживания, и бот отвалится без единой строчки в логе о причине. Прокси
переживает смену адресов, потому что имя резолвит удалённая сторона.

**Зависимость.** Туннель держится на прежнем сервере (`82.148.241.98`). Если
его выключат, Telegram перестанет быть доступен и Invora, и соседнему проекту:
это общая точка отказа, а не особенность Invora. Порядок проверки при
«бот молчит» — сначала `systemctl status tg-tunnel`, потом логи приложения.
