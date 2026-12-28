"""
FastAPI composition root.

Run with: ``uvicorn app.main:create_app --factory --app-dir backend/src``
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import re
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from importlib import import_module
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from shared.config.settings import Settings
from shared.presentation.http import http_error
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.access import Authenticator, SqlAccessControl
from app.database import Database
from app.runtime import Runtime, build_registry

logger = logging.getLogger(__name__)

API_PREFIX = "/api/v1"
MIN_JWT_SECRET_LENGTH = 32

# The largest JSON document is a million characters to chunk: 6 MB if a client escapes Telugu.
MAX_BODY_BYTES = 8 * 1024 * 1024
# FastAPI receives this form before authentication: 25 MB of audio plus the form around it.
MAX_VOICE_TURN_BYTES = 26 * 1024 * 1024
# These routes authenticate first and then read the body themselves, up to their own limit.
_STREAMED_UPLOAD = re.compile(
    rf"{API_PREFIX}/(cloning/jobs|knowledge-bases/[^/]+/documents/upload)"
)

ROUTERS = {
    "identity": "identity.presentation.api.identity_controller",
    "organization": "organization.presentation.api.organization_controller",
    "agent": "agent.presentation.api.agent_controller",
    "playbook": "playbook.presentation.api.playbook_controller",
    "prompt": "prompt.presentation.api.prompt_controller",
    "knowledge": "knowledge.presentation.api.knowledge_controller",
    "processing": "processing.presentation.api.processing_controller",
    "conversation": "conversation.presentation.api.conversation_controller",
    "voice": "voice.presentation.api.voice_controller",
    "live": "voice.presentation.api.live_controller",
    "quickstart": "app.quickstart",
    "cloning": "cloning.presentation.api.cloning_controller",
}

health_router = APIRouter(tags=["Health"])


@health_router.get("/healthz", summary="Liveness: the process is up")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@health_router.get("/readyz", summary="Readiness: dependencies are reachable and models loaded")
async def readyz(request: Request, response: Response) -> dict[str, str]:
    state = request.app.state
    checks = {"speech_models": state.warmup_status}
    probes = {"database": state.database.ping}
    vector_ping = getattr(state.runtime.vector_store, "ping", None)
    if vector_ping is not None:
        probes["vector_store"] = vector_ping
    for name, probe in probes.items():
        try:
            await asyncio.wait_for(probe(), timeout=5)
            checks[name] = "ok"
        except Exception:
            logger.exception("Readiness probe '%s' failed", name)
            checks[name] = "unavailable"
    ready = all(value == "ok" for value in checks.values())
    response.status_code = 200 if ready else 503
    return {"status": "ready" if ready else "not_ready", **checks}


def _validate(settings: Settings) -> None:
    """Fail at startup, not on the first request, when required configuration is missing."""
    if not settings.database_url:
        raise RuntimeError("DATABASE_URL is required")
    if len(settings.jwt_secret) < MIN_JWT_SECRET_LENGTH:
        raise RuntimeError(f"JWT_SECRET must be set to at least {MIN_JWT_SECRET_LENGTH} characters")
    if settings.signup_mode not in ("first-user", "open", "closed"):
        raise RuntimeError("SIGNUP_MODE must be 'first-user', 'open' or 'closed'")


async def _warm_up(app: FastAPI) -> None:
    """Load models and clients in the background so the first conversation is not slow."""
    try:
        for adapter in (app.state.runtime.stt, app.state.runtime.tts, app.state.runtime.llm):
            warm_up = getattr(adapter, "warm_up", None)
            if warm_up is not None:
                await warm_up()
        app.state.warmup_status = "ok"
    except Exception:
        logger.exception("Loading the speech models failed")
        app.state.warmup_status = "failed"


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    _validate(settings)
    database = Database(settings.database_url)
    runtime = Runtime(settings, database)
    _ = runtime.llm  # raises a clear error now if the LLM is misconfigured

    app.state.database = database
    app.state.runtime = runtime
    app.state.registry = build_registry(runtime)
    app.state.authenticate = Authenticator(runtime.jwt)
    app.state.access_control = SqlAccessControl
    app.state.warmup_status = "loading"
    warmup = asyncio.create_task(_warm_up(app))

    async with app.router_lifespans(app):
        yield

    warmup.cancel()
    await asyncio.gather(warmup, return_exceptions=True)
    await runtime.close()
    await database.dispose()


class BodyLimitMiddleware:
    """Stops reading a request body that is too large.

    FastAPI reads the whole body into memory before it authenticates the caller. The bytes are
    counted as they arrive, because a chunked request does not announce its size.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or _STREAMED_UPLOAD.fullmatch(scope["path"]):
            await self._app(scope, receive, send)
            return
        is_voice_turn = scope["path"] == f"{API_PREFIX}/voice/turn"
        limit = MAX_VOICE_TURN_BYTES if is_voice_turn else MAX_BODY_BYTES
        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise http_error("PAYLOAD_TOO_LARGE", "The request is too large")
            return message

        await self._app(scope, limited_receive, send)


