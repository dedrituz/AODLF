"""
Structure-aware semantic document chunker and overview extractor for AODLF RAG.
Preserves PDF page boundaries, Markdown section headers, and code symbol boundaries.
"""

from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple

from server.config.settings import RAG_CHUNK_OVERLAP_TOKENS, RAG_CHUNK_SIZE_TOKENS
from server.multimodal.context_formatter import AnnotatedContextObject


@dataclass
class DocumentChunk:
    """Single indexed unit of a document with structural provenance."""
    chunk_id: str
    doc_id: str
    source_path: str
    file_name: str
    chunk_index: int
    total_chunks: int
    content: str
    token_count: int
    page_number: Optional[int] = None
    section_title: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class DocumentOverview:
    """High-level structural summary extracted during document ingestion."""
    doc_id: str
    source_path: str
    file_name: str
    file_type: str
    total_tokens: int
    total_chunks: int
    page_count: Optional[int] = None
    headings: List[str] = field(default_factory=list)
    summary_preview: str = ""

    def to_context_text(self) -> str:
        """Formats the document overview into concise context text for broad queries."""
        lines = [
            f"Document: {self.file_name} ({self.file_type.upper()})",
            f"Size: ~{self.total_tokens:,} tokens across {self.total_chunks} indexed chunk(s)"
            + (f", {self.page_count} page(s)" if self.page_count else ""),
        ]
        if self.headings:
            lines.append("Key Sections / Symbols:\n  - " + "\n  - ".join(self.headings[:15]))
        if self.summary_preview:
            lines.append(f"Opening Excerpt:\n{self.summary_preview}")
        return "\n".join(lines)


