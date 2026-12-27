"""Authenticated encryption for resumable TMS outbox payloads.

Reads OUTBOX_ENCRYPTION_KEY from env (either a 44-char Fernet key or any passphrase,
deterministically derived via SHA-256 into a valid Fernet key).
Raw addresses, landmarks, and pincodes are encrypted at rest inside tms_outbox so
pending writes remain safely resumable after a crash or restart without exposing PII.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


def _derive_fernet_key(secret: str) -> bytes:
    raw = secret.strip().encode("utf-8")
    # Accept a pre-generated valid Fernet key directly
    if len(raw) == 44:
        try:
            Fernet(raw)
            return raw
        except Exception:
            pass
    digest = hashlib.sha256(raw).digest()
    return base64.urlsafe_b64encode(digest)


class OutboxCipher:
    def __init__(self, key: str | None = None) -> None:
        env_key = key if key is not None else os.getenv("OUTBOX_ENCRYPTION_KEY", "")
        if env_key.strip():
            self._fernet: Fernet | None = Fernet(_derive_fernet_key(env_key))
            self.configured = True
        else:
            # Ephemeral process key only — cannot decrypt across restarts unless OUTBOX_ENCRYPTION_KEY is set!
            self._fernet = Fernet(Fernet.generate_key())
            self.configured = False

    def encrypt_payload(self, payload: dict[str, Any]) -> str:
        assert self._fernet is not None
        plaintext = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return self._fernet.encrypt(plaintext).decode("ascii")

    def decrypt_payload(self, token: str) -> dict[str, Any]:
        assert self._fernet is not None
        try:
            raw = self._fernet.decrypt(token.encode("ascii"))
        except InvalidToken as exc:
            raise ValueError("Failed to decrypt outbox payload (check OUTBOX_ENCRYPTION_KEY)") from exc
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Decrypted outbox payload is not a JSON object")
        return data
