"""Environment-driven settings for the Dellivery NDR Rescue Pilot."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    tms_base_url: str = ""
    tms_api_key: str = ""
    tms_timeout_seconds: float = 8.0
    tms_rate_cap_rpm: float = 28.0
    tms_rate_burst: float = 5.0
    tms_max_retries: int = 4
    tms_base_backoff_seconds: float = 0.05
    tms_paths: dict[str, str] = field(default_factory=dict)

    redis_url: str | None = None
    database_url: str | None = None
    db_backend: str = "sqlite"  # postgres (when DATABASE_URL set) | sqlite (zero-Docker local default) | memory
    sqlite_db_path: Path = BASE_DIR / "data" / "ndr_pilot.db"
    enable_background_poller: bool = True
    poll_interval_seconds: float = 5.0
    poll_page_size: int = 50
    ndr_seed_path: Path = BASE_DIR / "ndr_events.jsonl"

    dnd_quiet_hours_enabled: bool = False
    dnd_start_hour_ist: int = 21
    dnd_end_hour_ist: int = 9

    ai_orchestrator_enabled: bool = False
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:3b"
    ollama_timeout_ms: int = 400
    ollama_num_predict: int = 96
    ollama_keep_alive: str = "10m"

    enable_eval_hooks: bool = False
    outbox_encryption_key: str = ""

    ops_auth_required: bool = True
    ops_username: str = "gurugram_ops"
    ops_password: str = ""
    ops_session_secret: str = ""

    static_desk_path: Path = BASE_DIR / "static" / "desk.html"
    frontend_dist_path: Path = BASE_DIR / "frontend" / "dist"
    cors_origins: tuple[str, ...] = (
        "https://notech-dellivery-ndr-pil.vercel.app",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    )

    @classmethod
    def from_env(
        cls,
        *,
        enable_background_poller: bool | None = None,
        seed_path: Path | None = None,
    ) -> Settings:
        paths = {
            "ndr_feed": os.getenv("TMS_PATH_NDR_FEED", "/v1/ndr").strip() or "/v1/ndr",
            "shipment": os.getenv("TMS_PATH_SHIPMENT", "/v1/shipments/{awb}").strip() or "/v1/shipments/{awb}",
            "pincode": os.getenv("TMS_PATH_PINCODE", "/v1/pincodes/{pincode}").strip() or "/v1/pincodes/{pincode}",
            "reattempt": os.getenv("TMS_PATH_REATTEMPT", "/v1/shipments/{awb}/reattempt").strip() or "/v1/shipments/{awb}/reattempt",
            "address_update": os.getenv("TMS_PATH_ADDRESS_UPDATE", "/v1/shipments/{awb}/address").strip() or "/v1/shipments/{awb}/address",
            "prepaid": os.getenv("TMS_PATH_PREPAID", "/v1/shipments/{awb}/payment-mode").strip() or "/v1/shipments/{awb}/payment-mode",
            "rto": os.getenv("TMS_PATH_RTO", "/v1/shipments/{awb}/rto").strip() or "/v1/shipments/{awb}/rto",
            "opt_out": os.getenv("TMS_PATH_OPT_OUT", "/v1/shipments/{awb}/opt-out").strip() or "/v1/shipments/{awb}/opt-out",
            "webhooks": os.getenv("TMS_PATH_WEBHOOKS", "/v1/webhooks").strip() or "/v1/webhooks",
            "sandbox_ndr": os.getenv("TMS_PATH_SANDBOX_NDR", "/v1/sandbox/ndr").strip() or "/v1/sandbox/ndr",
            "sandbox_tenants": os.getenv("TMS_PATH_SANDBOX_TENANTS", "/v1/sandbox/tenants").strip() or "/v1/sandbox/tenants",
        }
        poller_flag = (
            enable_background_poller
            if enable_background_poller is not None
            else _as_bool(os.getenv("ENABLE_BACKGROUND_POLLER"), default=True)
        )
        seed = seed_path or Path(os.getenv("NDR_SEED_PATH", str(BASE_DIR / "ndr_events.jsonl")))
        database_url = os.getenv("DATABASE_URL", "").strip() or None
        raw_db_backend = os.getenv("DB_BACKEND", "").strip().lower()
        if raw_db_backend:
            db_backend = raw_db_backend
        elif database_url:
            db_backend = "postgres"
        else:
            db_backend = "sqlite"
        return cls(
            tms_base_url=os.getenv("TMS_BASE_URL", "").strip(),
            tms_api_key=os.getenv("TMS_API_KEY", "").strip(),
            tms_timeout_seconds=float(os.getenv("TMS_TIMEOUT_SECONDS", "8.0")),
            tms_rate_cap_rpm=min(30.0, float(os.getenv("TMS_RATE_CAP_RPM", "28.0"))),
            tms_rate_burst=float(os.getenv("TMS_RATE_BURST", "5.0")),
            tms_max_retries=int(os.getenv("TMS_MAX_RETRIES", "4")),
            tms_paths=paths,
            redis_url=(os.getenv("REDIS_URL", "").strip() or None),
            database_url=database_url,
            db_backend=db_backend,
            sqlite_db_path=Path(os.getenv("SQLITE_DB_PATH", str(BASE_DIR / "data" / "ndr_pilot.db"))),
            enable_background_poller=poller_flag,
            poll_interval_seconds=float(os.getenv("POLL_INTERVAL_SECONDS", "5.0")),
            poll_page_size=max(1, min(50, int(os.getenv("POLL_PAGE_SIZE", "50")))),
            ndr_seed_path=seed,
            dnd_quiet_hours_enabled=_as_bool(os.getenv("DND_QUIET_HOURS_ENABLED"), default=False),
            dnd_start_hour_ist=int(os.getenv("DND_START_HOUR_IST", "21")),
            dnd_end_hour_ist=int(os.getenv("DND_END_HOUR_IST", "9")),
            ai_orchestrator_enabled=_as_bool(os.getenv("AI_ORCHESTRATOR_ENABLED"), default=False),
            ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip(),
            ollama_model=os.getenv("OLLAMA_MODEL", "qwen2.5:3b").strip(),
            ollama_timeout_ms=int(os.getenv("OLLAMA_TIMEOUT_MS", "400")),
            ollama_num_predict=int(os.getenv("OLLAMA_NUM_PREDICT", "96")),
            ollama_keep_alive=os.getenv("OLLAMA_KEEP_ALIVE", "10m").strip(),
            enable_eval_hooks=_as_bool(os.getenv("ENABLE_EVAL_HOOKS"), default=False),
            outbox_encryption_key=os.getenv("OUTBOX_ENCRYPTION_KEY", "").strip(),
            ops_auth_required=_as_bool(os.getenv("OPS_AUTH_REQUIRED"), default=True),
            ops_username=os.getenv("OPS_USERNAME", "gurugram_ops").strip() or "gurugram_ops",
            ops_password=os.getenv("OPS_PASSWORD", ""),
            ops_session_secret=os.getenv("OPS_SESSION_SECRET", "").strip(),
            cors_origins=tuple(
                o.strip().rstrip("/")
                for o in os.getenv(
                    "CORS_ORIGINS",
                    "https://notech-dellivery-ndr-pil.vercel.app,http://localhost:5173,http://127.0.0.1:5173",
                ).split(",")
                if o.strip() and o.strip() != "*"
            ),
        )
