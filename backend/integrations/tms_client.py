"""Circuit breaker, persistent Idempotency-Key outbox, read-before-retry after timeout/5xx,
Mock & live HTTP transports aligned to the Dellivery TMS sandbox docs.

Live sandbox contract (https://d2fx6o52qv8n2b.cloudfront.net/):
  Auth: Authorization: Bearer <key>
  POST /v1/sandbox/tenants {"name"}
  GET  /v1/ndr?status=open|closed&page=1&per_page=50  (next_page null at end; ?awb= for one)
  GET  /v1/shipments/{awb}
  POST /v1/shipments/{awb}/reattempt    {"date":"YYYY-MM-DD","slot":"morning|afternoon|evening","note"}
  POST /v1/shipments/{awb}/address      {"line1","landmark","city","pincode"}
  POST /v1/shipments/{awb}/payment-mode {"mode":"prepaid"}
  POST /v1/shipments/{awb}/rto          {"reason"}
  POST /v1/shipments/{awb}/opt-out      {}
  GET  /v1/pincodes/{pincode}
  POST /v1/webhooks {"url"}
  POST /v1/sandbox/ndr {"reason_code","language","customer_name"}
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore[assignment]

from backend.core.crypto import OutboxCipher
from backend.domain.models import OutboxEntry, PriorityLane
from backend.integrations.rate_limiter import TokenBucketRateLimiter

DEFAULT_TMS_PATHS: dict[str, str] = {
    "ndr_feed": "/v1/ndr",
    "shipment": "/v1/shipments/{awb}",
    "pincode": "/v1/pincodes/{pincode}",
    "reattempt": "/v1/shipments/{awb}/reattempt",
    "address_update": "/v1/shipments/{awb}/address",
    "prepaid": "/v1/shipments/{awb}/payment-mode",
    "rto": "/v1/shipments/{awb}/rto",
    "opt_out": "/v1/shipments/{awb}/opt-out",
    "webhooks": "/v1/webhooks",
    "sandbox_ndr": "/v1/sandbox/ndr",
    "sandbox_tenants": "/v1/sandbox/tenants",
}


class CircuitBreaker:
    """Opens when consecutive TMS failures cross threshold; half-opens after cooldown."""

    def __init__(self, *, failure_threshold: int = 5, cooldown_seconds: float = 30.0) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._lock = threading.Lock()

    def allow_request(self) -> bool:
        with self._lock:
            if self._opened_at is None:
                return True
            return (time.monotonic() - self._opened_at) >= self.cooldown_seconds

    def record_success(self) -> None:
        with self._lock:
            self._consecutive_failures = 0
            self._opened_at = None

    def record_failure(self) -> None:
        with self._lock:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self.failure_threshold:
                self._opened_at = time.monotonic()

    @property
    def state(self) -> str:
        with self._lock:
            if self._opened_at is None:
                return "CLOSED"
            if (time.monotonic() - self._opened_at) >= self.cooldown_seconds:
                return "HALF_OPEN"
            return "OPEN"


def build_idempotency_key(
    *,
    ndr_id: str,
    attempt_no: int,
    mutation_type: str,
    payload: dict[str, Any],
    revision: int = 1,
) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    h8 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:8]
    return f"ndr-{ndr_id}-a{attempt_no}-{mutation_type}-r{revision}-{h8}"


def _norm(val: Any) -> str:
    return str(val or "").strip().lower()


def _is_mutation_present_on_shipment(
    shipment: dict[str, Any] | None,
    mutation_type: str,
    payload: dict[str, Any],
) -> bool:
    """Exact-value read-back predicate after timeout/5xx (never matches status alone)."""
    if not isinstance(shipment, dict):
        return False

    timeline = shipment.get("timeline") or []

    if mutation_type == "reattempt":
        want_date = _norm(payload.get("date") or payload.get("target_date"))
        want_slot = _norm(payload.get("slot"))
        if not want_date or not want_slot:
            return False
        nxt = shipment.get("next_attempt")
        if isinstance(nxt, dict):
            return _norm(nxt.get("date")) == want_date and _norm(nxt.get("slot")) == want_slot
        return False

    if mutation_type == "address_update":
        addr = shipment.get("address")
        if not isinstance(addr, dict):
            return False
        for field in ("line1", "landmark", "city", "pincode"):
            want = _norm(payload.get(field))
            if want and _norm(addr.get(field)) != want:
                return False
        return bool(payload.get("pincode") and _norm(addr.get("pincode")) == _norm(payload.get("pincode")))

    if mutation_type == "prepaid":
        want_mode = _norm(payload.get("mode") or "prepaid")
        actual_mode = _norm(shipment.get("payment_mode"))
        if want_mode == "prepaid":
            return actual_mode in {"prepaid", "prepaid_pending"}
        return actual_mode == want_mode

    if mutation_type == "rto":
        actual_status = _norm(shipment.get("status"))
        if "rto" not in actual_status:
            return False
        want_reason = _norm(payload.get("reason"))
        if want_reason and timeline:
            return any(
                "rto" in _norm(ev.get("event")) and want_reason in _norm(ev.get("detail") or ev.get("reason") or "")
                for ev in timeline
                if isinstance(ev, dict)
            )
        return True

    if mutation_type == "opt_out":
        return shipment.get("opted_out") is True

    return False


class OutboxStore(Protocol):
    def save_outbox(self, entry: OutboxEntry) -> None: ...
    def get_outbox(self, idempotency_key: str) -> OutboxEntry | None: ...
    def list_pending_outbox(self) -> list[OutboxEntry]: ...


class TMSTransport(Protocol):
    async def fetch_ndr_page(
        self,
        page: int,
        page_size: int = 50,
        *,
        status: str | None = "open",
        awb: str | None = None,
    ) -> dict[str, Any]: ...
    async def get_shipment(self, awb: str) -> dict[str, Any]: ...
    async def check_pincode(self, pincode: str) -> dict[str, Any]: ...
    async def register_webhook(self, url: str) -> dict[str, Any]: ...
    async def create_sandbox_ndr(
        self,
        *,
        reason_code: str,
        language: str | None = None,
        customer_name: str = "Test Customer",
    ) -> dict[str, Any]: ...
    async def mutate(
        self,
        *,
        mutation_type: str,
        ndr_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
        awb: str | None = None,
    ) -> tuple[int, dict[str, Any]]: ...


class MockTMSTransport:
    """Offline mock transport matching live sandbox pagination (per_page/next_page),
    {awb} shipment state/timeline, pincode checks, Idempotency-Key dedup, and fault injection.
    """

    def __init__(
        self,
        *,
        seed_path: str | Path | None = None,
        unserviceable_pincodes: set[str] | None = None,
        inject_failures: dict[str, int] | None = None,
        inject_429s: dict[str, int] | None = None,
        inject_lost_responses: dict[str, int] | None = None,
        retry_after_seconds: float = 0.05,
    ) -> None:
        self._raw_records: list[dict[str, Any]] = []
        self._shipments: dict[str, dict[str, Any]] = {}
        if seed_path and Path(seed_path).exists():
            with Path(seed_path).open("r", encoding="utf-8") as fh:
                for line in fh:
                    s = line.strip()
                    if not s:
                        continue
                    try:
                        rec = json.loads(s)
                        self._raw_records.append(rec)
                        awb = str(rec.get("awb", ""))
                        if awb:
                            self._shipments[awb] = {
                                "awb": awb,
                                "ndr_id": rec.get("ndr_id"),
                                "status": "open",
                                "payment_mode": rec.get("payment_mode", "COD"),
                                "opted_out": False,
                                "address": dict(rec.get("address") or {}),
                                "timeline": [],
                            }
                    except json.JSONDecodeError:
                        continue

        self.unserviceable_pincodes = set(unserviceable_pincodes or {"999999", "000000"})
        self._inject_failures = dict(inject_failures or {})
        self._inject_429s = dict(inject_429s or {})
        # Applies mutation on server, THEN simulates lost response (504)!
        self._inject_lost_responses = dict(inject_lost_responses or {})
        self.retry_after_seconds = retry_after_seconds
        self._seen_keys: dict[str, tuple[int, dict[str, Any]]] = {}
        self.applied_mutations: list[dict[str, Any]] = []
        self.webhooks: list[str] = []
        self.total_mutate_calls = 0

    async def fetch_ndr_page(
        self,
        page: int,
        page_size: int = 50,
        *,
        status: str | None = "open",
        awb: str | None = None,
    ) -> dict[str, Any]:
        pool = self._raw_records
        if awb:
            pool = [r for r in pool if str(r.get("awb")) == str(awb)]
        start = max(0, (page - 1) * page_size)
        end = start + page_size
        items = pool[start:end]
        next_page = page + 1 if end < len(pool) else None
        return {
            "page": page,
            "per_page": page_size,
            "page_size": page_size,
            "total": len(pool),
            "next_page": next_page,
            "has_more": next_page is not None,
            "status": status,
            "items": items,
        }

    async def get_shipment(self, awb: str) -> dict[str, Any]:
        rec = self._shipments.get(str(awb))
        if rec is None:
            return {"awb": awb, "status": "unknown", "timeline": []}
        return json.loads(json.dumps(rec))

    async def check_pincode(self, pincode: str) -> dict[str, Any]:
        pin = str(pincode or "").strip()
        if len(pin) != 6 or not pin.isdigit() or pin.startswith("0"):
            return {"pincode": pin, "serviceable": False, "reason": "INVALID_FORMAT"}
        if pin in self.unserviceable_pincodes:
            return {"pincode": pin, "serviceable": False, "reason": "UNSERVICEABLE"}
        return {"pincode": pin, "serviceable": True}

    async def register_webhook(self, url: str) -> dict[str, Any]:
        self.webhooks.append(url)
        return {"ok": True, "url": url}

    async def create_sandbox_ndr(
        self,
        *,
        reason_code: str,
        language: str | None = None,
        customer_name: str = "Test Customer",
    ) -> dict[str, Any]:
        awb = f"DLVMOCK{len(self._raw_records) + 1:06d}"
        ndr_id = f"NDRMOCK{len(self._raw_records) + 1:05d}"
        rec = {
            "ndr_id": ndr_id,
            "awb": awb,
            "brand": "MockBrand",
            "reason_code": reason_code,
            "courier_remark": reason_code,
            "attempt_no": 1,
            "attempted_at": datetime.now(timezone.utc).isoformat(),
            "payment_mode": "COD",
            "cod_amount": 599,
            "customer": {"name": customer_name, "phone": "9000000001", "preferred_language": language},
            "address": {"line1": "1, Mock Street", "city": "Bengaluru", "pincode": "560038"},
            "items": [{"sku": "SKU001", "name": "Mock Item", "qty": 1}],
        }
        self._raw_records.append(rec)
        self._shipments[awb] = {
            "awb": awb,
            "ndr_id": ndr_id,
            "status": "open",
            "payment_mode": "COD",
            "opted_out": False,
            "address": dict(rec["address"]),
            "timeline": [],
        }
        return rec

    def _apply_to_shipment(self, target_awb: str, mutation_type: str, payload: dict[str, Any]) -> None:
        ship = self._shipments.setdefault(
            target_awb,
            {"awb": target_awb, "status": "open", "payment_mode": "COD", "opted_out": False, "address": {}, "next_attempt": None, "payment_link": None, "timeline": []},
        )
        detail = str(payload.get("reason") or payload.get("note") or "")
        event_name = {
            "reattempt": "REATTEMPT_SCHEDULED",
            "address_update": "ADDRESS_UPDATED",
            "prepaid": "PAYMENT_LINK_SENT",
            "rto": "RTO_CONFIRMED",
            "opt_out": "CUSTOMER_OPTED_OUT",
        }.get(mutation_type, mutation_type.upper())
        ship["timeline"].append({"event": event_name, "detail": detail, "ts": datetime.now(timezone.utc).isoformat()})
        if mutation_type == "reattempt":
            ship["status"] = "REATTEMPT_SCHEDULED"
            ship["next_attempt"] = {"date": payload.get("date") or payload.get("target_date"), "slot": payload.get("slot")}
        elif mutation_type == "address_update":
            ship["address"] = dict(payload)
        elif mutation_type == "prepaid":
            ship["payment_mode"] = "PREPAID_PENDING"
            ship["payment_link"] = f"https://pay.dellivery.example/{target_awb}"
        elif mutation_type == "rto":
            ship["status"] = "RTO_CONFIRMED"
            ship["next_attempt"] = None
        elif mutation_type == "opt_out":
            ship["opted_out"] = True

    async def mutate(
        self,
        *,
        mutation_type: str,
        ndr_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
        awb: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        self.total_mutate_calls += 1
        target_awb = awb or ndr_id

        for key in (mutation_type, "*"):
            remaining_429 = self._inject_429s.get(key, 0)
            if remaining_429 > 0:
                self._inject_429s[key] = remaining_429 - 1
                return 429, {
                    "error": "RATE_LIMITED",
                    "retry_after_seconds": self.retry_after_seconds,
                    "headers": {"Retry-After": str(self.retry_after_seconds)},
                }

        for key in (mutation_type, "*"):
            remaining = self._inject_failures.get(key, 0)
            if remaining > 0:
                self._inject_failures[key] = remaining - 1
                return 500, {"error": "SIMULATED_TMS_500"}

        if idempotency_key in self._seen_keys:
            code, resp = self._seen_keys[idempotency_key]
            return code, {**resp, "deduplicated": True}

        # Apply mutation to server state
        self._apply_to_shipment(target_awb, mutation_type, payload)
        body = {
            "ok": True,
            "awb": target_awb,
            "ndr_id": ndr_id,
            "mutation_type": mutation_type,
            "idempotency_key": idempotency_key,
            "deduplicated": False,
        }
        ship_after = self._shipments.get(target_awb) or {}
        if mutation_type == "prepaid":
            body["payment_mode"] = "PREPAID_PENDING"
            body["payment_link"] = ship_after.get("payment_link")
        elif mutation_type == "reattempt":
            body["status"] = ship_after.get("status")
            body["next_attempt"] = ship_after.get("next_attempt")
        elif mutation_type == "rto":
            body["status"] = ship_after.get("status")
        elif mutation_type == "opt_out":
            body["opted_out"] = ship_after.get("opted_out")
        self._seen_keys[idempotency_key] = (200, body)
        self.applied_mutations.append(
            {
                "awb": target_awb,
                "ndr_id": ndr_id,
                "mutation_type": mutation_type,
                "idempotency_key": idempotency_key,
                "payload": dict(payload),
            }
        )

        # Simulate lost response AFTER server actually persisted the write!
        for key in (mutation_type, "*"):
            lost = self._inject_lost_responses.get(key, 0)
            if lost > 0:
                self._inject_lost_responses[key] = lost - 1
                raise TimeoutError("SIMULATED_LOST_RESPONSE_AFTER_WRITE")

        return 200, body


class ConfigurableHTTPTMSTransport:
    """Live HTTP transport matching the Dellivery TMS sandbox OpenAPI contract."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        paths: dict[str, str] | None = None,
        timeout_seconds: float = 8.0,
    ) -> None:
        if httpx is None:
            raise RuntimeError("httpx is required for live HTTP TMS transport")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        merged = dict(DEFAULT_TMS_PATHS)
        if paths:
            for k, v in paths.items():
                if v and v.strip():
                    merged[k] = v.strip()
        self.paths = merged

    def _require_path(self, key: str) -> str:
        path = self.paths.get(key, "").strip()
        if not path:
            raise NotImplementedError(f"TMS path for '{key}' is not configured.")
        return path

    def _headers(self, idempotency_key: str | None = None) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        if idempotency_key:
            h["Idempotency-Key"] = idempotency_key
        return h

    async def fetch_ndr_page(
        self,
        page: int,
        page_size: int = 50,
        *,
        status: str | None = "open",
        awb: str | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{self._require_path('ndr_feed')}"
        params: dict[str, Any] = {"page": page, "per_page": page_size}
        if status:
            params["status"] = status
        if awb:
            params["awb"] = awb
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.get(url, params=params, headers=self._headers())
            resp.raise_for_status()
            return resp.json()

    async def get_shipment(self, awb: str) -> dict[str, Any]:
        tpl = self._require_path("shipment")
        url = f"{self.base_url}{tpl.format(awb=awb)}"
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.get(url, headers=self._headers())
            resp.raise_for_status()
            return resp.json()

    async def check_pincode(self, pincode: str) -> dict[str, Any]:
        tpl = self._require_path("pincode")
        url = f"{self.base_url}{tpl.format(pincode=pincode)}"
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.get(url, headers=self._headers())
            resp.raise_for_status()
            return resp.json()

    async def register_webhook(self, url: str) -> dict[str, Any]:
        endpoint = f"{self.base_url}{self._require_path('webhooks')}"
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.post(endpoint, json={"url": url}, headers=self._headers())
            resp.raise_for_status()
            return resp.json()

    async def create_sandbox_ndr(
        self,
        *,
        reason_code: str,
        language: str | None = None,
        customer_name: str = "Test Customer",
    ) -> dict[str, Any]:
        endpoint = f"{self.base_url}{self._require_path('sandbox_ndr')}"
        body: dict[str, Any] = {"reason_code": reason_code, "customer_name": customer_name}
        if language:
            body["language"] = language
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.post(endpoint, json=body, headers=self._headers())
            resp.raise_for_status()
            return resp.json()

    async def mutate(
        self,
        *,
        mutation_type: str,
        ndr_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
        awb: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        tpl = self._require_path(mutation_type)
        target_awb = awb or ndr_id
        url = f"{self.base_url}{tpl.format(awb=target_awb, ndr_id=ndr_id)}"
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.post(url, json=payload, headers=self._headers(idempotency_key))
            try:
                body = resp.json()
            except Exception:
                body = {"raw_status": resp.status_code}
            if resp.status_code == 429:
                ra_hdr = resp.headers.get("Retry-After")
                if ra_hdr:
                    try:
                        body["retry_after_seconds"] = max(0.0, float(ra_hdr))
                    except ValueError:
                        body["retry_after_seconds"] = 1.0
            return resp.status_code, body


class TMSClient:
    def __init__(
        self,
        *,
        transport: TMSTransport | None = None,
        rate_limiter: TokenBucketRateLimiter | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        outbox_store: OutboxStore | None = None,
        outbox_cipher: OutboxCipher | None = None,
        max_retries: int = 4,
        base_backoff_seconds: float = 0.05,
        seed_path: str | Path | None = None,
    ) -> None:
        if transport is not None:
            self.transport: TMSTransport = transport
        elif os.getenv("TMS_BASE_URL") and os.getenv("TMS_API_KEY"):
            self.transport = ConfigurableHTTPTMSTransport(
                base_url=os.environ["TMS_BASE_URL"],
                api_key=os.environ["TMS_API_KEY"],
            )
        else:
            self.transport = MockTMSTransport(seed_path=seed_path)

        self.rate_limiter = rate_limiter or TokenBucketRateLimiter(
            requests_per_minute=28.0,
            redis_url=os.getenv("REDIS_URL"),
        )
        self.circuit_breaker = circuit_breaker or CircuitBreaker()
        self.outbox_store = outbox_store
        self.outbox_cipher = outbox_cipher or OutboxCipher()
        self.max_retries = max_retries
        self.base_backoff_seconds = base_backoff_seconds
        self.outbox: dict[str, OutboxEntry] = {}
        self._pincode_cache: dict[str, dict[str, Any]] = {}
        self.rate_limit_429_retries = 0
        self.read_back_verifications = 0

    def _persist_outbox(self, entry: OutboxEntry) -> None:
        self.outbox[entry.idempotency_key] = entry
        if self.outbox_store is not None:
            self.outbox_store.save_outbox(entry)

    async def fetch_ndr_page(
        self,
        page: int,
        page_size: int = 50,
        *,
        status: str | None = "open",
        awb: str | None = None,
    ) -> dict[str, Any]:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            if not self.circuit_breaker.allow_request():
                raise RuntimeError("TMS circuit breaker OPEN")
            acquired = await self.rate_limiter.acquire(PriorityLane.P3_POLL_BACKFILL, timeout=5.0)
            if not acquired:
                raise RuntimeError("Rate limit timeout on P3_POLL_BACKFILL")
            try:
                data = await self.transport.fetch_ndr_page(page=page, page_size=page_size, status=status, awb=awb)
                self.circuit_breaker.record_success()
                return data
            except Exception as exc:
                last_exc = exc
                self.circuit_breaker.record_failure()
                if attempt < self.max_retries:
                    cap = min(2.0, self.base_backoff_seconds * (2**attempt))
                    await asyncio.sleep(random.uniform(0.0, cap))
        assert last_exc is not None
        raise last_exc

    async def get_shipment(self, awb: str, *, lane: PriorityLane = PriorityLane.P1_ACTIVE_REPLY) -> dict[str, Any]:
        acquired = await self.rate_limiter.acquire(lane, timeout=5.0)
        if not acquired:
            raise RuntimeError("Rate limit timeout on get_shipment")
        return await self.transport.get_shipment(awb)

    async def check_pincode(self, pincode: str) -> dict[str, Any]:
        pin = str(pincode or "").strip()
        if pin in self._pincode_cache:
            return self._pincode_cache[pin]
        for attempt in range(self.max_retries + 1):
            if not self.circuit_breaker.allow_request():
                return {"pincode": pin, "serviceable": False, "reason": "CIRCUIT_OPEN"}
            acquired = await self.rate_limiter.acquire(PriorityLane.P1_ACTIVE_REPLY, timeout=5.0)
            if not acquired:
                return {"pincode": pin, "serviceable": False, "reason": "RATE_LIMITED"}
            try:
                res = await self.transport.check_pincode(pin)
                self.circuit_breaker.record_success()
                self._pincode_cache[pin] = res
                return res
            except Exception:
                self.circuit_breaker.record_failure()
                if attempt < self.max_retries:
                    cap = min(2.0, self.base_backoff_seconds * (2**attempt))
                    await asyncio.sleep(random.uniform(0.0, cap))
        return {"pincode": pin, "serviceable": False, "reason": "TMS_ERROR"}

    async def register_webhook(self, url: str) -> dict[str, Any]:
        acquired = await self.rate_limiter.acquire(PriorityLane.P0_OPT_OUT_SLA, timeout=5.0)
        if not acquired:
            raise RuntimeError("Rate limit timeout on register_webhook")
        return await self.transport.register_webhook(url)

    async def create_sandbox_ndr(
        self,
        *,
        reason_code: str,
        language: str | None = None,
        customer_name: str = "Test Customer",
    ) -> dict[str, Any]:
        acquired = await self.rate_limiter.acquire(PriorityLane.P1_ACTIVE_REPLY, timeout=5.0)
        if not acquired:
            raise RuntimeError("Rate limit timeout on create_sandbox_ndr")
        return await self.transport.create_sandbox_ndr(
            reason_code=reason_code,
            language=language,
            customer_name=customer_name,
        )

    async def execute_mutation(
        self,
        *,
        ndr_id: str,
        attempt_no: int,
        mutation_type: str,
        payload: dict[str, Any],
        awb: str | None = None,
        lane: PriorityLane = PriorityLane.P1_ACTIVE_REPLY,
        revision: int = 1,
        audit_payload: dict[str, Any] | None = None,
        verify_after_write: bool = False,
        existing_entry: OutboxEntry | None = None,
    ) -> OutboxEntry:
        """Persist intended write (with encrypted wire payload) in outbox BEFORE sending.
        After timeout or 5xx, read shipment and compare EXACT values before retrying.
        """
        target_awb = awb or ndr_id
        idem_key = (
            existing_entry.idempotency_key
            if existing_entry is not None
            else build_idempotency_key(
                ndr_id=ndr_id,
                attempt_no=attempt_no,
                mutation_type=mutation_type,
                payload=payload,
                revision=revision,
            )
        )
        stored_existing = existing_entry or self.outbox.get(idem_key) or (
            self.outbox_store.get_outbox(idem_key) if self.outbox_store is not None else None
        )
        if stored_existing and stored_existing.status in {"SUCCEEDED", "DEDUPED", "VERIFIED_AFTER_READ"}:
            self.outbox[idem_key] = stored_existing
            return stored_existing

        safe_outbox_payload = dict(audit_payload if audit_payload is not None else payload)
        encrypted_wire = self.outbox_cipher.encrypt_payload(payload)
        entry = stored_existing or OutboxEntry(
            idempotency_key=idem_key,
            ndr_id=ndr_id,
            attempt_no=attempt_no,
            mutation_type=mutation_type,
            payload=safe_outbox_payload,
            lane=lane,
            awb=target_awb,
            wire_payload_encrypted=encrypted_wire,
            status="PENDING",
        )
        if not entry.awb:
            entry.awb = target_awb
        if not entry.wire_payload_encrypted:
            entry.wire_payload_encrypted = encrypted_wire
        # ALWAYS persist BEFORE first network send!
        self._persist_outbox(entry)

        # If resuming a previously attempted PENDING entry after restart, read shipment FIRST!
        if entry.attempts > 0:
            try:
                shipment = await self.get_shipment(target_awb, lane=PriorityLane.P0_OPT_OUT_SLA)
                self.read_back_verifications += 1
                if _is_mutation_present_on_shipment(shipment, mutation_type, payload):
                    entry.status = "VERIFIED_AFTER_READ"
                    entry.last_error = None
                    entry.response = {"verified_via_read": True, "awb": target_awb}
                    entry.updated_at = datetime.now(timezone.utc).isoformat()
                    self._persist_outbox(entry)
                    return entry
            except Exception:
                pass

        for attempt in range(self.max_retries + 1):
            if not self.circuit_breaker.allow_request() and lane != PriorityLane.P0_OPT_OUT_SLA:
                entry.status = "DEAD_LETTER"
                entry.last_error = "CIRCUIT_OPEN"
                entry.updated_at = datetime.now(timezone.utc).isoformat()
                self._persist_outbox(entry)
                return entry

            acquired = await self.rate_limiter.acquire(lane, timeout=5.0)
            if not acquired:
                entry.last_error = "RATE_LIMITED"
                self._persist_outbox(entry)
                continue

            entry.attempts += 1
            self._persist_outbox(entry)

            timed_out_or_5xx = False
            try:
                status_code, body = await self.transport.mutate(
                    mutation_type=mutation_type,
                    ndr_id=ndr_id,
                    payload=payload,
                    idempotency_key=idem_key,
                    awb=target_awb,
                )
                if status_code >= 500:
                    timed_out_or_5xx = True
            except Exception as exc:
                self.circuit_breaker.record_failure()
                entry.last_error = str(exc)
                status_code, body = 504, {"error": str(exc)}
                timed_out_or_5xx = True

            entry.last_status_code = status_code
            entry.response = body
            entry.updated_at = datetime.now(timezone.utc).isoformat()

            if 200 <= status_code < 300:
                self.circuit_breaker.record_success()
                if verify_after_write:
                    try:
                        shipment = await self.get_shipment(target_awb, lane=PriorityLane.P0_OPT_OUT_SLA)
                        self.read_back_verifications += 1
                        entry.response = {
                            **body,
                            "read_back_verified": _is_mutation_present_on_shipment(shipment, mutation_type, payload),
                        }
                    except Exception:
                        entry.response = {**body, "read_back_verified": False}
                entry.status = "DEDUPED" if body.get("deduplicated") else "SUCCEEDED"
                self._persist_outbox(entry)
                return entry

            if status_code in {400, 401, 403, 404, 422}:
                entry.status = "DEAD_LETTER"
                entry.last_error = f"NON_RETRYABLE_{status_code}"
                self._persist_outbox(entry)
                return entry

            if status_code == 429:
                self.rate_limit_429_retries += 1
                ra_raw = body.get("retry_after_seconds")
                if ra_raw is None:
                    ra_raw = (body.get("headers") or {}).get("Retry-After", 0.5)
                try:
                    delay = max(0.0, min(5.0, float(ra_raw)))
                except (TypeError, ValueError):
                    delay = 0.5
                entry.last_error = f"HTTP_429_RETRY_AFTER_{delay:.2f}s"
                self._persist_outbox(entry)
                if attempt < self.max_retries:
                    await asyncio.sleep(delay + random.uniform(0.0, min(0.05, delay * 0.25)))
                continue

            # Timeout or 5xx: READ SHIPMENT FIRST and compare exact values; retry ONLY if absent!
            if timed_out_or_5xx:
                self.circuit_breaker.record_failure()
                try:
                    shipment = await self.get_shipment(target_awb, lane=PriorityLane.P0_OPT_OUT_SLA)
                    self.read_back_verifications += 1
                    if _is_mutation_present_on_shipment(shipment, mutation_type, payload):
                        self.circuit_breaker.record_success()
                        entry.status = "VERIFIED_AFTER_READ"
                        entry.last_error = None
                        entry.response = {"verified_via_read": True, "awb": target_awb}
                        entry.updated_at = datetime.now(timezone.utc).isoformat()
                        self._persist_outbox(entry)
                        return entry
                except Exception:
                    pass

            entry.last_error = f"HTTP_{status_code}"
            self._persist_outbox(entry)
            if attempt < self.max_retries:
                cap = min(2.0, self.base_backoff_seconds * (2**attempt))
                await asyncio.sleep(random.uniform(0.0, cap))

        entry.status = "DEAD_LETTER"
        self._persist_outbox(entry)
        return entry

    async def drain_pending_outbox(self) -> list[OutboxEntry]:
        """Resume all PENDING outbox rows after restart by decrypting wire_payload_encrypted."""
        if self.outbox_store is None:
            return []
        pending = self.outbox_store.list_pending_outbox()
        results: list[OutboxEntry] = []
        for entry in pending:
            if not entry.wire_payload_encrypted:
                entry.status = "DEAD_LETTER"
                entry.last_error = "MISSING_ENCRYPTED_WIRE_PAYLOAD"
                self._persist_outbox(entry)
                results.append(entry)
                continue
            wire_payload = self.outbox_cipher.decrypt_payload(entry.wire_payload_encrypted)
            res = await self.execute_mutation(
                ndr_id=entry.ndr_id,
                attempt_no=entry.attempt_no,
                mutation_type=entry.mutation_type,
                payload=wire_payload,
                awb=entry.awb or entry.ndr_id,
                lane=entry.lane,
                existing_entry=entry,
            )
            results.append(res)
        return results
