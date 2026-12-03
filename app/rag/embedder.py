"""
Multi-tier asynchronous embedding engine for AODLF RAG.
Tier 1: Local Ollama embedding model (preferring lightweight models like nomic-embed-text).
Tier 2: Cloud OpenAI-compatible embeddings (text-embedding-3-small) when configured.
Tier 3: Deterministic zero-dependency 512-d signed N-gram feature hash embedder fallback.
"""

from collections import Counter
import hashlib
import math
import os
import re
from typing import Any, Dict, List, Optional, Tuple
import zlib

import httpx
import numpy as np


class EmbeddingEngine:
    """Discovers and executes embeddings across local, cloud, and deterministic fallback backends."""

    LOCAL_HASH_MODEL_ID = "local-ngram-hash-512d"
    LOCAL_HASH_DIM = 512

    LIGHTWEIGHT_EMBED_PRIORITY = [
        "nomic-embed-text",
        "all-minilm",
        "bge-small",
        "bge-base",
        "bge-m3",
        "mxbai-embed",
        "snowflake-arctic-embed",
    ]

    TOKEN_RE = re.compile(r"[a-z0-9_]+")

    def __init__(
        self,
        ollama_base_url: Optional[str] = None,
        openai_api_key: Optional[str] = None,
        openai_base_url: str = "https://api.openai.com/v1",
        preferred_model: Optional[str] = None,
    ):
        self._explicit_ollama_url = ollama_base_url is not None
        self._explicit_openai_key = openai_api_key is not None
        self.ollama_base_url = (
            ollama_base_url if ollama_base_url is not None else (os.environ.get("OLLAMA_BASE_URL") or "http://localhost:11434")
        ).rstrip("/")
        self.openai_api_key = openai_api_key
        self.openai_base_url = openai_base_url.rstrip("/")
        self.preferred_model = preferred_model

        self._backend_type: Optional[str] = None
        self._active_model_id: Optional[str] = None
        self._cache: Dict[str, np.ndarray] = {}

    @property
    def active_model_id(self) -> str:
        return self._active_model_id or self.LOCAL_HASH_MODEL_ID

    @property
    def backend_type(self) -> str:
        return self._backend_type or "local_hash"

    def _get_valid_openai_key(self) -> Optional[str]:
        raw_key = self.openai_api_key if self._explicit_openai_key else os.environ.get("OPENAI_API_KEY")
        key = (raw_key or "").strip()
        if not key:
            return None
        lower = key.lower()
        placeholders = ("your_", "sk-...", "placeholder", "xxx", "none", "null")
        if any(lower.startswith(p) or lower == p for p in placeholders) or len(key) < 12:
            return None
        return key

    @classmethod
    def _rank_ollama_embed_model(cls, model_name: str) -> Tuple[int, int, str]:
        """Ranks lightweight embedding models ahead of multi-billion parameter models."""
        lower = model_name.lower()
        # Penalize large multi-billion models (e.g., qwen3-embedding:8b) to avoid VRAM thrashing
        is_heavy = 1 if any(tag in lower for tag in [":8b", ":7b", ":14b", ":32b", "-large"]) else 0
        priority_idx = len(cls.LIGHTWEIGHT_EMBED_PRIORITY)
        for idx, prefix in enumerate(cls.LIGHTWEIGHT_EMBED_PRIORITY):
            if prefix in lower:
                priority_idx = idx
                break
        return (is_heavy, priority_idx, lower)

    async def discover_backend(self, force_refresh: bool = False) -> Tuple[str, str]:
        """Detects the best available embedding backend and caches the choice."""
        if self._backend_type and self._active_model_id and not force_refresh:
            return self._backend_type, self._active_model_id

        # Refresh Ollama URL from environment in case user updated it dynamically via /set-endpoint
        if not self._explicit_ollama_url:
            env_ollama = os.environ.get("OLLAMA_BASE_URL")
            if env_ollama:
                self.ollama_base_url = env_ollama.rstrip("/")

        # Tier 1: Local Ollama
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                res = await client.get(f"{self.ollama_base_url}/api/tags")
                if res.status_code == 200:
                    models = res.json().get("models", [])
                    embed_names = [
                        m.get("name", "")
                        for m in models
                        if "embed" in m.get("name", "").lower() or "embedding" in m.get("name", "").lower()
                    ]
                    if self.preferred_model and self.preferred_model in embed_names:
                        self._backend_type = "ollama"
                        self._active_model_id = self.preferred_model
                        return self._backend_type, self._active_model_id
                    if embed_names:
                        embed_names.sort(key=self._rank_ollama_embed_model)
                        self._backend_type = "ollama"
                        self._active_model_id = embed_names[0]
                        return self._backend_type, self._active_model_id
        except Exception:
            pass

        # Tier 2: Cloud OpenAI-compatible embeddings
        if self._get_valid_openai_key():
            self._backend_type = "openai"
            self._active_model_id = "text-embedding-3-small"
            return self._backend_type, self._active_model_id

        # Tier 3: Zero-dependency local N-gram feature hash embedder
        self._backend_type = "local_hash"
        self._active_model_id = self.LOCAL_HASH_MODEL_ID
        return self._backend_type, self._active_model_id

    @staticmethod
    def _l2_normalize_matrix(mat: np.ndarray) -> np.ndarray:
        if mat.size == 0:
            return mat.astype(np.float32)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms = np.where(norms == 0.0, 1.0, norms)
        return (mat / norms).astype(np.float32)

    @classmethod
    def _extract_features(cls, text: str) -> List[str]:
        """Extracts word unigrams, bigrams, and char 3-5 grams for deterministic hashing."""
        clean = text.lower().strip()
        if not clean:
            return []
        raw_tokens = cls.TOKEN_RE.findall(clean)
        # Split camelCase/snake_case sub-tokens too
        tokens: List[str] = []
        for tok in raw_tokens:
            tokens.append(tok)
            if "_" in tok:
                tokens.extend(sub for sub in tok.split("_") if len(sub) > 1)

        features: List[str] = [f"w:{t}" for t in tokens]
        for i in range(len(tokens) - 1):
            features.append(f"bg:{tokens[i]}_{tokens[i + 1]}")

        # Character n-grams over compact text for morphological similarity
        compact = re.sub(r"\s+", " ", clean)[:4000]
        for n in (3, 4, 5):
            if len(compact) >= n:
                for i in range(len(compact) - n + 1):
                    features.append(f"c{n}:{compact[i : i + n]}")
        return features

    @classmethod
    def embed_local_hash(cls, texts: List[str], dim: int = LOCAL_HASH_DIM) -> np.ndarray:
        """Deterministic pure-NumPy 512-d signed feature hash embedder with sublinear TF."""
        if not texts:
            return np.zeros((0, dim), dtype=np.float32)

        mat = np.zeros((len(texts), dim), dtype=np.float32)
        for row_idx, text in enumerate(texts):
            feats = cls._extract_features(text)
            if not feats:
                continue
            counts = Counter(feats)
            for feat, tf in counts.items():
                h = zlib.crc32(feat.encode("utf-8", errors="ignore"))
                bucket = h % dim
                sign = 1.0 if ((h >> 16) & 1) == 0 else -1.0
                weight = 1.0 + math.log(tf)
                mat[row_idx, bucket] += sign * weight

        return cls._l2_normalize_matrix(mat)

    async def _embed_ollama(self, texts: List[str], model_id: str) -> np.ndarray:
        """Calls Ollama /api/embed in batches."""
        vectors: List[List[float]] = []
        batch_size = 32
        async with httpx.AsyncClient(timeout=15.0) as client:
            for start in range(0, len(texts), batch_size):
                batch = texts[start : start + batch_size]
                res = await client.post(
                    f"{self.ollama_base_url}/api/embed",
                    json={"model": model_id, "input": batch},
                )
                if res.status_code != 200:
                    raise RuntimeError(f"Ollama embed HTTP {res.status_code}: {res.text[:120]}")
                data = res.json()
                embs = data.get("embeddings")
                if not embs or len(embs) != len(batch):
                    raise RuntimeError("Ollama /api/embed returned unexpected embedding count")
                vectors.extend(embs)
        return self._l2_normalize_matrix(np.asarray(vectors, dtype=np.float32))

    async def _embed_openai(self, texts: List[str], model_id: str) -> np.ndarray:
        """Calls OpenAI-compatible /embeddings endpoint in batches."""
        key = self._get_valid_openai_key()
        if not key:
            raise RuntimeError("OpenAI API key missing")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        }
        vectors: List[List[float]] = []
        batch_size = 64
        async with httpx.AsyncClient(timeout=20.0) as client:
            for start in range(0, len(texts), batch_size):
                batch = texts[start : start + batch_size]
                res = await client.post(
                    f"{self.openai_base_url}/embeddings",
                    headers=headers,
                    json={"model": model_id, "input": batch},
                )
                if res.status_code != 200:
                    raise RuntimeError(f"OpenAI embed HTTP {res.status_code}: {res.text[:120]}")
                data = res.json()
                items = sorted(data.get("data", []), key=lambda x: x.get("index", 0))
                if len(items) != len(batch):
                    raise RuntimeError("OpenAI /embeddings returned unexpected embedding count")
                vectors.extend(item["embedding"] for item in items)
        return self._l2_normalize_matrix(np.asarray(vectors, dtype=np.float32))

    def _cache_key(self, model_id: str, text: str) -> str:
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
        return f"{model_id}:{digest}"

    async def embed_texts(self, texts: List[str]) -> Tuple[np.ndarray, str]:
        """Generates L2-normalized float32 embeddings for a list of texts with caching & fallback."""
        if not texts:
            _, model_id = await self.discover_backend()
            return np.zeros((0, self.LOCAL_HASH_DIM), dtype=np.float32), model_id

        backend, model_id = await self.discover_backend()

        # Check cache first
        results: List[Optional[np.ndarray]] = [None] * len(texts)
        missing_indices: List[int] = []
        for idx, text in enumerate(texts):
            key = self._cache_key(model_id, text)
            cached_vec = self._cache.get(key)
            if cached_vec is not None:
                results[idx] = cached_vec
            else:
                missing_indices.append(idx)

        if missing_indices:
            missing_texts = [texts[i] for i in missing_indices]
            computed_mat: Optional[np.ndarray] = None

            if backend == "ollama":
                try:
                    computed_mat = await self._embed_ollama(missing_texts, model_id)
                except Exception:
                    # Fallback gracefully to OpenAI or local hash
                    if self._get_valid_openai_key():
                        try:
                            backend, model_id = "openai", "text-embedding-3-small"
                            computed_mat = await self._embed_openai(missing_texts, model_id)
                        except Exception:
                            computed_mat = None
            elif backend == "openai":
                try:
                    computed_mat = await self._embed_openai(missing_texts, model_id)
                except Exception:
                    computed_mat = None

            if computed_mat is None:
                backend = "local_hash"
                model_id = self.LOCAL_HASH_MODEL_ID
                self._backend_type = backend
                self._active_model_id = model_id
                # Recompute all texts with local hash so dimensionalities match cleanly
                full_mat = self.embed_local_hash(texts)
                for idx, text in enumerate(texts):
                    self._cache[self._cache_key(model_id, text)] = full_mat[idx]
                return full_mat, model_id

            for pos, orig_idx in enumerate(missing_indices):
                vec = computed_mat[pos]
                results[orig_idx] = vec
                self._cache[self._cache_key(model_id, texts[orig_idx])] = vec

        # Verify uniform shape in case cache had partial hits from same model
        stacked = np.vstack([v for v in results if v is not None]).astype(np.float32)
        return stacked, model_id

    async def embed_query(self, query: str) -> Tuple[np.ndarray, str]:
        """Generates a single L2-normalized embedding vector for a query string."""
        mat, model_id = await self.embed_texts([query])
        return mat[0], model_id
