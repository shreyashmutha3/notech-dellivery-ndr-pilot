"""Gurugram NDR Desk Console API router."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse

from backend.core.auth import require_ops_auth
from backend.domain.models import (
    HumanReplyRequest,
    NDRState,
    PIIRevealRequest,
    ReversalFlagRequest,
    TakeoverConflictError,
    TakeoverRequest,
)
from backend.pipeline.guardrails import evaluate_outbound_send_gate

router = APIRouter()


def _resolve_lock_version(body_version: int | None, header_version: str | None) -> int:
    if header_version is not None and header_version.strip() != "":
        try:
            parsed = int(header_version.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="Invalid X-Lock-Version header; must be an integer",
            ) from exc
        if parsed < 1:
            raise HTTPException(status_code=400, detail="X-Lock-Version must be >= 1")
        return parsed
    if body_version is not None:
        return body_version
    raise HTTPException(
        status_code=400,
        detail="Missing lock_version (send X-Lock-Version header or body field)",
    )


@router.get("/desk", include_in_schema=False)
async def desk_console(request: Request) -> FileResponse:
    desk_path = request.app.state.runtime.settings.static_desk_path
    if not desk_path.exists():
        raise HTTPException(status_code=404, detail="static/desk.html not found")
    return FileResponse(desk_path, media_type="text/html; charset=utf-8")


@router.get("/desk/queue")
async def desk_queue(
    request: Request,
    limit: int = 100,
    _ops_user: str = Depends(require_ops_auth),
) -> dict[str, Any]:
    runtime = request.app.state.runtime
    now = datetime.now(timezone.utc)
    items = runtime.repo.state_machine.queue_snapshot(now)[: max(1, min(limit, 500))]
    return {
        "total": len(runtime.repo.state_machine.records),
        "returned": len(items),
        "server_time_utc": now.isoformat(),
        "dnd_gate": evaluate_outbound_send_gate(
            now,
            enabled=runtime.settings.dnd_quiet_hours_enabled,
        ),
        "items": items,
    }


@router.get("/desk/{ndr_id}/transcript")
async def desk_transcript(
    ndr_id: str,
    request: Request,
    _ops_user: str = Depends(require_ops_auth),
) -> dict[str, Any]:
    runtime = request.app.state.runtime
    rec = runtime.repo.state_machine.get(ndr_id)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Unknown ndr_id: {ndr_id}")
    return {
        "ndr_id": ndr_id,
        "brand": rec.event.brand,
        "city": rec.event.city,
        "reason_code": rec.event.reason_code,
        "effective_language": rec.effective_language,
        "state": rec.state.value,
        "opted_out": rec.opted_out,
        "owner_type": rec.owner_type,
        "owner_agent_id": rec.owner_agent_id,
        "lock_version": rec.lock_version,
        "transcript": list(rec.transcript),
    }


@router.post("/desk/{ndr_id}/takeover")
async def desk_takeover(
    ndr_id: str,
    body: TakeoverRequest,
    request: Request,
    x_lock_version: str | None = Header(default=None, alias="X-Lock-Version"),
    _ops_user: str = Depends(require_ops_auth),
) -> dict[str, Any]:
    runtime = request.app.state.runtime
    expected_version = _resolve_lock_version(body.lock_version, x_lock_version)
    try:
        rec = runtime.repo.state_machine.acquire_takeover(
            ndr_id,
            agent_id=body.agent_id,
            expected_lock_version=expected_version,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Unknown ndr_id: {ndr_id}") from exc
    except TakeoverConflictError as exc:
        runtime.repo.append_audit(
            ndr_id=ndr_id,
            event_type="TAKEOVER_CONFLICT_409",
            actor=body.agent_id,
            status_code=409,
            details={"expected_lock_version": expected_version, "error": str(exc)},
        )
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    runtime.repo.save_record_state(rec)
    runtime.repo.append_audit(
        ndr_id=ndr_id,
        event_type="TAKEOVER_ACQUIRED",
        actor=body.agent_id,
        lock_version=rec.lock_version,
        status_code=200,
        details={"previous_lock_version": expected_version},
    )
    return {
        "ndr_id": ndr_id,
        "owner_type": rec.owner_type,
        "owner_agent_id": rec.owner_agent_id,
        "lock_version": rec.lock_version,
        "state": rec.state.value,
    }


@router.post("/desk/{ndr_id}/release")
async def desk_release(
    ndr_id: str,
    body: TakeoverRequest,
    request: Request,
    x_lock_version: str | None = Header(default=None, alias="X-Lock-Version"),
    _ops_user: str = Depends(require_ops_auth),
) -> dict[str, Any]:
    runtime = request.app.state.runtime
    expected_version = _resolve_lock_version(body.lock_version, x_lock_version)
    try:
        rec = runtime.repo.state_machine.release_takeover(
            ndr_id,
            agent_id=body.agent_id,
            expected_lock_version=expected_version,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Unknown ndr_id: {ndr_id}") from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except TakeoverConflictError as exc:
        runtime.repo.append_audit(
            ndr_id=ndr_id,
            event_type="RELEASE_CONFLICT_409",
            actor=body.agent_id,
            status_code=409,
            details={"expected_lock_version": expected_version, "error": str(exc)},
        )
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    runtime.repo.save_record_state(rec)
    runtime.repo.append_audit(
        ndr_id=ndr_id,
        event_type="TAKEOVER_RELEASED",
        actor=body.agent_id,
        lock_version=rec.lock_version,
        status_code=200,
        details={"previous_lock_version": expected_version},
    )
    return {
        "ndr_id": ndr_id,
        "owner_type": rec.owner_type,
        "owner_agent_id": rec.owner_agent_id,
        "lock_version": rec.lock_version,
        "state": rec.state.value,
    }


@router.post("/desk/{ndr_id}/reply")
async def desk_human_reply(
    ndr_id: str,
    body: HumanReplyRequest,
    request: Request,
    _ops_user: str = Depends(require_ops_auth),
) -> dict[str, Any]:
    """Send a manual human agent reply (requires active HUMAN takeover lock)."""
    runtime = request.app.state.runtime
    rec = runtime.repo.state_machine.get(ndr_id)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Unknown ndr_id: {ndr_id}")
    if rec.opted_out:
        raise HTTPException(status_code=403, detail="Customer has opted out; messaging is permanently blocked.")
    if rec.owner_type != "HUMAN":
        raise HTTPException(status_code=409, detail="Take over the thread before sending a manual agent reply.")

    now_iso = datetime.now(timezone.utc).isoformat()
    scrubbed = runtime.repo.vault.scrub_free_text(
        body.message,
        redact_addresses=True,
        redact_pincodes=True,
    )
    entry = {
        "role": "agent",
        "agent_id": body.agent_id,
        "text": scrubbed,
        "ts_utc": now_iso,
    }
    rec.transcript.append(entry)
    runtime.repo.save_record_state(rec)
    ev = runtime.repo.append_audit(
        ndr_id=ndr_id,
        event_type="HUMAN_REPLY_SENT",
        actor=body.agent_id,
        lock_version=rec.lock_version,
        status_code=200,
        details={"message_len": len(scrubbed)},
    )
    return {
        "ndr_id": ndr_id,
        "audit_seq": ev.seq,
        "lock_version": rec.lock_version,
        "message": entry,
    }


@router.get("/desk/{ndr_id}/timeline")
async def desk_timeline(
    ndr_id: str,
    request: Request,
    _ops_user: str = Depends(require_ops_auth),
) -> dict[str, Any]:
    runtime = request.app.state.runtime
    rec = runtime.repo.state_machine.get(ndr_id)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Unknown ndr_id: {ndr_id}")
    events = runtime.repo.get_timeline(ndr_id)
    return {
        "ndr_id": ndr_id,
        "state": rec.state.value,
        "lock_version": rec.lock_version,
        "reminders_sent": rec.reminders_sent,
        "opted_out": rec.opted_out,
        "reversal_flagged": rec.reversal_flagged,
        "total_events": len(events),
        "timeline": events,
    }


@router.post("/desk/{ndr_id}/flag-reversal")
async def desk_flag_reversal(
    ndr_id: str,
    body: ReversalFlagRequest,
    request: Request,
    x_idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
    _ops_user: str = Depends(require_ops_auth),
) -> dict[str, Any]:
    """Idempotent, append-only reversal/escalation flag (never silently overwrites history)."""
    runtime = request.app.state.runtime
    rec = runtime.repo.state_machine.get(ndr_id)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Unknown ndr_id: {ndr_id}")

    idem_key = (
        (x_idempotency_key or "").strip()
        or (body.request_id or "").strip()
        or f"rev-{ndr_id}-{body.agent_id}-{body.original_idempotency_key or 'latest'}"
    )
    existing = runtime.repo.get_reversal(idem_key)
    if existing is not None:
        return {**existing, "deduplicated": True}

    prior_action = rec.resolution_action
    rec.reversal_flagged = True
    if not rec.opted_out and rec.state != NDRState.CLOSED_POLITELY:
        rec.state = NDRState.ESCALATED_DESK
    rec.lock_version += 1

    ev = runtime.repo.append_audit(
        ndr_id=ndr_id,
        event_type="REVERSAL_ESCALATION_FLAGGED",
        actor=body.agent_id,
        lock_version=rec.lock_version,
        idempotency_key=idem_key,
        status_code=200,
        details={
            "reason": body.reason,
            "original_idempotency_key": body.original_idempotency_key,
            "preserved_prior_resolution": prior_action,
            "overwrote_history": False,
        },
    )
    resp = {
        "ndr_id": ndr_id,
        "reversal_flagged": True,
        "state": rec.state.value,
        "preserved_prior_resolution": prior_action,
        "lock_version": rec.lock_version,
        "idempotency_key": idem_key,
        "audit_seq": ev.seq,
        "deduplicated": False,
    }
    runtime.repo.record_reversal(idem_key, resp)
    return resp


@router.post("/desk/{ndr_id}/pii-reveal")
async def desk_pii_reveal(
    ndr_id: str,
    body: PIIRevealRequest,
    request: Request,
    _ops_user: str = Depends(require_ops_auth),
) -> dict[str, Any]:
    """Audited PII reveal (masked by default in UI; never stores raw PII in audit timeline)."""
    runtime = request.app.state.runtime
    rec = runtime.repo.state_machine.get(ndr_id)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Unknown ndr_id: {ndr_id}")
    phone = runtime.repo.vault.rehydrate_phone(rec.event.customer_token)
    addr = runtime.repo.vault.rehydrate_address(rec.event.address_token)
    ev = runtime.repo.append_audit(
        ndr_id=ndr_id,
        event_type="PII_REVEALED_AUDITED",
        actor=body.agent_id,
        lock_version=rec.lock_version,
        status_code=200,
        details={"reason": body.reason, "fields_revealed": ["phone", "address"]},
    )
    return {
        "ndr_id": ndr_id,
        "audit_seq": ev.seq,
        "phone": phone,
        "address": addr,
        "notice": "Access logged immutably; do not copy to external AI or logs.",
    }


@router.get("/desk/dlq")
async def desk_dlq(
    request: Request,
    _ops_user: str = Depends(require_ops_auth),
) -> dict[str, Any]:
    runtime = request.app.state.runtime
    items = runtime.repo.list_dlq()
    return {"total": len(items), "items": items}


@router.get("/desk/telemetry")
async def desk_telemetry(
    request: Request,
    _ops_user: str = Depends(require_ops_auth),
) -> dict[str, Any]:
    runtime = request.app.state.runtime
    return {
        "summary": runtime.repo.telemetry.summary(),
        "rate_limiter": runtime.tms_client.rate_limiter.snapshot(),
        "circuit_breaker": runtime.tms_client.circuit_breaker.state,
        "outbox_count": len(runtime.tms_client.outbox),
        "dnd_gate": evaluate_outbound_send_gate(
            datetime.now(timezone.utc),
            enabled=runtime.settings.dnd_quiet_hours_enabled,
        ),
    }
