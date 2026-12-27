"""Circuit breaker, deterministic Idempotency-Key outbox, Mock & configurable HTTP
transports, and rate-limited TMSClient.

No unverified live TMS REST paths are hardcoded. Live endpoints come strictly from
environment variables (TMS_BASE_URL, TMS_API_KEY, TMS_PATH_*).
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

from backend.domain.models import OutboxEntry, PriorityLane
from backend.integrations.rate_limiter import TokenBucketRateLimiter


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


class TMSTransport(Protocol):
    async def fetch_ndr_page(self, page: int, page_size: int = 50) -> dict[str, Any]: ...
    async def check_pincode(self, pincode: str) -> dict[str, Any]: ...
    async def mutate(
        self,
        *,
        mutation_type: str,
        ndr_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> tuple[int, dict[str, Any]]: ...


class MockTMSTransport:
    """Offline mock transport implementing 50/page pagination, pincode checks,
    server-side Idempotency-Key dedup, and transient 500 fault injection.
    """

    def __init__(
        self,
        *,
        seed_path: str | Path | None = None,
        unserviceable_pincodes: set[str] | None = None,
        inject_failures: dict[str, int] | None = None,
        inject_429s: dict[str, int] | None = None,
        retry_after_seconds: float = 0.05,
    ) -> None:
        self._raw_records: list[dict[str, Any]] = []
        if seed_path and Path(seed_path).exists():
            with Path(seed_path).open("r", encoding="utf-8") as fh:
                for line in fh:
                    s = line.strip()
                    if not s:
                        continue
                    try:
                        self._raw_records.append(json.loads(s))
                    except json.JSONDecodeError:
                        continue

        self.unserviceable_pincodes = set(unserviceable_pincodes or {"999999", "000000"})
        self._inject_failures = dict(inject_failures or {})
        self._inject_429s = dict(inject_429s or {})
        self.retry_after_seconds = retry_after_seconds
        self._seen_keys: dict[str, tuple[int, dict[str, Any]]] = {}
        self.applied_mutations: list[dict[str, Any]] = []
        self.total_mutate_calls = 0

    async def fetch_ndr_page(self, page: int, page_size: int = 50) -> dict[str, Any]:
        start = max(0, (page - 1) * page_size)
        end = start + page_size
        return {
            "page": page,
            "page_size": page_size,
            "total": len(self._raw_records),
            "has_more": end < len(self._raw_records),
            "items": self._raw_records[start:end],
        }

    async def check_pincode(self, pincode: str) -> dict[str, Any]:
        pin = str(pincode or "").strip()
        if len(pin) != 6 or not pin.isdigit() or pin.startswith("0"):
            return {"pincode": pin, "serviceable": False, "reason": "INVALID_FORMAT"}
        if pin in self.unserviceable_pincodes:
            return {"pincode": pin, "serviceable": False, "reason": "UNSERVICEABLE"}
        return {"pincode": pin, "serviceable": True}

    async def mutate(
        self,
        *,
        mutation_type: str,
        ndr_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> tuple[int, dict[str, Any]]:
        self.total_mutate_calls += 1
        # Optional HTTP 429 rate-limit fault injection with Retry-After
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

        body = {
            "ok": True,
            "ndr_id": ndr_id,
            "mutation_type": mutation_type,
            "idempotency_key": idempotency_key,
            "deduplicated": False,
        }
        self._seen_keys[idempotency_key] = (200, body)
        self.applied_mutations.append(
            {
                "ndr_id": ndr_id,
                "mutation_type": mutation_type,
                "idempotency_key": idempotency_key,
                "payload": dict(payload),
            }
        )
        return 200, body


class ConfigurableHTTPTMSTransport:
    """HTTP transport configured strictly via env vars (no fabricated REST paths)."""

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
        self.paths = paths or {
            "ndr_feed": os.getenv("TMS_PATH_NDR_FEED", ""),
            "pincode": os.getenv("TMS_PATH_PINCODE", ""),
            "reattempt": os.getenv("TMS_PATH_REATTEMPT", ""),
            "address_update": os.getenv("TMS_PATH_ADDRESS_UPDATE", ""),
            "prepaid": os.getenv("TMS_PATH_PREPAID", ""),
            "rto": os.getenv("TMS_PATH_RTO", ""),
            "opt_out": os.getenv("TMS_PATH_OPT_OUT", ""),
        }

    def _require_path(self, key: str) -> str:
        path = self.paths.get(key, "").strip()
        if not path:
            raise NotImplementedError(
                f"TMS path env var TMS_PATH_{key.upper()} is not configured. "
                "Verify live paths from sandbox OpenAPI docs or use MockTMSTransport."
            )
        return path

    def _headers(self, idempotency_key: str | None = None) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        if idempotency_key:
            h["Idempotency-Key"] = idempotency_key
        return h

    async def fetch_ndr_page(self, page: int, page_size: int = 50) -> dict[str, Any]:
        url = f"{self.base_url}{self._require_path('ndr_feed')}"
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.get(url, params={"page": page, "page_size": page_size}, headers=self._headers())
            resp.raise_for_status()
            return resp.json()

    async def check_pincode(self, pincode: str) -> dict[str, Any]:
        tpl = self._require_path("pincode")
        url = f"{self.base_url}{tpl.format(pincode=pincode)}"
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.get(url, headers=self._headers())
            resp.raise_for_status()
            return resp.json()

    async def mutate(
        self,
        *,
        mutation_type: str,
        ndr_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> tuple[int, dict[str, Any]]:
        tpl = self._require_path(mutation_type)
        url = f"{self.base_url}{tpl.format(ndr_id=ndr_id)}"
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
        self.max_retries = max_retries
        self.base_backoff_seconds = base_backoff_seconds
        self.outbox: dict[str, OutboxEntry] = {}
        self._pincode_cache: dict[str, dict[str, Any]] = {}
        self.rate_limit_429_retries = 0

    async def fetch_ndr_page(self, page: int, page_size: int = 50) -> dict[str, Any]:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            if not self.circuit_breaker.allow_request():
                raise RuntimeError("TMS circuit breaker OPEN")
            acquired = await self.rate_limiter.acquire(PriorityLane.P3_POLL_BACKFILL, timeout=5.0)
            if not acquired:
                raise RuntimeError("Rate limit timeout on P3_POLL_BACKFILL")
            try:
                data = await self.transport.fetch_ndr_page(page=page, page_size=page_size)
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

    async def execute_mutation(
        self,
        *,
        ndr_id: str,
        attempt_no: int,
        mutation_type: str,
        payload: dict[str, Any],
        lane: PriorityLane = PriorityLane.P1_ACTIVE_REPLY,
        revision: int = 1,
    ) -> OutboxEntry:
        idem_key = build_idempotency_key(
            ndr_id=ndr_id,
            attempt_no=attempt_no,
            mutation_type=mutation_type,
            payload=payload,
            revision=revision,
        )
        existing = self.outbox.get(idem_key)
        if existing and existing.status in {"SUCCEEDED", "DEDUPED"}:
            return existing

        entry = existing or OutboxEntry(
            idempotency_key=idem_key,
            ndr_id=ndr_id,
            attempt_no=attempt_no,
            mutation_type=mutation_type,
            payload=dict(payload),
            lane=lane,
        )
        self.outbox[idem_key] = entry

        for attempt in range(self.max_retries + 1):
            if not self.circuit_breaker.allow_request() and lane != PriorityLane.P0_OPT_OUT_SLA:
                entry.status = "DEAD_LETTER"
                entry.last_error = "CIRCUIT_OPEN"
                entry.updated_at = datetime.now(timezone.utc).isoformat()
                return entry

            acquired = await self.rate_limiter.acquire(lane, timeout=5.0)
            if not acquired:
                entry.last_error = "RATE_LIMITED"
                continue

            entry.attempts += 1
            try:
                status_code, body = await self.transport.mutate(
                    mutation_type=mutation_type,
                    ndr_id=ndr_id,
                    payload=payload,
                    idempotency_key=idem_key,
                )
            except Exception as exc:
                self.circuit_breaker.record_failure()
                entry.last_error = str(exc)
                status_code, body = 503, {"error": str(exc)}

            entry.last_status_code = status_code
            entry.response = body
            entry.updated_at = datetime.now(timezone.utc).isoformat()

            if 200 <= status_code < 300:
                self.circuit_breaker.record_success()
                entry.status = "DEDUPED" if body.get("deduplicated") else "SUCCEEDED"
                return entry

            if status_code in {400, 401, 403, 404, 422}:
                entry.status = "DEAD_LETTER"
                entry.last_error = f"NON_RETRYABLE_{status_code}"
                return entry

            if status_code == 429:
                # Respect Retry-After WITHOUT tripping the 5xx circuit breaker!
                self.rate_limit_429_retries += 1
                ra_raw = body.get("retry_after_seconds")
                if ra_raw is None:
                    ra_raw = (body.get("headers") or {}).get("Retry-After", 0.5)
                try:
                    delay = max(0.0, min(5.0, float(ra_raw)))
                except (TypeError, ValueError):
                    delay = 0.5
                entry.last_error = f"HTTP_429_RETRY_AFTER_{delay:.2f}s"
                if attempt < self.max_retries:
                    await asyncio.sleep(delay + random.uniform(0.0, min(0.05, delay * 0.25)))
                continue

            self.circuit_breaker.record_failure()
            entry.last_error = f"HTTP_{status_code}"
            if attempt < self.max_retries:
                cap = min(2.0, self.base_backoff_seconds * (2**attempt))
                await asyncio.sleep(random.uniform(0.0, cap))

        entry.status = "DEAD_LETTER"
        return entry
