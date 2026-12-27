"""Async HTTP client for local Ollama with strict JSON mode, low token budget,
hard 400ms timeout, graceful None fallback, and defense-in-depth PII assertions.
"""

from __future__ import annotations

import json
import os
from typing import Any

import httpx

from backend.core.pii_vault import PIIVault


def _as_bool(val: str | None, default: bool = False) -> bool:
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


class OllamaClient:
    """Zero-PII local Ollama client (disabled by default: AI_ORCHESTRATOR_ENABLED=false)."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        enabled: bool | None = None,
        keep_alive: str | None = None,
        num_predict: int | None = None,
        timeout_ms: int | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = (base_url or os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")).rstrip("/")
        self.model = model or os.getenv("OLLAMA_MODEL", "qwen2.5:3b")
        self.enabled = _as_bool(os.getenv("AI_ORCHESTRATOR_ENABLED"), default=False) if enabled is None else enabled
        self.keep_alive = keep_alive or os.getenv("OLLAMA_KEEP_ALIVE", "10m")
        self.num_predict = int(num_predict if num_predict is not None else os.getenv("OLLAMA_NUM_PREDICT", "96"))
        self.timeout_ms = int(timeout_ms if timeout_ms is not None else os.getenv("OLLAMA_TIMEOUT_MS", "400"))
        self._transport = transport

    @staticmethod
    def _sanitize_prompt_text(text: str) -> str:
        """Defense-in-depth scrub (phone, email, street address, 6-digit pincode) before LLM."""
        scrubbed = PIIVault.scrub_free_text(
            text,
            redact_addresses=True,
            redact_pincodes=True,
        )
        if PIIVault.contains_raw_phone(scrubbed):
            raise ValueError("Refusing to send raw phone number to LLM")
        return scrubbed

    async def extract_intent_json(
        self,
        *,
        tokenized_message: str,
        reason_code: str,
        effective_language: str,
        valid_dates_ist: list[str],
    ) -> dict[str, Any] | None:
        """Return structured JSON intent dict or None when disabled, unreachable, or timed out."""
        if not self.enabled:
            return None

        safe_msg = self._sanitize_prompt_text(tokenized_message)
        system_prompt = (
            "Classify the customer delivery reply into strict JSON ONLY with keys: "
            "action (one of reattempt, address_update, prepaid, rto, clarify), "
            "confidence (0.0-1.0), target_date (YYYY-MM-DD or null), "
            "slot (morning|afternoon|evening|null), pincode (string or null), "
            "language (en|hinglish|hi|ta). Never invent discounts or refunds."
        )
        user_prompt = json.dumps(
            {
                "reason_code": reason_code,
                "language_hint": effective_language,
                "valid_dates_ist": valid_dates_ist,
                "customer_text_tokenized": safe_msg,
            },
            ensure_ascii=False,
        )
        # Final payload-level PII assertion
        if PIIVault.contains_raw_phone(user_prompt):
            return None

        payload = {
            "model": self.model,
            "stream": False,
            "format": "json",
            "keep_alive": self.keep_alive,
            "options": {
                "num_predict": self.num_predict,
                "temperature": 0.0,
            },
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        timeout_sec = max(0.05, self.timeout_ms / 1000.0)
        try:
            async with httpx.AsyncClient(timeout=timeout_sec, transport=self._transport) as client:
                resp = await client.post(f"{self.base_url}/api/chat", json=payload)
                if resp.status_code != 200:
                    return None
                data = resp.json()
                raw_content = (data.get("message") or {}).get("content", "")
                if not raw_content:
                    return None
                parsed = json.loads(raw_content)
                return parsed if isinstance(parsed, dict) else None
        except (httpx.HTTPError, json.JSONDecodeError, ValueError, KeyError, TimeoutError):
            return None
