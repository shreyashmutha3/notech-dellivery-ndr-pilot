"""FastAPI application factory, runtime wiring, lifespan poller, and router mounting."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.api import routes_auth, routes_desk, routes_eval, routes_health, routes_ndr, routes_webhooks
from backend.core.auth import OpsAuthManager
from backend.core.config import Settings
from backend.core.crypto import OutboxCipher
from backend.integrations.poller import NDRPoller
from backend.integrations.rate_limiter import TokenBucketRateLimiter
from backend.integrations.tms_client import (
    ConfigurableHTTPTMSTransport,
    MockTMSTransport,
    TMSClient,
)
from backend.pipeline.orchestrator import NDROrchestrator
from backend.store.postgres_repository import PostgresPilotRepository
from backend.store.repository import PilotRepository
from backend.store.sqlite_repository import SQLitePilotRepository


class PilotRuntime:
    """Application container wiring repository, TMS client, poller, and orchestrator."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.cipher = OutboxCipher(settings.outbox_encryption_key)
        self.ops_auth = OpsAuthManager(
            username=settings.ops_username,
            password=settings.ops_password,
            session_secret=settings.ops_session_secret or settings.outbox_encryption_key,
            auth_required=settings.ops_auth_required,
        )
        if settings.db_backend == "postgres" and settings.database_url:
            self.repo: PilotRepository = PostgresPilotRepository(
                database_url=settings.database_url,
                cipher=self.cipher,
            )
        elif settings.db_backend == "sqlite":
            self.repo = SQLitePilotRepository(db_path=settings.sqlite_db_path)
        else:
            self.repo = PilotRepository()

        rate_limiter = TokenBucketRateLimiter(
            requests_per_minute=settings.tms_rate_cap_rpm,
            burst=settings.tms_rate_burst,
            redis_url=settings.redis_url,
        )
        if settings.tms_base_url and settings.tms_api_key:
            transport: Any = ConfigurableHTTPTMSTransport(
                base_url=settings.tms_base_url,
                api_key=settings.tms_api_key,
                paths=settings.tms_paths,
                timeout_seconds=settings.tms_timeout_seconds,
            )
        else:
            transport = MockTMSTransport(
                seed_path=settings.ndr_seed_path if settings.ndr_seed_path.exists() else None
            )

        self.tms_client = TMSClient(
            transport=transport,
            rate_limiter=rate_limiter,
            outbox_store=self.repo,
            outbox_cipher=self.cipher,
            max_retries=settings.tms_max_retries,
            base_backoff_seconds=settings.tms_base_backoff_seconds,
        )
        self.orchestrator = NDROrchestrator(repository=self.repo, tms_client=self.tms_client)
        self.eval_manager = routes_eval.EvalSessionManager(
            settings=settings,
            shared_repo=self.repo if getattr(self.repo, "backend_name", "") == "postgres" else None,
        )
        self.poller = NDRPoller(
            tms_client=self.tms_client,
            ingest_item=self.orchestrator.ingest_polled_item,
            page_size=settings.poll_page_size,
            interval_seconds=settings.poll_interval_seconds,
        )

    # Convenience attributes preserving backward compatibility for tests/tools
    @property
    def vault(self):
        return self.repo.vault

    @property
    def state_machine(self):
        return self.repo.state_machine

    @property
    def telemetry(self):
        return self.repo.telemetry

    @property
    def dlq(self):
        return self.repo.dlq

    async def poll_once(self, *, page_size: int = 50) -> dict[str, Any]:
        return await self.poller.poll_once(page_size=page_size)


def create_app(*, enable_poller: bool | None = None, seed_path: Path | None = None) -> FastAPI:
    settings = Settings.from_env(
        enable_background_poller=enable_poller,
        seed_path=seed_path,
    )
    runtime = PilotRuntime(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if settings.enable_background_poller:
            runtime.poller.start()
        try:
            yield
        finally:
            await runtime.poller.stop()
            if hasattr(runtime.repo, "close"):
                runtime.repo.close()

    app = FastAPI(
        title="Dellivery NDR Rescue Pilot",
        version="1.2.0",
        lifespan=lifespan,
    )
    app.state.runtime = runtime

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_credentials=True,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-Lock-Version", "X-Idempotency-Key"],
        )

    app.include_router(routes_auth.router)
    app.include_router(routes_health.router)
    app.include_router(routes_webhooks.router)
    app.include_router(routes_ndr.router)
    app.include_router(routes_desk.router)
    app.include_router(routes_eval.router)

    # Serve compiled React frontend (frontend/dist) at "/" when built — single-service deploy!
    dist_dir = settings.frontend_dist_path
    assets_dir = dist_dir / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    @app.get("/", include_in_schema=False)
    async def root_spa():
        index_file = dist_dir / "index.html"
        if index_file.exists():
            return FileResponse(index_file, media_type="text/html; charset=utf-8")
        return JSONResponse(
            {
                "service": "Dellivery NDR Rescue Pilot",
                "status": "ok",
                "desk_console": "/desk",
                "health": "/health",
                "docs": "/docs",
                "note": "Run `npm --prefix frontend run build` to serve the React showcase at /.",
            }
        )

    return app


app = create_app()
