# AODLF — Automated Open-Domain Learning Framework

> **v0.4.0** · Python · FastAPI · Multi-Page Web UI · Hybrid RAG · MCP · Multi-Provider AI Server

An organization-scoped, server-hosted AI learning and research platform. All inference connections, document processing, RAG indexing, RBAC authentication, and MCP tool execution run strictly server-side, exposed through a localhost/Tailscale FastAPI backend, a multi-page vanilla web interface, and a server-only Level 0 Root control CLI.

---

## Overview

AODLF combines strict curriculum-grounded study (**Classroom Mode**) with open-domain inquiry (**Research Mode**) inside a multi-user server architecture:

- **Classroom Mode** — Workspaces, moderated Classrooms, Main Channel announcements (with AI drafting), visible/hidden resource controls, and shared **Repositories** indexed once per scope and citation-grounded for students.
- **Research Mode** — Persistent personal conversations augmented with uploaded files, linked Repositories, episodic RAG recall, and optional live **Web Search MCP** grounding.
- **Strictly Server-Side Connections** — Browsers never talk directly to Ollama or cloud model APIs. Local providers (`ollama`, `custom`) are optional and remain disabled until an admin configures a server-reachable URL, and chats return clear HTTP `503` guidance if no provider is configured or reachable.

---

## Key Features

- **4-Tier Role-Based Access Control (RBAC) & Audit Logging**
  - **Level 0 (`Root Admin`)** — CLI-only role (`python -m server.root_ctl`); web login and chat UI are blocked by design.
  - **Level 1 (`Admin`)** — Organization user management, invites, suspension/unsuspension, non-destructive delete + opt-in data purge, provider/API key config, model & MCP health pings, and full audit log inspection (`Web` + `Root CLI` actions).
  - **Level 2 (`Teacher / Lead`)** & **Level 3 (`Student / Member`)** — Role-scoped Classroom moderation, org vs. personal Repositories, and isolated personal chats.
- **Account Suspension & Non-Destructive Deletion**
  - Suspended accounts are blocked from login (`HTTP 403 ACCOUNT_SUSPENDED`) and API access, redirected to `/suspended` with their suspension reason, and notified via SMTP/audit log.
  - Deleting a user preserves server data by default; admins/root can permanently purge retained chats, personal repositories, workspaces, and RAG/upload files in a separate explicit step.
- **Multi-Page Web UI (Zero External CDNs)**
  - Dedicated pages: `/login`, `/suspended`, `/classroom`, `/repositories`, `/research`, `/admin` (with `/` redirecting to `/classroom`, or `/?invite=...` to `/login?invite=...`).
  - Clean in-page modals (`showFormModal`, `showConfirmModal`), left-sidebar ordering (`Recent Conversations`, workspace-grouped Classrooms/Chats, and unassigned items below), file-picker uploads (`<input type="file">`), provider status badges, **■ Stop** / abort SSE streaming, safe Markdown & code-block Copy rendering (`renderMarkdownSafe`), and turn-end predictive follow-up chips.
- **Classrooms, Repositories & Index-Once `ScopedRAGPool`**
  - Classroom and Repository attachments are chunked and embedded **once** into isolated scope SQLite stores (`data/rag_classrooms/*.db`, `data/rag_repos/*.db`) and shared across linked chats via `extra_rag_contexts`, filtering by `visible` / `hidden` status and user permissions (`owner` / `edit` / `view`).
  - Member-created (`L3`) non-org Repositories are blocked (`403`) from being linked into another user's classroom while remaining usable in the member's own chats and member-created classrooms.
- **Tiered Intelligent Routing, Hierarchical Delegation & Hybrid RAG**
  - Capability-filtered, hardware-aware `SmartModelAssigner` (Basic / Complex / Vision tiers) across Ollama, Custom, OpenAI, Groq, DeepSeek, Anthropic, and OpenRouter.
  - Dual-pass semantic complexity classifier (forwarding recent conversation history on ambiguous prompts) and acyclic DAG model delegation (`basic`/`default` -> `vision`/`complex`).
  - Per-chat persistent Hybrid RAG (`Dense Cosine + Okapi BM25 + RRF`) with structure-aware chunking (`SmartChunker`), cumulative context compaction + Episodic RAG archival, and dynamic `ImageRegistry` OCR/Vision promotion.
