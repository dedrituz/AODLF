"""
Annotated Context Object formatter.
Wraps extracted media and documents in structured metadata to prevent context drift.
"""

from dataclasses import dataclass, asdict
import json
from typing import Any, Dict, Optional


@dataclass
class AnnotatedContextObject:
    type: str = "media_context"  # "media_context", "document_context", "system_context"
    source: str = ""
    method: str = "OCR"  # "OCR", "Vision", "DOC_LOADER", "RAG", "RAG_MEMORY"
    confidence: float = 1.0
    content: str = ""
    metadata: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        if self.metadata is None:
            del d["metadata"]
        return d

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    def to_prompt_block(self) -> str:
        """Formats the context object as an annotated structured block for LLM consumption."""
        meta = self.metadata or {}
        if self.method == "RAG_MEMORY":
            header = f"[RECALLED EPISODIC MEMORY: {self.source}]"
        elif self.method == "MCP_WEB_SEARCH":
            header = f"[WEB SEARCH RESULTS (MCP): {self.source}]"
        elif self.method == "RAG":
            header = f"[RETRIEVED RAG CONTEXT: {self.source}]"
        elif self.type == "document_context":
            header = f"[ATTACHED DOCUMENT CONTEXT: {self.source}]"
        else:
            header = f"[ATTACHED CONTEXT: {self.source}]"

        details = [f"Method: {self.method}", f"Confidence: {self.confidence:.2f}"]
        if meta.get("page_number"):
            details.append(f"Page: {meta['page_number']}")
        if meta.get("section_title"):
            details.append(f"Section: {meta['section_title']}")
        if meta.get("chunk_index") is not None and meta.get("total_chunks"):
            details.append(f"Chunk: {meta['chunk_index'] + 1}/{meta['total_chunks']}")
        if meta.get("turn_range"):
            details.append(f"Turns: {meta['turn_range']}")
        if meta.get("is_overview"):
            details.append("Role: Document Overview")

        return (
            f"{header}\n"
            f"{' | '.join(details)}\n"
            f"--- BEGIN CONTENT ---\n"
            f"{self.content}\n"
            f"--- END CONTENT ---"
        )
