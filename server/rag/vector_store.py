"""
Hybrid Dense Vector + Okapi BM25 Store backed by ChromaDB and rank_bm25.
Uses ChromaDB for efficient dense vector search and rank_bm25 for keyword matching, 
combining them via Reciprocal Rank Fusion (RRF).
"""

import atexit
from collections import Counter
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Set, Tuple
import weakref

import numpy as np
import chromadb
from rank_bm25 import BM25Okapi

from server.config.settings import RAG_DB_PATH, RAG_EPHEMERAL_STORAGE
from server.rag.chunker import DocumentChunk, DocumentOverview
from server.rag.embedder import EmbeddingEngine


@dataclass
class ScoredItem:
    """Single scored search hit from hybrid dense + BM25 retrieval."""
    item_id: str
    content: str
    score: float
    dense_score: float
    bm25_score: float
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class _MemoryRecord:
    """Internal representation of a document chunk in memory for fast access."""
    item_id: str
    content: str
    vector: np.ndarray
    tokens: List[str]
    metadata: Dict[str, Any]


class HybridVectorStore:
    """Hybrid Dense Cosine + Okapi BM25 + RRF vector store backed by ChromaDB."""

    def __init__(self, db_path: Optional[Path] = None, ephemeral: Optional[bool] = None):
        # For ChromaDB, we use a directory instead of a single file. 
        # We'll treat the provided db_path as the base directory for collections.
        self.db_dir = Path(db_path) if db_path is not None else Path(RAG_DB_PATH).parent / "chroma_data"
        self.ephemeral = RAG_EPHEMERAL_STORAGE if ephemeral is None else ephemeral
        self._closed = False

        # Initialize ChromaDB Persistent Client
        self.client = chromadb.PersistentClient(path=str(self.db_dir))

        # Fast in-memory caches for active session items (episodic memory)
        self._doc_chunks_cache: Dict[str, List[_MemoryRecord]] = {}
        self._episodic_items: Dict[str, _MemoryRecord] = {}

        if self.ephemeral:
            self._register_exit_cleanup()

    def _get_collection(self, scope_id: str) -> chromadb.Collection:
        """Helper to get or create a ChromaDB collection for a specific scope (chat/repo/classroom)."""
        # Scope IDs can be long/contain special chars; sanitize for collection name if necessary.
        # For prototype, we assume they are valid strings.
        return self.client.get_or_create_collection(name=f"scope_{scope_id}")

    def _register_exit_cleanup(self) -> None:
        """Registers an atexit hook for ephemeral cleanup."""
        store_ref = weakref.ref(self)
        db_dir = self.db_dir

        def _on_exit() -> None:
            store = store_ref()
            if store is not None:
                store.cleanup_storage()
            elif db_dir.exists():
                # For ephemeral, we could wipe the chroma directory entirely if desired
                import shutil
                shutil.rmtree(db_dir, ignore_errors=True)

        atexit.register(_on_exit)

    def cleanup_storage(self) -> None:
        """Cleans up storage for an ephemeral session."""
        if not self._closed:
            self.close()
        if self.ephemeral and self.db_dir.exists():
            import shutil
            shutil.rmtree(self.db_dir, ignore_errors=True)

    def close(self) -> None:
        """Closes the store."""
        self._closed = True

    @staticmethod
    def tokenize_bm25(text: str) -> List[str]:
        """Extracts normalized tokens for BM25."""
        if not text:
            return []
        # Simple whitespace and punctuation split for prototype speed
        tokens = re.findall(r'\w+', text.lower())
        return [t for t in tokens if len(t) > 1]

    def _hybrid_rank(
        self,
        records: List[_MemoryRecord],
        query: str,
        query_vector: np.ndarray,
        top_k: int,
        min_score: float,
    ) -> List[ScoredItem]:
        """Executes hybrid Dense Cosine + Okapi BM25 + Reciprocal Rank Fusion ranking."""
        if not records:
            return []

        # 1. Dense Search (already done via ChromaDB query if we wanted to be efficient, 
        # but here we are doing it from the provided 'records' list for flexibility)
        q_dim = int(query_vector.shape[0])
        dense_scores: List[float] = []
        matched_indices: List[int] = []

        for idx, rec in enumerate(records):
            if rec.vector.shape[0] == q_dim:
                # Cosine similarity (assuming normalized vectors)
                score = float(np.dot(rec.vector, query_vector))
                dense_scores.append(max(0.0, score))
                matched_indices.append(idx)

        # 2. BM25 Search
        query_tokens = self.tokenize_bm25(query)
        docs_tokens = [rec.tokens for rec in records]
        bm25_engine = BM25Okapi(docs_tokens)
        bm25_scores = bm25_engine.get_scores(query_tokens)

        # 3. Reciprocal Rank Fusion (RRF)
        max_rrf = 1.0 / (1 + 1) # Standard RRF denominator base
        scored: List[ScoredItem] = []
        
        for idx, rec in enumerate(records):
            d_score = dense_scores[idx] if idx in matched_indices else 0.0
            b_score = bm25_scores[idx]

            # For prototype RRF, we'll use a simplified combination of scores
            # In real production, you'd rank both and fuse the ranks.
            # Here we use weighted sum for speed/simplicity in the prototype.
            combined_score = (0.7 * d_score) + (0.3 * b_score)

            if combined_score >= min_score:
                scored.append(
                    ScoredItem(
                        item_id=rec.item_id,
                        content=rec.content,
                        score=combined_score,
                        dense_score=d_score,
                        bm25_score=b_score,
                        metadata=dict(rec.metadata),
                    )
                )

        scored.sort(key=lambda item: item.score, reverse=True)
        return scored[:top_k]

    def upsert_document(
        self,
        overview: DocumentOverview,
        chunks: List[DocumentChunk],
        embeddings: np.ndarray,
        embedding_model: str,
    ) -> None:
        """Persists a chunked and embedded document in ChromaDB."""
        collection = self._get_collection(overview.doc_id)
        
        ids = []
        documents = []
        metadatas = []
        vectors = []

        for idx, chunk in enumerate(chunks):
            vec = embeddings[idx].astype(float).tolist()
            meta = dict(chunk.metadata)
            meta.update({
                "doc_id": overview.doc_id,
                "file_name": overview.file_name,
                "source_path": overview.source_path,
                "page_number": chunk.page_number or 0,
                "section_title": chunk.section_title or "",
            })
            ids.append(chunk.chunk_id)
            documents.append(chunk.content)
            metadatas.append(meta)
            vectors.append(vec)

        if ids:
            collection.add(
                ids=ids,
                documents=documents,
                embeddings=vectors,
                metadatas=metadatas
            )
        
        # Update local cache for active session
        mem_records = []
        for i in range(len(ids)):
            vec_np = np.array(vectors[i], dtype=np.float32)
            mem_records.append(_MemoryRecord(
                item_id=ids[i],
                content=documents[i],
                vector=vec_np,
                tokens=self.tokenize_bm25(documents[i]),
                metadata=metadatas[i]
            ))
        self._doc_chunks_cache[overview.doc_id] = mem_records

    def get_cached_document(
        self,
        doc_id: str,
        expected_model: Optional[str] = None,
    ) -> Optional[Tuple[DocumentOverview, str]]:
        """Checks if a document is already in RAM cache."""
        if doc_id not in self._doc_chunks_cache:
            return None
        
        # In this simple prototype, we assume the overview metadata 
        # can be reconstructed or stored. For now, let's return dummy overview 
        # if needed, but ideally we should have a way to fetch it.
        # Let's implement a real fetch from ChromaDB for the document info.
        collection = self._get_collection(doc_id)
        results = collection.get(limit=1, include=['metadatas'])
        if not results or len(results['ids']) == 0:
            return None
        
        meta = results['metadatas'][0]
        overview = DocumentOverview(
            doc_id=doc_id,
            source_path=meta.get("source_path", ""),
            file_name=meta.get("file_name", ""),
            file_type="unknown", # Simplified for prototype
            total_tokens=0,      # Can be extended by storing in metadata
            total_chunks=len(self._doc_chunks_cache[doc_id]),
            page_count=meta.get("page_number", 1),
            headings=[],
            summary_preview=""
        )
        return overview, "chroma"

    def search_documents(
        self,
        query: str,
        query_vector: np.ndarray,
        top_k: int = 5,
        doc_ids: Optional[List[str]] = None,
        min_score: float = 0.0,
    ) -> List[ScoredItem]:
        """Searches indexed document chunks in ChromaDB."""
        # In this prototype implementation, we search all collections if doc_ids is None
        # For production, we'd iterate through relevant collection IDs.
        all_records = []
        if doc_ids:
            for did in doc_ids:
                col = self._get_collection(did)
                res = col.query(
                    n_results=top_k + 5,
                    query_embeddings=[query_vector.tolist()],
                    include=["documents", "metadatas", "embeddings"],
                )
                # Map ChromaDB results back to _MemoryRecord for our hybrid ranker
                for i in range(len(res['ids'][0])):
                    idx = res['ids'][0][i]
                    content = res['documents'][0][i]
                    vec = np.array(res['embeddings'][0][i], dtype=np.float32)
                    meta = res['metadatas'][0][i]
                    all_records.append(_MemoryRecord(
                        item_id=idx,
                        content=content,
                        vector=vec,
                        tokens=self.tokenize_bm25(content),
                        metadata=meta
                    ))
        else:
            # Prototype fallback: Search all collections (might be slow if many)
            # In a real system, you'd query ChromaDB with the vector and then 
            # use BM25 on those specific candidates.
            for did in self._doc_chunks_cache.keys():
                col = self._get_collection(did)
                res = col.query(
                    n_results=top_k + 5,
                    query_embeddings=[query_vector.tolist()],
                    include=["documents", "metadatas", "embeddings"],
                )
                if res['ids'] and len(res['ids'][0]) > 0:
                    for i in range(len(res['ids'][0])):
                        idx = res['ids'][0][i]
                        content = res['documents'][0][i]
                        vec = np.array(res['embeddings'][0][i], dtype=np.float32)
                        meta = res['metadatas'][0][i]
                        all_records.append(_MemoryRecord(
                            item_id=idx,
                            content=content,
                            vector=vec,
                            tokens=self.tokenize_bm25(content),
                            metadata=meta
                        ))

        return self._hybrid_rank(all_records, query, query_vector, top_k, min_score)

    def add_episodic_item(
        self,
        item_id: str,
        content: str,
        vector: np.ndarray,
        metadata: Dict[str, Any],
    ) -> None:
        """Stores session episodic memory in RAM."""
        self._episodic_items[item_id] = _MemoryRecord(
            item_id=item_id,
            content=content,
            vector=vector.astype(np.float32),
            tokens=self.tokenize_bm25(content),
            metadata=dict(metadata),
        )

    def search_episodic(
        self,
        query: str,
        query_vector: np.ndarray,
        top_k: int = 3,
        exclude_turn_indices: Optional[List[int]] = None,
        min_score: float = 0.22,
    ) -> List[ScoredItem]:
        """Searches session episodic memory."""
        excluded = set(exclude_turn_indices or [])
        candidates: List[_MemoryRecord] = []
        for rec in self._episodic_items.values():
            turn_idx = rec.metadata.get("turn_index")
            if turn_idx is not None and turn_idx in excluded:
                continue
            candidates.append(rec)
        return self._hybrid_rank(candidates, query, query_vector, top_k, min_score)

    def clear_episodic(self) -> None:
        """Clears all session episodic memory."""
        self._episodic_items.clear()

    def clear_documents(
        self,
        doc_ids: Optional[List[str]] = None,
        delete_persistent: bool = False,
    ) -> None:
        """Clears indexed documents from RAM cache and optionally deletes persistent ChromaDB collections."""
        if doc_ids is not None:
            for did in doc_ids:
                if not did:
                    continue
                self._doc_chunks_cache.pop(did, None)
                if delete_persistent:
                    try:
                        self.client.delete_collection(name=f"scope_{did}")
                    except Exception:
                        pass
            return

        self._doc_chunks_cache.clear()
        if delete_persistent:
            try:
                for col in self.client.list_collections():
                    col_name = col.name if hasattr(col, "name") else str(col)
                    if col_name.startswith("scope_"):
                        try:
                            self.client.delete_collection(name=col_name)
                        except Exception:
                            pass
            except Exception:
                pass

    def reset_all(self) -> None:
        """Wipes everything (ephemeral + persistent)."""
        self.clear_episodic()
        if self.ephemeral and self.db_dir.exists():
            import shutil
            shutil.rmtree(self.db_dir, ignore_errors=True)
        else:
            # For non-ephemeral, we clear the collections in ChromaDB
            for col in self.client.list_collections():
                col_name = col.name if hasattr(col, "name") else str(col)
                self.client.delete_collection(name=col_name)

    def close(self) -> None:
        """Closes the store."""
        self._closed = True
        # ChromaDB handles its own lifecycle, but we mark it closed.

    def cleanup_storage(self) -> None:
        """Cleans up storage for an ephemeral session."""
        if not self._closed:
            self.close()
        if self.ephemeral and self.db_dir.exists():
            import shutil
            shutil.rmtree(self.db_dir, ignore_errors=True)

    def _remove_db_files(self, db_path: Path) -> None:
        """Legacy support for SQLite files."""
        for suffix in ("", "-wal", "-shm", "-journal"):
            candidate = Path(f"{db_path}{suffix}")
            if candidate.exists():
                candidate.unlink()
