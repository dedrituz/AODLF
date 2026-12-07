# AODLF — Automated Open-Domain Learning Framework

> **v0.4.3** · Python · FastAPI · Multi-Page Web UI · Hybrid RAG (ChromaDB) · MCP · Multi-Provider AI Server

An organization-scoped, server-hosted AI learning and research platform. All inference connections, document processing, RAG indexing, RBAC authentication, and MCP tool execution run strictly server-side, exposed through a localhost/Tailscale FastAPI backend, a multi-page vanilla web interface, and a server-only Level 0 Root control CLI.

---

## Overview

AODLF combines strict curriculum-grounded study (**Classroom Mode**) with open-domain inquiry (**Research Mode**) inside a multi-user server architecture:

- **Classroom Mode** — Workspaces, moderated Classrooms, Main Channel announcements (with AI drafting), visible/hidden resource controls, and shared **Repositories** indexed once per scope and citation-grounded for students.
- **Research Mode** — Persistent personal conversations augmented with uploaded files, linked Repositories, episodic RAG recall, and optional live **Web Search MCP** grounding.
- **Strictly Server-Side Connections** — Browsers never talk directly to Ollama or cloud model APIs. Local Ollama (`http://localhost:11434`) auto-checks by default (with loopback proxy bypass) unless explicitly disabled in Admin Settings, `custom` endpoints stay disabled until configured, and chats return clear HTTP `503` guidance if no provider is configured or reachable.

---

## Key Features

- **4-Tier Role-Based Access Control (RBAC) & Audit Logging**
  - **Level 0 (`Root Admin`)** — CLI-only role (`python -m server.root_ctl`); web login and chat UI are blocked by design.
  - **Level 1 (`Admin`)** — Organization user management, invites, suspension/unsuspension, non-destructive delete + opt-in data purge, provider/API key config, model & MCP health pings, and full audit log inspection (`Web` + `Root CLI` actions).
  - **Level 2 (`Teacher / Lead`)** & **Level 3 (`Student / Member`)** — Role-scoped Classroom moderation, org vs. personal Repositories, and isolated personal chats.
- **Account Suspension & Non-Destructive Deletion**
  - Suspended accounts are blocked from login (`HTTP 403 ACCOUNT_SUSPENDED`) and API access, redirected to `/suspended` with their suspension reason, and notified via SMTP/audit log.
  - Deleting a user preserves server data by default; admins/root can permanently purge retained chats, personal repositories, workspaces, and RAG/upload files in a separate explicit step.
- **Multi-Page Web UI (Zero External CDNs, Self-Hosted Assets)**
  - Dedicated pages: `/login`, `/me`, `/suspended`, `/classroom`, `/repositories`, `/research`, `/admin` (with `/` and post-login redirecting to `/me`, `/?invite=...` to `/login?invite=...`, and `/suspended` strictly gated to actual suspended accounts).
  - Self-hosted variable WOFF2 typography (`Plus Jakarta Sans`, `JetBrains Mono`), Light/Dark branding & icons, dismissible one-time monitoring banner, seamless browser Back/Forward (`popstate`) history inside modes, interactive hover details, and custom right-click context menus.
  - Streamlined chat composer with expanded prompt box, bottom provider/model controls with hoverable red/green provider connection dot, multi-file attachment/mention dropdown (6 most recent files + always-available File Manager modal with filled/empty selection boxes and immutable RAG status), inline active-typing SSE streaming, `< x/y >` conversation branching, message action menus, highlight-to-reply quote bar, full chat duplication, and duplicate-name collision checks.
- **Classrooms, Repositories & Index-Once `ScopedRAGPool`**
  - Classroom and Repository attachments are chunked and embedded **once** into isolated scope SQLite stores (`data/rag_classrooms/*.db`, `data/rag_repos/*.db`) and shared across linked chats via `extra_rag_contexts`, filtering by `visible` / `hidden` status and user permissions (`owner` / `edit` / `view`).
  - Member-created (`L3`) non-org Repositories are blocked (`403`) from being linked into another user's classroom while remaining usable in the member's own chats and member-created classrooms.
- **Tiered Intelligent Routing, Hierarchical Delegation & Hybrid RAG**
  - Capability-filtered, hardware-aware `SmartModelAssigner` (Basic / Complex / Vision tiers) across Ollama, Custom, OpenAI, Groq, DeepSeek, Anthropic, and OpenRouter.
  - Dual-pass semantic complexity classifier (forwarding recent conversation history on ambiguous prompts) and acyclic DAG model delegation (`basic`/`default` -> `vision`/`complex`).
  - Per-chat persistent Hybrid RAG (`Dense Cosine + Okapi BM25 + RRF`) with structure-aware chunking (`SmartChunker`), cumulative context compaction + Episodic RAG archival, and dynamic `ImageRegistry` OCR/Vision promotion.
