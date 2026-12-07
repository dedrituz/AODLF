"""
Central Backend Orchestrator & Decision Engine.
Implements the end-to-end request lifecycle:
Attachment Ingestion (OCR/Vision/Document RAG + Dynamic Image Registry)
-> Hybrid Retrieval -> Vision-Capability-Aware Routing & Low-Density Safeguard
-> Dual-Layer Modality Projection & Compaction -> Streaming Inference (with Hierarchical Delegation & Vision Self-Promotion)
-> Episodic Indexing.
"""

import asyncio
from dataclasses import dataclass
import inspect
import json
from pathlib import Path
import re
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional, Set, Tuple

from server.config.settings import (
    DEFAULT_SYSTEM_PROMPT,
    RAG_TOP_K_DOC_CHUNKS,
    RAG_TOP_K_EPISODIC,
    TEXT_DENSITY_OCR_THRESHOLD,
)
from server.core.background_tasks import BackgroundIntelligence
from server.core.context_manager import ContextManager
from server.multimodal.context_formatter import AnnotatedContextObject
from server.multimodal.doc_loader import DocumentLoader, PathValidationError
from server.multimodal.image_store import ImageArtifact, ImageRegistry
from server.multimodal.media_router import MediaRouter, MediaRoutingResult
from server.providers.base import BaseProvider, Message, StreamChunk
from server.providers.manager import ProviderManager
from server.rag.engine import DocumentIngestionReport, RAGEngine
from server.routing.hierarchy import (
    ATTACH_IMAGE_DIRECTIVE_RE,
    DelegationDirective,
    HierarchicalModelController,
    could_be_directive_prefix,
    parse_attach_image_directive,
    parse_delegate_directive,
)
from server.routing.router import IntelligentRouter, RoutingDecision
from server.routing.smart_assignment import TierAssignment


LowDensityCallback = Callable[[List[Dict[str, Any]], str, Optional[str]], Awaitable[str]]


@dataclass
class SessionState:
    session_id: str = "default"
    title: str = "New Conversation"
    active_provider_id: str = "ollama"
    active_mode: str = "smart_routing"  # "smart_routing" or "manual_override"
    learning_mode: str = "exploration"  # "exploration" or "classroom"
    override_model: Optional[str] = None
    has_vision_model: bool = False
    turn_count: int = 0
    total_tokens_used: int = 0
    system_prompt: str = DEFAULT_SYSTEM_PROMPT


