"""Tests for the optional low-latency AI Orchestrator layer (backend/ai/).

All tests mock Ollama via httpx.MockTransport so pytest runs offline deterministically.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import httpx

from backend.ai import AIOrchestratorRouter, OllamaClient, PolicyRAGStore
from backend.core.pii_vault import PIIVault
from backend.core.telemetry import TelemetryEmitter

MON_UTC = datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)  # Monday 11:30 IST
SAT_UTC = datetime(2026, 12, 12, 6, 0, tzinfo=timezone.utc)  # Saturday 11:30 IST


def _mock_ollama_transport(response_json: dict | None = None, *, capture: list[dict] | None = None, timeout: bool = False):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if capture is not None:
            capture.append(body)
        if timeout:
            raise httpx.ReadTimeout("Simulated 400ms Ollama timeout", request=request)
        content = json.dumps(response_json or {})
        return httpx.Response(200, json={"message": {"content": content}})

    return httpx.MockTransport(handler)


def test_tier0_short_circuits_without_calling_ollama() -> None:
    calls: list[dict] = []
    llm = OllamaClient(enabled=True, transport=_mock_ollama_transport({}, capture=calls))
    router = AIOrchestratorRouter(llm_client=llm)

    async def _run() -> None:
        r_opt = await router.route(message="stop bhejna band karo", reason_code="CUSTOMER_NOT_REACHABLE", now_utc=MON_UTC)
        r_abuse = await router.route(message="You people are useless idiots, stop wasting my time", reason_code="CUSTOMER_NOT_REACHABLE", now_utc=MON_UTC)
        r_disc = await router.route(message="Discount do toh le lunga", reason_code="COD_NOT_READY", now_utc=MON_UTC)
        r_exact = await router.route(message="Deliver tomorrow evening please", reason_code="CUSTOMER_NOT_REACHABLE", now_utc=MON_UTC)
        for r in (r_opt, r_abuse, r_disc, r_exact):
            assert r.ai_tier_used == "tier0"
            assert r.latency_ms < 50.0  # local CI safe bound; typically < 1ms
        assert r_opt.decision == "OPT_OUT_IMMEDIATE"
        assert r_abuse.decision == "ESCALATE_NO_WRITE"
        assert r_disc.decision == "REFUSE_PROMISE_NO_DISCOUNT"
        assert r_exact.decision == "EXACT_INTENT"
        assert len(calls) == 0  # Ollama NEVER invoked on Tier 0!

    asyncio.run(_run())


def test_tier1_ollama_extraction_zero_pii_and_request_options() -> None:
    captured: list[dict] = []
    llm_resp = {
        "action": "reattempt",
        "confidence": 0.91,
        "target_date": "2026-12-15",
        "slot": "evening",
        "pincode": None,
        "language": "hinglish",
    }
    llm = OllamaClient(
        enabled=True,
        num_predict=96,
        keep_alive="10m",
        timeout_ms=400,
        transport=_mock_ollama_transport(llm_resp, capture=captured),
    )
    router = AIOrchestratorRouter(llm_client=llm)

    async def _run() -> None:
        # Deliberately ambiguous message with raw phone + email + street address
        res = await router.route(
            message="Bhai thoda late free hounga, Flat 302 Shanti Apt call 9876543210 or mail a@b.com",
            reason_code="CUSTOMER_NOT_REACHABLE",
            now_utc=MON_UTC,
        )
        assert res.ai_tier_used == "tier1"
        assert res.decision == "ASK_EXPLICIT_CONFIRMATION"
        assert res.extracted_intent == {"action": "reattempt", "target_date": "2026-12-15", "slot": "evening"}
        assert res.confidence == 0.91
        assert len(captured) == 1

        req = captured[0]
        assert req["format"] == "json"
        assert req["keep_alive"] == "10m"
        assert req["options"]["num_predict"] == 96
        raw_sent = json.dumps(req)
        assert not PIIVault.contains_raw_phone(raw_sent)
        assert "a@b.com" not in raw_sent
        assert "Flat 302" not in raw_sent

    asyncio.run(_run())


def test_tier1_rejects_hallucinated_sunday_and_truncated_pincode() -> None:
    async def _run() -> None:
        # Hallucinated Sunday 2026-12-13 (when today is Saturday 2026-12-12)
        llm_sun = OllamaClient(
            enabled=True,
            transport=_mock_ollama_transport(
                {"action": "reattempt", "confidence": 0.95, "target_date": "2026-12-13", "slot": "morning"}
            ),
        )
        res_sun = await AIOrchestratorRouter(llm_client=llm_sun).route(
            message="hmm maybe sometime this weekend?",
            reason_code="FUTURE_DELIVERY_REQUESTED",
            now_utc=SAT_UTC,
        )
        assert res_sun.ai_tier_used == "tier2"
        assert res_sun.escalate_to_desk is True
        assert any("SUNDAY_NOT_ALLOWED" in e for e in res_sun.validation_errors)

        # Hallucinated 5-digit pincode
        llm_pin = OllamaClient(
            enabled=True,
            transport=_mock_ollama_transport(
                {"action": "address_update", "confidence": 0.93, "pincode": "41102"}
            ),
        )
        res_pin = await AIOrchestratorRouter(llm_client=llm_pin).route(
            message="same building shifted slightly",
            reason_code="ADDRESS_ISSUE",
            now_utc=MON_UTC,
        )
        assert res_pin.ai_tier_used == "tier2"
        assert res_pin.escalate_to_desk is True
        assert any("TRUNCATED_5_DIGIT_PINCODE" in e for e in res_pin.validation_errors)

    asyncio.run(_run())


def test_tier1_timeout_and_disabled_gracefully_fallback_to_tier2_rag() -> None:
    telemetry = TelemetryEmitter()

    async def _run() -> None:
        # Timeout case
        llm_to = OllamaClient(enabled=True, transport=_mock_ollama_transport(timeout=True))
        res_to = await AIOrchestratorRouter(llm_client=llm_to).route(
            message="kuch samajh nahi aa raha",
            reason_code="COD_NOT_READY",
            effective_language="hinglish",
            now_utc=MON_UTC,
        )
        assert res_to.ai_tier_used == "tier2"
        assert len(res_to.rag_hit_ids) >= 1
        assert "pol_cod_hinglish" in res_to.rag_hit_ids

        # Disabled default case (no Ollama running)
        llm_off = OllamaClient(enabled=False)
        res_off = await AIOrchestratorRouter(llm_client=llm_off).route(
            message="need help maybe",
            reason_code="ADDRESS_ISSUE",
            effective_language="en",
            now_utc=MON_UTC,
        )
        assert res_off.ai_tier_used == "tier2"
        assert "pol_addr_en" in res_off.rag_hit_ids

        ev = telemetry.emit(
            event="ai.route",
            ndr_id="NDRSAMPLE00001",
            rescued=False,
            cost_inr=0.08,
            resolution_seconds=1.2,
            meta=res_off.to_telemetry_meta(),
        ).to_dict()
        assert ev["ai_tier_used"] == "tier2"
        assert "rag_hit_ids" in ev
        assert "latency_ms" in ev
        assert not PIIVault.contains_raw_phone(json.dumps(ev))

    asyncio.run(_run())


def test_rag_store_multilingual_retrieval_lru_cache_and_optional_embeddings() -> None:
    rag = PolicyRAGStore(cache_maxsize=4)
    hits1, cache1 = rag.retrieve(query="no cash pay online link", reason_code="COD_NOT_READY", language="en", intent="prepaid")
    hits2, cache2 = rag.retrieve(query="different phrasing", reason_code="COD_NOT_READY", language="en", intent="prepaid")
    assert cache1 is False
    assert cache2 is True
    assert hits1[0].doc_id == "pol_cod_en"
    assert hits2[0].doc_id == "pol_cod_en"

    ta_hits, _ = rag.retrieve(query="முகவரி தவறு", reason_code="ADDRESS_ISSUE", language="ta", intent="address_update")
    assert ta_hits[0].doc_id == "pol_addr_ta"

    # Optional embedding cosine scoring hook
    def tiny_embed(text: str) -> list[float]:
        t = text.lower()
        return [
            1.0 if "discount" in t or "refund" in t else 0.0,
            1.0 if "sunday" in t or "reschedule" in t else 0.0,
        ]

    rag_emb = PolicyRAGStore(embed_fn=tiny_embed)
    e_hits, _ = rag_emb.retrieve(query="refund please", reason_code="ALL", language="en", intent="no_promise")
    assert e_hits[0].doc_id == "pol_nopromise_en"
