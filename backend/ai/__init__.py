"""Optional, low-latency, zero-PII AI Orchestrator layer (local Ollama + RAG)."""

from backend.ai.local_llm import OllamaClient
from backend.ai.rag_store import PolicyRAGStore, RAGHit
from backend.ai.router import AIOrchestratorRouter, AIRouteResult

__all__ = [
    "AIOrchestratorRouter",
    "AIRouteResult",
    "OllamaClient",
    "PolicyRAGStore",
    "RAGHit",
]
