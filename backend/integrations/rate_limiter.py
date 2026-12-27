"""TokenBucketRateLimiter capped at 28 req/min (headroom under 30 req/min TMS limit)
with optional Redis Lua backend and seamless in-memory fallback.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

try:
    import redis  # type: ignore[import-not-found]
except ImportError:
    redis = None  # type: ignore[assignment]

from backend.domain.models import PriorityLane


class TokenBucketRateLimiter:
    def __init__(
        self,
        *,
        requests_per_minute: float = 28.0,
        burst: float = 5.0,
        redis_url: str | None = None,
        bucket_key: str = "dellivery:tms:ratelimit",
    ) -> None:
        if requests_per_minute > 30.0:
            raise ValueError("TMS API limit is 30 req/min; cap must be <= 30.0")
        self.rpm = requests_per_minute
        self.refill_per_sec = requests_per_minute / 60.0
        self.capacity = burst
        self._tokens = burst
        self._last_refill = time.monotonic()
        self._lock = threading.Lock()
        self._bucket_key = bucket_key
        self._redis_client: Any = None
        if redis_url and redis is not None:
            try:
                client = redis.from_url(redis_url, decode_responses=True)
                client.ping()
                self._redis_client = client
            except Exception:
                self._redis_client = None

        self._stats = {lane.name: 0 for lane in PriorityLane}

    @property
    def backend(self) -> str:
        return "redis" if self._redis_client is not None else "in_memory"

    def _refill_locked(self, now: float) -> None:
        elapsed = max(0.0, now - self._last_refill)
        self._tokens = min(self.capacity, self._tokens + elapsed * self.refill_per_sec)
        self._last_refill = now

    def try_acquire(self, lane: PriorityLane = PriorityLane.P1_ACTIVE_REPLY) -> bool:
        reserve = 0.0 if lane in (PriorityLane.P0_OPT_OUT_SLA, PriorityLane.P1_ACTIVE_REPLY) else 2.0
        if self._redis_client is not None:
            return self._try_acquire_redis(lane, reserve)
        with self._lock:
            self._refill_locked(time.monotonic())
            if self._tokens >= 1.0 + reserve:
                self._tokens -= 1.0
                self._stats[lane.name] += 1
                return True
            return False

    def _try_acquire_redis(self, lane: PriorityLane, reserve: float) -> bool:
        lua = """
        local key = KEYS[1]
        local cap = tonumber(ARGV[1])
        local rate = tonumber(ARGV[2])
        local now = tonumber(ARGV[3])
        local need = tonumber(ARGV[4])
        local data = redis.call('HMGET', key, 'tokens', 'ts')
        local tokens = tonumber(data[1]) or cap
        local ts = tonumber(data[2]) or now
        local elapsed = math.max(0, now - ts)
        tokens = math.min(cap, tokens + elapsed * rate)
        if tokens >= need then
            tokens = tokens - 1
            redis.call('HMSET', key, 'tokens', tokens, 'ts', now)
            redis.call('EXPIRE', key, 120)
            return 1
        end
        redis.call('HMSET', key, 'tokens', tokens, 'ts', now)
        redis.call('EXPIRE', key, 120)
        return 0
        """
        try:
            allowed = int(
                self._redis_client.eval(
                    lua,
                    1,
                    self._bucket_key,
                    str(self.capacity),
                    str(self.refill_per_sec),
                    str(time.time()),
                    str(1.0 + reserve),
                )
            )
            if allowed == 1:
                self._stats[lane.name] += 1
                return True
            return False
        except Exception:
            with self._lock:
                self._refill_locked(time.monotonic())
                if self._tokens >= 1.0 + reserve:
                    self._tokens -= 1.0
                    self._stats[lane.name] += 1
                    return True
                return False

    async def acquire(
        self,
        lane: PriorityLane = PriorityLane.P1_ACTIVE_REPLY,
        *,
        timeout: float = 15.0,
    ) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            if self.try_acquire(lane):
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.05)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            self._refill_locked(time.monotonic())
            return {
                "backend": self.backend,
                "cap_rpm": self.rpm,
                "available_tokens": round(self._tokens, 2),
                "capacity": self.capacity,
                "acquired_by_lane": dict(self._stats),
            }
