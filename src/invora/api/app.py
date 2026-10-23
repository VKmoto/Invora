"""Точка входа REST API.

Документация OpenAPI отдаётся самим приложением (`/docs`, `/redoc`,
`/openapi.json`) — отдельный сайт документации не нужен, что важно для
машины с 8 ГБ свободного диска.

Лендинг планируется раздавать статикой из этого же приложения: один деплой
вместо двух, и Node.js на машине разработки не требуется.
"""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from invora.core.config import get_settings
from invora.core.heartbeat import beat_forever
from invora.core.preflight import Level, collect_issues, errors
from invora.core.rate_limit import SlidingWindowLimiter
from invora.db.session import build_engine, build_session_factory, init_models

logger = logging.getLogger(__name__)

VERSION = "0.1.0"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()

    issues = collect_issues(settings, needs_telegram=False)
    for issue in issues:
        if issue.level is Level.ERROR:
            logger.error("%s", issue.message)
    for issue in issues:
        if issue.level is Level.WARNING:
            logger.warning("%s", issue.message)
    if errors(issues):
        # Поднимать API на опасной конфигурации нельзя: он начнёт принимать
        # инвойсы и портить данные до того, как кто-то заметит проблему.
        raise RuntimeError(
            "конфигурация небезопасна: " + "; ".join(i.message for i in errors(issues))
        )

    engine = build_engine(settings.database_url)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = build_session_factory(engine)

    if settings.is_sqlite:
        # Локальная разработка: схему удобно иметь сразу, без прогона миграций.
        # В проде так делать нельзя — там только Alembic.
        await init_models(engine)

    # Признак жизни для супервизора. У HTTP-сервера своя беда: он может
    # перестать отвечать, оставаясь живым процессом, и сторож поднимет
    # его заново (см. `core/heartbeat.py`).
    beat = asyncio.create_task(beat_forever(), name="heartbeat")
    try:
        yield
    finally:
        beat.cancel()
        await engine.dispose()


def create_app() -> FastAPI:
    from invora.api.landing import register_landing
    from invora.api.routes import go, invoices, stars, webhooks

    settings = get_settings()

    app = FastAPI(
        title="Invora API",
        version=VERSION,
        summary="Некастодиальный криптоплатёжный шлюз для Telegram-ботов",
        description=(
            "Создавайте инвойсы и получайте подписанные вебхуки о подтверждённых "
            "платежах. Invora не хранит приватные ключи и не принимает средства: "
            "платежи идут напрямую в кошелёк мерчанта."
        ),
        lifespan=lifespan,
        # Песочница переехала с /docs на /swagger: на /docs теперь
        # руководство для человека (его раздаёт landing.py), а Swagger —
        # это схема для машин. Два разных читателя в одном адресе
        # мешали обоим.
        docs_url="/swagger",
        redoc_url="/redoc",
    )

    # Лимиты создаются здесь, а не в lifespan: так у каждого приложения свой
    # набор счётчиков, и тесты не влияют друг на друга.
    app.state.rate_limiter = SlidingWindowLimiter(
        limit=settings.rate_limit_requests_per_minute
    )
    app.state.auth_failure_limiter = SlidingWindowLimiter(
        limit=settings.rate_limit_auth_failures_per_minute
    )

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        """Единый формат ошибки: код + человекочитаемое сообщение."""
        return JSONResponse(
            status_code=422,
            content={
                "detail": {
                    "code": "validation_error",
                    "message": "запрос не прошёл валидацию",
                    "errors": [
                        {"field": ".".join(str(p) for p in err.get("loc", [])),
                         "message": err.get("msg", "")}
                        for err in exc.errors()
                    ],
                }
            },
        )

    @app.get("/healthz", tags=["service"], summary="Процесс жив")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/version", tags=["service"], summary="Какая версия кода работает")
    async def version() -> dict[str, str]:
        """Отпечаток кода и номер коммита, если он задан окружением.

        Нужен ровно для одного вопроса: «на сервере точно тот код, который
        я отправил?». На него нельзя ответить по панели хостинга — она знает
        про сборку, а не про её содержимое. Отпечаток считается по файлам,
        поэтому его можно посчитать и в своей рабочей копии, и сравнить.
        """
        from invora.core.version import version_info

        return version_info().as_dict()

    @app.get("/readyz", tags=["service"], summary="Готов принимать трафик")
    async def readyz(request: Request) -> JSONResponse:
        """Проверяет и БД, не только факт запуска процесса.

        В ответе — ПРИЧИНА, а не пустая строка: 23.10.2026 база Amvera
        перестала отвечать, и `/readyz` отдавал `"database": ""`, потому что
        у сетевого исключения пустой текст. Дежурному нужен тип ошибки,
        чтобы отличить «база упала» от «сломался запрос».
        """
        from sqlalchemy import text

        from invora.db.session import describe_db_error, is_connection_error

        try:
            async with request.app.state.session_factory() as session:
                await session.execute(text("SELECT 1"))
        except Exception as exc:  # noqa: BLE001 — наружу нужен факт, а не трасса
            reason = describe_db_error(exc)
            if is_connection_error(exc):
                reason = f"база недоступна ({reason})"
            return JSONResponse(
                status_code=503, content={"status": "degraded", "database": reason}
            )
        return JSONResponse(status_code=200, content={"status": "ready", "database": "ok"})

    app.include_router(invoices.router)
    app.include_router(stars.router)
    app.include_router(webhooks.router)
    # Редирект в кошелёк по схеме: схемы Telegram кнопкой не принимает,
    # подробности — в `invora.core.go_links`.
    app.include_router(go.router)
    register_landing(app)
    return app


app = create_app()


def main() -> None:
    """Запуск сервера. На хостинге слушаем 0.0.0.0 и порт из окружения."""
    import uvicorn

    settings = get_settings()
    host = "0.0.0.0" if settings.is_production else "127.0.0.1"  # noqa: S104
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(
        "invora.api.app:app",
        host=host,
        port=port,
        log_level=settings.log_level.lower(),
        reload=False,
    )


if __name__ == "__main__":
    main()
