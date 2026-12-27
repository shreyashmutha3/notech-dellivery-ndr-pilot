"""Stateless HMAC-SHA256 ops session authentication (fail-closed in production).

Password is kept strictly in backend env vars (OPS_USERNAME, OPS_PASSWORD).
Never expose OPS_PASSWORD or OPS_SESSION_SECRET to frontend or VITE_* vars.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from fastapi import Header, HTTPException, Request

DEFAULT_SESSION_TTL_SECONDS = 8 * 60 * 60  # 8 hours


class OpsAuthManager:
    def __init__(
        self,
        *,
        username: str,
        password: str,
        session_secret: str = "",
        auth_required: bool = True,
        ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS,
    ) -> None:
        self.username = username.strip() or "gurugram_ops"
        self.password = password
        self.auth_required = auth_required
        self.ttl_seconds = ttl_seconds
        raw_secret = session_secret.strip() or secrets.token_urlsafe(32)
        self._secret = raw_secret.encode("utf-8")

    @property
    def configured(self) -> bool:
        return bool(self.password)

    def verify_credentials(self, username: str, password: str) -> bool:
        if not self.password:
            return False
        user_ok = hmac.compare_digest(username.strip(), self.username)
        pass_ok = hmac.compare_digest(password, self.password)
        return user_ok and pass_ok

    def issue_token(self, username: str) -> dict[str, Any]:
        now = int(time.time())
        exp = now + self.ttl_seconds
        payload = {"sub": username, "iat": now, "exp": exp}
        b64 = base64.urlsafe_b64encode(
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        ).decode("ascii").rstrip("=")
        sig = base64.urlsafe_b64encode(
            hmac.new(self._secret, b64.encode("ascii"), hashlib.sha256).digest()
        ).decode("ascii").rstrip("=")
        return {
            "token": f"{b64}.{sig}",
            "username": username,
            "expires_in_seconds": self.ttl_seconds,
        }

    def verify_token(self, token: str) -> dict[str, Any] | None:
        parts = token.strip().split(".")
        if len(parts) != 2:
            return None
        b64, sig = parts
        expected = base64.urlsafe_b64encode(
            hmac.new(self._secret, b64.encode("ascii"), hashlib.sha256).digest()
        ).decode("ascii").rstrip("=")
        if not hmac.compare_digest(sig, expected):
            return None
        pad = "=" * (-len(b64) % 4)
        try:
            payload = json.loads(base64.urlsafe_b64decode((b64 + pad).encode("ascii")).decode("utf-8"))
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload


def require_ops_auth(
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> str:
    """FastAPI dependency protecting all ops routes (fail-closed when auth_required=True)."""
    auth: OpsAuthManager = request.app.state.runtime.ops_auth
    if not auth.auth_required:
        return "local_dev_bypass"
    if not auth.configured:
        raise HTTPException(
            status_code=503,
            detail="Ops authentication is not configured (set OPS_PASSWORD on the backend).",
        )
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Authentication required.")
    token = authorization[7:].strip()
    payload = auth.verify_token(token)
    if payload is None:
        raise HTTPException(status_code=401, detail="Invalid or expired session token.")
    return str(payload.get("sub") or auth.username)
