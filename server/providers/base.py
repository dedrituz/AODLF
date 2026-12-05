"""
Base abstractions for LLM inference providers and models.
"""

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple


NON_GENERATIVE_CATEGORY_STEMS: Tuple[str, ...] = (
    "embed",
    "embedding",
    "rerank",
    "reward",
    "decision",
    "classifier",
    "classify",
    "discriminator",
    "moderation",
)
NON_GENERATIVE_CATEGORY_TOKENS: Tuple[str, ...] = ("tts", "asr", "stt")


def is_non_generative_category(identifier: str) -> bool:
    """Returns True when a model identifier falls into a general non-generative category."""
    lower = (identifier or "").lower()
    if not lower:
        return False
    if any(stem in lower for stem in NON_GENERATIVE_CATEGORY_STEMS):
        return True
    tokens = {tok for tok in re.split(r"[^a-z0-9]+", lower) if tok}
    return any(tok in tokens for tok in NON_GENERATIVE_CATEGORY_TOKENS)


@dataclass
class ModelCapabilities:
    completion: bool = True
    vision: bool = False
    tools: bool = False
    thinking: bool = False
    audio: bool = False
    embedding: bool = False

    @property
    def supports_generation(self) -> bool:
        """
        True when the model is generative and eligible for chat routing.
        Thinking capability short-circuits the completion check; if both are
        missing (or the model is an embedding model), returns False.
        """
        if self.embedding:
            return False
        if self.thinking:
            return True
        return bool(self.completion)


@dataclass
class ModelInfo:
    id: str
    name: str
    provider_id: str
    family: str = "generic"
    parameter_size: str = "Unknown"
    context_length: int = 8192
    quantization: str = "N/A"
    capabilities: ModelCapabilities = field(default_factory=ModelCapabilities)
    cost_per_1m_input: float = 0.0
    cost_per_1m_output: float = 0.0
    is_local: bool = False
    description: str = ""
    size_bytes: Optional[int] = None

    @property
    def size_gb(self) -> Optional[float]:
        """Returns model disk/memory footprint in GiB if known."""
        if self.size_bytes and self.size_bytes > 0:
            return self.size_bytes / (1024 ** 3)
        return None

    @property
    def size_display(self) -> str:
        """Formats model footprint for human-readable CLI/API display."""
        gb = self.size_gb
        if gb is not None:
            if gb >= 1.0:
                return f"{gb:.1f} GB"
            return f"{gb * 1024:.0f} MB"
        return "Cloud" if not self.is_local else "N/A"

    @property
    def display_tag(self) -> str:
        tags = []
        if self.capabilities.completion:
            tags.append("Completion")
        if self.capabilities.vision:
            tags.append("Vision")
        if self.capabilities.thinking:
            tags.append("Thinking")
        if self.capabilities.tools:
            tags.append("Tools")
        if self.is_local:
            tags.append("Local/Free")
        else:
            tags.append(f"${self.cost_per_1m_input:.2f}/M in")
        return " | ".join(tags)


@dataclass
class StreamChunk:
    event_type: str  # "status", "warning", "thought_delta", "content_delta", "tool_call", "metadata", "error"
    content: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Message:
    role: str  # "system", "user", "assistant", "tool"
    content: str
    images: Optional[List[str]] = None  # Base64 or local paths for vision models
    metadata: Dict[str, Any] = field(default_factory=dict)
    tool_calls: Optional[List[Dict[str, Any]]] = None  # [{"id": str, "name": str, "arguments": dict}]
    tool_call_id: Optional[str] = None
    name: Optional[str] = None


class BaseProvider(ABC):
    """Abstract base class for all inference providers."""

    def __init__(self, provider_id: str, base_url: str, api_key: Optional[str] = None):
        self.provider_id = provider_id
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

    @abstractmethod
    async def test_connection(self) -> Tuple[bool, str]:
        """
        Tests connectivity to the provider endpoint / API.
        Returns (success, message_or_error).
        """
        pass

    @abstractmethod
    async def list_models(self) -> List[ModelInfo]:
        """
        Lists available LLM models from the provider.
        Embedding-only models MUST be filtered out from standard chat models.
        """
        pass

    @abstractmethod
    async def generate_stream(
        self,
        messages: List[Message],
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> AsyncIterator[StreamChunk]:
        """
        Streams generation output (thought tokens, content tokens, tool calls, and final metadata).
        """
        pass

    @abstractmethod
    async def warmup_model(self, model: str, timeout_seconds: int = 30) -> Tuple[bool, str]:
        """
        Warms up or verifies that the model is loaded and ready for inference.
        """
        pass

    @staticmethod
    def _heuristic_vision_check(model_id: str) -> bool:
        """Fallback heuristic checking known text-only and vision model identifiers."""
        mid = (model_id or "").lower()
        text_only_markers = (
            "deepseek-chat", "deepseek-reasoner", "o1-mini", "o3-mini",
            "-t-", "llama-3.1", "llama-3.3", "mixtral", "qwen2.5-coder",
        )
        if any(marker in mid for marker in text_only_markers):
            return False
        vision_markers = (
            "vision", "vis", "-vl", "vl:", "-v-", "gpt-4o", "gpt-4.1",
            "claude-3", "claude-4", "llava", "pixtral", "moondream", "minicpm-v",
        )
        return any(marker in mid for marker in vision_markers)

    @staticmethod
    def _heuristic_thinking_check(model_id: str) -> bool:
        """Fallback heuristic checking known thinking/reasoning model identifiers."""
        mid = (model_id or "").lower()
        if not mid:
            return False
        if any(marker in mid for marker in ("thinking", "reason", "reasoner")):
            return True
        tokens = {tok for tok in re.split(r"[^a-z0-9]+", mid) if tok}
        return any(tok in tokens for tok in ("r1", "o1", "o3"))

    @staticmethod
    def _heuristic_tools_check(model_id: str) -> bool:
        """Fallback heuristic checking known native tool-calling model identifiers."""
        mid = (model_id or "").lower()
        if not mid:
            return False
        non_tool_markers = ("o1-mini", "deepseek-r1-distill")
        if any(marker in mid for marker in non_tool_markers):
            return False
        tool_markers = (
            "gpt-4", "o3", "o4", "claude-3", "claude-4", "deepseek-chat",
            "llama-3.1", "llama-3.3", "llama3.1", "llama3.3",
            "qwen2.5", "qwen3", "mistral", "gemini",
        )
        return any(marker in mid for marker in tool_markers)

    async def model_supports_vision(self, model_id: str) -> bool:
        """Verifies whether the specified model supports visual/image inputs."""
        try:
            models = await self.list_models()
            for m in models:
                if m.id == model_id:
                    return bool(m.capabilities.vision)
        except Exception:
            pass
        return self._heuristic_vision_check(model_id)

    async def model_supports_tools(self, model_id: str) -> bool:
        """Verifies whether the specified model supports native tool calling."""
        try:
            models = await self.list_models()
            for m in models:
                if m.id == model_id:
                    return bool(m.capabilities.tools)
        except Exception:
            pass
        return self._heuristic_tools_check(model_id)
