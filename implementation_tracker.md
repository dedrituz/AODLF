# AODLF Implementation Tracker

> **Last Updated:** 07 December 2026
> **Version:** v0.4.3
> **Purpose:** Authoritative reference document for the current state of implementation. Intended for developer reference, agent context, and future modification anchoring. Complements `README.md`.

---

## Table of Contents

1. [Project Vision Summary](#1-project-vision-summary)
2. [Architecture Overview](#2-architecture-overview)
3. [Module-by-Module Implementation Status](#3-module-by-module-implementation-status)
4. [Feature Deep-Dives](#4-feature-deep-dives)
5. [SSE Event Protocol](#5-sse-event-protocol)
6. [Level 0 Root Control CLI](#6-level-0-root-control-cli)
7. [API Endpoints & Web Routes](#7-api-endpoints--web-routes)
8. [Dependencies and Technology Stack](#8-dependencies-and-technology-stack)
9. [Configuration and Environment](#9-configuration-and-environment)
10. [Resolved Caveats & Known Gaps vs. Vision](#10-resolved-caveats--known-gaps-vs-vision)
11. [Immediate Next Steps](#11-immediate-next-steps)
12. [Long-Term Vision Roadmap](#12-long-term-vision-roadmap)

---

## 1. Project Vision Summary

AODLF (Automated Open-Domain Learning Framework) is a server-hosted, multi-user AI learning and research platform supporting two distinct modes:

- **Classroom Mode** — Course-scoped AI assistance grounded strictly in uploaded classroom materials and linked repositories, paired with Main Channel posts (with optional AI drafting), member moderation, and inline source citations (`[Source: <filename>, <page/section>]`).
- **Research Mode** — Open-domain inquiry persisted per user and workspace, augmented with direct file uploads, linked Repositories, episodic RAG recall, and optional **Web Search MCP** grounding.

**Architectural Pillars (v0.4.3):**
- **Single Server-Side Software**: Browsers connect over localhost/Tailscale (`127.0.0.1` by default) via REST + SSE to FastAPI; all LLM APIs, local model endpoints, RAG indexing, RBAC auth, and MCP stdio subprocesses remain strictly server-side.
- **4-Tier RBAC + Root CLI Control**: `Root (L0)` CLI-only -> `Admin (L1)` -> `Teacher/Lead (L2)` -> `Student/Member (L3)`, with invites, suspension lockscreen, non-destructive deletion + explicit purge, and unified `web` + `root_cli` audit logging.
- **Classrooms, Repositories & Index-Once `ScopedRAGPool`**: Shared classroom/repository materials are chunked and embedded once into scope SQLite stores (`data/rag_classrooms/*.db`, `data/rag_repos/*.db`) and queried at inference time with per-user visibility filtering (`visible` / `hidden`).
- **Tiered Complexity Routing & Hierarchical Delegation**: Heuristic + 2-pass semantic complexity classifier (`IntelligentRouter`), hardware-aware capability assignment (`SmartModelAssigner`), and acyclic DAG model delegation (`HierarchicalModelController`).
- **Dual-Layer Hybrid RAG & Dynamic Multimodal Projection**: Dense Cosine + Okapi BM25 + RRF retrieval across documents and compacted episodic memory, plus late-bound `ImageRegistry` projection with low-density OCR safeguards.

**Current Status**: Core backend orchestration, multi-user SQLite persistence, 4-tier RBAC, Root CLI (`server/root_ctl.py`), multi-page vanilla web UI, Workspaces, Classrooms, Repositories + `ScopedRAGPool`, optional server-side local provider handling (`503` offline guards + `DEFAULT_PROVIDER`), SSE Stop/Cancel & safe Markdown/code rendering, and the first stdio **Web Search MCP** server are implemented and verified.

---

## 2. Architecture Overview

```text
AODLF/
├── main.py                                  # Server entrypoint & lifecycle actions (start, -d/--detach, stop, status, restart, logs)
├── pyproject.toml                           # Editable packaging & global CLI scripts (`aodlf`, `aodlf-stop`)
├── run.bat / run.sh                         # Platform quick-launch scripts (supports `--detach`)
├── stop.bat / stop.sh                       # Platform quick-stop scripts
├── requirements.txt                         # Python dependencies
├── .env                                     # API keys, endpoints, default provider, SMTP & host config (gitignored)
├── data/                                    # Runtime SQLite DBs, uploads, backups, PID/log state & JWT secret (gitignored)
│   ├── aodlf.db                             # Main SQLite database (users, org, workspaces, classrooms, repos, chats, audit)
│   ├── server.pid.json                      # Active server PID/port/create_time lock record
│   ├── server.log                           # Detached background server stdout/stderr log
│   ├── backups/                             # Database backup snapshots (`root_ctl backup-db`)
│   ├── uploads/                             # Uploaded files scoped by classroom / repository / chat
│   ├── rag_chats/                           # Per-chat persistent HybridVectorStore SQLite DBs
│   ├── rag_classrooms/                      # Shared index-once Classroom RAG SQLite DBs
│   └── rag_repos/                           # Shared index-once Repository RAG SQLite DBs
│
├── server/
│   ├── __init__.py                          # Version declaration (__version__ = "0.4.3")
│   ├── cli.py                               # Global CLI entrypoints (`aodlf`, `aodlf-stop`)
│   ├── root_ctl.py                          # Level 0 Root Admin CLI (including `server` lifecycle subcommand)
│   ├── api/
│   │   ├── routes.py                        # FastAPI app factory, REST + SSE routes, ChatOrchestratorPool, ScopedRAGPool
│   │   └── sse_handler.py                   # SSE wire-format serializer for StreamChunk events
│   ├── auth/
│   │   ├── dependencies.py                  # FastAPI auth dependencies, active/suspended guards, role assertions
│   │   ├── notifier.py                      # SMTP/console notifications for invites and suspensions
│   │   └── security.py                      # PBKDF2-HMAC-SHA256 password hashing, JWT creation/verification
│   ├── config/
│   │   ├── env_manager.py                   # .env & os.environ management, optional local URL check, DEFAULT_PROVIDER
│   │   └── settings.py                      # Constants, provider catalog, RAG settings, RBAC levels, paths
│   ├── core/
│   │   ├── orchestrator.py                  # BackendOrchestrator: 9-stage multimodal/RAG/delegation SSE pipeline
│   │   ├── context_manager.py               # Working memory, cumulative compaction, episodic recall, image projection
│   │   ├── background_tasks.py              # Concurrent auto-title (turn 1) & predictive follow-up suggestions
│   │   ├── material_generator.py            # AI Course Material generator (assignments, quizzes, flash cards, revision notes)
│   │   ├── pdf_renderer.py                  # fpdf2 Markdown-to-PDF renderer for generated assignments & revision notes
│   │   └── process_manager.py               # Detached server startup, PID/create_time verification & clean shutdown
│   ├── db/
│   │   └── database.py                      # SQLite WAL database manager (users, invites, classrooms, repos, chats, audit)
│   ├── mcp/
│   │   ├── __init__.py                      # Exports MCPClientManager, MCPServerConfig
│   │   ├── client_manager.py                # Single-task stdio _StdioMCPWorker pool & MCPClientManager registry
│   │   └── servers/
│   │       └── web_search_server.py         # Standalone mcp 2.x stdio server: web_search (DDGS) & SSRF-safe fetch_webpage
│   ├── multimodal/
│   │   ├── context_formatter.py             # AnnotatedContextObject formatter (RAG, memory, docs, media, MCP web results)
│   │   ├── doc_loader.py                    # Hybrid PDF/DOCX/text/code parser (3-tuple OCR unpacking fixed)
│   │   ├── image_store.py                   # ImageArtifact & ImageRegistry decoupled visual state
│   │   ├── media_router.py                  # Text density check, visual intent detection, OCR/Vision branching
│   │   └── ocr_engine.py                    # EasyOCR / Pytesseract wrapper returning consistent 3-tuples
│   ├── providers/
│   │   ├── base.py                          # BaseProvider ABC, ModelInfo, ModelCapabilities, Message, StreamChunk
│   │   ├── manager.py                       # ProviderManager discovery, connection testing, default provider resolution
│   │   ├── ollama_provider.py               # Server-side Ollama API client (/api/tags, /api/show, streaming)
│   │   └── cloud_providers.py               # OpenAI-compatible cloud adapters (OpenAI, Groq, DeepSeek, Anthropic, OpenRouter, Custom)
│   ├── rag/
│   │   ├── chunker.py                       # SmartChunker & DocumentOverview (PDF pages, Markdown headers, code symbols)
│   │   ├── embedder.py                      # 3-tier EmbeddingEngine (Ollama -> OpenAI -> 512-d local N-gram hash)
│   │   ├── engine.py                        # RAGEngine coordinator with allowed_doc_ids / exclude_doc_ids filtering
│   │   └── vector_store.py                  # HybridVectorStore (ChromaDB + NumPy Dense Cosine + Okapi BM25 + RRF)
│   └── routing/
│       ├── hierarchy.py                     # Acyclic DAG delegation controller & directive interceptor
│       ├── router.py                        # IntelligentRouter with SemanticRouterService & confidence fallback
│       ├── semantic_router.py               # In-process embedding-based intent classifier (5 intents + calibration)
│       ├── smart_assignment.py              # Capability-filtered, memory-budgeted tier assignment
│       └── system_scanner.py                # Hardware spec scanner (CPU, RAM, GPU/VRAM)
│
└── web/                                     # Multi-page zero-CDN vanilla HTML/CSS/ES-Module UI
    ├── css/app.css                          # Shared layout, modals, code blocks, Markdown, tables & status pills
    ├── login.html                           # Authentication & invite redemption (/login)
    ├── me.html                              # User profile & pending-approval gate (/me)
    ├── suspended.html                       # Suspension notice screen (/suspended)
    ├── classroom.html                       # Classroom Hub, channel posts/resources/repos/members & chat (/classroom)
    ├── repositories.html                    # Shared resource repositories CRUD & ACL management (/repositories)
    ├── research.html                        # Research conversations workspace & chat composer (/research)
    ├── generate_material.html               # AI Course Material generation workspace & log viewer (/generate-material)
    ├── admin.html                           # Admin dashboard: Users, Invites, Cleanup, Models/MCP Ping, Audit (/admin)
    └── js/
        ├── api.js                           # JWT storage, fetch wrapper, 401/403 redirect handling, AbortSignal SSE client
        ├── shell.js                         # Topbar, monitoring banner, custom modals, XSS-safe Markdown & Copy bindings
        ├── workspace.js                     # Sidebar tree: Recent Chats (<=7), Workspace folders, Unassigned items
        ├── classroom.js                     # Classroom Hub cards, detail tabs, Course Material tab, AI draft, resource visibility, repo linking
        ├── repositories.js                  # Repositories list/detail manager, uploads, visibility, ACL sharing
        ├── chat.js                          # Chat stream controller, Stop/Cancel, provider status, sectioned file menu, Web Search toggle, chips
        ├── admin.js                         # Admin panels (Users, Invites, Cleanup, Server Providers + MCP Ping, Audit Logs)
        └── page-*.js                        # Per-page bootstrap entrypoints (login, suspended, classroom, repositories, research, generate-material, admin)
```

---

## 3. Module-by-Module Implementation Status

| Module              | File(s)                                        | Status   | Responsibility                                                                                                                                                              |
| ------------------- | ---------------------------------------------- | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Server Entry        | `main.py`, `run.bat`, `run.sh`                 | Complete | Uvicorn launcher bound to `127.0.0.1` / `AODLF_HOST:AODLF_PORT` with automatic Tailscale Funnel lifecycle management (start on boot, stop on shutdown).                     |
| Version             | `server/__init__.py`                           | Complete | `__version__ = "0.4.3"` synced across FastAPI & `/health`                                                                                                                   |
| Root CLI            | `server/root_ctl.py`                           | Complete | Level 0 Root operations (`init-org`, user lifecycle, purge, ping, audit, SQLite backup)                                                                                     |
| Database            | `server/db/database.py`                        | Complete | Thread-safe WAL SQLite store for org, users, invites, workspaces, classrooms, repos, tree-branched chats/messages, attachments, MCP settings, audit logs                    |
| Auth & Security     | `server/auth/*.py`                             | Complete | PBKDF2 hashing, JWT tokens, suspension & RBAC dependencies, SMTP/console notifications                                                                                      |
| Config & Env        | `server/config/*.py`                           | Complete | Auto-checked local `ollama` (explicitly disableable), opt-in `custom`, `DEFAULT_PROVIDER`, runtime paths, declarative Tailscale Funnelling control via AODLF_FUNNEL_ENABLED |
| Web API & Pools     | `server/api/*.py`                              | Complete | FastAPI multi-page + REST + SSE server, `ChatOrchestratorPool` (branch-path sync), `ScopedRAGPool`, request disconnect abort                                                |
| Orchestrator        | `server/core/*.py`                             | Complete | 9-stage pipeline, `extra_rag_contexts`, `extra_metadata`, concurrent smart-cased auto-title & predictive suggestions                                                        |
| Multimodal & OCR    | `server/multimodal/*.py`                       | Complete | Hybrid PDF/DOCX/code parsing, 3-tuple OCR, `ImageRegistry` late projection, `MCP_WEB_SEARCH` formatting                                                                     |
| Providers & Routing | `server/providers/*.py`, `server/routing/*.py` | Complete | 7 providers (with Ollama loopback proxy bypass), hardware scanner, capability-based tiering, 2-pass router with history, DAG delegation                                     |
| Hybrid RAG          | `server/rag/*.py`                              | Complete | Chunking, 3-tier embeddings, Dense+BM25+RRF, `allowed_doc_ids` filtering                                                                                                    |
| MCP Layer           | `server/mcp/*.py`                              | Complete | Admin-configurable stdio `MCPClientManager` + cascade DuckDuckGo/Yahoo/Bing `web_search` & SSRF-safe `fetch_webpage` server                                                 |
| Multi-Page Web UI   | `web/*.html`, `web/css/*`, `web/js/*`          | Complete | 6 sub-pages, inline active-typing SSE, `< x/y >` branching, message menus, highlight-to-reply quote bar, Fork & Duplicate chat, zero external CDNs                          |

---

## 4. Feature Deep-Dives

### 4.1 4-Tier RBAC, Root CLI & Suspension / Purge Lifecycle
- **Level 0 (`Root Admin`)** operates exclusively via `python -m server.root_ctl` on the server host/SSH and is explicitly rejected (`403`) from web login.
- **Level 1 (`Admin`)** manages Level 2/3 users, invites, suspensions, non-destructive user deletion (`purge_data=false` by default) + delayed purge (`/admin` Cleanup tab), provider API keys/endpoints/defaults, model & MCP health pings, and audit logs.
- **Suspension Flow**: Suspending sets `status='suspended'`, records a reason + audit entry, and returns `403 {"code": "ACCOUNT_SUSPENDED", "reason": ...}` on login/API requests; the web client stores the suspension details briefly and navigates to `/suspended`.

### 4.2 Workspaces, Classrooms & Shared Index-Once Repositories
- **Classrooms**: Created/joined by code; supports Main Channel posts (including AI-assisted drafting when a provider is configured), member role management (`owner`/`moderator`/`member`), and classroom attachments with `visible` / `hidden` visibility (moderators/teachers see all; students see only `visible`).
- **Repositories**: Reusable resource collections with sensitivity labels (`private` / `restricted` / `public`), granular ACLs (`owner` / `edit` / `view`), and attachment visibility controls.
  - **Student/Member Linking Guard**: Member-created (`L3`, `is_org_repo=False`) repositories can be linked to that member's own chats and member-created classrooms, but are blocked (`403`) from being linked into classrooms owned by others.
- **Index-Once `ScopedRAGPool`**:
  - Classroom attachments index once into `data/rag_classrooms/{classroom_id}.db`.
  - Repository attachments index once into `data/rag_repos/{repository_id}.db`.
  - On each chat turn (`_collect_shared_rag_for_chat`), linked classroom and repository stores are queried using `allowed_doc_ids` derived from the user's current role/permissions and each file's `visible`/`hidden` state, then passed via `extra_rag_contexts` without duplicating embeddings per chat.

### 4.3 Optional Server-Side Providers & Connection Handling
- **Strictly Server-Side**: All provider HTTP traffic runs on the server (`ProviderManager` -> `OllamaProvider` / `CloudProvider`), never from client browsers.
- **Optional Local Providers**: `ollama` and `custom` are disabled (`configured=False`) unless `OLLAMA_BASE_URL` or `CUSTOM_ENDPOINT_URL` is explicitly set to a valid `http://` or `https://` URL (and can be disabled cleanly via `DELETE /api/admin/config/api-key/{provider_id}`).
- **Default Resolution & 503 Guards**: `ChatCreateRequest` resolves `DEFAULT_PROVIDER` or the first connected provider (`""` if none). Sending a chat turn checks config, live `test_connection()`, and runnable chat models upfront — returning HTTP `503` with actionable guidance rather than hanging or overwriting prompt input.

### 4.4 Web Search MCP (`mcp` 2.x stdio)
- Built using `mcp.server.mcpserver.MCPServer` ([web_search_server.py](server/mcp/servers/web_search_server.py)) and managed by `_StdioMCPWorker` / `MCPClientManager` ([client_manager.py](server/mcp/client_manager.py)) using single-task `anyio`-safe stdio lifecycle management.
- Exposes `web_search` (via `ddgs`) and `fetch_webpage` (via `httpx` + `BeautifulSoup`, blocking `http`/`https` redirects or hostnames resolving to loopback/private/link-local/reserved IPs).
- Registered as `"web_search"` only (ready for additional MCP servers later). Chats support toggling `enable_web_search` per turn (defaults On in Research Mode, Off in Classroom Mode), streaming SSE status updates and persisting source citations in assistant message metadata.

---

## 5. SSE Event Protocol & Stream Cancellation

`POST /api/chats/{chat_id}/stream` streams `EventSourceResponse` chunks via `SSEFormatter`:
- `status`: Routing tier, shared knowledge/MCP search progress, OCR confirmation notes.
- `warning`: Low-density OCR confirmation payload (`requires_confirmation: true`) pausing turn persistence.
- `thought_delta` / `content_delta`: Token-by-token reasoning and response text (rendered progressively via `renderMarkdownSafe` + `bindCodeCopyButtons`).
- `metadata`: Routing decision, delegation hops, multimodal state, RAG chunk/memory counts, `suggestions` (predictive follow-ups), `mcp.web_search` sources, and `session_title`.
- `error`: Non-fatal in-stream failure notice (pre-flight config/offline errors return structured HTTP `503`).
- **Stop / Cancel**: Clicking **■ Stop** in the composer aborts `fetch()` via `AbortController`; the backend checks `await request.is_disconnected()` inside the stream loop and halts inference without writing an incomplete turn to SQLite.

---

## 6. Level 0 Root Control CLI

Run directly on the server host (`python -m server.root_ctl <command>`):
1. `init-org` — Configure organization name, role presets (`education`/`corporate`), self-signup toggle, and monitoring notice.
2. `list-users` — List accounts (`L0`–`L3`), status, and retained data counts.
3. `create-admin` — Create a Level 1 Admin account.
4. `create-user` — Create a user at Level `1`, `2`, or `3`.
5. `invite` — Create an invite token & `/login?invite=...` link.
6. `set-level` — Update an account's access level (`1`–`3`).
7. `suspend` / `unsuspend` — Block or restore account access with reason logging.
8. `delete-user` — Soft-delete user (preserving data by default, or `--purge-data`).
9. `cleanup-deleted-data` — List or permanently purge retained data of deleted users.
10. `ping-models` — Test configured provider connectivity and model warmup latency.
11. `audit-logs` — Inspect unified audit logs (`web` + `root_cli`).
12. `backup-db` — Create an online SQLite backup in `data/backups/`.

---

## 7. API Endpoints & Web Routes

- **Web Pages**: `/` (`302` redirect), `/login`, `/me`, `/suspended`, `/classroom`, `/research`, `/repositories`, `/generate-material`, `/admin`, `/health`
- **Auth**: `GET /api/auth/org`, `GET /api/auth/invite/{token}`, `POST /api/auth/register`, `POST /api/auth/login`, `GET /api/auth/me`, `POST /api/auth/me/dismiss-notice`, `POST /api/auth/logout`
- **Workspaces**: `GET/POST /api/workspaces`, `PATCH/DELETE /api/workspaces/{workspace_id}`
- **Classrooms**: `GET/POST /api/classrooms`, `POST /api/classrooms/join`, `GET/PATCH/DELETE /api/classrooms/{classroom_id}`, `PATCH /api/classrooms/{id}/workspace`, `POST/PATCH/DELETE /api/classrooms/{id}/members*`, `GET/POST/PATCH/DELETE /api/classrooms/{id}/posts*`, `POST /api/classrooms/{id}/posts/ai-draft`, `GET/POST/PATCH/DELETE /api/classrooms/{id}/attachments*`, `GET/POST/DELETE /api/classrooms/{id}/repositories*`
- **Course Materials, Submissions & Quizzes**: `GET /api/materials/eligible-classrooms`, `GET /api/materials/classrooms/{id}/sources`, `POST /api/materials/generate`, `GET /api/materials/logs`, `GET /api/classrooms/{id}/materials`, `POST /api/classrooms/{id}/materials/upload`, `GET/PATCH/DELETE /api/materials/{id}`, `GET /api/materials/{id}/download`, `GET/POST /api/materials/{id}/submissions`, `GET /api/materials/{id}/submissions/{sid}/download`, `PATCH /api/materials/{id}/submissions/{sid}/grade`, `POST /api/materials/{id}/quiz/submit`, `GET /api/materials/{id}/quiz/attempts`, `PATCH /api/materials/{id}/quiz/attempts/{aid}/grade`, `PATCH /api/materials/{id}/quiz/release`
- **Repositories**: `GET/POST /api/repositories`, `GET/PATCH/DELETE /api/repositories/{repo_id}`, `POST/DELETE /api/repositories/{repo_id}/permissions*`, `GET/POST/PATCH/DELETE /api/repositories/{repo_id}/attachments*`
- **Chats, Branching, Files, RAG & SSE**: `GET/POST /api/chats`, `GET/PATCH/DELETE /api/chats/{chat_id}`, `PATCH /api/chats/{chat_id}/branches/select`, `DELETE /api/chats/{chat_id}/messages/{message_id}`, `POST /api/chats/{chat_id}/fork`, `POST /api/chats/{chat_id}/duplicate`, `GET/POST/DELETE /api/chats/{chat_id}/repositories*`, `GET/POST/DELETE /api/chats/{chat_id}/attachments*`, `GET /api/chats/{chat_id}/available-files`, `POST /api/chats/{chat_id}/stream`, `GET /api/chats/{chat_id}/rag/status`, `POST /api/chats/{chat_id}/rag/ingest`, `POST /api/chats/{chat_id}/compact`, `GET/POST /api/chats/{chat_id}/images*`
- **Providers & MCP**: `GET /api/providers`, `GET /api/models`, `GET /api/specs`, `GET /api/mcp/servers`, `POST /api/mcp/servers/{server_id}/tools/{tool_name}`
- **Admin (`L1`)**: `GET/POST/PATCH/DELETE /api/admin/users*`, `POST /api/admin/users/{id}/suspend|unsuspend`, `GET/POST/DELETE /api/admin/invites*`, `GET /api/admin/cleanup/deleted-users`, `POST /api/admin/cleanup/purge`, `GET /api/admin/org-settings`, `POST/DELETE /api/admin/config/api-key*`, `POST /api/admin/config/default-provider`, `POST /api/admin/ping-model`, `POST /api/admin/mcp/{server_id}/ping`, `GET /api/admin/audit-logs`

---

## 8. Dependencies and Technology Stack

Core dependencies in `requirements.txt`:
- **Web & Streaming**: `fastapi`, `uvicorn`, `sse-starlette`, `python-multipart`, `pydantic`, `PyJWT`
- **HTTP & CLI**: `httpx`, `rich`
- **MCP & Web Search**: `mcp` (2.x), `ddgs`, `beautifulsoup4`, `lxml`
- **Documents, PDF, OCR & ML/Vector**: `numpy`, `fpdf2`, `pypdf`, `pypdfium2`, `python-docx`, `PIL`, `cv2`, `easyocr`, `pytesseract`, `paddleocr`, `paddlepaddle`, `psutil`, `torch`

---

## 9. Configuration and Environment

Managed via `.env` and `EnvManager` (`server/config/env_manager.py`):
- **Network**: `AODLF_HOST` (`127.0.0.1`), `AODLF_PORT` (`8000`), `AODLF_ALLOWED_ORIGINS` (auto-includes localhost + bind host; comma-separated extras for Tailscale/custom origins).
- **Providers (Optional & Server-Side)**: `OLLAMA_BASE_URL`, `CUSTOM_ENDPOINT_URL`, `OPENAI_API_KEY`, `GROQ_API_KEY`, `DEEPSEEK_API_KEY`, `ANTHROPIC_API_KEY`, `OPENROUTER_API_KEY`, `DEFAULT_PROVIDER`.
- **Notifications (Optional)**: `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM`.

---

## 10. Resolved Caveats & Known Gaps vs. Vision

### Resolved In v0.4.3
- **Generate Material Workspace (`/generate-material`) & Course Material Tab**: Added AI material generation (`assignment`, `quiz`, `flashcards`, `revision_notes`) from classroom uploads, linked repositories, and optional draft uploads; scrollable source picker (repositories first, then independent files); generation activity log with single-material multi-tab pop-up editor; Classroom **Course Material** tab (hidden from members when no visible materials exist) with PDF rendering via `fpdf2` for generated assignments/revision notes, assignment submissions & numeric grading, single-attempt MCQ quizzes with owner manual override & result release gating, and flash card tiles with animated Hide/Unhide.
- **Pedagogical Safeguards, Notifications, Sorting & Bug Fixes**: Strengthened `CLASSROOM_MODE_SYSTEM_ADDENDUM` against direct-answer spoonfeeding and unreleased assessment leaks; added classroom unread badge counts (`unread_count` + `mark_classroom_seen`); added A–Z default sorting + sort/ownership filters on Classrooms and Repositories; fixed `HybridVectorStore.clear_documents`, invited user immediate `'active'` status, separate local invite URL/token logging (`data/invites_log.json`), deferred multi-file delete confirmation in Conversation File Menu, sectioned Classroom conversation file picker, reactive upload/visibility/delete controls, and cleaner `/me` and repository navigation.
- **Tailscale Funnel Public URL Reporting**: `aodlf start -d` / `main.py -d` captures and prints the `tailscale funnel` command output and resolved public HTTPS Funnel URL (`public_url` persisted in `data/server.pid.json` and shown in `aodlf status`).
- **In-Mode Browser Back/Forward Navigation (`popstate`)**: Wired `popstate` listeners across Classroom, Research, Repositories, and Admin pages so browser Back/Forward arrows update DOM views seamlessly without refreshing.
- **Default `/me` Landing & Strict `/suspended` Access Gating**: `/` and post-auth redirects now land on `/me`; `/suspended` verifies active suspension state (redirecting non-suspended authenticated users to `/me` and unauthenticated visitors to `/login`) and removes all logos/icons from the suspended screen. Pending accounts use a yellow status dot against the user's name instead of a pending logo.
- **One-Time Dismissible Monitoring Notice**: Added `users.monitoring_notice_seen` + `POST /api/auth/me/dismiss-notice` so the monitoring banner appears once upon first active registration/login after approval and remains dismissed after clicking `✕`.
- **Classroom Sidebar, Centered `+` Icon & Interactive AI Notice Drafting**: Removed sidebar `+ Classroom` button, grouped `+ Workspace` and `+ Chat` below `"Independent Conversations"`, fixed `+ Create Classroom` / `+ Create Repository` SVG `+` centering, and upgraded `POST /api/classrooms/{id}/posts/ai-draft` to always use the simplest generative model, generate both `title` and `draft`, and keep the modal open (`Generate Draft` -> `Please wait...` -> preview -> `Continue`).
- **Redesigned Chat Composer, Multi-File Dropdown & Unified File Manager Modal**: Expanded prompt textarea above a unified bottom toolbar (red/green provider connection dot with hover label, provider/model dropdowns, `📎 Files ▾`, `📚 Upload to RAG`, `📦 Link Repo`, Web Search, Send/Stop); removed the redundant header `RAG` button; added multi-file `attachment_ids` support, a 6-recent-files dropdown with filled/empty selection boxes + delete `✕` + always-visible `Open file menu`, and a File Manager modal with filled/empty Attach & immutable-grayed RAG selection boxes + `Apply changes`.
- **Hover Pop-Ups, Right-Click Context Menus & Halftone Backdrop Fix**: Added descriptive hover tooltips and custom context menus (`showContextMenu`) on chats, workspaces, classrooms, repositories, messages, posts, and files (preserving native browser right-click elsewhere), and replaced tiled `repeat-x` halftone CSS with non-overlapping radial-masked `cover` sizing.

### Resolved In v0.4.2
- **Phase 1 — ChromaDB Vector Store Migration**: Migrated `HybridVectorStore` (`server/rag/vector_store.py`) from SQLite to `chromadb.PersistentClient` with `BM25Okapi` hybrid ranking and `include=["documents", "metadatas", "embeddings"]` retrieval.
- **Phase 2 — In-Process Semantic Router & Confidence-Based Fallback**: Added `SemanticRouterService` (`server/routing/semantic_router.py`) classifying intents (`casual_chat`, `classroom_rag`, `deep_research`, `code_reasoning`, `multimodal_vision`) via `EmbeddingEngine`, with an explicit **Guaranteed Fallback Path** (`confidence < ROUTER_CONFIDENCE_THRESHOLD`) that defaults to the Heavy RAG + Complex pipeline and logs low-confidence events.
- **Phase 3 — `/me` Profile Page & Pending Status Gating**: Added `/me` (`web/me.html`, `web/js/page-me.js`) and `ACCOUNT_PENDING` (`403`) backend/frontend gating (`get_current_user` vs `get_current_user_allow_pending`), locking `pending` users to `/me` until approved by an administrator.
- **Self-Hosted Web Assets (`web/assets/`) & Light/Dark Theme**: Added subsetted WOFF2 variable fonts (`Plus Jakarta Sans`, `JetBrains Mono` with OFL licenses), multi-size `favicon.ico` + `apple-touch-icon.png`, Light/Dark logo & mode icons, and halftone grid backdrop texture (`web/assets/ATTRIBUTION.md`), served with `/favicon.ico`.
- **Detached Server Mode & Global CLI (`aodlf`, `aodlf-stop`)**: Added `server/core/process_manager.py`, `server/cli.py`, `pyproject.toml`, `main.py` lifecycle actions (`-d`/`--detach`, `stop`, `status`, `restart`, `logs`), `stop.bat`/`stop.sh`, and `python -m server.root_ctl server ...` with PID/create_time tracking (`data/server.pid.json`) and clean child-tree termination.

### Resolved In v0.4.1
- **Conversation Tree Branching & Interactive Chat UX**: Added `parent_message_id` / `branch_order` / `active_child_id` message trees (`chats.active_root_id`) with automatic legacy linear chat migration, `< x/y >` branch switchers, inline active-typing SSE streaming (removing the pop-up overlay), user menus (`Edit` branching at prompt, `Resend` branching at AI reply, `Copy`, `Delete`), AI menus (`Regenerate`, `Copy`, `Fork Chat` as `"<title> - FORK"`, independent `Delete`), smart leaf-vs-upstream deletion warnings, and stopped-stream `Retry` / `Discard`.
- **Highlight-to-Reply, Duplicate Chat & Name Collision Protection**: Added floating `Reply` / `Copy` selection pop-up, seamlessly attached off-primary `#reply-context-bar` above the composer (`Earlier, you/the user said: (...)`), `POST /api/chats/{id}/duplicate` cloning full trees, linked repos, attachments on disk & chat RAG DBs, and case-insensitive duplicate chat title detection with `(x)` numbering across manual renames, AI auto-titling, forks, and duplicates.
- **Sidebar & Reliability Upgrades**: Removed Research auto-open (`openChatInPane(null)`), redesigned Classroom/Research sidebars (pinning workspaces with 3-chat collapse/expand in-place), fixed `.msg-bubble` vertical whitespace and `_smart_title_case()` apostrophe/hyphen handling, fixed loopback Ollama proxy `403` + default localhost auto-check, and fixed Web Search MCP `wt-wt` DNS/stalls with `us-en` + cascade fallback (`yahoo` -> `duckduckgo` -> `bing` -> ...).
- Re-wired `BackgroundIntelligence.generate_predictive_questions()` into `BackendOrchestrator.process_turn_stream()`, fixed 2-pass router history serialization, and fixed scanned-PDF OCR 3-tuple unpacking.

### Remaining Gaps vs. Original Vision
| Feature | Priority | Notes |
|---------|----------|-------|
| Additional MCP servers (GitHub, StackOverflow, arXiv/scholarly) | Medium | Pluggable into `MCPClientManager`; currently only Web Search MCP is enabled |
| Practice Workspace (quizzes, flashcards) | Low / Deferred | Explicitly deferred for later phase |
| Vault & Revision Notes + Progress Tracking | Low / Deferred | Explicitly deferred for later phase |
| Desktop Electron wrapper & TLS/domain deployment | Low | Server runs cleanly over localhost/Tailscale first |

---

## 11. Immediate Next Steps

1. Run live end-to-end tests with configured models (`OPENAI_API_KEY` or server-side `OLLAMA_BASE_URL` enabled in Admin Settings -> Models & Ping).
2. Add additional MCP servers (`github`, `arxiv`, etc.) to `server/mcp/servers/` and register in `MCPClientManager` when ready.
3. Gather visual/UX feedback from live browser usage and polish styling or add Practice Workspace / Vault features in future milestones.

---

## 12. Long-Term Vision Roadmap

**Phase 1: Core Orchestration, Multimodal & Hybrid RAG — Complete**
- [x] Embedded hybrid Dense + BM25 + RRF RAG (`HybridVectorStore`)
- [x] Capability-based, hardware-aware routing + acyclic DAG delegation
- [x] Classroom Mode citation grounding & Exploration/Research Mode
- [x] Shared index-once `ScopedRAGPool` for Classrooms & Repositories

**Phase 2: Server–Web Platform, Branching Chat UX, RBAC & Initial MCP — Complete (`v0.4.1`)**
- [x] Multi-page Web UI (`/login`, `/suspended`, `/classroom`, `/repositories`, `/research`, `/admin`)
- [x] 4-tier RBAC (`L0` Root CLI through `L3` Member), invites, suspend, non-destructive delete + purge, unified audit logs
- [x] User registration approval workflow via Web Admin and Root CLI
- [x] Optional server-side providers, HTTP `503` offline guards, Stop/Cancel SSE, Markdown + Copy code blocks
- [x] Web Search MCP (`mcp` 2.x stdio `web_search` + SSRF-safe `fetch_webpage`)

**Phase 3: Extended MCP Ecosystem & Learning Workspaces — Upcoming**
- [ ] Additional MCP servers (GitHub, StackOverflow, arXiv / Semantic Scholar)
- [ ] Practice Workspace (quizzes, flashcards) & Progress tracking
- [ ] Vault (organized research notes & revision summaries)
- [ ] Optional Electron desktop shell & TLS/domain hardening
