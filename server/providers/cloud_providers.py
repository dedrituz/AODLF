"""
Cloud and OpenAI-compatible inference providers (OpenAI, Groq, DeepSeek, Anthropic, OpenRouter, Custom).
"""

import asyncio
import json
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple
import httpx

from server.config.settings import MODEL_PRICING, TIMEOUT_CLOUD_SECONDS
from server.providers.base import (
    BaseProvider,
    Message,
    ModelCapabilities,
    ModelInfo,
    StreamChunk,
    is_non_generative_category,
)


class OpenAICompatibleProvider(BaseProvider):
    """Generic provider for any OpenAI-compatible endpoint (OpenAI, Groq, DeepSeek, OpenRouter, Custom)."""

    def __init__(
        self,
        provider_id: str,
        base_url: str,
        api_key: Optional[str] = None,
        default_models: Optional[List[ModelInfo]] = None
    ):
        super().__init__(provider_id=provider_id, base_url=base_url, api_key=api_key)
        self.default_models = default_models or []
        self._model_vision_cache: Dict[str, bool] = {
            m.id: bool(m.capabilities.vision) for m in self.default_models
        }
        self._model_tools_cache: Dict[str, bool] = {
            m.id: bool(m.capabilities.tools) for m in self.default_models
        }

    def _get_headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    async def test_connection(self) -> Tuple[bool, str]:
        """Tests connectivity by querying /models endpoint."""
        url = f"{self.base_url}/models"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                res = await client.get(url, headers=self._get_headers())
                if res.status_code == 200:
                    data = res.json()
                    models = data.get("data", [])
                    return True, f"Connected to {self.provider_id.title()} ({len(models)} models found)"
                elif res.status_code == 401:
                    return False, f"Authentication failed for {self.provider_id.title()}: Invalid or expired API key"
                else:
                    return False, f"{self.provider_id.title()} API error (HTTP {res.status_code}): {res.text[:120]}"
        except httpx.ConnectError:
            return False, f"Could not connect to {self.provider_id.title()} at {self.base_url}"
        except httpx.TimeoutException:
            return False, f"Connection to {self.provider_id.title()} timed out."
        except Exception as e:
            return False, f"Error testing {self.provider_id.title()}: {str(e)}"

    async def list_models(self) -> List[ModelInfo]:
        """Lists models from /models endpoint, augmented with pricing and capability metadata."""
        url = f"{self.base_url}/models"
        models: List[ModelInfo] = []
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                res = await client.get(url, headers=self._get_headers())
                if res.status_code == 200:
                    data = res.json()
                    for item in data.get("data", []):
                        mid = item.get("id", "")
                        if not mid:
                            continue
                        mid_lower = mid.lower()

                        raw_size = item.get("size")
                        size_bytes = int(raw_size) if isinstance(raw_size, (int, float)) and raw_size > 0 else None
                        raw_caps = item.get("capabilities") or []
                        caps_set = {c.lower() for c in raw_caps if isinstance(c, str)}

                        if caps_set:
                            has_embedding = ("embedding" in caps_set) or ("embed" in mid_lower)
                            has_thinking = "thinking" in caps_set
                            has_completion = "completion" in caps_set
                            has_vision = "vision" in caps_set
                            has_tools = "tools" in caps_set
                            has_audio = "audio" in caps_set
                        else:
                            # Filter out non-generative categories and cloud audio/image generation-only models
                            if is_non_generative_category(mid) or any(
                                x in mid_lower for x in ("whisper", "dall-e", "transcribe")
                            ):
                                continue
                            has_embedding = False
                            has_thinking = self._heuristic_thinking_check(mid)
                            has_completion = True
                            has_vision = any(x in mid_lower for x in ("vision", "4o", "4.1", "claude", "vl", "visual"))
                            has_tools = True
                            has_audio = False

                        capabilities = ModelCapabilities(
                            completion=has_completion,
                            vision=has_vision,
                            tools=has_tools,
                            thinking=has_thinking,
                            audio=has_audio,
                            embedding=has_embedding,
                        )
                        if not capabilities.supports_generation:
                            continue

                        self._model_vision_cache[mid] = has_vision
                        self._model_tools_cache[mid] = has_tools
                        pricing = MODEL_PRICING.get(mid, {"input": 0.0, "output": 0.0})

                        models.append(
                            ModelInfo(
                                id=mid,
                                name=mid,
                                provider_id=self.provider_id,
                                family=self.provider_id,
                                parameter_size="Cloud API",
                                context_length=128000,
                                capabilities=capabilities,
                                cost_per_1m_input=pricing.get("input", 0.0),
                                cost_per_1m_output=pricing.get("output", 0.0),
                                is_local=False,
                                description=f"{self.provider_id.title()} Model",
                                size_bytes=size_bytes,
                            )
                        )
        except Exception:
            pass

        # If live fetch returned nothing, fallback to predefined known models
        if not models and self.default_models:
            return [m for m in self.default_models if m.capabilities.supports_generation]

        return models

    async def warmup_model(self, model: str, timeout_seconds: int = TIMEOUT_CLOUD_SECONDS) -> Tuple[bool, str]:
        """Tests cloud model readiness with a single token generation."""
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 1
        }
        start_time = time.time()
        try:
            async with httpx.AsyncClient(timeout=float(timeout_seconds)) as client:
                res = await client.post(url, headers=self._get_headers(), json=payload)
                elapsed = time.time() - start_time
                if res.status_code == 200:
                    return True, f"Model '{model}' verified in {elapsed:.2f}s"
                return False, f"Failed to connect to model '{model}' (HTTP {res.status_code}): {res.text[:120]}"
        except httpx.TimeoutException:
            return False, f"Cloud provider timed out after {timeout_seconds}s connecting to '{model}'."
        except Exception as e:
            return False, f"Connection error: {str(e)}"

    async def model_supports_vision(self, model_id: str) -> bool:
        """Checks cached cloud model metadata, default catalog, or vision heuristics."""
        if model_id in self._model_vision_cache:
            return self._model_vision_cache[model_id]
        for m in self.default_models:
            if m.id == model_id:
                self._model_vision_cache[model_id] = bool(m.capabilities.vision)
                return self._model_vision_cache[model_id]
        return self._heuristic_vision_check(model_id)

    async def model_supports_tools(self, model_id: str) -> bool:
        """Checks cached cloud model metadata, default catalog, or tool-calling heuristics."""
        if model_id in self._model_tools_cache:
            return self._model_tools_cache[model_id]
        for m in self.default_models:
            if m.id == model_id:
                self._model_tools_cache[model_id] = bool(m.capabilities.tools)
                return self._model_tools_cache[model_id]
        return self._heuristic_tools_check(model_id)

    async def generate_stream(
        self,
        messages: List[Message],
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> AsyncIterator[StreamChunk]:
        """Streams OpenAI-compatible chat completions including native tool calls."""
        url = f"{self.base_url}/chat/completions"

        has_images_in_payload = any(bool(m.images) for m in messages)
        supports_vision = (
            await self.model_supports_vision(model) if has_images_in_payload else False
        )
        use_tools = bool(tools) and (await self.model_supports_tools(model))

        formatted_messages = []
        for m in messages:
            if m.role == "tool":
                formatted_messages.append({
                    "role": "tool",
                    "tool_call_id": m.tool_call_id or "call_0",
                    "content": m.content,
                })
            elif m.role == "assistant" and m.tool_calls:
                formatted_messages.append({
                    "role": "assistant",
                    "content": m.content or None,
                    "tool_calls": [
                        {
                            "id": tc.get("id") or f"call_{i}",
                            "type": "function",
                            "function": {
                                "name": tc.get("name", ""),
                                "arguments": (
                                    json.dumps(tc.get("arguments"))
                                    if isinstance(tc.get("arguments"), dict)
                                    else str(tc.get("arguments") or "{}")
                                ),
                            },
                        }
                        for i, tc in enumerate(m.tool_calls)
                    ],
                })
            elif m.images and supports_vision:
                # Vision multimodal format
                content_parts: List[Dict[str, Any]] = [{"type": "text", "text": m.content}]
                for img_b64 in m.images:
                    content_parts.append({
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{img_b64}" if not img_b64.startswith("data:") else img_b64}
                    })
                formatted_messages.append({"role": m.role, "content": content_parts})
            else:
                formatted_messages.append({"role": m.role, "content": m.content})

        payload: Dict[str, Any] = {
            "model": model,
            "messages": formatted_messages,
            "stream": True,
            "temperature": temperature
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens
        if use_tools and tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        yield StreamChunk(event_type="status", content=f"Requesting {self.provider_id.title()} ({model})...")

        start_time = time.time()
        token_count = 0
        tool_call_accum: Dict[int, Dict[str, Any]] = {}

        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                async with client.stream("POST", url, headers=self._get_headers(), json=payload) as response:
                    if response.status_code != 200:
                        err_bytes = await response.aread()
                        yield StreamChunk(
                            event_type="error",
                            content=f"{self.provider_id.title()} Error (HTTP {response.status_code}): {err_bytes.decode('utf-8', errors='ignore')}"
                        )
                        return

                    async for line in response.aiter_lines():
                        line = line.strip()
                        if not line or not line.startswith("data: "):
                            continue
                        data_str = line[6:].strip()
                        if data_str == "[DONE]":
                            break

                        try:
                            chunk = json.loads(data_str)
                        except Exception:
                            continue

                        choices = chunk.get("choices", [])
                        if not choices:
                            continue

                        delta = choices[0].get("delta", {})

                        # Accumulate streamed OpenAI delta tool_calls
                        for raw_tc in (delta.get("tool_calls") or []):
                            tc_idx = int(raw_tc.get("index", 0))
                            entry = tool_call_accum.setdefault(
                                tc_idx,
                                {"id": raw_tc.get("id") or f"call_{tc_idx}", "name": "", "arguments_str": ""},
                            )
                            if raw_tc.get("id"):
                                entry["id"] = raw_tc["id"]
                            fn = raw_tc.get("function") or {}
                            if fn.get("name"):
                                entry["name"] += fn["name"]
                            if fn.get("arguments"):
                                entry["arguments_str"] += fn["arguments"]

                        # DeepSeek or OpenAI reasoning_content
                        reasoning = delta.get("reasoning_content") or delta.get("thinking")
                        if reasoning:
                            yield StreamChunk(event_type="thought_delta", content=reasoning)

                        text_delta = delta.get("content", "")
                        if text_delta:
                            token_count += 1
                            yield StreamChunk(event_type="content_delta", content=text_delta)

                    if tool_call_accum:
                        finalized_calls: List[Dict[str, Any]] = []
                        for idx in sorted(tool_call_accum.keys()):
                            entry = tool_call_accum[idx]
                            fn_name = str(entry.get("name") or "").strip()
                            if not fn_name:
                                continue
                            raw_args = entry.get("arguments_str") or "{}"
                            try:
                                parsed_args = json.loads(raw_args)
                            except Exception:
                                parsed_args = {}
                            finalized_calls.append({
                                "id": entry.get("id") or f"call_{idx}",
                                "name": fn_name,
                                "arguments": parsed_args if isinstance(parsed_args, dict) else {},
                            })
                        if finalized_calls:
                            yield StreamChunk(
                                event_type="tool_call",
                                metadata={"tool_calls": finalized_calls},
                            )

                    elapsed = time.time() - start_time
                    tokens_per_sec = (token_count / elapsed) if elapsed > 0 else 0

                    yield StreamChunk(
                        event_type="metadata",
                        content="",
                        metadata={
                            "model": model,
                            "provider": self.provider_id,
                            "elapsed_seconds": round(elapsed, 2),
                            "eval_tokens": token_count,
                            "tokens_per_second": round(tokens_per_sec, 1),
                            "done": True
                        }
                    )
        except Exception as e:
            yield StreamChunk(event_type="error", content=f"Cloud stream error: {str(e)}")


def create_cloud_provider(provider_id: str, base_url: str, api_key: Optional[str] = None) -> BaseProvider:
    """Factory creating appropriate provider instances with default known models."""
    default_models_map = {
        "openai": [
            ModelInfo(
                id="gpt-4o",
                name="gpt-4o",
                provider_id="openai",
                family="openai",
                parameter_size="Flagship",
                context_length=128000,
                capabilities=ModelCapabilities(completion=True, vision=True, tools=True),
                cost_per_1m_input=2.50,
                cost_per_1m_output=10.00,
                description="OpenAI flagship multimodal intelligence"
            ),
            ModelInfo(
                id="gpt-4o-mini",
                name="gpt-4o-mini",
                provider_id="openai",
                family="openai",
                parameter_size="Mini",
                context_length=128000,
                capabilities=ModelCapabilities(completion=True, vision=True, tools=True),
                cost_per_1m_input=0.15,
                cost_per_1m_output=0.60,
                description="Fast and cheap everyday model"
            ),
            ModelInfo(
                id="o3-mini",
                name="o3-mini",
                provider_id="openai",
                family="openai",
                parameter_size="Reasoning",
                context_length=200000,
                capabilities=ModelCapabilities(completion=True, thinking=True),
                cost_per_1m_input=1.10,
                cost_per_1m_output=4.40,
                description="Cost-effective reasoning model"
            )
        ],
        "groq": [
            ModelInfo(
                id="llama-3.3-70b-versatile",
                name="llama-3.3-70b-versatile",
                provider_id="groq",
                family="llama3",
                parameter_size="70B",
                context_length=128000,
                capabilities=ModelCapabilities(completion=True, tools=True),
                cost_per_1m_input=0.59,
                cost_per_1m_output=0.79,
                description="Fast high-intelligence reasoning on Groq LPU"
            ),
            ModelInfo(
                id="llama-3.1-8b-instant",
                name="llama-3.1-8b-instant",
                provider_id="groq",
                family="llama3",
                parameter_size="8B",
                context_length=128000,
                capabilities=ModelCapabilities(completion=True),
                cost_per_1m_input=0.05,
                cost_per_1m_output=0.08,
                description="Near-instant responses for simple prompts"
            )
        ],
        "deepseek": [
            ModelInfo(
                id="deepseek-chat",
                name="deepseek-chat",
                provider_id="deepseek",
                family="deepseek",
                parameter_size="671B MoE",
                context_length=64000,
                capabilities=ModelCapabilities(completion=True, tools=True),
                cost_per_1m_input=0.14,
                cost_per_1m_output=0.28,
                description="DeepSeek-V3 general reasoning"
            ),
            ModelInfo(
                id="deepseek-reasoner",
                name="deepseek-reasoner",
                provider_id="deepseek",
                family="deepseek",
                parameter_size="671B MoE",
                context_length=64000,
                capabilities=ModelCapabilities(completion=True, thinking=True),
                cost_per_1m_input=0.55,
                cost_per_1m_output=2.19,
                description="DeepSeek-R1 deep chain-of-thought model"
            )
        ]
    }

    defaults = default_models_map.get(provider_id, [])
    return OpenAICompatibleProvider(
        provider_id=provider_id,
        base_url=base_url,
        api_key=api_key,
        default_models=defaults
    )
