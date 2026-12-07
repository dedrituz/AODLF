"""
FastAPI REST, SSE, and Web UI Application Routes for the AODLF Server (v0.4.3).
"""

from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from server import __version__
from server.api.sse_handler import SSEFormatter
from server.auth.dependencies import (
    assert_can_manage_target,
    get_current_user,
    get_current_user_allow_pending,
    require_admin,
)
from server.auth.notifier import Notifier, record_invite_log
from server.auth.security import (
    create_access_token,
    dummy_verify,
    hash_password,
    sanitize_user,
    verify_password,
)
from server.config.env_manager import EnvManager
from server.config.settings import (
    ACCESS_LEVEL_ADMIN,
    ACCESS_LEVEL_LEAD,
    ACCESS_LEVEL_MEMBER,
    ACCESS_LEVEL_ROOT,
    CHAT_RAG_DIR,
    DEFAULT_SERVER_HOST,
    DEFAULT_SERVER_PORT,
    MAX_UPLOAD_SIZE_BYTES,
    RAG_TOP_K_DOC_CHUNKS,
    WEB_DIR,
)
from server.core.material_generator import (
    MaterialGenerationError,
    MaterialGenerator,
    material_to_safe_rag_text,
    normalize_flashcards_content,
    normalize_quiz_content,
    strip_quiz_answers,
)
from server.core.orchestrator import BackendOrchestrator
from server.core.pdf_renderer import render_markdown_to_pdf
from server.db.database import Database, _UNSET
from server.mcp import MCPClientManager
from server.multimodal.context_formatter import AnnotatedContextObject
from server.multimodal.doc_loader import DocumentLoader, PathValidationError
from server.multimodal.media_router import MediaRouter
from server.providers.base import Message
from server.providers.manager import ProviderManager
from server.rag.engine import RAGEngine
from server.rag.vector_store import HybridVectorStore
from server.routing.smart_assignment import SmartModelAssigner
from server.routing.system_scanner import SystemScanner


class ChatOrchestratorPool:
    """Manages isolated, persistent-RAG orchestrator instances keyed by chat_id."""

    def __init__(self, db: Database, provider_manager: ProviderManager):
        self.db = db
        self.provider_manager = provider_manager
        self._pool: Dict[str, BackendOrchestrator] = {}

    def get(self, chat_record: Dict[str, Any]) -> BackendOrchestrator:
        chat_id = chat_record["id"]
        if chat_id in self._pool:
            return self._pool[chat_id]

        rag_db_path = self.db.chat_rag_dir / f"{chat_id}.db"
        store = HybridVectorStore(db_path=rag_db_path, ephemeral=False)
        rag_engine = RAGEngine(store=store)

        # Hydrate persisted documents into RAGEngine session map if already indexed
        try:
            doc_rows = store._conn.execute("SELECT doc_id FROM documents").fetchall()
            for row in doc_rows:
                cached = store.get_cached_document(row[0])
                if cached:
                    overview, _ = cached
                    rag_engine.session_documents[overview.doc_id] = overview
        except Exception:
            pass

        orch = BackendOrchestrator(
            provider_manager=self.provider_manager,
            rag_engine=rag_engine,
        )
        orch.session_state.session_id = chat_id
        orch.session_state.title = chat_record.get("title") or "New Conversation"
        orch.set_learning_mode(chat_record.get("mode") or "exploration")

        # Hydrate persisted messages into working memory
        persisted_msgs = self.db.list_messages(chat_id)
        max_turn = 0
        for msg in persisted_msgs:
            t_idx = int(msg.get("turn_index") or 0)
            if t_idx > max_turn:
                max_turn = t_idx
            orch.context_manager.messages.append(
                Message(
                    role=msg["role"],
                    content=msg["content"],
                    metadata={"turn_index": t_idx, **(msg.get("metadata") or {})},
                )
            )
        orch.session_state.turn_count = max_turn

        self._pool[chat_id] = orch
        return orch

    def _hydrate_messages(self, orch: BackendOrchestrator, messages: List[Dict[str, Any]]) -> None:
        orch.context_manager.clear_history(clear_documents=False, clear_images=False)
        max_turn = 0
        for msg in messages:
            t_idx = int(msg.get("turn_index") or 0)
            if t_idx > max_turn:
                max_turn = t_idx
            orch.context_manager.messages.append(
                Message(
                    role=msg["role"],
                    content=msg["content"],
                    metadata={"turn_index": t_idx, **(msg.get("metadata") or {})},
                )
            )
        orch.session_state.turn_count = max_turn

    def sync_active_branch(self, chat_id: str) -> None:
        orch = self._pool.get(chat_id)
        if orch is None:
            return
        persisted_msgs = self.db.list_active_messages(chat_id)
        self._hydrate_messages(orch, persisted_msgs)

    def prepare_branch_context(
        self,
        chat_record: Dict[str, Any],
        ancestor_messages: List[Dict[str, Any]],
    ) -> BackendOrchestrator:
        orch = self.get(chat_record)
        self._hydrate_messages(orch, ancestor_messages)
        return orch

    def release(self, chat_id: str) -> None:
        orch = self._pool.pop(chat_id, None)
        if orch is not None:
            try:
                orch.rag_engine.store.close()
            except Exception:
                pass

    def close_all(self) -> None:
        for chat_id in list(self._pool.keys()):
            self.release(chat_id)


class ScopedRAGPool:
    """
    Manages shared, persistent, index-once RAG stores for Classrooms and Repositories.
    Eliminates duplicate chunking/embedding across linked chats while enforcing per-user visibility.
    """

    def __init__(self, db: Database):
        self.db = db
        self._pool: Dict[Tuple[str, str], RAGEngine] = {}
        self._media_router = MediaRouter()

    def _db_path_for(self, scope_type: str, scope_id: str) -> Path:
        base_dir = self.db.classroom_rag_dir if scope_type == "classroom" else self.db.repo_rag_dir
        return base_dir / f"{scope_id}.db"

    def get(self, scope_type: str, scope_id: str) -> RAGEngine:
        key = (scope_type, scope_id)
        if key in self._pool:
            return self._pool[key]

        store = HybridVectorStore(db_path=self._db_path_for(scope_type, scope_id), ephemeral=False)
        rag_engine = RAGEngine(store=store)
        try:
            doc_rows = store._conn.execute("SELECT doc_id FROM documents").fetchall()
            for row in doc_rows:
                cached = store.get_cached_document(row[0])
                if cached:
                    overview, _ = cached
                    rag_engine.session_documents[overview.doc_id] = overview
        except Exception:
            pass
        self._pool[key] = rag_engine
        return rag_engine

    async def ingest_attachment(
        self,
        scope_type: str,
        scope_id: str,
        att: Dict[str, Any],
    ) -> Optional[Any]:
        p = Path(att["stored_path"])
        if not p.exists():
            return None
        rag_engine = self.get(scope_type, scope_id)

        if DocumentLoader.is_image(p):
            extracted, conf, _ = await self._media_router.extract_ocr_for_image(p)
            if not extracted or extracted.startswith("[OCR Engine:") or extracted.startswith("[Error"):
                return None
            ctx = AnnotatedContextObject(
                type="media_context",
                source=att["original_filename"],
                method="OCR",
                confidence=conf,
                content=extracted,
                metadata={
                    "file_type": "image_ocr",
                    "file_name": att["original_filename"],
                    "attachment_id": att["id"],
                    "scope_type": scope_type,
                    "scope_id": scope_id,
                },
            )
            report = await rag_engine.ingest_document(ctx)
        else:
            ctx = await DocumentLoader.load_document_async(p)
            ctx.source = att["original_filename"]
            ctx.metadata["file_name"] = att["original_filename"]
            ctx.metadata["attachment_id"] = att["id"]
            ctx.metadata["scope_type"] = scope_type
            ctx.metadata["scope_id"] = scope_id
            report = await rag_engine.ingest_document(ctx)

        if report:
            self.db.set_attachment_rag_doc_id(att["id"], report.doc_id)
        return report

    async def ensure_indexed_and_get_doc_ids(
        self,
        scope_type: str,
        scope_id: str,
        include_hidden: bool,
    ) -> List[str]:
        atts = self.db.list_attachments(scope_type, scope_id, include_hidden=include_hidden)
        rag_engine = self.get(scope_type, scope_id)
        doc_ids: List[str] = []
        for att in atts:
            doc_id = att.get("rag_doc_id")
            if doc_id and doc_id in rag_engine.session_documents:
                if doc_id not in doc_ids:
                    doc_ids.append(doc_id)
                continue
            report = await self.ingest_attachment(scope_type, scope_id, att)
            if report and report.doc_id not in doc_ids:
                doc_ids.append(report.doc_id)
        if scope_type == "classroom":
            mats = self.db.list_classroom_materials(scope_id, include_hidden=include_hidden)
            for mat in mats:
                doc_id = mat.get("rag_doc_id")
                if doc_id and doc_id in rag_engine.session_documents:
                    if doc_id not in doc_ids:
                        doc_ids.append(doc_id)
                    continue
                report = await self.ingest_material(scope_id, mat)
                if report and report.doc_id not in doc_ids:
                    doc_ids.append(report.doc_id)
        return doc_ids

    async def ingest_material(
        self,
        classroom_id: str,
        mat: Dict[str, Any],
    ) -> Optional[Any]:
        rag_engine = self.get("classroom", classroom_id)
        safe_text = material_to_safe_rag_text(mat)
        if not safe_text.strip():
            return None
        source_label = f"[Material: {mat.get('material_type', 'material')}] {mat.get('title', 'Material')}"
        ctx = AnnotatedContextObject(
            type="document_context",
            source=f"material://{mat['id']}/{mat.get('title', 'material')}",
            method="RAG",
            confidence=1.0,
            content=safe_text,
            metadata={
                "file_name": source_label,
                "material_id": mat["id"],
                "material_type": mat.get("material_type"),
                "scope_type": "classroom",
                "scope_id": classroom_id,
            },
        )
        report = await rag_engine.ingest_document(ctx)
        if report:
            self.db.set_course_material_rag_doc_id(mat["id"], report.doc_id)
        return report

    async def retrieve_for_scope(
        self,
        scope_type: str,
        scope_id: str,
        query: str,
        mode: str,
        include_hidden: bool,
        top_k: int = RAG_TOP_K_DOC_CHUNKS,
    ) -> List[AnnotatedContextObject]:
        allowed_doc_ids = await self.ensure_indexed_and_get_doc_ids(
            scope_type=scope_type,
            scope_id=scope_id,
            include_hidden=include_hidden,
        )
        if not allowed_doc_ids:
            return []
        rag_engine = self.get(scope_type, scope_id)
        return await rag_engine.retrieve_document_context(
            query=query,
            top_k=top_k,
            allowed_doc_ids=allowed_doc_ids,
            mode=mode,
        )

    def remove_doc_if_unreferenced(self, scope_type: str, scope_id: str, doc_id: Optional[str]) -> None:
        if not doc_id:
            return
        remaining = self.db.list_attachments(scope_type, scope_id, include_hidden=True)
        if any(a.get("rag_doc_id") == doc_id for a in remaining):
            return
        if scope_type == "classroom":
            mats = self.db.list_classroom_materials(scope_id, include_hidden=True)
            if any(m.get("rag_doc_id") == doc_id for m in mats):
                return
        rag_engine = self.get(scope_type, scope_id)
        rag_engine.session_documents.pop(doc_id, None)
        rag_engine.store.clear_documents(doc_ids=[doc_id], delete_persistent=True)

    def release(self, scope_type: str, scope_id: str) -> None:
        rag_engine = self._pool.pop((scope_type, scope_id), None)
        if rag_engine is not None:
            try:
                rag_engine.store.close()
            except Exception:
                pass

    def close_all(self) -> None:
        for key in list(self._pool.keys()):
            self.release(*key)


def _build_allowed_origins() -> List[str]:
    host = os.getenv("AODLF_HOST", DEFAULT_SERVER_HOST).strip() or DEFAULT_SERVER_HOST
    port = os.getenv("AODLF_PORT", str(DEFAULT_SERVER_PORT)).strip() or str(DEFAULT_SERVER_PORT)
    origins = {
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
        f"http://{host}:{port}",
    }
    extra = os.getenv("AODLF_ALLOWED_ORIGINS", "").strip()
    if extra:
        for item in extra.split(","):
            cleaned = item.strip().rstrip("/")
            if cleaned:
                origins.add(cleaned)
    return sorted(origins)


