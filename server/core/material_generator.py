"""
AI Course Material Generator for AODLF v0.4.3.
Generates Assignments, MCQ Quizzes, Flash Cards, and Revision Notes from
classroom resources, linked repositories, and optional teacher-uploaded draft files.
"""

import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple
import uuid

from server.multimodal.doc_loader import DocumentLoader
from server.providers.base import Message
from server.providers.manager import ProviderManager
from server.routing.smart_assignment import SmartModelAssigner
from server.routing.system_scanner import SystemScanner


class MaterialGenerationError(RuntimeError):
    """Raised when provider resolution or material generation fails."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _extract_json_object(raw_text: str) -> Dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Model returned an empty response.")

    # Strip markdown code fences if present
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    # Fallback: locate outermost {...}
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidate = text[start : end + 1]
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed

    raise ValueError("Model output did not contain a valid JSON object.")


def normalize_quiz_content(raw: Dict[str, Any], max_questions: Optional[int] = None) -> Dict[str, Any]:
    title = str(raw.get("title") or "").strip() or "Generated Quiz"
    raw_questions = raw.get("questions")
    if not isinstance(raw_questions, list) or not raw_questions:
        raise ValueError("Generated quiz JSON must include a non-empty 'questions' array.")

    limit = int(max_questions) if max_questions and int(max_questions) > 0 else len(raw_questions)
    questions: List[Dict[str, Any]] = []
    for idx, q in enumerate(raw_questions[:limit], start=1):
        if not isinstance(q, dict):
            continue
        q_text = str(q.get("question") or "").strip()
        raw_opts = q.get("options")
        if not q_text or not isinstance(raw_opts, list) or len(raw_opts) < 2:
            continue
        options = [str(opt).strip() for opt in raw_opts if str(opt).strip()]
        if len(options) < 2:
            continue
        try:
            c_idx = int(q.get("correct_index", 0))
        except Exception:
            c_idx = 0
        if c_idx < 0 or c_idx >= len(options):
            c_idx = 0
        questions.append(
            {
                "id": str(q.get("id") or f"q{idx}"),
                "question": q_text,
                "options": options,
                "correct_index": c_idx,
                "explanation": str(q.get("explanation") or "").strip(),
            }
        )
    if not questions:
        raise ValueError("No valid multiple-choice questions were generated.")

    return {
        "title": title,
        "questions": questions,
        "answer_key_notes": str(raw.get("answer_key_notes") or "").strip(),
    }


def normalize_flashcards_content(raw: Dict[str, Any]) -> Dict[str, Any]:
    title = str(raw.get("title") or "").strip() or "Generated Flash Cards"
    raw_cards = raw.get("cards")
    if not isinstance(raw_cards, list) or not raw_cards:
        raise ValueError("Generated flash cards JSON must include a non-empty 'cards' array.")

    cards: List[Dict[str, Any]] = []
    for idx, c in enumerate(raw_cards, start=1):
        if not isinstance(c, dict):
            continue
        question = str(c.get("question") or c.get("front") or "").strip()
        solution = str(c.get("solution") or c.get("answer") or c.get("back") or "").strip()
        explanation = str(c.get("explanation") or "").strip()
        if not question or not solution:
            continue
        cards.append(
            {
                "id": str(c.get("id") or f"c{idx}"),
                "question": question,
                "solution": solution,
                "explanation": explanation,
            }
        )
    if not cards:
        raise ValueError("No valid flash cards were generated.")

    return {
        "title": title,
        "cards": cards,
    }


def strip_quiz_answers(content: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Removes answer keys, correct_index, and explanations from quiz content for students."""
    if not isinstance(content, dict):
        return content
    questions = []
    for q in content.get("questions") or []:
        if not isinstance(q, dict):
            continue
        questions.append(
            {
                "id": q.get("id"),
                "question": q.get("question"),
                "options": list(q.get("options") or []),
            }
        )
    return {
        "title": content.get("title") or "Quiz",
        "questions": questions,
    }


def material_to_safe_rag_text(material: Dict[str, Any], markdown_text: Optional[str] = None) -> str:
    """Produces non-answer text suitable for classroom RAG indexing (never indexes quiz answers)."""
    mtype = material.get("material_type")
    title = material.get("title") or "Course Material"
    if mtype in ("assignment", "revision_notes"):
        body = (markdown_text or "").strip()
        if not body and material.get("stored_path") and Path(material["stored_path"]).exists():
            try:
                ctx = DocumentLoader.load(material["stored_path"], require_exists=True)
                body = (ctx.content or "").strip()
            except Exception:
                body = ""
        return f"# {title}\n\n{body}".strip()

    content = material.get("content") or {}
    if mtype == "quiz":
        lines = [f"# Quiz: {title} (Questions Only)"]
        for idx, q in enumerate(content.get("questions") or [], start=1):
            lines.append(f"\n{idx}. {q.get('question', '')}")
            for opt_i, opt in enumerate(q.get("options") or []):
                letter = chr(ord("a") + opt_i) if opt_i < 26 else str(opt_i + 1)
                lines.append(f"   {letter}. {opt}")
        return "\n".join(lines).strip()

    if mtype == "flashcards":
        lines = [f"# Flash Cards: {title}"]
        for idx, c in enumerate(content.get("cards") or [], start=1):
            lines.append(f"\nCard {idx} Question: {c.get('question', '')}")
            lines.append(f"Solution: {c.get('solution', '')}")
            if c.get("explanation"):
                lines.append(f"Explanation: {c.get('explanation')}")
        return "\n".join(lines).strip()

    return title


