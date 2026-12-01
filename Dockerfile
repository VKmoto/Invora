# Образ Invora для VPS.
#
# Ролей три — API, воркеры и бот, — но процесс один: их поднимает
# scripts/run_all.py, а не супервизор хоста. Ровно так же приложение живёт
# на Amvera, и это осознанное решение (см. docs/ARCHITECTURE.md §10):
# один процесс вместо трёх приложений, зато единая точка отказа.
#
# База и очередь — PostgreSQL снаружи контейнера: состояние живёт в базе,
# а не в файлах, поэтому тому не нужен ни том, ни сохранение слоёв.
FROM python:3.12-slim

# * PYTHONUNBUFFERED — иначе логи воркеров копятся в буфере и в `docker logs`
#   появляются пачками, то есть тогда, когда разбираться уже поздно.
# * PYTHONPATH=/app/src — пакет не устанавливается (как и на Amvera):
#   `scripts/run_all.py` добавляет `src` сам, но Alembic и скрипты проверки
#   полагаются на переменную.
# * LANG=C.UTF-8 — русский текст в логах и в ответах API.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src \
    PORT=8000 \
    LANG=C.UTF-8

WORKDIR /app

# Зависимости отдельным слоем: правка кода не тянет pip заново.
# Расширение `[bot]` не нужно — aiogram уже есть в requirements.txt,
# потому что на сервере все роли живут в одном образе.
COPY requirements.txt ./
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt

COPY . .

# Сервис принимает деньги, поэтому root внутри контейнера ему не нужен.
# Каталог .dev нужен супервизору: там файлы-признаки жизни ролей
# (scripts/run_all.py, HANG_TIMEOUT_SECONDS).
RUN useradd --create-home --uid 10001 invora \
    && mkdir -p /app/.dev \
    && chown -R invora:invora /app
USER invora

EXPOSE 8000

# Healthcheck именно на /healthz, а не на /readyz: задача проверки — «процесс
# отвечает», доступность базы сторожит отдельно мониторинг по /readyz
# (иначе мигание базы перезапускало бы живой процесс).
HEALTHCHECK --interval=20s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status == 200 else 1)"

CMD ["python", "scripts/run_all.py"]
