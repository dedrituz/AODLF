"""
Unified RAG Coordinator for Attached Documents and Episodic Conversation Memory.
"""

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np

from server.config.settings import (
    RAG_MIN_RELEVANCE_SCORE,
    RAG_SMALL_DOC_TOKEN_THRESHOLD,
    RAG_TOP_K_DOC_CHUNKS,
    RAG_TOP_K_EPISODIC,
)
from server.multimodal.context_formatter import AnnotatedContextObject
from server.rag.chunker import DocumentChunk, DocumentOverview, SmartChunker
from server.rag.embedder import EmbeddingEngine
from server.rag.vector_store import HybridVectorStore, ScoredItem


@dataclass
class DocumentIngestionReport:
    """Result summary returned after indexing or cache-loading an attached document."""
    doc_id: str
    file_name: str
    source_path: str
    total_tokens: int
    chunk_count: int
    embedding_model: str
    is_small_doc: bool
    cached: bool
    overview: DocumentOverview


class RAGEngine:
    """Manages document ingestion, hybrid chunk retrieval, and episodic conversation recall."""

    BROAD_QUERY_PATTERNS = (
        "summarize", "summary", "overview", "what is this", "what does this",
        "main points", "key takeaways", "explain this document", "explain the file",
        "describe this", "tldr", "tl;dr", "table of contents", "topics covered",
        "what is inside", "about this file", "about this pdf", "read this",
    )

    FILE_PATH_NOISE_RE = re.compile(
        r'(?:["\'][^"\']+\.[a-zA-Z0-9]+["\']|[a-zA-Z]:\\[^\s]+|\.\\[^\s]+)'
    )

    def __init__(
        self,
        embedder: Optional[EmbeddingEngine] = None,
        store: Optional[HybridVectorStore] = None,
    ):
        self.embedder = embedder or EmbeddingEngine()
        self.store = store or HybridVectorStore()
        self.session_documents: Dict[str, DocumentOverview] = {}
        self._indexed_turns: Set[int] = set()
        self.episodic_turn_count: int = 0

    def has_documents(self) -> bool:
        return bool(self.session_documents)

    def has_episodic_memory(self) -> bool:
        return len(self.store._episodic_items) > 0

    def has_indexed_turn(self, turn_index: int) -> bool:
        return turn_index in self._indexed_turns

    @classmethod
    def _clean_search_query(cls, query: str) -> str:
        """Removes raw file path noise so BM25 focuses on semantic terms."""
        cleaned = cls.FILE_PATH_NOISE_RE.sub(" ", query or "")
        return re.sub(r"\s+", " ", cleaned).strip()

    @classmethod
    def _is_broad_query(cls, clean_query: str) -> bool:
        if not clean_query or len(clean_query.split()) <= 2:
            lower = clean_query.lower()
            if not lower or any(p in lower for p in ("summarize", "summary", "overview", "explain", "describe", "tldr")):
                return True
        lower = clean_query.lower()
        return any(pattern in lower for pattern in cls.BROAD_QUERY_PATTERNS)

    async def ingest_document(self, doc_ctx: AnnotatedContextObject) -> DocumentIngestionReport:
        """Chunks, embeds, and indexes a parsed document (or reuses a matching SQLite cache)."""
        source_path = doc_ctx.source or "unknown"
        content = (doc_ctx.content or "").strip()
        doc_id = SmartChunker.compute_doc_id(source_path, content)

        _, active_model = await self.embedder.discover_backend()
        cached = self.store.get_cached_document(doc_id, expected_model=active_model)
        if cached is not None:
            overview, stored_model = cached
            self.session_documents[doc_id] = overview
            return DocumentIngestionReport(
                doc_id=doc_id,
                file_name=overview.file_name,
                source_path=overview.source_path,
                total_tokens=overview.total_tokens,
                chunk_count=overview.total_chunks,
                embedding_model=stored_model,
                is_small_doc=overview.total_tokens <= RAG_SMALL_DOC_TOKEN_THRESHOLD,
                cached=True,
                overview=overview,
            )

        chunks, overview = SmartChunker.chunk_document(doc_ctx, doc_id=doc_id)
        if chunks:
            embeddings, model_id = await self.embedder.embed_texts([c.content for c in chunks])
        else:
            embeddings = np.zeros((0, EmbeddingEngine.LOCAL_HASH_DIM), dtype=np.float32)
            model_id = active_model

        self.store.upsert_document(overview, chunks, embeddings, model_id)
        self.session_documents[doc_id] = overview

        return DocumentIngestionReport(
            doc_id=doc_id,
            file_name=overview.file_name,
            source_path=overview.source_path,
            total_tokens=overview.total_tokens,
            chunk_count=overview.total_chunks,
            embedding_model=model_id,
            is_small_doc=overview.total_tokens <= RAG_SMALL_DOC_TOKEN_THRESHOLD,
            cached=False,
            overview=overview,
        )

    @staticmethod
    def _merge_adjacent_hits(hits: List[ScoredItem]) -> List[ScoredItem]:
        """Merges consecutive chunks from the same document to preserve narrative flow."""
        if len(hits) <= 1:
            return hits

        # Group by (doc_id, chunk_index) for consecutive merging while retaining score order
        by_doc: Dict[str, List[ScoredItem]] = {}
        for hit in hits:
            did = str(hit.metadata.get("doc_id", ""))
            by_doc.setdefault(did, []).append(hit)

        merged: List[ScoredItem] = []
        for did, doc_hits in by_doc.items():
            doc_hits.sort(key=lambda h: int(h.metadata.get("chunk_index", 0)))
            current = doc_hits[0]
            for nxt in doc_hits[1:]:
                cur_idx = current.metadata.get("chunk_index")
                nxt_idx = nxt.metadata.get("chunk_index")
                if (
                    did
                    and isinstance(cur_idx, int)
                    and isinstance(nxt_idx, int)
                    and nxt_idx == cur_idx + 1
                ):
                    # Merge consecutive chunks cleanly
                    merged_meta = dict(current.metadata)
                    merged_meta["chunk_index_end"] = nxt_idx
                    merged_meta["chunk_index"] = cur_idx
                    current = ScoredItem(
                        item_id=f"{current.item_id}+{nxt.item_id}",
                        content=f"{current.content}\n\n{nxt.content}",
                        score=max(current.score, nxt.score),
                        dense_score=max(current.dense_score, nxt.dense_score),
                        bm25_score=max(current.bm25_score, nxt.bm25_score),
                        metadata=merged_meta,
                    )
                else:
                    merged.append(current)
                    current = nxt
            merged.append(current)

        merged.sort(key=lambda h: h.score, reverse=True)
        return merged

    async def retrieve_document_context(
        self,
        query: str,
        top_k: int = RAG_TOP_K_DOC_CHUNKS,
        doc_id: Optional[str] = None,
        exclude_doc_ids: Optional[List[str]] = None,
        allowed_doc_ids: Optional[List[str]] = None,
        mode: str = "exploration",
    ) -> List[AnnotatedContextObject]:
        """Retrieves the most relevant document chunks (and overviews on broad queries)."""
        allowed_set = set(allowed_doc_ids) if allowed_doc_ids is not None else None
        if doc_id:
            if doc_id in self.session_documents and (allowed_set is None or doc_id in allowed_set):
                target_doc_ids = [doc_id]
            else:
                target_doc_ids = []
        else:
            excluded = set(exclude_doc_ids or [])
            target_doc_ids = [
                did for did in self.session_documents
                if did not in excluded and (allowed_set is None or did in allowed_set)
            ]

        if not target_doc_ids:
            return []

        clean_query = self._clean_search_query(query)
        broad = self._is_broad_query(clean_query)
        contexts: List[AnnotatedContextObject] = []

        if broad:
            for did in target_doc_ids:
                ov = self.session_documents[did]
                contexts.append(
                    AnnotatedContextObject(
                        type="document_context",
                        source=ov.file_name,
                        method="RAG",
                        confidence=1.0,
                        content=ov.to_context_text(),
                        metadata={
                            "doc_id": ov.doc_id,
                            "file_name": ov.file_name,
                            "source_path": ov.source_path,
                            "is_overview": True,
                        },
                    )
                )

        search_query = clean_query if clean_query else "introduction overview summary main concepts"
        query_vec, _ = await self.embedder.embed_query(search_query)

        # In classroom mode or broad queries, allow lower score floor so best course excerpts still surface
        min_score = 0.05 if (mode == "classroom" or broad) else RAG_MIN_RELEVANCE_SCORE

        hits = self.store.search_documents(
            query=search_query,
            query_vector=query_vec,
            top_k=top_k,
            doc_ids=target_doc_ids,
            min_score=min_score,
        )
        merged_hits = self._merge_adjacent_hits(hits)

        for hit in merged_hits:
            meta = dict(hit.metadata)
            file_name = meta.get("file_name") or Path(str(meta.get("source_path", "document"))).name
            page_num = meta.get("page_number")
            source_label = f"{file_name}#p{page_num}" if page_num else file_name
            contexts.append(
                AnnotatedContextObject(
                    type="document_context",
                    source=source_label,
                    method="RAG",
                    confidence=hit.score,
                    content=hit.content,
                    metadata=meta,
                )
            )

        return contexts

    async def index_conversation_turn(
        self,
        turn_index: int,
        user_text: str,
        assistant_text: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Indexes a completed user+assistant exchange into session episodic memory."""
        u_clean = (user_text or "").strip()
        a_clean = (assistant_text or "").strip()
        if not u_clean and not a_clean:
            return

        turn_block = f"Turn #{turn_index}\nUser: {u_clean}\nAssistant: {a_clean}"
        vec, _ = await self.embedder.embed_query(turn_block)
        meta = dict(metadata or {})
        meta.update({"turn_index": turn_index, "is_summary": False})

        self.store.add_episodic_item(
            item_id=f"turn_{turn_index}",
            content=turn_block,
            vector=vec,
            metadata=meta,
        )
        if turn_index not in self._indexed_turns:
            self._indexed_turns.add(turn_index)
            self.episodic_turn_count = len(self._indexed_turns)

    async def index_compacted_summary(self, summary_text: str, turn_range: str) -> None:
        """Indexes a compacted summary segment in episodic memory for multi-stage recall."""
        clean = (summary_text or "").strip()
        if not clean:
            return
        vec, _ = await self.embedder.embed_query(clean)
        self.store.add_episodic_item(
            item_id=f"summary_{turn_range}",
            content=clean,
            vector=vec,
            metadata={"turn_range": turn_range, "is_summary": True},
        )

    async def retrieve_episodic_memory(
        self,
        query: str,
        exclude_turn_indices: List[int],
        top_k: int = RAG_TOP_K_EPISODIC,
        min_score: float = 0.22,
    ) -> List[AnnotatedContextObject]:
        """Recalls relevant past conversation turns outside the active working memory window."""
        if not self.has_episodic_memory():
            return []
        clean_query = self._clean_search_query(query)
        if not clean_query:
            return []

        query_vec, _ = await self.embedder.embed_query(clean_query)
        hits = self.store.search_episodic(
            query=clean_query,
            query_vector=query_vec,
            top_k=top_k,
            exclude_turn_indices=exclude_turn_indices,
            min_score=min_score,
        )

        recalled: List[AnnotatedContextObject] = []
        for hit in hits:
            meta = dict(hit.metadata)
            if meta.get("is_summary"):
                source = f"Archived Summary (Turns {meta.get('turn_range', '?')})"
            else:
                source = f"Episodic Memory (Turn #{meta.get('turn_index', '?')})"
            recalled.append(
                AnnotatedContextObject(
                    type="system_context",
                    source=source,
                    method="RAG_MEMORY",
                    confidence=hit.score,
                    content=hit.content,
                    metadata=meta,
                )
            )
        return recalled

    def get_diagnostics(self) -> Dict[str, Any]:
        """Returns comprehensive RAG & memory diagnostic metrics for CLI/API inspection."""
        return {
            "embedding_backend": self.embedder.backend_type,
            "embedding_model": self.embedder.active_model_id,
            "active_document_count": len(self.session_documents),
            "active_documents": [
                {
                    "doc_id": ov.doc_id,
                    "file_name": ov.file_name,
                    "file_type": ov.file_type,
                    "total_tokens": ov.total_tokens,
                    "total_chunks": ov.total_chunks,
                    "page_count": ov.page_count,
                    "headings_count": len(ov.headings),
                }
                for ov in self.session_documents.values()
            ],
            "episodic_items_count": len(self.store._episodic_items),
            "episodic_turn_count": self.episodic_turn_count,
        }

    def clear(
        self,
        clear_documents: bool = True,
        clear_episodic: bool = True,
        delete_persistent: bool = True,
    ) -> None:
        """Clears session episodic memory and/or active session documents (including SQLite store)."""
        if clear_episodic:
            self.store.clear_episodic()
            self._indexed_turns.clear()
            self.episodic_turn_count = 0
        if clear_documents:
            self.session_documents.clear()
            self.store.clear_documents(doc_ids=None, delete_persistent=delete_persistent)

    def shutdown(self) -> None:
        """Clears all in-memory RAG state and purges ephemeral SQLite storage on exit."""
        self.clear(clear_documents=True, clear_episodic=True, delete_persistent=True)
        self.store.cleanup_storage()
