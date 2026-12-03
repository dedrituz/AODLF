"""
Enhanced Tiered Complexity Router with Semantic Classification (v0.3.5).
Implements Heuristic (Tier 1), Semantic Classifier (Tier 2), and Context-Aware Re-classification.
"""

from dataclasses import dataclass, field
import re
from typing import List, Optional, Tuple, Any
from app.routing.smart_assignment import TierAssignment
from app.providers.base import BaseProvider, Message, StreamChunk

@dataclass
class RoutingDecision:
    tier: str  # "basic", "complex", "vision", "override"
    selected_model: str
    confidence: float
    reason: str
    is_multimodal: bool = False
    semantic_check_performed: bool = True
    needs_more_context: bool = False  # Context-aware re-classification flag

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
    
    def __init__(self, tier_assignment: TierAssignment, override_model: Optional[str] = None):
        self.tier_assignment = tier_assignment
        self.override_model = override_model

    def set_override_model(self, model_name: Optional[str]) -> None:
        self.override_model = model_name

    def clear_override(self) -> None:
        self.override_model = None

    async def route_prompt(
        self,
        prompt: str,
        provider: BaseProvider,
        history: List[Message],  # Now accepts history for re-classification
        classification_model: Optional[str] = None,
        has_image: bool = False,
        requires_vision_model: bool = False
    ) -> RoutingDecision:
        """
        Routes prompts to the optimal tier. Uses async semantic classification 
        for ambiguous cases and context-aware re-classification if needed.
        """
        # 1. Manual User Override
        if self.override_model:
            return RoutingDecision(
                tier="override",
                selected_model=self.override_model,
                confidence=1.0,
                reason=f"Manual user override: {self.override_model}.",
                is_multimodal=has_image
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
                is_multimodal=True
            )

        prompt_clean = prompt.lower().strip()
        word_count = len(prompt_clean.split())

        # 3. Tier 1: Rapid Heuristics (Fast Path)
        simple_matches = [kw for kw in self.SIMPLE_KEYWORDS if kw in prompt_clean]
        if simple_matches and word_count < 25 and not any(ck in prompt_clean for ck in self.COMPLEXITY_KEYWORDS):
            return RoutingDecision(
                tier="basic",
                selected_model=self.tier_assignment.basic_model,
                confidence=0.90,
                reason=f"Heuristic: Simple query ({', '.join(simple_matches[:1])})."
            )

        code_matches = [cm for cm in self.CODE_MARKERS if cm in prompt_clean]
        if code_matches or "```" in prompt:
            return RoutingDecision(
                tier="complex",
                selected_model=self.tier_assignment.complex_model,
                confidence=0.95,
                reason=f"Heuristic: Code/Structured syntax detected ({', '.join(code_matches[:1])})."
            )

        complex_matches = [kw for kw in self.COMPLEXITY_KEYWORDS if kw in prompt_clean]
        if complex_matches and word_count > 20:
            return RoutingDecision(
                tier="complex",
                selected_model=self.tier_assignment.complex_model,
                confidence=0.92,
                reason=f"Heuristic: High complexity keywords ({', '.join(complex_matches[:1])})."
            )

        # 4. Tier 2: Semantic Classification (Intelligence Path)
        model_to_use = classification_model or self.tier_assignment.basic_model
        
        # First Pass: Classify current prompt only
        is_complex, needs_context = await self._semantic_classify(prompt, provider, model_to_use, use_history=False)

        # If ambiguity/short prompt detected, second pass with history
        if not is_complex and needs_context and len(history) > 1:
            is_complex, _ = await self._semantic_classify("", provider, model_to_use, use_history=True, context_msg=prompt)

        if is_complex:
            return RoutingDecision(
                tier="complex",
                selected_model=self.tier_assignment.complex_model,
                confidence=0.98, 
                reason="Semantic Classification: Model determined this is a complex reasoning task.",
                semantic_check_performed=True
            )
        else:
            return RoutingDecision(
                tier="basic",
                selected_model=self.tier_assignment.basic_model,
                confidence=0.98,
                reason="Semantic Classification: Model determined this is a simple task.",
                semantic_check_performed=True
            )

    async def _semantic_classify(self, prompt: str, provider: BaseProvider, model: str, use_history: bool = False, context_msg: Optional[str] = None) -> Tuple[bool, bool]:
        """
        Asks the LLM to classify if a prompt is 'complex' or 'simple'.
        Returns (is_complex, needs_context).
        """
        if not use_history:
            # Pass only current message for fast classification
            messages = [
                Message(role="system", content="You are a complexity classifier. Respond with exactly one word: 'complex' or 'simple'. If the prompt is too short to tell, respond 'needs_context'."),
                Message(role="user", content=f"Classify this user prompt: {prompt}")
            ]
        else:
            # Pass full history if context-dependent classification requested
            messages = [
                Message(role="system", content="You are a complexity classifier. Analyze the conversation history and the new prompt to decide if the next response should be complex or simple. Respond with one word from {'complex', 'simple'} followed by optional '|needs_context' (e.g., 'complex|needs_context')."),
                Message(role="user", content=f"Based on this conversation history, classify this new user prompt: {context_msg}")
            ]

        try:
            async for chunk in provider.generate_stream(messages, model=model):
                if chunk.event_type == "content_delta":
                    result = chunk.content.lower().strip()
                    # Format expected: 'complex|needs_context', 'simple|needs_context', 'complex', or 'simple'
                    parts = result.split('|')
                    is_comp = "complex" in parts[0]
                    needs_ctx = "needs_context" in parts if len(parts) > 1 else False
                    return is_comp, needs_ctx
        except Exception as e:
            print(f"[Router] Semantic classification failed ({e}), falling back to heuristics.")
            
        return len(prompt.split()) > 40, False
