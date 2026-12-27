"""Tests for fail-closed ops authentication, dedicated human reply endpoint, and CORS allowlist."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.main import create_app

ROOT = Path(__file__).resolve().parent.parent


def _seed_line(index: int = 0) -> str:
    return (ROOT / "ndr_events.jsonl").read_text(encoding="utf-8").splitlines()[index]


def test_ops_routes_fail_closed_503_without_password(monkeypatch) -> None:
    monkeypatch.setenv("OPS_AUTH_REQUIRED", "true")
    monkeypatch.setenv("OPS_PASSWORD", "")
    app = create_app(enable_poller=False, seed_path=ROOT / "ndr_events.jsonl")
    c = TestClient(app)

    assert c.get("/health").status_code == 200
    assert c.get("/desk/queue").status_code == 503
    assert c.post("/desk/NDR1/pii-reveal", json={"agent_id": "a", "reason": "check"}).status_code == 503
    assert c.post("/auth/login", json={"username": "gurugram_ops", "password": "x"}).status_code == 503


def test_ops_auth_protects_all_ops_routes_and_supports_takeover_reply_release(monkeypatch) -> None:
    monkeypatch.setenv("OPS_AUTH_REQUIRED", "true")
    monkeypatch.setenv("OPS_USERNAME", "gurugram_ops")
    monkeypatch.setenv("OPS_PASSWORD", "test-ops-pw-strong")
    app = create_app(enable_poller=False, seed_path=ROOT / "ndr_events.jsonl")
    c = TestClient(app)

    # Ingest one synthetic shipment via webhook
    c.post("/webhooks/ndr", content=_seed_line(0), headers={"Content-Type": "application/json"})

    # Every ops route must reject unauthenticated requests with 401
    assert c.get("/desk/queue").status_code == 401
    assert c.get("/desk/NDRSAMPLE00001/transcript").status_code == 401
    assert c.post("/desk/NDRSAMPLE00001/takeover", json={"agent_id": "a", "lock_version": 1}).status_code == 401
    assert c.post("/desk/NDRSAMPLE00001/release", json={"agent_id": "a", "lock_version": 1}).status_code == 401
    assert c.post("/desk/NDRSAMPLE00001/reply", json={"agent_id": "a", "message": "hi"}).status_code == 401
    assert c.get("/desk/NDRSAMPLE00001/timeline").status_code == 401
    assert c.post("/desk/NDRSAMPLE00001/flag-reversal", json={"agent_id": "a", "reason": "bad slot"}).status_code == 401
    assert c.post("/desk/NDRSAMPLE00001/pii-reveal", json={"agent_id": "a", "reason": "verify"}).status_code == 401
    assert c.get("/desk/dlq").status_code == 401
    assert c.get("/desk/telemetry").status_code == 401
    assert c.post("/ndr/NDRSAMPLE00001/reply", json={"message": "hello"}).status_code == 401

    # Wrong password rejected
    assert c.post("/auth/login", json={"username": "gurugram_ops", "password": "wrong"}).status_code == 401

    # Valid login issues bearer token
    login = c.post("/auth/login", json={"username": "gurugram_ops", "password": "test-ops-pw-strong"})
    assert login.status_code == 200
    token = login.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert c.get("/auth/me", headers=headers).status_code == 200
    assert c.get("/desk/queue", headers=headers).status_code == 200

    # Tampered token rejected
    assert c.get("/desk/queue", headers={"Authorization": f"Bearer {token}tamper"}).status_code == 401

    # Manual reply blocked before takeover (409)
    assert c.post("/desk/NDRSAMPLE00001/reply", json={"agent_id": "gurugram_ops", "message": "Calling now"}, headers=headers).status_code == 409

    # Takeover -> human reply -> release -> timeline
    tk = c.post(
        "/desk/NDRSAMPLE00001/takeover",
        json={"agent_id": "gurugram_ops", "lock_version": 1},
        headers={**headers, "X-Lock-Version": "1"},
    )
    assert tk.status_code == 200
    assert tk.json()["lock_version"] == 2

    rp = c.post(
        "/desk/NDRSAMPLE00001/reply",
        json={"agent_id": "gurugram_ops", "message": "Hi, I'm calling from Gurugram desk regarding your parcel."},
        headers=headers,
    )
    assert rp.status_code == 200
    assert rp.json()["message"]["role"] == "agent"

    rel = c.post(
        "/desk/NDRSAMPLE00001/release",
        json={"agent_id": "gurugram_ops", "lock_version": 2},
        headers={**headers, "X-Lock-Version": "2"},
    )
    assert rel.status_code == 200
    assert rel.json()["owner_type"] == "AI"

    tl = c.get("/desk/NDRSAMPLE00001/timeline", headers=headers)
    assert tl.status_code == 200
    event_types = [e["event_type"] for e in tl.json()["timeline"]]
    assert "TAKEOVER_ACQUIRED" in event_types
    assert "HUMAN_REPLY_SENT" in event_types
    assert "TAKEOVER_RELEASED" in event_types


def test_cors_allows_only_vercel_and_localhost(monkeypatch) -> None:
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    app = create_app(enable_poller=False, seed_path=ROOT / "ndr_events.jsonl")
    c = TestClient(app)

    ok_vercel = c.options(
        "/auth/login",
        headers={"Origin": "https://notech-dellivery-ndr-pil.vercel.app", "Access-Control-Request-Method": "POST"},
    )
    assert ok_vercel.headers.get("access-control-allow-origin") == "https://notech-dellivery-ndr-pil.vercel.app"

    ok_local = c.options(
        "/auth/login",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"},
    )
    assert ok_local.headers.get("access-control-allow-origin") == "http://localhost:5173"

    blocked = c.options(
        "/auth/login",
        headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "POST"},
    )
    assert blocked.headers.get("access-control-allow-origin") is None
