#!/usr/bin/env bash
# Выкладка Invora на VPS. Запускается из GitHub Actions и вручную.
#
# Порядок шагов не косметический:
#   1) код приводится к origin/main (fetch + reset, а не pull: локальные
#      правки на сервере не должны ломать выкладку молча);
#   2) собирается образ;
#   3) накатываются миграции — ДО запуска нового кода, иначе первый же счёт
#      упадёт на «column does not exist» (docs/DEPLOY.md §2);
#   4) запускается контейнер и ждётся healthcheck;
#   5) проверяются /healthz, /readyz и /version.
#
# Использование:
#   bash scripts/deploy_vps.sh              # из GitHub Actions и вручную
#   bash scripts/deploy_vps.sh --no-fetch   # код уже приведён к origin/main
set -euo pipefail

cd "$(dirname "$0")/.."

branch="${DEPLOY_BRANCH:-main}"
skip_fetch=0
for arg in "$@"; do
  case "$arg" in
    --no-fetch) skip_fetch=1 ;;
    *) echo "неизвестный аргумент: $arg" >&2; exit 2 ;;
  esac
done

if [ "$skip_fetch" = 0 ]; then
  echo "==> код: origin/$branch"
  git fetch --prune origin "$branch"
  git reset --hard "origin/$branch"
fi

if [ ! -f .env ]; then
  echo "ОШИБКА: нет .env. Шаблон — deploy/env.production.example" >&2
  exit 1
fi

if ! docker compose version >/dev/null 2>&1; then
  echo "ОШИБКА: нужен Docker Compose v2 (команда 'docker compose')" >&2
  exit 1
fi

# Отпечаток кода в переменных образа: /version отвечает, какая версия
# работает, без захода в контейнер и без доверия к панели хостинга.
export INVORA_BUILD_COMMIT="$(git rev-parse --short HEAD 2>/dev/null || echo 'не задан')"

echo "==> сборка образа (коммит $INVORA_BUILD_COMMIT)"
docker compose build

echo "==> миграции"
# --no-deps: база внешняя, поднимать её compose не должен.
docker compose run --rm --no-deps invora alembic upgrade head

echo "==> запуск"
docker compose up -d

echo "==> ожидание healthcheck"
status="missing"
for i in $(seq 1 30); do
  status="$(docker inspect -f '{{.State.Health.Status}}' invora 2>/dev/null || echo missing)"
  if [ "$status" = "healthy" ]; then
    break
  fi
  if [ "$i" = "30" ]; then
    echo "ОШИБКА: контейнер не стал healthy за 60 секунд (status=$status)" >&2
    docker compose logs --tail 120 invora >&2
    exit 1
  fi
  sleep 2
done

echo "==> проверка"
curl -fsS http://127.0.0.1:8001/healthz; echo
curl -fsS http://127.0.0.1:8001/readyz; echo
curl -fsS http://127.0.0.1:8001/version; echo

echo "==> готово"
docker compose ps
