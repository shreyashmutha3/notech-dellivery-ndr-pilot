"""Phase 1 Eval Hook Endpoints (strictly gated behind ENABLE_EVAL_HOOKS).

Exact contract:
  POST /api/eval/conversations              {"awb", "tms_api_key"} -> {"conversation_id", "messages": [{"text"}]}
  POST /api/eval/conversations/{id}/messages {"text"}               -> {"messages": [{"text"}]}

Guarantees:
- Uses the exact same NDROrchestrator & playbooks as real customer chat (zero test-only logic).
- Isolates TMSClient, TokenBucketRateLimiter, pincode cache, repository, and outbox PER API KEY.
- Never logs or persists the plaintext tms_api_key (indexed strictly by SHA-256 hash).
- Looks up the shipment's NDR using GET /v1/ndr?awb=...
- Replies ONLY after the write-back is verified via GET /v1/shipments/{awb}.
"""

from __future__ import annotations

import hashlib
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from backend.core.crypto import OutboxCipher
from backend.domain.models import (
    EvalConversationResponse,
    EvalCreateConversationRequest,
    EvalMessage,
    EvalSendMessageRequest,
    EvalTurnResponse,
    PriorityLane,
)
from backend.domain.playbooks import build_initial_outreach
from backend.integrations.rate_limiter import TokenBucketRateLimiter
from backend.integrations.tms_client import (
    ConfigurableHTTPTMSTransport,
    MockTMSTransport,
    TMSClient,
)
from backend.pipeline.guardrails import valid_reattempt_dates
from backend.pipeline.orchestrator import NDROrchestrator
from backend.store.repository import PilotRepository

router = APIRouter()

DEFAULT_SANDBOX_BASE_URL = "https://d2fx6o52qv8n2b.cloudfront.net"


@dataclass
class _KeySession:
    key_hash: str
    repo: PilotRepository
    tms_client: TMSClient
    orchestrator: NDROrchestrator


@dataclass
class _EvalConversationRef:
    conversation_id: str
    key_hash: str
    ndr_id: str
    awb: str


class EvalSessionManager:
    """Maintains strictly isolated per-API-key client, limiter, cache, outbox, and repo."""

    def __init__(self, *, settings: Any, shared_repo: PilotRepository | None = None) -> None:
        self.settings = settings
        self.shared_repo = shared_repo
        self._lock = threading.RLock()
        self._sessions: dict[str, _KeySession] = {}
        self._conversations: dict[str, _EvalConversationRef] = {}
        self._cipher = OutboxCipher(settings.outbox_encryption_key)

    @staticmethod
    def _hash_key(api_key: str) -> str:
        return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:24]

    def get_or_create_session(self, api_key: str, *, base_url_override: str | None = None) -> _KeySession:
        kh = self._hash_key(api_key)
        with self._lock:
            existing = self._sessions.get(kh)
            if existing is not None:
                return existing

            repo = self.shared_repo if self.shared_repo is not None else PilotRepository()
            limiter = TokenBucketRateLimiter(
                requests_per_minute=self.settings.tms_rate_cap_rpm,
                burst=self.settings.tms_rate_burst,
                redis_url=None,  # isolated per-key bucket
                bucket_key=f"dellivery:eval:{kh}",
            )
            base_url = (base_url_override or self.settings.tms_base_url or DEFAULT_SANDBOX_BASE_URL).rstrip("/")
            transport = ConfigurableHTTPTMSTransport(
                base_url=base_url,
                api_key=api_key,
                paths=self.settings.tms_paths,
                timeout_seconds=self.settings.tms_timeout_seconds,
            )
            tms_client = TMSClient(
                transport=transport,
                rate_limiter=limiter,
                outbox_store=repo,
                outbox_cipher=self._cipher,
                max_retries=self.settings.tms_max_retries,
                base_backoff_seconds=0.1,
            )
            orch = NDROrchestrator(
                repository=repo,
                tms_client=tms_client,
                tenant_scope=kh,  # Scope opted_out_phones per API key so shared sandbox phones never bleed across tenants
            )
            sess = _KeySession(key_hash=kh, repo=repo, tms_client=tms_client, orchestrator=orch)
            self._sessions[kh] = sess
            return sess

    def register_conversation(
        self,
        *,
        key_hash: str,
        ndr_id: str,
        awb: str,
        base_url: str = "",
        api_key: str | None = None,
    ) -> str:
        conv_id = f"eval_{uuid.uuid4().hex[:16]}"
        with self._lock:
            self._conversations[conv_id] = _EvalConversationRef(
                conversation_id=conv_id,
                key_hash=key_hash,
                ndr_id=ndr_id,
                awb=awb,
            )
        if self.shared_repo is not None:
            self.shared_repo.save_eval_conversation(
                conversation_id=conv_id,
                key_hash=key_hash,
                ndr_id=ndr_id,
                awb=awb,
                base_url=base_url,
                api_key=api_key,
            )
        return conv_id

    def get_conversation(self, conversation_id: str) -> tuple[_KeySession, _EvalConversationRef]:
        with self._lock:
            ref = self._conversations.get(conversation_id)
            if ref is not None:
                return self._sessions[ref.key_hash], ref

        # Transparently restore in-flight conversation across restarts when backed by Postgres
        if self.shared_repo is not None:
            saved = self.shared_repo.get_eval_conversation(conversation_id)
            if saved is not None and saved.get("api_key"):
                sess = self.get_or_create_session(
                    str(saved["api_key"]),
                    base_url_override=saved.get("base_url") or None,
                )
                ref = _EvalConversationRef(
                    conversation_id=saved["conversation_id"],
                    key_hash=saved["key_hash"],
                    ndr_id=saved["ndr_id"],
                    awb=saved["awb"],
                )
                with self._lock:
                    self._conversations[conversation_id] = ref
                return sess, ref
        raise KeyError(conversation_id)