- **Web Search MCP (`mcp` 2.x stdio)**
  - Extensible `MCPClientManager` running [web_search_server.py](server/mcp/servers/web_search_server.py) over stdio with two tools: `web_search` (DuckDuckGo via `ddgs`) and SSRF-hardened `fetch_webpage` (blocking localhost/private/link-local IPs). Toggleable per composer turn (`🌐 Web Search: On/Off`) with persisted `Web Sources` citations.

---

## Supported Providers

| Provider | Type | Notes |
|----------|------|-------|
| `ollama` | Local (Server) | Optional; disabled until `OLLAMA_BASE_URL` is configured on server |
| `custom` | Local (Server) | Optional OpenAI-compatible server endpoint (llama.cpp / vLLM / TGI) |
| `openai` | Cloud API | GPT-4o, GPT-4o-mini, o3-mini |
| `groq` | Cloud API | Fast LPU OpenAI-compatible inference |
| `deepseek` | Cloud API | DeepSeek-V3 / DeepSeek-R1 (reasoning traces) |
| `anthropic` | Cloud API | Claude Sonnet / Haiku / Opus |
| `openrouter` | Cloud API | Universal OpenAI-compatible gateway |

---

## Quick Start

### 1. Install Dependencies

```bash
pip install -r requirements.txt
```

> EasyOCR (or Tesseract) provides offline OCR fallback for images and scanned PDF pages when text density is above `TEXT_DENSITY_OCR_THRESHOLD`.

### 2. Initialize Organization & Create First Admin (Level 0 Root CLI)

```bash
python -m server.root_ctl init-org
python -m server.root_ctl create-admin --email admin@example.com --name "Org Admin"
```

### 3. Start the Server

**Windows:**
```bat
run.bat
```

**Linux / macOS:**
```bash
./run.sh
```

**Or directly with Python:**
```bash
python main.py --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` in your browser (sign in at `/login`; Swagger API docs are at `http://127.0.0.1:8000/docs`). Use `--host <tailscale-ip>` or set `AODLF_HOST` to expose over your Tailscale VPN.

---

## Level 0 Root Control CLI (`python -m server.root_ctl`)

| Command | Description |
|---------|-------------|
| `init-org` | Configure organization name, role presets (`education` / `corporate`), signup, and monitoring notice |
| `list-users` | List all accounts (`0`–`3`) including status and retained data counts |
| `create-admin` | Create a Level 1 Admin account |
| `create-user` | Create a user at access level `1`, `2`, or `3` |
| `invite` | Generate a direct invite token & `/login?invite=...` URL |
| `set-level` | Change a user's access level (`1`, `2`, or `3`) |
| `suspend` | Suspend an account without deleting stored data |
| `unsuspend` | Reactivate a suspended account |
| `delete-user` | Delete an account (`--purge-data` optional; data preserved by default) |
| `cleanup-deleted-data` | Inspect or permanently purge retained data of deleted users |
| `ping-models` | Ping server providers/models to check availability and latency |
| `audit-logs` | View recent unified audit log entries (`web` + `root_cli`) |
| `backup-db` | Create a safe SQLite backup snapshot in `data/backups/` |

---

## Server Pages & Key API Endpoints (`v0.4.0`)

- **Web Pages**: `/` (`302` redirect), `/login`, `/suspended`, `/classroom`, `/repositories`, `/research`, `/admin`
- **Health & Auth**: `/health` (`{"status": "online", "framework": "AODLF", "version": "0.4.0"}`), `/api/auth/org`, `/api/auth/invite/{token}`, `/api/auth/register`, `/api/auth/login`, `/api/auth/me`, `/api/auth/logout`
- **Workspaces & Classrooms**: `/api/workspaces/*`, `/api/classrooms/*` (join by code, members, posts + AI draft, visible/hidden attachments, linked repositories)
- **Repositories**: `/api/repositories/*` (CRUD, `owner`/`edit`/`view` ACLs, visible/hidden attachments)
- **Chats, RAG & Streaming**: `/api/chats/*`, `/api/chats/{id}/repositories`, `/api/chats/{id}/attachments`, `/api/chats/{id}/rag/status`, `/api/chats/{id}/rag/ingest`, `/api/chats/{id}/compact`, `/api/chats/{id}/images`, `POST /api/chats/{id}/stream` (6-event SSE with disconnect cancellation + optional `enable_web_search`)
- **Providers & Models**: `GET /api/providers`, `GET /api/models`, `GET /api/specs`
- **MCP**: `GET /api/mcp/servers`, `POST /api/mcp/servers/{server_id}/tools/{tool_name}`, `POST /api/admin/mcp/{server_id}/ping`
- **Admin**: `/api/admin/users/*`, `/api/admin/invites/*`, `/api/admin/cleanup/*`, `/api/admin/org-settings`, `POST/DELETE /api/admin/config/api-key`, `POST /api/admin/config/default-provider`, `POST /api/admin/ping-model`, `GET /api/admin/audit-logs`

