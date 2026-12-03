"""
Hierarchical Multi-Model Switching & Anti-Loop Controller.
Allows lower-tier or text-only models to deliberate and delegate upward or laterally
to specialized models (e.g., Vision or Complex) within a strictly acyclic tier graph.
"""

from dataclasses import dataclass, field
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from server.routing.smart_assignment import TierAssignment


TIER_RANK: Dict[str, int] = {
    "default": 0,
    "basic": 0,
    "vision": 1,
    "complex": 1,
}

ATTACH_IMAGE_DIRECTIVE_RE = re.compile(
    r"^`*\s*\[\[ATTACH_IMAGE\s*:\s*([^\]]+?)\s*\]\]\s*`*$",
    re.IGNORECASE,
)
DELEGATE_DIRECTIVE_RE = re.compile(
    r"^`*\s*\[\[DELEGATE\s*:\s*(vision|complex|basic|default)(?:\s*:\s*([^\]|]+?))?(?:\s*\|\s*([^\]]+?))?\s*\]\]\s*`*$",
    re.IGNORECASE,
)

_DIRECTIVE_PREFIXES: Tuple[str, ...] = ("[[ATTACH_IMAGE:", "[[DELEGATE:")


@dataclass
class DelegationDirective:
    """Parsed model-emitted delegation directive."""
    target_tier: str
    target_ref: Optional[str] = None
    reason: Optional[str] = None


@dataclass
class ModelHop:
    """Audit record for a single hierarchical transition within a turn."""
    from_tier: str
    from_model: str
    to_tier: str
    to_model: str
    trigger: str
    reason: str
    promoted_image_ids: List[str] = field(default_factory=list)


@dataclass
class DelegationTargetInfo:
    """Describes an eligible secondary model tier available for model deliberation."""
    tier: str
    model_id: str
    description: str


def parse_attach_image_directive(text: str) -> Optional[str]:
    """Parses [[ATTACH_IMAGE:<id>]] and returns the requested image identifier or None."""
    match = ATTACH_IMAGE_DIRECTIVE_RE.match((text or "").strip())
    if not match:
        return None
    return match.group(1).strip()


def parse_delegate_directive(text: str) -> Optional[DelegationDirective]:
    """Parses [[DELEGATE:<tier>[:<ref>][|<reason>]]] and returns a DelegationDirective or None."""
    match = DELEGATE_DIRECTIVE_RE.match((text or "").strip())
    if not match:
        return None
    target_tier = match.group(1).strip().lower()
    target_ref = match.group(2).strip() if match.group(2) else None
    reason = match.group(3).strip() if match.group(3) else None
    return DelegationDirective(
        target_tier=target_tier,
        target_ref=target_ref,
        reason=reason,
    )


def could_be_directive_prefix(buffer: str, max_len: int = 220) -> bool:
    """
    Returns True only while a buffered stream prefix could still complete into
    a valid [[ATTACH_IMAGE:...]] or [[DELEGATE:...]] control directive.
    Normal prose returns False immediately so output streams without buffering delay.
    """
    stripped = buffer.lstrip(" \t\r\n`")
    if not stripped:
        return len(buffer) <= 16

    upper = stripped.upper()
    if any(prefix.startswith(upper) for prefix in _DIRECTIVE_PREFIXES):
        return True

    if any(upper.startswith(prefix) for prefix in _DIRECTIVE_PREFIXES):
        return "]]" not in stripped and len(stripped) < max_len and "\n\n" not in stripped

    return False


