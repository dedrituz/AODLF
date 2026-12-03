"""
Smart tier assignment and routing configuration for models.
Automatically maps generative models to Basic, Complex, Vision, and Default tiers
using capability verification, parameter count, overall model footprint, and hardware limits,
and supports interactive veto / sequential customization.
"""

from dataclasses import dataclass, field
import re
from typing import Dict, List, Optional, Tuple
from server.providers.base import BaseProvider, ModelInfo, is_non_generative_category
from server.routing.system_scanner import SystemHardwareSpecs


_PARAM_SIZE_RE = re.compile(
    r"(?<![a-z0-9])e?(\d+(?:\.\d+)?)\s*([bm])(?![a-z0-9])",
    re.IGNORECASE,
)


@dataclass
class TierAssignment:
    basic_model: str
    complex_model: str
    vision_model: Optional[str]
    default_model: str
    provider_id: str
    reasoning: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Optional[str]]:
        return {
            "basic_model": self.basic_model,
            "complex_model": self.complex_model,
            "vision_model": self.vision_model,
            "default_model": self.default_model,
            "provider_id": self.provider_id
        }


class SmartModelAssigner:
    """Assigns eligible generative models into tiered routing buckets based on capabilities, size, and hardware specs."""

    @staticmethod
    def is_eligible_model(model: ModelInfo) -> bool:
        """
        Verifies a model can perform generative inference.
        Checks capability metadata (thinking short-circuits completion; if both are missing,
        or if the model belongs to a general non-generative category, it is excluded).
        """
        if not model.capabilities.supports_generation:
            return False
        if is_non_generative_category(model.id):
            return False
        return True

    @staticmethod
    def parse_param_num(size_str: str, model_id: str = "") -> Optional[float]:
        """Extracts parameter count in billions from metadata string or model identifier."""
        for candidate in (size_str or "", model_id or ""):
            match = _PARAM_SIZE_RE.search(candidate)
            if match:
                value = float(match.group(1))
                unit = match.group(2).lower()
                return value / 1000.0 if unit == "m" else value
        return None

    @staticmethod
    def _effective_param_num(model: ModelInfo) -> float:
        """Returns parsed parameter count in billions, falling back to footprint size or 8B default."""
        parsed = SmartModelAssigner.parse_param_num(model.parameter_size or "", model.id)
        if parsed is not None:
            return parsed
        if model.size_gb is not None:
            # Estimate parameter scale from on-disk size when parameter count metadata is unavailable.
            return model.size_gb / 0.7
        return 8.0

    @staticmethod
    def _compute_memory_budgets(
        hardware_specs: Optional[SystemHardwareSpecs],
    ) -> Tuple[Optional[float], Optional[float]]:
        """Computes (fast_memory_gb, max_runnable_gb) from detected local hardware specs."""
        if hardware_specs is None:
            return None, None
        fast_mem_gb = (
            hardware_specs.vram_total_gb
            if hardware_specs.vram_total_gb
            else (hardware_specs.ram_available_gb * 0.85)
        )
        max_runnable_gb = (hardware_specs.vram_total_gb or 0.0) + max(
            hardware_specs.ram_available_gb,
            hardware_specs.ram_total_gb * 0.75,
        )
        return fast_mem_gb, max_runnable_gb

    @staticmethod
    def _fits_budget(model: ModelInfo, budget_gb: Optional[float]) -> bool:
        """Checks whether a local model's disk/memory footprint fits within budget_gb."""
        if not model.is_local or budget_gb is None or model.size_gb is None:
            return True
        return model.size_gb <= budget_gb

    @staticmethod
    def _basic_sort_key(model: ModelInfo, fast_mem_gb: Optional[float]) -> Tuple:
        """Ranks candidates for fast/low-cost Basic and Vision tiers."""
        if model.is_local:
            fits_fast = 0 if SmartModelAssigner._fits_budget(model, fast_mem_gb) else 1
            footprint = (
                float(model.size_bytes)
                if (model.size_bytes and model.size_bytes > 0)
                else float("inf")
            )
            return (
                fits_fast,
                SmartModelAssigner._effective_param_num(model),
                footprint,
                model.id.lower(),
            )
        total_cost = model.cost_per_1m_input + model.cost_per_1m_output
        return (
            0 if total_cost > 0 else 1,
            total_cost,
            SmartModelAssigner._effective_param_num(model),
            model.id.lower(),
        )

    @staticmethod
    def _complex_sort_key(model: ModelInfo) -> Tuple:
        """Ranks candidates for high-capability Complex reasoning tier."""
        if model.is_local:
            return (
                SmartModelAssigner._effective_param_num(model),
                model.size_bytes or 0,
                model.context_length,
                model.id.lower(),
            )
        parsed = SmartModelAssigner.parse_param_num(model.parameter_size or "", model.id)
        return (
            parsed if parsed is not None else 0.0,
            model.cost_per_1m_input + model.cost_per_1m_output,
            model.context_length,
            model.id.lower(),
        )

    @staticmethod
    def _format_model_metrics(model: ModelInfo) -> str:
        """Builds a concise human-readable metric string for routing rationales."""
        parts: List[str] = []
        if model.parameter_size and model.parameter_size not in ("Unknown", "Cloud API"):
            parts.append(model.parameter_size)
        if model.size_bytes and model.size_bytes > 0:
            parts.append(model.size_display)
        if not model.is_local:
            total_cost = model.cost_per_1m_input + model.cost_per_1m_output
            if total_cost > 0:
                parts.append(f"${model.cost_per_1m_input:.2f}/${model.cost_per_1m_output:.2f} per 1M")
        return ", ".join(parts) if parts else "default specs"

    @staticmethod
    def assign_tiers(
        models: List[ModelInfo],
        provider_id: str,
        hardware_specs: Optional[SystemHardwareSpecs] = None
    ) -> TierAssignment:
        eligible = [m for m in models if SmartModelAssigner.is_eligible_model(m)]
        if not eligible:
            status_msg = (
                "No models found, using fallback defaults."
                if not models
                else "No eligible generative models supporting thinking or completion were found; using fallback defaults."
            )
            return TierAssignment(
                basic_model="default",
                complex_model="default",
                vision_model=None,
                default_model="default",
                provider_id=provider_id,
                reasoning={"status": status_msg}
            )

        fast_mem_gb, max_runnable_gb = SmartModelAssigner._compute_memory_budgets(hardware_specs)
        reasons: Dict[str, str] = {}

        # 1. Basic Tier: smallest/cheapest eligible generative model fitting fast memory
        basic_model = min(
            eligible,
            key=lambda m: SmartModelAssigner._basic_sort_key(m, fast_mem_gb),
        )
        basic_candidate = basic_model.id
        basic_metrics = SmartModelAssigner._format_model_metrics(basic_model)
        if basic_model.is_local:
            if (
                fast_mem_gb is not None
                and SmartModelAssigner._fits_budget(basic_model, fast_mem_gb)
                and basic_model.size_gb is not None
            ):
                reasons["basic"] = (
                    f"Selected '{basic_candidate}' ({basic_metrics}; smallest generative model fitting fast memory)."
                )
            else:
                reasons["basic"] = (
                    f"Selected '{basic_candidate}' ({basic_metrics}; smallest generative parameter/size footprint for low latency)."
                )
        else:
            reasons["basic"] = (
                f"Selected '{basic_candidate}' ({basic_metrics}; most lightweight/cost-efficient generative model)."
            )

        # 2. Vision Tier: fastest eligible vision-capable generative model
        vision_candidate: Optional[str] = None
        vis_models = [m for m in eligible if m.capabilities.vision]
        if not vis_models:
            vis_models = [m for m in eligible if BaseProvider._heuristic_vision_check(m.id)]

        if vis_models:
            vision_model = min(
                vis_models,
                key=lambda m: SmartModelAssigner._basic_sort_key(m, fast_mem_gb),
            )
            vision_candidate = vision_model.id
            vis_metrics = SmartModelAssigner._format_model_metrics(vision_model)
            if (
                vision_model.is_local
                and fast_mem_gb is not None
                and SmartModelAssigner._fits_budget(vision_model, fast_mem_gb)
                and vision_model.size_gb is not None
            ):
                reasons["vision"] = (
                    f"Selected '{vision_candidate}' ({vis_metrics}; vision-capable generative model fitting fast memory)."
                )
            else:
                reasons["vision"] = (
                    f"Selected '{vision_candidate}' ({vis_metrics}; vision-capable generative model)."
                )

        # 3. Complex Tier: highest-capacity thinking/generative model within runnable memory budget
        runnable = (
            [m for m in eligible if SmartModelAssigner._fits_budget(m, max_runnable_gb)]
            if max_runnable_gb is not None
            else eligible
        )

        if max_runnable_gb is not None and not runnable:
            complex_model = min(
                eligible,
                key=lambda m: SmartModelAssigner._basic_sort_key(m, fast_mem_gb),
            )
            complex_candidate = complex_model.id
            complex_metrics = SmartModelAssigner._format_model_metrics(complex_model)
            reasons["complex"] = (
                f"Selected '{complex_candidate}' ({complex_metrics}; all models exceed estimated {max_runnable_gb:.1f} GB memory budget, falling back to smallest candidate)."
            )
        else:
            complex_pool = runnable if max_runnable_gb is not None else eligible
            if len(complex_pool) == 1:
                complex_model = complex_pool[0]
                complex_candidate = complex_model.id
                complex_metrics = SmartModelAssigner._format_model_metrics(complex_model)
                reasons["complex"] = (
                    f"Selected '{complex_candidate}' ({complex_metrics}; single generative model within memory budget)."
                )
            else:
                thinking_pool = [m for m in complex_pool if m.capabilities.thinking]
                if thinking_pool:
                    complex_model = max(thinking_pool, key=SmartModelAssigner._complex_sort_key)
                    role_note = "dedicated reasoning / thinking model"
                else:
                    complex_model = max(complex_pool, key=SmartModelAssigner._complex_sort_key)
                    role_note = "largest generative model capacity"

                complex_candidate = complex_model.id
                complex_metrics = SmartModelAssigner._format_model_metrics(complex_model)
                mem_note = ""
                if (
                    complex_model.is_local
                    and fast_mem_gb is not None
                    and complex_model.size_gb is not None
                    and complex_model.size_gb > fast_mem_gb
                ):
                    mem_note = "; fits combined memory with RAM offload"
                reasons["complex"] = (
                    f"Selected '{complex_candidate}' ({complex_metrics}; {role_note}{mem_note})."
                )

        # 4. Default Tier
        default_candidate = basic_candidate
        reasons["default"] = f"Defaulting to '{default_candidate}'."

        return TierAssignment(
            basic_model=basic_candidate,
            complex_model=complex_candidate,
            vision_model=vision_candidate,
            default_model=default_candidate,
            provider_id=provider_id,
            reasoning=reasons
        )