---

## Configuration (`.env`)

```env
# Network & CORS (optional; defaults to 127.0.0.1:8000)
AODLF_HOST="127.0.0.1"
AODLF_PORT="8000"
# AODLF_ALLOWED_ORIGINS="http://100.x.y.z:8000"

# Default provider (optional: auto-selects first connected if unset)
# DEFAULT_PROVIDER="openai"

# Local providers (optional — disabled unless URL is explicitly set)
# OLLAMA_BASE_URL="http://localhost:11434"
# CUSTOM_ENDPOINT_URL="http://localhost:8080/v1"

# Cloud providers (set any you want to use)
OPENAI_API_KEY="sk-..."
# GROQ_API_KEY="gsk_..."
# DEEPSEEK_API_KEY="sk-..."
# ANTHROPIC_API_KEY="sk-ant-..."
# OPENROUTER_API_KEY="sk-or-..."

# Optional SMTP notifications for invites & suspensions
# SMTP_HOST="smtp.example.com"
# SMTP_PORT="587"
# SMTP_USER=""
# SMTP_PASS=""
# SMTP_FROM="aodlf@example.com"
```

Providers, API keys, and `DEFAULT_PROVIDER` can also be updated or disabled live in **Admin Settings -> Models & Ping** without restarting.

---

## Project Status

### Implemented in v0.4.0
- Multi-user Server–Web architecture with SQLite persistence (`data/aodlf.db`), JWT auth, 4-tier RBAC, invites, suspension lockscreen, non-destructive delete + explicit purge, and unified `web` + `root_cli` audit logs.
- Multi-page web UI (`/login`, `/suspended`, `/classroom`, `/repositories`, `/research`, `/admin`) with custom modal dialogs, Markdown/code Copy rendering, **■ Stop** SSE abort, predictive suggestions, and zero external CDN assets.
- Workspaces, Classrooms, and Repositories sharing a single index-once `ScopedRAGPool` per classroom/repository with `visible`/`hidden` resource controls.
- Fixed OCR 3-tuple handling, 2-pass router history serialization & chunked classification, predictive follow-up generation, optional server-side local providers (`ollama`/`custom`), and offline `503` connection guards.
- Web Search MCP (`mcp` 2.x stdio `MCPClientManager` + DuckDuckGo search + SSRF-safe webpage fetcher).

### Planned Next
- Additional MCP servers (GitHub, StackOverflow, arXiv / scholarly databases) plugged into `MCPClientManager`.
- Learning Workspaces: Practice Workspace (quizzes, flashcards), personal Vault / revision notes, and progress tracking.
- End-to-end live model verification, visual polish pass, optional Electron wrapper, and TLS/domain deployment hardening.

For complete module details and design notes, see [`implementation_tracker.md`](implementation_tracker.md).

---

## Tech Stack

| Component | Technology |
|-----------|-----------|
| Backend Framework | FastAPI + Uvicorn |
| Root CLI | `argparse` + Rich |
| Persistence & Auth | SQLite (WAL) + PyJWT + PBKDF2-HMAC-SHA256 |
| Frontend UI | Multi-page HTML + CSS + Vanilla ES Modules (`fetch` / SSE) |
| Streaming & HTTP | `sse-starlette` + `httpx` (async) |
| MCP Runtime | `mcp` 2.x (`MCPServer` / `ClientSession` stdio) + `ddgs` + `beautifulsoup4` |
| Hybrid RAG Search | SQLite + NumPy (Dense Cosine + Okapi BM25 + RRF) |
| Embeddings | Ollama `/api/embed` -> OpenAI `text-embedding-3-small` -> Local 512-d Hash |
| Multimodal & OCR | Pillow, OpenCV, `pypdf`, `pypdfium2`, `python-docx`, EasyOCR / Pytesseract |
