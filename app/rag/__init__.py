"""
AODLF RAG Package: Structure-aware chunking, multi-tier embeddings, hybrid vector+BM25 retrieval,
and dual-layer document + episodic memory orchestration.
"""

from app.rag.chunker import DocumentChunk, DocumentOverview, SmartChunker
from app.rag.embedder import EmbeddingEngine
from app.rag.engine import DocumentIngestionReport, RAGEngine
from app.rag.vector_store import HybridVectorStore, ScoredItem

__all__ = [
    "DocumentChunk",
    "DocumentIngestionReport",
    "DocumentOverview",
    "EmbeddingEngine",
    "HybridVectorStore",
    "RAGEngine",
    "ScoredItem",
    "SmartChunker",
]