class BackendOrchestrator:
    """Central Decision Engine and Execution Orchestrator."""

    def __init__(
        self,
        provider_manager: Optional[ProviderManager] = None,
        context_manager: Optional[ContextManager] = None,
        rag_engine: Optional[RAGEngine] = None,
        image_registry: Optional[ImageRegistry] = None,
    ):
        self.provider_manager = provider_manager or ProviderManager()
        self.rag_engine = rag_engine or RAGEngine()
        if context_manager is not None:
            self.context_manager = context_manager
            if self.context_manager.rag_engine is None:
                self.context_manager.rag_engine = self.rag_engine
            self.image_registry = image_registry or self.context_manager.image_registry
            self.context_manager.image_registry = self.image_registry
        else:
            self.image_registry = image_registry or ImageRegistry()
            self.context_manager = ContextManager(
                rag_engine=self.rag_engine,
                image_registry=self.image_registry,
            )

        self.media_router = MediaRouter()
        self.tier_assignment: Optional[TierAssignment] = None
        self.router: Optional[IntelligentRouter] = None
        self.session_state = SessionState()

    def configure_session(
        self,
        provider_id: str,
        tier_assignment: TierAssignment,
        override_model: Optional[str] = None,
        system_prompt: Optional[str] = None,
        learning_mode: Optional[str] = None,
    ) -> None:
        """Configures the current session with provider, routing assignments, and modes."""
        self.session_state.active_provider_id = provider_id
        self.tier_assignment = tier_assignment
        self.session_state.has_vision_model = bool(tier_assignment.vision_model)
        self.session_state.override_model = override_model
        if system_prompt:
            self.session_state.system_prompt = system_prompt
        if learning_mode:
            self.set_learning_mode(learning_mode)
        else:
            self.context_manager.set_learning_mode(self.session_state.learning_mode)
        self.context_manager.set_system_prompt(self.session_state.system_prompt)
        self.router = IntelligentRouter(
            tier_assignment=tier_assignment,
            override_model=override_model,
            embedder=self.rag_engine.embedder,
        )

    def set_learning_mode(self, mode: str) -> str:
        """Switches between open-domain 'exploration' and strict RAG 'classroom' mode."""
        self.context_manager.set_learning_mode(mode)
        self.session_state.learning_mode = self.context_manager.learning_mode
        return self.session_state.learning_mode

    def extract_file_paths(self, input_text: str) -> List[str]:
        """Extracts quoted or unquoted file path references from user input."""
        paths: List[str] = []

        quoted = re.findall(r'["\']([^"\']+\.[a-zA-Z0-9]+)["\']', input_text)
        for p in quoted:
            if p not in paths:
                paths.append(p)

        unquoted = re.findall(
            r'(?:[a-zA-Z]:\\[^\s"\']+|\.\.?[\\/][^\s"\']+|(?:^|\s)(/[^\s"\']+\.[a-zA-Z0-9]+))',
            input_text,
        )
        for raw in unquoted:
            cleaned = raw.strip().rstrip(".,;:!?)")
            if cleaned and cleaned not in paths:
                paths.append(cleaned)

        return paths

    @staticmethod
    def strip_file_paths_from_query(input_text: str, raw_paths: List[str]) -> str:
        """Removes literal file path strings from prompt text for clean semantic querying."""
        cleaned = input_text
        for p in raw_paths:
            cleaned = cleaned.replace(f'"{p}"', " ").replace(f"'{p}'", " ").replace(p, " ")
        return re.sub(r"\s+", " ", cleaned).strip()

    async def _index_ocr_artifact_to_rag(self, artifact: ImageArtifact) -> Optional[str]:
        """Indexes readable OCR text from an ImageArtifact into RAG and returns its doc_id."""
        if not artifact.has_readable_ocr:
            return None
        ocr_ctx = AnnotatedContextObject(
            type="media_context",
            source=str(artifact.file_path),
            method="OCR",
            confidence=artifact.ocr_confidence,
            content=f"[IMAGE_OCR_START]\n{artifact.ocr_text}\n[IMAGE_OCR_END]",
            metadata={
                "text_density": artifact.text_density,
                "file_type": "image_ocr",
                "image_id": artifact.image_id,
            },
        )
        report = await self.rag_engine.ingest_document(ocr_ctx)
        return report.doc_id

    async def ingest_file_standalone(self, raw_path: str) -> Tuple[Optional[DocumentIngestionReport], str]:
        """
        Validates, parses (DocumentLoader or OCR), and indexes a single file into RAG.
        Shared by both CLI `/attach` and FastAPI `/api/rag/ingest`.
        """
        resolved = DocumentLoader.validate_and_resolve_path(raw_path)
        if DocumentLoader.is_image(resolved):
            density = self.media_router.estimate_text_density(resolved)
            extracted, conf, engine_name = await self.media_router.extract_ocr_for_image(resolved)
            artifact = ImageArtifact(
                image_id=ImageRegistry.make_image_id(resolved),
                file_path=resolved,
                file_name=resolved.name,
                base64_data=DocumentLoader.encode_image_base64(resolved),
                text_density=density,
                original_method="OCR",
                turn_index=self.session_state.turn_count,
                ocr_text=extracted,
                ocr_confidence=conf,
                ocr_engine_name=engine_name,
                low_density_ocr_confirmed=density < TEXT_DENSITY_OCR_THRESHOLD,
            )
            registered = self.image_registry.register(artifact)
            if not registered.has_readable_ocr:
                return None, (
                    f"Image '{resolved.name}' registered ({registered.image_id}, density {density:.1%}), "
                    "but no OCR-readable text was extracted for vector indexing."
                )
            ocr_ctx = AnnotatedContextObject(
                type="media_context",
                source=str(resolved),
                method="OCR",
                confidence=conf,
                content=extracted,
                metadata={
                    "file_type": "image_ocr",
                    "text_density": density,
                    "image_id": registered.image_id,
                },
            )
            report = await self.rag_engine.ingest_document(ocr_ctx)
            return report, (
                f"OCR ({engine_name}) & RAG indexed '{resolved.name}' "
                f"(id: {registered.image_id}, density: {density:.1%})"
            )

        doc_ctx = await DocumentLoader.load_document_async(resolved)
        report = await self.rag_engine.ingest_document(doc_ctx)
        cache_note = "cached" if report.cached else "newly indexed"
        return report, (
            f"Indexed '{report.file_name}' ({report.chunk_count} chunks, "
            f"~{report.total_tokens:,} tokens, {cache_note} via {report.embedding_model})"
        )

    async def _stage_image_attachment(
        self,
        resolved_file: Path,
        query_text: str,
        turn_index: int,
    ) -> Tuple[ImageArtifact, MediaRoutingResult]:
        """Evaluates modality, encodes base64 once, and stages an ImageArtifact before commit."""
        media_res: MediaRoutingResult = await self.media_router.decide_route(
            image_path=resolved_file,
            user_prompt=query_text,
            has_vision_model=self.session_state.has_vision_model,
        )
        base64_data = DocumentLoader.encode_image_base64(resolved_file)
        artifact = ImageArtifact(
            image_id=ImageRegistry.make_image_id(resolved_file),
            file_path=resolved_file,
            file_name=resolved_file.name,
            base64_data=base64_data,
            text_density=media_res.text_density,
            original_method=media_res.method,
            turn_index=turn_index,
            ocr_text=media_res.extracted_text if media_res.method == "OCR" else None,
            ocr_confidence=media_res.confidence if media_res.method == "OCR" else 0.0,
            ocr_engine_name=media_res.engine_name if media_res.method == "OCR" else None,
        )
        return artifact, media_res

    def _promote_matching_ocr_images(self, prompt_text: str) -> List[ImageArtifact]:
        """Promotes OCR-only images to direct Vision when the user explicitly requests visual inspection."""
        ocr_only = self.image_registry.get_ocr_only_images()
        if not ocr_only:
            return []

        lower = prompt_text.lower()
        explicit_matches = [
            art
            for art in ocr_only
            if art.file_name.lower() in lower
            or Path(art.file_name).stem.lower() in lower
            or art.image_id.lower() in lower
        ]
        targets = explicit_matches if explicit_matches else (ocr_only if len(ocr_only) == 1 else [ocr_only[-1]])
        promoted: List[ImageArtifact] = []
        for art in targets:
            self.image_registry.promote_to_vision(art.image_id)
            promoted.append(art)
        return promoted

    def _promote_images_for_delegation(self, target_ref: Optional[str]) -> List[ImageArtifact]:
        """Promotes requested or OCR-only session images to direct vision attachments for a vision hop."""
        if target_ref is None or target_ref.strip().lower() == "all":
            ocr_list = self.image_registry.get_ocr_only_images()
            if ocr_list:
                for art in ocr_list:
                    self.image_registry.promote_to_vision(art.image_id)
                return ocr_list
            return self.image_registry.get_all()

        art = self.image_registry.promote_to_vision(target_ref)
        if art is not None:
            return [art]

        ocr_list = self.image_registry.get_ocr_only_images()
        if ocr_list:
            for item in ocr_list:
                self.image_registry.promote_to_vision(item.image_id)
            return ocr_list
        return self.image_registry.get_all()

    async def _stream_with_hierarchical_interceptor(
        self,
        provider: BaseProvider,
        hierarchy: HierarchicalModelController,
        build_messages_fn: Callable[[bool, List[Any], List[str]], List[Message]],
        allow_self_promote: bool,
        available_tools: Optional[List[Dict[str, Any]]] = None,
        tool_executor: Optional[Callable[[str, Dict[str, Any]], Awaitable[Dict[str, Any]]]] = None,
        max_tool_rounds: int = 4,
        mcp_trace: Optional[Dict[str, Any]] = None,
        user_status: str = "active",
    ) -> AsyncIterator[Tuple[StreamChunk, List[ImageArtifact]]]:
        """
        Streams LLM output while handling:
        - [[ATTACH_IMAGE:<id>]] for vision self-promotion,
        - [[DELEGATE:<tier>[:<ref>][|<reason>]]] for DAG-enforced hierarchical switching, and
        - Native model-initiated MCP tool calls (strictly for tool-capable models).
        Yields (chunk, promoted_artifacts).
        """
        handoff_notes: List[str] = []
        tool_messages: List[Message] = []
        self_promotions_done = 0
        blocked_retries = 0
        disable_directives_once = False
        tool_rounds = 0
        unsupported_tools_warned = False
        tool_hint_added = False

        if mcp_trace is not None:
            mcp_trace.setdefault(
                "tools_offered",
                [t["function"]["name"] for t in (available_tools or []) if isinstance(t, dict) and t.get("function")],
            )
            mcp_trace.setdefault("model_supports_tools", None)
            mcp_trace.setdefault("tool_calls", [])
            web_offered = any(
                (t.get("function") or {}).get("name") == "web_search" for t in (available_tools or [])
            )
            mcp_trace.setdefault(
                "web_search",
                {"enabled": web_offered, "queries": [], "sources": [], "error": None},
            )

        max_iterations = 5 + max(0, int(max_tool_rounds or 0))
        for _iteration in range(max_iterations):
            is_recovery_pass = disable_directives_once
            allowed_targets = [] if is_recovery_pass else hierarchy.get_allowed_targets()
            disable_directives_once = False

            supports_tools = False
            if available_tools and tool_executor:
                try:
                    supports_tools = await provider.model_supports_tools(hierarchy.current_model)
                except Exception:
                    supports_tools = False
                if mcp_trace is not None:
                    mcp_trace["model_supports_tools"] = supports_tools
                if not supports_tools and not unsupported_tools_warned:
                    unsupported_tools_warned = True
                    yield (
                        StreamChunk(
                            event_type="status",
                            content=(
                                f"Model '{hierarchy.current_model}' does not support native tool calling; "
                                "answering without MCP tools."
                            ),
                        ),
                        [],
                    )

            tools_for_call = (
                available_tools
                if (available_tools and tool_executor and supports_tools and tool_rounds < max_tool_rounds)
                else None
            )
            if tools_for_call and not tool_hint_added:
                tool_hint_added = True
                handoff_notes.append(
                    "You have access to MCP tools. Only invoke a tool when fresh external info or a page read helps; "
                    "draft concise, focused queries (do not paste the whole conversation) and cite titles and URLs returned."
                )

            can_intercept_attach = (
                allow_self_promote
                and hierarchy.current_supports_vision
                and bool(self.image_registry.get_ocr_only_images())
                and self_promotions_done < 1
            )
            can_intercept = (
                bool(allowed_targets)
                or can_intercept_attach
                or (hierarchy.allow_switching and not is_recovery_pass and blocked_retries < 1)
            )

            messages = build_messages_fn(
                hierarchy.current_supports_vision,
                allowed_targets,
                handoff_notes,
            ) + tool_messages

            prefix_buf = ""
            turn_text_so_far = ""
            committed = not can_intercept
            intercepted_attach_id: Optional[str] = None
            intercepted_delegate: Optional[DelegationDirective] = None
            pending_tool_calls: List[Dict[str, Any]] = []
            pending_metadata: Optional[StreamChunk] = None

            gen_kwargs: Dict[str, Any] = {"messages": messages, "model": hierarchy.current_model}
            if tools_for_call is not None:
                try:
                    if "tools" in inspect.signature(provider.generate_stream).parameters:
                        gen_kwargs["tools"] = tools_for_call
                except (TypeError, ValueError):
                    gen_kwargs["tools"] = tools_for_call

            async for chunk in provider.generate_stream(**gen_kwargs):
                if chunk.event_type == "content_delta":
                    turn_text_so_far += chunk.content
                    if committed:
                        yield chunk, []
                        continue

                    prefix_buf += chunk.content
                    if could_be_directive_prefix(prefix_buf):
                        continue

                    parsed_delegate = parse_delegate_directive(prefix_buf)
                    if parsed_delegate is not None:
                        intercepted_delegate = parsed_delegate
                        break

                    parsed_attach = parse_attach_image_directive(prefix_buf)
                    if parsed_attach is not None:
                        intercepted_attach_id = parsed_attach
                        break

                    committed = True
                    yield StreamChunk(event_type="content_delta", content=prefix_buf), []
                    prefix_buf = ""
                elif chunk.event_type == "tool_call":
                    pending_tool_calls = list((chunk.metadata or {}).get("tool_calls") or [])
                elif chunk.event_type == "metadata":
                    pending_metadata = chunk
                else:
                    yield chunk, []

            if pending_tool_calls and tool_executor and tool_rounds < max_tool_rounds:
                tool_rounds += 1
                tool_messages.append(
                    Message(
                        role="assistant",
                        content=turn_text_so_far,
                        tool_calls=pending_tool_calls,
                    )
                )
                for tc in pending_tool_calls:
                    tc_name = str(tc.get("name") or "").strip()
                    tc_args = tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {}
                    tc_id = str(tc.get("id") or f"call_{tool_rounds}_{tc_name}")
                    yield (
                        StreamChunk(
                            event_type="status",
                            content=f"MCP Tool Call [{tc_name}]: {json.dumps(tc_args, ensure_ascii=False)}",
                        ),
                        [],
                    )
                    tool_res = await tool_executor(tc_name, tc_args)
                    raw_data = tool_res.get("data") if isinstance(tool_res.get("data"), dict) else {}
                    raw_results = raw_data.get("results") if isinstance(raw_data.get("results"), list) else []

                    if mcp_trace is not None:
                        err_detail = None
                        if not tool_res.get("ok"):
                            err_detail = str(raw_data.get("error") or tool_res.get("text") or "Tool error")[:200]
                        mcp_trace["tool_calls"].append(
                            {
                                "tool": tc_name,
                                "server_id": tool_res.get("server_id", ""),
                                "arguments": tc_args,
                                "ok": bool(tool_res.get("ok")),
                                "results_count": len(raw_results),
                                **({"error": err_detail} if err_detail else {}),
                            }
                        )
                        if tc_name == "web_search":
                            ws_trace = mcp_trace["web_search"]
                            ws_trace["enabled"] = True
                            q = str(raw_data.get("query") or tc_args.get("query") or "").strip()
                            if q and q not in ws_trace["queries"]:
                                ws_trace["queries"].append(q)
                            existing_urls = {s.get("url") for s in ws_trace["sources"] if isinstance(s, dict)}
                            for src in raw_results:
                                if isinstance(src, dict) and src.get("url") and src.get("url") not in existing_urls:
                                    ws_trace["sources"].append(src)
                                    existing_urls.add(src.get("url"))
                            if not tool_res.get("ok"):
                                ws_trace["error"] = raw_data.get("error") or tool_res.get("text")

                    tool_output_text = tool_res.get("text") or json.dumps(raw_data or {}, ensure_ascii=False)
                    tool_messages.append(
                        Message(
                            role="tool",
                            content=tool_output_text,
                            tool_call_id=tc_id,
                            name=tc_name,
                        )
                    )
                continue

            if not intercepted_delegate and not intercepted_attach_id and not committed and prefix_buf:
                parsed_delegate = parse_delegate_directive(prefix_buf)
                parsed_attach = parse_attach_image_directive(prefix_buf)
                if parsed_delegate is not None:
                    intercepted_delegate = parsed_delegate
                elif parsed_attach is not None:
                    intercepted_attach_id = parsed_attach
                else:
                    yield StreamChunk(event_type="content_delta", content=prefix_buf), []
                    prefix_buf = ""
                    committed = True

            if intercepted_attach_id is not None:
                if hierarchy.current_supports_vision and self_promotions_done < 1:
                    promoted_list: List[ImageArtifact] = []
                    if intercepted_attach_id.lower() == "all":
                        ocr_list = self.image_registry.get_ocr_only_images()
                        for art in ocr_list:
                            self.image_registry.promote_to_vision(art.image_id)
                            promoted_list.append(art)
                    else:
                        promoted_art = self.image_registry.promote_to_vision(intercepted_attach_id)
                        if promoted_art is not None:
                            promoted_list.append(promoted_art)

                    if promoted_list:
                        self_promotions_done += 1
                        yield (
                            StreamChunk(
                                event_type="status",
                                content=(
                                    f"Vision model requested extra visual context — directly attaching "
                                    f"'{promoted_list[0].file_name}' ({promoted_list[0].image_id}) and re-evaluating..."
                                ),
                            ),
                            promoted_list,
                        )
                        continue

                    if prefix_buf:
                        yield StreamChunk(event_type="content_delta", content=prefix_buf), []
                    if pending_metadata is not None:
                        yield pending_metadata, []
                    return

                if not hierarchy.current_supports_vision and hierarchy.can_switch_to("vision")[0]:
                    intercepted_delegate = DelegationDirective(
                        target_tier="vision",
                        target_ref=intercepted_attach_id,
                        reason="Model requested direct image pixels",
                    )
                else:
                    if prefix_buf:
                        yield StreamChunk(event_type="content_delta", content=prefix_buf), []
                    if pending_metadata is not None:
                        yield pending_metadata, []
                    return

            if intercepted_delegate is not None:
                if (
                    intercepted_delegate.target_tier == "vision"
                    and hierarchy.current_supports_vision
                    and self_promotions_done < 1
                    and self.image_registry.get_ocr_only_images()
                ):
                    promoted_arts = self._promote_images_for_delegation(intercepted_delegate.target_ref)
                    if promoted_arts:
                        self_promotions_done += 1
                        yield (
                            StreamChunk(
                                event_type="status",
                                content=(
                                    f"Vision model requested extra visual context — directly attaching "
                                    f"'{promoted_arts[0].file_name}' ({promoted_arts[0].image_id}) and re-evaluating..."
                                ),
                            ),
                            promoted_arts,
                        )
                        continue

                allowed, target_model, check_reason = hierarchy.can_switch_to(
                    intercepted_delegate.target_tier
                )
                if allowed and target_model:
                    promoted_arts: List[ImageArtifact] = []
                    if intercepted_delegate.target_tier == "vision":
                        promoted_arts = self._promote_images_for_delegation(
                            intercepted_delegate.target_ref
                        )

                    new_supports_vision = await provider.model_supports_vision(target_model)
                    if intercepted_delegate.reason:
                        reason_text = intercepted_delegate.reason
                    elif promoted_arts:
                        names = ", ".join(a.file_name for a in promoted_arts)
                        reason_text = f"Visual inspection requested for {names}"
                    else:
                        reason_text = (
                            f"Model deliberated escalation to {intercepted_delegate.target_tier} tier"
                        )

                    hop = hierarchy.record_switch(
                        target_tier=intercepted_delegate.target_tier,
                        target_model=target_model,
                        target_supports_vision=new_supports_vision,
                        reason=reason_text,
                        trigger="model_deliberation",
                        promoted_image_ids=[a.image_id for a in promoted_arts],
                    )
                    handoff_notes.append(
                        f"Delegated from {hop.from_model} [{hop.from_tier.upper()}] to "
                        f"{hop.to_model} [{hop.to_tier.upper()}]: {reason_text}"
                    )
                    yield (
                        StreamChunk(
                            event_type="status",
                            content=(
                                f"Hierarchical delegation: '{hop.from_model}' [{hop.from_tier.upper()}] -> "
                                f"'{hop.to_model}' [{hop.to_tier.upper()}] ({reason_text})."
                            ),
                        ),
                        promoted_arts,
                    )
                    continue

                yield (
                    StreamChunk(
                        event_type="status",
                        content=(
                            f"Blocked delegation to [{intercepted_delegate.target_tier.upper()}]: "
                            f"{check_reason}"
                        ),
                    ),
                    [],
                )
                if blocked_retries < 1:
                    blocked_retries += 1
                    disable_directives_once = True
                    handoff_notes.append(
                        f"Delegation to [{intercepted_delegate.target_tier.upper()}] was blocked ({check_reason}). "
                        "Answer the user directly with your available context without emitting any delegation directives."
                    )
                    continue

                if prefix_buf:
                    yield StreamChunk(event_type="content_delta", content=prefix_buf), []
                if pending_metadata is not None:
                    yield pending_metadata, []
                return

            if pending_metadata is not None:
                yield pending_metadata, []
            return

    async def process_turn_stream(
        self,
        user_input: str,
        user_status: str = "active",
        attached_file_path: Optional[str] = None,
        attached_file_paths: Optional[List[str]] = None,
        confirm_low_density_ocr: Optional[bool] = None,
        low_density_callback: Optional[LowDensityCallback] = None,
        extra_rag_contexts: Optional[List[AnnotatedContextObject]] = None,
        extra_metadata: Optional[Dict[str, Any]] = None,
        available_tools: Optional[List[Dict[str, Any]]] = None,
        tool_executor: Optional[Callable[[str, Dict[str, Any]], Awaitable[Dict[str, Any]]]] = None,
        max_tool_rounds: int = 4,
    ) -> AsyncIterator[StreamChunk]:
        """Executes the full RAG & multimodal-aware pipeline for a single turn."""
        if not self.tier_assignment or not self.router:
            yield StreamChunk(
                event_type="error",
                content="System not initialized! Please select a provider and model routing first.",
            )
            return

        provider = self.provider_manager.get_provider(self.session_state.active_provider_id)
        if not provider:
            yield StreamChunk(
                event_type="error",
                content=f"Active provider '{self.session_state.active_provider_id}' is unavailable.",
            )
            return

        # 1. Detect & Validate File Attachments
        paths_to_check: List[str] = []
        if attached_file_paths:
            for p in attached_file_paths:
                if p and p not in paths_to_check:
                    paths_to_check.append(p)
        if attached_file_path and attached_file_path not in paths_to_check:
            paths_to_check.append(attached_file_path)
        if not paths_to_check:
            paths_to_check.extend(self.extract_file_paths(user_input))

        # --- Admin Approval Check for Pending Users ---
        if user_status == "pending":
            yield StreamChunk(event_type="status", content="Your account is pending admin approval. Please wait for an administrator to authorize your access.")
            return

        resolved_files: List[Path] = []
        for raw_p in paths_to_check:
            try:
                resolved = DocumentLoader.validate_and_resolve_path(raw_p)
                if resolved not in resolved_files:
                    resolved_files.append(resolved)
            except PathValidationError as pe:
                yield StreamChunk(
                    event_type="error",
                    content=f"Path Validation Error: {str(pe)}",
                )
                return

        clean_query = self.strip_file_paths_from_query(user_input, paths_to_check)
        next_turn_idx = self.session_state.turn_count + 1

        # 2. Stage Images & Ingest Non-Image Documents
        direct_contexts: List[AnnotatedContextObject] = []
        inline_doc_ids_this_turn: Set[str] = set()
        staged_images: List[ImageArtifact] = []

        for resolved_file in resolved_files:
            if DocumentLoader.is_image(resolved_file):
                yield StreamChunk(
                    event_type="status",
                    content=f"Analyzing image '{resolved_file.name}' text density and modality...",
                )
                artifact, media_res = await self._stage_image_attachment(
                    resolved_file=resolved_file,
                    query_text=clean_query or user_input,
                    turn_index=next_turn_idx,
                )
                staged_images.append(artifact)
                if media_res.method == "OCR":
                    yield StreamChunk(
                        event_type="status",
                        content=(
                            f"OCR extracted via {media_res.engine_name or 'None'} for '{resolved_file.name}' "
                            f"(density {media_res.text_density:.1%})."
                        ),
                    )
                else:
                    yield StreamChunk(
                        event_type="status",
                        content=f"Image '{resolved_file.name}' staged for Vision ({media_res.reason}).",
                    )
            else:
                yield StreamChunk(
                    event_type="status",
                    content=f"Parsing & indexing '{resolved_file.name}' into RAG...",
                )
                doc_ctx = await DocumentLoader.load_document_async(resolved_file)
                report = await self.rag_engine.ingest_document(doc_ctx)
                cache_note = "cache hit" if report.cached else "indexed"
                yield StreamChunk(
                    event_type="status",
                    content=(
                        f"RAG Ready ({cache_note}): '{report.file_name}' "
                        f"({report.chunk_count} chunks, ~{report.total_tokens:,} tokens via {report.embedding_model})."
                    ),
                )
                if report.is_small_doc and doc_ctx.content.strip():
                    direct_contexts.append(doc_ctx)
                    inline_doc_ids_this_turn.add(report.doc_id)

        # 3. Decoupled Tiered Routing & Preliminary Model Vision Verification
        new_image_needs_vision = any(a.original_method == "Vision" for a in staged_images)
        active_images = self.context_manager.get_active_image_artifacts()
        all_known_images = self.image_registry.get_all()
        visual_followup = bool(active_images or all_known_images) and MediaRouter.prompt_needs_visual_inspection(
            clean_query or user_input
        )
        turn_requires_vision = new_image_needs_vision or visual_followup

        yield StreamChunk(event_type="status", content="Evaluating query complexity & semantic intent...")
        routing_decision: RoutingDecision = await self.router.route_prompt(
            prompt=clean_query or user_input,
            provider=provider,
            history=self.context_manager.messages,
            has_image=turn_requires_vision,
            requires_vision_model=turn_requires_vision,
            learning_mode=self.session_state.learning_mode,
        )
        if routing_decision.fallback_triggered:
            yield StreamChunk(
                event_type="status",
                content=(
                    f"Low routing confidence ({routing_decision.confidence:.2f}) — "
                    "activating Guaranteed Fallback Path (Heavy RAG + Complex tier)."
                ),
            )

        selected_model = routing_decision.selected_model
        target_supports_vision = await provider.model_supports_vision(selected_model)

        candidate_images = active_images + staged_images
        if candidate_images:
            cap_label = "Vision-Capable" if target_supports_vision else "Text-Only"
            yield StreamChunk(
                event_type="status",
                content=f"Model vision check: '{selected_model}' -> {cap_label}.",
            )

        # 4. Low Text-Density Text-Model Safeguard & High-Density Auto-OCR Projection
        if not target_supports_vision and candidate_images:
            for img in candidate_images:
                if img.text_density >= TEXT_DENSITY_OCR_THRESHOLD and not img.ocr_text:
                    ocr_text, conf, engine = await self.media_router.extract_ocr_for_image(img.file_path)
                    img.ocr_text = ocr_text
                    img.ocr_confidence = conf
                    img.ocr_engine_name = engine
                    if self.image_registry.get(img.image_id):
                        self.image_registry.update_ocr(img.image_id, ocr_text, conf, engine, confirmed=False)
                        doc_id = await self._index_ocr_artifact_to_rag(img)
                        if doc_id:
                            inline_doc_ids_this_turn.add(doc_id)

            low_density_unconfirmed = [
                img
                for img in candidate_images
                if img.text_density < TEXT_DENSITY_OCR_THRESHOLD and not img.low_density_ocr_confirmed
            ]
            if low_density_unconfirmed:
                info_list = [
                    {
                        "image_id": img.image_id,
                        "file_name": img.file_name,
                        "text_density": img.text_density,
                        "original_method": img.original_method,
                    }
                    for img in low_density_unconfirmed
                ]
                avail_vision = (
                    self.tier_assignment.vision_model
                    if (self.tier_assignment and self.tier_assignment.vision_model)
                    else None
                )

                if confirm_low_density_ocr is True:
                    decision = "ocr"
                elif confirm_low_density_ocr is False:
                    decision = "cancel"
                elif low_density_callback is not None:
                    decision = await low_density_callback(info_list, selected_model, avail_vision)
                else:
                    names_summary = ", ".join(
                        f"'{i['file_name']}' ({i['text_density']:.1%})" for i in info_list
                    )
                    yield StreamChunk(
                        event_type="warning",
                        content=(
                            f"Low text density detected on {names_summary} while targeting text-only model "
                            f"'{selected_model}'. Confirm OCR-only fallback (`confirm_low_density_ocr=true`) "
                            "or switch to a vision-capable model."
                        ),
                        metadata={
                            "requires_confirmation": True,
                            "action": "confirm_low_density_ocr",
                            "model": selected_model,
                            "available_vision_model": avail_vision,
                            "images": info_list,
                        },
                    )
                    return

                if decision == "cancel":
                    yield StreamChunk(
                        event_type="status",
                        content="Request cancelled due to low-density image on text-only model.",
                    )
                    return

                if decision == "vision" and avail_vision:
                    selected_model = avail_vision
                    target_supports_vision = True
                    routing_decision = RoutingDecision(
                        tier="vision",
                        selected_model=avail_vision,
                        confidence=0.98,
                        reason="User switched to vision model for low text-density image.",
                        is_multimodal=True,
                    )
                    yield StreamChunk(
                        event_type="status",
                        content=f"Switched to Vision model '{selected_model}' for low-density image.",
                    )
                else:
                    for img in low_density_unconfirmed:
                        if not img.ocr_text:
                            ocr_text, conf, engine = await self.media_router.extract_ocr_for_image(img.file_path)
                            img.ocr_text = ocr_text
                            img.ocr_confidence = conf
                            img.ocr_engine_name = engine
                        img.low_density_ocr_confirmed = True
                        if img in staged_images and not self.session_state.has_vision_model:
                            img.original_method = "OCR"
                        if self.image_registry.get(img.image_id):
                            self.image_registry.update_ocr(
                                img.image_id,
                                img.ocr_text or "",
                                img.ocr_confidence,
                                img.ocr_engine_name,
                                confirmed=True,
                            )
                            doc_id = await self._index_ocr_artifact_to_rag(img)
                            if doc_id:
                                inline_doc_ids_this_turn.add(doc_id)
                        yield StreamChunk(
                            event_type="status",
                            content=(
                                f"Confirmed OCR-only fallback for '{img.file_name}' "
                                f"(density {img.text_density:.1%}, engine: {img.ocr_engine_name or 'None'})."
                            ),
                        )

        yield StreamChunk(
            event_type="status",
            content=f"Routed to [{routing_decision.tier.upper()}] model '{selected_model}' ({routing_decision.reason})",
        )

        # 5. Commit Staged Images to Dynamic Registry & Handle Retroactive Visual Promotion
        committed_image_ids: List[str] = []
        for art in staged_images:
            reg_art = self.image_registry.register(art)
            committed_image_ids.append(reg_art.image_id)
            doc_id = await self._index_ocr_artifact_to_rag(reg_art)
            if doc_id:
                inline_doc_ids_this_turn.add(doc_id)

        promoted_this_turn: List[str] = []
        if target_supports_vision and visual_followup:
            for promoted in self._promote_matching_ocr_images(clean_query or user_input):
                promoted_this_turn.append(promoted.image_id)
                yield StreamChunk(
                    event_type="status",
                    content=(
                        f"Promoted OCR image '{promoted.file_name}' ({promoted.image_id}) "
                        "to direct Vision attachment for visual query."
                    ),
                )

        # 6. Hybrid RAG Retrieval (Document RAG + Episodic Conversation Memory)
        should_run_rag = (
            routing_decision.use_rag
            or routing_decision.fallback_triggered
            or self.session_state.learning_mode == "classroom"
        )
        rag_doc_contexts: List[AnnotatedContextObject] = []
        episodic_contexts: List[AnnotatedContextObject] = []
        if should_run_rag:
            if self.rag_engine.has_documents():
                rag_doc_contexts = await self.rag_engine.retrieve_document_context(
                    query=clean_query,
                    top_k=RAG_TOP_K_DOC_CHUNKS,
                    exclude_doc_ids=list(inline_doc_ids_this_turn),
                    mode=self.session_state.learning_mode,
                )
                if rag_doc_contexts:
                    yield StreamChunk(
                        event_type="status",
                        content=f"RAG Retrieval: Selected {len(rag_doc_contexts)} relevant document block(s).",
                    )

            if self.rag_engine.has_episodic_memory():
                active_turns = self.context_manager.get_active_turn_indices()
                episodic_contexts = await self.rag_engine.retrieve_episodic_memory(
                    query=clean_query or user_input,
                    exclude_turn_indices=active_turns,
                    top_k=RAG_TOP_K_EPISODIC,
                )
                if episodic_contexts:
                    yield StreamChunk(
                        event_type="status",
                        content=f"Memory Recall: Retrieved {len(episodic_contexts)} relevant past turn(s) from episodic RAG.",
                    )
        else:
            yield StreamChunk(
                event_type="status",
                content=f"Fast path ({routing_decision.intent}): skipped heavy RAG retrieval.",
            )

        extra_rag = list(extra_rag_contexts or [])
        shared_doc_contexts = [c for c in extra_rag if c.method != "MCP_WEB_SEARCH"]
        web_contexts = [c for c in extra_rag if c.method == "MCP_WEB_SEARCH"]
        if shared_doc_contexts:
            yield StreamChunk(
                event_type="status",
                content=f"Shared Knowledge Retrieval: Selected {len(shared_doc_contexts)} block(s) from linked classroom/repositories.",
            )

        all_active_contexts = (
            direct_contexts + rag_doc_contexts + shared_doc_contexts + web_contexts + episodic_contexts
        )

        # 7. Clean Working Memory Storage, Compaction & Modality-Aware Context Projection
        attached_names = [f.name for f in resolved_files]
        self.context_manager.add_user_message(
            content=clean_query or user_input,
            images=None,  # Dynamic ImageRegistry handles vision vs text projection per model
            metadata={
                "turn_index": next_turn_idx,
                "attached_files": attached_names,
                "image_ids": committed_image_ids,
            },
        )

        compaction_res = await self.context_manager.check_and_compact(provider, selected_model)
        if compaction_res.compacted:
            yield StreamChunk(
                event_type="status",
                content=(
                    f"Context Compacted & Archived to Episodic RAG: condensed {compaction_res.messages_condensed} "
                    f"messages ({compaction_res.original_tokens} -> {compaction_res.new_tokens} tokens)"
                ),
            )

        hierarchy = HierarchicalModelController(
            tier_assignment=self.tier_assignment,
            initial_tier=routing_decision.tier,
            initial_model=selected_model,
            initial_supports_vision=target_supports_vision,
            has_session_images=bool(self.image_registry.get_all()),
            allow_switching=(self.session_state.override_model is None),
        )

        def build_inference_messages(
            current_supports_vision: bool,
            delegation_targets: List[Any],
            handoff_notes: List[str],
        ) -> List[Message]:
            return self.context_manager.get_context_for_inference(
                active_contexts=all_active_contexts,
                supports_vision=current_supports_vision,
                delegation_targets=delegation_targets,
                handoff_notes=handoff_notes,
            )

        # 8. Streaming Inference with Hierarchical Delegation, Vision Promotion & Native Tool Calling
        full_response_text = ""
        total_eval_tokens = 0
        last_metadata: Dict[str, Any] = {}
        mcp_trace: Dict[str, Any] = {}

        async for chunk, promoted_arts in self._stream_with_hierarchical_interceptor(
            provider=provider,
            hierarchy=hierarchy,
            build_messages_fn=build_inference_messages,
            allow_self_promote=True,
            available_tools=available_tools,
            tool_executor=tool_executor,
            max_tool_rounds=max_tool_rounds,
            mcp_trace=mcp_trace if (available_tools and tool_executor) else None,
        ):
            for p_art in promoted_arts:
                if p_art.image_id not in promoted_this_turn:
                    promoted_this_turn.append(p_art.image_id)
            if chunk.event_type == "content_delta":
                full_response_text += chunk.content
            elif chunk.event_type == "metadata":
                last_metadata = chunk.metadata
                total_eval_tokens = chunk.metadata.get("eval_tokens", 0)
            yield chunk

        final_model = hierarchy.current_model
        final_tier = hierarchy.current_tier
        final_supports_vision = hierarchy.current_supports_vision
        delegation_meta = hierarchy.to_metadata()

        # 9. Persist Working Memory, Visual Summaries & Episodic RAG
        self.context_manager.add_assistant_message(
            content=full_response_text,
            metadata={
                "model": final_model,
                "tier": final_tier,
                "turn_index": next_turn_idx,
                "delegation_hops": delegation_meta["hops"],
            },
        )
        if final_supports_vision and full_response_text.strip():
            summary_snippet = full_response_text.strip()[:300]
            for art in self.image_registry.get_all():
                if art.should_attach_for_vision and not art.vision_summary:
                    self.image_registry.set_vision_summary(art.image_id, summary_snippet)

        self.session_state.turn_count = next_turn_idx
        self.session_state.total_tokens_used += total_eval_tokens

        await self.rag_engine.index_conversation_turn(
            turn_index=next_turn_idx,
            user_text=clean_query or user_input,
            assistant_text=full_response_text,
            metadata={"attached_files": attached_names},
        )

        if self.session_state.turn_count == 1:
            title, suggestions = await asyncio.gather(
                BackgroundIntelligence.generate_auto_title(
                    provider=provider,
                    model=self.tier_assignment.basic_model,
                    user_prompt=clean_query or user_input,
                ),
                BackgroundIntelligence.generate_predictive_questions(
                    provider=provider,
                    model=self.tier_assignment.basic_model,
                    user_prompt=clean_query or user_input,
                    assistant_response=full_response_text,
                ),
            )
            self.session_state.title = title
        else:
            suggestions = await BackgroundIntelligence.generate_predictive_questions(
                provider=provider,
                model=self.tier_assignment.basic_model,
                user_prompt=clean_query or user_input,
                assistant_response=full_response_text,
            )

        yield StreamChunk(
            event_type="metadata",
            content="",
            metadata={
                **last_metadata,
                "routing": {
                    "tier": final_tier,
                    "model": final_model,
                    "initial_tier": routing_decision.tier,
                    "initial_model": selected_model,
                    "intent": routing_decision.intent,
                    "fallback_triggered": routing_decision.fallback_triggered,
                    "use_rag": routing_decision.use_rag,
                    "route_scores": routing_decision.route_scores,
                    "reason": routing_decision.reason,
                    "confidence": routing_decision.confidence,
                    "supports_vision": final_supports_vision,
                },
                "delegation": delegation_meta,
                "multimodal": {
                    "registered_images": len(self.image_registry.get_all()),
                    "promoted_this_turn": promoted_this_turn,
                    "target_supports_vision": final_supports_vision,
                },
                "rag": {
                    "learning_mode": self.session_state.learning_mode,
                    "indexed_documents": len(self.rag_engine.session_documents),
                    "retrieved_doc_chunks": len(rag_doc_contexts) + len(shared_doc_contexts),
                    "direct_doc_blocks": len(direct_contexts),
                    "recalled_episodic_turns": len(episodic_contexts),
                    "active_context_tokens": self.context_manager.get_total_tokens(),
                    "embedding_model": self.rag_engine.embedder.active_model_id,
                },
                "suggestions": suggestions,
                "session_title": self.session_state.title,
                "total_tokens_used": self.session_state.total_tokens_used,
                **({"mcp": mcp_trace} if mcp_trace else {}),
                **(extra_metadata or {}),
            },
        )

    def shutdown(self) -> None:
        """Clears active context, image registry, and purges ephemeral RAG storage."""
        self.context_manager.clear_history(clear_documents=True, clear_images=True)
        self.rag_engine.shutdown()
