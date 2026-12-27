"""Fast in-memory hybrid policy RAG store (BM25-style keyword scoring + optional
local embedding cosine similarity) with an LRU cache keyed on (reason_code, language, intent).
"""

from __future__ import annotations

import json
import math
import re
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

DEFAULT_KB_PATH = Path(__file__).resolve().parent / "kb" / "policies.jsonl"
TOKEN_RE = re.compile(r"[\w\u0900-\u097F\u0B80-\u0BFF]+", re.UNICODE)


@dataclass(frozen=True)
class RAGHit:
    doc_id: str
    reason_code: str
    intent: str
    language: str
    score: float
    text: str


def _tokenize(text: str) -> list[str]:
    return [t.lower() for t in TOKEN_RE.findall(text or "")]


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


class PolicyRAGStore:
    """Zero-PII policy/FAQ retrieval store with BM25-style scoring & LRU caching."""

    def __init__(
        self,
        *,
        kb_path: Path = DEFAULT_KB_PATH,
        cache_maxsize: int = 128,
        embed_fn: Callable[[str], list[float]] | None = None,
    ) -> None:
        self.kb_path = kb_path
        self.cache_maxsize = cache_maxsize
        self.embed_fn = embed_fn
        self._docs: list[dict] = []
        self._doc_tokens: list[list[str]] = []
        self._doc_vecs: list[list[float]] = []
        self._idf: dict[str, float] = {}
        self._avg_dl: float = 1.0
        self._cache: OrderedDict[tuple[str, str, str], list[RAGHit]] = OrderedDict()
        self._load()

    def _load(self) -> None:
        if not self.kb_path.exists():
            return
        with self.kb_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                doc = json.loads(s)
                self._docs.append(doc)
                blob = " ".join(
                    [
                        doc.get("reason_code", ""),
                        doc.get("intent", ""),
                        " ".join(doc.get("keywords", [])),
                        doc.get("text", ""),
                    ]
                )
                toks = _tokenize(blob)
                self._doc_tokens.append(toks)
                if self.embed_fn is not None:
                    self._doc_vecs.append(self.embed_fn(blob))

        n = len(self._docs)
        if n == 0:
            return
        self._avg_dl = max(1.0, sum(len(t) for t in self._doc_tokens) / n)
        df: dict[str, int] = {}
        for toks in self._doc_tokens:
            for tok in set(toks):
                df[tok] = df.get(tok, 0) + 1
        self._idf = {tok: math.log(1.0 + (n - count + 0.5) / (count + 0.5)) for tok, count in df.items()}

    def _bm25_score(self, query_tokens: list[str], doc_idx: int, k1: float = 1.2, b: float = 0.75) -> float:
        toks = self._doc_tokens[doc_idx]
        dl = len(toks)
        tf_map: dict[str, int] = {}
        for t in toks:
            tf_map[t] = tf_map.get(t, 0) + 1
        score = 0.0
        for q in query_tokens:
            tf = tf_map.get(q, 0)
            if tf == 0:
                continue
            idf = self._idf.get(q, 0.0)
            denom = tf + k1 * (1.0 - b + b * dl / self._avg_dl)
            score += idf * (tf * (k1 + 1.0)) / denom
        return score

    def retrieve(
        self,
        *,
        query: str,
        reason_code: str = "",
        language: str = "en",
        intent: str = "",
        top_k: int = 2,
    ) -> tuple[list[RAGHit], bool]:
        """Return (hits, cache_hit) using LRU cache keyed on (reason_code, language, intent)."""
        cache_key = (reason_code.upper(), language.lower(), intent.lower())
        if cache_key in self._cache and intent:
            self._cache.move_to_end(cache_key)
            return list(self._cache[cache_key][:top_k]), True

        q_tokens = _tokenize(f"{reason_code} {intent} {query}")
        q_vec = self.embed_fn(query) if (self.embed_fn is not None and self._doc_vecs) else None

        scored: list[RAGHit] = []
        for idx, doc in enumerate(self._docs):
            score = self._bm25_score(q_tokens, idx)
            if reason_code and doc.get("reason_code") == reason_code:
                score += 2.0
            elif doc.get("reason_code") == "ALL":
                score += 0.25
            if language and doc.get("language") == language:
                # Strong language affinity so English customers never receive Hinglish/Tamil snippets
                score += 4.0
            elif language and doc.get("language") == "en":
                score += 0.5
            if intent and doc.get("intent") == intent:
                score += 1.5
            if q_vec is not None:
                score += 2.0 * max(0.0, _cosine(q_vec, self._doc_vecs[idx]))

            scored.append(
                RAGHit(
                    doc_id=doc["id"],
                    reason_code=doc.get("reason_code", "ALL"),
                    intent=doc.get("intent", ""),
                    language=doc.get("language", "en"),
                    score=round(score, 4),
                    text=doc.get("text", ""),
                )
            )

        scored.sort(key=lambda h: h.score, reverse=True)
        top = scored[: max(1, top_k)]
        if intent:
            self._cache[cache_key] = top
            self._cache.move_to_end(cache_key)
            while len(self._cache) > self.cache_maxsize:
                self._cache.popitem(last=False)
        return top, False