- **Web Search MCP (`mcp` 2.x stdio)**
  - Extensible `MCPClientManager` running [web_search_server.py](server/mcp/servers/web_search_server.py) over stdio with two tools: `web_search` (DuckDuckGo via `ddgs`) and SSRF-hardened `fetch_webpage` (blocking localhost/private/link-local IPs). Toggleable per composer turn (`🌐 Web Search: On/Off`) with persisted `Web Sources` citations.
- **Declarative Tailscale Funneling**
  - Server manages background `tailscale funnel` lifecycle via `.env` (`AODLF_FUNNEL_ENABLED=true`), printing the public Funnel URL automatically during `aodlf start -d`, displaying it in `aodlf status`, and cleaning up on shutdown.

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
run.bat --detach
stop.bat
```

**Linux / macOS:**
```bash
./run.sh
./run.sh --detach
./stop.sh
```

**Or directly with Python / Global CLI (`aodlf` & `aodlf-stop`):**
```bash
# Local Python entrypoint
python main.py --host 127.0.0.1 --port 22489
python main.py --detach
python main.py stop

# Global CLI (works from any directory after `pip install -e .`)
aodlf start -d
aodlf status
aodlf logs -n 40
aodlf stop        # or `aodlf-stop`
aodlf root list-users   # forwards any Root CLI command (`server.root_ctl`)
```

Open `http://127.0.0.1:22489` in your browser (sign in at `/login`; Swagger API docs are at `http://127.0.0.1:22489/docs`). Use `--host <tailscale-ip>` or set `AODLF_HOST` to expose over your Tailscale VPN.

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
| `approve-user` | Approve pending users (status `'pending'` $\rightarrow$ `'active'`) |
| `suspend` | Suspend an account without deleting stored data |
| `unsuspend` | Reactivate a suspended account |
| `delete-user` | Delete an account (`--purge-data` optional; data preserved by default) |
| `cleanup-deleted-data` | Inspect or permanently purge retained data of deleted users |
| `ping-models` | Ping server providers/models to check availability and latency |
| `audit-logs` | View recent unified audit log entries (`web` + `root_cli`) |
| `backup-db` | Create a safe SQLite backup snapshot in `data/backups/` |
| `server` | Start (`-d`), stop, restart, check status, or tail logs of the AODLF server |

---

## Server Pages & Key API Endpoints (`v0.4.3`)

- **Web Pages**: `/` (`302` → `/me`, or `/?invite=...` → `/login?invite=...`), `/login`, `/me`, `/suspended` (strictly gated), `/classroom`, `/repositories`, `/research`, `/generate-material`, `/admin`
- **Health & Auth**: `/health` (`{"status": "online", "framework": "AODLF", "version": "0.4.3"}`), `/api/auth/org`, `/api/auth/invite/{token}`, `/api/auth/register`, `/api/auth/login`, `/api/auth/me`, `/api/auth/me/dismiss-notice`, `/api/auth/logout`
- **Workspaces & Classrooms**: `/api/workspaces/*`, `/api/classrooms/*` (join by code, members, posts + AI draft, visible/hidden attachments, linked repositories, Course Material tab)
- **Course Materials, Submissions & Quizzes**: `/api/materials/eligible-classrooms`, `/api/materials/classrooms/{id}/sources`, `/api/materials/generate`, `/api/materials/logs`, `/api/classrooms/{id}/materials*`, `/api/materials/{id}*` (download as `fpdf2` PDF or original file, assignment submissions & numeric grading, single-attempt MCQ quizzes with manual override & result release)
- **Repositories**: `/api/repositories/*` (CRUD, `owner`/`edit`/`view` ACLs, visible/hidden attachments)
- **Chats, Branching, RAG & Streaming**: `/api/chats/*`, `PATCH /api/chats/{id}/branches/select`, `DELETE /api/chats/{id}/messages/{mid}`, `POST /api/chats/{id}/fork`, `POST /api/chats/{id}/duplicate`, `/api/chats/{id}/repositories`, `/api/chats/{id}/attachments`, `/api/chats/{id}/available-files`, `/api/chats/{id}/rag/status`, `/api/chats/{id}/rag/ingest`, `/api/chats/{id}/compact`, `/api/chats/{id}/images`, `POST /api/chats/{id}/stream` (6-event SSE with disconnect cancellation, branching turns, & Admin-gated native MCP tool calling)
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

# Local providers (Ollama auto-checks localhost:11434 unless set to "disabled"; Custom stays disabled until set)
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