def create_app(
    db_path: Optional[Path] = None,
    chat_rag_dir: Optional[Path] = None,
    uploads_dir: Optional[Path] = None,
    repo_rag_dir: Optional[Path] = None,
    classroom_rag_dir: Optional[Path] = None,
    materials_dir: Optional[Path] = None,
    submissions_dir: Optional[Path] = None,
    env_path: Optional[Path] = None,
) -> FastAPI:
    env_manager = EnvManager(env_path=env_path)
    env_manager.load_env()
    db = Database(
        db_path=db_path,
        chat_rag_dir=chat_rag_dir,
        uploads_dir=uploads_dir,
        repo_rag_dir=repo_rag_dir,
        classroom_rag_dir=classroom_rag_dir,
        materials_dir=materials_dir,
        submissions_dir=submissions_dir,
    )
    provider_manager = ProviderManager(env_manager=env_manager)
    chat_pool = ChatOrchestratorPool(db=db, provider_manager=provider_manager)
    scoped_rag_pool = ScopedRAGPool(db=db)
    material_generator = MaterialGenerator(provider_manager=provider_manager)
    mcp_manager = MCPClientManager()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        await mcp_manager.close_all()
        chat_pool.close_all()
        scoped_rag_pool.close_all()
        db.close()

    application = FastAPI(
        title="Automated Open-Domain Learning Framework (AODLF) Server",
        description="Organization-scoped AI learning and research server with RBAC, persistent chats, audit logs, and SSE streaming.",
        version=__version__,
        lifespan=lifespan,
    )

    application.state.env_manager = env_manager
    application.state.db = db
    application.state.provider_manager = provider_manager
    application.state.chat_pool = chat_pool
    application.state.scoped_rag_pool = scoped_rag_pool
    application.state.material_generator = material_generator
    application.state.mcp_manager = mcp_manager

    application.add_middleware(
        CORSMiddleware,
        allow_origins=_build_allowed_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.middleware("http")
    async def static_no_cache_middleware(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/static/js/") or request.url.path.startswith("/static/css/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    if WEB_DIR.exists():
        application.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    # --- Pydantic Schemas ---

    class RegisterRequest(BaseModel):
        email: str
        display_name: str
        password: str
        invite_token: Optional[str] = None

    class LoginRequest(BaseModel):
        email: str
        password: str

    class WorkspaceCreateRequest(BaseModel):
        name: str

    class WorkspaceUpdateRequest(BaseModel):
        name: str

    class ChatCreateRequest(BaseModel):
        title: Optional[str] = "New Conversation"
        mode: str = "exploration"
        workspace_id: Optional[str] = None
        classroom_id: Optional[str] = None
        provider_id: Optional[str] = None
        model_override: Optional[str] = None
        check_duplicate: bool = False
        resolve_duplicate: Optional[str] = None

    class ClassroomCreateRequest(BaseModel):
        name: str
        description: Optional[str] = ""
        workspace_id: Optional[str] = None

    class ClassroomJoinRequest(BaseModel):
        join_code: str
        workspace_id: Optional[str] = None

    class ClassroomUpdateRequest(BaseModel):
        name: Optional[str] = None
        description: Optional[str] = None

    class ClassroomWorkspaceRequest(BaseModel):
        workspace_id: Optional[str] = None
        clear_workspace: bool = False

    class ClassroomMemberAddRequest(BaseModel):
        email: str
        member_role: str = "member"

    class ClassroomMemberRoleRequest(BaseModel):
        member_role: str

    class ClassroomPostCreateRequest(BaseModel):
        title: Optional[str] = ""
        content: str
        pinned: bool = False

    class ClassroomPostUpdateRequest(BaseModel):
        title: Optional[str] = None
        content: Optional[str] = None
        pinned: Optional[bool] = None

    class ClassroomAiDraftRequest(BaseModel):
        instruction: str
        provider_id: Optional[str] = "ollama"
        model_override: Optional[str] = None
        publish: bool = False

    class AttachmentVisibilityRequest(BaseModel):
        visibility: str

    class RepositoryCreateRequest(BaseModel):
        name: str
        description: Optional[str] = ""
        sensitivity: str = "restricted"

    class RepositoryUpdateRequest(BaseModel):
        name: Optional[str] = None
        description: Optional[str] = None
        sensitivity: Optional[str] = None

    class RepositoryPermissionRequest(BaseModel):
        email: str
        permission: str = "view"

    class LinkRepositoryRequest(BaseModel):
        repository_id: str

    class ChatUpdateRequest(BaseModel):
        title: Optional[str] = None
        mode: Optional[str] = None
        workspace_id: Optional[str] = None
        clear_workspace: bool = False
        provider_id: Optional[str] = None
        model_override: Optional[str] = None
        clear_model_override: bool = False
        resolve_duplicate: Optional[str] = None

    class ChatStreamRequest(BaseModel):
        prompt: str
        attachment_id: Optional[str] = None
        attachment_ids: Optional[List[str]] = None
        selected_context_refs: Optional[List[Dict[str, str]]] = None
        attached_file_path: Optional[str] = None
        provider_id: Optional[str] = None
        model_override: Optional[str] = None
        system_prompt: Optional[str] = None
        learning_mode: Optional[str] = None
        confirm_low_density_ocr: Optional[bool] = None
        enable_web_search: bool = False
        parent_message_id: Optional[str] = None
        regenerate_from_user_message_id: Optional[str] = None

    class SelectBranchRequest(BaseModel):
        message_id: str

    class ForkChatRequest(BaseModel):
        message_id: str

    class MCPToolCallRequest(BaseModel):
        arguments: Dict[str, Any] = Field(default_factory=dict)

    class RagIngestRequest(BaseModel):
        attachment_id: Optional[str] = None
        file_path: Optional[str] = None
        source_type: Optional[str] = None
        source_id: Optional[str] = None
        item_id: Optional[str] = None

    class MaterialUpdateRequest(BaseModel):
        title: Optional[str] = None
        visibility: Optional[str] = None
        max_marks: Optional[float] = None
        clear_max_marks: bool = False
        results_released: Optional[bool] = None
        markdown_content: Optional[str] = None
        content_json: Optional[Dict[str, Any]] = None

    class AssignmentGradeRequest(BaseModel):
        score: float
        max_marks_override: Optional[float] = None
        feedback: Optional[str] = None

    class QuizSubmitRequest(BaseModel):
        answers: Dict[str, int] = Field(default_factory=dict)

    class QuizAttemptGradeRequest(BaseModel):
        override_score: Optional[float] = None
        question_overrides: Optional[Dict[str, Any]] = None

    class QuizReleaseRequest(BaseModel):
        results_released: bool

    class PromoteImageRequest(BaseModel):
        identifier: str

    class AdminCreateUserRequest(BaseModel):
        email: str
        display_name: str
        password: str
        access_level: int = ACCESS_LEVEL_MEMBER

    class AdminUpdateUserRequest(BaseModel):
        display_name: Optional[str] = None
        access_level: Optional[int] = None
        status: Optional[str] = None

    class SuspendUserRequest(BaseModel):
        reason: Optional[str] = "Suspended by an administrator."

    class CreateInviteRequest(BaseModel):
        email: str
        target_access_level: int = ACCESS_LEVEL_LEAD

    class PurgeUsersRequest(BaseModel):
        user_ids: List[str]

    class ApiKeyUpdateRequest(BaseModel):
        provider_id: str
        key_or_url: str

    class PingModelRequest(BaseModel):
        provider_id: str
        model_id: Optional[str] = None

    class DefaultProviderRequest(BaseModel):
        provider_id: Optional[str] = None

    class MCPServerUpdateRequest(BaseModel):
        enabled: Optional[bool] = None
        allowed_modes: Optional[List[str]] = None
        max_tool_rounds: Optional[int] = None
        config: Optional[Dict[str, Any]] = None

    class MCPToolUpdateRequest(BaseModel):
        enabled: Optional[bool] = None
        config: Optional[Dict[str, Any]] = None

    # --- Helper ---

    def _require_owned_chat(chat_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
        chat = db.get_chat(chat_id)
        if not chat or chat["owner_id"] != user["id"]:
            raise HTTPException(status_code=404, detail="Chat not found.")
        return chat

    def _sanitize_attachment(att: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": att["id"],
            "scope_type": att["scope_type"],
            "scope_id": att["scope_id"],
            "original_filename": att["original_filename"],
            "content_type": att.get("content_type"),
            "size_bytes": att["size_bytes"],
            "is_image": bool(att.get("is_image")),
            "rag_indexed": bool(att.get("rag_indexed")),
            "visibility": att.get("visibility", "visible"),
            "created_at": att["created_at"],
        }

    def _sanitize_material_for_user(
        mat: Dict[str, Any],
        is_manager: bool,
        student_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        out = {
            "id": mat["id"],
            "classroom_id": mat["classroom_id"],
            "creator_id": mat["creator_id"],
            "creator_name": mat.get("creator_name"),
            "creator_email": mat.get("creator_email"),
            "title": mat["title"],
            "material_type": mat["material_type"],
            "source_origin": mat.get("source_origin", "generated"),
            "visibility": mat.get("visibility", "hidden"),
            "original_filename": mat.get("original_filename"),
            "content_type": mat.get("content_type"),
            "max_marks": mat.get("max_marks"),
            "results_released": bool(mat.get("results_released")),
            "rag_indexed": bool(mat.get("rag_indexed")),
            "downloadable": mat.get("material_type") in ("assignment", "revision_notes"),
            "created_at": mat["created_at"],
            "updated_at": mat["updated_at"],
        }
        if is_manager:
            out["provider_id"] = mat.get("provider_id")
            out["model_id"] = mat.get("model_id")
            out["prompt_instructions"] = mat.get("prompt_instructions")
            out["source_files"] = mat.get("source_files") or []
            out["submission_count"] = mat.get("submission_count", 0)
            out["response_count"] = mat.get("response_count", 0)
            out["content"] = mat.get("content")
            return out

        # Non-manager view: never expose prompt instructions or unreleased quiz answers
        if mat["material_type"] == "quiz":
            attempt = db.get_student_quiz_attempt(mat["id"], student_id) if student_id else None
            if attempt and out["results_released"]:
                out["content"] = mat.get("content")
            else:
                out["content"] = strip_quiz_answers(mat.get("content"))
        elif mat["material_type"] == "flashcards":
            out["content"] = mat.get("content")
        else:
            out["content"] = None

        if student_id:
            if mat["material_type"] == "assignment":
                sub = db.get_student_assignment_submission(mat["id"], student_id)
                out["my_submission"] = (
                    {
                        "id": sub["id"],
                        "original_filename": sub["original_filename"],
                        "size_bytes": sub["size_bytes"],
                        "score": sub.get("score"),
                        "max_marks_override": sub.get("max_marks_override"),
                        "feedback": sub.get("feedback", ""),
                        "graded_at": sub.get("graded_at"),
                        "submitted_at": sub["submitted_at"],
                        "updated_at": sub["updated_at"],
                    }
                    if sub
                    else None
                )
            elif mat["material_type"] == "quiz":
                attempt = db.get_student_quiz_attempt(mat["id"], student_id)
                if attempt:
                    att_view: Dict[str, Any] = {
                        "id": attempt["id"],
                        "submitted_at": attempt["submitted_at"],
                        "answers": attempt.get("answers", {}),
                        "results_released": out["results_released"],
                    }
                    if out["results_released"]:
                        att_view["score"] = attempt.get("effective_score", 0)
                        att_view["max_score"] = attempt.get("max_score", 0)
                        att_view["question_overrides"] = attempt.get("question_overrides", {})
                    out["my_attempt"] = att_view
                else:
                    out["my_attempt"] = None
        return out

    def _read_material_markdown(mat: Dict[str, Any]) -> Optional[str]:
        if mat.get("source_origin") != "generated" or mat.get("material_type") not in ("assignment", "revision_notes"):
            return None
        sp = mat.get("stored_path")
        if sp and Path(sp).exists():
            try:
                return Path(sp).read_text(encoding="utf-8")
            except Exception:
                return ""
        return ""

    def _require_classroom_member(
        classroom_id: str,
        user: Dict[str, Any],
        require_manager: bool = False,
        require_owner: bool = False,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        cr = db.get_classroom(classroom_id)
        if not cr:
            raise HTTPException(status_code=404, detail="Classroom not found.")
        mem = db.get_classroom_membership(classroom_id, user["id"])
        if not mem:
            raise HTTPException(status_code=403, detail="You are not a member of this classroom.")
        role = mem["member_role"]
        if require_owner and role != "owner":
            raise HTTPException(status_code=403, detail="Only the classroom owner can perform this action.")
        if require_manager and role not in ("owner", "moderator"):
            raise HTTPException(status_code=403, detail="Classroom owner or moderator privileges required.")
        return cr, mem

    def _require_repository_access(
        repo_id: str,
        user: Dict[str, Any],
        min_permission: str = "view",
    ) -> Tuple[Dict[str, Any], str]:
        repo = db.get_repository(repo_id)
        if not repo:
            raise HTTPException(status_code=404, detail="Repository not found.")
        perm = db.get_repository_permission(repo_id, user["id"])
        if not perm:
            raise HTTPException(status_code=403, detail="You do not have access to this repository.")
        rank = {"view": 0, "edit": 1, "owner": 2}
        if rank.get(perm, -1) < rank.get(min_permission, 0):
            raise HTTPException(status_code=403, detail=f"Repository '{min_permission}' permission required.")
        return repo, perm

    async def _collect_shared_rag_for_chat(
        chat: Dict[str, Any],
        user: Dict[str, Any],
        query: str,
    ) -> List[AnnotatedContextObject]:
        blocks: List[AnnotatedContextObject] = []
        mode = chat.get("mode") or "exploration"
        classroom_id = chat.get("classroom_id")
        is_cr_manager = False

        if classroom_id:
            mem = db.get_classroom_membership(classroom_id, user["id"])
            if mem:
                is_cr_manager = mem["member_role"] in ("owner", "moderator")
                blocks.extend(
                    await scoped_rag_pool.retrieve_for_scope(
                        scope_type="classroom",
                        scope_id=classroom_id,
                        query=query,
                        mode=mode,
                        include_hidden=is_cr_manager,
                        top_k=RAG_TOP_K_DOC_CHUNKS,
                    )
                )

        # Gather linked repositories (chat-linked + classroom-linked, deduplicated by repo_id)
        linked_repos: Dict[str, Dict[str, Any]] = {}
        for r in db.list_chat_repositories(chat["id"]):
            linked_repos[r["id"]] = r
        if classroom_id:
            for r in db.list_classroom_repositories(classroom_id):
                linked_repos[r["id"]] = r

        for rid in linked_repos:
            perm = db.get_repository_permission(rid, user["id"])
            # For classroom-linked repos, classroom members can read visible items;
            # hidden items require repo owner/edit (or classroom manager if they also have repo perm)
            include_hidden = perm in ("owner", "edit")
            if perm or classroom_id:
                blocks.extend(
                    await scoped_rag_pool.retrieve_for_scope(
                        scope_type="repository",
                        scope_id=rid,
                        query=query,
                        mode=mode,
                        include_hidden=include_hidden,
                        top_k=RAG_TOP_K_DOC_CHUNKS,
                    )
                )

        blocks.sort(key=lambda b: b.confidence, reverse=True)
        return blocks[: RAG_TOP_K_DOC_CHUNKS * 2]

    async def _count_shared_rag_docs_for_chat(
        chat: Dict[str, Any],
        user: Dict[str, Any],
    ) -> Tuple[int, int]:
        classroom_docs = 0
        repo_docs = 0
        classroom_id = chat.get("classroom_id")
        if classroom_id:
            mem = db.get_classroom_membership(classroom_id, user["id"])
            if mem:
                is_cr_manager = mem["member_role"] in ("owner", "moderator")
                doc_ids = await scoped_rag_pool.ensure_indexed_and_get_doc_ids(
                    "classroom", classroom_id, include_hidden=is_cr_manager
                )
                classroom_docs = len(doc_ids)

        linked_repo_ids = {r["id"] for r in db.list_chat_repositories(chat["id"])}
        if classroom_id:
            linked_repo_ids.update(r["id"] for r in db.list_classroom_repositories(classroom_id))
        for rid in linked_repo_ids:
            perm = db.get_repository_permission(rid, user["id"])
            if perm or classroom_id:
                doc_ids = await scoped_rag_pool.ensure_indexed_and_get_doc_ids(
                    "repository", rid, include_hidden=(perm in ("owner", "edit"))
                )
                repo_docs += len(doc_ids)
        return classroom_docs, repo_docs

    def _resolve_attachment_for_scope(
        attachment_id: str,
        scope_type: str,
        scope_id: str,
        user: Dict[str, Any],
    ) -> Dict[str, Any]:
        att = db.get_attachment(attachment_id)
        if (
            not att
            or att["owner_id"] != user["id"]
            or att["scope_type"] != scope_type
            or att["scope_id"] != scope_id
        ):
            raise HTTPException(status_code=404, detail="Attachment not found.")
        if not Path(att["stored_path"]).exists():
            raise HTTPException(status_code=404, detail="Uploaded file is no longer available on server.")
        return att

    async def _save_upload_file(
        upload: UploadFile,
        scope_type: str,
        scope_id: str,
    ) -> Tuple[Path, str, int, bool]:
        raw_name = Path(upload.filename or "upload.bin").name
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name).strip("._")
        ext = Path(raw_name).suffix.lower()
        if not safe_name:
            safe_name = f"file{ext}"
        elif ext and not safe_name.lower().endswith(ext):
            safe_name = f"{safe_name}{ext}"

        allowed_exts = DocumentLoader.IMAGE_EXTENSIONS | DocumentLoader.DOC_EXTENSIONS
        if ext not in allowed_exts:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type '{ext or '(none)'}'. Supported: {', '.join(sorted(allowed_exts))}",
            )

        data = await upload.read()
        size_bytes = len(data)
        if size_bytes == 0:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        if size_bytes > MAX_UPLOAD_SIZE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds the {MAX_UPLOAD_SIZE_BYTES // (1024 * 1024)} MB upload limit.",
            )

        dest_dir = db.uploads_dir / f"{scope_type}s" / scope_id
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_path = (dest_dir / f"{uuid.uuid4().hex[:12]}_{safe_name}").resolve()
        dest_path.write_bytes(data)
        is_image = ext in DocumentLoader.IMAGE_EXTENSIONS
        return dest_path, raw_name, size_bytes, is_image

    async def _ensure_chat_configured(
        orch: BackendOrchestrator,
        chat: Dict[str, Any],
        provider_id: Optional[str] = None,
        model_override: Optional[str] = None,
        system_prompt: Optional[str] = None,
        learning_mode: Optional[str] = None,
    ):
        clean_req_pid = (provider_id or "").strip()
        clean_chat_pid = (chat.get("provider_id") or "").strip()
        target_provider_id = clean_req_pid or clean_chat_pid or (await provider_manager.resolve_default_provider_id()) or ""
        if not target_provider_id:
            raise HTTPException(
                status_code=503,
                detail="No LLM provider is configured on this server. Ask an administrator to configure a provider in Admin Settings → Models & Ping.",
            )

        provider = provider_manager.get_provider(target_provider_id)
        if not provider:
            raise HTTPException(status_code=400, detail=f"Provider '{target_provider_id}' is not supported.")

        is_mock = getattr(provider, "provider_id", None) == "mock"
        if not is_mock:
            p_status = env_manager.get_provider_status(target_provider_id)
            if not p_status.configured:
                raise HTTPException(
                    status_code=503,
                    detail=f"Provider '{target_provider_id}' is not configured on this server. Select a connected provider or configure it in Admin Settings → Models & Ping.",
                )

        ok, conn_msg = await provider.test_connection()
        if not ok:
            raise HTTPException(
                status_code=503,
                detail=f"Cannot connect to provider '{target_provider_id}': {conn_msg}. Switch to a connected provider or check server settings.",
            )

        effective_override = model_override if model_override is not None else chat.get("model_override")
        clean_override = (
            None
            if (not effective_override or effective_override.lower() in ("auto", "smart", "reset"))
            else effective_override
        )
        effective_mode = learning_mode or chat.get("mode") or "exploration"

        if not orch.tier_assignment or orch.session_state.active_provider_id != target_provider_id:
            models = await provider.list_models()
            eligible = [m for m in models if SmartModelAssigner.is_eligible_model(m)]
            if not eligible and not clean_override:
                raise HTTPException(
                    status_code=503,
                    detail=f"Provider '{target_provider_id}' is connected, but no chat models are available. Pull/enable a model on the server or pick another provider.",
                )
            specs = SystemScanner.scan()
            tier_assign = SmartModelAssigner.assign_tiers(models, target_provider_id, specs)
            orch.configure_session(
                provider_id=target_provider_id,
                tier_assignment=tier_assign,
                override_model=clean_override,
                system_prompt=system_prompt,
                learning_mode=effective_mode,
            )
        else:
            if model_override is not None:
                if model_override.lower() in ("auto", "smart", "reset", ""):
                    orch.router.clear_override()
                    orch.session_state.override_model = None
                else:
                    orch.router.set_override_model(model_override)
                    orch.session_state.override_model = model_override
            if learning_mode:
                try:
                    orch.set_learning_mode(learning_mode)
                except ValueError as ve:
                    raise HTTPException(status_code=400, detail=str(ve))
        return provider

    # --- Multi-Page Web UI & Health ---

    def _serve_page(filename: str):
        page_path = WEB_DIR / filename
        if not page_path.exists():
            return JSONResponse({"framework": "AODLF", "version": __version__, "detail": f"Page '{filename}' not found."})
        return FileResponse(str(page_path))

    @application.get("/favicon.ico", include_in_schema=False)
    async def serve_favicon():
        ico_path = WEB_DIR / "assets" / "favicon.ico"
        if ico_path.exists():
            return FileResponse(str(ico_path), media_type="image/x-icon")
        return JSONResponse({"detail": "Favicon not found."}, status_code=404)

    @application.get("/", include_in_schema=False)
    async def serve_web_root(invite: Optional[str] = Query(default=None)):
        if invite:
            return RedirectResponse(url=f"/login?invite={invite}", status_code=302)
        return RedirectResponse(url="/me", status_code=302)

    @application.get("/login", include_in_schema=False)
    async def serve_login_page():
        return _serve_page("login.html")

    @application.get("/suspended", include_in_schema=False)
    async def serve_suspended_page():
        return _serve_page("suspended.html")

    @application.get("/me", include_in_schema=False)
    async def serve_me_page():
        return _serve_page("me.html")

    @application.get("/classroom", include_in_schema=False)
    @application.get("/classroom/{subpath:path}", include_in_schema=False)
    async def serve_classroom_page(subpath: str = ""):
        return _serve_page("classroom.html")

    @application.get("/repositories", include_in_schema=False)
    @application.get("/repositories/{subpath:path}", include_in_schema=False)
    async def serve_repositories_page(subpath: str = ""):
        return _serve_page("repositories.html")

    @application.get("/research", include_in_schema=False)
    @application.get("/research/{subpath:path}", include_in_schema=False)
    async def serve_research_page(subpath: str = ""):
        return _serve_page("research.html")

    @application.get("/admin", include_in_schema=False)
    @application.get("/admin/{subpath:path}", include_in_schema=False)
    async def serve_admin_page(subpath: str = ""):
        return _serve_page("admin.html")

    @application.get("/generate-material", include_in_schema=False)
    @application.get("/generate-material/{subpath:path}", include_in_schema=False)
    async def serve_generate_material_page(subpath: str = ""):
        return _serve_page("generate_material.html")

    @application.get("/health")
    async def health_check():
        return {"status": "online", "framework": "AODLF", "version": __version__}

    # --- Public Org & Auth Endpoints ---

    @application.get("/api/org/public")
    async def get_public_org_info():
        org = db.get_org_settings()
        return {
            "org_name": org["org_name"],
            "role_labels": org["role_labels"],
            "allow_self_signup": org["allow_self_signup"],
            "allow_client_local_models": org["allow_client_local_models"],
            "monitoring_notice": org["monitoring_notice"],
        }

    @application.get("/api/auth/invite/{token}")
    async def inspect_invite(token: str):
        inv = db.get_invite_by_token(token)
        if not inv:
            raise HTTPException(status_code=404, detail="Invite not found.")
        org = db.get_org_settings()
        lvl_str = str(inv["target_access_level"])
        return {
            "valid": inv["status"] == "pending",
            "status": inv["status"],
            "email": inv["email"],
            "target_access_level": inv["target_access_level"],
            "target_role_label": org["role_labels"].get(lvl_str, f"Level {lvl_str}"),
            "expires_at": inv["expires_at"],
        }

    @application.post("/api/auth/register")
    async def register_user(req: RegisterRequest):
        org = db.get_org_settings()
        clean_email = req.email.strip().lower()
        if "@" not in clean_email or "." not in clean_email.split("@")[-1]:
            raise HTTPException(status_code=400, detail="Please enter a valid email address.")

        invite_record = None
        if req.invite_token:
            invite_record = db.get_invite_by_token(req.invite_token)
            if not invite_record or invite_record["status"] != "pending":
                raise HTTPException(status_code=400, detail="Invite link is invalid, expired, or already used.")
            if invite_record["email"] != clean_email:
                raise HTTPException(
                    status_code=400,
                    detail="Registration email must match the invited email address.",
                )
            target_level = int(invite_record["target_access_level"])
        else:
            if not org["allow_self_signup"]:
                raise HTTPException(
                    status_code=403,
                    detail="Self-registration is currently disabled. Ask an administrator for an invite.",
                )
            target_level = ACCESS_LEVEL_MEMBER

        try:
            pw_hash = hash_password(req.password)
            user = db.create_user(
                email=clean_email,
                display_name=req.display_name,
                password_hash=pw_hash,
                access_level=target_level,
                status='active' if invite_record else 'pending',
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

        if invite_record:
            db.mark_invite_accepted(invite_record["id"])
            db.log_audit(
                actor_id=user["id"],
                actor_email=user["email"],
                actor_level=target_level,
                action="user_registered_via_invite",
                target_type="user",
                target_id=user["id"],
                details={"invite_id": invite_record["id"], "access_level": target_level},
            )
        else:
            db.log_audit(
                actor_id=user["id"],
                actor_email=user["email"],
                actor_level=target_level,
                action="user_signup",
                target_type="user",
                target_id=user["id"],
                details={"access_level": target_level},
            )

        token = create_access_token(user)
        return {
            "access_token": token,
            "token_type": "bearer",
            "user": sanitize_user(user, org["role_labels"]),
            "org": org,
        }

    @application.post("/api/auth/login")
    async def login_user(req: LoginRequest):
        clean_email = req.email.strip().lower()
        user = db.get_user_by_email(clean_email)
        org = db.get_org_settings()

        if not user or user["status"] == "deleted":
            dummy_verify(req.password)
            db.log_audit(
                actor_id="anonymous",
                actor_email=clean_email,
                action="login_failed",
                target_type="user",
                target_id=user["id"] if user else None,
                details={"reason": "unknown_or_deleted"},
            )
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password.")

        if int(user["access_level"]) == ACCESS_LEVEL_ROOT:
            db.log_audit(
                actor_id=user["id"],
                actor_email=user["email"],
                actor_level=ACCESS_LEVEL_ROOT,
                action="login_blocked_root_web",
                target_type="user",
                target_id=user["id"],
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "ROOT_WEB_DISABLED",
                    "detail": "Level 0 Root accounts cannot log in through the web interface. Use server/root_ctl.py.",
                },
            )

        # Verify password BEFORE revealing account suspension status
        if not verify_password(req.password, user["password_hash"]):
            db.log_audit(
                actor_id=user["id"],
                actor_email=user["email"],
                actor_level=int(user["access_level"]),
                action="login_failed",
                target_type="user",
                target_id=user["id"],
                details={"reason": "invalid_password"},
            )
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password.")

        if user["status"] == "suspended":
            db.log_audit(
                actor_id=user["id"],
                actor_email=user["email"],
                actor_level=int(user["access_level"]),
                action="login_blocked_suspended",
                target_type="user",
                target_id=user["id"],
                details={"reason": user.get("suspended_reason")},
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "ACCOUNT_SUSPENDED",
                    "detail": "Your account has been suspended by an administrator.",
                    "reason": user.get("suspended_reason") or "Suspended by an administrator.",
                    "suspended_at": user.get("suspended_at"),
                },
            )

        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="user_login",
            target_type="user",
            target_id=user["id"],
        )
        token = create_access_token(user)
        return {
            "access_token": token,
            "token_type": "bearer",
            "user": sanitize_user(user, org["role_labels"]),
            "org": org,
        }

    @application.get("/api/auth/me")
    async def get_me(user: Dict[str, Any] = Depends(get_current_user_allow_pending)):
        org = db.get_org_settings()
        can_gen = False
        if user.get("status") == "active":
            can_gen = db.user_can_generate_material(user["id"])
        return {
            "user": sanitize_user(user, org["role_labels"]),
            "org": org,
            "can_generate_material": can_gen,
        }

    @application.post("/api/auth/me/dismiss-notice")
    async def dismiss_monitoring_notice(user: Dict[str, Any] = Depends(get_current_user)):
        updated = db.dismiss_monitoring_notice(user["id"]) or user
        org = db.get_org_settings()
        return {"ok": True, "user": sanitize_user(updated, org["role_labels"])}

    @application.post("/api/auth/logout")
    async def logout_user(user: Dict[str, Any] = Depends(get_current_user_allow_pending)):
        db.bump_token_version(user["id"])
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="user_logout",
            target_type="user",
            target_id=user["id"],
        )
        return {"ok": True}

    # --- Workspaces (UI sorting containers only) ---

    @application.get("/api/workspaces")
    async def list_workspaces(user: Dict[str, Any] = Depends(get_current_user)):
        return db.list_workspaces(user["id"])

    @application.post("/api/workspaces")
    async def create_workspace(req: WorkspaceCreateRequest, user: Dict[str, Any] = Depends(get_current_user)):
        ws = db.create_workspace(owner_id=user["id"], name=req.name)
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="workspace_created",
            target_type="workspace",
            target_id=ws["id"],
            details={"name": ws["name"]},
        )
        return ws

    @application.patch("/api/workspaces/{workspace_id}")
    async def rename_workspace(
        workspace_id: str,
        req: WorkspaceUpdateRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        try:
            ws = db.update_workspace(workspace_id=workspace_id, owner_id=user["id"], name=req.name)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        if not ws:
            raise HTTPException(status_code=404, detail="Workspace not found.")
        return ws

    @application.delete("/api/workspaces/{workspace_id}")
    async def delete_workspace(workspace_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        deleted = db.delete_workspace(workspace_id=workspace_id, owner_id=user["id"])
        if not deleted:
            raise HTTPException(status_code=404, detail="Workspace not found.")
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="workspace_deleted",
            target_type="workspace",
            target_id=workspace_id,
        )
        return {"deleted": True}

    # --- Classrooms (Spaces + Main Channel + Visibility Resources) ---

    @application.get("/api/classrooms")
    async def list_my_classrooms(user: Dict[str, Any] = Depends(get_current_user)):
        rows = db.list_user_classrooms(user["id"])
        out = []
        for r in rows:
            item = dict(r)
            if item.get("member_role") not in ("owner", "moderator"):
                item.pop("join_code", None)
            out.append(item)
        return out

    @application.post("/api/classrooms")
    async def create_classroom(req: ClassroomCreateRequest, user: Dict[str, Any] = Depends(get_current_user)):
        is_official = int(user["access_level"]) <= ACCESS_LEVEL_LEAD
        try:
            cr = db.create_classroom(
                creator_id=user["id"],
                name=req.name,
                description=req.description or "",
                is_official=is_official,
                workspace_id=req.workspace_id,
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="classroom_created",
            target_type="classroom",
            target_id=cr["id"],
            details={"name": cr["name"], "is_official": is_official},
        )
        mem = db.get_classroom_membership(cr["id"], user["id"]) or {}
        return {**cr, "member_role": mem.get("member_role", "owner"), "workspace_id": mem.get("workspace_id")}

    @application.post("/api/classrooms/join")
    async def join_classroom_by_code(req: ClassroomJoinRequest, user: Dict[str, Any] = Depends(get_current_user)):
        cr = db.get_classroom_by_join_code(req.join_code)
        if not cr:
            raise HTTPException(status_code=404, detail="Invalid classroom join code.")
        try:
            mem = db.add_classroom_member(
                classroom_id=cr["id"],
                user_id=user["id"],
                member_role="member",
                workspace_id=req.workspace_id,
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="classroom_joined",
            target_type="classroom",
            target_id=cr["id"],
            details={"name": cr["name"]},
        )
        res = dict(cr)
        if mem.get("member_role") not in ("owner", "moderator"):
            res.pop("join_code", None)
        return {**res, "member_role": mem["member_role"], "workspace_id": mem.get("workspace_id")}

    @application.get("/api/classrooms/{classroom_id}")
    async def get_classroom_detail(classroom_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        cr, mem = _require_classroom_member(classroom_id, user)
        is_manager = mem["member_role"] in ("owner", "moderator")
        db.mark_classroom_seen(classroom_id, user["id"])
        cr_out = dict(cr)
        if not is_manager:
            cr_out.pop("join_code", None)

        members = db.list_classroom_members(classroom_id)
        posts = db.list_classroom_posts(classroom_id)
        resources = [
            _sanitize_attachment(a)
            for a in db.list_attachments("classroom", classroom_id, include_hidden=is_manager)
        ]
        raw_materials = db.list_classroom_materials(classroom_id, include_hidden=is_manager)
        materials = [
            _sanitize_material_for_user(
                m,
                is_manager=is_manager,
                student_id=None if is_manager else user["id"],
            )
            for m in raw_materials
        ]
        has_visible_materials = any(m.get("visibility") == "visible" for m in raw_materials)
        chats = db.list_classroom_chats(classroom_id, user["id"])
        return {
            "classroom": cr_out,
            "membership": mem,
            "members": members,
            "posts": posts,
            "resources": resources,
            "materials": materials,
            "has_visible_materials": has_visible_materials,
            "chats": chats,
        }

    @application.patch("/api/classrooms/{classroom_id}")
    async def update_classroom(
        classroom_id: str,
        req: ClassroomUpdateRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_classroom_member(classroom_id, user, require_owner=True)
        updated = db.update_classroom(classroom_id, name=req.name, description=req.description)
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="classroom_updated",
            target_type="classroom",
            target_id=classroom_id,
            details={"name": updated["name"] if updated else None},
        )
        return updated

    @application.patch("/api/classrooms/{classroom_id}/workspace")
    async def assign_classroom_workspace(
        classroom_id: str,
        req: ClassroomWorkspaceRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_classroom_member(classroom_id, user)
        ws_val = None if req.clear_workspace else (req.workspace_id or None)
        try:
            mem = db.update_classroom_member_workspace(classroom_id, user["id"], ws_val)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        return mem

    @application.delete("/api/classrooms/{classroom_id}")
    async def delete_classroom(classroom_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        cr = db.get_classroom(classroom_id)
        if not cr:
            raise HTTPException(status_code=404, detail="Classroom not found.")
        mem = db.get_classroom_membership(classroom_id, user["id"])
        is_owner = mem is not None and mem["member_role"] == "owner"
        if not is_owner and int(user["access_level"]) != ACCESS_LEVEL_ADMIN:
            raise HTTPException(status_code=403, detail="Only the classroom owner or an Admin can delete this classroom.")

        # Release any pooled orchestrator handles for chats inside this classroom before deleting files
        for cid in list(chat_pool._pool.keys()):
            ch = db.get_chat(cid)
            if ch and ch.get("classroom_id") == classroom_id:
                chat_pool.release(cid)
        scoped_rag_pool.release("classroom", classroom_id)

        deleted_chat_ids = db.delete_classroom(classroom_id)
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="classroom_deleted",
            target_type="classroom",
            target_id=classroom_id,
            details={"name": cr["name"], "deleted_chats": len(deleted_chat_ids)},
        )
        return {"deleted": True, "deleted_chats": len(deleted_chat_ids)}

    @application.post("/api/classrooms/{classroom_id}/members")
    async def add_classroom_member_by_email(
        classroom_id: str,
        req: ClassroomMemberAddRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_classroom_member(classroom_id, user, require_manager=True)
        target = db.get_user_by_email(req.email)
        if not target or target["status"] == "deleted" or int(target["access_level"]) == ACCESS_LEVEL_ROOT:
            raise HTTPException(status_code=404, detail="Target user not found.")
        mem = db.add_classroom_member(classroom_id, target["id"], member_role=req.member_role)
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="classroom_member_added",
            target_type="classroom",
            target_id=classroom_id,
            details={"member_email": target["email"], "member_role": mem["member_role"]},
        )
        return mem

    @application.patch("/api/classrooms/{classroom_id}/members/{target_user_id}")
    async def update_classroom_member_role(
        classroom_id: str,
        target_user_id: str,
        req: ClassroomMemberRoleRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_classroom_member(classroom_id, user, require_owner=True)
        try:
            updated = db.update_classroom_member_role(classroom_id, target_user_id, req.member_role)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        if not updated:
            raise HTTPException(status_code=404, detail="Member not found.")
        return updated

    @application.delete("/api/classrooms/{classroom_id}/members/{target_user_id}")
    async def remove_classroom_member(
        classroom_id: str,
        target_user_id: str,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        if target_user_id == user["id"]:
            _require_classroom_member(classroom_id, user)
        else:
            _require_classroom_member(classroom_id, user, require_owner=True)
        removed = db.remove_classroom_member(classroom_id, target_user_id)
        if not removed:
            raise HTTPException(status_code=400, detail="Cannot remove classroom owner or member not found.")
        return {"removed": True}

    @application.get("/api/classrooms/{classroom_id}/posts")
    async def list_classroom_posts(classroom_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        _require_classroom_member(classroom_id, user)
        return db.list_classroom_posts(classroom_id)

    @application.post("/api/classrooms/{classroom_id}/posts")
    async def create_classroom_post(
        classroom_id: str,
        req: ClassroomPostCreateRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_classroom_member(classroom_id, user, require_manager=True)
        if not (req.content or "").strip():
            raise HTTPException(status_code=400, detail="Post content cannot be empty.")
        post = db.create_classroom_post(
            classroom_id=classroom_id,
            author_id=user["id"],
            title=req.title or "",
            content=req.content,
            pinned=req.pinned,
            created_by_ai=False,
        )
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="classroom_post_created",
            target_type="classroom_post",
            target_id=post["id"],
            details={"classroom_id": classroom_id, "pinned": bool(req.pinned)},
        )
        return post

    @application.patch("/api/classrooms/{classroom_id}/posts/{post_id}")
    async def update_classroom_post(
        classroom_id: str,
        post_id: str,
        req: ClassroomPostUpdateRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_classroom_member(classroom_id, user, require_manager=True)
        updated = db.update_classroom_post(
            post_id=post_id,
            classroom_id=classroom_id,
            title=req.title,
            content=req.content,
            pinned=req.pinned,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Post not found.")
        return updated

    @application.delete("/api/classrooms/{classroom_id}/posts/{post_id}")
    async def delete_classroom_post(
        classroom_id: str,
        post_id: str,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_classroom_member(classroom_id, user, require_manager=True)
        if not db.delete_classroom_post(post_id, classroom_id):
            raise HTTPException(status_code=404, detail="Post not found.")
        return {"deleted": True}

    @application.post("/api/classrooms/{classroom_id}/posts/ai-draft")
    async def ai_draft_classroom_post(
        classroom_id: str,
        req: ClassroomAiDraftRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        cr, _mem = _require_classroom_member(classroom_id, user, require_manager=True)

        # Always select a connected provider and the simplest possible generative model
        candidate_pids: List[str] = []
        if req.provider_id:
            candidate_pids.append(req.provider_id)
        default_pid = await provider_manager.resolve_default_provider_id()
        if default_pid and default_pid not in candidate_pids:
            candidate_pids.append(default_pid)
        for pid in provider_manager.get_configured_provider_ids():
            if pid not in candidate_pids:
                candidate_pids.append(pid)

        chosen_provider_id: Optional[str] = None
        provider = None
        models = []
        for pid in candidate_pids:
            p = provider_manager.get_provider(pid)
            if not p:
                continue
            try:
                p_models = await p.list_models()
            except Exception:
                continue
            eligible = [m for m in p_models if SmartModelAssigner.is_eligible_model(m)]
            if eligible:
                chosen_provider_id = pid
                provider = p
                models = eligible
                break

        if not provider or not chosen_provider_id or not models:
            raise HTTPException(
                status_code=400,
                detail="No connected LLM provider with an eligible generative model is currently available.",
            )

        specs = SystemScanner.scan()
        fast_mem, _ = SmartModelAssigner._compute_memory_budgets(specs)
        # Prefer non-thinking, smallest/cheapest model possible for fast drafting
        ranked = sorted(
            models,
            key=lambda m: (
                1 if getattr(m.capabilities, "thinking", False) else 0,
                SmartModelAssigner._basic_sort_key(m, fast_mem),
            ),
        )
        target_model = ranked[0].id if ranked else SmartModelAssigner.assign_tiers(models, chosen_provider_id, specs).basic_model
        if not target_model:
            raise HTTPException(status_code=400, detail=f"No generative model available on '{chosen_provider_id}'.")

        recent_posts = db.list_classroom_posts(classroom_id)[:5]
        recent_summary = "\n".join(
            f"- {p.get('title') or 'Notice'}: {p.get('content', '')[:160]}" for p in recent_posts
        )
        sys_msg = Message(
            role="system",
            content=(
                "You help classroom instructors and moderators write clear, concise Main Channel "
                "announcements/notices. Always provide BOTH a short title and the notice body using "
                "this exact format with no extra commentary:\n"
                "TITLE: <concise title, 3-10 words>\n"
                "CONTENT:\n"
                "<clear notice body>"
            ),
        )
        usr_msg = Message(
            role="user",
            content=(
                f"Classroom: {cr['name']}\n"
                f"Description: {cr.get('description') or 'N/A'}\n"
                f"Recent Main Channel posts:\n{recent_summary or '(none)'}\n\n"
                f"Instruction: {req.instruction}"
            ),
        )

        chunks: List[str] = []
        async for chunk in provider.generate_stream(messages=[sys_msg, usr_msg], model=target_model):
            if chunk.event_type == "content_delta":
                chunks.append(chunk.content)
            elif chunk.event_type == "error":
                raise HTTPException(status_code=502, detail=chunk.content)

        raw_text = "".join(chunks).strip()
        draft_title = ""
        draft_text = raw_text

        title_match = re.search(
            r"(?im)^\s*(?:\*\*)?title(?:\*\*)?\s*:\s*(.+?)\s*$",
            raw_text,
        )
        content_match = re.search(
            r"(?is)(?:^|\n)\s*(?:\*\*)?(?:content|notice|body|message)(?:\*\*)?\s*:\s*(.*)$",
            raw_text,
        )
        if title_match:
            draft_title = title_match.group(1).strip().strip('"').strip("'").strip("*")
            if content_match:
                draft_text = content_match.group(1).strip()
            else:
                after_title = raw_text[title_match.end():].strip()
                draft_text = after_title or raw_text
        else:
            lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
            if len(lines) >= 2 and len(lines[0]) <= 90:
                draft_title = lines[0].lstrip("#").strip().strip("*").strip('"')
                draft_text = "\n".join(lines[1:]).strip()
            else:
                short_instr = req.instruction.strip().splitlines()[0][:64].rstrip(".?!")
                draft_title = short_instr or f"{cr['name']} Notice"

        created_post = None
        if req.publish and draft_text:
            created_post = db.create_classroom_post(
                classroom_id=classroom_id,
                author_id=user["id"],
                title=draft_title or "AI Notice",
                content=draft_text,
                pinned=False,
                created_by_ai=True,
            )
        return {
            "title": draft_title,
            "draft": draft_text,
            "model": target_model,
            "provider_id": chosen_provider_id,
            "post": created_post,
        }

    @application.get("/api/classrooms/{classroom_id}/attachments")
    async def list_classroom_attachments(classroom_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        _cr, mem = _require_classroom_member(classroom_id, user)
        is_manager = mem["member_role"] in ("owner", "moderator")
        rows = db.list_attachments("classroom", classroom_id, include_hidden=is_manager)
        return [_sanitize_attachment(r) for r in rows]

    @application.post("/api/classrooms/{classroom_id}/attachments")
    async def upload_classroom_attachment(
        classroom_id: str,
        file: UploadFile = File(...),
        visibility: str = Form(default="visible"),
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_classroom_member(classroom_id, user, require_manager=True)
        clean_vis = visibility if visibility in ("visible", "hidden") else "visible"
        stored_path, original_name, size_bytes, is_image = await _save_upload_file(
            file, scope_type="classroom", scope_id=classroom_id
        )
        att = db.create_attachment(
            owner_id=user["id"],
            scope_type="classroom",
            scope_id=classroom_id,
            original_filename=original_name,
            stored_path=str(stored_path),
            content_type=file.content_type,
            size_bytes=size_bytes,
            is_image=is_image,
            rag_indexed=False,
            visibility=clean_vis,
        )
        # Index ONCE into shared classroom RAG store
        try:
            report = await scoped_rag_pool.ingest_attachment("classroom", classroom_id, att)
            if report:
                att = db.get_attachment(att["id"]) or att
        except Exception:
            pass
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="classroom_resource_uploaded",
            target_type="attachment",
            target_id=att["id"],
            details={"classroom_id": classroom_id, "filename": original_name, "visibility": clean_vis},
        )
        return {"attachment": _sanitize_attachment(att)}

    @application.patch("/api/classrooms/{classroom_id}/attachments/{attachment_id}")
    async def update_classroom_attachment_visibility(
        classroom_id: str,
        attachment_id: str,
        req: AttachmentVisibilityRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_classroom_member(classroom_id, user, require_manager=True)
        att = db.get_attachment(attachment_id)
        if not att or att["scope_type"] != "classroom" or att["scope_id"] != classroom_id:
            raise HTTPException(status_code=404, detail="Classroom resource not found.")
        try:
            updated = db.update_attachment_visibility(attachment_id, req.visibility)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="classroom_resource_visibility_changed",
            target_type="attachment",
            target_id=attachment_id,
            details={"classroom_id": classroom_id, "visibility": req.visibility},
        )
        return _sanitize_attachment(updated)  # type: ignore[arg-type]

    @application.delete("/api/classrooms/{classroom_id}/attachments/{attachment_id}")
    async def delete_classroom_attachment(
        classroom_id: str,
        attachment_id: str,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_classroom_member(classroom_id, user, require_manager=True)
        att = db.get_attachment(attachment_id)
        if not att or att["scope_type"] != "classroom" or att["scope_id"] != classroom_id:
            raise HTTPException(status_code=404, detail="Classroom resource not found.")
        rag_doc_id = att.get("rag_doc_id")
        deleted = db.delete_attachment(attachment_id, owner_id=None)
        if not deleted:
            raise HTTPException(status_code=404, detail="Classroom resource not found.")
        scoped_rag_pool.remove_doc_if_unreferenced("classroom", classroom_id, rag_doc_id)
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="classroom_resource_deleted",
            target_type="attachment",
            target_id=attachment_id,
            details={"classroom_id": classroom_id},
        )
        return {"deleted": True}

    @application.get("/api/classrooms/{classroom_id}/repositories")
    async def list_classroom_linked_repositories(classroom_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        _require_classroom_member(classroom_id, user)
        repos = db.list_classroom_repositories(classroom_id)
        out = []
        for r in repos:
            item = dict(r)
            item["can_open"] = bool(db.get_repository_permission(r["id"], user["id"]))
            out.append(item)
        return out

    @application.post("/api/classrooms/{classroom_id}/repositories")
    async def link_repository_to_classroom(
        classroom_id: str,
        req: LinkRepositoryRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        cr, _mem = _require_classroom_member(classroom_id, user, require_manager=True)
        repo, _perm = _require_repository_access(req.repository_id, user, min_permission="view")

        # Student/Member restriction: Member-created repositories can only be linked to classrooms created by that member
        if not repo.get("is_org_repo") and int(repo.get("owner_access_level", 3)) >= ACCESS_LEVEL_MEMBER:
            if cr["creator_id"] != repo["owner_id"]:
                raise HTTPException(
                    status_code=403,
                    detail="Member-created repositories can only be linked to classrooms created by that member.",
                )

        link = db.link_repository_to_classroom(classroom_id, req.repository_id, user["id"])
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="classroom_repository_linked",
            target_type="classroom",
            target_id=classroom_id,
            details={"repository_id": req.repository_id, "repo_name": repo["name"]},
        )
        return link

    @application.delete("/api/classrooms/{classroom_id}/repositories/{repo_id}")
    async def unlink_repository_from_classroom(
        classroom_id: str,
        repo_id: str,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_classroom_member(classroom_id, user, require_manager=True)
        db.unlink_repository_from_classroom(classroom_id, repo_id)
        return {"unlinked": True}

    # --- Course Materials & Generate Material Workspace ---

    @application.get("/api/materials/eligible-classrooms")
    async def list_eligible_material_classrooms(user: Dict[str, Any] = Depends(get_current_user)):
        return db.list_eligible_material_classrooms(user["id"])

    @application.get("/api/materials/classrooms/{classroom_id}/sources")
    async def list_classroom_material_sources(classroom_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        _require_classroom_member(classroom_id, user, require_manager=True)
        linked_repos = db.list_classroom_repositories(classroom_id)
        repo_sections: List[Dict[str, Any]] = []
        for repo in linked_repos:
            files = [
                _sanitize_attachment(a)
                for a in db.list_attachments("repository", repo["id"], include_hidden=True)
            ]
            repo_sections.append(
                {
                    "id": repo["id"],
                    "name": repo["name"],
                    "sensitivity": repo.get("sensitivity"),
                    "files": files,
                }
            )
        independent_files = [
            _sanitize_attachment(a)
            for a in db.list_attachments("classroom", classroom_id, include_hidden=True)
        ]
        return {
            "classroom_id": classroom_id,
            "repositories": repo_sections,
            "independent_files": independent_files,
        }

    @application.post("/api/materials/generate")
    async def generate_course_material(
        classroom_id: str = Form(...),
        material_type: str = Form(...),
        provider_id: Optional[str] = Form(default=None),
        model_id: Optional[str] = Form(default=None),
        instructions: str = Form(default=""),
        title: str = Form(default=""),
        max_questions: Optional[int] = Form(default=None),
        max_marks: Optional[float] = Form(default=None),
        source_refs_json: str = Form(default="[]"),
        extra_files: Optional[List[UploadFile]] = File(default=None),
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        cr, _mem = _require_classroom_member(classroom_id, user, require_manager=True)
        if material_type not in ("assignment", "quiz", "flashcards", "revision_notes"):
            raise HTTPException(status_code=400, detail="Unsupported material_type.")

        try:
            raw_refs = json.loads(source_refs_json or "[]")
            if not isinstance(raw_refs, list):
                raw_refs = []
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid source_refs_json format.")

        linked_repo_ids = {r["id"] for r in db.list_classroom_repositories(classroom_id)}
        source_items: List[Tuple[str, str]] = []
        source_files_meta: List[Dict[str, Any]] = []

        for ref in raw_refs:
            if not isinstance(ref, dict):
                continue
            s_type = ref.get("scope_type")
            s_id = ref.get("scope_id")
            att_id = ref.get("attachment_id")
            if not att_id:
                continue
            att = db.get_attachment(att_id)
            if not att or not Path(att["stored_path"]).exists():
                continue
            if s_type == "classroom" and s_id == classroom_id and att["scope_type"] == "classroom" and att["scope_id"] == classroom_id:
                await scoped_rag_pool.ingest_attachment("classroom", classroom_id, att)
                source_items.append((att["original_filename"], att["stored_path"]))
                source_files_meta.append(
                    {
                        "scope_type": "classroom",
                        "scope_id": classroom_id,
                        "attachment_id": att["id"],
                        "filename": att["original_filename"],
                    }
                )
            elif s_type == "repository" and s_id in linked_repo_ids and att["scope_type"] == "repository" and att["scope_id"] == s_id:
                await scoped_rag_pool.ingest_attachment("repository", s_id, att)
                source_items.append((att["original_filename"], att["stored_path"]))
                source_files_meta.append(
                    {
                        "scope_type": "repository",
                        "scope_id": s_id,
                        "attachment_id": att["id"],
                        "filename": att["original_filename"],
                    }
                )

        temp_extra_paths: List[Path] = []
        if extra_files:
            temp_dir = db.materials_dir / "_tmp_drafts" / uuid.uuid4().hex[:12]
            temp_dir.mkdir(parents=True, exist_ok=True)
            for up in extra_files:
                if not up or not up.filename:
                    continue
                raw_name = Path(up.filename).name
                ext = Path(raw_name).suffix.lower()
                if ext not in (DocumentLoader.IMAGE_EXTENSIONS | DocumentLoader.DOC_EXTENSIONS):
                    continue
                data_bytes = await up.read()
                if not data_bytes:
                    continue
                tmp_path = temp_dir / raw_name
                tmp_path.write_bytes(data_bytes)
                temp_extra_paths.append(tmp_path)
                source_items.append((f"Teacher Draft: {raw_name}", str(tmp_path)))
                source_files_meta.append(
                    {
                        "scope_type": "draft_upload",
                        "scope_id": classroom_id,
                        "attachment_id": None,
                        "filename": raw_name,
                    }
                )

        if not source_items:
            raise HTTPException(
                status_code=400,
                detail="Select at least one classroom/repository file or upload a draft reference file.",
            )

        try:
            gen_res = await material_generator.generate(
                classroom_name=cr["name"],
                material_type=material_type,
                source_items=source_items,
                provider_id=provider_id or None,
                model_id=model_id or None,
                instructions=instructions,
                title=title,
                max_questions=max_questions,
                max_marks=max_marks,
            )
        except MaterialGenerationError as mge:
            db.create_material_generation_log(
                classroom_id=classroom_id,
                user_id=user["id"],
                material_type=material_type,
                title=title or f"Failed {material_type}",
                provider_id=provider_id,
                model_id=model_id,
                prompt_instructions=instructions,
                source_files=source_files_meta,
                status="failed",
                error_message=str(mge),
            )
            raise HTTPException(status_code=mge.status_code, detail=str(mge))
        except Exception as exc:
            db.create_material_generation_log(
                classroom_id=classroom_id,
                user_id=user["id"],
                material_type=material_type,
                title=title or f"Failed {material_type}",
                provider_id=provider_id,
                model_id=model_id,
                prompt_instructions=instructions,
                source_files=source_files_meta,
                status="failed",
                error_message=str(exc),
            )
            raise HTTPException(status_code=500, detail=f"Generation failed: {exc}")
        finally:
            for tp in temp_extra_paths:
                try:
                    tp.unlink(missing_ok=True)
                except Exception:
                    pass
            if temp_extra_paths:
                try:
                    temp_extra_paths[0].parent.rmdir()
                except Exception:
                    pass

        mat_id = str(uuid.uuid4())
        stored_path_str: Optional[str] = None
        original_filename: Optional[str] = None
        content_type: Optional[str] = None

        if material_type in ("assignment", "revision_notes"):
            mat_dir = db.materials_dir / classroom_id
            mat_dir.mkdir(parents=True, exist_ok=True)
            md_path = (mat_dir / f"{mat_id}.md").resolve()
            md_path.write_text(gen_res["markdown_content"] or "", encoding="utf-8")
            stored_path_str = str(md_path)
            safe_slug = re.sub(r"[^A-Za-z0-9._-]", "_", gen_res["title"]).strip("._") or material_type
            original_filename = f"{safe_slug}.md"
            content_type = "text/markdown"
        else:
            content_type = "application/json"

        mat = db.create_course_material(
            material_id=mat_id,
            classroom_id=classroom_id,
            creator_id=user["id"],
            title=gen_res["title"],
            material_type=material_type,
            source_origin="generated",
            visibility="hidden",
            stored_path=stored_path_str,
            original_filename=original_filename,
            content_type=content_type,
            content_json=gen_res["content_json"],
            max_marks=max_marks if material_type == "assignment" else None,
            provider_id=gen_res["provider_id"],
            model_id=gen_res["model_id"],
            prompt_instructions=instructions,
            source_files=source_files_meta,
        )
        await scoped_rag_pool.ingest_material(classroom_id, mat)
        mat = db.get_course_material(mat["id"]) or mat

        db.create_material_generation_log(
            classroom_id=classroom_id,
            user_id=user["id"],
            material_id=mat["id"],
            material_type=material_type,
            title=mat["title"],
            provider_id=gen_res["provider_id"],
            model_id=gen_res["model_id"],
            prompt_instructions=instructions,
            source_files=source_files_meta,
            status="completed",
        )
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="course_material_generated",
            target_type="course_material",
            target_id=mat["id"],
            details={"classroom_id": classroom_id, "material_type": material_type, "title": mat["title"]},
        )

        out = _sanitize_material_for_user(mat, is_manager=True)
        out["markdown_content"] = _read_material_markdown(mat)
        return out

    @application.get("/api/materials/logs")
    async def list_material_generation_logs(
        classroom_id: Optional[str] = Query(default=None),
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        return db.list_material_generation_logs(user["id"], classroom_id=classroom_id)

    @application.get("/api/classrooms/{classroom_id}/materials")
    async def list_classroom_materials_endpoint(classroom_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        _cr, mem = _require_classroom_member(classroom_id, user)
        is_manager = mem["member_role"] in ("owner", "moderator")
        rows = db.list_classroom_materials(classroom_id, include_hidden=is_manager)
        return [
            _sanitize_material_for_user(m, is_manager=is_manager, student_id=None if is_manager else user["id"])
            for m in rows
        ]

    @application.post("/api/classrooms/{classroom_id}/materials/upload")
    async def upload_classroom_material(
        classroom_id: str,
        material_type: str = Form(...),
        title: str = Form(default=""),
        visibility: str = Form(default="visible"),
        max_marks: Optional[float] = Form(default=None),
        file: UploadFile = File(...),
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_classroom_member(classroom_id, user, require_manager=True)
        if material_type not in ("assignment", "revision_notes"):
            raise HTTPException(
                status_code=400,
                detail="Only Assignments and Revision Notes can be uploaded directly.",
            )
        if visibility not in ("visible", "hidden"):
            raise HTTPException(status_code=400, detail="Visibility must be 'visible' or 'hidden'.")

        raw_name = Path(file.filename or "material.bin").name
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name).strip("._") or "material"
        ext = Path(raw_name).suffix.lower()
        allowed_exts = DocumentLoader.IMAGE_EXTENSIONS | DocumentLoader.DOC_EXTENSIONS
        if ext not in allowed_exts:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type '{ext or '(none)'}'.",
            )
        data_bytes = await file.read()
        if not data_bytes:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        if len(data_bytes) > MAX_UPLOAD_SIZE_BYTES:
            raise HTTPException(status_code=413, detail="Uploaded file exceeds size limit.")

        mat_id = str(uuid.uuid4())
        mat_dir = db.materials_dir / classroom_id
        mat_dir.mkdir(parents=True, exist_ok=True)
        dest_path = (mat_dir / f"{mat_id}_{safe_name}").resolve()
        dest_path.write_bytes(data_bytes)

        resolved_title = (title or "").strip() or Path(raw_name).stem
        mat = db.create_course_material(
            material_id=mat_id,
            classroom_id=classroom_id,
            creator_id=user["id"],
            title=resolved_title,
            material_type=material_type,
            source_origin="uploaded",
            visibility=visibility,
            stored_path=str(dest_path),
            original_filename=raw_name,
            content_type=file.content_type,
            max_marks=max_marks if material_type == "assignment" else None,
        )
        await scoped_rag_pool.ingest_material(classroom_id, mat)
        mat = db.get_course_material(mat["id"]) or mat
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="course_material_uploaded",
            target_type="course_material",
            target_id=mat["id"],
            details={"classroom_id": classroom_id, "material_type": material_type, "filename": raw_name},
        )
        return _sanitize_material_for_user(mat, is_manager=True)

    @application.get("/api/materials/{material_id}")
    async def get_course_material_detail(material_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        mat = db.get_course_material(material_id)
        if not mat:
            raise HTTPException(status_code=404, detail="Course material not found.")
        _cr, mem = _require_classroom_member(mat["classroom_id"], user)
        is_manager = mem["member_role"] in ("owner", "moderator")
        if not is_manager and mat.get("visibility") != "visible":
            raise HTTPException(status_code=403, detail="This course material is currently hidden.")

        out = _sanitize_material_for_user(mat, is_manager=is_manager, student_id=None if is_manager else user["id"])
        out["markdown_content"] = _read_material_markdown(mat)
        if is_manager:
            if mat["material_type"] == "assignment":
                out["submissions"] = db.list_assignment_submissions(material_id)
                out["submission_count"] = len(out["submissions"])
            elif mat["material_type"] == "quiz":
                out["attempts"] = db.list_quiz_attempts(material_id)
                out["response_count"] = len(out["attempts"])
        return out

    @application.patch("/api/materials/{material_id}")
    async def update_course_material_endpoint(
        material_id: str,
        req: MaterialUpdateRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        mat = db.get_course_material(material_id)
        if not mat:
            raise HTTPException(status_code=404, detail="Course material not found.")
        _require_classroom_member(mat["classroom_id"], user, require_manager=True)

        next_content_json = _UNSET
        if req.content_json is not None:
            try:
                if mat["material_type"] == "quiz":
                    next_content_json = normalize_quiz_content(req.content_json)
                elif mat["material_type"] == "flashcards":
                    next_content_json = normalize_flashcards_content(req.content_json)
                else:
                    next_content_json = req.content_json
            except ValueError as ve:
                raise HTTPException(status_code=400, detail=str(ve))

        if req.markdown_content is not None and mat.get("source_origin") == "generated" and mat["material_type"] in ("assignment", "revision_notes"):
            sp = mat.get("stored_path")
            if not sp:
                mat_dir = db.materials_dir / mat["classroom_id"]
                mat_dir.mkdir(parents=True, exist_ok=True)
                sp = str((mat_dir / f"{material_id}.md").resolve())
            Path(sp).write_text(req.markdown_content, encoding="utf-8")

        max_marks_val: Any = _UNSET
        if req.clear_max_marks:
            max_marks_val = None
        elif req.max_marks is not None:
            max_marks_val = req.max_marks

        try:
            updated = db.update_course_material(
                material_id=material_id,
                title=req.title,
                visibility=req.visibility,
                max_marks=max_marks_val,
                results_released=req.results_released,
                content_json=next_content_json,
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        if not updated:
            raise HTTPException(status_code=404, detail="Course material not found.")

        if req.markdown_content is not None or req.content_json is not None or req.title is not None:
            old_doc_id = updated.get("rag_doc_id")
            if old_doc_id:
                db.set_course_material_rag_doc_id(material_id, None)
                scoped_rag_pool.remove_doc_if_unreferenced("classroom", updated["classroom_id"], old_doc_id)
            await scoped_rag_pool.ingest_material(updated["classroom_id"], updated)
            updated = db.get_course_material(material_id) or updated

        out = _sanitize_material_for_user(updated, is_manager=True)
        out["markdown_content"] = _read_material_markdown(updated)
        return out

    @application.delete("/api/materials/{material_id}")
    async def delete_course_material_endpoint(material_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        mat = db.get_course_material(material_id)
        if not mat:
            raise HTTPException(status_code=404, detail="Course material not found.")
        _require_classroom_member(mat["classroom_id"], user, require_manager=True)
        rag_doc_id = mat.get("rag_doc_id")
        deleted = db.delete_course_material(material_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Course material not found.")
        scoped_rag_pool.remove_doc_if_unreferenced("classroom", mat["classroom_id"], rag_doc_id)
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="course_material_deleted",
            target_type="course_material",
            target_id=material_id,
            details={"classroom_id": mat["classroom_id"], "title": mat["title"]},
        )
        return {"deleted": True}

    @application.get("/api/materials/{material_id}/download")
    async def download_course_material(material_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        mat = db.get_course_material(material_id)
        if not mat:
            raise HTTPException(status_code=404, detail="Course material not found.")
        _cr, mem = _require_classroom_member(mat["classroom_id"], user)
        is_manager = mem["member_role"] in ("owner", "moderator")
        if not is_manager and mat.get("visibility") != "visible":
            raise HTTPException(status_code=403, detail="This course material is currently hidden.")

        if mat["material_type"] in ("quiz", "flashcards"):
            raise HTTPException(status_code=400, detail="Quizzes and flash cards cannot be downloaded.")

        safe_stem = re.sub(r"[^A-Za-z0-9._-]", "_", mat.get("title") or "material").strip("._") or "material"
        if mat.get("source_origin") == "generated":
            md_text = _read_material_markdown(mat) or ""
            pdf_bytes = render_markdown_to_pdf(md_text, title=mat.get("title") or "")
            return Response(
                content=pdf_bytes,
                media_type="application/pdf",
                headers={"Content-Disposition": f'attachment; filename="{safe_stem}.pdf"'},
            )

        sp = mat.get("stored_path")
        if not sp or not Path(sp).exists():
            raise HTTPException(status_code=404, detail="Material file is no longer available on server.")
        return FileResponse(
            sp,
            media_type=mat.get("content_type") or "application/octet-stream",
            filename=mat.get("original_filename") or Path(sp).name,
        )

    @application.post("/api/materials/{material_id}/submissions")
    async def submit_assignment_file(
        material_id: str,
        file: UploadFile = File(...),
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        mat = db.get_course_material(material_id)
        if not mat or mat["material_type"] != "assignment":
            raise HTTPException(status_code=404, detail="Assignment not found.")
        _cr, mem = _require_classroom_member(mat["classroom_id"], user)
        is_manager = mem["member_role"] in ("owner", "moderator")
        if not is_manager and mat.get("visibility") != "visible":
            raise HTTPException(status_code=403, detail="Assignment is not currently visible.")

        raw_name = Path(file.filename or "submission.bin").name
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name).strip("._") or "submission"
        data_bytes = await file.read()
        if not data_bytes:
            raise HTTPException(status_code=400, detail="Submitted file is empty.")
        if len(data_bytes) > MAX_UPLOAD_SIZE_BYTES:
            raise HTTPException(status_code=413, detail="Submission exceeds file size limit.")

        sub_dir = db.submissions_dir / material_id
        sub_dir.mkdir(parents=True, exist_ok=True)
        dest_path = (sub_dir / f"{user['id']}_{uuid.uuid4().hex[:8]}_{safe_name}").resolve()
        dest_path.write_bytes(data_bytes)

        sub = db.upsert_assignment_submission(
            material_id=material_id,
            classroom_id=mat["classroom_id"],
            student_id=user["id"],
            original_filename=raw_name,
            stored_path=str(dest_path),
            content_type=file.content_type,
            size_bytes=len(data_bytes),
        )
        return sub

    @application.get("/api/materials/{material_id}/submissions")
    async def list_assignment_submissions_endpoint(material_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        mat = db.get_course_material(material_id)
        if not mat or mat["material_type"] != "assignment":
            raise HTTPException(status_code=404, detail="Assignment not found.")
        _cr, mem = _require_classroom_member(mat["classroom_id"], user)
        is_manager = mem["member_role"] in ("owner", "moderator")
        if is_manager:
            return db.list_assignment_submissions(material_id)
        sub = db.get_student_assignment_submission(material_id, user["id"])
        return [sub] if sub else []

    @application.get("/api/materials/{material_id}/submissions/{submission_id}/download")
    async def download_assignment_submission(
        material_id: str,
        submission_id: str,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        mat = db.get_course_material(material_id)
        if not mat or mat["material_type"] != "assignment":
            raise HTTPException(status_code=404, detail="Assignment not found.")
        _cr, mem = _require_classroom_member(mat["classroom_id"], user)
        is_manager = mem["member_role"] in ("owner", "moderator")
        sub = db.get_assignment_submission(submission_id)
        if not sub or sub["material_id"] != material_id:
            raise HTTPException(status_code=404, detail="Submission not found.")
        if not is_manager and sub["student_id"] != user["id"]:
            raise HTTPException(status_code=403, detail="Access denied.")
        sp = sub.get("stored_path")
        if not sp or not Path(sp).exists():
            raise HTTPException(status_code=404, detail="Submitted file is no longer available.")
        return FileResponse(
            sp,
            media_type=sub.get("content_type") or "application/octet-stream",
            filename=sub["original_filename"],
        )

    @application.patch("/api/materials/{material_id}/submissions/{submission_id}/grade")
    async def grade_assignment_submission_endpoint(
        material_id: str,
        submission_id: str,
        req: AssignmentGradeRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        mat = db.get_course_material(material_id)
        if not mat or mat["material_type"] != "assignment":
            raise HTTPException(status_code=404, detail="Assignment not found.")
        _require_classroom_member(mat["classroom_id"], user, require_manager=True)
        sub = db.get_assignment_submission(submission_id)
        if not sub or sub["material_id"] != material_id:
            raise HTTPException(status_code=404, detail="Submission not found.")
        max_m_arg = _UNSET if mat.get("max_marks") is not None else req.max_marks_override
        updated = db.grade_assignment_submission(
            submission_id=submission_id,
            score=req.score,
            graded_by=user["id"],
            max_marks_override=max_m_arg,
            feedback=req.feedback,
        )
        return updated

    @application.post("/api/materials/{material_id}/quiz/submit")
    async def submit_quiz_attempt(
        material_id: str,
        req: QuizSubmitRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        mat = db.get_course_material(material_id)
        if not mat or mat["material_type"] != "quiz":
            raise HTTPException(status_code=404, detail="Quiz not found.")
        _cr, mem = _require_classroom_member(mat["classroom_id"], user)
        is_manager = mem["member_role"] in ("owner", "moderator")
        if not is_manager and mat.get("visibility") != "visible":
            raise HTTPException(status_code=403, detail="Quiz is not currently visible.")

        existing = db.get_student_quiz_attempt(material_id, user["id"])
        if existing:
            raise HTTPException(status_code=409, detail="You have already submitted an attempt for this quiz.")

        content = mat.get("content") or {}
        questions = content.get("questions") or []
        auto_score = 0.0
        max_score = float(len(questions))
        clean_answers: Dict[str, int] = {}
        for idx, q in enumerate(questions):
            qid = str(q.get("id") or f"q{idx + 1}")
            if qid in req.answers:
                try:
                    sel = int(req.answers[qid])
                except Exception:
                    continue
                clean_answers[qid] = sel
                if sel == int(q.get("correct_index", -1)):
                    auto_score += 1.0

        attempt = db.create_quiz_attempt(
            material_id=material_id,
            classroom_id=mat["classroom_id"],
            student_id=user["id"],
            answers=clean_answers,
            auto_score=auto_score,
            max_score=max_score,
        )
        released = bool(mat.get("results_released"))
        resp: Dict[str, Any] = {
            "submitted": True,
            "attempt_id": attempt["id"],
            "submitted_at": attempt["submitted_at"],
            "results_released": released,
        }
        if released or is_manager:
            resp["score"] = attempt["effective_score"]
            resp["max_score"] = attempt["max_score"]
        return resp

    @application.get("/api/materials/{material_id}/quiz/attempts")
    async def list_quiz_attempts_endpoint(material_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        mat = db.get_course_material(material_id)
        if not mat or mat["material_type"] != "quiz":
            raise HTTPException(status_code=404, detail="Quiz not found.")
        _require_classroom_member(mat["classroom_id"], user, require_manager=True)
        return db.list_quiz_attempts(material_id)

    @application.patch("/api/materials/{material_id}/quiz/attempts/{attempt_id}/grade")
    async def grade_quiz_attempt_endpoint(
        material_id: str,
        attempt_id: str,
        req: QuizAttemptGradeRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        mat = db.get_course_material(material_id)
        if not mat or mat["material_type"] != "quiz":
            raise HTTPException(status_code=404, detail="Quiz not found.")
        _require_classroom_member(mat["classroom_id"], user, require_manager=True)
        att = db.get_quiz_attempt(attempt_id)
        if not att or att["material_id"] != material_id:
            raise HTTPException(status_code=404, detail="Quiz attempt not found.")
        ov_val: Any = _UNSET if req.override_score is None else float(req.override_score)
        updated = db.grade_quiz_attempt(
            attempt_id=attempt_id,
            graded_by=user["id"],
            override_score=ov_val,
            question_overrides=req.question_overrides,
        )
        return updated

    @application.patch("/api/materials/{material_id}/quiz/release")
    async def release_quiz_results(
        material_id: str,
        req: QuizReleaseRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        mat = db.get_course_material(material_id)
        if not mat or mat["material_type"] != "quiz":
            raise HTTPException(status_code=404, detail="Quiz not found.")
        _require_classroom_member(mat["classroom_id"], user, require_manager=True)
        updated = db.update_course_material(material_id, results_released=req.results_released)
        return _sanitize_material_for_user(updated, is_manager=True)  # type: ignore[arg-type]

    # --- Repositories (Shared Resource Collections) ---

    @application.get("/api/repositories")
    async def list_my_repositories(user: Dict[str, Any] = Depends(get_current_user)):
        return db.list_user_repositories(user["id"])

    @application.post("/api/repositories")
    async def create_repository(req: RepositoryCreateRequest, user: Dict[str, Any] = Depends(get_current_user)):
        is_org_repo = int(user["access_level"]) <= ACCESS_LEVEL_LEAD
        repo = db.create_repository(
            owner_id=user["id"],
            name=req.name,
            description=req.description or "",
            sensitivity=req.sensitivity,
            is_org_repo=is_org_repo,
        )
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="repository_created",
            target_type="repository",
            target_id=repo["id"],
            details={"name": repo["name"], "sensitivity": repo["sensitivity"], "is_org_repo": is_org_repo},
        )
        return {**repo, "permission": "owner"}

    @application.get("/api/repositories/{repo_id}")
    async def get_repository_detail(repo_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        repo, perm = _require_repository_access(repo_id, user, min_permission="view")
        include_hidden = perm in ("owner", "edit")
        resources = [
            _sanitize_attachment(a)
            for a in db.list_attachments("repository", repo_id, include_hidden=include_hidden)
        ]
        permissions = db.list_repository_permissions(repo_id) if perm == "owner" else []
        return {
            "repository": repo,
            "permission": perm,
            "resources": resources,
            "permissions": permissions,
        }

    @application.patch("/api/repositories/{repo_id}")
    async def update_repository(
        repo_id: str,
        req: RepositoryUpdateRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_repository_access(repo_id, user, min_permission="owner")
        updated = db.update_repository(repo_id, name=req.name, description=req.description, sensitivity=req.sensitivity)
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="repository_updated",
            target_type="repository",
            target_id=repo_id,
            details={"name": updated["name"] if updated else None, "sensitivity": updated["sensitivity"] if updated else None},
        )
        return updated

    @application.delete("/api/repositories/{repo_id}")
    async def delete_repository(repo_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        repo = db.get_repository(repo_id)
        if not repo:
            raise HTTPException(status_code=404, detail="Repository not found.")
        perm = db.get_repository_permission(repo_id, user["id"])
        if perm != "owner" and int(user["access_level"]) != ACCESS_LEVEL_ADMIN:
            raise HTTPException(status_code=403, detail="Only the repository owner or an Admin can delete this repository.")
        scoped_rag_pool.release("repository", repo_id)
        db.delete_repository(repo_id)
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="repository_deleted",
            target_type="repository",
            target_id=repo_id,
            details={"name": repo["name"]},
        )
        return {"deleted": True}

    @application.post("/api/repositories/{repo_id}/permissions")
    async def grant_repository_permission(
        repo_id: str,
        req: RepositoryPermissionRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_repository_access(repo_id, user, min_permission="owner")
        target = db.get_user_by_email(req.email)
        if not target or target["status"] == "deleted" or int(target["access_level"]) == ACCESS_LEVEL_ROOT:
            raise HTTPException(status_code=404, detail="Target user not found.")
        try:
            perm_row = db.set_repository_permission(repo_id, target["id"], req.permission)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="repository_permission_updated",
            target_type="repository",
            target_id=repo_id,
            details={"target_email": target["email"], "permission": req.permission},
        )
        return perm_row

    @application.delete("/api/repositories/{repo_id}/permissions/{target_user_id}")
    async def revoke_repository_permission(
        repo_id: str,
        target_user_id: str,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_repository_access(repo_id, user, min_permission="owner")
        removed = db.remove_repository_permission(repo_id, target_user_id)
        if not removed:
            raise HTTPException(status_code=400, detail="Cannot remove owner or permission not found.")
        return {"removed": True}

    @application.get("/api/repositories/{repo_id}/attachments")
    async def list_repository_attachments(repo_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        _repo, perm = _require_repository_access(repo_id, user, min_permission="view")
        rows = db.list_attachments("repository", repo_id, include_hidden=(perm in ("owner", "edit")))
        return [_sanitize_attachment(r) for r in rows]

    @application.post("/api/repositories/{repo_id}/attachments")
    async def upload_repository_attachment(
        repo_id: str,
        file: UploadFile = File(...),
        visibility: str = Form(default="visible"),
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_repository_access(repo_id, user, min_permission="edit")
        clean_vis = visibility if visibility in ("visible", "hidden") else "visible"
        stored_path, original_name, size_bytes, is_image = await _save_upload_file(
            file, scope_type="repository", scope_id=repo_id
        )
        att = db.create_attachment(
            owner_id=user["id"],
            scope_type="repository",
            scope_id=repo_id,
            original_filename=original_name,
            stored_path=str(stored_path),
            content_type=file.content_type,
            size_bytes=size_bytes,
            is_image=is_image,
            rag_indexed=False,
            visibility=clean_vis,
        )
        try:
            report = await scoped_rag_pool.ingest_attachment("repository", repo_id, att)
            if report:
                att = db.get_attachment(att["id"]) or att
        except Exception:
            pass
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="repository_resource_uploaded",
            target_type="attachment",
            target_id=att["id"],
            details={"repository_id": repo_id, "filename": original_name, "visibility": clean_vis},
        )
        return {"attachment": _sanitize_attachment(att)}

    @application.patch("/api/repositories/{repo_id}/attachments/{attachment_id}")
    async def update_repository_attachment_visibility(
        repo_id: str,
        attachment_id: str,
        req: AttachmentVisibilityRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_repository_access(repo_id, user, min_permission="edit")
        att = db.get_attachment(attachment_id)
        if not att or att["scope_type"] != "repository" or att["scope_id"] != repo_id:
            raise HTTPException(status_code=404, detail="Repository resource not found.")
        try:
            updated = db.update_attachment_visibility(attachment_id, req.visibility)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        return _sanitize_attachment(updated)  # type: ignore[arg-type]

    @application.delete("/api/repositories/{repo_id}/attachments/{attachment_id}")
    async def delete_repository_attachment(
        repo_id: str,
        attachment_id: str,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_repository_access(repo_id, user, min_permission="edit")
        att = db.get_attachment(attachment_id)
        if not att or att["scope_type"] != "repository" or att["scope_id"] != repo_id:
            raise HTTPException(status_code=404, detail="Repository resource not found.")
        rag_doc_id = att.get("rag_doc_id")
        deleted = db.delete_attachment(attachment_id, owner_id=None)
        if not deleted:
            raise HTTPException(status_code=404, detail="Repository resource not found.")
        scoped_rag_pool.remove_doc_if_unreferenced("repository", repo_id, rag_doc_id)
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="repository_resource_deleted",
            target_type="attachment",
            target_id=attachment_id,
            details={"repository_id": repo_id},
        )
        return {"deleted": True}

    # --- Persistent Chats & Per-Chat Streaming ---

    @application.get("/api/chats")
    async def list_chats(user: Dict[str, Any] = Depends(get_current_user)):
        return db.list_chats(user["id"])

    @application.post("/api/chats")
    async def create_chat(req: ChatCreateRequest, user: Dict[str, Any] = Depends(get_current_user)):
        if req.classroom_id:
            _require_classroom_member(req.classroom_id, user)
        requested_title = (req.title or "").strip() or "New Conversation"
        if (
            req.check_duplicate
            and req.resolve_duplicate != "auto"
            and db.find_duplicate_chat_title(user["id"], requested_title)
        ):
            suggested = db.resolve_unique_chat_title(user["id"], requested_title)
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "DUPLICATE_CHAT_TITLE",
                    "suggested_title": suggested,
                    "detail": f"A chat named '{requested_title}' already exists.",
                },
            )
        resolved_pid = (req.provider_id or "").strip()
        if not resolved_pid:
            resolved_pid = (await provider_manager.resolve_default_provider_id()) or ""
        try:
            chat = db.create_chat(
                owner_id=user["id"],
                title=requested_title,
                mode="classroom" if req.classroom_id else req.mode,
                workspace_id=None if req.classroom_id else req.workspace_id,
                classroom_id=req.classroom_id,
                provider_id=resolved_pid,
                model_override=req.model_override,
                auto_deduplicate=True,
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="chat_created",
            target_type="chat",
            target_id=chat["id"],
            details={
                "mode": chat["mode"],
                "workspace_id": chat["workspace_id"],
                "classroom_id": chat.get("classroom_id"),
            },
        )
        return chat

    @application.get("/api/chats/{chat_id}")
    async def get_chat_detail(chat_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        chat = _require_owned_chat(chat_id, user)
        messages = db.list_active_messages(chat_id)
        return {**chat, "messages": messages}

    @application.patch("/api/chats/{chat_id}")
    async def update_chat(
        chat_id: str,
        req: ChatUpdateRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        chat = _require_owned_chat(chat_id, user)
        if req.mode is not None and req.mode != chat["mode"]:
            raise HTTPException(status_code=400, detail="Chat mode is immutable after creation.")
        if req.title is not None:
            clean_req_title = req.title.strip()
            if (
                clean_req_title
                and clean_req_title.lower() != (chat.get("title") or "").strip().lower()
                and req.resolve_duplicate != "auto"
                and db.find_duplicate_chat_title(user["id"], clean_req_title, exclude_chat_id=chat_id)
            ):
                suggested = db.resolve_unique_chat_title(user["id"], clean_req_title, exclude_chat_id=chat_id)
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "DUPLICATE_CHAT_TITLE",
                        "suggested_title": suggested,
                        "detail": f"A chat named '{clean_req_title}' already exists.",
                    },
                )
        ws_val = None if req.clear_workspace else (req.workspace_id if req.workspace_id is not None else _UNSET)
        override_val = None if req.clear_model_override else (req.model_override if req.model_override is not None else _UNSET)
        try:
            updated = db.update_chat(
                chat_id=chat_id,
                owner_id=user["id"],
                title=req.title if req.title is not None else _UNSET,
                mode=_UNSET,
                workspace_id=ws_val,
                provider_id=req.provider_id if req.provider_id is not None else _UNSET,
                model_override=override_val,
                auto_deduplicate=bool(req.resolve_duplicate == "auto"),
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        if not updated:
            raise HTTPException(status_code=404, detail="Chat not found.")

        if chat_id in chat_pool._pool:
            orch = chat_pool._pool[chat_id]
            if req.title:
                orch.session_state.title = updated["title"]

        return updated

    @application.patch("/api/chats/{chat_id}/branches/select")
    async def select_chat_branch(
        chat_id: str,
        req: SelectBranchRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_owned_chat(chat_id, user)
        try:
            messages = db.select_branch(chat_id, user["id"], req.message_id)
        except ValueError as ve:
            raise HTTPException(status_code=404, detail=str(ve))
        chat_pool.sync_active_branch(chat_id)
        updated_chat = db.get_chat(chat_id)
        return {**updated_chat, "messages": messages}

    @application.delete("/api/chats/{chat_id}/messages/{message_id}")
    async def delete_chat_message_branch(
        chat_id: str,
        message_id: str,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_owned_chat(chat_id, user)
        try:
            result = db.delete_message_subtree(chat_id, user["id"], message_id)
        except ValueError as ve:
            raise HTTPException(status_code=404, detail=str(ve))
        chat_pool.sync_active_branch(chat_id)
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="message_branch_deleted",
            target_type="chat",
            target_id=chat_id,
            details={"message_id": message_id, "deleted_count": result["deleted_count"]},
        )
        return result

    @application.post("/api/chats/{chat_id}/fork")
    async def fork_chat_at_message(
        chat_id: str,
        req: ForkChatRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_owned_chat(chat_id, user)
        try:
            forked = db.fork_chat(chat_id, user["id"], req.message_id)
        except ValueError as ve:
            raise HTTPException(status_code=404, detail=str(ve))
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="chat_forked",
            target_type="chat",
            target_id=forked["id"],
            details={"source_chat_id": chat_id, "target_message_id": req.message_id, "title": forked["title"]},
        )
        return forked

    @application.post("/api/chats/{chat_id}/duplicate")
    async def duplicate_chat_endpoint(
        chat_id: str,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_owned_chat(chat_id, user)
        try:
            duplicated = db.duplicate_chat(chat_id, user["id"])
        except ValueError as ve:
            raise HTTPException(status_code=404, detail=str(ve))
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="chat_duplicated",
            target_type="chat",
            target_id=duplicated["id"],
            details={"source_chat_id": chat_id, "title": duplicated["title"]},
        )
        return duplicated

    @application.get("/api/chats/{chat_id}/repositories")
    async def list_chat_linked_repositories(chat_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        _require_owned_chat(chat_id, user)
        return db.list_chat_repositories(chat_id)

    @application.post("/api/chats/{chat_id}/repositories")
    async def link_repository_to_chat(
        chat_id: str,
        req: LinkRepositoryRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_owned_chat(chat_id, user)
        repo, _perm = _require_repository_access(req.repository_id, user, min_permission="view")
        link = db.link_repository_to_chat(chat_id, req.repository_id, user["id"])
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="chat_repository_linked",
            target_type="chat",
            target_id=chat_id,
            details={"repository_id": req.repository_id, "repo_name": repo["name"]},
        )
        return link

    @application.delete("/api/chats/{chat_id}/repositories/{repo_id}")
    async def unlink_repository_from_chat(
        chat_id: str,
        repo_id: str,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_owned_chat(chat_id, user)
        db.unlink_repository_from_chat(chat_id, repo_id)
        return {"unlinked": True}

    @application.delete("/api/chats/{chat_id}")
    async def delete_chat(chat_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        _require_owned_chat(chat_id, user)
        chat_pool.release(chat_id)
        deleted = db.delete_chat(chat_id=chat_id, owner_id=user["id"])
        if not deleted:
            raise HTTPException(status_code=404, detail="Chat not found.")
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="chat_deleted",
            target_type="chat",
            target_id=chat_id,
        )
        return {"deleted": True}

    @application.get("/api/chats/{chat_id}/attachments")
    async def list_chat_attachments(chat_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        _require_owned_chat(chat_id, user)
        rows = db.list_attachments(scope_type="chat", scope_id=chat_id)
        return [_sanitize_attachment(r) for r in rows]

    @application.get("/api/chats/{chat_id}/available-files")
    async def list_chat_available_files(chat_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        chat = _require_owned_chat(chat_id, user)
        chat_files = [_sanitize_attachment(r) for r in db.list_attachments(scope_type="chat", scope_id=chat_id)]
        classroom_id = chat.get("classroom_id")
        if not classroom_id:
            return {
                "is_classroom": False,
                "materials": [],
                "repositories": [],
                "independent_files": [],
                "chat_files": chat_files,
            }

        mem = db.get_classroom_membership(classroom_id, user["id"])
        is_cr_manager = bool(mem and mem["member_role"] in ("owner", "moderator"))
        raw_mats = db.list_classroom_materials(classroom_id, include_hidden=is_cr_manager) if mem else []
        materials = [
            {
                "id": m["id"],
                "title": m["title"],
                "material_type": m["material_type"],
                "source_origin": m.get("source_origin", "generated"),
                "visibility": m.get("visibility", "hidden"),
                "rag_indexed": bool(m.get("rag_indexed")),
                "created_at": m["created_at"],
            }
            for m in raw_mats
        ]

        linked_repos: Dict[str, Dict[str, Any]] = {}
        for r in db.list_classroom_repositories(classroom_id):
            linked_repos[r["id"]] = r
        for r in db.list_chat_repositories(chat_id):
            linked_repos[r["id"]] = r

        repo_sections: List[Dict[str, Any]] = []
        for rid, r in linked_repos.items():
            perm = db.get_repository_permission(rid, user["id"])
            if not perm and not mem:
                continue
            inc_hidden = perm in ("owner", "edit")
            r_files = [
                _sanitize_attachment(a)
                for a in db.list_attachments("repository", rid, include_hidden=inc_hidden)
            ]
            repo_sections.append(
                {
                    "id": rid,
                    "name": r["name"],
                    "files": r_files,
                }
            )

        independent_files = (
            [
                _sanitize_attachment(a)
                for a in db.list_attachments("classroom", classroom_id, include_hidden=is_cr_manager)
            ]
            if mem
            else []
        )
        return {
            "is_classroom": True,
            "classroom_id": classroom_id,
            "materials": materials,
            "repositories": repo_sections,
            "independent_files": independent_files,
            "chat_files": chat_files,
        }

    @application.post("/api/chats/{chat_id}/attachments")
    async def upload_chat_attachment(
        chat_id: str,
        file: UploadFile = File(...),
        ingest_now: bool = Form(default=False),
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        chat = _require_owned_chat(chat_id, user)
        stored_path, original_name, size_bytes, is_image = await _save_upload_file(
            file, scope_type="chat", scope_id=chat_id
        )
        att = db.create_attachment(
            owner_id=user["id"],
            scope_type="chat",
            scope_id=chat_id,
            original_filename=original_name,
            stored_path=str(stored_path),
            content_type=file.content_type,
            size_bytes=size_bytes,
            is_image=is_image,
            rag_indexed=False,
        )
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="chat_file_uploaded",
            target_type="attachment",
            target_id=att["id"],
            details={
                "chat_id": chat_id,
                "filename": original_name,
                "size_bytes": size_bytes,
                "ingest_now": ingest_now,
            },
        )

        ingestion_result: Optional[Dict[str, Any]] = None
        if ingest_now:
            orch = chat_pool.get(chat)
            try:
                report, message = await orch.ingest_file_standalone(str(stored_path))
            except Exception as ex:
                raise HTTPException(status_code=500, detail=f"Uploaded file, but RAG ingestion failed: {ex}")
            if report:
                att = db.mark_attachment_indexed(att["id"]) or att
                ingestion_result = {
                    "indexed": True,
                    "message": message,
                    "doc_id": report.doc_id,
                    "file_name": original_name,
                    "total_tokens": report.total_tokens,
                    "chunk_count": report.chunk_count,
                    "embedding_model": report.embedding_model,
                }
            else:
                ingestion_result = {"indexed": False, "message": message}

        return {"attachment": _sanitize_attachment(att), "ingestion": ingestion_result}

    @application.delete("/api/chats/{chat_id}/attachments/{attachment_id}")
    async def delete_chat_attachment(
        chat_id: str,
        attachment_id: str,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        _require_owned_chat(chat_id, user)
        _resolve_attachment_for_scope(attachment_id, scope_type="chat", scope_id=chat_id, user=user)
        deleted = db.delete_attachment(attachment_id, owner_id=user["id"])
        if not deleted:
            raise HTTPException(status_code=404, detail="Attachment not found.")
        db.log_audit(
            actor_id=user["id"],
            actor_email=user["email"],
            actor_level=int(user["access_level"]),
            action="chat_file_deleted",
            target_type="attachment",
            target_id=attachment_id,
            details={"chat_id": chat_id},
        )
        return {"deleted": True}

    @application.post("/api/chats/{chat_id}/stream")
    async def stream_chat_turn(
        chat_id: str,
        req: ChatStreamRequest,
        request: Request,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        chat = _require_owned_chat(chat_id, user)

        # Resolve branching mode:
        # 1) regenerate_from_user_message_id -> Resend / Regenerate (branch at AI reply)
        # 2) parent_message_id               -> Edit & Resend (branch at User prompt; "__ROOT__" for root)
        # 3) default                         -> Append to active branch tail
        regen_user_msg: Optional[Dict[str, Any]] = None
        branch_parent_id: Any = _UNSET
        is_branch_turn = False
        effective_prompt = req.prompt
        resolved_attachment_ids: List[str] = []
        if req.attachment_ids:
            for aid in req.attachment_ids:
                if aid and aid not in resolved_attachment_ids:
                    resolved_attachment_ids.append(aid)
        if req.attachment_id and req.attachment_id not in resolved_attachment_ids:
            resolved_attachment_ids.append(req.attachment_id)

        if req.regenerate_from_user_message_id:
            target = db.get_message(req.regenerate_from_user_message_id)
            if not target or target["chat_id"] != chat_id or target["role"] != "user":
                raise HTTPException(status_code=404, detail="Target user message not found for resend/regenerate.")
            regen_user_msg = target
            is_branch_turn = True
            effective_prompt = target["content"]
            parent_id = target.get("parent_message_id")
            try:
                ancestors = db.get_ancestor_path(chat_id, parent_id) if parent_id else []
            except ValueError as ve:
                raise HTTPException(status_code=404, detail=str(ve))
            orch = chat_pool.prepare_branch_context(chat, ancestors)
            if not resolved_attachment_ids and isinstance(target.get("metadata"), dict):
                prev_aids = target["metadata"].get("attachment_ids")
                if isinstance(prev_aids, list):
                    for aid in prev_aids:
                        if aid and aid not in resolved_attachment_ids and db.get_attachment(aid):
                            resolved_attachment_ids.append(aid)
                prev_aid = target["metadata"].get("attachment_id")
                if prev_aid and prev_aid not in resolved_attachment_ids and db.get_attachment(prev_aid):
                    resolved_attachment_ids.append(prev_aid)
        elif req.parent_message_id is not None:
            is_branch_turn = True
            branch_parent_id = None if req.parent_message_id == "__ROOT__" else req.parent_message_id
            if branch_parent_id is not None:
                try:
                    ancestors = db.get_ancestor_path(chat_id, branch_parent_id)
                except ValueError as ve:
                    raise HTTPException(status_code=404, detail=str(ve))
            else:
                ancestors = []
            orch = chat_pool.prepare_branch_context(chat, ancestors)
        else:
            orch = chat_pool.get(chat)
            chat_pool.sync_active_branch(chat_id)

        effective_file_paths: List[str] = []
        attached_labels: List[str] = []
        if resolved_attachment_ids:
            for aid in resolved_attachment_ids:
                att = _resolve_attachment_for_scope(
                    aid, scope_type="chat", scope_id=chat_id, user=user
                )
                if att["stored_path"] not in effective_file_paths:
                    effective_file_paths.append(att["stored_path"])
                attached_labels.append(att["original_filename"])
        elif req.attached_file_path:
            if int(user["access_level"]) != ACCESS_LEVEL_ADMIN:
                raise HTTPException(
                    status_code=403,
                    detail="Direct server file paths are restricted to admins. Please upload the file instead.",
                )
            effective_file_paths.append(req.attached_file_path)
            attached_labels.append(Path(req.attached_file_path).name)

        # Persist provider/override changes if provided on this turn (chat mode stays immutable)
        ws_updates: Dict[str, Any] = {}
        if req.provider_id and req.provider_id != chat.get("provider_id"):
            ws_updates["provider_id"] = req.provider_id
        if req.model_override is not None:
            ws_updates["model_override"] = (
                None if req.model_override.lower() in ("auto", "smart", "reset", "") else req.model_override
            )
        if ws_updates:
            chat = db.update_chat(chat_id=chat_id, owner_id=user["id"], **ws_updates) or chat

        await _ensure_chat_configured(
            orch,
            chat,
            provider_id=req.provider_id,
            model_override=req.model_override,
            system_prompt=req.system_prompt,
            learning_mode=chat["mode"],
        )
        extra_rag_contexts = await _collect_shared_rag_for_chat(
            chat=chat,
            user=user,
            query=effective_prompt,
        )

        if req.selected_context_refs:
            classroom_id = chat.get("classroom_id")
            cr_mem = db.get_classroom_membership(classroom_id, user["id"]) if classroom_id else None
            is_cr_manager = bool(cr_mem and cr_mem["member_role"] in ("owner", "moderator"))
            allowed_repo_ids = {r["id"] for r in db.list_chat_repositories(chat_id)}
            if classroom_id and cr_mem:
                allowed_repo_ids.update(r["id"] for r in db.list_classroom_repositories(classroom_id))

            for ref in req.selected_context_refs:
                if not isinstance(ref, dict):
                    continue
                stype = ref.get("source_type")
                item_id = ref.get("id")
                scope_id = ref.get("scope_id")
                if not item_id:
                    continue
                if stype == "material" and classroom_id and cr_mem:
                    mat = db.get_course_material(item_id)
                    if not mat or mat["classroom_id"] != classroom_id:
                        continue
                    if not is_cr_manager and mat.get("visibility") != "visible":
                        continue
                    safe_text = material_to_safe_rag_text(mat)
                    if safe_text.strip():
                        extra_rag_contexts.append(
                            AnnotatedContextObject(
                                type="document_context",
                                source=f"Course Material: {mat['title']}",
                                method="ATTACHED_REF",
                                confidence=1.0,
                                content=safe_text[:12000],
                                metadata={
                                    "material_id": mat["id"],
                                    "file_name": mat["title"],
                                    "material_type": mat["material_type"],
                                },
                            )
                        )
                        attached_labels.append(mat["title"])
                elif stype == "classroom" and classroom_id and cr_mem:
                    att = db.get_attachment(item_id)
                    if not att or att["scope_type"] != "classroom" or att["scope_id"] != classroom_id:
                        continue
                    if not is_cr_manager and att.get("visibility") != "visible":
                        continue
                    p = Path(att["stored_path"])
                    if not p.exists():
                        continue
                    if DocumentLoader.is_image(p):
                        if str(p) not in effective_file_paths:
                            effective_file_paths.append(str(p))
                    else:
                        ctx = await DocumentLoader.load_document_async(p)
                        if (ctx.content or "").strip():
                            extra_rag_contexts.append(
                                AnnotatedContextObject(
                                    type="document_context",
                                    source=att["original_filename"],
                                    method="ATTACHED_REF",
                                    confidence=1.0,
                                    content=ctx.content[:12000],
                                    metadata={"attachment_id": att["id"], "file_name": att["original_filename"]},
                                )
                            )
                    attached_labels.append(att["original_filename"])
                elif stype == "repository" and scope_id and (scope_id in allowed_repo_ids or db.get_repository_permission(scope_id, user["id"])):
                    att = db.get_attachment(item_id)
                    if not att or att["scope_type"] != "repository" or att["scope_id"] != scope_id:
                        continue
                    perm = db.get_repository_permission(scope_id, user["id"])
                    if perm not in ("owner", "edit") and att.get("visibility") != "visible":
                        continue
                    p = Path(att["stored_path"])
                    if not p.exists():
                        continue
                    if DocumentLoader.is_image(p):
                        if str(p) not in effective_file_paths:
                            effective_file_paths.append(str(p))
                    else:
                        ctx = await DocumentLoader.load_document_async(p)
                        if (ctx.content or "").strip():
                            extra_rag_contexts.append(
                                AnnotatedContextObject(
                                    type="document_context",
                                    source=att["original_filename"],
                                    method="ATTACHED_REF",
                                    confidence=1.0,
                                    content=ctx.content[:12000],
                                    metadata={"attachment_id": att["id"], "file_name": att["original_filename"]},
                                )
                            )
                    attached_labels.append(att["original_filename"])

        prev_turn_count = orch.session_state.turn_count

        openai_tools, tool_map, max_tool_rounds = await mcp_manager.get_openai_tools_for_turn(
            mode=chat["mode"],
            db=db,
            allow_web_search=req.enable_web_search,
        )

        async def _exec_mcp_tool(tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
            entry = tool_map.get(tool_name)
            if not entry:
                err_payload = {"ok": False, "error": f"Tool '{tool_name}' is not enabled or available."}
                return {
                    "ok": False,
                    "server_id": "",
                    "tool_name": tool_name,
                    "text": json.dumps(err_payload),
                    "data": err_payload,
                    "is_error": True,
                }
            srv_id, real_name, tool_cfg = entry
            clean_cfg = {k: v for k, v in tool_cfg.items() if k != "_timeout_seconds"}
            timeout_sec = float(tool_cfg.get("_timeout_seconds", 25) or 25)
            constrained_args = mcp_manager.apply_tool_constraints(srv_id, real_name, arguments, clean_cfg)
            res = await mcp_manager.call_tool(srv_id, real_name, constrained_args, timeout=timeout_sec)
            db.log_audit(
                actor_id=user["id"],
                actor_email=user["email"],
                actor_level=int(user["access_level"]),
                action="mcp_tool_called",
                target_type="mcp_server",
                target_id=f"{srv_id}:{real_name}",
                details={
                    "chat_id": chat_id,
                    "tool_name": real_name,
                    "arguments": constrained_args,
                    "ok": bool(res.get("ok")),
                },
            )
            return res

        async def event_generator():
            assistant_chunks: List[str] = []
            thought_chunks: List[str] = []
            final_meta: Optional[Dict[str, Any]] = None
            had_error = False
            cancelled = False

            if await request.is_disconnected():
                chat_pool.sync_active_branch(chat_id)
                return

            async for chunk in orch.process_turn_stream(
                user_input=effective_prompt,
                attached_file_paths=effective_file_paths or None,
                confirm_low_density_ocr=req.confirm_low_density_ocr,
                extra_rag_contexts=extra_rag_contexts,
                available_tools=openai_tools or None,
                tool_executor=_exec_mcp_tool if openai_tools else None,
                max_tool_rounds=max_tool_rounds or 1,
                user_status=user["status"],
            ):
                if await request.is_disconnected():
                    cancelled = True
                    break
                if chunk.event_type == "content_delta":
                    assistant_chunks.append(chunk.content)
                elif chunk.event_type == "thought_delta":
                    thought_chunks.append(chunk.content)
                elif chunk.event_type == "metadata":
                    final_meta = dict(chunk.metadata or {})
                elif chunk.event_type == "error":
                    had_error = True
                yield SSEFormatter.format_chunk(chunk)

            # Persist turn only if inference actually completed cleanly (not disconnected/cancelled/errored)
            if final_meta is not None and not had_error and not cancelled:
                turn_idx = orch.session_state.turn_count or (prev_turn_count + 1)
                assistant_meta = dict(final_meta)
                if thought_chunks:
                    assistant_meta["thought"] = "".join(thought_chunks)

                if regen_user_msg is not None:
                    turn_idx = int(regen_user_msg.get("turn_index") or turn_idx)
                    assistant_msg = db.add_message(
                        chat_id=chat_id,
                        turn_index=turn_idx,
                        role="assistant",
                        content="".join(assistant_chunks),
                        metadata=assistant_meta,
                        parent_message_id=regen_user_msg["id"],
                    )
                    db.select_branch(chat_id, user["id"], assistant_msg["id"])
                else:
                    user_msg_meta: Dict[str, Any] = {}
                    if resolved_attachment_ids:
                        user_msg_meta["attachment_ids"] = resolved_attachment_ids
                        user_msg_meta["attachment_id"] = resolved_attachment_ids[0]
                    if attached_labels:
                        user_msg_meta["attached_filenames"] = attached_labels
                        user_msg_meta["attached_filename"] = ", ".join(attached_labels)
                    user_msg = db.add_message(
                        chat_id=chat_id,
                        turn_index=turn_idx,
                        role="user",
                        content=effective_prompt,
                        metadata=user_msg_meta,
                        parent_message_id=branch_parent_id,
                    )
                    assistant_msg = db.add_message(
                        chat_id=chat_id,
                        turn_index=turn_idx,
                        role="assistant",
                        content="".join(assistant_chunks),
                        metadata=assistant_meta,
                        parent_message_id=user_msg["id"],
                    )
                    db.select_branch(chat_id, user["id"], assistant_msg["id"])

                new_title = final_meta.get("session_title")
                if new_title and prev_turn_count == 0 and not is_branch_turn:
                    updated_chat = db.update_chat(
                        chat_id=chat_id,
                        owner_id=user["id"],
                        title=new_title,
                        auto_deduplicate=True,
                    )
                    if updated_chat and chat_id in chat_pool._pool:
                        chat_pool._pool[chat_id].session_state.title = updated_chat["title"]

                chat_pool.sync_active_branch(chat_id)
                db.log_audit(
                    actor_id=user["id"],
                    actor_email=user["email"],
                    actor_level=int(user["access_level"]),
                    action="chat_turn",
                    target_type="chat",
                    target_id=chat_id,
                    details={
                        "turn_index": turn_idx,
                        "mode": orch.session_state.learning_mode,
                        "model": (final_meta.get("routing") or {}).get("model"),
                        "branch_turn": is_branch_turn,
                        "mcp_tools_called": [
                            tc.get("tool")
                            for tc in ((final_meta.get("mcp") or {}).get("tool_calls") or [])
                        ],
                        "web_search_used": any(
                            tc.get("tool") == "web_search"
                            for tc in ((final_meta.get("mcp") or {}).get("tool_calls") or [])
                        ),
                    },
                )
            else:
                chat_pool.sync_active_branch(chat_id)

        return EventSourceResponse(event_generator())

    @application.get("/api/chats/{chat_id}/rag/status")
    async def get_chat_rag_status(chat_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        chat = _require_owned_chat(chat_id, user)
        orch = chat_pool.get(chat)
        shared_cr_docs, shared_repo_docs = await _count_shared_rag_docs_for_chat(chat, user)
        await orch.rag_engine.embedder.discover_backend()
        diag = orch.rag_engine.get_diagnostics()
        cm = orch.context_manager
        local_docs = diag.get("active_document_count", 0)
        total_docs = local_docs + shared_cr_docs + shared_repo_docs
        return {
            **diag,
            "local_document_count": local_docs,
            "shared_classroom_docs": shared_cr_docs,
            "shared_repository_docs": shared_repo_docs,
            "active_document_count": total_docs,
            "indexed_documents": total_docs,
            "episodic_turns": diag.get("episodic_turn_count", 0),
            "learning_mode": orch.session_state.learning_mode,
            "working_memory_messages": len(cm.messages),
            "working_memory_tokens": cm.get_total_tokens(),
            "max_context_tokens": cm.max_context_tokens,
            "has_compacted_summary": bool(cm.compacted_summary),
        }

    @application.post("/api/chats/{chat_id}/rag/ingest")
    async def ingest_chat_document(
        chat_id: str,
        req: RagIngestRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        chat = _require_owned_chat(chat_id, user)
        orch = chat_pool.get(chat)

        if req.source_type and req.item_id:
            classroom_id = chat.get("classroom_id")
            if req.source_type == "material":
                mat = db.get_course_material(req.item_id)
                if not mat or not classroom_id or mat["classroom_id"] != classroom_id:
                    raise HTTPException(status_code=404, detail="Course material not found.")
                _cr, mem = _require_classroom_member(classroom_id, user)
                is_cr_manager = mem["member_role"] in ("owner", "moderator")
                if not is_cr_manager and mat.get("visibility") != "visible":
                    raise HTTPException(status_code=403, detail="Course material is hidden.")
                report = await scoped_rag_pool.ingest_material(classroom_id, mat)
                if not report:
                    return {"indexed": False, "message": "Material could not be indexed."}
                return {
                    "indexed": True,
                    "message": "Indexed course material into classroom RAG.",
                    "doc_id": report.doc_id,
                    "file_name": mat["title"],
                }
            if req.source_type == "classroom":
                if not classroom_id:
                    raise HTTPException(status_code=400, detail="Chat is not associated with a classroom.")
                _cr, mem = _require_classroom_member(classroom_id, user)
                is_cr_manager = mem["member_role"] in ("owner", "moderator")
                att = db.get_attachment(req.item_id)
                if not att or att["scope_type"] != "classroom" or att["scope_id"] != classroom_id:
                    raise HTTPException(status_code=404, detail="Classroom resource not found.")
                if not is_cr_manager and att.get("visibility") != "visible":
                    raise HTTPException(status_code=403, detail="Classroom resource is hidden.")
                report = await scoped_rag_pool.ingest_attachment("classroom", classroom_id, att)
                if not report:
                    return {"indexed": False, "message": "Classroom resource could not be indexed."}
                return {"indexed": True, "message": "Indexed classroom resource.", "doc_id": report.doc_id, "file_name": att["original_filename"]}
            if req.source_type == "repository":
                repo_id = req.source_id or ""
                att = db.get_attachment(req.item_id)
                if not att or att["scope_type"] != "repository" or att["scope_id"] != repo_id:
                    raise HTTPException(status_code=404, detail="Repository resource not found.")
                perm = db.get_repository_permission(repo_id, user["id"])
                cr_linked = bool(classroom_id and any(r["id"] == repo_id for r in db.list_classroom_repositories(classroom_id)))
                if not perm and not cr_linked:
                    raise HTTPException(status_code=403, detail="Access denied to repository.")
                if perm not in ("owner", "edit") and att.get("visibility") != "visible":
                    raise HTTPException(status_code=403, detail="Repository resource is hidden.")
                report = await scoped_rag_pool.ingest_attachment("repository", repo_id, att)
                if not report:
                    return {"indexed": False, "message": "Repository resource could not be indexed."}
                return {"indexed": True, "message": "Indexed repository resource.", "doc_id": report.doc_id, "file_name": att["original_filename"]}
            raise HTTPException(status_code=400, detail="Unsupported source_type.")

        target_path: Optional[str] = None
        if req.attachment_id:
            att = _resolve_attachment_for_scope(
                req.attachment_id, scope_type="chat", scope_id=chat_id, user=user
            )
            target_path = att["stored_path"]
        elif req.file_path:
            if int(user["access_level"]) != ACCESS_LEVEL_ADMIN:
                raise HTTPException(
                    status_code=403,
                    detail="Direct server file paths are restricted to admins. Please upload the file instead.",
                )
            target_path = req.file_path
        else:
            raise HTTPException(status_code=400, detail="Provide attachment_id or file_path.")

        try:
            report, message = await orch.ingest_file_standalone(target_path)
        except PathValidationError as pe:
            raise HTTPException(status_code=400, detail=str(pe))
        except Exception as ex:
            raise HTTPException(status_code=500, detail=f"Failed to ingest document: {ex}")

        if not report:
            return {"indexed": False, "message": message}
        if req.attachment_id:
            db.mark_attachment_indexed(req.attachment_id)
        return {
            "indexed": True,
            "message": message,
            "doc_id": report.doc_id,
            "file_name": report.file_name,
            "total_tokens": report.total_tokens,
            "chunk_count": report.chunk_count,
            "embedding_model": report.embedding_model,
            "is_small_doc": report.is_small_doc,
            "cached": report.cached,
        }

    @application.post("/api/chats/{chat_id}/compact")
    async def compact_chat(chat_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        chat = _require_owned_chat(chat_id, user)
        orch = chat_pool.get(chat)
        provider = await _ensure_chat_configured(orch, chat)
        ta = orch.tier_assignment
        target_model = orch.session_state.override_model or (ta.basic_model if ta else None)
        if not target_model:
            raise HTTPException(status_code=400, detail="No active model available for compaction.")
        result = await orch.context_manager.force_compact(provider, target_model)
        return {
            "compacted": result.compacted,
            "original_tokens": result.original_tokens,
            "new_tokens": result.new_tokens,
            "messages_condensed": result.messages_condensed,
            "summary": result.summary,
        }

    @application.get("/api/chats/{chat_id}/images")
    async def get_chat_images(chat_id: str, user: Dict[str, Any] = Depends(get_current_user)):
        chat = _require_owned_chat(chat_id, user)
        orch = chat_pool.get(chat)
        return [
            {
                "image_id": art.image_id,
                "file_name": art.file_name,
                "file_path": str(art.file_path),
                "text_density": art.text_density,
                "original_method": art.original_method,
                "status": art.current_status,
                "promoted_to_vision": art.promoted_to_vision,
                "low_density_ocr_confirmed": art.low_density_ocr_confirmed,
                "has_readable_ocr": art.has_readable_ocr,
                "ocr_engine_name": art.ocr_engine_name,
                "turn_index": art.turn_index,
            }
            for art in orch.image_registry.get_all()
        ]

    @application.post("/api/chats/{chat_id}/images/promote")
    async def promote_chat_image(
        chat_id: str,
        req: PromoteImageRequest,
        user: Dict[str, Any] = Depends(get_current_user),
    ):
        chat = _require_owned_chat(chat_id, user)
        orch = chat_pool.get(chat)
        if req.identifier.strip().lower() == "all":
            promoted_ids = []
            for art in orch.image_registry.get_ocr_only_images():
                orch.image_registry.promote_to_vision(art.image_id)
                promoted_ids.append(art.image_id)
            return {"promoted": True, "promoted_ids": promoted_ids}

        art = orch.image_registry.promote_to_vision(req.identifier)
        if not art:
            raise HTTPException(status_code=404, detail=f"Image '{req.identifier}' not found.")
        return {
            "promoted": True,
            "image_id": art.image_id,
            "file_name": art.file_name,
            "status": art.current_status,
        }

    # --- Provider & Model Discovery (Authenticated) ---

    @application.get("/api/providers")
    async def get_providers(_user: Dict[str, Any] = Depends(get_current_user)):
        reports = await provider_manager.scan_and_test_all()
        resolved_default = await provider_manager.resolve_default_provider_id()
        explicit_default = env_manager.get_default_provider()
        return [
            {
                "provider_id": r.provider_id,
                "name": r.name,
                "is_local": r.is_local,
                "configured": r.configured,
                "connected": r.connected,
                "status_message": r.status_message,
                "empty_or_placeholder": r.empty_or_placeholder,
                "models_count": r.models_count,
                "is_default": r.provider_id == resolved_default,
                "configured_default": r.provider_id == explicit_default,
            }
            for r in reports
        ]

    @application.get("/api/models")
    async def get_models(
        provider_id: str = Query(""),
        _user: Dict[str, Any] = Depends(get_current_user),
    ):
        target_pid = (provider_id or "").strip() or (await provider_manager.resolve_default_provider_id()) or ""
        if not target_pid:
            return {
                "provider_id": "",
                "configured": False,
                "connected": False,
                "error": "No LLM provider is configured on this server.",
                "models": [],
                "smart_routing": None,
                "routing_reasoning": {},
            }
        provider = provider_manager.get_provider(target_pid)
        if not provider:
            raise HTTPException(status_code=404, detail=f"Provider '{target_pid}' not found.")

        is_mock = getattr(provider, "provider_id", None) == "mock"
        if not is_mock:
            p_status = env_manager.get_provider_status(target_pid)
            if not p_status.configured:
                return {
                    "provider_id": target_pid,
                    "configured": False,
                    "connected": False,
                    "error": p_status.error_message or f"Provider '{target_pid}' is not configured.",
                    "models": [],
                    "smart_routing": None,
                    "routing_reasoning": {},
                }

        ok, conn_msg = await provider.test_connection()
        if not ok:
            return {
                "provider_id": target_pid,
                "configured": True,
                "connected": False,
                "error": conn_msg,
                "models": [],
                "smart_routing": None,
                "routing_reasoning": {},
            }

        models = await provider.list_models()
        eligible = [m for m in models if SmartModelAssigner.is_eligible_model(m)]
        if not eligible:
            return {
                "provider_id": target_pid,
                "configured": True,
                "connected": True,
                "error": "No runnable chat models found on this provider.",
                "models": [],
                "smart_routing": None,
                "routing_reasoning": {},
            }

        specs = SystemScanner.scan()
        tier_assignment = SmartModelAssigner.assign_tiers(models, target_pid, specs)
        return {
            "provider_id": target_pid,
            "configured": True,
            "connected": True,
            "error": None,
            "models": [
                {
                    "id": m.id,
                    "name": m.name,
                    "parameter_size": m.parameter_size,
                    "size_bytes": m.size_bytes,
                    "size_gb": round(m.size_gb, 2) if m.size_gb is not None else None,
                    "context_length": m.context_length,
                    "quantization": m.quantization,
                    "cost_input": m.cost_per_1m_input,
                    "cost_output": m.cost_per_1m_output,
                    "is_local": m.is_local,
                    "capabilities": {
                        "completion": m.capabilities.completion,
                        "vision": m.capabilities.vision,
                        "thinking": m.capabilities.thinking,
                        "tools": m.capabilities.tools,
                    },
                }
                for m in models
            ],
            "smart_routing": tier_assignment.to_dict(),
            "routing_reasoning": tier_assignment.reasoning,
        }

    @application.get("/api/specs")
    async def get_hardware_specs(_user: Dict[str, Any] = Depends(get_current_user)):
        specs = SystemScanner.scan()
        return {
            "cpu_model": specs.cpu_model,
            "cpu_cores_physical": specs.cpu_cores_physical,
            "cpu_cores_logical": specs.cpu_cores_logical,
            "ram_total_gb": specs.ram_total_gb,
            "ram_available_gb": specs.ram_available_gb,
            "gpu_name": specs.gpu_name,
            "vram_total_gb": specs.vram_total_gb,
            "cuda_available": specs.cuda_available,
            "recommended_max_param_size": specs.recommended_max_param_size,
            "summary": specs.summary,
        }

    # --- Admin Endpoints (Level 1 only; strictly cannot modify Level 0 or Level 1) ---

    @application.get("/api/admin/users")
    async def admin_list_users(
        status_filter: Optional[str] = Query(default=None, alias="status"),
        _admin: Dict[str, Any] = Depends(require_admin),
    ):
        org = db.get_org_settings()
        users = db.list_users(status=status_filter, include_root=False)
        return [sanitize_user(u, org["role_labels"]) for u in users]

    @application.post("/api/admin/users")
    async def admin_create_user(
        req: AdminCreateUserRequest,
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        if int(req.access_level) not in (ACCESS_LEVEL_LEAD, ACCESS_LEVEL_MEMBER):
            raise HTTPException(
                status_code=403,
                detail="Admins can only create Level 2 (Lead/Teacher) or Level 3 (Member/Student) accounts.",
            )
        org = db.get_org_settings()
        try:
            pw_hash = hash_password(req.password)
            created = db.create_user(
                email=req.email,
                display_name=req.display_name,
                password_hash=pw_hash,
                access_level=int(req.access_level),
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

        db.log_audit(
            actor_id=admin["id"],
            actor_email=admin["email"],
            actor_level=int(admin["access_level"]),
            action="admin_create_user",
            target_type="user",
            target_id=created["id"],
            details={"email": created["email"], "access_level": int(req.access_level)},
        )
        return sanitize_user(created, org["role_labels"])

    @application.patch("/api/admin/users/{user_id}")
    async def admin_update_user(
        user_id: str,
        req: AdminUpdateUserRequest,
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        target = db.get_user_by_id(user_id)
        if not target:
            raise HTTPException(status_code=404, detail="User not found.")
        assert_can_manage_target(int(admin["access_level"]), int(target["access_level"]))

        if req.access_level is not None and int(req.access_level) not in (ACCESS_LEVEL_LEAD, ACCESS_LEVEL_MEMBER):
            raise HTTPException(
                status_code=403,
                detail="Admins can only assign Level 2 or Level 3.",
            )

        level_changed = req.access_level is not None and int(req.access_level) != int(target["access_level"])
        updated = db.update_user(
            user_id=user_id,
            display_name=req.display_name,
            access_level=req.access_level,
            status=req.status,
            bump_token=level_changed,
        )
        org = db.get_org_settings()
        db.log_audit(
            actor_id=admin["id"],
            actor_email=admin["email"],
            actor_level=int(admin["access_level"]),
            action="admin_update_user",
            target_type="user",
            target_id=user_id,
            details={"display_name": req.display_name, "access_level": req.access_level, "status": req.status},
        )
        return sanitize_user(updated, org["role_labels"])

    @application.post("/api/admin/users/{user_id}/suspend")
    async def admin_suspend_user(
        user_id: str,
        req: SuspendUserRequest,
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        target = db.get_user_by_id(user_id)
        if not target:
            raise HTTPException(status_code=404, detail="User not found.")
        assert_can_manage_target(int(admin["access_level"]), int(target["access_level"]))
        if target["status"] == "deleted":
            raise HTTPException(status_code=400, detail="Cannot suspend a deleted account.")

        reason = (req.reason or "").strip() or "Suspended by an administrator."
        updated = db.suspend_user(user_id=user_id, reason=reason, actor_id=admin["id"])
        org = db.get_org_settings()
        notif = Notifier(db).notify_suspension(updated, reason=reason, org_name=org["org_name"])
        db.log_audit(
            actor_id=admin["id"],
            actor_email=admin["email"],
            actor_level=int(admin["access_level"]),
            action="user_suspended",
            target_type="user",
            target_id=user_id,
            details={"email": target["email"], "reason": reason, "email_sent": bool(notif.get("email_sent"))},
        )
        return {
            "user": sanitize_user(updated, org["role_labels"]),
            "notification": notif,
        }

    @application.post("/api/admin/users/{user_id}/unsuspend")
    async def admin_unsuspend_user(
        user_id: str,
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        target = db.get_user_by_id(user_id)
        if not target:
            raise HTTPException(status_code=404, detail="User not found.")
        assert_can_manage_target(int(admin["access_level"]), int(target["access_level"]))

        updated = db.unsuspend_user(user_id)
        org = db.get_org_settings()
        notif = Notifier(db).notify_unsuspension(updated, org_name=org["org_name"])
        db.log_audit(
            actor_id=admin["id"],
            actor_email=admin["email"],
            actor_level=int(admin["access_level"]),
            action="user_unsuspended",
            target_type="user",
            target_id=user_id,
            details={"email": target["email"], "email_sent": bool(notif.get("email_sent"))},
        )
        return {"user": sanitize_user(updated, org["role_labels"]), "notification": notif}

    @application.delete("/api/admin/users/{user_id}")
    async def admin_delete_user(
        user_id: str,
        purge_data: bool = Query(default=False),
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        target = db.get_user_by_id(user_id)
        if not target:
            raise HTTPException(status_code=404, detail="User not found.")
        assert_can_manage_target(int(admin["access_level"]), int(target["access_level"]))

        if purge_data:
            for c in db.list_chats(user_id):
                chat_pool.release(c["id"])
            for r in db.list_user_repositories(user_id):
                if r["owner_id"] == user_id and not r.get("is_org_repo"):
                    scoped_rag_pool.release("repository", r["id"])

        deleted_user = db.delete_user(user_id=user_id, purge_data=purge_data)
        org = db.get_org_settings()
        db.log_audit(
            actor_id=admin["id"],
            actor_email=admin["email"],
            actor_level=int(admin["access_level"]),
            action="user_deleted",
            target_type="user",
            target_id=user_id,
            details={"email": target["email"], "purge_data": purge_data},
        )
        if purge_data:
            db.log_audit(
                actor_id=admin["id"],
                actor_email=admin["email"],
                actor_level=int(admin["access_level"]),
                action="user_data_purged",
                target_type="user",
                target_id=user_id,
                details={"email": target["email"]},
            )
        return {"user": sanitize_user(deleted_user, org["role_labels"]), "data_purged": purge_data}

    @application.get("/api/admin/invites")
    async def admin_list_invites(_admin: Dict[str, Any] = Depends(require_admin)):
        return db.list_invites()

    @application.post("/api/admin/invites")
    async def admin_create_invite(
        req: CreateInviteRequest,
        request: Request,
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        if int(req.target_access_level) not in (ACCESS_LEVEL_LEAD, ACCESS_LEVEL_MEMBER):
            raise HTTPException(
                status_code=403,
                detail="Admins can only send invites for Level 2 (Lead/Teacher) or Level 3 (Member/Student).",
            )
        clean_email = req.email.strip().lower()
        if "@" not in clean_email or "." not in clean_email.split("@")[-1]:
            raise HTTPException(status_code=400, detail="Please enter a valid email address.")

        org = db.get_org_settings()
        role_label = org["role_labels"].get(str(req.target_access_level), f"Level {req.target_access_level}")
        inv = db.create_invite(
            email=clean_email,
            target_access_level=int(req.target_access_level),
            invited_by=admin["id"],
        )
        base_url = str(request.base_url).rstrip("/")
        invite_url = f"{base_url}/login?invite={inv['token']}"

        notif = Notifier(db).notify_invite(
            email=inv["email"],
            invite_url=invite_url,
            role_label=role_label,
            org_name=org["org_name"],
        )
        log_path = record_invite_log(
            inv,
            invite_url=invite_url,
            role_label=role_label,
            org_name=org["org_name"],
            source="web",
            log_path=(db.db_path.parent / "invites_log.json") if str(db.db_path) != ":memory:" else None,
        )
        db.log_audit(
            actor_id=admin["id"],
            actor_email=admin["email"],
            actor_level=int(admin["access_level"]),
            action="admin_invite_sent",
            target_type="invite",
            target_id=inv["id"],
            details={
                "email": inv["email"],
                "target_access_level": int(req.target_access_level),
                "email_sent": bool(notif.get("email_sent")),
                "log_path": str(log_path),
            },
        )
        return {
            "invite": inv,
            "invite_url": invite_url,
            "invite_token": inv["token"],
            "log_path": str(log_path),
            "notification": notif,
        }

    @application.delete("/api/admin/invites/{invite_id}")
    async def admin_revoke_invite(
        invite_id: str,
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        inv = db.revoke_invite(invite_id)
        if not inv:
            raise HTTPException(status_code=404, detail="Invite not found.")
        db.log_audit(
            actor_id=admin["id"],
            actor_email=admin["email"],
            actor_level=int(admin["access_level"]),
            action="admin_invite_revoked",
            target_type="invite",
            target_id=invite_id,
        )
        return inv

    @application.get("/api/admin/cleanup/deleted-users")
    async def admin_list_deleted_users_with_data(_admin: Dict[str, Any] = Depends(require_admin)):
        org = db.get_org_settings()
        rows = db.list_deleted_users_with_data()
        return [sanitize_user(r, org["role_labels"]) for r in rows]

    @application.post("/api/admin/cleanup/purge")
    async def admin_purge_deleted_users(
        req: PurgeUsersRequest,
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        results = []
        for uid in req.user_ids:
            target = db.get_user_by_id(uid)
            if not target or target["status"] != "deleted":
                continue
            assert_can_manage_target(int(admin["access_level"]), int(target["access_level"]))
            for c in db.list_chats(uid):
                chat_pool.release(c["id"])
            for r in db.list_user_repositories(uid):
                if r["owner_id"] == uid and not r.get("is_org_repo"):
                    scoped_rag_pool.release("repository", r["id"])
            res = db.purge_user_data(uid)
            db.log_audit(
                actor_id=admin["id"],
                actor_email=admin["email"],
                actor_level=int(admin["access_level"]),
                action="user_data_purged",
                target_type="user",
                target_id=uid,
                details={"email": target["email"], **res},
            )
            results.append(res)
        return {"purged": results}

    @application.get("/api/admin/org-settings")
    async def admin_get_org_settings(_admin: Dict[str, Any] = Depends(require_admin)):
        return db.get_org_settings()

    @application.post("/api/admin/config/api-key")
    async def admin_update_api_key(
        req: ApiKeyUpdateRequest,
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        success, msg = env_manager.update_key(req.provider_id, req.key_or_url)
        provider_manager.invalidate_provider(req.provider_id)
        db.log_audit(
            actor_id=admin["id"],
            actor_email=admin["email"],
            actor_level=int(admin["access_level"]),
            action="provider_config_updated",
            target_type="provider",
            target_id=req.provider_id,
            details={"success": success},
        )
        return {"success": success, "message": msg}

    @application.delete("/api/admin/config/api-key/{provider_id}")
    async def admin_disable_provider(
        provider_id: str,
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        success, msg = env_manager.remove_key(provider_id)
        provider_manager.invalidate_provider(provider_id)
        if env_manager.get_default_provider() == provider_id.strip().lower():
            env_manager.set_default_provider(None)
        db.log_audit(
            actor_id=admin["id"],
            actor_email=admin["email"],
            actor_level=int(admin["access_level"]),
            action="provider_disabled",
            target_type="provider",
            target_id=provider_id,
            details={"success": success},
        )
        return {"success": success, "message": msg}

    @application.post("/api/admin/config/default-provider")
    async def admin_set_default_provider(
        req: DefaultProviderRequest,
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        success, msg = env_manager.set_default_provider(req.provider_id)
        if not success:
            raise HTTPException(status_code=400, detail=msg)
        current_default = env_manager.get_default_provider()
        db.log_audit(
            actor_id=admin["id"],
            actor_email=admin["email"],
            actor_level=int(admin["access_level"]),
            action="default_provider_updated",
            target_type="provider",
            target_id=current_default or "auto",
            details={"default_provider": current_default},
        )
        return {"success": success, "default_provider": current_default, "message": msg}

    @application.post("/api/admin/ping-model")
    async def admin_ping_model(
        req: PingModelRequest,
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        provider = provider_manager.get_provider(req.provider_id)
        if not provider:
            raise HTTPException(status_code=404, detail=f"Provider '{req.provider_id}' not found.")

        p_status = env_manager.get_provider_status(req.provider_id)
        if not p_status.configured:
            msg = p_status.error_message or f"Provider '{req.provider_id}' is not configured on this server."
            db.log_audit(
                actor_id=admin["id"],
                actor_email=admin["email"],
                actor_level=int(admin["access_level"]),
                action="model_pinged",
                target_type="provider",
                target_id=f"{req.provider_id}:{req.model_id or 'connectivity'}",
                details={"ok": False, "latency_ms": 0.0, "message": msg},
            )
            return {
                "provider_id": req.provider_id,
                "model_id": req.model_id,
                "ok": False,
                "latency_ms": 0.0,
                "message": msg,
            }

        t0 = time.perf_counter()
        ok, msg = await provider.test_connection()
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        if ok and req.model_id:
            t1 = time.perf_counter()
            ok, msg = await provider.warmup_model(req.model_id, timeout_seconds=30)
            latency_ms = round((time.perf_counter() - t1) * 1000.0, 1)

        db.log_audit(
            actor_id=admin["id"],
            actor_email=admin["email"],
            actor_level=int(admin["access_level"]),
            action="model_pinged",
            target_type="provider",
            target_id=f"{req.provider_id}:{req.model_id or 'connectivity'}",
            details={"ok": ok, "latency_ms": latency_ms, "message": msg},
        )
        return {
            "provider_id": req.provider_id,
            "model_id": req.model_id,
            "ok": ok,
            "latency_ms": latency_ms,
            "message": msg,
        }

    @application.get("/api/admin/audit-logs")
    async def admin_get_audit_logs(
        limit: int = Query(default=100, ge=1, le=500),
        action: Optional[str] = Query(default=None),
        source: Optional[str] = Query(default=None),
        _admin: Dict[str, Any] = Depends(require_admin),
    ):
        return db.list_audit_logs(limit=limit, action=action, source=source)

    # --- MCP Availability (Authenticated) & Admin-Only MCP Management ---

    @application.get("/api/mcp/availability")
    async def get_mcp_availability(
        mode: str = Query(default="research"),
        _user: Dict[str, Any] = Depends(get_current_user),
    ):
        web_avail = mcp_manager.is_server_available_for_mode("web_search", mode, db=db)
        any_tools = any(
            mcp_manager.is_server_available_for_mode(s["server_id"], mode, db=db)
            for s in mcp_manager.list_servers()
        )
        return {"web_search_available": web_avail, "any_tools_available": any_tools}

    @application.get("/api/mcp/servers")
    async def list_mcp_servers(_admin: Dict[str, Any] = Depends(require_admin)):
        return mcp_manager.list_admin_servers(db=db)

    @application.post("/api/mcp/servers/{server_id}/tools/{tool_name}")
    async def call_mcp_server_tool(
        server_id: str,
        tool_name: str,
        req: MCPToolCallRequest,
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        if not mcp_manager.has_server(server_id):
            raise HTTPException(status_code=404, detail=f"MCP server '{server_id}' not found.")
        res = await mcp_manager.call_tool(server_id, tool_name, req.arguments)
        db.log_audit(
            actor_id=admin["id"],
            actor_email=admin["email"],
            actor_level=int(admin["access_level"]),
            action="mcp_tool_called",
            target_type="mcp_server",
            target_id=f"{server_id}:{tool_name}",
            details={"ok": bool(res.get("ok")), "tool_name": tool_name},
        )
        return res

    @application.get("/api/admin/mcp/servers")
    async def admin_list_mcp_servers(_admin: Dict[str, Any] = Depends(require_admin)):
        return mcp_manager.list_admin_servers(db=db)

    @application.patch("/api/admin/mcp/servers/{server_id}")
    async def admin_update_mcp_server(
        server_id: str,
        req: MCPServerUpdateRequest,
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        if not mcp_manager.has_server(server_id):
            raise HTTPException(status_code=404, detail=f"MCP server '{server_id}' not found.")
        cur = mcp_manager.get_effective_server_config(server_id, db=db)
        new_enabled = cur["enabled"] if req.enabled is None else bool(req.enabled)
        new_modes = cur["allowed_modes"] if req.allowed_modes is None else list(req.allowed_modes)
        new_rounds = cur["max_tool_rounds"] if req.max_tool_rounds is None else int(req.max_tool_rounds)
        new_config = {**cur.get("config", {}), **(req.config or {})}
        db.upsert_mcp_server_setting(
            server_id=server_id,
            enabled=new_enabled,
            allowed_modes=new_modes,
            max_tool_rounds=new_rounds,
            config=new_config,
        )
        updated = mcp_manager.get_effective_server_config(server_id, db=db)
        db.log_audit(
            actor_id=admin["id"],
            actor_email=admin["email"],
            actor_level=int(admin["access_level"]),
            action="admin_mcp_server_updated",
            target_type="mcp_server",
            target_id=server_id,
            details={
                "enabled": updated["enabled"],
                "allowed_modes": updated["allowed_modes"],
                "max_tool_rounds": updated["max_tool_rounds"],
            },
        )
        return updated

    @application.patch("/api/admin/mcp/servers/{server_id}/tools/{tool_name}")
    async def admin_update_mcp_tool(
        server_id: str,
        tool_name: str,
        req: MCPToolUpdateRequest,
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        if not mcp_manager.has_server(server_id):
            raise HTTPException(status_code=404, detail=f"MCP server '{server_id}' not found.")
        cur = mcp_manager.get_effective_server_config(server_id, db=db)
        cur_tool = next((t for t in cur.get("tools", []) if t["name"] == tool_name), None)
        if not cur_tool:
            raise HTTPException(status_code=404, detail=f"MCP tool '{tool_name}' not found on server '{server_id}'.")

        new_enabled = cur_tool["enabled"] if req.enabled is None else bool(req.enabled)
        new_config = {**cur_tool.get("config", {}), **(req.config or {})}
        if server_id == "web_search" and tool_name == "web_search":
            cap = max(1, min(int(new_config.get("max_results_cap", 10) or 10), 10))
            def_res = max(1, min(int(new_config.get("default_max_results", 5) or 5), cap))
            new_config["max_results_cap"] = cap
            new_config["default_max_results"] = def_res
            tl = str(new_config.get("default_timelimit") or "").strip().lower()
            new_config["default_timelimit"] = tl if tl in ("d", "w", "m", "y") else ""
        elif server_id == "web_search" and tool_name == "fetch_webpage":
            cap_c = max(500, min(int(new_config.get("max_chars_cap", 12000) or 12000), 12000))
            def_c = max(500, min(int(new_config.get("default_max_chars", 4000) or 4000), cap_c))
            new_config["max_chars_cap"] = cap_c
            new_config["default_max_chars"] = def_c

        db.upsert_mcp_tool_setting(
            server_id=server_id,
            tool_name=tool_name,
            enabled=new_enabled,
            config=new_config,
        )
        updated = mcp_manager.get_effective_server_config(server_id, db=db)
        updated_tool = next((t for t in updated.get("tools", []) if t["name"] == tool_name), None)
        db.log_audit(
            actor_id=admin["id"],
            actor_email=admin["email"],
            actor_level=int(admin["access_level"]),
            action="admin_mcp_tool_updated",
            target_type="mcp_tool",
            target_id=f"{server_id}:{tool_name}",
            details={"enabled": new_enabled, "config": new_config},
        )
        return updated_tool

    @application.post("/api/admin/mcp/{server_id}/ping")
    async def admin_ping_mcp_server(
        server_id: str,
        admin: Dict[str, Any] = Depends(require_admin),
    ):
        if not mcp_manager.has_server(server_id):
            raise HTTPException(status_code=404, detail=f"MCP server '{server_id}' not found.")
        res = await mcp_manager.ping_server(server_id)
        db.log_audit(
            actor_id=admin["id"],
            actor_email=admin["email"],
            actor_level=int(admin["access_level"]),
            action="admin_mcp_ping",
            target_type="mcp_server",
            target_id=server_id,
            details={"ok": bool(res.get("ok")), "latency_ms": res.get("latency_ms"), "message": res.get("message")},
        )
        return res

    return application


app = create_app()