class SmartChunker:
    """Splits documents along semantic and structural boundaries."""

    CODE_EXTENSIONS = {".py", ".js", ".ts", ".c", ".cpp", ".rs", ".go", ".java"}
    PDF_PAGE_RE = re.compile(r"^--- Page (\d+) of (\d+) ---$", re.MULTILINE)
    MD_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")
    CODE_SYMBOL_RE = re.compile(
        r"^(?:async\s+def|def|class|function|export\s+(?:default\s+)?(?:function|class|const)|fn|struct|impl|interface|type)\s+([A-Za-z_][A-Za-z0-9_]*)"
    )

    @staticmethod
    def estimate_tokens(text: str) -> int:
        """Fast token estimation (~4 chars per token)."""
        if not text:
            return 0
        return max(1, len(text) // 4)

    @staticmethod
    def compute_doc_id(source_path: str, content: str) -> str:
        """Computes a stable content-addressed document identifier."""
        digest = hashlib.sha256(f"{source_path}\n{content}".encode("utf-8", errors="replace")).hexdigest()
        return digest[:16]

    @classmethod
    def _split_text_blocks(
        cls,
        text: str,
        max_tokens: int,
        overlap_tokens: int,
        separator_pattern: str = r"\n\s*\n",
    ) -> List[str]:
        """Splits a text block by paragraphs/sentences/lines while keeping overlap."""
        text = text.strip()
        if not text:
            return []
        if cls.estimate_tokens(text) <= max_tokens:
            return [text]

        # Break into atomic units (paragraphs first, then lines, then sentences, then chars)
        paragraphs = [p.strip() for p in re.split(separator_pattern, text) if p.strip()]
        units: List[str] = []
        for para in paragraphs:
            if cls.estimate_tokens(para) <= max_tokens:
                units.append(para)
            else:
                # Split oversized paragraph by lines or sentences
                sub_parts = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n", para) if s.strip()]
                for part in sub_parts:
                    if cls.estimate_tokens(part) <= max_tokens:
                        units.append(part)
                    else:
                        # Hard character window split for massive unpunctuated lines
                        char_limit = max(200, max_tokens * 4)
                        char_step = max(100, char_limit - overlap_tokens * 4)
                        for idx in range(0, len(part), char_step):
                            slice_text = part[idx : idx + char_limit].strip()
                            if slice_text:
                                units.append(slice_text)

        chunks: List[str] = []
        current_units: List[str] = []
        current_tokens = 0

        for unit in units:
            u_tokens = cls.estimate_tokens(unit)
            if current_units and current_tokens + u_tokens > max_tokens:
                chunks.append("\n\n".join(current_units))

                # Build overlap tail from current_units
                overlap_units: List[str] = []
                overlap_tok = 0
                for prev in reversed(current_units):
                    p_tok = cls.estimate_tokens(prev)
                    if overlap_tok + p_tok <= overlap_tokens or not overlap_units:
                        if overlap_tok + p_tok <= max_tokens // 2:
                            overlap_units.insert(0, prev)
                            overlap_tok += p_tok
                        else:
                            break
                    else:
                        break
                current_units = overlap_units
                current_tokens = overlap_tok

            current_units.append(unit)
            current_tokens += u_tokens

        if current_units:
            tail = "\n\n".join(current_units)
            if not chunks or tail != chunks[-1]:
                chunks.append(tail)

        return chunks

    @classmethod
    def _chunk_pdf(
        cls,
        content: str,
        max_tokens: int,
        overlap_tokens: int,
    ) -> Tuple[List[Dict[str, Any]], List[str], Optional[int]]:
        """Chunks hybrid PDF output while preserving per-page citations."""
        matches = list(cls.PDF_PAGE_RE.finditer(content))
        if not matches:
            blocks = cls._split_text_blocks(content, max_tokens, overlap_tokens)
            return [{"text": b, "page_number": None, "section_title": None, "meta": {}} for b in blocks], [], None

        raw_chunks: List[Dict[str, Any]] = []
        headings: List[str] = []
        total_pages = int(matches[0].group(2))

        for i, m in enumerate(matches):
            page_num = int(m.group(1))
            start = m.end()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(content)
            page_text = content[start:end].strip()
            if not page_text:
                continue

            # Detect short title-like lines for overview headings
            for line in page_text.splitlines()[:12]:
                stripped = line.strip()
                if 4 <= len(stripped) <= 90 and not stripped.startswith("[") and (
                    stripped.isupper()
                    or re.match(r"^(?:Chapter|Section|\d+(?:\.\d+)*)\b", stripped, re.IGNORECASE)
                ):
                    heading_label = f"p.{page_num}: {stripped}"
                    if heading_label not in headings and len(headings) < 15:
                        headings.append(heading_label)

            page_blocks = cls._split_text_blocks(page_text, max_tokens, overlap_tokens)
            for block in page_blocks:
                raw_chunks.append({
                    "text": block,
                    "page_number": page_num,
                    "section_title": f"Page {page_num}",
                    "meta": {"page_number": page_num},
                })

        return raw_chunks, headings, total_pages

    @classmethod
    def _chunk_code(
        cls,
        content: str,
        max_tokens: int,
        overlap_tokens: int,
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Chunks source code along top-level symbol boundaries with line tracking."""
        lines = content.splitlines()
        if not lines:
            return [], []

        sections: List[Tuple[Optional[str], int, int, str]] = []
        current_symbol: Optional[str] = None
        current_start = 1
        buffer: List[str] = []
        headings: List[str] = []

        for line_idx, line in enumerate(lines, start=1):
            is_top_level = len(line) > 0 and not line[0].isspace()
            sym_match = cls.CODE_SYMBOL_RE.match(line.strip()) if is_top_level else None
            if sym_match and buffer:
                sections.append((current_symbol, current_start, line_idx - 1, "\n".join(buffer)))
                buffer = []
                current_start = line_idx
            if sym_match:
                current_symbol = sym_match.group(0)
                if len(headings) < 15:
                    headings.append(f"L{line_idx}: {current_symbol}")
            buffer.append(line)

        if buffer:
            sections.append((current_symbol, current_start, len(lines), "\n".join(buffer)))

        raw_chunks: List[Dict[str, Any]] = []
        acc_text: List[str] = []
        acc_tokens = 0
        acc_start = 1
        acc_end = 1
        acc_symbols: List[str] = []

        def flush_acc():
            nonlocal acc_text, acc_tokens, acc_symbols
            if not acc_text:
                return
            joined = "\n\n".join(acc_text).strip()
            sec_label = ", ".join(dict.fromkeys(acc_symbols)) if acc_symbols else f"Lines {acc_start}-{acc_end}"
            raw_chunks.append({
                "text": joined,
                "page_number": None,
                "section_title": sec_label,
                "meta": {"start_line": acc_start, "end_line": acc_end},
            })
            acc_text = []
            acc_tokens = 0
            acc_symbols = []

        for sym, s_line, e_line, sec_text in sections:
            sec_text = sec_text.strip()
            if not sec_text:
                continue
            sec_tok = cls.estimate_tokens(sec_text)
            if sec_tok > max_tokens:
                flush_acc()
                # Split large function/class by line windows
                sub_lines = sec_text.splitlines()
                win_lines: List[str] = []
                win_tokens = 0
                win_start = s_line
                for offset, ln in enumerate(sub_lines):
                    ln_tok = cls.estimate_tokens(ln) + 1
                    if win_lines and win_tokens + ln_tok > max_tokens:
                        win_end = s_line + offset - 1
                        raw_chunks.append({
                            "text": "\n".join(win_lines),
                            "page_number": None,
                            "section_title": sym or f"Lines {win_start}-{win_end}",
                            "meta": {"start_line": win_start, "end_line": win_end},
                        })
                        # Keep overlap lines
                        overlap_lines: List[str] = []
                        ov_tok = 0
                        for prev_ln in reversed(win_lines):
                            pt = cls.estimate_tokens(prev_ln) + 1
                            if ov_tok + pt <= overlap_tokens:
                                overlap_lines.insert(0, prev_ln)
                                ov_tok += pt
                            else:
                                break
                        win_lines = overlap_lines
                        win_tokens = ov_tok
                        win_start = max(s_line, win_end - len(overlap_lines) + 1)
                    win_lines.append(ln)
                    win_tokens += ln_tok
                if win_lines:
                    raw_chunks.append({
                        "text": "\n".join(win_lines),
                        "page_number": None,
                        "section_title": sym or f"Lines {win_start}-{e_line}",
                        "meta": {"start_line": win_start, "end_line": e_line},
                    })
            else:
                if acc_text and acc_tokens + sec_tok > max_tokens:
                    flush_acc()
                    acc_start = s_line
                if not acc_text:
                    acc_start = s_line
                acc_end = e_line
                acc_text.append(sec_text)
                acc_tokens += sec_tok
                if sym:
                    acc_symbols.append(sym)

        flush_acc()
        return raw_chunks, headings

    @classmethod
    def _chunk_prose_or_markdown(
        cls,
        content: str,
        max_tokens: int,
        overlap_tokens: int,
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Chunks Markdown, DOCX, or plain text while tracking active headings."""
        lines = content.splitlines()
        sections: List[Tuple[Optional[str], str]] = []
        current_heading: Optional[str] = None
        buf: List[str] = []
        headings: List[str] = []

        for line in lines:
            md_m = cls.MD_HEADING_RE.match(line.strip())
            if md_m:
                if buf and "\n".join(buf).strip():
                    sections.append((current_heading, "\n".join(buf).strip()))
                    buf = []
                current_heading = md_m.group(2).strip()
                if current_heading not in headings and len(headings) < 15:
                    headings.append(current_heading)
            buf.append(line)

        if buf and "\n".join(buf).strip():
            sections.append((current_heading, "\n".join(buf).strip()))

        if not sections:
            sections = [(None, content.strip())]

        raw_chunks: List[Dict[str, Any]] = []
        for sec_title, sec_text in sections:
            blocks = cls._split_text_blocks(sec_text, max_tokens, overlap_tokens)
            for block in blocks:
                raw_chunks.append({
                    "text": block,
                    "page_number": None,
                    "section_title": sec_title,
                    "meta": {},
                })

        return raw_chunks, headings

    @classmethod
    def chunk_document(
        cls,
        doc_ctx: AnnotatedContextObject,
        chunk_size_tokens: int = RAG_CHUNK_SIZE_TOKENS,
        overlap_tokens: int = RAG_CHUNK_OVERLAP_TOKENS,
        doc_id: Optional[str] = None,
    ) -> Tuple[List[DocumentChunk], DocumentOverview]:
        """Splits an AnnotatedContextObject into structure-aware DocumentChunks and an overview."""
        source_path = doc_ctx.source or "unknown"
        file_name = Path(source_path).name if source_path != "unknown" else "attachment"
        ext = Path(source_path).suffix.lower()
        meta = doc_ctx.metadata or {}
        file_type = str(meta.get("file_type") or ext.lstrip(".") or "text").lower()

        content = (doc_ctx.content or "").strip()
        resolved_doc_id = doc_id or cls.compute_doc_id(source_path, content)
        total_tokens = cls.estimate_tokens(content)

        page_count: Optional[int] = meta.get("page_count")
        headings: List[str] = []
        raw_chunks: List[Dict[str, Any]] = []

        if not content:
            overview = DocumentOverview(
                doc_id=resolved_doc_id,
                source_path=source_path,
                file_name=file_name,
                file_type=file_type,
                total_tokens=0,
                total_chunks=0,
                page_count=page_count,
                headings=[],
                summary_preview="",
            )
            return [], overview

        if file_type == "pdf" or cls.PDF_PAGE_RE.search(content):
            raw_chunks, headings, detected_pages = cls._chunk_pdf(content, chunk_size_tokens, overlap_tokens)
            if detected_pages and not page_count:
                page_count = detected_pages
        elif ext in cls.CODE_EXTENSIONS or file_type in {e.lstrip(".") for e in cls.CODE_EXTENSIONS}:
            raw_chunks, headings = cls._chunk_code(content, chunk_size_tokens, overlap_tokens)
        else:
            raw_chunks, headings = cls._chunk_prose_or_markdown(content, chunk_size_tokens, overlap_tokens)

        total_chunks = len(raw_chunks)
        chunks: List[DocumentChunk] = []
        for idx, item in enumerate(raw_chunks):
            chunk_text = item["text"]
            chunk_meta = dict(item.get("meta") or {})
            chunk_meta["file_name"] = file_name
            chunk_meta["source_path"] = source_path
            chunk_meta["file_type"] = file_type
            chunks.append(
                DocumentChunk(
                    chunk_id=f"{resolved_doc_id}_c{idx}",
                    doc_id=resolved_doc_id,
                    source_path=source_path,
                    file_name=file_name,
                    chunk_index=idx,
                    total_chunks=total_chunks,
                    content=chunk_text,
                    token_count=cls.estimate_tokens(chunk_text),
                    page_number=item.get("page_number"),
                    section_title=item.get("section_title"),
                    metadata=chunk_meta,
                )
            )

        # Clean opening excerpt (~250 tokens / 1000 chars) excluding page marker noise
        preview_clean = cls.PDF_PAGE_RE.sub("", content).strip()
        summary_preview = preview_clean[:1000] + ("..." if len(preview_clean) > 1000 else "")

        overview = DocumentOverview(
            doc_id=resolved_doc_id,
            source_path=source_path,
            file_name=file_name,
            file_type=file_type,
            total_tokens=total_tokens,
            total_chunks=total_chunks,
            page_count=page_count,
            headings=headings,
            summary_preview=summary_preview,
        )
        return chunks, overview
