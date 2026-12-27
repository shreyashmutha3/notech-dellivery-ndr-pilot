"""Zero-PII structured telemetry emitter and unit-economics aggregator."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from backend.core.pii_vault import PIIVault

FORBIDDEN_TELEMETRY_KEYS = frozenset(
    {"phone", "mobile", "address", "line1", "raw_address", "email", "pincode"}
)


@dataclass
class TelemetryEvent:
    event: str
    ndr_id: str
    rescued: bool
    cost_inr: float
    resolution_seconds: float
    meta: dict[str, Any] = field(default_factory=dict)
    ts_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "event": self.event,
            "ndr_id": self.ndr_id,
            "rescued": self.rescued,
            "cost_inr": round(self.cost_inr, 4),
            "resolution_seconds": round(self.resolution_seconds, 2),
            "ts_utc": self.ts_utc,
            **self.meta,
        }


class TelemetryEmitter:
    """Thread-safe zero-PII telemetry store tracking rescue KPIs and <= INR 10 target."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.events: list[TelemetryEvent] = []

    def emit(
        self,
        *,
        event: str,
        ndr_id: str,
        rescued: bool,
        cost_inr: float,
        resolution_seconds: float,
        meta: dict[str, Any] | None = None,
    ) -> TelemetryEvent:
        safe_meta: dict[str, Any] = {}
        for k, v in (meta or {}).items():
            if k.lower() in FORBIDDEN_TELEMETRY_KEYS:
                continue
            if isinstance(v, str) and PIIVault.contains_raw_phone(v):
                v = PIIVault.scrub_free_text(v)
            safe_meta[k] = v

        te = TelemetryEvent(
            event=event,
            ndr_id=ndr_id,
            rescued=rescued,
            cost_inr=cost_inr,
            resolution_seconds=resolution_seconds,
            meta=safe_meta,
        )
        with self._lock:
            self.events.append(te)
        return te

    def summary(self) -> dict[str, Any]:
        with self._lock:
            total = len(self.events)
            rescued = sum(1 for e in self.events if e.rescued)
            total_cost = sum(e.cost_inr for e in self.events)
            res_times = sorted(e.resolution_seconds for e in self.events if e.resolution_seconds > 0)
            sla_flags = [bool(e.meta["sla_met"]) for e in self.events if "sla_met" in e.meta]
            reattempt_flags = [
                bool(e.meta["reattempt_delivered"])
                for e in self.events
                if "reattempt_delivered" in e.meta
            ]
            pii_leaks = sum(
                1 for e in self.events if PIIVault.contains_raw_phone(json.dumps(e.to_dict()))
            )
        median_sec = res_times[len(res_times) // 2] if res_times else 0.0
        cost_per_rescued = (total_cost / rescued) if rescued else 0.0
        finance_review_required = bool(rescued and cost_per_rescued > 10.0)
        sla_pct = round((sum(sla_flags) / len(sla_flags)) * 100.0, 2) if sla_flags else None
        reattempt_pct = (
            round((sum(reattempt_flags) / len(reattempt_flags)) * 100.0, 2)
            if reattempt_flags
            else None
        )
        return {
            "total_events": total,
            "rescued_count": rescued,
            "total_cost_inr": round(total_cost, 2),
            "cost_per_rescued_inr": round(cost_per_rescued, 2),
            "under_10_inr_target": cost_per_rescued <= 10.0 if rescued else True,
            "finance_review_required": finance_review_required,
            "rto_baseline_pct": 31.0,
            "rto_target_pct": 24.0,
            "reattempt_success_rate_pct": reattempt_pct,
            "reattempt_success_target_pct": 70.0,
            "sla_compliance_pct": sla_pct,
            "estimated_rto_savings_inr_range": [rescued * 150, rescued * 200],
            "median_resolution_seconds": round(median_sec, 2),
            "pii_leak_count": pii_leaks,
        }
