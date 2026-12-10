from __future__ import annotations

import logging
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

import app.db as app_db
from app.agents.orchestrator import MultiAgentCoordinator
from app.api.routes import router as api_router
from app.config import get_settings
from app.models import RateLimitBucket
from app.observability import configure_structured_logging, incident_id_var, redact_secrets, request_id_var
from app.seed import seed_demo_scenario
from app.ws import ws_manager

_AI_RATE_PATHS = {"/api/incidents/parse-report", "/api/agents/copilot"}


class RateLimiterUnavailableError(RuntimeError):
    """Raised when the shared PostgreSQL/SQLite rate-limiter store cannot be reached."""


class DatabaseRateLimiter:
    """
    Shared atomic database-backed fixed-window rate limiter.
    - Works identically across multiple stateless Vercel Function instances via Neon PostgreSQL
      (or SQLite WAL locally) using single-statement atomic ON CONFLICT DO UPDATE increments.
    - Fails closed (raises RateLimiterUnavailableError -> HTTP 503) if backing storage fails.
    """

    def __init__(self, window_seconds: int = 60) -> None:
        self._window = max(1, int(window_seconds))

    def allow(self, key: str, limit: int) -> tuple[bool, int]:
        if limit <= 0:
            return True, 0
        now_dt = datetime.now(timezone.utc)
        now_ts = now_dt.timestamp()
        epoch_window = int(now_ts // self._window)
        bucket_key = f"{key}:{epoch_window}"[:180]
        expires_at = datetime.fromtimestamp((epoch_window + 2) * self._window, tz=timezone.utc)

        try:
            with app_db.SessionLocal() as db:
                dialect_name = db.get_bind().dialect.name
                insert_fn = pg_insert if dialect_name == "postgresql" else sqlite_insert
                stmt = (
                    insert_fn(RateLimitBucket)
                    .values(
                        bucket_key=bucket_key,
                        window_start=epoch_window,
                        request_count=1,
                        expires_at=expires_at,
                    )
                    .on_conflict_do_update(
                        index_elements=["bucket_key"],
                        set_={
                            "request_count": RateLimitBucket.request_count + 1,
                            "expires_at": expires_at,
                        },
                    )
                    .returning(RateLimitBucket.request_count)
                )
                count = int(db.execute(stmt).scalar_one())
                if count == 1:
                    db.execute(
                        delete(RateLimitBucket).where(
                            RateLimitBucket.expires_at < now_dt - timedelta(seconds=self._window)
                        )
                    )
                db.commit()
        except SQLAlchemyError as exc:
            logging.getLogger("reliefgrid").error(
                "Shared DB rate limiter unavailable: %s",
                redact_secrets(f"{type(exc).__name__}: {exc}")[:180],
            )
            raise RateLimiterUnavailableError("Shared rate-limiter backend unavailable") from exc

        if count > limit:
            retry_after = max(1, int((epoch_window + 1) * self._window - now_ts) + 1)
            return False, retry_after
        return True, 0

    def clear(self) -> None:
        with app_db.SessionLocal() as db:
            db.execute(delete(RateLimitBucket))
            db.commit()


def _resolve_client_ip(request: Request) -> str:
    vercel_ip = request.headers.get("x-vercel-forwarded-for", "").strip()
    if vercel_ip:
        return vercel_ip.split(",")[0].strip()
    real_ip = request.headers.get("x-real-ip", "").strip()
    if real_ip:
        return real_ip
    forwarded = request.headers.get("x-forwarded-for", "").strip()
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


_INIT_LOCK = threading.Lock()


def ensure_runtime_initialized(the_app: FastAPI) -> None:
    """Idempotently initialize schema and empty-DB seed once per engine URL (serverless & concurrent cold-start safe)."""
    current_url = str(app_db.engine.url)
    if getattr(the_app.state, "bootstrapped_url", None) == current_url:
        return
    with _INIT_LOCK:
        if getattr(the_app.state, "bootstrapped_url", None) == current_url:
            return
        configure_structured_logging()
        app_db.init_db()
        settings = get_settings()
        if settings.auto_seed_on_startup:
            with app_db.SessionLocal() as db:
                try:
                    seed_info = seed_demo_scenario(db, reset=False)
                    if not seed_info.get("already_seeded"):
                        MultiAgentCoordinator().run_full_coordination_pipeline(db, seed_info["incident_id"])
                except IntegrityError:
                    # Another serverless worker raced to seed empty DB concurrently; leave existing data intact
                    db.rollback()
        the_app.state.bootstrapped_url = current_url


@asynccontextmanager
async def lifespan(the_app: FastAPI):
    ensure_runtime_initialized(the_app)
    yield


def _apply_security_headers(resp: JSONResponse | Any, req_id: str, path: str) -> Any:
    resp.headers["X-Request-ID"] = req_id
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    resp.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    if path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


async def _enforce_body_limit(request: Request, max_bytes: int, req_id: str) -> JSONResponse | None:
    if request.method not in {"POST", "PATCH", "PUT"}:
        return None
    content_len = request.headers.get("content-length")
    too_large = content_len and content_len.isdigit() and int(content_len) > max_bytes
    if not too_large:
        too_large = len(await request.body()) > max_bytes
    if not too_large:
        return None
    return _apply_security_headers(
        JSONResponse(
            status_code=413,
            content={"detail": f"Request payload exceeds maximum limit ({max_bytes} bytes)."},
        ),
        req_id,
        request.url.path,
    )


def _enforce_ai_rate_limit(
    request: Request,
    rate_limiter: DatabaseRateLimiter,
    limit_per_min: int,
    req_id: str,
) -> JSONResponse | None:
    if request.method != "POST" or request.url.path not in _AI_RATE_PATHS:
        return None
    client_ip = _resolve_client_ip(request)
    try:
        allowed, retry_after = rate_limiter.allow(f"{client_ip}:{request.url.path}", limit_per_min)
    except RateLimiterUnavailableError:
        return _apply_security_headers(
            JSONResponse(
                status_code=503,
                headers={"Retry-After": "15"},
                content={"detail": "Shared AI rate-limiter storage unavailable; AI endpoint failed closed safely."},
            ),
            req_id,
            request.url.path,
        )
    if allowed:
        return None
    return _apply_security_headers(
        JSONResponse(
            status_code=429,
            headers={"Retry-After": str(retry_after)},
            content={"detail": "AI endpoint rate limit exceeded; retry shortly."},
        ),
        req_id,
        request.url.path,
    )


def create_app() -> FastAPI:
    settings = get_settings()
    rate_limiter = DatabaseRateLimiter(window_seconds=60)
    app = FastAPI(
        title="ReliefGrid AI — Emergency Logistics Coordination API",
        version="0.2.0",
        description="Modular operational coordination backend for humanitarian emergency logistics.",
        lifespan=lifespan,
    )
    app.state.rate_limiter = rate_limiter

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=[
            "Content-Type",
            "Authorization",
            "X-CSRF-Token",
            "X-Demo-Reset-Token",
            "X-Operator-Token",
            "X-Request-ID",
        ],
    )

    @app.middleware("http")
    async def security_and_observability_middleware(request: Request, call_next):
        cfg = get_settings()
        req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
        token_req = request_id_var.set(req_id)
        inc_q = request.query_params.get("incident_id")
        inc_val = int(inc_q) if inc_q and inc_q.isdigit() else None
        token_inc = incident_id_var.set(inc_val)
        t0 = time.perf_counter()

        try:
            ensure_runtime_initialized(app)
            if (body_err := await _enforce_body_limit(request, cfg.max_request_body_bytes, req_id)) is not None:
                return body_err
            if (rate_err := _enforce_ai_rate_limit(request, rate_limiter, cfg.ai_rate_limit_per_minute, req_id)) is not None:
                return rate_err
            response = await call_next(request)
        finally:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            request_id_var.reset(token_req)
            incident_id_var.reset(token_inc)

        _apply_security_headers(response, req_id, request.url.path)

        logging.getLogger("reliefgrid").info(
            "%s %s -> %s (%.2fms)",
            request.method,
            request.url.path,
            response.status_code,
            latency_ms,
            extra={
                "request_id": req_id,
                "incident_id": inc_val,
                "http_request": {
                    "requestMethod": request.method,
                    "requestUrl": str(request.url.path),
                    "status": response.status_code,
                    "latency": f"{latency_ms / 1000.0:.4f}s",
                },
            },
        )
        return response

    app.include_router(api_router)

    @app.websocket("/ws/operations")
    async def websocket_operations(websocket: WebSocket) -> None:
        origin = websocket.headers.get("origin")
        if origin:
            allowed_origins = {o.rstrip("/") for o in get_settings().cors_origins}
            if origin.rstrip("/") not in allowed_origins:
                logging.getLogger("reliefgrid").warning("Rejected cross-origin WebSocket upgrade from %s", origin)
                await websocket.close(code=1008)
                return

        await ws_manager.connect(websocket)
        try:
            while True:
                # Keep connection open; ignore client keepalive text cleanly
                await websocket.receive_text()
        except WebSocketDisconnect:
            ws_manager.disconnect(websocket)

    return app


app = create_app()