def _require_enabled(request: Request) -> None:
    if not request.app.state.runtime.settings.enable_eval_hooks:
        raise HTTPException(status_code=404, detail="Not Found")


@router.post("/api/eval/conversations", response_model=EvalConversationResponse)
async def create_eval_conversation(
    body: EvalCreateConversationRequest,
    request: Request,
) -> EvalConversationResponse:
    _require_enabled(request)
    runtime = request.app.state.runtime
    manager: EvalSessionManager = runtime.eval_manager

    # Read shipment's NDR using the caller's isolated API key (?awb= lookup)
    sess = manager.get_or_create_session(body.tms_api_key)
    try:
        # Use P1 priority on isolated per-key limiter (never blocked by background polling)
        acquired = await sess.tms_client.rate_limiter.acquire(PriorityLane.P1_ACTIVE_REPLY, timeout=5.0)
        if not acquired:
            raise HTTPException(status_code=429, detail="Rate limited on isolated eval client")
        page_data = await sess.tms_client.transport.fetch_ndr_page(
            page=1,
            page_size=5,
            status=None,
            awb=body.awb,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch NDR for AWB: {type(exc).__name__}") from None

    items = page_data.get("data") or page_data.get("items") or page_data.get("events") or []
    if not items:
        raise HTTPException(status_code=404, detail=f"No NDR found for awb={body.awb}")

    raw_ndr = items[0]
    ingest_res = sess.orchestrator.ingest_polled_item(raw_ndr, line_no=1)
    if ingest_res.get("quarantined"):
        raise HTTPException(status_code=422, detail="TMS NDR payload failed schema validation")

    ndr_id = str(raw_ndr["ndr_id"])
    rec = sess.repo.state_machine.get(ndr_id)
    assert rec is not None
    now = datetime.now(timezone.utc)
    conv_base_url = (manager.settings.tms_base_url or DEFAULT_SANDBOX_BASE_URL).rstrip("/")
    conv_id = manager.register_conversation(
        key_hash=sess.key_hash,
        ndr_id=ndr_id,
        awb=body.awb,
        base_url=conv_base_url,
        api_key=body.tms_api_key,
    )
    if rec.opted_out:
        sess.repo.save_record_state(rec)
        # Customer phone is permanently suppressed — NEVER send outbound greeting or crash with 500
        return EvalConversationResponse(conversation_id=conv_id, messages=[])

    sess.repo.state_machine.mark_first_outbound(ndr_id, now)
    greeting = build_initial_outreach(rec.event, valid_reattempt_dates(now))
    rec.transcript.append(
        {
            "role": "ai",
            "text": sess.repo.vault.scrub_free_text(greeting, redact_addresses=True, redact_pincodes=True),
            "ts_utc": now.isoformat(),
        }
    )
    sess.repo.save_record_state(rec)
    return EvalConversationResponse(
        conversation_id=conv_id,
        messages=[EvalMessage(text=greeting)],
    )


@router.post("/api/eval/conversations/{conversation_id}/messages", response_model=EvalTurnResponse)
async def send_eval_message(
    conversation_id: str,
    body: EvalSendMessageRequest,
    request: Request,
) -> EvalTurnResponse:
    _require_enabled(request)
    manager: EvalSessionManager = request.app.state.runtime.eval_manager
    try:
        sess, ref = manager.get_conversation(conversation_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Unknown conversation_id: {conversation_id}") from exc

    # Route through the EXACT same orchestrator with verify_after_write=True
    result = await sess.orchestrator.handle_reply(
        ndr_id=ref.ndr_id,
        message=body.text,
        now_utc=datetime.now(timezone.utc),
        verify_after_write=True,
    )
    reply_text = result.get("reply") or ""
    messages = [EvalMessage(text=reply_text)] if reply_text else []
    return EvalTurnResponse(messages=messages)
