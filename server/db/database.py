"""
Persistent SQLite database for AODLF Server (v0.4.3).
Stores organization settings, users (levels 0-3), invites, UI workspaces,
persistent chats/messages, notifications, and append-only audit logs.
"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import threading
from typing import Any, Dict, List, Optional, Tuple
import uuid

from server.config.settings import (
    APP_DB_PATH,
    BACKUPS_DIR,
    CHAT_RAG_DIR,
    CLASSROOM_RAG_DIR,
    DATA_DIR,
    DEFAULT_MONITORING_NOTICE,
    DEFAULT_ROLE_LABELS,
    INVITE_EXPIRE_DAYS,
    MATERIALS_DIR,
    REPO_RAG_DIR,
    SUBMISSIONS_DIR,
    UPLOADS_DIR,
)

_UNSET = object()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


class Database:
    """Thread-safe SQLite persistence manager with WAL mode and foreign-key enforcement."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        chat_rag_dir: Optional[Path] = None,
        uploads_dir: Optional[Path] = None,
        repo_rag_dir: Optional[Path] = None,
        classroom_rag_dir: Optional[Path] = None,
        materials_dir: Optional[Path] = None,
        submissions_dir: Optional[Path] = None,
    ):
        self.db_path = Path(db_path) if db_path is not None else APP_DB_PATH
        self.chat_rag_dir = Path(chat_rag_dir) if chat_rag_dir is not None else CHAT_RAG_DIR
        self.uploads_dir = Path(uploads_dir) if uploads_dir is not None else UPLOADS_DIR
        self.repo_rag_dir = Path(repo_rag_dir) if repo_rag_dir is not None else REPO_RAG_DIR
        self.classroom_rag_dir = Path(classroom_rag_dir) if classroom_rag_dir is not None else CLASSROOM_RAG_DIR
        self.materials_dir = Path(materials_dir) if materials_dir is not None else MATERIALS_DIR
        self.submissions_dir = Path(submissions_dir) if submissions_dir is not None else SUBMISSIONS_DIR
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self.init_db()

    def _connect(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        if str(self.db_path) != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL;")
        self._conn = conn
        return conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def init_db(self) -> None:
        """Creates schema tables and seeds singleton organization settings."""
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.chat_rag_dir.mkdir(parents=True, exist_ok=True)
        self.repo_rag_dir.mkdir(parents=True, exist_ok=True)
        self.classroom_rag_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.materials_dir.mkdir(parents=True, exist_ok=True)
        self.submissions_dir.mkdir(parents=True, exist_ok=True)
        BACKUPS_DIR.mkdir(parents=True, exist_ok=True)

        with self._lock:
            conn = self._connect()
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS org_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    org_name TEXT NOT NULL DEFAULT 'AODLF Organization',
                    role_labels_json TEXT NOT NULL,
                    allow_self_signup INTEGER NOT NULL DEFAULT 1,
                    allow_client_local_models INTEGER NOT NULL DEFAULT 1,
                    monitoring_notice TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    access_level INTEGER NOT NULL CHECK (access_level IN (0, 1, 2, 3)),
                    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended', 'deleted', 'pending')),
                    suspended_reason TEXT,
                    suspended_at TEXT,
                    suspended_by TEXT,
                    deleted_at TEXT,
                    data_purged INTEGER NOT NULL DEFAULT 0,
                    token_version INTEGER NOT NULL DEFAULT 1,
                    auth_provider TEXT NOT NULL DEFAULT 'local',
                    monitoring_notice_seen INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS invites (
                    id TEXT PRIMARY KEY,
                    token TEXT NOT NULL UNIQUE,
                    email TEXT NOT NULL,
                    target_access_level INTEGER NOT NULL CHECK (target_access_level IN (1, 2, 3)),
                    invited_by TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'revoked', 'expired')),
                    expires_at TEXT NOT NULL,
                    accepted_at TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS workspaces (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL REFERENCES users(id),
                    name TEXT NOT NULL,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS classrooms (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    creator_id TEXT NOT NULL REFERENCES users(id),
                    is_official INTEGER NOT NULL DEFAULT 0,
                    join_code TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS classroom_members (
                    classroom_id TEXT NOT NULL REFERENCES classrooms(id) ON DELETE CASCADE,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    member_role TEXT NOT NULL DEFAULT 'member' CHECK (member_role IN ('owner', 'moderator', 'member')),
                    workspace_id TEXT REFERENCES workspaces(id) ON DELETE SET NULL,
                    joined_at TEXT NOT NULL,
                    last_seen_at TEXT,
                    PRIMARY KEY (classroom_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS classroom_posts (
                    id TEXT PRIMARY KEY,
                    classroom_id TEXT NOT NULL REFERENCES classrooms(id) ON DELETE CASCADE,
                    author_id TEXT NOT NULL REFERENCES users(id),
                    title TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    created_by_ai INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chats (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL REFERENCES users(id),
                    workspace_id TEXT REFERENCES workspaces(id) ON DELETE SET NULL,
                    classroom_id TEXT REFERENCES classrooms(id) ON DELETE CASCADE,
                    title TEXT NOT NULL DEFAULT 'New Conversation',
                    mode TEXT NOT NULL DEFAULT 'exploration' CHECK (mode IN ('exploration', 'classroom')),
                    provider_id TEXT NOT NULL DEFAULT 'ollama',
                    model_override TEXT,
                    active_root_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                    turn_index INTEGER NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                    content TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    parent_message_id TEXT,
                    branch_order INTEGER NOT NULL DEFAULT 1,
                    active_child_id TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS notifications (
                    id TEXT PRIMARY KEY,
                    user_id TEXT,
                    email TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    body TEXT NOT NULL,
                    email_sent INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    actor_email TEXT,
                    actor_level INTEGER,
                    action TEXT NOT NULL,
                    target_type TEXT,
                    target_id TEXT,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    source TEXT NOT NULL DEFAULT 'web'
                );

                CREATE TABLE IF NOT EXISTS attachments (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL REFERENCES users(id),
                    scope_type TEXT NOT NULL CHECK (scope_type IN ('chat', 'repository', 'classroom')),
                    scope_id TEXT NOT NULL,
                    original_filename TEXT NOT NULL,
                    stored_path TEXT NOT NULL,
                    content_type TEXT,
                    size_bytes INTEGER NOT NULL,
                    is_image INTEGER NOT NULL DEFAULT 0,
                    rag_indexed INTEGER NOT NULL DEFAULT 0,
                    rag_doc_id TEXT,
                    visibility TEXT NOT NULL DEFAULT 'visible' CHECK (visibility IN ('visible', 'hidden')),
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS repositories (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL REFERENCES users(id),
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    sensitivity TEXT NOT NULL DEFAULT 'restricted' CHECK (sensitivity IN ('restricted', 'general')),
                    is_org_repo INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS repository_permissions (
                    repository_id TEXT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    permission TEXT NOT NULL CHECK (permission IN ('owner', 'edit', 'view')),
                    granted_at TEXT NOT NULL,
                    PRIMARY KEY (repository_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS classroom_repositories (
                    classroom_id TEXT NOT NULL REFERENCES classrooms(id) ON DELETE CASCADE,
                    repository_id TEXT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
                    linked_by TEXT NOT NULL REFERENCES users(id),
                    linked_at TEXT NOT NULL,
                    PRIMARY KEY (classroom_id, repository_id)
                );

                CREATE TABLE IF NOT EXISTS chat_repositories (
                    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                    repository_id TEXT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
                    linked_by TEXT NOT NULL REFERENCES users(id),
                    linked_at TEXT NOT NULL,
                    PRIMARY KEY (chat_id, repository_id)
                );

                CREATE TABLE IF NOT EXISTS mcp_server_settings (
                    server_id TEXT PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    allowed_modes_json TEXT NOT NULL,
                    max_tool_rounds INTEGER NOT NULL DEFAULT 4,
                    config_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS mcp_tool_settings (
                    server_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    config_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (server_id, tool_name)
                );

                CREATE TABLE IF NOT EXISTS course_materials (
                    id TEXT PRIMARY KEY,
                    classroom_id TEXT NOT NULL REFERENCES classrooms(id) ON DELETE CASCADE,
                    creator_id TEXT NOT NULL REFERENCES users(id),
                    title TEXT NOT NULL,
                    material_type TEXT NOT NULL CHECK (material_type IN ('assignment', 'quiz', 'flashcards', 'revision_notes')),
                    source_origin TEXT NOT NULL DEFAULT 'generated' CHECK (source_origin IN ('generated', 'uploaded')),
                    visibility TEXT NOT NULL DEFAULT 'hidden' CHECK (visibility IN ('visible', 'hidden')),
                    stored_path TEXT,
                    original_filename TEXT,
                    content_type TEXT,
                    content_json TEXT,
                    max_marks REAL,
                    results_released INTEGER NOT NULL DEFAULT 0,
                    provider_id TEXT,
                    model_id TEXT,
                    prompt_instructions TEXT,
                    source_files_json TEXT NOT NULL DEFAULT '[]',
                    rag_indexed INTEGER NOT NULL DEFAULT 0,
                    rag_doc_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS material_generation_logs (
                    id TEXT PRIMARY KEY,
                    material_id TEXT REFERENCES course_materials(id) ON DELETE SET NULL,
                    classroom_id TEXT NOT NULL REFERENCES classrooms(id) ON DELETE CASCADE,
                    user_id TEXT NOT NULL REFERENCES users(id),
                    material_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    provider_id TEXT,
                    model_id TEXT,
                    prompt_instructions TEXT,
                    source_files_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'completed',
                    error_message TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS assignment_submissions (
                    id TEXT PRIMARY KEY,
                    material_id TEXT NOT NULL REFERENCES course_materials(id) ON DELETE CASCADE,
                    classroom_id TEXT NOT NULL REFERENCES classrooms(id) ON DELETE CASCADE,
                    student_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    original_filename TEXT NOT NULL,
                    stored_path TEXT NOT NULL,
                    content_type TEXT,
                    size_bytes INTEGER NOT NULL,
                    score REAL,
                    max_marks_override REAL,
                    feedback TEXT NOT NULL DEFAULT '',
                    graded_by TEXT REFERENCES users(id),
                    graded_at TEXT,
                    submitted_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(material_id, student_id)
                );

                CREATE TABLE IF NOT EXISTS quiz_attempts (
                    id TEXT PRIMARY KEY,
                    material_id TEXT NOT NULL REFERENCES course_materials(id) ON DELETE CASCADE,
                    classroom_id TEXT NOT NULL REFERENCES classrooms(id) ON DELETE CASCADE,
                    student_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    answers_json TEXT NOT NULL DEFAULT '{}',
                    auto_score REAL NOT NULL DEFAULT 0,
                    override_score REAL,
                    max_score REAL NOT NULL DEFAULT 0,
                    question_overrides_json TEXT NOT NULL DEFAULT '{}',
                    graded_by TEXT REFERENCES users(id),
                    submitted_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(material_id, student_id)
                );

                CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);
                CREATE INDEX IF NOT EXISTS idx_invites_token ON invites(token);
                CREATE INDEX IF NOT EXISTS idx_workspaces_owner ON workspaces(owner_id);
                CREATE INDEX IF NOT EXISTS idx_classroom_members_user ON classroom_members(user_id);
                CREATE INDEX IF NOT EXISTS idx_classroom_posts_classroom ON classroom_posts(classroom_id);
                CREATE INDEX IF NOT EXISTS idx_chats_owner ON chats(owner_id);
                CREATE INDEX IF NOT EXISTS idx_chats_classroom ON chats(classroom_id);
                CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, turn_index);
                CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_logs(id DESC);
                CREATE INDEX IF NOT EXISTS idx_attachments_scope ON attachments(scope_type, scope_id);
                CREATE INDEX IF NOT EXISTS idx_attachments_owner ON attachments(owner_id);
                CREATE INDEX IF NOT EXISTS idx_repo_perms_user ON repository_permissions(user_id);
                CREATE INDEX IF NOT EXISTS idx_course_materials_classroom ON course_materials(classroom_id);
                CREATE INDEX IF NOT EXISTS idx_mat_gen_logs_user ON material_generation_logs(user_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_assign_subs_mat ON assignment_submissions(material_id);
                CREATE INDEX IF NOT EXISTS idx_quiz_attempts_mat ON quiz_attempts(material_id);
                """
            )
            # Safe column migration fallback if opening an older DB
            cm_cols = {r[1] for r in conn.execute("PRAGMA table_info(classroom_members)").fetchall()}
            if "last_seen_at" not in cm_cols:
                conn.execute("ALTER TABLE classroom_members ADD COLUMN last_seen_at TEXT")
            user_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
            if "monitoring_notice_seen" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN monitoring_notice_seen INTEGER NOT NULL DEFAULT 0")
            chat_cols = {r[1] for r in conn.execute("PRAGMA table_info(chats)").fetchall()}
            if "classroom_id" not in chat_cols:
                conn.execute("ALTER TABLE chats ADD COLUMN classroom_id TEXT")
            if "active_root_id" not in chat_cols:
                conn.execute("ALTER TABLE chats ADD COLUMN active_root_id TEXT")
            msg_cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
            if "parent_message_id" not in msg_cols:
                conn.execute("ALTER TABLE messages ADD COLUMN parent_message_id TEXT")
            if "branch_order" not in msg_cols:
                conn.execute("ALTER TABLE messages ADD COLUMN branch_order INTEGER NOT NULL DEFAULT 1")
            if "active_child_id" not in msg_cols:
                conn.execute("ALTER TABLE messages ADD COLUMN active_child_id TEXT")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_parent ON messages(chat_id, parent_message_id, branch_order)"
            )

            # Migrate legacy linear chats to tree pointers (idempotent)
            legacy_chats = conn.execute(
                """
                SELECT c.id FROM chats c
                WHERE c.active_root_id IS NULL
                  AND EXISTS (SELECT 1 FROM messages m WHERE m.chat_id = c.id)
                  AND NOT EXISTS (
                      SELECT 1 FROM messages m
                      WHERE m.chat_id = c.id
                        AND (m.parent_message_id IS NOT NULL OR m.active_child_id IS NOT NULL)
                  )
                """
            ).fetchall()
            for lc in legacy_chats:
                mrows = conn.execute(
                    "SELECT id FROM messages WHERE chat_id = ? ORDER BY turn_index ASC, created_at ASC, rowid ASC",
                    (lc["id"],),
                ).fetchall()
                if not mrows:
                    continue
                conn.execute("UPDATE chats SET active_root_id = ? WHERE id = ?", (mrows[0]["id"], lc["id"]))
                for idx, mrow in enumerate(mrows):
                    pid = mrows[idx - 1]["id"] if idx > 0 else None
                    cid = mrows[idx + 1]["id"] if idx + 1 < len(mrows) else None
                    conn.execute(
                        "UPDATE messages SET parent_message_id = ?, branch_order = 1, active_child_id = ? WHERE id = ?",
                        (pid, cid, mrow["id"]),
                    )

            att_cols = {r[1] for r in conn.execute("PRAGMA table_info(attachments)").fetchall()}
            if "visibility" not in att_cols:
                conn.execute("ALTER TABLE attachments ADD COLUMN visibility TEXT NOT NULL DEFAULT 'visible'")
            if "rag_doc_id" not in att_cols:
                conn.execute("ALTER TABLE attachments ADD COLUMN rag_doc_id TEXT")
            existing = conn.execute("SELECT id FROM org_settings WHERE id = 1").fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO org_settings (
                        id, org_name, role_labels_json, allow_self_signup,
                        allow_client_local_models, monitoring_notice, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        1,
                        "AODLF Organization",
                        json.dumps(DEFAULT_ROLE_LABELS),
                        1,
                        1,
                        DEFAULT_MONITORING_NOTICE,
                        utc_now_iso(),
                    ),
                )
            conn.commit()

    def backup_db(self, out_path: Optional[Path] = None) -> Path:
        """Creates a consistent snapshot of the SQLite database."""
        with self._lock:
            conn = self._connect()
            if out_path is None:
                stamp = utc_now().strftime("%Y%m%d_%H%M%S")
                BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
                target = BACKUPS_DIR / f"aodlf_backup_{stamp}.db"
            else:
                target = Path(out_path)
                target.parent.mkdir(parents=True, exist_ok=True)

            dst = sqlite3.connect(str(target))
            try:
                conn.backup(dst)
            finally:
                dst.close()
            return target

    # --- Organization Settings ---

    def get_org_settings(self) -> Dict[str, Any]:
        with self._lock:
            conn = self._connect()
            row = conn.execute("SELECT * FROM org_settings WHERE id = 1").fetchone()
            data = _row_to_dict(row) or {}
            return {
                "org_name": data.get("org_name", "AODLF Organization"),
                "role_labels": json.loads(data.get("role_labels_json") or json.dumps(DEFAULT_ROLE_LABELS)),
                "allow_self_signup": bool(data.get("allow_self_signup", 1)),
                "allow_client_local_models": bool(data.get("allow_client_local_models", 1)),
                "monitoring_notice": data.get("monitoring_notice", DEFAULT_MONITORING_NOTICE),
                "updated_at": data.get("updated_at"),
            }

    def update_org_settings(
        self,
        org_name: Optional[str] = None,
        role_labels: Optional[Dict[str, str]] = None,
        allow_self_signup: Optional[bool] = None,
        allow_client_local_models: Optional[bool] = None,
        monitoring_notice: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            current = self.get_org_settings()
            new_org_name = org_name.strip() if org_name is not None else current["org_name"]
            new_labels = dict(current["role_labels"])
            if role_labels is not None:
                for k in ("0", "1", "2", "3"):
                    if k in role_labels and str(role_labels[k]).strip():
                        new_labels[k] = str(role_labels[k]).strip()
            new_signup = int(bool(allow_self_signup)) if allow_self_signup is not None else int(current["allow_self_signup"])
            new_local = (
                int(bool(allow_client_local_models))
                if allow_client_local_models is not None
                else int(current["allow_client_local_models"])
            )
            new_notice = (
                monitoring_notice.strip()
                if monitoring_notice is not None
                else current["monitoring_notice"]
            )
            now = utc_now_iso()
            conn = self._connect()
            conn.execute(
                """
                UPDATE org_settings
                SET org_name = ?, role_labels_json = ?, allow_self_signup = ?,
                    allow_client_local_models = ?, monitoring_notice = ?, updated_at = ?
                WHERE id = 1
                """,
                (new_org_name, json.dumps(new_labels), new_signup, new_local, new_notice, now),
            )
            conn.commit()
            return self.get_org_settings()

    # --- Audit Logs ---

    def log_audit(
        self,
        actor_id: str,
        action: str,
        actor_email: Optional[str] = None,
        actor_level: Optional[int] = None,
        target_type: Optional[str] = None,
        target_id: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
        source: str = "web",
    ) -> int:
        with self._lock:
            conn = self._connect()
            cur = conn.execute(
                """
                INSERT INTO audit_logs (
                    timestamp, actor_id, actor_email, actor_level,
                    action, target_type, target_id, details_json, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    utc_now_iso(),
                    actor_id,
                    actor_email,
                    actor_level,
                    action,
                    target_type,
                    target_id,
                    json.dumps(details or {}),
                    source,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def list_audit_logs(
        self,
        limit: int = 100,
        action: Optional[str] = None,
        actor_id: Optional[str] = None,
        source: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            clauses: List[str] = []
            params: List[Any] = []
            if action:
                clauses.append("action = ?")
                params.append(action)
            if actor_id:
                clauses.append("actor_id = ?")
                params.append(actor_id)
            if source:
                clauses.append("source = ?")
                params.append(source)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(max(1, min(limit, 500)))
            rows = conn.execute(
                f"SELECT * FROM audit_logs {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                d = _row_to_dict(r)
                assert d is not None
                try:
                    d["details"] = json.loads(d.pop("details_json", "{}") or "{}")
                except Exception:
                    d["details"] = {}
                out.append(d)
            return out

    # --- Notifications ---

    def record_notification(
        self,
        email: str,
        kind: str,
        subject: str,
        body: str,
        user_id: Optional[str] = None,
        email_sent: bool = False,
    ) -> Dict[str, Any]:
        nid = str(uuid.uuid4())
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            conn.execute(
                """
                INSERT INTO notifications (id, user_id, email, kind, subject, body, email_sent, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (nid, user_id, email.strip().lower(), kind, subject, body, int(bool(email_sent)), now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM notifications WHERE id = ?", (nid,)).fetchone()
            return _row_to_dict(row) or {}

    def list_notifications(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                "SELECT * FROM notifications ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    # --- Users ---

    def create_user(
        self,
        email: str,
        display_name: str,
        password_hash: str,
        access_level: int,
        status: str = "active",
        auth_provider: str = "local",
    ) -> Dict[str, Any]:
        clean_email = email.strip().lower()
        clean_name = display_name.strip() or clean_email.split("@")[0]
        uid = str(uuid.uuid4())
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            if conn.execute("SELECT id FROM users WHERE email = ?", (clean_email,)).fetchone():
                raise ValueError(f"A user with email '{clean_email}' already exists.")
            conn.execute(
                """
                INSERT INTO users (
                    id, email, display_name, password_hash, access_level,
                    status, token_version, auth_provider, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                """,
                (uid, clean_email, clean_name, password_hash, int(access_level), status, auth_provider, now, now),
            )
            conn.commit()
            return self.get_user_by_id(uid)  # type: ignore[return-value]

    def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return _row_to_dict(row)

    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        clean = email.strip().lower()
        with self._lock:
            conn = self._connect()
            row = conn.execute("SELECT * FROM users WHERE email = ?", (clean,)).fetchone()
            return _row_to_dict(row)

    def list_users(self, status: Optional[str] = None, include_root: bool = False) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            clauses: List[str] = []
            params: List[Any] = []
            if not include_root:
                clauses.append("access_level > 0")
            if status:
                clauses.append("status = ?")
                params.append(status)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = conn.execute(
                f"SELECT * FROM users {where} ORDER BY access_level ASC, created_at DESC",
                params,
            ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def update_user(
        self,
        user_id: str,
        display_name: Optional[str] = None,
        access_level: Optional[int] = None,
        status: Optional[str] = None,
        bump_token: bool = False) -> Optional[Dict[str, Any]]:
        with self._lock:
            user = self.get_user_by_id(user_id)
            if not user:
                return None
            new_name = display_name.strip() if display_name is not None else user["display_name"]
            new_level = int(access_level) if access_level is not None else int(user["access_level"])
            new_status = status if status is not None else user["status"]
            new_tv = int(user["token_version"]) + (1 if bump_token else 0)
            now = utc_now_iso()
            conn = self._connect()
            conn.execute(
                """
                UPDATE users
                SET display_name = ?, access_level = ?, status = COALESCE(?, status), token_version = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_name, new_level, new_status, new_tv, now, user_id),
            )
            conn.commit()
            return self.get_user_by_id(user_id)

    def bump_token_version(self, user_id: str) -> None:
        with self._lock:
            conn = self._connect()
            conn.execute(
                "UPDATE users SET token_version = token_version + 1, updated_at = ? WHERE id = ?",
                (utc_now_iso(), user_id),
            )
            conn.commit()

    def dismiss_monitoring_notice(self, user_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            conn.execute(
                "UPDATE users SET monitoring_notice_seen = 1, updated_at = ? WHERE id = ?",
                (utc_now_iso(), user_id),
            )
            conn.commit()
            return self.get_user_by_id(user_id)

    def suspend_user(self, user_id: str, reason: str, actor_id: str) -> Optional[Dict[str, Any]]:
        now = utc_now_iso()
        clean_reason = (reason or "").strip() or "Suspended by an administrator."
        with self._lock:
            conn = self._connect()
            conn.execute(
                """
                UPDATE users
                SET status = 'suspended',
                    suspended_reason = ?,
                    suspended_at = ?,
                    suspended_by = ?,
                    token_version = token_version + 1,
                    updated_at = ?
                WHERE id = ? AND status != 'deleted'
                """,
                (clean_reason, now, actor_id, now, user_id),
            )
            conn.commit()
            return self.get_user_by_id(user_id)

    def unsuspend_user(self, user_id: str) -> Optional[Dict[str, Any]]:
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            conn.execute(
                """
                UPDATE users
                SET status = 'active',
                    suspended_reason = NULL,
                    suspended_at = NULL,
                    suspended_by = NULL,
                    updated_at = ?
                WHERE id = ? AND status IN ('suspended', 'pending')
                """,
                (now, user_id),
            )
            conn.commit()
            return self.get_user_by_id(user_id)

    def delete_user(self, user_id: str, purge_data: bool = False) -> Optional[Dict[str, Any]]:
        now = utc_now_iso()
        with self._lock:
            user = self.get_user_by_id(user_id)
            if not user:
                return None
            conn = self._connect()
            conn.execute(
                """
                UPDATE users
                SET status = 'deleted',
                    password_hash = '',
                    deleted_at = COALESCE(deleted_at, ?),
                    token_version = token_version + 1,
                    updated_at = ?
                WHERE id = ?
                """,
                (now, now, user_id),
            )
            conn.commit()
            if purge_data:
                self.purge_user_data(user_id)
            return self.get_user_by_id(user_id)

    def list_deleted_users_with_data(self) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                """
                SELECT u.*,
                    (SELECT COUNT(*) FROM chats c WHERE c.owner_id = u.id) AS chat_count,
                    (SELECT COUNT(*) FROM messages m JOIN chats c ON m.chat_id = c.id WHERE c.owner_id = u.id) AS message_count,
                    (SELECT COUNT(*) FROM workspaces w WHERE w.owner_id = u.id) AS workspace_count
                FROM users u
                WHERE u.status = 'deleted' AND u.data_purged = 0
                ORDER BY u.deleted_at DESC
                """
            ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def _remove_rag_db_files(self, base_dir: Path, scope_id: str) -> None:
        base = base_dir / f"{scope_id}.db"
        for suffix in ("", "-wal", "-shm", "-journal"):
            candidate = Path(f"{base}{suffix}")
            try:
                if candidate.exists():
                    candidate.unlink()
            except Exception:
                pass

    def _remove_chat_rag_files(self, chat_id: str) -> None:
        self._remove_rag_db_files(self.chat_rag_dir, chat_id)

    def _remove_scope_upload_dir(self, scope_type: str, scope_id: str) -> None:
        target_dir = self.uploads_dir / f"{scope_type}s" / scope_id
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)

    def purge_user_data(self, user_id: str) -> Dict[str, Any]:
        with self._lock:
            conn = self._connect()
            chat_rows = conn.execute("SELECT id FROM chats WHERE owner_id = ?", (user_id,)).fetchall()
            chat_ids = [r["id"] for r in chat_rows]

            personal_repo_rows = conn.execute(
                "SELECT id FROM repositories WHERE owner_id = ? AND is_org_repo = 0",
                (user_id,),
            ).fetchall()
            personal_repo_ids = [r["id"] for r in personal_repo_rows]

            att_rows = conn.execute("SELECT stored_path FROM attachments WHERE owner_id = ?", (user_id,)).fetchall()
            att_paths = [r["stored_path"] for r in att_rows]

            msg_count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM messages m JOIN chats c ON m.chat_id = c.id WHERE c.owner_id = ?",
                (user_id,),
            ).fetchone()
            ws_count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM workspaces WHERE owner_id = ?",
                (user_id,),
            ).fetchone()

            for rid in personal_repo_ids:
                conn.execute(
                    "DELETE FROM attachments WHERE scope_type = 'repository' AND scope_id = ?",
                    (rid,),
                )
                conn.execute("DELETE FROM repositories WHERE id = ?", (rid,))

            conn.execute("DELETE FROM repository_permissions WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM classroom_members WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM attachments WHERE owner_id = ?", (user_id,))
            conn.execute("DELETE FROM chats WHERE owner_id = ?", (user_id,))
            conn.execute("DELETE FROM workspaces WHERE owner_id = ?", (user_id,))
            conn.execute(
                "UPDATE users SET data_purged = 1, updated_at = ? WHERE id = ?",
                (utc_now_iso(), user_id),
            )
            conn.commit()

            for cid in chat_ids:
                self._remove_chat_rag_files(cid)
                self._remove_scope_upload_dir("chat", cid)

            for rid in personal_repo_ids:
                self._remove_rag_db_files(self.repo_rag_dir, rid)
                self._remove_scope_upload_dir("repository", rid)

            for raw_p in att_paths:
                try:
                    p = Path(raw_p)
                    if p.exists():
                        p.unlink()
                except Exception:
                    pass

            return {
                "user_id": user_id,
                "chats_removed": len(chat_ids),
                "messages_removed": int(msg_count_row["cnt"]) if msg_count_row else 0,
                "workspaces_removed": int(ws_count_row["cnt"]) if ws_count_row else 0,
                "repositories_removed": len(personal_repo_ids),
                "chat_ids": chat_ids,
            }

    # --- Invites ---

    def create_invite(
        self,
        email: str,
        target_access_level: int,
        invited_by: str,
        expires_days: int = INVITE_EXPIRE_DAYS,
    ) -> Dict[str, Any]:
        iid = str(uuid.uuid4())
        token = secrets.token_urlsafe(24)
        now_dt = utc_now()
        exp_dt = now_dt + timedelta(days=max(1, expires_days))
        clean_email = email.strip().lower()
        with self._lock:
            conn = self._connect()
            conn.execute(
                """
                INSERT INTO invites (id, token, email, target_access_level, invited_by, status, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (iid, token, clean_email, int(target_access_level), invited_by, exp_dt.isoformat(), now_dt.isoformat()),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM invites WHERE id = ?", (iid,)).fetchone()
            return _row_to_dict(row) or {}

    def get_invite_by_token(self, token: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            row = conn.execute("SELECT * FROM invites WHERE token = ?", (token.strip(),)).fetchone()
            inv = _row_to_dict(row)
            if not inv:
                return None
            if inv["status"] == "pending":
                try:
                    if datetime.fromisoformat(inv["expires_at"]) < utc_now():
                        conn.execute("UPDATE invites SET status = 'expired' WHERE id = ?", (inv["id"],))
                        conn.commit()
                        inv["status"] = "expired"
                except Exception:
                    pass
            return inv

    def list_invites(self) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            rows = conn.execute("SELECT * FROM invites ORDER BY created_at DESC").fetchall()
            out: List[Dict[str, Any]] = []
            now = utc_now()
            for r in rows:
                d = _row_to_dict(r)
                assert d is not None
                if d["status"] == "pending":
                    try:
                        if datetime.fromisoformat(d["expires_at"]) < now:
                            conn.execute("UPDATE invites SET status = 'expired' WHERE id = ?", (d["id"],))
                            conn.commit()
                            d["status"] = "expired"
                    except Exception:
                        pass
                out.append(d)
            return out

    def mark_invite_accepted(self, invite_id: str) -> None:
        with self._lock:
            conn = self._connect()
            conn.execute(
                "UPDATE invites SET status = 'accepted', accepted_at = ? WHERE id = ?",
                (utc_now_iso(), invite_id),
            )
            conn.commit()

    def revoke_invite(self, invite_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            conn.execute(
                "UPDATE invites SET status = 'revoked' WHERE id = ? AND status = 'pending'",
                (invite_id,),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM invites WHERE id = ?", (invite_id,)).fetchone()
            return _row_to_dict(row)

    # --- Workspaces ---

    def create_workspace(self, owner_id: str, name: str) -> Dict[str, Any]:
        wid = str(uuid.uuid4())
        now = utc_now_iso()
        clean_name = name.strip() or "Untitled Workspace"
        with self._lock:
            conn = self._connect()
            max_order_row = conn.execute(
                "SELECT COALESCE(MAX(sort_order), -1) AS m FROM workspaces WHERE owner_id = ?",
                (owner_id,),
            ).fetchone()
            next_order = (int(max_order_row["m"]) + 1) if max_order_row else 0
            conn.execute(
                """
                INSERT INTO workspaces (id, owner_id, name, sort_order, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (wid, owner_id, clean_name, next_order, now, now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM workspaces WHERE id = ?", (wid,)).fetchone()
            return _row_to_dict(row) or {}

    def list_workspaces(self, owner_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                "SELECT * FROM workspaces WHERE owner_id = ? ORDER BY sort_order ASC, created_at ASC",
                (owner_id,),
            ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def get_workspace(self, workspace_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            row = conn.execute("SELECT * FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
            return _row_to_dict(row)

    def update_workspace(self, workspace_id: str, owner_id: str, name: str) -> Optional[Dict[str, Any]]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Workspace name cannot be empty.")
        with self._lock:
            conn = self._connect()
            conn.execute(
                "UPDATE workspaces SET name = ?, updated_at = ? WHERE id = ? AND owner_id = ?",
                (clean_name, utc_now_iso(), workspace_id, owner_id),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM workspaces WHERE id = ? AND owner_id = ?",
                (workspace_id, owner_id),
            ).fetchone()
            return _row_to_dict(row)

    def delete_workspace(self, workspace_id: str, owner_id: str) -> bool:
        with self._lock:
            conn = self._connect()
            cur = conn.execute(
                "DELETE FROM workspaces WHERE id = ? AND owner_id = ?",
                (workspace_id, owner_id),
            )
            conn.commit()
            return cur.rowcount > 0

    # --- Classrooms, Memberships & Main Channel Posts ---

    def _generate_join_code(self, conn: sqlite3.Connection) -> str:
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        for _ in range(20):
            code = "".join(secrets.choice(alphabet) for _ in range(8))
            if not conn.execute("SELECT id FROM classrooms WHERE join_code = ?", (code,)).fetchone():
                return code
        return secrets.token_hex(4).upper()

    def create_classroom(
        self,
        creator_id: str,
        name: str,
        description: str = "",
        is_official: bool = False,
        workspace_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        cid = str(uuid.uuid4())
        now = utc_now_iso()
        clean_name = (name or "").strip() or "Untitled Classroom"
        clean_desc = (description or "").strip()
        with self._lock:
            conn = self._connect()
            if workspace_id:
                ws = conn.execute(
                    "SELECT id FROM workspaces WHERE id = ? AND owner_id = ?",
                    (workspace_id, creator_id),
                ).fetchone()
                if ws is None:
                    raise ValueError("Target workspace not found.")
            join_code = self._generate_join_code(conn)
            conn.execute(
                """
                INSERT INTO classrooms (id, name, description, creator_id, is_official, join_code, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cid, clean_name, clean_desc, creator_id, int(bool(is_official)), join_code, now, now),
            )
            conn.execute(
                """
                INSERT INTO classroom_members (classroom_id, user_id, member_role, workspace_id, joined_at)
                VALUES (?, ?, 'owner', ?, ?)
                """,
                (cid, creator_id, workspace_id, now),
            )
            conn.commit()
            return self.get_classroom(cid)  # type: ignore[return-value]

    def get_classroom(self, classroom_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            row = conn.execute("SELECT * FROM classrooms WHERE id = ?", (classroom_id,)).fetchone()
            return _row_to_dict(row)

    def get_classroom_by_join_code(self, join_code: str) -> Optional[Dict[str, Any]]:
        clean = (join_code or "").strip().upper()
        with self._lock:
            conn = self._connect()
            row = conn.execute("SELECT * FROM classrooms WHERE join_code = ?", (clean,)).fetchone()
            return _row_to_dict(row)

    def list_user_classrooms(self, user_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                """
                SELECT cr.*,
                    cm.member_role,
                    cm.workspace_id,
                    cm.joined_at,
                    cm.last_seen_at,
                    (SELECT COUNT(*) FROM classroom_members m2 WHERE m2.classroom_id = cr.id) AS member_count,
                    (SELECT COUNT(*) FROM chats ch WHERE ch.classroom_id = cr.id AND ch.owner_id = ?) AS chat_count,
                    (SELECT COUNT(*) FROM classroom_posts cp WHERE cp.classroom_id = cr.id) AS post_count,
                    CASE
                        WHEN cm.member_role IN ('owner', 'moderator') THEN
                            (SELECT COUNT(*) FROM attachments a WHERE a.scope_type = 'classroom' AND a.scope_id = cr.id)
                        ELSE
                            (SELECT COUNT(*) FROM attachments a WHERE a.scope_type = 'classroom' AND a.scope_id = cr.id AND a.visibility = 'visible')
                    END AS resource_count,
                    (
                        (SELECT COUNT(*) FROM classroom_posts cp
                         WHERE cp.classroom_id = cr.id AND cp.author_id != ?
                           AND cp.created_at > COALESCE(cm.last_seen_at, cm.joined_at))
                        +
                        (SELECT COUNT(*) FROM attachments a
                         WHERE a.scope_type = 'classroom' AND a.scope_id = cr.id AND a.owner_id != ?
                           AND a.created_at > COALESCE(cm.last_seen_at, cm.joined_at)
                           AND (cm.member_role IN ('owner', 'moderator') OR a.visibility = 'visible'))
                        +
                        (SELECT COUNT(*) FROM course_materials m
                         WHERE m.classroom_id = cr.id AND m.creator_id != ?
                           AND m.created_at > COALESCE(cm.last_seen_at, cm.joined_at)
                           AND (cm.member_role IN ('owner', 'moderator') OR m.visibility = 'visible'))
                        +
                        (SELECT COUNT(*) FROM messages msg
                         JOIN chats ch2 ON msg.chat_id = ch2.id
                         WHERE ch2.classroom_id = cr.id AND ch2.owner_id = ?
                           AND msg.role = 'assistant'
                           AND msg.created_at > COALESCE(cm.last_seen_at, cm.joined_at))
                    ) AS unread_count
                FROM classrooms cr
                JOIN classroom_members cm ON cr.id = cm.classroom_id
                WHERE cm.user_id = ?
                ORDER BY cr.name COLLATE NOCASE ASC
                """,
                (user_id, user_id, user_id, user_id, user_id, user_id),
            ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def mark_classroom_seen(self, classroom_id: str, user_id: str) -> None:
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            conn.execute(
                "UPDATE classroom_members SET last_seen_at = ? WHERE classroom_id = ? AND user_id = ?",
                (now, classroom_id, user_id),
            )
            conn.commit()

    def list_eligible_material_classrooms(self, user_id: str) -> List[Dict[str, Any]]:
        """Classrooms owned/moderated by user that have >=1 independent file or >=1 linked repo with >=1 file."""
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                """
                SELECT cr.*, cm.member_role
                FROM classrooms cr
                JOIN classroom_members cm ON cr.id = cm.classroom_id
                WHERE cm.user_id = ?
                  AND cm.member_role IN ('owner', 'moderator')
                  AND (
                      EXISTS (
                          SELECT 1 FROM attachments a
                          WHERE a.scope_type = 'classroom' AND a.scope_id = cr.id
                      )
                      OR EXISTS (
                          SELECT 1 FROM classroom_repositories crep
                          JOIN attachments a ON a.scope_type = 'repository' AND a.scope_id = crep.repository_id
                          WHERE crep.classroom_id = cr.id
                      )
                  )
                ORDER BY cr.name COLLATE NOCASE ASC
                """,
                (user_id,),
            ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def user_can_generate_material(self, user_id: str) -> bool:
        return len(self.list_eligible_material_classrooms(user_id)) > 0

    def get_classroom_membership(self, classroom_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            row = conn.execute(
                "SELECT * FROM classroom_members WHERE classroom_id = ? AND user_id = ?",
                (classroom_id, user_id),
            ).fetchone()
            return _row_to_dict(row)

    def add_classroom_member(
        self,
        classroom_id: str,
        user_id: str,
        member_role: str = "member",
        workspace_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        role = member_role if member_role in ("owner", "moderator", "member") else "member"
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            if workspace_id:
                ws = conn.execute(
                    "SELECT id FROM workspaces WHERE id = ? AND owner_id = ?",
                    (workspace_id, user_id),
                ).fetchone()
                if ws is None:
                    raise ValueError("Target workspace not found.")
            existing = self.get_classroom_membership(classroom_id, user_id)
            if existing:
                return existing
            conn.execute(
                """
                INSERT INTO classroom_members (classroom_id, user_id, member_role, workspace_id, joined_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (classroom_id, user_id, role, workspace_id, now, now),
            )
            conn.commit()
            return self.get_classroom_membership(classroom_id, user_id)  # type: ignore[return-value]

    def update_classroom_member_role(
        self,
        classroom_id: str,
        user_id: str,
        member_role: str,
    ) -> Optional[Dict[str, Any]]:
        if member_role not in ("moderator", "member"):
            raise ValueError("Member role must be 'moderator' or 'member'.")
        with self._lock:
            conn = self._connect()
            conn.execute(
                """
                UPDATE classroom_members
                SET member_role = ?
                WHERE classroom_id = ? AND user_id = ? AND member_role != 'owner'
                """,
                (member_role, classroom_id, user_id),
            )
            conn.commit()
            return self.get_classroom_membership(classroom_id, user_id)

    def update_classroom_member_workspace(
        self,
        classroom_id: str,
        user_id: str,
        workspace_id: Optional[str],
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            ws_val = workspace_id or None
            if ws_val is not None:
                ws = conn.execute(
                    "SELECT id FROM workspaces WHERE id = ? AND owner_id = ?",
                    (ws_val, user_id),
                ).fetchone()
                if ws is None:
                    raise ValueError("Target workspace not found.")
            conn.execute(
                "UPDATE classroom_members SET workspace_id = ? WHERE classroom_id = ? AND user_id = ?",
                (ws_val, classroom_id, user_id),
            )
            conn.commit()
            return self.get_classroom_membership(classroom_id, user_id)

    def remove_classroom_member(self, classroom_id: str, user_id: str) -> bool:
        with self._lock:
            conn = self._connect()
            cur = conn.execute(
                "DELETE FROM classroom_members WHERE classroom_id = ? AND user_id = ? AND member_role != 'owner'",
                (classroom_id, user_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def list_classroom_members(self, classroom_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                """
                SELECT cm.classroom_id, cm.user_id, cm.member_role, cm.joined_at,
                       u.email, u.display_name, u.access_level
                FROM classroom_members cm
                JOIN users u ON cm.user_id = u.id
                WHERE cm.classroom_id = ?
                ORDER BY CASE cm.member_role WHEN 'owner' THEN 0 WHEN 'moderator' THEN 1 ELSE 2 END, cm.joined_at ASC
                """,
                (classroom_id,),
            ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def update_classroom(
        self,
        classroom_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            cr = self.get_classroom(classroom_id)
            if not cr:
                return None
            new_name = name.strip() if name is not None and name.strip() else cr["name"]
            new_desc = description.strip() if description is not None else cr["description"]
            conn = self._connect()
            conn.execute(
                "UPDATE classrooms SET name = ?, description = ?, updated_at = ? WHERE id = ?",
                (new_name, new_desc, utc_now_iso(), classroom_id),
            )
            conn.commit()
            return self.get_classroom(classroom_id)

    def delete_classroom(self, classroom_id: str) -> List[str]:
        with self._lock:
            conn = self._connect()
            chat_rows = conn.execute("SELECT id FROM chats WHERE classroom_id = ?", (classroom_id,)).fetchall()
            chat_ids = [r["id"] for r in chat_rows]
            for cid in chat_ids:
                conn.execute(
                    "DELETE FROM attachments WHERE scope_type = 'chat' AND scope_id = ?",
                    (cid,),
                )
            conn.execute(
                "DELETE FROM attachments WHERE scope_type = 'classroom' AND scope_id = ?",
                (classroom_id,),
            )
            mat_rows = conn.execute("SELECT stored_path FROM course_materials WHERE classroom_id = ?", (classroom_id,)).fetchall()
            sub_rows = conn.execute("SELECT stored_path FROM assignment_submissions WHERE classroom_id = ?", (classroom_id,)).fetchall()
            conn.execute("DELETE FROM classrooms WHERE id = ?", (classroom_id,))
            conn.commit()

            for cid in chat_ids:
                self._remove_chat_rag_files(cid)
                self._remove_scope_upload_dir("chat", cid)
            self._remove_rag_db_files(self.classroom_rag_dir, classroom_id)
            self._remove_scope_upload_dir("classroom", classroom_id)
            for mr in mat_rows:
                if mr["stored_path"]:
                    Path(mr["stored_path"]).unlink(missing_ok=True)
            for sr in sub_rows:
                if sr["stored_path"]:
                    Path(sr["stored_path"]).unlink(missing_ok=True)
            mat_dir = self.materials_dir / classroom_id
            if mat_dir.exists():
                shutil.rmtree(mat_dir, ignore_errors=True)
            return chat_ids

    def list_classroom_chats(self, classroom_id: str, owner_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                """
                SELECT c.*,
                    (SELECT COUNT(*) FROM messages m WHERE m.chat_id = c.id) AS message_count
                FROM chats c
                WHERE c.classroom_id = ? AND c.owner_id = ?
                ORDER BY c.updated_at DESC
                """,
                (classroom_id, owner_id),
            ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def create_classroom_post(
        self,
        classroom_id: str,
        author_id: str,
        title: str,
        content: str,
        pinned: bool = False,
        created_by_ai: bool = False,
    ) -> Dict[str, Any]:
        pid = str(uuid.uuid4())
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            conn.execute(
                """
                INSERT INTO classroom_posts (
                    id, classroom_id, author_id, title, content, pinned, created_by_ai, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, classroom_id, author_id, (title or "").strip(), content.strip(), int(bool(pinned)), int(bool(created_by_ai)), now, now),
            )
            conn.execute("UPDATE classrooms SET updated_at = ? WHERE id = ?", (now, classroom_id))
            conn.commit()
            row = conn.execute(
                """
                SELECT cp.*, u.display_name AS author_name, u.email AS author_email
                FROM classroom_posts cp
                JOIN users u ON cp.author_id = u.id
                WHERE cp.id = ?
                """,
                (pid,),
            ).fetchone()
            return _row_to_dict(row) or {}

    def list_classroom_posts(self, classroom_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                """
                SELECT cp.*, u.display_name AS author_name, u.email AS author_email
                FROM classroom_posts cp
                JOIN users u ON cp.author_id = u.id
                WHERE cp.classroom_id = ?
                ORDER BY cp.pinned DESC, cp.created_at DESC
                """,
                (classroom_id,),
            ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def update_classroom_post(
        self,
        post_id: str,
        classroom_id: str,
        title: Optional[str] = None,
        content: Optional[str] = None,
        pinned: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            row = conn.execute(
                "SELECT * FROM classroom_posts WHERE id = ? AND classroom_id = ?",
                (post_id, classroom_id),
            ).fetchone()
            if not row:
                return None
            existing = _row_to_dict(row)
            assert existing is not None
            new_title = title.strip() if title is not None else existing["title"]
            new_content = content.strip() if content is not None else existing["content"]
            new_pinned = int(bool(pinned)) if pinned is not None else existing["pinned"]
            conn.execute(
                """
                UPDATE classroom_posts
                SET title = ?, content = ?, pinned = ?, updated_at = ?
                WHERE id = ? AND classroom_id = ?
                """,
                (new_title, new_content, new_pinned, utc_now_iso(), post_id, classroom_id),
            )
            conn.commit()
            updated_row = conn.execute(
                """
                SELECT cp.*, u.display_name AS author_name, u.email AS author_email
                FROM classroom_posts cp
                JOIN users u ON cp.author_id = u.id
                WHERE cp.id = ?
                """,
                (post_id,),
            ).fetchone()
            return _row_to_dict(updated_row)

    def delete_classroom_post(self, post_id: str, classroom_id: str) -> bool:
        with self._lock:
            conn = self._connect()
            cur = conn.execute(
                "DELETE FROM classroom_posts WHERE id = ? AND classroom_id = ?",
                (post_id, classroom_id),
            )
            conn.commit()
            return cur.rowcount > 0

    # --- Chats & Messages ---

    def find_duplicate_chat_title(
        self,
        owner_id: str,
        title: str,
        exclude_chat_id: Optional[str] = None,
    ) -> bool:
        clean = (title or "").strip().lower()
        if not clean:
            return False
        with self._lock:
            conn = self._connect()
            if exclude_chat_id:
                row = conn.execute(
                    "SELECT 1 FROM chats WHERE owner_id = ? AND LOWER(TRIM(title)) = ? AND id != ? LIMIT 1",
                    (owner_id, clean, exclude_chat_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT 1 FROM chats WHERE owner_id = ? AND LOWER(TRIM(title)) = ? LIMIT 1",
                    (owner_id, clean),
                ).fetchone()
            return row is not None

    def resolve_unique_chat_title(
        self,
        owner_id: str,
        base_title: str,
        exclude_chat_id: Optional[str] = None,
    ) -> str:
        raw = (base_title or "").strip() or "New Conversation"
        with self._lock:
            conn = self._connect()
            if exclude_chat_id:
                rows = conn.execute(
                    "SELECT title FROM chats WHERE owner_id = ? AND id != ?",
                    (owner_id, exclude_chat_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT title FROM chats WHERE owner_id = ?",
                    (owner_id,),
                ).fetchall()
            existing_lower = {
                str(r["title"]).strip().lower()
                for r in rows
                if r["title"] is not None
            }
            if raw.lower() not in existing_lower:
                return raw
            stem = re.sub(r"\s+\(\d+\)$", "", raw).strip() or raw
            n = 2
            while True:
                cand = f"{stem} ({n})"
                if cand.lower() not in existing_lower:
                    return cand
                n += 1

    def resolve_fork_title(self, owner_id: str, original_title: str) -> str:
        raw = (original_title or "").strip() or "New Conversation"
        stem = re.sub(r"\s+-\s+FORK(?:\s+\(\d+\))?$", "", raw, flags=re.IGNORECASE).strip() or raw
        with self._lock:
            conn = self._connect()
            rows = conn.execute("SELECT title FROM chats WHERE owner_id = ?", (owner_id,)).fetchall()
            existing_lower = {
                str(r["title"]).strip().lower()
                for r in rows
                if r["title"] is not None
            }
            first_cand = f"{stem} - FORK"
            if first_cand.lower() not in existing_lower:
                return first_cand
            n = 2
            while True:
                cand = f"{stem} - FORK ({n})"
                if cand.lower() not in existing_lower:
                    return cand
                n += 1

    def create_chat(
        self,
        owner_id: str,
        title: str = "New Conversation",
        mode: str = "exploration",
        workspace_id: Optional[str] = None,
        classroom_id: Optional[str] = None,
        provider_id: str = "ollama",
        model_override: Optional[str] = None,
        auto_deduplicate: bool = True,
    ) -> Dict[str, Any]:
        cid = str(uuid.uuid4())
        now = utc_now_iso()
        clean_mode = "classroom" if classroom_id else (mode if mode in ("exploration", "classroom") else "exploration")
        clean_title = (title or "").strip() or "New Conversation"
        with self._lock:
            if auto_deduplicate:
                clean_title = self.resolve_unique_chat_title(owner_id, clean_title)
            conn = self._connect()
            if workspace_id:
                ws = conn.execute(
                    "SELECT id FROM workspaces WHERE id = ? AND owner_id = ?",
                    (workspace_id, owner_id),
                ).fetchone()
                if ws is None:
                    raise ValueError("Target workspace not found.")
            if classroom_id:
                mem = self.get_classroom_membership(classroom_id, owner_id)
                if mem is None:
                    raise ValueError("Classroom membership required.")
            conn.execute(
                """
                INSERT INTO chats (
                    id, owner_id, workspace_id, classroom_id, title, mode,
                    provider_id, model_override, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cid, owner_id, workspace_id, classroom_id, clean_title, clean_mode, provider_id, model_override, now, now),
            )
            conn.commit()
            return self.get_chat(cid)  # type: ignore[return-value]

    def list_chats(self, owner_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                """
                SELECT c.*,
                    (SELECT COUNT(*) FROM messages m WHERE m.chat_id = c.id) AS message_count
                FROM chats c
                WHERE c.owner_id = ?
                ORDER BY c.updated_at DESC
                """,
                (owner_id,),
            ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def get_chat(self, chat_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            row = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
            return _row_to_dict(row)

    def update_chat(
        self,
        chat_id: str,
        owner_id: str,
        title: Any = _UNSET,
        mode: Any = _UNSET,
        workspace_id: Any = _UNSET,
        provider_id: Any = _UNSET,
        model_override: Any = _UNSET,
        auto_deduplicate: bool = False,
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            chat = self.get_chat(chat_id)
            if not chat or chat["owner_id"] != owner_id:
                return None

            if title is _UNSET:
                new_title = chat["title"]
            else:
                candidate = (title or "").strip() or chat["title"]
                new_title = (
                    self.resolve_unique_chat_title(owner_id, candidate, exclude_chat_id=chat_id)
                    if auto_deduplicate
                    else candidate
                )
            new_mode = chat["mode"] if mode is _UNSET else (mode if mode in ("exploration", "classroom") else chat["mode"])
            if workspace_id is _UNSET:
                new_ws = chat["workspace_id"]
            else:
                new_ws = workspace_id or None
                if new_ws is not None:
                    conn = self._connect()
                    ws = conn.execute(
                        "SELECT id FROM workspaces WHERE id = ? AND owner_id = ?",
                        (new_ws, owner_id),
                    ).fetchone()
                    if ws is None:
                        raise ValueError("Target workspace not found.")

            new_provider = chat["provider_id"] if provider_id is _UNSET else (provider_id or chat["provider_id"])
            new_override = chat["model_override"] if model_override is _UNSET else (model_override or None)

            conn = self._connect()
            conn.execute(
                """
                UPDATE chats
                SET title = ?, mode = ?, workspace_id = ?, provider_id = ?, model_override = ?, updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (new_title, new_mode, new_ws, new_provider, new_override, utc_now_iso(), chat_id, owner_id),
            )
            conn.commit()
            return self.get_chat(chat_id)

    def delete_chat(self, chat_id: str, owner_id: str) -> bool:
        with self._lock:
            conn = self._connect()
            cur = conn.execute(
                "DELETE FROM chats WHERE id = ? AND owner_id = ?",
                (chat_id, owner_id),
            )
            if cur.rowcount > 0:
                conn.execute(
                    "DELETE FROM attachments WHERE scope_type = 'chat' AND scope_id = ?",
                    (chat_id,),
                )
            conn.commit()
            if cur.rowcount > 0:
                self._remove_chat_rag_files(chat_id)
                self._remove_scope_upload_dir("chat", chat_id)
                return True
            return False

    # --- Attachments (Chats & Future Repositories) ---

    def create_attachment(
        self,
        owner_id: str,
        scope_type: str,
        scope_id: str,
        original_filename: str,
        stored_path: str,
        content_type: Optional[str],
        size_bytes: int,
        is_image: bool,
        rag_indexed: bool = False,
        visibility: str = "visible",
    ) -> Dict[str, Any]:
        aid = str(uuid.uuid4())
        now = utc_now_iso()
        vis = visibility if visibility in ("visible", "hidden") else "visible"
        with self._lock:
            conn = self._connect()
            conn.execute(
                """
                INSERT INTO attachments (
                    id, owner_id, scope_type, scope_id, original_filename,
                    stored_path, content_type, size_bytes, is_image, rag_indexed, visibility, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    aid,
                    owner_id,
                    scope_type,
                    scope_id,
                    original_filename,
                    stored_path,
                    content_type,
                    int(size_bytes),
                    int(bool(is_image)),
                    int(bool(rag_indexed)),
                    vis,
                    now,
                ),
            )
            if scope_type == "classroom":
                conn.execute("UPDATE classrooms SET updated_at = ? WHERE id = ?", (now, scope_id))
            conn.commit()
            return self.get_attachment(aid)  # type: ignore[return-value]

    def get_attachment(self, attachment_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            row = conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
            return _row_to_dict(row)

    def list_attachments(
        self,
        scope_type: str,
        scope_id: str,
        include_hidden: bool = True,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            if include_hidden:
                rows = conn.execute(
                    "SELECT * FROM attachments WHERE scope_type = ? AND scope_id = ? ORDER BY created_at DESC",
                    (scope_type, scope_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM attachments WHERE scope_type = ? AND scope_id = ? AND visibility = 'visible' ORDER BY created_at DESC",
                    (scope_type, scope_id),
                ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def update_attachment_visibility(self, attachment_id: str, visibility: str) -> Optional[Dict[str, Any]]:
        if visibility not in ("visible", "hidden"):
            raise ValueError("Visibility must be 'visible' or 'hidden'.")
        with self._lock:
            conn = self._connect()
            conn.execute(
                "UPDATE attachments SET visibility = ? WHERE id = ?",
                (visibility, attachment_id),
            )
            conn.commit()
            return self.get_attachment(attachment_id)

    def mark_attachment_indexed(self, attachment_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            conn.execute(
                "UPDATE attachments SET rag_indexed = 1 WHERE id = ?",
                (attachment_id,),
            )
            conn.commit()
            return self.get_attachment(attachment_id)

    def set_attachment_rag_doc_id(self, attachment_id: str, doc_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            conn.execute(
                "UPDATE attachments SET rag_indexed = 1, rag_doc_id = ? WHERE id = ?",
                (doc_id, attachment_id),
            )
            conn.commit()
            return self.get_attachment(attachment_id)

    # --- Repositories (Shared Resource Collections) ---

    def create_repository(
        self,
        owner_id: str,
        name: str,
        description: str = "",
        sensitivity: str = "restricted",
        is_org_repo: bool = False,
    ) -> Dict[str, Any]:
        rid = str(uuid.uuid4())
        now = utc_now_iso()
        clean_name = (name or "").strip() or "Untitled Repository"
        clean_desc = (description or "").strip()
        clean_sens = sensitivity if sensitivity in ("restricted", "general") else "restricted"
        with self._lock:
            conn = self._connect()
            conn.execute(
                """
                INSERT INTO repositories (id, owner_id, name, description, sensitivity, is_org_repo, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (rid, owner_id, clean_name, clean_desc, clean_sens, int(bool(is_org_repo)), now, now),
            )
            conn.execute(
                """
                INSERT INTO repository_permissions (repository_id, user_id, permission, granted_at)
                VALUES (?, ?, 'owner', ?)
                """,
                (rid, owner_id, now),
            )
            conn.commit()
            return self.get_repository(rid)  # type: ignore[return-value]

    def get_repository(self, repo_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            row = conn.execute(
                """
                SELECT r.*, u.email AS owner_email, u.display_name AS owner_name, u.access_level AS owner_access_level
                FROM repositories r
                JOIN users u ON r.owner_id = u.id
                WHERE r.id = ?
                """,
                (repo_id,),
            ).fetchone()
            return _row_to_dict(row)

    def get_repository_permission(self, repo_id: str, user_id: str) -> Optional[str]:
        with self._lock:
            conn = self._connect()
            row = conn.execute(
                "SELECT permission FROM repository_permissions WHERE repository_id = ? AND user_id = ?",
                (repo_id, user_id),
            ).fetchone()
            return row["permission"] if row else None

    def list_user_repositories(self, user_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                """
                SELECT r.*,
                    rp.permission,
                    rp.granted_at,
                    u.email AS owner_email,
                    u.display_name AS owner_name,
                    u.access_level AS owner_access_level,
                    CASE
                        WHEN rp.permission IN ('owner', 'edit') THEN
                            (SELECT COUNT(*) FROM attachments a WHERE a.scope_type = 'repository' AND a.scope_id = r.id)
                        ELSE
                            (SELECT COUNT(*) FROM attachments a WHERE a.scope_type = 'repository' AND a.scope_id = r.id AND a.visibility = 'visible')
                    END AS item_count,
                    (SELECT COUNT(*) FROM classroom_repositories cr WHERE cr.repository_id = r.id) AS linked_classroom_count
                FROM repositories r
                JOIN repository_permissions rp ON r.id = rp.repository_id
                JOIN users u ON r.owner_id = u.id
                WHERE rp.user_id = ?
                ORDER BY r.name COLLATE NOCASE ASC
                """,
                (user_id,),
            ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def set_repository_permission(self, repo_id: str, user_id: str, permission: str) -> Dict[str, Any]:
        if permission not in ("edit", "view"):
            raise ValueError("Permission must be 'edit' or 'view'.")
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            existing = self.get_repository_permission(repo_id, user_id)
            if existing == "owner":
                raise ValueError("Cannot change permission of repository owner.")
            conn.execute(
                """
                INSERT INTO repository_permissions (repository_id, user_id, permission, granted_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(repository_id, user_id) DO UPDATE SET permission = excluded.permission, granted_at = excluded.granted_at
                """,
                (repo_id, user_id, permission, now),
            )
            conn.commit()
            return {"repository_id": repo_id, "user_id": user_id, "permission": permission, "granted_at": now}

    def remove_repository_permission(self, repo_id: str, user_id: str) -> bool:
        with self._lock:
            conn = self._connect()
            cur = conn.execute(
                "DELETE FROM repository_permissions WHERE repository_id = ? AND user_id = ? AND permission != 'owner'",
                (repo_id, user_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def list_repository_permissions(self, repo_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                """
                SELECT rp.repository_id, rp.user_id, rp.permission, rp.granted_at,
                       u.email, u.display_name, u.access_level
                FROM repository_permissions rp
                JOIN users u ON rp.user_id = u.id
                WHERE rp.repository_id = ?
                ORDER BY CASE rp.permission WHEN 'owner' THEN 0 WHEN 'edit' THEN 1 ELSE 2 END, rp.granted_at ASC
                """,
                (repo_id,),
            ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def update_repository(
        self,
        repo_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        sensitivity: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            repo = self.get_repository(repo_id)
            if not repo:
                return None
            new_name = name.strip() if name is not None and name.strip() else repo["name"]
            new_desc = description.strip() if description is not None else repo["description"]
            new_sens = sensitivity if sensitivity in ("restricted", "general") else repo["sensitivity"]
            conn = self._connect()
            conn.execute(
                "UPDATE repositories SET name = ?, description = ?, sensitivity = ?, updated_at = ? WHERE id = ?",
                (new_name, new_desc, new_sens, utc_now_iso(), repo_id),
            )
            conn.commit()
            return self.get_repository(repo_id)

    def delete_repository(self, repo_id: str) -> bool:
        with self._lock:
            conn = self._connect()
            conn.execute("DELETE FROM attachments WHERE scope_type = 'repository' AND scope_id = ?", (repo_id,))
            cur = conn.execute("DELETE FROM repositories WHERE id = ?", (repo_id,))
            conn.commit()
            if cur.rowcount > 0:
                self._remove_rag_db_files(self.repo_rag_dir, repo_id)
                self._remove_scope_upload_dir("repository", repo_id)
                return True
            return False

    def link_repository_to_classroom(self, classroom_id: str, repo_id: str, linked_by: str) -> Dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            conn.execute(
                """
                INSERT OR IGNORE INTO classroom_repositories (classroom_id, repository_id, linked_by, linked_at)
                VALUES (?, ?, ?, ?)
                """,
                (classroom_id, repo_id, linked_by, now),
            )
            conn.commit()
            return {"classroom_id": classroom_id, "repository_id": repo_id, "linked_by": linked_by, "linked_at": now}

    def unlink_repository_from_classroom(self, classroom_id: str, repo_id: str) -> bool:
        with self._lock:
            conn = self._connect()
            cur = conn.execute(
                "DELETE FROM classroom_repositories WHERE classroom_id = ? AND repository_id = ?",
                (classroom_id, repo_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def list_classroom_repositories(self, classroom_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                """
                SELECT r.*, cr.linked_by, cr.linked_at,
                       u.email AS owner_email, u.display_name AS owner_name, u.access_level AS owner_access_level
                FROM classroom_repositories cr
                JOIN repositories r ON cr.repository_id = r.id
                JOIN users u ON r.owner_id = u.id
                WHERE cr.classroom_id = ?
                ORDER BY cr.linked_at DESC
                """,
                (classroom_id,),
            ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def link_repository_to_chat(self, chat_id: str, repo_id: str, linked_by: str) -> Dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            conn.execute(
                """
                INSERT OR IGNORE INTO chat_repositories (chat_id, repository_id, linked_by, linked_at)
                VALUES (?, ?, ?, ?)
                """,
                (chat_id, repo_id, linked_by, now),
            )
            conn.commit()
            return {"chat_id": chat_id, "repository_id": repo_id, "linked_by": linked_by, "linked_at": now}

    def unlink_repository_from_chat(self, chat_id: str, repo_id: str) -> bool:
        with self._lock:
            conn = self._connect()
            cur = conn.execute(
                "DELETE FROM chat_repositories WHERE chat_id = ? AND repository_id = ?",
                (chat_id, repo_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def list_chat_repositories(self, chat_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                """
                SELECT r.*, chr.linked_by, chr.linked_at,
                       u.email AS owner_email, u.display_name AS owner_name, u.access_level AS owner_access_level
                FROM chat_repositories chr
                JOIN repositories r ON chr.repository_id = r.id
                JOIN users u ON r.owner_id = u.id
                WHERE chr.chat_id = ?
                ORDER BY chr.linked_at DESC
                """,
                (chat_id,),
            ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def delete_attachment(self, attachment_id: str, owner_id: Optional[str] = None) -> bool:
        with self._lock:
            att = self.get_attachment(attachment_id)
            if not att:
                return False
            if owner_id is not None and att["owner_id"] != owner_id:
                return False
            conn = self._connect()
            cur = conn.execute("DELETE FROM attachments WHERE id = ?", (attachment_id,))
            conn.commit()
            if cur.rowcount > 0:
                try:
                    p = Path(att["stored_path"])
                    if p.exists():
                        p.unlink()
                except Exception:
                    pass
                return True
            return False

    @staticmethod
    def _decode_message_row(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        d = _row_to_dict(row) or {}
        try:
            d["metadata"] = json.loads(d.pop("metadata_json", "{}") or "{}")
        except Exception:
            d["metadata"] = {}
        return d

    def get_message(self, message_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
            return self._decode_message_row(row)

    def add_message(
        self,
        chat_id: str,
        turn_index: int,
        role: str,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
        parent_message_id: Any = _UNSET,
    ) -> Dict[str, Any]:
        mid = str(uuid.uuid4())
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            if parent_message_id is _UNSET:
                active = self.list_active_messages(chat_id)
                resolved_parent: Optional[str] = active[-1]["id"] if active else None
            else:
                resolved_parent = parent_message_id

            if resolved_parent is None:
                row = conn.execute(
                    "SELECT COALESCE(MAX(branch_order), 0) AS m FROM messages WHERE chat_id = ? AND parent_message_id IS NULL",
                    (chat_id,),
                ).fetchone()
            else:
                parent_row = conn.execute(
                    "SELECT id FROM messages WHERE id = ? AND chat_id = ?",
                    (resolved_parent, chat_id),
                ).fetchone()
                if parent_row is None:
                    raise ValueError("Parent message not found in this chat.")
                row = conn.execute(
                    "SELECT COALESCE(MAX(branch_order), 0) AS m FROM messages WHERE chat_id = ? AND parent_message_id = ?",
                    (chat_id, resolved_parent),
                ).fetchone()
            branch_order = int(row["m"]) + 1 if row else 1

            conn.execute(
                """
                INSERT INTO messages (
                    id, chat_id, turn_index, role, content, metadata_json,
                    parent_message_id, branch_order, active_child_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (mid, chat_id, int(turn_index), role, content, json.dumps(metadata or {}), resolved_parent, branch_order, now),
            )
            if resolved_parent is None:
                conn.execute(
                    "UPDATE chats SET active_root_id = ?, updated_at = ? WHERE id = ?",
                    (mid, now, chat_id),
                )
            else:
                conn.execute(
                    "UPDATE messages SET active_child_id = ? WHERE id = ? AND chat_id = ?",
                    (mid, resolved_parent, chat_id),
                )
                conn.execute(
                    "UPDATE chats SET updated_at = ? WHERE id = ?",
                    (now, chat_id),
                )
            conn.commit()
            return self.get_message(mid) or {}

    def _load_chat_tree(self, chat_id: str) -> Tuple[Optional[str], Dict[str, Dict[str, Any]], Dict[Optional[str], List[Dict[str, Any]]]]:
        conn = self._connect()
        chat_row = conn.execute("SELECT active_root_id FROM chats WHERE id = ?", (chat_id,)).fetchone()
        active_root_id = chat_row["active_root_id"] if chat_row else None
        rows = conn.execute(
            "SELECT * FROM messages WHERE chat_id = ? ORDER BY branch_order ASC, created_at ASC, rowid ASC",
            (chat_id,),
        ).fetchall()
        by_id: Dict[str, Dict[str, Any]] = {}
        children_map: Dict[Optional[str], List[Dict[str, Any]]] = {}
        for r in rows:
            d = self._decode_message_row(r)
            assert d is not None
            by_id[d["id"]] = d
            pid = d.get("parent_message_id")
            children_map.setdefault(pid, []).append(d)
        return active_root_id, by_id, children_map

    def list_active_messages(self, chat_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            active_root_id, by_id, children_map = self._load_chat_tree(chat_id)
            if not by_id:
                return []

            desc_cache: Dict[str, int] = {}

            def _count_desc(nid: str, visiting: set) -> int:
                if nid in desc_cache:
                    return desc_cache[nid]
                if nid in visiting:
                    return 0
                visiting.add(nid)
                total = 0
                for ch in children_map.get(nid, []):
                    total += 1 + _count_desc(ch["id"], visiting)
                visiting.remove(nid)
                desc_cache[nid] = total
                return total

            for nid in list(by_id.keys()):
                _count_desc(nid, set())

            roots = children_map.get(None, [])
            if not roots:
                return []

            root_ids = {r["id"] for r in roots}
            cur_id: Optional[str] = active_root_id if active_root_id in root_ids else roots[-1]["id"]
            out: List[Dict[str, Any]] = []
            visited = set()

            while cur_id and cur_id in by_id and cur_id not in visited:
                visited.add(cur_id)
                node = dict(by_id[cur_id])
                pid = node.get("parent_message_id")
                siblings = children_map.get(pid, [node])
                sib_idx = next((i for i, s in enumerate(siblings) if s["id"] == cur_id), 0)
                node["branch_index"] = sib_idx + 1
                node["branch_count"] = len(siblings)
                node["prev_sibling_id"] = siblings[sib_idx - 1]["id"] if sib_idx > 0 else None
                node["next_sibling_id"] = siblings[sib_idx + 1]["id"] if sib_idx + 1 < len(siblings) else None
                node["descendant_count"] = desc_cache.get(cur_id, 0)
                out.append(node)

                kids = children_map.get(cur_id, [])
                if not kids:
                    break
                kid_ids = {k["id"] for k in kids}
                next_id = node.get("active_child_id")
                cur_id = next_id if next_id in kid_ids else kids[-1]["id"]

            return out

    def list_messages(self, chat_id: str) -> List[Dict[str, Any]]:
        return self.list_active_messages(chat_id)

    def get_ancestor_path(self, chat_id: str, message_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            _, by_id, _ = self._load_chat_tree(chat_id)
            if message_id not in by_id:
                raise ValueError("Target message not found in this chat.")
            chain: List[Dict[str, Any]] = []
            cur_id: Optional[str] = message_id
            seen = set()
            while cur_id and cur_id in by_id and cur_id not in seen:
                seen.add(cur_id)
                node = dict(by_id[cur_id])
                chain.append(node)
                cur_id = node.get("parent_message_id")
            chain.reverse()
            return chain

    def select_branch(self, chat_id: str, owner_id: str, target_message_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            chat = self.get_chat(chat_id)
            if not chat or chat["owner_id"] != owner_id:
                raise ValueError("Chat not found or access denied.")
            chain = self.get_ancestor_path(chat_id, target_message_id)
            conn = self._connect()
            conn.execute("UPDATE chats SET active_root_id = ? WHERE id = ?", (chain[0]["id"], chat_id))
            for i in range(len(chain) - 1):
                conn.execute(
                    "UPDATE messages SET active_child_id = ? WHERE id = ? AND chat_id = ?",
                    (chain[i + 1]["id"], chain[i]["id"], chat_id),
                )
            conn.commit()
            return self.list_active_messages(chat_id)

    def delete_message_subtree(self, chat_id: str, owner_id: str, message_id: str) -> Dict[str, Any]:
        with self._lock:
            chat = self.get_chat(chat_id)
            if not chat or chat["owner_id"] != owner_id:
                raise ValueError("Chat not found or access denied.")
            _, by_id, children_map = self._load_chat_tree(chat_id)
            if message_id not in by_id:
                raise ValueError("Message not found in this chat.")

            target = by_id[message_id]
            parent_id = target.get("parent_message_id")
            old_siblings = children_map.get(parent_id, [])
            old_idx = next((i for i, s in enumerate(old_siblings) if s["id"] == message_id), 0)
            rem_siblings = [s for s in old_siblings if s["id"] != message_id]
            if rem_siblings:
                new_active_sib: Optional[str] = rem_siblings[old_idx - 1]["id"] if old_idx > 0 else rem_siblings[0]["id"]
            else:
                new_active_sib = None

            to_delete: List[str] = []
            stack = [message_id]
            seen = set()
            while stack:
                nid = stack.pop()
                if nid in seen:
                    continue
                seen.add(nid)
                to_delete.append(nid)
                for ch in children_map.get(nid, []):
                    stack.append(ch["id"])

            conn = self._connect()
            placeholders = ",".join("?" for _ in to_delete)
            conn.execute(
                f"DELETE FROM messages WHERE chat_id = ? AND id IN ({placeholders})",
                (chat_id, *to_delete),
            )
            for idx, sib in enumerate(rem_siblings, start=1):
                conn.execute(
                    "UPDATE messages SET branch_order = ? WHERE id = ? AND chat_id = ?",
                    (idx, sib["id"], chat_id),
                )
            now = utc_now_iso()
            if parent_id is None:
                conn.execute(
                    "UPDATE chats SET active_root_id = ?, updated_at = ? WHERE id = ?",
                    (new_active_sib, now, chat_id),
                )
            else:
                conn.execute(
                    "UPDATE messages SET active_child_id = ? WHERE id = ? AND chat_id = ?",
                    (new_active_sib, parent_id, chat_id),
                )
                conn.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (now, chat_id))
            conn.commit()
            return {"deleted_count": len(to_delete), "messages": self.list_active_messages(chat_id)}

    def _clone_chat_resources(self, source_chat_id: str, new_chat_id: str, owner_id: str) -> Dict[str, str]:
        """Copies linked repositories, chat-level attachment files, and chat-local RAG DB to a new chat."""
        conn = self._connect()
        now = utc_now_iso()

        # 1. Linked repositories
        repo_rows = conn.execute(
            "SELECT repository_id FROM chat_repositories WHERE chat_id = ?",
            (source_chat_id,),
        ).fetchall()
        for rr in repo_rows:
            conn.execute(
                """
                INSERT OR IGNORE INTO chat_repositories (chat_id, repository_id, linked_by, linked_at)
                VALUES (?, ?, ?, ?)
                """,
                (new_chat_id, rr["repository_id"], owner_id, now),
            )

        # 2. Chat-scoped attachments (independent copies on disk)
        att_id_map: Dict[str, str] = {}
        atts = self.list_attachments(scope_type="chat", scope_id=source_chat_id)
        for att in atts:
            new_aid = str(uuid.uuid4())
            src_path = Path(att["stored_path"])
            dest_path_str = att["stored_path"]
            if src_path.exists() and src_path.is_file():
                dest_dir = self.uploads_dir / "chats" / new_chat_id
                dest_dir.mkdir(parents=True, exist_ok=True)
                safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(att["original_filename"]).name).strip("._") or "file"
                dest_path = (dest_dir / f"{uuid.uuid4().hex[:12]}_{safe_name}").resolve()
                shutil.copy2(src_path, dest_path)
                dest_path_str = str(dest_path)
            conn.execute(
                """
                INSERT INTO attachments (
                    id, owner_id, scope_type, scope_id, original_filename,
                    stored_path, content_type, size_bytes, is_image, rag_indexed,
                    rag_doc_id, visibility, created_at
                ) VALUES (?, ?, 'chat', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_aid,
                    owner_id,
                    new_chat_id,
                    att["original_filename"],
                    dest_path_str,
                    att.get("content_type"),
                    int(att.get("size_bytes") or 0),
                    int(bool(att.get("is_image"))),
                    int(bool(att.get("rag_indexed"))),
                    att.get("rag_doc_id"),
                    att.get("visibility") or "visible",
                    now,
                ),
            )
            att_id_map[att["id"]] = new_aid

        # 3. Chat-local SQLite RAG database copy
        src_rag = self.chat_rag_dir / f"{source_chat_id}.db"
        if src_rag.exists():
            dst_rag = self.chat_rag_dir / f"{new_chat_id}.db"
            dst_rag.parent.mkdir(parents=True, exist_ok=True)
            src_c = sqlite3.connect(str(src_rag))
            dst_c = sqlite3.connect(str(dst_rag))
            try:
                src_c.backup(dst_c)
            finally:
                dst_c.close()
                src_c.close()

        conn.commit()
        return att_id_map

    def fork_chat(self, source_chat_id: str, owner_id: str, target_message_id: str) -> Dict[str, Any]:
        with self._lock:
            src_chat = self.get_chat(source_chat_id)
            if not src_chat or src_chat["owner_id"] != owner_id:
                raise ValueError("Source chat not found or access denied.")
            ancestors = self.get_ancestor_path(source_chat_id, target_message_id)
            fork_title = self.resolve_fork_title(owner_id, src_chat["title"])

            new_chat = self.create_chat(
                owner_id=owner_id,
                title=fork_title,
                mode=src_chat["mode"],
                workspace_id=src_chat.get("workspace_id"),
                classroom_id=src_chat.get("classroom_id"),
                provider_id=src_chat.get("provider_id") or "ollama",
                model_override=src_chat.get("model_override"),
                auto_deduplicate=False,
            )
            new_cid = new_chat["id"]
            att_map = self._clone_chat_resources(source_chat_id, new_cid, owner_id)

            conn = self._connect()
            prev_new_id: Optional[str] = None
            new_ids: List[str] = []
            for m in ancestors:
                new_mid = str(uuid.uuid4())
                new_ids.append(new_mid)
                meta = dict(m.get("metadata") or {})
                if meta.get("attachment_id") in att_map:
                    meta["attachment_id"] = att_map[meta["attachment_id"]]
                conn.execute(
                    """
                    INSERT INTO messages (
                        id, chat_id, turn_index, role, content, metadata_json,
                        parent_message_id, branch_order, active_child_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, NULL, ?)
                    """,
                    (
                        new_mid,
                        new_cid,
                        int(m.get("turn_index") or 1),
                        m["role"],
                        m["content"],
                        json.dumps(meta),
                        prev_new_id,
                        m.get("created_at") or utc_now_iso(),
                    ),
                )
                if prev_new_id is not None:
                    conn.execute(
                        "UPDATE messages SET active_child_id = ? WHERE id = ?",
                        (new_mid, prev_new_id),
                    )
                prev_new_id = new_mid

            if new_ids:
                conn.execute(
                    "UPDATE chats SET active_root_id = ?, updated_at = ? WHERE id = ?",
                    (new_ids[0], utc_now_iso(), new_cid),
                )
            conn.commit()
            return {**(self.get_chat(new_cid) or new_chat), "messages": self.list_active_messages(new_cid)}

    def duplicate_chat(self, source_chat_id: str, owner_id: str) -> Dict[str, Any]:
        with self._lock:
            src_chat = self.get_chat(source_chat_id)
            if not src_chat or src_chat["owner_id"] != owner_id:
                raise ValueError("Source chat not found or access denied.")
            dup_title = self.resolve_unique_chat_title(owner_id, src_chat["title"])

            new_chat = self.create_chat(
                owner_id=owner_id,
                title=dup_title,
                mode=src_chat["mode"],
                workspace_id=src_chat.get("workspace_id"),
                classroom_id=src_chat.get("classroom_id"),
                provider_id=src_chat.get("provider_id") or "ollama",
                model_override=src_chat.get("model_override"),
                auto_deduplicate=False,
            )
            new_cid = new_chat["id"]
            att_map = self._clone_chat_resources(source_chat_id, new_cid, owner_id)

            active_root_id, by_id, _ = self._load_chat_tree(source_chat_id)
            conn = self._connect()
            all_rows = conn.execute(
                "SELECT * FROM messages WHERE chat_id = ? ORDER BY turn_index ASC, branch_order ASC, created_at ASC, rowid ASC",
                (source_chat_id,),
            ).fetchall()
            old_msgs = [self._decode_message_row(r) for r in all_rows if r is not None]
            id_map: Dict[str, str] = {m["id"]: str(uuid.uuid4()) for m in old_msgs if m is not None}

            for m in old_msgs:
                if not m:
                    continue
                new_mid = id_map[m["id"]]
                new_parent = id_map.get(m.get("parent_message_id")) if m.get("parent_message_id") else None
                new_active_child = id_map.get(m.get("active_child_id")) if m.get("active_child_id") else None
                meta = dict(m.get("metadata") or {})
                if meta.get("attachment_id") in att_map:
                    meta["attachment_id"] = att_map[meta["attachment_id"]]
                conn.execute(
                    """
                    INSERT INTO messages (
                        id, chat_id, turn_index, role, content, metadata_json,
                        parent_message_id, branch_order, active_child_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_mid,
                        new_cid,
                        int(m.get("turn_index") or 1),
                        m["role"],
                        m["content"],
                        json.dumps(meta),
                        new_parent,
                        int(m.get("branch_order") or 1),
                        new_active_child,
                        m.get("created_at") or utc_now_iso(),
                    ),
                )

            new_root = id_map.get(active_root_id) if active_root_id else None
            conn.execute(
                "UPDATE chats SET active_root_id = ?, updated_at = ? WHERE id = ?",
                (new_root, utc_now_iso(), new_cid),
            )
            conn.commit()
            return {**(self.get_chat(new_cid) or new_chat), "messages": self.list_active_messages(new_cid)}

    # --- Admin MCP Server & Per-Tool Settings ---

    @staticmethod
    def _decode_mcp_server_row(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        d = _row_to_dict(row) or {}
        try:
            d["allowed_modes"] = json.loads(d.pop("allowed_modes_json", "[]") or "[]")
        except Exception:
            d["allowed_modes"] = []
        try:
            d["config"] = json.loads(d.pop("config_json", "{}") or "{}")
        except Exception:
            d["config"] = {}
        d["enabled"] = bool(d.get("enabled"))
        return d

    @staticmethod
    def _decode_mcp_tool_row(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        d = _row_to_dict(row) or {}
        try:
            d["config"] = json.loads(d.pop("config_json", "{}") or "{}")
        except Exception:
            d["config"] = {}
        d["enabled"] = bool(d.get("enabled"))
        return d

    def get_mcp_server_setting(self, server_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._connect().execute(
                "SELECT * FROM mcp_server_settings WHERE server_id = ?",
                (server_id,),
            ).fetchone()
            return self._decode_mcp_server_row(row)

    def list_mcp_server_settings(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            rows = self._connect().execute("SELECT * FROM mcp_server_settings").fetchall()
            out: Dict[str, Dict[str, Any]] = {}
            for r in rows:
                d = self._decode_mcp_server_row(r)
                if d:
                    out[d["server_id"]] = d
            return out

    def upsert_mcp_server_setting(
        self,
        server_id: str,
        enabled: bool,
        allowed_modes: List[str],
        max_tool_rounds: int,
        config: Dict[str, Any],
    ) -> Dict[str, Any]:
        now = utc_now_iso()
        clean_modes = [m for m in allowed_modes if m in ("research", "exploration", "classroom")]
        rounds = max(1, min(int(max_tool_rounds), 8))
        with self._lock:
            conn = self._connect()
            conn.execute(
                """
                INSERT INTO mcp_server_settings (
                    server_id, enabled, allowed_modes_json, max_tool_rounds, config_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(server_id) DO UPDATE SET
                    enabled = excluded.enabled,
                    allowed_modes_json = excluded.allowed_modes_json,
                    max_tool_rounds = excluded.max_tool_rounds,
                    config_json = excluded.config_json,
                    updated_at = excluded.updated_at
                """,
                (server_id, 1 if enabled else 0, json.dumps(clean_modes), rounds, json.dumps(config or {}), now),
            )
            conn.commit()
            return self.get_mcp_server_setting(server_id)  # type: ignore[return-value]

    def get_mcp_tool_setting(self, server_id: str, tool_name: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._connect().execute(
                "SELECT * FROM mcp_tool_settings WHERE server_id = ? AND tool_name = ?",
                (server_id, tool_name),
            ).fetchone()
            return self._decode_mcp_tool_row(row)

    def list_mcp_tool_settings(self, server_id: Optional[str] = None) -> Dict[Tuple[str, str], Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            if server_id:
                rows = conn.execute("SELECT * FROM mcp_tool_settings WHERE server_id = ?", (server_id,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM mcp_tool_settings").fetchall()
            out: Dict[Tuple[str, str], Dict[str, Any]] = {}
            for r in rows:
                d = self._decode_mcp_tool_row(r)
                if d:
                    out[(d["server_id"], d["tool_name"])] = d
            return out

    def upsert_mcp_tool_setting(
        self,
        server_id: str,
        tool_name: str,
        enabled: bool,
        config: Dict[str, Any],
    ) -> Dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            conn.execute(
                """
                INSERT INTO mcp_tool_settings (server_id, tool_name, enabled, config_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(server_id, tool_name) DO UPDATE SET
                    enabled = excluded.enabled,
                    config_json = excluded.config_json,
                    updated_at = excluded.updated_at
                """,
                (server_id, tool_name, 1 if enabled else 0, json.dumps(config or {}), now),
            )
            conn.commit()
            return self.get_mcp_tool_setting(server_id, tool_name)  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Course Materials, Generation Logs, Submissions & Quiz Attempts
    # ------------------------------------------------------------------

    @staticmethod
    def _decode_material_row(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        d = _row_to_dict(row) or {}
        try:
            d["content"] = json.loads(d.get("content_json") or "null")
        except Exception:
            d["content"] = None
        try:
            d["source_files"] = json.loads(d.get("source_files_json") or "[]")
        except Exception:
            d["source_files"] = []
        d["results_released"] = bool(d.get("results_released"))
        d["rag_indexed"] = bool(d.get("rag_indexed"))
        return d

    def create_course_material(
        self,
        classroom_id: str,
        creator_id: str,
        title: str,
        material_type: str,
        source_origin: str = "generated",
        visibility: str = "hidden",
        stored_path: Optional[str] = None,
        original_filename: Optional[str] = None,
        content_type: Optional[str] = None,
        content_json: Optional[Dict[str, Any]] = None,
        max_marks: Optional[float] = None,
        provider_id: Optional[str] = None,
        model_id: Optional[str] = None,
        prompt_instructions: Optional[str] = None,
        source_files: Optional[List[Dict[str, Any]]] = None,
        material_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if material_type not in ("assignment", "quiz", "flashcards", "revision_notes"):
            raise ValueError("Invalid material_type.")
        if source_origin not in ("generated", "uploaded"):
            raise ValueError("Invalid source_origin.")
        vis = visibility if visibility in ("visible", "hidden") else "hidden"
        mid = material_id or str(uuid.uuid4())
        now = utc_now_iso()
        c_json = json.dumps(content_json, ensure_ascii=False) if content_json is not None else None
        sf_json = json.dumps(source_files or [], ensure_ascii=False)
        with self._lock:
            conn = self._connect()
            conn.execute(
                """
                INSERT INTO course_materials (
                    id, classroom_id, creator_id, title, material_type, source_origin,
                    visibility, stored_path, original_filename, content_type, content_json,
                    max_marks, results_released, provider_id, model_id, prompt_instructions,
                    source_files_json, rag_indexed, rag_doc_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, 0, NULL, ?, ?)
                """,
                (
                    mid,
                    classroom_id,
                    creator_id,
                    (title or "").strip() or "Untitled Material",
                    material_type,
                    source_origin,
                    vis,
                    stored_path,
                    original_filename,
                    content_type,
                    c_json,
                    max_marks,
                    provider_id,
                    model_id,
                    prompt_instructions,
                    sf_json,
                    now,
                    now,
                ),
            )
            conn.execute("UPDATE classrooms SET updated_at = ? WHERE id = ?", (now, classroom_id))
            conn.commit()
            return self.get_course_material(mid)  # type: ignore[return-value]

    def get_course_material(self, material_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._connect().execute(
                """
                SELECT m.*, u.display_name AS creator_name, u.email AS creator_email
                FROM course_materials m
                JOIN users u ON m.creator_id = u.id
                WHERE m.id = ?
                """,
                (material_id,),
            ).fetchone()
            return self._decode_material_row(row)

    def list_classroom_materials(self, classroom_id: str, include_hidden: bool = True) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            if include_hidden:
                rows = conn.execute(
                    """
                    SELECT m.*, u.display_name AS creator_name, u.email AS creator_email,
                           (SELECT COUNT(*) FROM assignment_submissions s WHERE s.material_id = m.id) AS submission_count,
                           (SELECT COUNT(*) FROM quiz_attempts qa WHERE qa.material_id = m.id) AS response_count
                    FROM course_materials m
                    JOIN users u ON m.creator_id = u.id
                    WHERE m.classroom_id = ?
                    ORDER BY m.created_at DESC
                    """,
                    (classroom_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT m.*, u.display_name AS creator_name, u.email AS creator_email,
                           0 AS submission_count,
                           0 AS response_count
                    FROM course_materials m
                    JOIN users u ON m.creator_id = u.id
                    WHERE m.classroom_id = ? AND m.visibility = 'visible'
                    ORDER BY m.created_at DESC
                    """,
                    (classroom_id,),
                ).fetchall()
            return [d for d in (self._decode_material_row(r) for r in rows) if d is not None]

    def update_course_material(
        self,
        material_id: str,
        title: Optional[str] = None,
        visibility: Optional[str] = None,
        max_marks: Any = _UNSET,
        results_released: Optional[bool] = None,
        content_json: Any = _UNSET,
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            cur = self.get_course_material(material_id)
            if not cur:
                return None
            new_title = title.strip() if title is not None and title.strip() else cur["title"]
            if visibility is not None:
                if visibility not in ("visible", "hidden"):
                    raise ValueError("Visibility must be 'visible' or 'hidden'.")
                new_vis = visibility
            else:
                new_vis = cur["visibility"]
            new_max_marks = cur["max_marks"] if max_marks is _UNSET else max_marks
            new_released = int(bool(results_released)) if results_released is not None else int(bool(cur["results_released"]))
            new_c_json = cur.get("content_json") if content_json is _UNSET else (
                json.dumps(content_json, ensure_ascii=False) if content_json is not None else None
            )
            now = utc_now_iso()
            conn = self._connect()
            conn.execute(
                """
                UPDATE course_materials
                SET title = ?, visibility = ?, max_marks = ?, results_released = ?,
                    content_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_title, new_vis, new_max_marks, new_released, new_c_json, now, material_id),
            )
            conn.execute("UPDATE classrooms SET updated_at = ? WHERE id = ?", (now, cur["classroom_id"]))
            conn.commit()
            return self.get_course_material(material_id)

    def set_course_material_rag_doc_id(self, material_id: str, doc_id: Optional[str]) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            conn.execute(
                "UPDATE course_materials SET rag_indexed = ?, rag_doc_id = ? WHERE id = ?",
                (1 if doc_id else 0, doc_id, material_id),
            )
            conn.commit()
            return self.get_course_material(material_id)

    def delete_course_material(self, material_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            mat = self.get_course_material(material_id)
            if not mat:
                return None
            conn = self._connect()
            sub_rows = conn.execute(
                "SELECT stored_path FROM assignment_submissions WHERE material_id = ?",
                (material_id,),
            ).fetchall()
            conn.execute("DELETE FROM course_materials WHERE id = ?", (material_id,))
            conn.commit()
            if mat.get("stored_path"):
                Path(mat["stored_path"]).unlink(missing_ok=True)
            for sr in sub_rows:
                if sr["stored_path"]:
                    Path(sr["stored_path"]).unlink(missing_ok=True)
            sub_dir = self.submissions_dir / material_id
            if sub_dir.exists():
                shutil.rmtree(sub_dir, ignore_errors=True)
            return mat

    def create_material_generation_log(
        self,
        classroom_id: str,
        user_id: str,
        material_type: str,
        title: str,
        material_id: Optional[str] = None,
        provider_id: Optional[str] = None,
        model_id: Optional[str] = None,
        prompt_instructions: Optional[str] = None,
        source_files: Optional[List[Dict[str, Any]]] = None,
        status: str = "completed",
        error_message: Optional[str] = None,
    ) -> Dict[str, Any]:
        lid = str(uuid.uuid4())
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            conn.execute(
                """
                INSERT INTO material_generation_logs (
                    id, material_id, classroom_id, user_id, material_type, title,
                    provider_id, model_id, prompt_instructions, source_files_json,
                    status, error_message, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lid,
                    material_id,
                    classroom_id,
                    user_id,
                    material_type,
                    title,
                    provider_id,
                    model_id,
                    prompt_instructions,
                    json.dumps(source_files or [], ensure_ascii=False),
                    status,
                    error_message,
                    now,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM material_generation_logs WHERE id = ?", (lid,)).fetchone()
            d = _row_to_dict(row) or {}
            try:
                d["source_files"] = json.loads(d.get("source_files_json") or "[]")
            except Exception:
                d["source_files"] = []
            return d

    def list_material_generation_logs(
        self,
        user_id: str,
        classroom_id: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            if classroom_id:
                rows = conn.execute(
                    """
                    SELECT l.*, cr.name AS classroom_name,
                           m.visibility AS material_visibility,
                           m.source_origin AS material_source_origin
                    FROM material_generation_logs l
                    JOIN classrooms cr ON l.classroom_id = cr.id
                    JOIN classroom_members cm ON cr.id = cm.classroom_id AND cm.user_id = ?
                    LEFT JOIN course_materials m ON l.material_id = m.id
                    WHERE l.classroom_id = ? AND cm.member_role IN ('owner', 'moderator')
                    ORDER BY l.created_at DESC
                    LIMIT ?
                    """,
                    (user_id, classroom_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT l.*, cr.name AS classroom_name,
                           m.visibility AS material_visibility,
                           m.source_origin AS material_source_origin
                    FROM material_generation_logs l
                    JOIN classrooms cr ON l.classroom_id = cr.id
                    JOIN classroom_members cm ON cr.id = cm.classroom_id AND cm.user_id = ?
                    LEFT JOIN course_materials m ON l.material_id = m.id
                    WHERE cm.member_role IN ('owner', 'moderator')
                    ORDER BY l.created_at DESC
                    LIMIT ?
                    """,
                    (user_id, limit),
                ).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                d = _row_to_dict(r)
                if not d:
                    continue
                try:
                    d["source_files"] = json.loads(d.get("source_files_json") or "[]")
                except Exception:
                    d["source_files"] = []
                out.append(d)
            return out

    def upsert_assignment_submission(
        self,
        material_id: str,
        classroom_id: str,
        student_id: str,
        original_filename: str,
        stored_path: str,
        content_type: Optional[str],
        size_bytes: int,
    ) -> Dict[str, Any]:
        sid = str(uuid.uuid4())
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            existing = self.get_student_assignment_submission(material_id, student_id)
            if existing and existing.get("stored_path") and existing["stored_path"] != stored_path:
                Path(existing["stored_path"]).unlink(missing_ok=True)
            conn.execute(
                """
                INSERT INTO assignment_submissions (
                    id, material_id, classroom_id, student_id, original_filename,
                    stored_path, content_type, size_bytes, submitted_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(material_id, student_id) DO UPDATE SET
                    original_filename = excluded.original_filename,
                    stored_path = excluded.stored_path,
                    content_type = excluded.content_type,
                    size_bytes = excluded.size_bytes,
                    updated_at = excluded.updated_at
                """,
                (sid, material_id, classroom_id, student_id, original_filename, stored_path, content_type, int(size_bytes), now, now),
            )
            conn.commit()
            return self.get_student_assignment_submission(material_id, student_id)  # type: ignore[return-value]

    def get_assignment_submission(self, submission_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._connect().execute(
                """
                SELECT s.*, u.display_name AS student_name, u.email AS student_email
                FROM assignment_submissions s
                JOIN users u ON s.student_id = u.id
                WHERE s.id = ?
                """,
                (submission_id,),
            ).fetchone()
            return _row_to_dict(row)

    def get_student_assignment_submission(self, material_id: str, student_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._connect().execute(
                """
                SELECT s.*, u.display_name AS student_name, u.email AS student_email
                FROM assignment_submissions s
                JOIN users u ON s.student_id = u.id
                WHERE s.material_id = ? AND s.student_id = ?
                """,
                (material_id, student_id),
            ).fetchone()
            return _row_to_dict(row)

    def list_assignment_submissions(self, material_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._connect().execute(
                """
                SELECT s.*, u.display_name AS student_name, u.email AS student_email
                FROM assignment_submissions s
                JOIN users u ON s.student_id = u.id
                WHERE s.material_id = ?
                ORDER BY s.updated_at DESC
                """,
                (material_id,),
            ).fetchall()
            return [_row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]

    def grade_assignment_submission(
        self,
        submission_id: str,
        score: float,
        graded_by: str,
        max_marks_override: Any = _UNSET,
        feedback: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        now = utc_now_iso()
        with self._lock:
            cur = self.get_assignment_submission(submission_id)
            if not cur:
                return None
            new_max = cur["max_marks_override"] if max_marks_override is _UNSET else max_marks_override
            new_fb = feedback if feedback is not None else cur.get("feedback", "")
            conn = self._connect()
            conn.execute(
                """
                UPDATE assignment_submissions
                SET score = ?, max_marks_override = ?, feedback = ?, graded_by = ?, graded_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (float(score), new_max, new_fb, graded_by, now, now, submission_id),
            )
            conn.commit()
            return self.get_assignment_submission(submission_id)

    @staticmethod
    def _decode_quiz_attempt(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        d = _row_to_dict(row) or {}
        try:
            d["answers"] = json.loads(d.get("answers_json") or "{}")
        except Exception:
            d["answers"] = {}
        try:
            d["question_overrides"] = json.loads(d.get("question_overrides_json") or "{}")
        except Exception:
            d["question_overrides"] = {}
        d["effective_score"] = d["override_score"] if d.get("override_score") is not None else d.get("auto_score", 0)
        return d

    def create_quiz_attempt(
        self,
        material_id: str,
        classroom_id: str,
        student_id: str,
        answers: Dict[str, int],
        auto_score: float,
        max_score: float,
    ) -> Dict[str, Any]:
        qid = str(uuid.uuid4())
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            conn.execute(
                """
                INSERT INTO quiz_attempts (
                    id, material_id, classroom_id, student_id, answers_json,
                    auto_score, override_score, max_score, question_overrides_json,
                    submitted_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?, '{}', ?, ?)
                """,
                (qid, material_id, classroom_id, student_id, json.dumps(answers), float(auto_score), float(max_score), now, now),
            )
            conn.commit()
            return self.get_quiz_attempt(qid)  # type: ignore[return-value]

    def get_quiz_attempt(self, attempt_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._connect().execute(
                """
                SELECT qa.*, u.display_name AS student_name, u.email AS student_email
                FROM quiz_attempts qa
                JOIN users u ON qa.student_id = u.id
                WHERE qa.id = ?
                """,
                (attempt_id,),
            ).fetchone()
            return self._decode_quiz_attempt(row)

    def get_student_quiz_attempt(self, material_id: str, student_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._connect().execute(
                """
                SELECT qa.*, u.display_name AS student_name, u.email AS student_email
                FROM quiz_attempts qa
                JOIN users u ON qa.student_id = u.id
                WHERE qa.material_id = ? AND qa.student_id = ?
                """,
                (material_id, student_id),
            ).fetchone()
            return self._decode_quiz_attempt(row)

    def list_quiz_attempts(self, material_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._connect().execute(
                """
                SELECT qa.*, u.display_name AS student_name, u.email AS student_email
                FROM quiz_attempts qa
                JOIN users u ON qa.student_id = u.id
                WHERE qa.material_id = ?
                ORDER BY qa.submitted_at DESC
                """,
                (material_id,),
            ).fetchall()
            return [d for d in (self._decode_quiz_attempt(r) for r in rows) if d is not None]

    def grade_quiz_attempt(
        self,
        attempt_id: str,
        graded_by: str,
        override_score: Any = _UNSET,
        question_overrides: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        now = utc_now_iso()
        with self._lock:
            cur = self.get_quiz_attempt(attempt_id)
            if not cur:
                return None
            new_override = cur["override_score"] if override_score is _UNSET else override_score
            new_q_ov = question_overrides if question_overrides is not None else cur.get("question_overrides", {})
            conn = self._connect()
            conn.execute(
                """
                UPDATE quiz_attempts
                SET override_score = ?, question_overrides_json = ?, graded_by = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_override, json.dumps(new_q_ov), graded_by, now, attempt_id),
            )
            conn.commit()
            return self.get_quiz_attempt(attempt_id)
