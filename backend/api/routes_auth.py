"""Ops login/session router (never exposes OPS_PASSWORD or secrets)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from backend.core.auth import OpsAuthManager, require_ops_auth

router = APIRouter()


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=256)


@router.post("/auth/login")
async def login(body: LoginRequest, request: Request) -> dict[str, Any]:
    auth: OpsAuthManager = request.app.state.runtime.ops_auth
    if not auth.configured:
        raise HTTPException(
            status_code=503,
            detail="Ops login is unavailable because OPS_PASSWORD is not set on the server.",
        )
    if not auth.verify_credentials(body.username, body.password):
        raise HTTPException(status_code=401, detail="Invalid username or password.")
    return auth.issue_token(auth.username)


@router.get("/auth/me")
async def auth_me(username: str = Depends(require_ops_auth)) -> dict[str, Any]:
    return {"authenticated": True, "username": username}


@router.post("/auth/logout")
async def logout() -> dict[str, Any]:
    return {"ok": True}
