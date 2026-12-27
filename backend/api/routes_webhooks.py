"""Webhook ingestion router (fast path)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

router = APIRouter()


@router.post("/webhooks/ndr", status_code=202)
async def receive_ndr_webhook(request: Request) -> dict[str, Any]:
    runtime = request.app.state.runtime
    raw_bytes = await request.body()
    return runtime.orchestrator.ingest_raw_bytes(raw_bytes, source="tms_webhook")