class HierarchicalModelController:
    """
    Enforces DAG-based hierarchical model switching within a single turn:
    - Once a model/tier has been visited, switching back to it is blocked.
    - Downward transitions (higher tier rank -> lower tier rank) are disallowed.
    - Parallel and upward transitions to unvisited models are allowed up to max_switches.
    - Switching to Vision is permitted only when the current model lacks vision
      and at least one image exists in the active session.
    """

    def __init__(
        self,
        tier_assignment: TierAssignment,
        initial_tier: str,
        initial_model: str,
        initial_supports_vision: bool,
        has_session_images: bool,
        allow_switching: bool = True,
        max_switches: int = 2,
    ) -> None:
        self.tier_assignment = tier_assignment
        self.initial_tier = (initial_tier or "default").lower()
        self.initial_model = initial_model
        self.current_tier = self.initial_tier
        self.current_model = initial_model
        self.current_supports_vision = initial_supports_vision
        self.has_session_images = has_session_images
        self.allow_switching = allow_switching and (self.initial_tier != "override")
        self.max_switches = max_switches

        self.visited_tiers: Set[str] = {self.initial_tier}
        if self.initial_tier in ("basic", "default") and (
            tier_assignment.basic_model == tier_assignment.default_model
        ):
            self.visited_tiers.add("basic")
            self.visited_tiers.add("default")

        self.visited_models: Set[str] = {initial_model}
        self.hops: List[ModelHop] = []
        self.switches_performed: int = 0

    def resolve_tier_model(self, target_tier: str) -> Optional[str]:
        """Maps a tier name to its configured model ID."""
        t = (target_tier or "").strip().lower()
        if t == "basic":
            return self.tier_assignment.basic_model
        if t == "complex":
            return self.tier_assignment.complex_model
        if t == "vision":
            return self.tier_assignment.vision_model
        if t == "default":
            return self.tier_assignment.default_model
        return None

    def can_switch_to(self, target_tier: str) -> Tuple[bool, Optional[str], str]:
        """
        Validates whether transitioning from the current tier/model to target_tier
        is permitted under the acyclic hierarchical routing rules.
        Returns (allowed, resolved_target_model, reason).
        """
        target = (target_tier or "").strip().lower()

        if not self.allow_switching:
            return False, None, "Hierarchical switching is disabled (manual override active)."

        if self.switches_performed >= self.max_switches:
            return False, None, f"Reached maximum secondary switch limit ({self.max_switches})."

        if target not in TIER_RANK:
            return False, None, f"Unknown target tier '{target_tier}'."

        if target in self.visited_tiers:
            return False, None, f"Tier '{target}' was already visited in this turn (loop prevention)."

        current_rank = TIER_RANK.get(self.current_tier, 0)
        target_rank = TIER_RANK[target]
        if target_rank < current_rank:
            return (
                False,
                None,
                f"Downward switching from '{self.current_tier}' to '{target}' is disallowed.",
            )

        target_model = self.resolve_tier_model(target)
        if not target_model:
            return False, None, f"No model is configured for '{target}' tier."

        if target == "vision":
            if self.current_supports_vision:
                return False, None, f"Current model '{self.current_model}' already supports vision."
            if not self.has_session_images:
                return False, None, "No images exist in the active session for vision inspection."

        if target_model in self.visited_models:
            return (
                False,
                None,
                f"Target model '{target_model}' was already used in this turn.",
            )

        return True, target_model, f"Eligible transition from '{self.current_tier}' to '{target}'."

    def get_allowed_targets(self) -> List[DelegationTargetInfo]:
        """Returns secondary model tiers currently reachable from the active tier."""
        targets: List[DelegationTargetInfo] = []
        descriptions = {
            "vision": "Multimodal vision model for inspecting raw image pixels when OCR/text is insufficient.",
            "complex": "High-capacity reasoning model for deep analysis, multi-step logic, or complex code.",
        }
        for tier in ("vision", "complex"):
            allowed, model_id, _ = self.can_switch_to(tier)
            if allowed and model_id:
                targets.append(
                    DelegationTargetInfo(
                        tier=tier,
                        model_id=model_id,
                        description=descriptions[tier],
                    )
                )
        return targets

    def record_switch(
        self,
        target_tier: str,
        target_model: str,
        target_supports_vision: bool,
        reason: str,
        trigger: str = "model_deliberation",
        promoted_image_ids: Optional[List[str]] = None,
    ) -> ModelHop:
        """Records an executed model transition and locks previously visited tiers/models."""
        target = target_tier.strip().lower()
        hop = ModelHop(
            from_tier=self.current_tier,
            from_model=self.current_model,
            to_tier=target,
            to_model=target_model,
            trigger=trigger,
            reason=reason,
            promoted_image_ids=list(promoted_image_ids or []),
        )
        self.hops.append(hop)
        self.switches_performed += 1
        self.current_tier = target
        self.current_model = target_model
        self.current_supports_vision = target_supports_vision
        self.visited_tiers.add(target)
        if target in ("basic", "default") and (
            self.tier_assignment.basic_model == self.tier_assignment.default_model
        ):
            self.visited_tiers.add("basic")
            self.visited_tiers.add("default")
        self.visited_models.add(target_model)
        return hop

    def to_metadata(self) -> Dict[str, Any]:
        """Serializes hierarchical routing trace for SSE metadata and CLI display."""
        return {
            "switched": bool(self.hops),
            "hop_count": len(self.hops),
            "initial_tier": self.initial_tier,
            "initial_model": self.initial_model,
            "final_tier": self.current_tier,
            "final_model": self.current_model,
            "visited_tiers": sorted(self.visited_tiers),
            "hops": [
                {
                    "from_tier": h.from_tier,
                    "from_model": h.from_model,
                    "to_tier": h.to_tier,
                    "to_model": h.to_model,
                    "trigger": h.trigger,
                    "reason": h.reason,
                    "promoted_image_ids": h.promoted_image_ids,
                }
                for h in self.hops
            ],
        }
