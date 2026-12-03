"""
Hybrid Dense Vector + Okapi BM25 Store backed by SQLite and NumPy.
Uses an ephemeral session-scoped SQLite store by default (auto-purged on startup,
context clear, and application exit) while maintaining fast in-memory search
indices for active documents and episodic conversation memory.
"""

import atexit
from collections import Counter
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional, Set, Tuple
import weakref

import numpy as np

from server.config.settings import RAG_DB_PATH, RAG_EPHEMERAL_STORAGE
from server.rag.chunker import DocumentChunk, DocumentOverview
from server.rag.embedder import EmbeddingEngine


_STOPWORDS: Set[str] = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has",
    "he", "in", "is", "it", "its", "of", "on", "that", "the", "to", "was",
    "were", "will", "with", "this", "these", "those", "or", "but", "not",
    "if", "then", "than", "so", "such", "can", "could", "would", "should",
    "do", "does", "did", "have", "had", "what", "which", "who", "whom",
    "when", "where", "why", "how", "about", "into", "through", "during",
    "before", "after", "above", "below", "between", "under", "again", "further",
    "all", "any", "both", "each", "few", "more", "most", "other", "some",
    "no", "nor", "only", "own", "same", "too", "very", "just", "you", "your",
    "we", "our", "they", "their", "i", "me", "my",
}

_CAMEL_SPLIT_RE = re.compile(r"([a-z0-9])([A-Z])")
_TOKEN_RE = re.compile(r"[a-z0-9_]+")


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
    item_id: str
    content: str
    vector: np.ndarray
    tokens: List[str]
    metadata: Dict[str, Any]


