"""Health endpoint router."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Request

from backend.integrations.tms_client import MockTMSTransport
from backend.pipeline.guardrails import evaluate_outbound_send_gate

router = APIRouter()


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    runtime = request.app.state.runtime
    return {
        "status": "ok",
        "db_backend": getattr(runtime.repo, "backend_name", "in_memory"),
        "records_loaded": len(runtime.repo.state_machine.records),
        "dlq_count": runtime.repo.dlq_count(),
        "poll_pages_fetched": runtime.poller.pages_fetched,
        "rate_limiter": runtime.tms_client.rate_limiter.snapshot(),
        "circuit_breaker": runtime.tms_client.circuit_breaker.state,
        "transport": "mock" if isinstance(runtime.tms_client.transport, MockTMSTransport) else "http",
        "at_rest_encryption": bool(runtime.cipher.configured),
        "postgres_configured": bool(runtime.settings.database_url),
        "dnd_gate": evaluate_outbound_send_gate(
            datetime.now(timezone.utc),
            enabled=runtime.settings.dnd_quiet_hours_enabled,
        ),
    }
