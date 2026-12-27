"""Inbound customer reply router."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from backend.core.auth import require_ops_auth
from backend.domain.models import CustomerReplyRequest

router = APIRouter()


@router.post("/ndr/{ndr_id}/reply")
async def handle_customer_reply(
    ndr_id: str,
    body: CustomerReplyRequest,
    request: Request,
    _ops_user: str = Depends(require_ops_auth),
) -> dict[str, Any]:
    runtime = request.app.state.runtime
    now_utc = (
        datetime.fromisoformat(body.now_utc.replace("Z", "+00:00")).astimezone(timezone.utc)
        if body.now_utc
        else datetime.now(timezone.utc)
    )
    try:
        return await runtime.orchestrator.handle_reply(
            ndr_id=ndr_id,
            message=body.message,
            now_utc=now_utc,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Unknown ndr_id: {ndr_id}") from exc
