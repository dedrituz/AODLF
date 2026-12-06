"""
In-process Semantic Router Service (v0.4.2).
Classifies user prompts into semantic intents using dense embedding similarity
against curated route exemplars, with explicit confidence-based fallback signals.
"""

from dataclasses import dataclass, field
import logging
from typing import Dict, List, Optional, Tuple

import numpy as np

from server.config.settings import (
    ROUTER_CONFIDENCE_THRESHOLD,
    ROUTER_MARGIN_THRESHOLD,
)
from server.providers.base import Message
from server.rag.embedder import EmbeddingEngine

logger = logging.getLogger("aodlf.router")


@dataclass
class SemanticRouteResult:
    """Structured semantic classification output with confidence and fallback flag."""

    intent: str
    confidence: float
    runner_up: str
    margin: float
    scores: Dict[str, float] = field(default_factory=dict)
    embedding_model: str = ""
    below_threshold: bool = False


class SemanticRouterService:
    """Embedding-based semantic intent classifier inspired by vLLM Semantic Router."""

    ROUTE_EXEMPLARS: Dict[str, List[str]] = {
        "casual_chat": [
            "hello",
            "hi there",
            "hey how are you doing today",
            "good morning",
            "thanks for the help",
            "who are you and what can you do",
            "tell me a quick joke",
            "ok got it thank you",
        ],
        "classroom_rag": [
            "according to the course syllabus what are the exam dates",
            "summarize chapter 3 from the uploaded lecture slides",
            "what does the textbook PDF say about this topic",
            "explain the assignment rubric from our classroom materials",
            "cite the lecture notes on this definition",
            "based on the attached course document answer this question",
        ],
        "deep_research": [
            "analyze the theoretical trade-offs and compare these two architectures in detail",
            "provide a comprehensive literature synthesis on distributed consensus protocols",
            "derive the mathematical proof step by step and explain every assumption",
            "evaluate the historical causes and long-term economic impact of this policy",
            "explain the quantum mechanics principles and research implications thoroughly",
            "write an in-depth technical analysis comparing multiple hypotheses",
        ],
        "code_reasoning": [
            "debug this python function and fix the race condition",
            "implement a binary search tree with asymptotic time complexity analysis",
            "refactor this FastAPI async endpoint to prevent memory leaks",
            "write an optimized SQL query with window functions and joins",
            "explain why this JavaScript promise chain fails and write unit tests",
            "design a thread-safe caching algorithm in python or rust",
        ],
        "multimodal_vision": [
            "describe what is shown in this diagram or chart",
            "read the visual flowchart and explain the arrows in the screenshot",
            "inspect the attached image and identify the components",
            "what trend is plotted on the graph in this figure",
            "analyze the architecture diagram picture and list the modules",
        ],
    }

    def __init__(
        self,
        embedder: Optional[EmbeddingEngine] = None,
        confidence_threshold: float = ROUTER_CONFIDENCE_THRESHOLD,
        margin_threshold: float = ROUTER_MARGIN_THRESHOLD,
    ):
        self.embedder = embedder or EmbeddingEngine()
        self.confidence_threshold = confidence_threshold
        self.margin_threshold = margin_threshold
        self._cached_model_id: Optional[str] = None
        self._exemplar_cache: Dict[str, np.ndarray] = {}

    @staticmethod
    def _l2_normalize_rows(matrix: np.ndarray) -> np.ndarray:
        norms = np.linalg.norm(matrix, axis=-1, keepdims=True)
        return matrix / np.maximum(norms, 1e-12)

    async def _ensure_exemplars(self) -> str:
        """Lazily embeds and normalizes route exemplars once per active embedding model."""
        _, active_model = await self.embedder.discover_backend()
        if self._exemplar_cache and self._cached_model_id == active_model:
            return active_model

        all_texts: List[str] = []
        slices: List[Tuple[str, int, int]] = []
        for intent, phrases in self.ROUTE_EXEMPLARS.items():
            start = len(all_texts)
            all_texts.extend(phrases)
            slices.append((intent, start, len(all_texts)))

        vectors, used_model = await self.embedder.embed_texts(all_texts)
        normed = self._l2_normalize_rows(np.asarray(vectors, dtype=np.float32))

        self._exemplar_cache = {
            intent: normed[start:end] for intent, start, end in slices
        }
        self._cached_model_id = used_model
        return used_model

    def _calibrate_confidence(
        self,
        top_score: float,
        margin: float,
        prompt: str,
        embedding_model: str,
    ) -> float:
        """Maps raw similarity and top-1/top-2 margin into a [0.0, 1.0] confidence score."""
        if top_score <= 0.0:
            return 0.0

        # When using the 512-d local n-gram hash fallback, cosine similarities on short
        # lexical queries tend to cluster lower than dense neural embeddings; scale gently
        # while still rejecting near-zero or tied matches.
        if embedding_model == EmbeddingEngine.LOCAL_HASH_MODEL_ID:
            scaled = min(1.0, top_score * 1.45)
        else:
            scaled = top_score

        if margin >= self.margin_threshold:
            confidence = min(1.0, scaled + min(0.10, margin * 0.5))
        else:
            # Penalize ambiguous ties between the top two intents
            tie_penalty = max(0.15, (self.margin_threshold - margin) * 2.5)
            confidence = max(0.0, scaled - tie_penalty)

        # Very short single-word/vague prompts without clear match should stay cautious
        if len(prompt.strip().split()) <= 2 and top_score < 0.45:
            confidence = min(confidence, self.confidence_threshold - 0.05)

        return float(round(min(1.0, max(0.0, confidence)), 4))

    async def classify(
        self,
        prompt: str,
        history: Optional[List[Message]] = None,
    ) -> SemanticRouteResult:
        """Classifies a user prompt against semantic route exemplars."""
        cleaned = (prompt or "").strip()
        if not cleaned:
            return SemanticRouteResult(
                intent="deep_research",
                confidence=0.0,
                runner_up="casual_chat",
                margin=0.0,
                scores={k: 0.0 for k in self.ROUTE_EXEMPLARS},
                embedding_model=self.embedder.active_model_id,
                below_threshold=True,
            )

        used_model = await self._ensure_exemplars()

        query_input = cleaned
        if len(cleaned.split()) <= 3 and history:
            recent_user = [
                (m.content or "").strip()[:120]
                for m in history[-4:]
                if m.role == "user" and (m.content or "").strip()
            ]
            if recent_user:
                query_input = f"{recent_user[-1]} {cleaned}"

        q_vec, used_model = await self.embedder.embed_query(query_input)
        q_norm = np.asarray(q_vec, dtype=np.float32)
        q_norm = q_norm / max(float(np.linalg.norm(q_norm)), 1e-12)

        intent_scores: Dict[str, float] = {}
        for intent, mat in self._exemplar_cache.items():
            sims = np.clip(mat @ q_norm, 0.0, 1.0)
            top_k = np.sort(sims)[-2:] if sims.shape[0] >= 2 else sims
            intent_scores[intent] = float(round(float(np.mean(top_k)), 4))

        ranked = sorted(intent_scores.items(), key=lambda kv: kv[1], reverse=True)
        top_intent, top_score = ranked[0]
        runner_up, second_score = ranked[1] if len(ranked) > 1 else ("", 0.0)
        margin = float(round(max(0.0, top_score - second_score), 4))

        confidence = self._calibrate_confidence(top_score, margin, cleaned, used_model)
        below_threshold = confidence < self.confidence_threshold

        if below_threshold:
            logger.warning(
                "SemanticRouter low confidence (%.3f < %.3f): top='%s' (%.3f), runner_up='%s' (%.3f), margin=%.3f -> triggering fallback",
                confidence,
                self.confidence_threshold,
                top_intent,
                top_score,
                runner_up,
                second_score,
                margin,
            )

        return SemanticRouteResult(
            intent=top_intent,
            confidence=confidence,
            runner_up=runner_up,
            margin=margin,
            scores=intent_scores,
            embedding_model=used_model,
            below_threshold=below_threshold,
        )
