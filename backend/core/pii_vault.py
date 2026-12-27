"""PII Vault tokenizer/rehydrator and free-text phone/email scrubber.

Ensures raw customer phone numbers and full addresses NEVER reach LLM prompts,
application logs, DLQ payloads, or telemetry events.
Tokens use the explicit `<PII:PHONE_...>` and `<PII:ADDR_...>` format.
"""

from __future__ import annotations

import hashlib
import re
import threading
import uuid

PHONE_10_DIGIT_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?([6-9]\d{9})(?!\d)")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PINCODE_6_DIGIT_RE = re.compile(r"(?<!\d)[1-9]\d{5}(?!\d)")


class PIIVault:
    """Thread-safe in-memory PII vault (swap storage backend with KMS-encrypted DB in prod)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._store: dict[str, dict[str, str]] = {}
        self._phone_index: dict[str, str] = {}

    @staticmethod
    def _sha256(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def tokenize_customer(self, *, phone: str, full_name: str, line1: str, pincode: str) -> dict[str, str]:
        """Store raw PII in the vault and return non-sensitive surrogate tokens."""
        clean_phone = re.sub(r"\D", "", str(phone))[-10:]
        phone_hash = self._sha256(clean_phone)
        with self._lock:
            existing = self._phone_index.get(phone_hash)
            cust_token = existing or f"<PII:PHONE_{uuid.uuid4().hex[:12]}>"
            self._phone_index[phone_hash] = cust_token
            addr_token = f"<PII:ADDR_{uuid.uuid4().hex[:12]}>"
            self._store[cust_token] = {
                "phone": clean_phone,
                "full_name": str(full_name).strip(),
                "phone_hash": phone_hash,
            }
            self._store[addr_token] = {
                "line1": str(line1).strip(),
                "pincode": str(pincode).strip(),
            }
        first_name = str(full_name).strip().split()[0] if str(full_name).strip() else "Customer"
        masked_phone = f"******{clean_phone[-4:]}" if len(clean_phone) >= 4 else "******"
        return {
            "customer_token": cust_token,
            "address_token": addr_token,
            "phone_hash": phone_hash,
            "masked_phone": masked_phone,
            "first_name_display": first_name,
        }

    def store_updated_address(self, *, line1: str, landmark: str, pincode: str) -> str:
        """Tokenize a customer-supplied address update before LLM/logging."""
        addr_token = f"<PII:ADDR_{uuid.uuid4().hex[:12]}>"
        with self._lock:
            self._store[addr_token] = {
                "line1": line1.strip(),
                "landmark": landmark.strip(),
                "pincode": pincode.strip(),
            }
        return addr_token

    def rehydrate_phone(self, customer_token: str) -> str:
        """Strictly for outbound messaging / TMS gateway boundary."""
        with self._lock:
            rec = self._store.get(customer_token)
            if not rec or "phone" not in rec:
                raise KeyError(f"Unknown customer_token: {customer_token}")
            return rec["phone"]

    def rehydrate_address(self, address_token: str) -> dict[str, str]:
        """Strictly for TMS write proxy boundary."""
        with self._lock:
            rec = self._store.get(address_token)
            if not rec:
                raise KeyError(f"Unknown address_token: {address_token}")
            return dict(rec)

    @staticmethod
    def scrub_free_text(
        text: str,
        *,
        redact_addresses: bool = False,
        redact_pincodes: bool = False,
    ) -> str:
        """Remove alternate 10-digit Indian phone numbers and emails (and optionally
        street addresses & 6-digit pincodes) from free text before logging or LLM inference.
        """
        if not text:
            return ""
        cleaned = PHONE_10_DIGIT_RE.sub("[PHONE_REDACTED]", text)
        cleaned = EMAIL_RE.sub("[EMAIL_REDACTED]", cleaned)
        if redact_addresses:
            cleaned = re.sub(
                r"\b(?:flat|house|plot|h\.?\s*no\.?)\s*[A-Za-z0-9/-]+(?:,\s*[^,]{1,40}){0,2}",
                "[ADDRESS_REDACTED]",
                cleaned,
                flags=re.IGNORECASE,
            )
        if redact_pincodes:
            cleaned = PINCODE_6_DIGIT_RE.sub("[PINCODE_REDACTED]", cleaned)
        return cleaned

    @staticmethod
    def contains_raw_phone(text: str) -> bool:
        return bool(PHONE_10_DIGIT_RE.search(text or ""))

    @staticmethod
    def contains_raw_pincode(text: str) -> bool:
        return bool(PINCODE_6_DIGIT_RE.search(text or ""))