### Implemented in v0.4.3
- **Generate Material Workspace & Classroom Course Material Tab**: Added `/generate-material` (gated to owners/moderators of classrooms with uploaded/linked resources), scrollable source selection (repositories first, independent files second + draft uploads), generation log with multi-tab pop-up editor, Classroom **Course Material** tab, `fpdf2` PDF download for generated assignments & revision notes, assignment submissions & numeric grading, single-attempt MCQ quizzes with manual override & result release, flash card tiles with fade-in/out Hide/Unhide, and Classroom pedagogical/confidentiality safeguards.
- **UX, Reactive Controls & Bug Fixes**: Fixed `HybridVectorStore.clear_documents` deletion crash, active status for invited users, separate Invite URL/Token local log (`data/invites_log.json`), classroom unread notification badges, A–Z default sorting + filters, reactive resource upload/visibility/delete states, deferred delete selection boxes in Conversation File Menu, and sectioned Classroom conversation file picker.
- **Self-Hosted Web Assets & Theme Polish**: Added subsetted variable WOFF2 fonts (`Plus Jakarta Sans`, `JetBrains Mono`), Light/Dark branding & icons, and non-overlapping radial-masked halftone backdrop. Removed pending/suspended logos and added yellow status dots next to pending account names.
- **Default `/me` Landing, `/suspended` Gating & One-Time Notice**: `/` and post-auth redirects land on `/me`; `/suspended` redirects unauthorized or non-suspended users; `#monitoring-banner` is dismissible once per user (`POST /api/auth/me/dismiss-notice`).
- **In-Mode `popstate` History & Classroom UX**: Browser Back/Forward updates views without refreshing inside Classroom, Research, Repositories, and Admin; Classroom sidebar groups `+ Workspace` & `+ Chat` below `"Independent Conversations"`; `+` icons are SVG-centered; **Ask AI to Draft** uses the simplest generative model, generates both title & notice, and previews them in-modal before **Continue**.
- **Redesigned Chat Composer, Multi-File Dropdown & File Manager**: Expanded prompt box, bottom provider/model controls with red/green status dot, `📎 Files ▾` dropdown (6 recent files with filled/empty boxes, `✕` delete, and `Open file menu`), unified File Manager modal (Attach & immutable RAG boxes + `Apply changes`), hover tooltips, and custom right-click context menus.
- **Tailscale Funnel URL Reporting**: `aodlf start -d` prints the `tailscale funnel` output and public HTTPS URL, and `aodlf status` displays `Public URL`.

### Implemented in v0.4.2
- **Phase 1 — ChromaDB Vector Store**: Migrated `HybridVectorStore` to `chromadb.PersistentClient` + `BM25Okapi` hybrid search (Dense Cosine + Okapi BM25 + RRF).
- **Phase 2 — In-Process Semantic Router & Guaranteed Fallback**: Added `SemanticRouterService` for embedding-based intent classification (`casual_chat`, `classroom_rag`, `deep_research`, `code_reasoning`, `multimodal_vision`) and a confidence-threshold fallback (`ROUTER_CONFIDENCE_THRESHOLD`) that defaults uncertain prompts to Heavy RAG + Complex tier.
- **Phase 3 — `/me` Profile & Status-Based Gating**: Added `/me` profile UI and `ACCOUNT_PENDING` gating across FastAPI dependencies and vanilla JS page bootstraps, restricting `pending` accounts to `/me` until approved.

### Implemented in v0.4.1
- Tree-structured chat branching under one parent conversation (`parent_message_id`, `branch_order`, `active_child_id`) with `< x/y >` branch switchers, inline Edit/Resend/Regenerate/Copy/Fork Chat (`"<old title> - FORK"`), and recursive downward subtree deletion with downstream warnings.
- Inline active-typing streaming inside `#chat-messages`, highlight-to-reply/copy pop-up with off-primary attached quote bar (`Earlier, you/the user said: (...)`), full chat duplication (`POST /api/chats/{id}/duplicate`), and chat-wide duplicate title collision protection (`(x)` numbering).
- Multi-user Server–Web architecture with SQLite persistence (`data/aodlf.db`), JWT auth, 4-tier RBAC, invites, suspension lockscreen, non-destructive delete + explicit purge, and unified `web` + `root_cli` audit logs.
- Workspaces, Classrooms, and Repositories sharing a single index-once `ScopedRAGPool`, updated sidebar navigation (no Research auto-open; expandable classroom & 3-chat workspace drawers), Admin MCP Tools control panel, loopback Ollama auto-detection with proxy bypass, and cascade Web Search MCP.
- Declarative Tailscale Funneling (Hybrid Control): CLI updates desired state in` .env`; server automatically starts the background proxy on startup and cleans it up via` atexit `on shutdown.`

### Planned Next
- Additional MCP servers (GitHub, StackOverflow, arXiv / scholarly databases) plugged into `MCPClientManager`.
- Learning Workspaces: Practice Workspace (quizzes, flashcards), personal Vault / revision notes, and progress tracking.
- End-to-end live model verification, visual polish pass, optional Electron wrapper, and TLS/domain deployment hardening.

For complete module details and design notes, see [`IMPLEMENTATION_TRACKER.md`](IMPLEMENTATION_TRACKER.md).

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
| Hybrid RAG Search | ChromaDB + NumPy + `rank_bm25` (Dense Cosine + Okapi BM25 + RRF) |
| Embeddings | Ollama `/api/embed` -> OpenAI `text-embedding-3-small` -> Local 512-d Hash |
| Multimodal, PDF & OCR | `fpdf2`, Pillow, OpenCV, `pypdf`, `pypdfium2`, `python-docx`, EasyOCR / Pytesseract |
