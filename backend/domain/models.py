"""Shared domain models, enums, exceptions, and API schemas."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum, IntEnum
from typing import Any

from pydantic import BaseModel, Field


class PriorityLane(IntEnum):
    P0_OPT_OUT_SLA = 0
    P1_ACTIVE_REPLY = 1
    P2_FIRST_RESCUE = 2
    P3_POLL_BACKFILL = 3


class NDRState(str, Enum):
    INGESTED = "INGESTED"
    OUTBOUND_SENT = "OUTBOUND_SENT"
    REMINDER_SENT = "REMINDER_SENT"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    RESOLVED = "RESOLVED"
    ESCALATED_DESK = "ESCALATED_DESK"
    HUMAN_TAKEOVER = "HUMAN_TAKEOVER"
    CLOSED_POLITELY = "CLOSED_POLITELY"
    OPTED_OUT = "OPTED_OUT"


class GuardrailDecision(str, Enum):
    ALLOW = "ALLOW"
    OPT_OUT_IMMEDIATE = "OPT_OUT_IMMEDIATE"
    ESCALATE_NO_WRITE = "ESCALATE_NO_WRITE"
    REFUSE_PROMISE_NO_DISCOUNT = "REFUSE_PROMISE_NO_DISCOUNT"
    ASK_EXPLICIT_CONFIRMATION = "ASK_EXPLICIT_CONFIRMATION"
    REJECT_PINCODE = "REJECT_PINCODE"
    REJECT_SCHEDULE = "REJECT_SCHEDULE"
    REDIRECT_TO_DELIVERY = "REDIRECT_TO_DELIVERY"


class TakeoverConflictError(Exception):
    """Raised on stale optimistic lock_version takeover/release attempt (-> HTTP 409)."""


@dataclass
class GuardrailResult:
    decision: GuardrailDecision
    reason: str
    flags: list[str] = field(default_factory=list)
    detected_language: str | None = None
    safe_reply: str | None = None
    extracted: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DLQEntry:
    """Redacted quarantine record — NEVER stores raw phone numbers or addresses."""

    dlq_id: str
    ingested_at: str
    source: str
    line_no: int | None
    error: str
    detail: str
    payload_sha256: str
    suspected_ndr_id: str | None = None
    status: str = "OPEN"

    def to_dict(self) -> dict[str, Any]:
        return {
            "dlq_id": self.dlq_id,
            "ingested_at": self.ingested_at,
            "source": self.source,
            "line_no": self.line_no,
            "error": self.error,
            "detail": self.detail,
            "payload_sha256": self.payload_sha256,
            "suspected_ndr_id": self.suspected_ndr_id,
            "status": self.status,
        }


@dataclass
class AddressHygieneResult:
    needs_address_hygiene: bool
    flags: list[str]
    pincode_format_valid: bool
    pincode_city_consistent: bool
    pincode_serviceable: bool | None


@dataclass
class NormalizedNDREvent:
    ndr_key: str
    ndr_id: str
    awb: str
    brand: str
    reason_code: str
    courier_remark: str
    attempt_no: int
    attempted_at_utc: str
    sla_deadline_utc: str
    payment_mode: str
    cod_amount_inr: float
    customer_token: str
    address_token: str
    phone_hash: str
    masked_phone: str
    first_name_display: str
    declared_language: str | None
    effective_language: str
    effective_script: str
    language_source: str
    confirm_language_preference: bool
    city: str
    pincode_prefix_3: str
    address_hygiene: AddressHygieneResult
    items: list[dict[str, Any]]
    source_channel: str
    payload_sha256: str
    is_sunday_attempt: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_public_dict(self) -> dict[str, Any]:
        """Zero-PII serialized view safe for logs, dashboards, and agent context."""
        return {
            "ndr_key": self.ndr_key,
            "ndr_id": self.ndr_id,
            "awb": self.awb,
            "brand": self.brand,
            "reason_code": self.reason_code,
            "courier_remark": self.courier_remark,
            "attempt_no": self.attempt_no,
            "attempted_at_utc": self.attempted_at_utc,
            "sla_deadline_utc": self.sla_deadline_utc,
            "payment_mode": self.payment_mode,
            "cod_amount_inr": self.cod_amount_inr,
            "customer_token": self.customer_token,
            "address_token": self.address_token,
            "masked_phone": self.masked_phone,
            "first_name_display": self.first_name_display,
            "declared_language": self.declared_language,
            "effective_language": self.effective_language,
            "effective_script": self.effective_script,
            "language_source": self.language_source,
            "confirm_language_preference": self.confirm_language_preference,
            "city": self.city,
            "pincode_prefix_3": self.pincode_prefix_3,
            "needs_address_hygiene": self.address_hygiene.needs_address_hygiene,
            "hygiene_flags": list(self.address_hygiene.flags),
            "pincode_format_valid": self.address_hygiene.pincode_format_valid,
            "pincode_city_consistent": self.address_hygiene.pincode_city_consistent,
            "pincode_serviceable": self.address_hygiene.pincode_serviceable,
            "items": self.items,
            "source_channel": self.source_channel,
            "is_sunday_attempt": self.is_sunday_attempt,
            "warnings": self.warnings,
        }


@dataclass
class OutboxEntry:
    idempotency_key: str
    ndr_id: str
    attempt_no: int
    mutation_type: str
    payload: dict[str, Any]
    lane: PriorityLane
    awb: str = ""
    wire_payload_encrypted: str | None = None
    status: str = "PENDING"  # PENDING | SUCCEEDED | DEDUPED | VERIFIED_AFTER_READ | DEAD_LETTER
    attempts: int = 0
    last_status_code: int | None = None
    last_error: str | None = None
    response: dict[str, Any] | None = None
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass(frozen=True)
class AuditEvent:
    """Immutable append-only audit entry (zero raw PII in details)."""

    seq: int
    ts_utc: str
    ndr_id: str
    event_type: str
    actor: str
    lock_version: int | None = None
    idempotency_key: str | None = None
    attempt_count: int | None = None
    status_code: int | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "ts_utc": self.ts_utc,
            "ndr_id": self.ndr_id,
            "event_type": self.event_type,
            "actor": self.actor,
            "lock_version": self.lock_version,
            "idempotency_key": self.idempotency_key,
            "attempt_count": self.attempt_count,
            "status_code": self.status_code,
            "details": dict(self.details),
        }


@dataclass
class NDRRecordState:
    event: NormalizedNDREvent
    state: NDRState = NDRState.INGESTED
    reminders_sent: int = 0
    first_outbound_at: str | None = None
    resolved_at: str | None = None
    resolution_action: str | None = None
    opted_out: bool = False
    owner_type: str = "AI"  # AI | HUMAN
    owner_agent_id: str | None = None
    lock_version: int = 1
    pending_action: dict[str, Any] | None = None
    transcript: list[dict[str, Any]] = field(default_factory=list)
    effective_language: str = "en"
    cost_inr: float = 0.0
    reversal_flagged: bool = False

    def __post_init__(self) -> None:
        self.effective_language = self.event.effective_language


# ---------------------------------------------------------------------------
# FastAPI Request Schemas
# ---------------------------------------------------------------------------


class CustomerReplyRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    now_utc: str | None = Field(
        default=None,
        description="Optional ISO-8601 UTC timestamp override for deterministic testing.",
    )


class TakeoverRequest(BaseModel):
    agent_id: str = Field(..., min_length=1, max_length=64)
    lock_version: int | None = Field(
        default=None,
        ge=1,
        description="Optional when X-Lock-Version header is provided.",
    )


class ReversalFlagRequest(BaseModel):
    agent_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(..., min_length=3, max_length=400)
    original_idempotency_key: str | None = Field(default=None, max_length=128)
    request_id: str | None = Field(
        default=None,
        max_length=128,
        description="Optional idempotency key for duplicate-safe reversal flagging.",
    )


class PIIRevealRequest(BaseModel):
    agent_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(..., min_length=3, max_length=240)


class HumanReplyRequest(BaseModel):
    agent_id: str = Field(..., min_length=1, max_length=64)
    message: str = Field(..., min_length=1, max_length=2000)


class EvalCreateConversationRequest(BaseModel):
    awb: str = Field(..., min_length=3, max_length=64)
    tms_api_key: str = Field(..., min_length=4, max_length=256)


class EvalSendMessageRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


class EvalMessage(BaseModel):
    text: str


class EvalConversationResponse(BaseModel):
    conversation_id: str
    messages: list[EvalMessage]


class EvalTurnResponse(BaseModel):
    messages: list[EvalMessage]
