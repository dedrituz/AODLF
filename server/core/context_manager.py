"""
Dual-Layer Context and Memory Manager with Episodic RAG & Cumulative Compaction.
Separates short-term Working Memory from long-term Episodic Vector Memory,
ensuring attached documents and old conversation turns never overwhelm token budgets.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from server.config.settings import (
    CLASSROOM_MODE_SYSTEM_ADDENDUM,
    CONTEXT_COMPACT_THRESHOLD_RATIO,
    DEFAULT_MAX_CONTEXT_TOKENS,
    DEFAULT_SYSTEM_PROMPT,
    WORKING_MEMORY_KEEP_MESSAGES,
)
from server.multimodal.context_formatter import AnnotatedContextObject
from server.multimodal.image_store import ImageArtifact, ImageRegistry
from server.providers.base import BaseProvider, Message
from server.rag.engine import RAGEngine


@dataclass
class CompactionResult:
    compacted: bool
    original_tokens: int
    new_tokens: int
    messages_condensed: int
    summary: Optional[str] = None


class ContextManager:
    """Manages working memory, cumulative semantic compaction, and RAG context assembly."""

    def __init__(
        self,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        max_context_tokens: int = DEFAULT_MAX_CONTEXT_TOKENS,
        compact_threshold_ratio: float = CONTEXT_COMPACT_THRESHOLD_RATIO,
        rag_engine: Optional[RAGEngine] = None,
        learning_mode: str = "exploration",
        image_registry: Optional[ImageRegistry] = None,
    ):
        self.system_prompt = system_prompt
        self.max_context_tokens = max_context_tokens
        self.compact_threshold_ratio = compact_threshold_ratio
        self.rag_engine = rag_engine
        self.image_registry = image_registry or ImageRegistry()
        self.learning_mode = learning_mode if learning_mode in ("exploration", "classroom") else "exploration"

        self.messages: List[Message] = []
        self.compacted_summary: Optional[str] = None
        self.compaction_history: List[Dict[str, Any]] = []

    def set_system_prompt(self, prompt: str) -> None:
        self.system_prompt = prompt

    def set_learning_mode(self, mode: str) -> None:
        normalized = mode.strip().lower()
        if normalized not in ("exploration", "classroom"):
            raise ValueError(f"Unsupported learning mode '{mode}'. Use 'exploration' or 'classroom'.")
        self.learning_mode = normalized

    def add_user_message(
        self,
        content: str,
        images: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Message:
        """Stores a clean user message in working memory (without bloated raw document dumps)."""
        meta = dict(metadata or {})
        if "turn_index" not in meta:
            existing_turns = [
                m.metadata.get("turn_index", 0)
                for m in self.messages
                if isinstance(m.metadata.get("turn_index"), int)
            ]
            meta["turn_index"] = (max(existing_turns) + 1) if existing_turns else 1

        stored_content = content.strip()
        attached_files = meta.get("attached_files")
        if attached_files:
            files_label = ", ".join(str(f) for f in attached_files)
            tag = f"[Attached in this turn: {files_label}]"
            if tag not in stored_content:
                stored_content = f"{tag}\n{stored_content}" if stored_content else tag

        msg = Message(role="user", content=stored_content, images=images, metadata=meta)
        self.messages.append(msg)
        return msg

    def add_assistant_message(
        self,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Message:
        """Stores the assistant reply in working memory linked to the current turn_index."""
        meta = dict(metadata or {})
        if "turn_index" not in meta:
            for m in reversed(self.messages):
                if m.role == "user" and isinstance(m.metadata.get("turn_index"), int):
                    meta["turn_index"] = m.metadata["turn_index"]
                    break
        msg = Message(role="assistant", content=content, metadata=meta)
        self.messages.append(msg)
        return msg

    def get_active_turn_indices(self) -> List[int]:
        """Returns unique turn indices currently residing verbatim in working memory."""
        indices: List[int] = []
        for m in self.messages:
            t_idx = m.metadata.get("turn_index")
            if isinstance(t_idx, int) and t_idx not in indices:
                indices.append(t_idx)
        return indices

    def clear_history(self, clear_documents: bool = True, clear_images: bool = True) -> None:
        """Clears working memory, rolling summary, episodic RAG, and by default docs/images."""
        self.messages.clear()
        self.compacted_summary = None
        self.compaction_history.clear()
        if clear_images:
            self.image_registry.clear()
        if self.rag_engine is not None:
            self.rag_engine.clear(
                clear_documents=clear_documents,
                clear_episodic=True,
                delete_persistent=clear_documents,
            )

    def get_active_image_ids(self) -> List[str]:
        """Collects unique image_ids referenced by messages currently in working memory."""
        ids: List[str] = []
        seen = set()
        for m in self.messages:
            for iid in m.metadata.get("image_ids", []):
                if iid not in seen:
                    ids.append(iid)
                    seen.add(iid)
        return ids

    def get_active_image_artifacts(self) -> List[ImageArtifact]:
        """Returns ImageArtifact records referenced by working-memory messages."""
        return self.image_registry.get_by_ids(self.get_active_image_ids())

    def context_has_images(self) -> bool:
        """Returns True if any active message references a dynamic image or legacy image binary."""
        return bool(self.get_active_image_ids()) or any(bool(m.images) for m in self.messages)

    def estimate_tokens(self, text: str) -> int:
        """Heuristic token estimation: ~4 chars per token for English text and code."""
        if not text:
            return 0
        return max(1, len(text) // 4)

    def _build_system_text(
        self,
        supports_vision: bool = True,
        delegation_targets: Optional[List[Any]] = None,
        handoff_notes: Optional[List[str]] = None,
    ) -> str:
        parts = [self.system_prompt]
        if self.learning_mode == "classroom":
            parts.append(CLASSROOM_MODE_SYSTEM_ADDENDUM)
        if supports_vision:
            ocr_only = self.image_registry.get_ocr_only_images()
            if ocr_only:
                listing = ", ".join(f"{a.image_id} ({a.file_name})" for a in ocr_only)
                parts.append(
                    "[DYNAMIC IMAGE ACCESS]\n"
                    f"The following image(s) in this session were originally processed via OCR only: {listing}. "
                    "By default, use the OCR text above. If the OCR text is insufficient and you need to visually "
                    "inspect the raw image pixels for extra context, respond ONLY with [[ATTACH_IMAGE:<image_id>]] "
                    "and the raw image will immediately be attached to your context."
                )

        if delegation_targets:
            target_tiers = [
                (t.tier if hasattr(t, "tier") else str(t)).strip().lower()
                for t in delegation_targets
            ]
            delegation_lines: List[str] = []

            if "vision" in target_tiers and not supports_vision:
                ocr_only = self.image_registry.get_ocr_only_images()
                all_imgs = self.image_registry.get_all()
                if all_imgs:
                    other_imgs = [a for a in all_imgs if not a.is_ocr_only]
                    if ocr_only:
                        ocr_listing = ", ".join(
                            f"{a.image_id} ({a.file_name}, density={a.text_density:.1%})"
                            for a in ocr_only
                        )
                        delegation_lines.append(
                            f"- OCR-processed session image(s) available for visual escalation: {ocr_listing}."
                        )
                    if other_imgs:
                        other_listing = ", ".join(f"{a.image_id} ({a.file_name})" for a in other_imgs)
                        delegation_lines.append(
                            f"- Additional session image(s) whose raw pixels are omitted for text-only models: {other_listing}."
                        )
                    delegation_lines.append(
                        "You are currently running on a TEXT-ONLY model and cannot inspect raw image pixels. "
                        "Deliberate whether the available OCR text or prior summary is genuinely sufficient to "
                        "answer the user's request accurately. If the OCR text appears incomplete, overlapping, "
                        "garbled, or ambiguous, or if answering accurately requires visually inspecting the image "
                        "(layout, colors, charts, diagrams, visual details, or verifying visual elements), respond "
                        "ONLY with [[DELEGATE:vision:<image_id>]] (or [[DELEGATE:vision:all]]) optionally followed by "
                        "|<brief reason> to hand off to the vision model."
                    )

            if "complex" in target_tiers:
                delegation_lines.append(
                    "- If the task genuinely requires deep multi-step reasoning, formal proofs, or complex "
                    "code/architecture beyond your capacity, respond ONLY with [[DELEGATE:complex]] "
                    "(or [[DELEGATE:complex|<brief reason>]])."
                )

            if delegation_lines:
                delegation_lines.append(
                    "IMPORTANT: Only emit a [[DELEGATE:...]] directive when delegation is genuinely necessary. "
                    "Otherwise, answer the user directly without mentioning delegation directives."
                )
                parts.append("[HIERARCHICAL MODEL DELEGATION]\n" + "\n".join(delegation_lines))

        if handoff_notes:
            parts.append(
                "[DELEGATION HANDOFF CONTEXT]\n"
                + "\n".join(f"- {note}" for note in handoff_notes)
            )

        if self.compacted_summary:
            parts.append(f"[CUMULATIVE CONVERSATION SUMMARY]\n{self.compacted_summary}")
        return "\n\n".join(p for p in parts if p)

    def get_total_tokens(self) -> int:
        """Computes current token usage across system prompt, rolling summary, and working memory."""
        tokens = self.estimate_tokens(self._build_system_text())
        for m in self.messages:
            tokens += self.estimate_tokens(m.content)
        return tokens

    async def _archive_messages_to_episodic_rag(self, messages_to_archive: List[Message]) -> str:
        """Ensures condensed messages are archived verbatim in Episodic RAG before removal."""
        turn_indices: List[int] = []
        if not self.rag_engine:
            for m in messages_to_archive:
                ti = m.metadata.get("turn_index")
                if isinstance(ti, int):
                    turn_indices.append(ti)
            if turn_indices:
                return f"{min(turn_indices)}-{max(turn_indices)}"
            return "archived"

        # Group messages by turn_index (or sequential user+assistant pairs)
        grouped: Dict[int, Dict[str, str]] = {}
        fallback_turn = 1
        for msg in messages_to_archive:
            ti = msg.metadata.get("turn_index")
            if not isinstance(ti, int):
                ti = fallback_turn
                if msg.role == "assistant":
                    fallback_turn += 1
            turn_indices.append(ti)
            bucket = grouped.setdefault(ti, {"user": "", "assistant": ""})
            if msg.role == "user":
                bucket["user"] = (bucket["user"] + "\n" + msg.content).strip()
            elif msg.role == "assistant":
                bucket["assistant"] = (bucket["assistant"] + "\n" + msg.content).strip()

        for ti, pair in grouped.items():
            if not self.rag_engine.has_indexed_turn(ti):
                await self.rag_engine.index_conversation_turn(
                    turn_index=ti,
                    user_text=pair["user"],
                    assistant_text=pair["assistant"],
                )

        if turn_indices:
            return f"{min(turn_indices)}-{max(turn_indices)}"
        return "archived"

    async def check_and_compact(
        self,
        provider: BaseProvider,
        model: str,
        target_context_limit: Optional[int] = None,
    ) -> CompactionResult:
        """Automatically compacts older turns when token budget or message window exceeds limits."""
        limit = target_context_limit or self.max_context_tokens
        threshold = int(limit * self.compact_threshold_ratio)
        current_tokens = self.get_total_tokens()

        over_token_budget = current_tokens > threshold and len(self.messages) > 2
        over_turn_window = (
            len(self.messages) > WORKING_MEMORY_KEEP_MESSAGES * 2
            and current_tokens > int(limit * 0.50)
        )

        if not (over_token_budget or over_turn_window):
            return CompactionResult(
                compacted=False,
                original_tokens=current_tokens,
                new_tokens=current_tokens,
                messages_condensed=0,
            )

        return await self.force_compact(provider, model)

    async def force_compact(self, provider: BaseProvider, model: str) -> CompactionResult:
        """Archives older messages to Episodic RAG and rolls them into a cumulative summary."""
        original_tokens = self.get_total_tokens()
        if len(self.messages) <= 2:
            return CompactionResult(
                compacted=False,
                original_tokens=original_tokens,
                new_tokens=original_tokens,
                messages_condensed=0,
            )

        # Keep up to WORKING_MEMORY_KEEP_MESSAGES recent messages, always condensing at least 2
        keep_count = min(WORKING_MEMORY_KEEP_MESSAGES, len(self.messages) - 2)
        to_condense = self.messages[:-keep_count]
        retained = self.messages[-keep_count:]

        # 1. Archive condensed turns into Episodic RAG so exact details remain recallable
        turn_range = await self._archive_messages_to_episodic_rag(to_condense)

        # 2. Build cumulative summarization prompt combining prior summary + newly condensed turns
        history_lines: List[str] = []
        for msg in to_condense:
            role = "User" if msg.role == "user" else "Assistant"
            history_lines.append(f"{role}: {msg.content}")
        history_text = "\n".join(history_lines)

        if self.compacted_summary:
            summary_prompt = (
                "Update and merge the EXISTING SUMMARY with the NEW CONVERSATION TURNS into concise "
                "bullet points. Preserve key facts, decisions, file names, equations, and user goals "
                "without losing important earlier context.\n\n"
                f"EXISTING SUMMARY:\n{self.compacted_summary}\n\n"
                f"NEW CONVERSATION TURNS:\n{history_text}"
            )
        else:
            summary_prompt = (
                "Summarize the following conversation history into concise bullet points, "
                "preserving key information, file names, technical details, and user intent:\n\n"
                f"{history_text}"
            )

        prompt_messages = [
            Message(
                role="system",
                content="You are a helpful assistant specialized in maintaining accurate cumulative conversation summaries.",
            ),
            Message(role="user", content=summary_prompt),
        ]

        new_summary = ""
        try:
            async for chunk in provider.generate_stream(prompt_messages, model=model):
                if chunk.event_type == "content_delta":
                    new_summary += chunk.content
            new_summary = new_summary.strip()
        except Exception as e:
            print(f"[ContextManager] Semantic summarization failed ({e}), using cumulative heuristic snippet.")
            snippet_points: List[str] = []
            for msg in to_condense:
                role = "User" if msg.role == "user" else "Assistant"
                clean_content = msg.content.strip().replace("\n", " ")
                snippet = clean_content[:160] + ("..." if len(clean_content) > 160 else "")
                snippet_points.append(f"- {role}: {snippet}")
            delta_summary = "\n".join(snippet_points)
            if self.compacted_summary:
                new_summary = f"{self.compacted_summary}\n{delta_summary}"
            else:
                new_summary = f"[CONVERSATION HISTORY SUMMARY - HEURISTIC]\n{delta_summary}"

        if not new_summary:
            new_summary = self.compacted_summary or ""

        self.compacted_summary = new_summary
        self.messages = retained

        if self.rag_engine and new_summary:
            await self.rag_engine.index_compacted_summary(new_summary, turn_range=turn_range)

        new_total_tokens = self.get_total_tokens()
        condensed_count = len(to_condense)

        self.compaction_history.append({
            "original_tokens": original_tokens,
            "new_tokens": new_total_tokens,
            "condensed_messages": condensed_count,
            "turn_range": turn_range,
        })

        return CompactionResult(
            compacted=True,
            original_tokens=original_tokens,
            new_tokens=new_total_tokens,
            messages_condensed=condensed_count,
            summary=new_summary,
        )

    @staticmethod
    def _project_message_for_model(
        msg: Message,
        msg_artifacts: List[ImageArtifact],
        supports_vision: bool,
    ) -> Message:
        """Projects a stored working-memory message into vision-capable or text-only wire form."""
        content_text = msg.content
        projected_images: Optional[List[str]] = None

        if supports_vision:
            attached_b64: List[str] = []
            ocr_blocks: List[str] = []
            for art in msg_artifacts:
                if art.should_attach_for_vision:
                    attached_b64.append(art.base64_data)
                elif art.is_ocr_only and art.ocr_text and art.ocr_text not in content_text:
                    ocr_blocks.append(
                        f"[OCR IMAGE CONTEXT ({art.file_name}, id={art.image_id}, density={art.text_density:.1%})]\n"
                        f"{art.ocr_text}"
                    )
            if msg.images:
                for legacy_b64 in msg.images:
                    if legacy_b64 not in attached_b64:
                        attached_b64.append(legacy_b64)
            if ocr_blocks:
                content_text = f"{chr(10).join(ocr_blocks)}\n\n{content_text}".strip()
            projected_images = attached_b64 or None
        else:
            proxy_blocks: List[str] = []
            for art in msg_artifacts:
                if art.ocr_text:
                    if art.ocr_text not in content_text:
                        proxy_blocks.append(
                            f"[IMAGE OCR PROXY ({art.file_name}, density={art.text_density:.1%})]\n"
                            f"{art.ocr_text}"
                        )
                else:
                    summary_note = f" Prior visual summary: {art.vision_summary}" if art.vision_summary else ""
                    proxy_blocks.append(
                        f"[Attached Image: {art.file_name} (density={art.text_density:.1%}) — "
                        f"raw pixels omitted for text-only model.{summary_note}]"
                    )
            if not msg_artifacts and msg.images:
                proxy_blocks.append(
                    "[Attached Image: Raw pixels omitted for text-only model. Refer to surrounding context.]"
                )
            if proxy_blocks:
                content_text = f"{chr(10).join(proxy_blocks)}\n\n{content_text}".strip()
            projected_images = None

        return Message(
            role=msg.role,
            content=content_text,
            images=projected_images,
            metadata=dict(msg.metadata),
        )

    def get_context_for_inference(
        self,
        active_contexts: Optional[List[AnnotatedContextObject]] = None,
        max_tokens: Optional[int] = None,
        supports_vision: bool = True,
        delegation_targets: Optional[List[Any]] = None,
        handoff_notes: Optional[List[str]] = None,
    ) -> List[Message]:
        """Constructs inference messages, projecting images and injecting RAG contexts within budget."""
        system_text = self._build_system_text(
            supports_vision=supports_vision,
            delegation_targets=delegation_targets,
            handoff_notes=handoff_notes,
        )
        full_messages: List[Message] = [Message(role="system", content=system_text)]

        # Copy and project working-memory messages without mutating stored history
        active_image_ids = set(self.get_active_image_ids())
        copied_history: List[Message] = []
        for m in self.messages:
            msg_artifacts = self.image_registry.get_by_ids(m.metadata.get("image_ids", []))
            copied_history.append(
                self._project_message_for_model(m, msg_artifacts, supports_vision=supports_vision)
            )

        # Attach any promoted images whose original turn has already been compacted out of working memory
        if supports_vision and copied_history and copied_history[-1].role == "user":
            extra_promoted = [
                art
                for art in self.image_registry.get_all()
                if art.promoted_to_vision and art.image_id not in active_image_ids
            ]
            if extra_promoted:
                trailing_imgs = list(copied_history[-1].images or [])
                extra_notes: List[str] = []
                for art in extra_promoted:
                    if art.base64_data not in trailing_imgs:
                        trailing_imgs.append(art.base64_data)
                    extra_notes.append(f"[PROMOTED IMAGE ATTACHED: {art.file_name} (id={art.image_id})]")
                copied_history[-1].images = trailing_imgs or None
                if extra_notes:
                    copied_history[-1].content = f"{chr(10).join(extra_notes)}\n\n{copied_history[-1].content}"

        if active_contexts and copied_history and copied_history[-1].role == "user":
            limit = max_tokens or self.max_context_tokens
            base_tokens = self.estimate_tokens(system_text) + sum(
                self.estimate_tokens(m.content) for m in copied_history
            )
            reserved_reply = min(512, limit // 4)
            remaining_budget = max(400, limit - base_tokens - reserved_reply)

            fitted_blocks: List[str] = []
            used_tokens = 0
            for idx, ctx in enumerate(active_contexts):
                block = ctx.to_prompt_block()
                block_tokens = self.estimate_tokens(block)
                if used_tokens + block_tokens <= remaining_budget:
                    fitted_blocks.append(block)
                    used_tokens += block_tokens
                elif idx == 0 and remaining_budget >= 120:
                    char_cap = max(300, remaining_budget * 4)
                    fitted_blocks.append(block[:char_cap] + "\n...[truncated to fit context window]")
                    break
                else:
                    continue

            if fitted_blocks:
                context_prefix = "\n\n".join(fitted_blocks)
                copied_history[-1].content = (
                    f"{context_prefix}\n\nUser Query: {copied_history[-1].content}"
                )

        full_messages.extend(copied_history)
        return full_messages
