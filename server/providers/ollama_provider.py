"""
Ollama Provider integration for local LLM inference.
"""

import asyncio
import json
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple
from urllib.parse import urlparse
import httpx

from server.config.settings import TIMEOUT_LOCAL_SECONDS
from server.providers.base import (
    BaseProvider,
    Message,
    ModelCapabilities,
    ModelInfo,
    StreamChunk,
    is_non_generative_category,
)


class OllamaProvider(BaseProvider):
    """Provider implementation for local Ollama instance."""

    def __init__(self, base_url: str = "http://localhost:11434", api_key: Optional[str] = None):
        super().__init__(provider_id="ollama", base_url=base_url, api_key=api_key)
        self._model_vision_cache: Dict[str, bool] = {}
        self._model_tools_cache: Dict[str, bool] = {}

    def _async_client(self, timeout: float) -> httpx.AsyncClient:
        host = (urlparse(self.base_url).hostname or "").strip().lower()
        is_loopback = host in ("localhost", "127.0.0.1", "::1")
        return httpx.AsyncClient(timeout=timeout, trust_env=not is_loopback)

    async def test_connection(self) -> Tuple[bool, str]:
        """Tests connectivity by querying the Ollama /api/version or /api/tags endpoint."""
        url = f"{self.base_url}/api/tags"
        try:
            async with self._async_client(5.0) as client:
                res = await client.get(url)
                if res.status_code == 200:
                    data = res.json()
                    model_count = len(data.get("models", []))
                    return True, f"Connected to Ollama ({model_count} models found at {self.base_url})"
                return False, f"Ollama returned HTTP status {res.status_code}"
        except httpx.ConnectError:
            return False, f"Could not connect to Ollama at {self.base_url}. Is Ollama running?"
        except httpx.TimeoutException:
            return False, f"Connection to Ollama at {self.base_url} timed out."
        except Exception as e:
            return False, f"Error connecting to Ollama: {str(e)}"

    async def list_models(self) -> List[ModelInfo]:
        """
        Lists generative models from Ollama.
        Filters out non-generative models (e.g. embeddings, decision/classifier models)
        that support neither thinking nor completion capabilities.
        """
        url = f"{self.base_url}/api/tags"
        models: List[ModelInfo] = []
        try:
            async with self._async_client(10.0) as client:
                res = await client.get(url)
                if res.status_code != 200:
                    return []
                data = res.json()
                for item in data.get("models", []):
                    name = item.get("name", "")
                    if not name:
                        continue

                    details = item.get("details", {})
                    raw_size = item.get("size")
                    size_bytes = int(raw_size) if isinstance(raw_size, (int, float)) and raw_size > 0 else None

                    raw_caps = item.get("capabilities") or []
                    has_projector_info = False

                    if not raw_caps:
                        try:
                            show_res = await client.post(
                                f"{self.base_url}/api/show",
                                json={"name": name},
                            )
                            if show_res.status_code == 200:
                                show_data = show_res.json()
                                raw_caps = show_data.get("capabilities") or []
                                has_projector_info = "projector_info" in show_data
                        except Exception:
                            pass

                    caps_set = {c.lower() for c in raw_caps if isinstance(c, str)}

                    if caps_set:
                        has_embedding = ("embedding" in caps_set) or ("embed" in name.lower())
                        has_thinking = "thinking" in caps_set
                        has_completion = "completion" in caps_set
                        has_vision = ("vision" in caps_set) or has_projector_info
                        has_tools = "tools" in caps_set
                        has_audio = "audio" in caps_set
                    else:
                        has_embedding = ("embed" in name.lower()) or ("embedding" in name.lower())
                        is_non_gen = has_embedding or is_non_generative_category(name)
                        has_thinking = False if is_non_gen else self._heuristic_thinking_check(name)
                        has_completion = not is_non_gen
                        has_vision = has_projector_info or self._heuristic_vision_check(name)
                        has_tools = False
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

                    self._model_vision_cache[name] = has_vision
                    self._model_tools_cache[name] = has_tools

                    param_size = details.get("parameter_size", "Unknown")
                    if param_size == "Unknown" and ":" in name:
                        tag = name.split(":")[-1]
                        if any(tag.lower().endswith(x) for x in ["b", "m", "e4b"]):
                            param_size = tag.upper()

                    context_len = details.get("context_length", 8192)
                    quant = details.get("quantization_level", "N/A")
                    family = details.get("family", "generic")

                    model_info = ModelInfo(
                        id=name,
                        name=name,
                        provider_id="ollama",
                        family=family,
                        parameter_size=param_size,
                        context_length=context_len,
                        quantization=quant,
                        capabilities=capabilities,
                        cost_per_1m_input=0.0,
                        cost_per_1m_output=0.0,
                        is_local=True,
                        size_bytes=size_bytes,
                    )
                    size_note = f", {model_info.size_display}" if size_bytes else ""
                    model_info.description = (
                        f"Local Ollama model ({param_size}{size_note}, quant: {quant}, ctx: {context_len:,})"
                    )
                    models.append(model_info)
        except Exception:
            return []
        return models

    async def warmup_model(self, model: str, timeout_seconds: int = TIMEOUT_LOCAL_SECONDS) -> Tuple[bool, str]:
        """
        Loads the model into memory and verifies it is ready.
        Times out after timeout_seconds (default 3 minutes for local backend).
        """
        url = f"{self.base_url}/api/chat"
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "ping"}],
            "stream": False,
            "options": {"num_predict": 1}
        }
        start_time = time.time()
        try:
            async with self._async_client(float(timeout_seconds)) as client:
                res = await client.post(url, json=payload)
                elapsed = time.time() - start_time
                if res.status_code == 200:
                    return True, f"Model '{model}' loaded successfully in {elapsed:.1f}s"
                return False, f"Model load returned HTTP status {res.status_code}: {res.text}"
        except httpx.TimeoutException:
            return False, f"Model load timed out after {timeout_seconds} seconds ({timeout_seconds//60} min)."
        except Exception as e:
            return False, f"Failed to warm up model '{model}': {str(e)}"

    async def model_supports_vision(self, model_id: str) -> bool:
        """Checks Ollama capabilities cache or /api/show projector metadata for vision support."""
        if model_id in self._model_vision_cache:
            return self._model_vision_cache[model_id]

        url = f"{self.base_url}/api/show"
        try:
            async with self._async_client(5.0) as client:
                res = await client.post(url, json={"name": model_id})
                if res.status_code == 200:
                    data = res.json()
                    caps = data.get("capabilities", [])
                    if caps:
                        supports = ("vision" in caps) or ("projector_info" in data)
                    else:
                        supports = ("projector_info" in data) or self._heuristic_vision_check(model_id)
                    self._model_vision_cache[model_id] = supports
                    return supports
        except Exception:
            pass

        return self._heuristic_vision_check(model_id)

    async def model_supports_tools(self, model_id: str) -> bool:
        """Checks cached Ollama capabilities or /api/show metadata for native tool support."""
        if model_id in self._model_tools_cache:
            return self._model_tools_cache[model_id]

        url = f"{self.base_url}/api/show"
        try:
            async with self._async_client(5.0) as client:
                res = await client.post(url, json={"name": model_id})
                if res.status_code == 200:
                    data = res.json()
                    caps = {c.lower() for c in (data.get("capabilities") or []) if isinstance(c, str)}
                    supports = "tools" in caps if caps else False
                    self._model_tools_cache[model_id] = supports
                    return supports
        except Exception:
            pass
        return False

    async def generate_stream(
        self,
        messages: List[Message],
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> AsyncIterator[StreamChunk]:
        """
        Streams completions from Ollama with thought_delta, content_delta, and tool_call events.
        """
        url = f"{self.base_url}/api/chat"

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
                    "content": m.content,
                    "tool_name": m.name or "",
                })
            elif m.role == "assistant" and m.tool_calls:
                formatted_messages.append({
                    "role": "assistant",
                    "content": m.content or "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": tc.get("name", ""),
                                "arguments": tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {},
                            }
                        }
                        for tc in m.tool_calls
                    ],
                })
            else:
                msg_dict: Dict[str, Any] = {"role": m.role, "content": m.content}
                if m.images and supports_vision:
                    msg_dict["images"] = m.images
                formatted_messages.append(msg_dict)

        options: Dict[str, Any] = {"temperature": temperature}
        if max_tokens:
            options["num_predict"] = max_tokens

        payload: Dict[str, Any] = {
            "model": model,
            "messages": formatted_messages,
            "stream": True,
            "options": options
        }
        if use_tools and tools:
            payload["tools"] = tools

        yield StreamChunk(event_type="status", content=f"Connecting to model '{model}'...")

        start_time = time.time()
        total_eval_tokens = 0
        in_thinking_tag = False
        collected_tool_calls: List[Dict[str, Any]] = []

        try:
            async with self._async_client(120.0) as client:
                async with client.stream("POST", url, json=payload) as response:
                    if response.status_code != 200:
                        err_text = await response.aread()
                        yield StreamChunk(
                            event_type="error",
                            content=f"Ollama API Error ({response.status_code}): {err_text.decode('utf-8', errors='ignore')}"
                        )
                        return

                    async for line in response.aiter_lines():
                        if not line:
                            continue
                        try:
                            data = json.loads(line)
                        except Exception:
                            continue

                        # Check for thinking field, tool calls, or content
                        msg = data.get("message", {})
                        raw_tcs = msg.get("tool_calls") or []
                        if isinstance(raw_tcs, list) and raw_tcs:
                            for raw_tc in raw_tcs:
                                fn = (raw_tc or {}).get("function") or {}
                                fn_name = str(fn.get("name") or "").strip()
                                if not fn_name:
                                    continue
                                raw_args = fn.get("arguments")
                                if isinstance(raw_args, str):
                                    try:
                                        parsed_args = json.loads(raw_args)
                                    except Exception:
                                        parsed_args = {}
                                elif isinstance(raw_args, dict):
                                    parsed_args = raw_args
                                else:
                                    parsed_args = {}
                                collected_tool_calls.append({
                                    "id": f"ollama_call_{len(collected_tool_calls)}",
                                    "name": fn_name,
                                    "arguments": parsed_args if isinstance(parsed_args, dict) else {},
                                })

                        thinking_content = msg.get("thinking")
                        text_content = msg.get("content", "")

                        if thinking_content:
                            yield StreamChunk(event_type="thought_delta", content=thinking_content)

                        if text_content:
                            # Also check for inline <thought> or <think> tags if model produces them in content
                            if "<think>" in text_content or "<thought>" in text_content:
                                in_thinking_tag = True
                                cleaned = text_content.replace("<think>", "").replace("<thought>", "")
                                if cleaned:
                                    yield StreamChunk(event_type="thought_delta", content=cleaned)
                            elif "</think>" in text_content or "</thought>" in text_content:
                                in_thinking_tag = False
                                parts = text_content.replace("</think>", "</thought>").split("</thought>")
                                if parts[0]:
                                    yield StreamChunk(event_type="thought_delta", content=parts[0])
                                if len(parts) > 1 and parts[1]:
                                    yield StreamChunk(event_type="content_delta", content=parts[1])
                            else:
                                if in_thinking_tag:
                                    yield StreamChunk(event_type="thought_delta", content=text_content)
                                else:
                                    yield StreamChunk(event_type="content_delta", content=text_content)

                        if data.get("done", False):
                            if collected_tool_calls:
                                yield StreamChunk(
                                    event_type="tool_call",
                                    metadata={"tool_calls": collected_tool_calls},
                                )
                            elapsed = time.time() - start_time
                            prompt_tokens = data.get("prompt_eval_count", 0)
                            eval_tokens = data.get("eval_count", 0)
                            eval_duration_ns = data.get("eval_duration", 0)
                            tokens_per_sec = (eval_tokens / (eval_duration_ns / 1e9)) if eval_duration_ns > 0 else (eval_tokens / elapsed if elapsed > 0 else 0)

                            yield StreamChunk(
                                event_type="metadata",
                                content="",
                                metadata={
                                    "model": model,
                                    "provider": "ollama",
                                    "elapsed_seconds": round(elapsed, 2),
                                    "prompt_tokens": prompt_tokens,
                                    "eval_tokens": eval_tokens,
                                    "tokens_per_second": round(tokens_per_sec, 1),
                                    "done": True
                                }
                            )
        except httpx.ConnectError:
            yield StreamChunk(event_type="error", content=f"Connection lost to Ollama at {self.base_url}")
        except Exception as e:
            yield StreamChunk(event_type="error", content=f"Streaming error: {str(e)}")
