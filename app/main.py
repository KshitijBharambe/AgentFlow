from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp

from app.api.routes_health import router as health_router
from app.api.routes_metrics import router as metrics_router
from app.api.routes_sessions import router as sessions_router
from app.api.routes_stream import router as stream_router
from app.api.routes_tasks import router as tasks_router
from app.config import Settings, get_settings
from app.db import dispose_engine
from app.observability.logging import get_logger, set_request_id
from app.observability.setup import bootstrap_observability
from app.redis_client import close_redis
from app.workers.queue import TaskQueue

log = get_logger(__name__)


class RequestIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):  # type: ignore[override]
        rid = request.headers.get("x-request-id")
        if not rid:
            import uuid as _uuid

            rid = str(_uuid.uuid4())
        set_request_id(rid)
        response = await call_next(request)
        response.headers["x-request-id"] = rid
        return response


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = get_settings()
    bootstrap_observability(settings)
    await TaskQueue(settings).ensure_group()
    log.info("api.startup", env=settings.env)
    try:
        yield
    finally:
        await dispose_engine()
        await close_redis()
        log.info("api.shutdown")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title="AgentFlow", version="0.1.0", lifespan=lifespan)
    app.add_middleware(RequestIdMiddleware)
    app.include_router(health_router)
    app.include_router(metrics_router)
    app.include_router(sessions_router)
    app.include_router(tasks_router)
    app.include_router(stream_router)

    @app.exception_handler(ValueError)
    async def _value_error_handler(_request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"error": "bad_request", "detail": str(exc)})

    FastAPIInstrumentor.instrument_app(app)
    return app


app: ASGIApp = create_app()