class HybridVectorStore:
    """Hybrid Dense Cosine + Okapi BM25 + RRF vector store backed by SQLite."""

    def __init__(self, db_path: Optional[Path] = None, ephemeral: Optional[bool] = None):
        self.db_path = db_path or RAG_DB_PATH
        self.ephemeral = RAG_EPHEMERAL_STORAGE if ephemeral is None else ephemeral
        self._closed = False

        # Startup crash-protection: purge any orphaned ephemeral DB from a prior run
        if self.ephemeral and str(self.db_path) != ":memory:":
            self._remove_db_files(self.db_path)

        self._conn = self._init_sqlite(self.db_path)

        # Fast in-memory caches keyed by doc_id or item_id
        self._doc_chunks_cache: Dict[str, List[_MemoryRecord]] = {}
        self._episodic_items: Dict[str, _MemoryRecord] = {}

        if self.ephemeral:
            self._register_exit_cleanup()

    def _register_exit_cleanup(self) -> None:
        """Registers an atexit hook using a weakref so temporary stores can still be GC'd."""
        store_ref = weakref.ref(self)
        db_path = self.db_path

        def _on_exit() -> None:
            store = store_ref()
            if store is not None:
                store.cleanup_storage()
            elif str(db_path) != ":memory:":
                HybridVectorStore._remove_db_files(db_path)

        atexit.register(_on_exit)

    @staticmethod
    def _remove_db_files(db_path: Path) -> None:
        """Removes the SQLite database file and any auxiliary WAL/SHM/journal files."""
        candidates = (
            db_path,
            Path(f"{db_path}-wal"),
            Path(f"{db_path}-shm"),
            Path(f"{db_path}-journal"),
        )
        for path in candidates:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def _init_sqlite(db_path: Path) -> sqlite3.Connection:
        try:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(db_path), check_same_thread=False)
        except Exception:
            conn = sqlite3.connect(":memory:", check_same_thread=False)

        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS documents (
                doc_id TEXT PRIMARY KEY,
                source_path TEXT NOT NULL,
                file_name TEXT NOT NULL,
                file_type TEXT NOT NULL,
                total_tokens INTEGER NOT NULL,
                total_chunks INTEGER NOT NULL,
                page_count INTEGER,
                headings_json TEXT NOT NULL,
                summary_preview TEXT NOT NULL,
                embedding_model TEXT NOT NULL,
                embedding_dim INTEGER NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS doc_chunks (
                chunk_id TEXT PRIMARY KEY,
                doc_id TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                total_chunks INTEGER NOT NULL,
                content TEXT NOT NULL,
                token_count INTEGER NOT NULL,
                page_number INTEGER,
                section_title TEXT,
                metadata_json TEXT NOT NULL,
                embedding BLOB NOT NULL,
                embedding_dim INTEGER NOT NULL,
                FOREIGN KEY(doc_id) REFERENCES documents(doc_id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_doc_chunks_doc_id ON doc_chunks(doc_id);
            """
        )
        conn.commit()
        return conn

    @staticmethod
    def tokenize_bm25(text: str) -> List[str]:
        """Extracts normalized tokens for BM25, splitting camelCase and snake_case identifiers."""
        if not text:
            return []
        spaced = _CAMEL_SPLIT_RE.sub(r"\1 \2", text).lower()
        raw_tokens = _TOKEN_RE.findall(spaced)
        tokens: List[str] = []
        for tok in raw_tokens:
            if tok in _STOPWORDS:
                continue
            if len(tok) >= 2 or tok.isdigit():
                tokens.append(tok)
            if "_" in tok:
                for sub in tok.split("_"):
                    if sub and sub not in _STOPWORDS and (len(sub) >= 2 or sub.isdigit()):
                        tokens.append(sub)
        return tokens

    @staticmethod
    def _compute_bm25_scores(
        query_tokens: List[str],
        docs_tokens: List[List[str]],
        k1: float = 1.5,
        b: float = 0.75,
    ) -> List[float]:
        """Computes exact Okapi BM25 scores over a candidate list."""
        n_docs = len(docs_tokens)
        if n_docs == 0 or not query_tokens:
            return [0.0] * n_docs

        doc_lens = [len(dt) for dt in docs_tokens]
        avg_dl = sum(doc_lens) / n_docs if n_docs > 0 else 1.0
        if avg_dl == 0:
            return [0.0] * n_docs

        unique_q = set(query_tokens)
        df: Dict[str, int] = {qt: 0 for qt in unique_q}
        tf_list: List[Counter] = []
        for dt in docs_tokens:
            counts = Counter(dt)
            tf_list.append(counts)
            for qt in unique_q:
                if counts.get(qt, 0) > 0:
                    df[qt] += 1

        idf: Dict[str, float] = {}
        for qt, freq in df.items():
            # BM25+ style non-negative IDF safeguard for tiny collections
            idf[qt] = math.log(1.0 + (n_docs - freq + 0.5) / (freq + 0.5))

        scores: List[float] = []
        for idx, counts in enumerate(tf_list):
            dl = doc_lens[idx]
            score = 0.0
            for qt in query_tokens:
                tf = counts.get(qt, 0)
                if tf == 0:
                    continue
                denom = tf + k1 * (1.0 - b + b * (dl / avg_dl))
                score += idf[qt] * ((tf * (k1 + 1.0)) / denom)
            scores.append(score)
        return scores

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

        q_dim = int(query_vector.shape[0])
        dense_raw: List[float] = []

        # Separate indices matching query_vector dim vs mismatched dims (handled via deterministic hash fallback)
        matched_indices: List[int] = []
        mismatched_indices: List[int] = []
        for idx, rec in enumerate(records):
            if rec.vector.shape[0] == q_dim:
                matched_indices.append(idx)
            else:
                mismatched_indices.append(idx)

        dense_scores_arr = np.zeros(len(records), dtype=np.float32)
        if matched_indices:
            mat = np.vstack([records[i].vector for i in matched_indices]).astype(np.float32)
            dense_scores_arr[matched_indices] = np.dot(mat, query_vector.astype(np.float32))

        if mismatched_indices:
            hash_q = EmbeddingEngine.embed_local_hash([query])[0]
            hash_mat = EmbeddingEngine.embed_local_hash([records[i].content for i in mismatched_indices])
            dense_scores_arr[mismatched_indices] = np.dot(hash_mat, hash_q)

        for val in dense_scores_arr:
            dense_raw.append(max(0.0, float(val)))

        query_tokens = self.tokenize_bm25(query)
        docs_tokens = [rec.tokens for rec in records]
        bm25_raw = self._compute_bm25_scores(query_tokens, docs_tokens)

        max_bm25 = max(bm25_raw) if bm25_raw else 0.0
        bm25_scale = (max_bm25 / (max_bm25 + 2.0)) if max_bm25 > 0 else 0.0

        dense_order = sorted(range(len(records)), key=lambda i: dense_raw[i], reverse=True)
        bm25_order = sorted(range(len(records)), key=lambda i: bm25_raw[i], reverse=True)

        dense_ranks = {idx: rank + 1 for rank, idx in enumerate(dense_order)}
        bm25_ranks = {idx: rank + 1 for rank, idx in enumerate(bm25_order)}

        scored: List[ScoredItem] = []
        max_rrf = 2.0 / 11.0
        for idx, rec in enumerate(records):
            d_norm = dense_raw[idx]
            b_norm = ((bm25_raw[idx] / max_bm25) * bm25_scale) if max_bm25 > 0 else 0.0

            base = 0.60 * d_norm + 0.40 * b_norm
            rrf = 1.0 / (10.0 + dense_ranks[idx])
            if bm25_raw[idx] > 0:
                rrf += 1.0 / (10.0 + bm25_ranks[idx])
            rrf_norm = rrf / max_rrf

            final_score = min(1.0, 0.85 * base + 0.15 * rrf_norm)
            if final_score >= min_score:
                scored.append(
                    ScoredItem(
                        item_id=rec.item_id,
                        content=rec.content,
                        score=final_score,
                        dense_score=d_norm,
                        bm25_score=b_norm,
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
        """Persists a chunked and embedded document in SQLite and loads it into RAM cache."""
        embed_dim = int(embeddings.shape[1]) if embeddings.size > 0 else EmbeddingEngine.LOCAL_HASH_DIM
        now = time.time()

        with self._conn:
            self._conn.execute("DELETE FROM doc_chunks WHERE doc_id = ?", (overview.doc_id,))
            self._conn.execute(
                """
                INSERT OR REPLACE INTO documents (
                    doc_id, source_path, file_name, file_type, total_tokens, total_chunks,
                    page_count, headings_json, summary_preview, embedding_model, embedding_dim, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    overview.doc_id,
                    overview.source_path,
                    overview.file_name,
                    overview.file_type,
                    overview.total_tokens,
                    overview.total_chunks,
                    overview.page_count,
                    json.dumps(overview.headings),
                    overview.summary_preview,
                    embedding_model,
                    embed_dim,
                    now,
                ),
            )

            mem_records: List[_MemoryRecord] = []
            for idx, chunk in enumerate(chunks):
                vec = embeddings[idx].astype(np.float32)
                meta = dict(chunk.metadata)
                meta.update({
                    "chunk_id": chunk.chunk_id,
                    "doc_id": chunk.doc_id,
                    "chunk_index": chunk.chunk_index,
                    "total_chunks": chunk.total_chunks,
                    "page_number": chunk.page_number,
                    "section_title": chunk.section_title,
                    "file_name": chunk.file_name,
                    "source_path": chunk.source_path,
                })
                self._conn.execute(
                    """
                    INSERT INTO doc_chunks (
                        chunk_id, doc_id, chunk_index, total_chunks, content, token_count,
                        page_number, section_title, metadata_json, embedding, embedding_dim
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chunk.chunk_id,
                        chunk.doc_id,
                        chunk.chunk_index,
                        chunk.total_chunks,
                        chunk.content,
                        chunk.token_count,
                        chunk.page_number,
                        chunk.section_title,
                        json.dumps(meta),
                        vec.tobytes(),
                        int(vec.shape[0]),
                    ),
                )
                mem_records.append(
                    _MemoryRecord(
                        item_id=chunk.chunk_id,
                        content=chunk.content,
                        vector=vec,
                        tokens=self.tokenize_bm25(chunk.content),
                        metadata=meta,
                    )
                )

            self._doc_chunks_cache[overview.doc_id] = mem_records

    def get_cached_document(
        self,
        doc_id: str,
        expected_model: Optional[str] = None,
    ) -> Optional[Tuple[DocumentOverview, str]]:
        """Checks if a document is already persisted in SQLite and warms its RAM cache."""
        row = self._conn.execute(
            """
            SELECT doc_id, source_path, file_name, file_type, total_tokens, total_chunks,
                   page_count, headings_json, summary_preview, embedding_model
            FROM documents WHERE doc_id = ?
            """,
            (doc_id,),
        ).fetchone()
        if not row:
            return None

        stored_model = row[9]
        if expected_model and stored_model != expected_model:
            return None

        overview = DocumentOverview(
            doc_id=row[0],
            source_path=row[1],
            file_name=row[2],
            file_type=row[3],
            total_tokens=row[4],
            total_chunks=row[5],
            page_count=row[6],
            headings=json.loads(row[7] or "[]"),
            summary_preview=row[8],
        )

        if doc_id not in self._doc_chunks_cache:
            chunk_rows = self._conn.execute(
                """
                SELECT chunk_id, content, metadata_json, embedding, embedding_dim
                FROM doc_chunks WHERE doc_id = ? ORDER BY chunk_index ASC
                """,
                (doc_id,),
            ).fetchall()
            mem_records: List[_MemoryRecord] = []
            for c_row in chunk_rows:
                vec = np.frombuffer(c_row[3], dtype=np.float32).copy()
                if vec.shape[0] != c_row[4]:
                    continue
                mem_records.append(
                    _MemoryRecord(
                        item_id=c_row[0],
                        content=c_row[1],
                        vector=vec,
                        tokens=self.tokenize_bm25(c_row[1]),
                        metadata=json.loads(c_row[2] or "{}"),
                    )
                )
            self._doc_chunks_cache[doc_id] = mem_records

        return overview, stored_model

    def get_adjacent_chunk(self, doc_id: str, chunk_index: int) -> Optional[ScoredItem]:
        """Fetches a specific chunk from cache by document ID and chunk index."""
        records = self._doc_chunks_cache.get(doc_id, [])
        if 0 <= chunk_index < len(records):
            rec = records[chunk_index]
            return ScoredItem(
                item_id=rec.item_id,
                content=rec.content,
                score=0.0,
                dense_score=0.0,
                bm25_score=0.0,
                metadata=dict(rec.metadata),
            )
        return None

    def search_documents(
        self,
        query: str,
        query_vector: np.ndarray,
        top_k: int = 5,
        doc_ids: Optional[List[str]] = None,
        min_score: float = 0.0,
    ) -> List[ScoredItem]:
        """Searches indexed document chunks across the specified active documents."""
        target_ids = doc_ids if doc_ids is not None else list(self._doc_chunks_cache.keys())
        candidates: List[_MemoryRecord] = []
        for did in target_ids:
            candidates.extend(self._doc_chunks_cache.get(did, []))
        return self._hybrid_rank(candidates, query, query_vector, top_k=top_k, min_score=min_score)

    def add_episodic_item(
        self,
        item_id: str,
        content: str,
        vector: np.ndarray,
        metadata: Dict[str, Any],
    ) -> None:
        """Stores a conversation turn or compacted summary in session episodic memory."""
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
        """Searches session episodic memory, excluding turns already present in working memory."""
        excluded = set(exclude_turn_indices or [])
        candidates: List[_MemoryRecord] = []
        for rec in self._episodic_items.values():
            turn_idx = rec.metadata.get("turn_index")
            if turn_idx is not None and turn_idx in excluded:
                continue
            candidates.append(rec)
        return self._hybrid_rank(candidates, query, query_vector, top_k=top_k, min_score=min_score)

    def clear_episodic(self) -> None:
        """Clears all session episodic memory entries."""
        self._episodic_items.clear()

    def clear_documents(self, doc_ids: Optional[List[str]] = None, delete_persistent: bool = True) -> None:
        """Clears session document cache and (by default) wipes SQLite document/chunk tables."""
        if doc_ids is None:
            self._doc_chunks_cache.clear()
            if delete_persistent and not self._closed:
                with self._conn:
                    self._conn.execute("DELETE FROM doc_chunks")
                    self._conn.execute("DELETE FROM documents")
        else:
            target_ids = list(doc_ids)
            for did in target_ids:
                self._doc_chunks_cache.pop(did, None)
            if delete_persistent and target_ids and not self._closed:
                with self._conn:
                    for did in target_ids:
                        self._conn.execute("DELETE FROM documents WHERE doc_id = ?", (did,))

    def reset_all(self) -> None:
        """Wipes all episodic memory, document caches, and SQLite rows."""
        self.clear_episodic()
        self.clear_documents(doc_ids=None, delete_persistent=True)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._conn.close()
        except Exception:
            pass

    def cleanup_storage(self) -> None:
        """Closes the SQLite connection and deletes ephemeral database files from disk."""
        self.clear_episodic()
        self._doc_chunks_cache.clear()
        self.close()
        if self.ephemeral and str(self.db_path) != ":memory:":
            self._remove_db_files(self.db_path)