def _error_body(code: str, message: str) -> dict[str, dict[str, str]]:
    return {"detail": {"code": code, "message": message}}


def _add_error_handlers(app: FastAPI) -> None:
    """Map errors that no controller handles onto safe JSON responses."""

    @app.exception_handler(RequestValidationError)
    async def on_invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Leave out the rejected input: it may be a password or not encodable as UTF-8.
        errors = [{key: error[key] for key in ("type", "loc", "msg")} for error in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": errors})

    @app.exception_handler(IntegrityError)
    async def on_integrity_error(request: Request, exc: IntegrityError) -> JSONResponse:
        logger.warning("Integrity error on %s: %s", request.url.path, exc.orig)
        message = "The change conflicts with existing data"
        return JSONResponse(status_code=409, content=_error_body("CONFLICT", message))

    @app.exception_handler(StaleDataError)
    async def on_stale_data(request: Request, exc: StaleDataError) -> JSONResponse:
        message = "The item was changed by someone else; reload and try again"
        return JSONResponse(status_code=409, content=_error_body("CONFLICT", message))

    @app.exception_handler(DBAPIError)
    async def on_database_error(request: Request, exc: DBAPIError) -> JSONResponse:
        # SQLSTATE class 22 is "data exception": the client sent a value the column cannot hold.
        if str(getattr(exc.orig, "sqlstate", None) or "").startswith("22"):
            message = "The request contains a value that cannot be stored"
            return JSONResponse(status_code=400, content=_error_body("INVALID_INPUT", message))
        logger.error("Database error on %s", request.url.path, exc_info=exc)
        body = _error_body("INTERNAL_ERROR", "Internal server error")
        return JSONResponse(status_code=500, content=body)

    @app.exception_handler(Exception)
    async def on_unhandled_error(request: Request, exc: Exception) -> JSONResponse:
        body = _error_body("INTERNAL_ERROR", "Internal server error")
        return JSONResponse(status_code=500, content=body)


def create_app(
    routers: Iterable[str] | None = None, settings: Settings | None = None
) -> FastAPI:
    """Build the application. ``routers`` limits which contexts are mounted (tests)."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one INFO line per Qdrant call otherwise
    app = FastAPI(title="VoiceForge API", version="1.0.0", lifespan=_lifespan)
    app.state.settings = settings or Settings()

    # A router module may expose ``lifespan(app)`` to run its own startup/shutdown work.
    module_lifespans = []
    app.include_router(health_router)
    for name in ROUTERS if routers is None else routers:
        module = import_module(ROUTERS[name])
        app.include_router(module.router, prefix=API_PREFIX)
        if hasattr(module, "lifespan"):
            module_lifespans.append(module.lifespan)

    @asynccontextmanager
    async def router_lifespans(app: FastAPI) -> AsyncIterator[None]:
        if not module_lifespans:
            yield
            return
        contexts = [lifespan(app) for lifespan in module_lifespans]
        for context in contexts:
            await context.__aenter__()
        try:
            yield
        finally:
            for context in reversed(contexts):
                await context.__aexit__(None, None, None)

    app.router_lifespans = router_lifespans  # type: ignore[attr-defined]

    # Added first, so innermost: FastAPI must see the 413 itself, and the middlewares below still
    # add their headers to it.
    app.add_middleware(BodyLimitMiddleware)

    if app.state.settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=app.state.settings.cors_origins,
            allow_methods=["*"],
            allow_headers=["Authorization", "Content-Type"],
        )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        # Responses may carry tokens; static files must be revalidated after an update.
        is_api = request.url.path.startswith(API_PREFIX)
        response.headers.setdefault("Cache-Control", "no-store" if is_api else "no-cache")
        return response

    _add_error_handlers(app)

    frontend = Path(app.state.settings.project_root) / "frontend"
    if frontend.is_dir():
        # Some Windows registries map .js to text/plain, which browsers refuse with nosniff.
        mimetypes.add_type("text/javascript", ".js")
        app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
    return app
