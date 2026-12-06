"""
Enhanced Tiered Complexity Router with Embedding-Based Semantic Routing (v0.4.2).
Integrates SemanticRouterService for intent classification and an explicit
Confidence-Based Guaranteed Fallback Path to the Heavy RAG + Complex pipeline.
"""

from dataclasses import dataclass, field
import re
from typing import Dict, List, Optional, Tuple, Any

from server.config.settings import ROUTER_CONFIDENCE_THRESHOLD
from server.providers.base import BaseProvider, Message, StreamChunk
from server.rag.embedder import EmbeddingEngine
from server.routing.semantic_router import SemanticRouterService
from server.routing.smart_assignment import TierAssignment

@dataclass
class RoutingDecision:
    tier: str  # "basic", "complex", "vision", "override"
    selected_model: str
    confidence: float
    reason: str
    is_multimodal: bool = False
    semantic_check_performed: bool = True
    needs_more_context: bool = False  # Context-aware re-classification flag
    intent: str = "deep_research"
    fallback_triggered: bool = False
    use_rag: bool = True
    route_scores: Dict[str, float] = field(default_factory=dict)

class IntelligentRouter:
    """
    Evaluates prompt complexity using a combination of fast heuristics and 
    lightweight semantic classification to select the optimal model tier.
    Supports re-classification with history if the user prompt is ambiguous.
    """
    
    COMPLEXITY_KEYWORDS = {
        "prove", "derive", "calculate", "algorithm", "architecture",
        "implement", "optimize", "refactor", "debug", "explain the mathematical",
        "differential", "integral", "theorem", "step-by-step reasoning",
        "formal proof", "distributed system", "quantum", "concurrency",
        "critique", "evaluate trade-offs", "write a complete program",
        "design a system", "benchmark", "analysis", "compare and contrast",
        "data structure", "recursive", "complexity", "asymptotic", "o(n)"
    }
    
    SIMPLE_KEYWORDS = {
        "hello", "hi", "hey", "who are you", "what is", "define",
        "translate", "synonym", "antonym", "capital of", "short summary",
        "spelling", "grammar check", "format as json", "tell me a joke",
        "what color", "how many days", "convert", "greeting"
    }
    
    CODE_MARKERS = {
        "```", "def ", "class ", "import ", "function", "const ", "let ", "var ",
        "return ", "if __name__", "select ", "from ", "where ", "join ", "async ",
        "await ", "public static", "void ", "struct ", "impl "
    }
    
    def __init__(
        self,
        tier_assignment: TierAssignment,
        override_model: Optional[str] = None,
        embedder: Optional[EmbeddingEngine] = None,
        confidence_threshold: float = ROUTER_CONFIDENCE_THRESHOLD,
        semantic_router: Optional[SemanticRouterService] = None,
    ):
        self.tier_assignment = tier_assignment
        self.override_model = override_model
        self.confidence_threshold = confidence_threshold
        self.semantic_router = semantic_router or SemanticRouterService(
            embedder=embedder,
            confidence_threshold=confidence_threshold,
        )

    def set_override_model(self, model_name: Optional[str]) -> None:
        self.override_model = model_name

    def clear_override(self) -> None:
        self.override_model = None

    async def route_prompt(
        self,
        prompt: str,
        provider: BaseProvider,
        history: List[Message],
        classification_model: Optional[str] = None,
        has_image: bool = False,
        requires_vision_model: bool = False,
        learning_mode: str = "exploration",
    ) -> RoutingDecision:
        """
        Routes prompts via manual override, multimodal guard, deterministic code
        guard, and embedding-based SemanticRouterService with a guaranteed
        confidence-based fallback to Heavy RAG + Complex tier.
        """
        # 1. Manual User Override
        if self.override_model:
            return RoutingDecision(
                tier="override",
                selected_model=self.override_model,
                confidence=1.0,
                reason=f"Manual user override: {self.override_model}.",
                is_multimodal=has_image,
                intent="override",
                fallback_triggered=False,
                use_rag=True,
            )

        # 2. Multimodal Path
        if has_image:
            target = self.tier_assignment.vision_model or self.tier_assignment.default_model
            reason = (
                "Multimodal vision requirement detected."
                if requires_vision_model
                else "Image present in active context; vision-capable model required."
            )
            return RoutingDecision(
                tier="vision",
                selected_model=target,
                confidence=0.95,
                reason=reason,
                is_multimodal=True,
                intent="multimodal_vision",
                fallback_triggered=False,
                use_rag=True,
            )

        # 3. Deterministic Code Block Guard
        if "```" in (prompt or ""):
            return RoutingDecision(
                tier="complex",
                selected_model=self.tier_assignment.complex_model,
                confidence=0.95,
                reason="Deterministic guard: Fenced code block detected.",
                intent="code_reasoning",
                fallback_triggered=False,
                use_rag=True,
                semantic_check_performed=False,
            )

        # 4. In-Process Semantic Router (v0.4.2) + Guaranteed Fallback Path
        sem_res = await self.semantic_router.classify(prompt, history=history)

        if sem_res.below_threshold:
            fallback_model = self.tier_assignment.complex_model or self.tier_assignment.default_model
            return RoutingDecision(
                tier="complex",
                selected_model=fallback_model,
                confidence=sem_res.confidence,
                reason=(
                    f"Confidence fallback ({sem_res.confidence:.2f} < {self.confidence_threshold:.2f}, "
                    f"top='{sem_res.intent}'): routed to Heavy RAG + Complex tier."
                ),
                intent="fallback_heavy_rag",
                fallback_triggered=True,
                use_rag=True,
                route_scores=sem_res.scores,
                semantic_check_performed=True,
            )

        if sem_res.intent == "casual_chat":
            return RoutingDecision(
                tier="basic",
                selected_model=self.tier_assignment.basic_model,
                confidence=sem_res.confidence,
                reason=(
                    f"Semantic Router: intent='casual_chat' "
                    f"(confidence={sem_res.confidence:.2f}, model={sem_res.embedding_model})."
                ),
                intent="casual_chat",
                fallback_triggered=False,
                use_rag=(learning_mode == "classroom"),
                route_scores=sem_res.scores,
                semantic_check_performed=True,
            )

        if sem_res.intent == "multimodal_vision":
            target_tier = "vision" if self.tier_assignment.vision_model else "complex"
            target_model = self.tier_assignment.vision_model or self.tier_assignment.complex_model
            return RoutingDecision(
                tier=target_tier,
                selected_model=target_model,
                confidence=sem_res.confidence,
                reason=(
                    f"Semantic Router: intent='multimodal_vision' "
                    f"(confidence={sem_res.confidence:.2f}, model={sem_res.embedding_model})."
                ),
                intent="multimodal_vision",
                fallback_triggered=False,
                use_rag=True,
                route_scores=sem_res.scores,
                semantic_check_performed=True,
            )

        return RoutingDecision(
            tier="complex",
            selected_model=self.tier_assignment.complex_model,
            confidence=sem_res.confidence,
            reason=(
                f"Semantic Router: intent='{sem_res.intent}' "
                f"(confidence={sem_res.confidence:.2f}, model={sem_res.embedding_model})."
            ),
            intent=sem_res.intent,
            fallback_triggered=False,
            use_rag=True,
            route_scores=sem_res.scores,
            semantic_check_performed=True,
        )

    async def _semantic_classify(
        self,
        prompt: str,
        provider: BaseProvider,
        model: str,
        use_history: bool = False,
        context_msg: Optional[str] = None,
        history: Optional[List[Message]] = None,
    ) -> Tuple[bool, bool]:
        """
        Asks the LLM to classify if a prompt is 'complex' or 'simple'.
        Returns (is_complex, needs_context).
        """
        if not use_history:
            # Pass only current message for fast classification
            messages = [
                Message(role="system", content="You are a complexity classifier. Respond with exactly one word: 'complex', 'simple', or 'needs_context' if the prompt is too short/ambiguous without history."),
                Message(role="user", content=f"Classify this user prompt: {prompt}")
            ]
        else:
            # Serialize recent conversation history for context-dependent classification
            recent_lines = []
            for m in (history or [])[-6:]:
                snippet = (m.content or "").strip()[:250]
                if snippet:
                    recent_lines.append(f"{m.role.title()}: {snippet}")
            history_block = "\n".join(recent_lines) or "(no prior messages)"
            target_prompt = context_msg if context_msg is not None else prompt
            messages = [
                Message(role="system", content="You are a complexity classifier. Analyze the conversation history and the new prompt to decide if the next response should be 'complex' or 'simple'. Respond with one word: 'complex' or 'simple'."),
                Message(role="user", content=f"Recent conversation history:\n{history_block}\n\nNew user prompt to classify: {target_prompt}")
            ]

        try:
            raw_response = ""
            async for chunk in provider.generate_stream(messages, model=model):
                if chunk.event_type == "content_delta":
                    raw_response += chunk.content
            if raw_response.strip():
                result = raw_response.lower().strip()
                parts = result.split('|')
                is_comp = "complex" in parts[0]
                needs_ctx = "needs_context" in result
                return is_comp, needs_ctx
        except Exception as e:
            print(f"[Router] Semantic classification failed ({e}), falling back to heuristics.")
            
        return len(prompt.split()) > 40, False