class MaterialGenerator:
    """Generates structured course materials via configured server-side LLM providers."""

    MAX_CONTEXT_CHARS = 24000

    def __init__(self, provider_manager: ProviderManager):
        self.provider_manager = provider_manager

    async def _resolve_provider_and_model(
        self,
        provider_id: Optional[str],
        model_id: Optional[str],
    ) -> Tuple[str, Any, str]:
        candidate_pids: List[str] = []
        if provider_id:
            candidate_pids.append(provider_id)
        default_pid = await self.provider_manager.resolve_default_provider_id()
        if default_pid and default_pid not in candidate_pids:
            candidate_pids.append(default_pid)
        for pid in self.provider_manager.get_configured_provider_ids():
            if pid not in candidate_pids:
                candidate_pids.append(pid)

        for pid in candidate_pids:
            provider = self.provider_manager.get_provider(pid)
            if not provider:
                continue
            try:
                models = await provider.list_models()
            except Exception:
                continue
            eligible = [m for m in models if SmartModelAssigner.is_eligible_model(m)]
            if not eligible:
                continue
            if model_id and any(m.id == model_id for m in eligible):
                return pid, provider, model_id
            specs = SystemScanner.scan()
            assigned = SmartModelAssigner.assign_tiers(eligible, pid, specs)
            chosen_model = assigned.complex_model or assigned.basic_model or eligible[0].id
            return pid, provider, chosen_model

        raise MaterialGenerationError(
            "No connected LLM provider with an eligible generative model is currently available.",
            status_code=503,
        )

    @classmethod
    def load_source_texts(
        cls,
        source_items: List[Tuple[str, str]],
    ) -> str:
        """
        Loads and evenly truncates source texts from (label, file_path) tuples
        so every chosen file contributes to the generation context.
        """
        if not source_items:
            return ""
        per_file_budget = max(1800, cls.MAX_CONTEXT_CHARS // max(1, len(source_items)))
        sections: List[str] = []
        for label, path_str in source_items:
            try:
                ctx = DocumentLoader.load(path_str, require_exists=True)
                text = (ctx.content or "").strip()
            except Exception as exc:
                text = f"[Could not parse text directly: {exc}]"
            if len(text) > per_file_budget:
                text = text[:per_file_budget] + "\n...[truncated]..."
            sections.append(f"=== SOURCE: {label} ===\n{text}")
        return "\n\n".join(sections)

    @staticmethod
    def _build_prompts(
        classroom_name: str,
        material_type: str,
        source_context: str,
        instructions: str = "",
        title: str = "",
        max_questions: Optional[int] = None,
        max_marks: Optional[float] = None,
    ) -> Tuple[str, str]:
        instr_block = (instructions or "").strip() or "None provided."
        title_hint = (title or "").strip() or "(Choose a clear, descriptive title)"

        if material_type == "assignment":
            marks_line = (
                f"Maximum Marks: {max_marks} (distribute marks sensibly across the questions so they sum to {max_marks})."
                if max_marks is not None
                else "Include suggested marks per question if appropriate."
            )
            system_prompt = (
                "You are an expert academic instructor creating a student assignment in clean Markdown.\n"
                "Rules:\n"
                "- Produce ONLY the Markdown assignment document (questions only; do NOT include an answer key unless explicitly requested).\n"
                "- Ground every question strictly in the provided source documents and teacher instructions.\n"
                "- Number questions clearly (1., 2., 3., ...) with sub-parts if helpful.\n"
                f"- {marks_line}"
            )
        elif material_type == "revision_notes":
            system_prompt = (
                "You are an expert academic instructor writing comprehensive, well-structured revision notes in Markdown.\n"
                "Rules:\n"
                "- Cover ALL major topics, definitions, theorems, workflows, and key examples found across ALL selected source documents.\n"
                "- Organize cleanly with Markdown headings (#, ##, ###), bullet points, tables where useful, and concise summaries.\n"
                "- Ground the notes strictly in the provided source materials."
            )
        elif material_type == "quiz":
            q_cap = int(max_questions) if max_questions and int(max_questions) > 0 else 10
            system_prompt = (
                "You are an expert academic instructor creating a multiple-choice quiz.\n"
                "Output MUST be a single valid JSON object ONLY (no prose before or after) with this exact schema:\n"
                "{\n"
                '  "title": "Quiz Title",\n'
                '  "questions": [\n'
                "    {\n"
                '      "id": "q1",\n'
                '      "question": "Question text",\n'
                '      "options": ["Option A", "Option B", "Option C", "Option D"],\n'
                '      "correct_index": 0,\n'
                '      "explanation": "Why this option is correct based on the sources"\n'
                "    }\n"
                "  ],\n"
                '  "answer_key_notes": "Optional overall grading/key notes"\n'
                "}\n"
                "Rules:\n"
                f"- Generate up to {q_cap} questions (respecting teacher instructions if they specify a number <= {q_cap}).\n"
                "- Number of choices per question is flexible (2 to 6+ choices); you may include combined choices like 'Both b. and d.' when appropriate.\n"
                "- If teacher instructions + attached draft files already contain questions or an answer key, convert/refine them accurately into this JSON schema.\n"
                "- 'correct_index' must be the 0-based integer index into 'options'."
            )
        elif material_type == "flashcards":
            system_prompt = (
                "You are an expert academic instructor creating study flash cards.\n"
                "Output MUST be a single valid JSON object ONLY (no prose before or after) with this exact schema:\n"
                "{\n"
                '  "title": "Flash Cards Title",\n'
                '  "cards": [\n'
                "    {\n"
                '      "id": "c1",\n'
                '      "question": "Front prompt / question",\n'
                '      "solution": "Concise direct answer",\n'
                '      "explanation": "Clear supporting explanation grounded in the source materials"\n'
                "    }\n"
                "  ]\n"
                "}\n"
                "Rules:\n"
                "- Cover key concepts across the selected source files (or convert attached teacher draft cards if provided).\n"
                "- Keep each card focused on one atomic concept."
            )
        else:
            raise MaterialGenerationError(f"Unsupported material type '{material_type}'.")

        user_prompt = (
            f"Classroom: {classroom_name}\n"
            f"Material Type: {material_type}\n"
            f"Requested Title: {title_hint}\n"
            f"Teacher Extra Instructions:\n{instr_block}\n\n"
            f"Source Materials:\n{source_context}"
        )
        return system_prompt, user_prompt

    async def generate(
        self,
        classroom_name: str,
        material_type: str,
        source_items: List[Tuple[str, str]],
        provider_id: Optional[str] = None,
        model_id: Optional[str] = None,
        instructions: str = "",
        title: str = "",
        max_questions: Optional[int] = None,
        max_marks: Optional[float] = None,
    ) -> Dict[str, Any]:
        chosen_pid, provider, chosen_model = await self._resolve_provider_and_model(provider_id, model_id)
        source_context = self.load_source_texts(source_items)
        if not source_context.strip():
            raise MaterialGenerationError("No readable text could be extracted from the selected source files.")

        sys_prompt, usr_prompt = self._build_prompts(
            classroom_name=classroom_name,
            material_type=material_type,
            source_context=source_context,
            instructions=instructions,
            title=title,
            max_questions=max_questions,
            max_marks=max_marks,
        )

        chunks: List[str] = []
        async for chunk in provider.generate_stream(
            messages=[
                Message(role="system", content=sys_prompt),
                Message(role="user", content=usr_prompt),
            ],
            model=chosen_model,
            temperature=0.4 if material_type in ("quiz", "flashcards") else 0.5,
        ):
            if chunk.event_type == "content_delta":
                chunks.append(chunk.content)
            elif chunk.event_type == "error":
                raise MaterialGenerationError(f"Provider error: {chunk.content}", status_code=502)

        raw_output = "".join(chunks).strip()
        if not raw_output:
            raise MaterialGenerationError("Model returned an empty response.", status_code=502)

        resolved_title = (title or "").strip()
        if material_type in ("assignment", "revision_notes"):
            md = raw_output
            if not resolved_title:
                first_h = re.search(r"(?m)^#\s+(.+)$", md)
                if first_h:
                    resolved_title = first_h.group(1).strip()
                else:
                    default_lbl = "Assignment" if material_type == "assignment" else "Revision Notes"
                    resolved_title = f"{classroom_name} — {default_lbl}"
            return {
                "title": resolved_title,
                "markdown_content": md,
                "content_json": None,
                "provider_id": chosen_pid,
                "model_id": chosen_model,
            }

        try:
            parsed = _extract_json_object(raw_output)
            if material_type == "quiz":
                norm = normalize_quiz_content(parsed, max_questions=max_questions)
            else:
                norm = normalize_flashcards_content(parsed)
        except Exception as exc:
            raise MaterialGenerationError(f"Failed to parse generated {material_type} structure: {exc}", status_code=502)

        if resolved_title:
            norm["title"] = resolved_title
        else:
            resolved_title = norm.get("title") or f"{classroom_name} — {material_type.title()}"

        return {
            "title": resolved_title,
            "markdown_content": None,
            "content_json": norm,
            "provider_id": chosen_pid,
            "model_id": chosen_model,
        }
