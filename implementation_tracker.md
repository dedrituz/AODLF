# AODLF Implementation Tracker

> **Last Updated:** 6 October 2026, 20:55 IST
> **Version:** v0.3.4
> **Purpose:** Authoritative reference document for the current state of implementation. Intended for developer reference, agent context, and future modification anchoring. Complements `readme.md`.

---

## Table of Contents

1. [Project Vision Summary](#1-project-vision-summary)
2. [Architecture Overview](#2-architecture-overview)
3. [Module-by-Module Implementation Status](#3-module-by-module-implementation-status)
4. [Feature Deep-Dives](#4-feature-deep-dives)
5. [SSE Event Protocol](#5-sse-event-protocol)
6. [Slash Command System](#6-slash-command-system)
7. [API Endpoints](#7-api-endpoints)
8. [Dependencies and Technology Stack](#8-dependencies-and-technology-stack)
9. [Configuration and Environment](#9-configuration-and-environment)
10. [Known Gaps vs. Vision](#10-known-gaps-vs-vision)
11. [Immediate Next Steps](#11-immediate-next-steps)
12. [Long-Term Vision Roadmap](#12-long-term-vision-roadmap)

---

## 1. Project Vision Summary

AODLF (Automated Open-Domain Learning Framework) was conceived as an **adaptive, modular AI educational platform** with two distinct modes:

- **Classroom Mode** — RAG-restricted responses strictly from uploaded syllabus/course materials for factual accuracy
- **Personal/Exploration Mode** — Unrestricted open-domain queries via external MCP-backed tools (GitHub, StackOverflow, scholarly databases)

Supporting these modes are three planned workspaces:
- **Practice Workspace** — Quizzes, flashcards
- **Exploration Workspace** — Open-domain inquiry
- **Vault** — Organized personal research and revision notes hub

The platform's architectural philosophy (as described in `proj-idea/backend-guide.md`) centers on:
- **Modular Decoder Pattern**: All media types as "plugins" with a standard `decode()` interface returning Annotated Context Objects
- **Event-Driven Streaming (SSE)**: Multi-channel real-time status, thinking, and response streams
- **Provider Abstraction**: Unified inference interface for seamless local/cloud switching
- **Tiered Complexity Routing**: 3-tier decision engine (heuristic → lightweight classifier → execution)
- **Multimodal Decision Logic**: OCR vs. Vision path selection via text-density analysis

**Current Status**: The backend infrastructure layer is largely built and functional. The educational domain features (RAG, workspaces, Classroom Mode, Vault) are **not yet started**. The platform is currently a powerful general-purpose AI chat backend with intelligent routing, not yet the domain-specific learning platform envisioned.

---

## 2. Architecture Overview

```
AODLF/
├── main.py                          # Entry point: CLI or FastAPI server
├── run.bat / run.sh                 # Quick launch scripts
├── requirements.txt                 # Python dependencies
├── .env                             # API keys and endpoint config (gitignored)
│
└── app/
    ├── __init__.py                  # Version declaration (v0.3.4)
    ├── api/
    │   ├── routes.py                # FastAPI route definitions (7 endpoints)
    │   └── sse_handler.py           # SSE StreamChunk → wire format formatter
    ├── cli/
    │   ├── interface.py             # Full interactive CLI lifecycle (5-step flow)
    │   ├── commands.py              # Slash command dispatcher and handlers
    │   └── animations.py           # Rich spinner/loading animation wrapper
    ├── config/
    │   ├── settings.py              # Constants, provider registry, pricing table
    │   └── env_manager.py          # .env read/write, key validation, placeholder detection
    ├── core/
    │   ├── orchestrator.py          # Central Decision Engine (full request pipeline)
    │   ├── context_manager.py       # Conversation history + semantic compaction
    │   └── background_tasks.py      # Auto-titling + predictive follow-up questions
    ├── multimodal/
    │   ├── media_router.py          # OCR vs. Vision path decision logic
    │   ├── ocr_engine.py            # Triple-backend OCR (PaddleOCR → EasyOCR → Tesseract)
    │   ├── doc_loader.py            # Document parser (PDF hybrid, DOCX, plain text, code)
    │   └── context_formatter.py     # AnnotatedContextObject data class + prompt block formatter
    ├── providers/
    │   ├── base.py                  # Abstract base: BaseProvider, ModelInfo, Message, StreamChunk
    │   ├── manager.py               # Provider discovery, caching, connection testing
    │   ├── ollama_provider.py       # Ollama local inference integration
    │   └── cloud_providers.py       # OpenAI-compatible cloud providers (OpenAI, Groq, DeepSeek, etc.)
    ├── routing/
    │   ├── router.py                # IntelligentRouter: heuristic + semantic classification
    │   ├── smart_assignment.py      # SmartModelAssigner: model-to-tier mapping
    │   └── system_scanner.py        # Hardware scanner (CPU, RAM, GPU/VRAM via torch/nvidia-smi)
    └── storage/
        └── chat_store.py            # JSON-based session persistence (not yet wired into CLI)
```

**Data Flow (Single Request):**
```
User Input
    → Orchestrator.process_turn_stream()
        → File path detection (regex extraction or explicit attach)
        → DocumentLoader.validate_and_resolve_path()
        → [If image] MediaRouter.decide_route() → OCR or Vision path
        → [If document] DocumentLoader.load_document_async() → AnnotatedContextObject
        → IntelligentRouter.route_prompt() → RoutingDecision (basic/complex/vision/override)
        → ContextManager.add_user_message() + check_and_compact()
        → Provider.generate_stream() → SSE chunks (status / thought_delta / content_delta / metadata)
        → ContextManager.add_assistant_message()
        → BackgroundIntelligence.generate_auto_title() [turn 1 only]
        → BackgroundIntelligence.generate_predictive_questions()
        → Final metadata StreamChunk (routing info + suggestions + session title + token totals)
```

---

## 3. Module-by-Module Implementation Status

### 3.1 `app/__init__.py` — Version Declaration
- **Status**: ✅ Complete
- Declares `__version__ = "0.3.3"` — consumed by CLI banner and FastAPI server startup message.

---

### 3.2 `app/config/settings.py` — Global Settings
- **Status**: ✅ Complete
- **Supported Providers Registry** (`SUPPORTED_PROVIDERS`): 7 providers — `ollama`, `openai`, `groq`, `deepseek`, `anthropic`, `openrouter`, `custom`
- Each `ProviderMeta` carries: `id`, `name`, `env_key`, `default_base_url`, `is_local`, `requires_key`, `description`
- **Model Pricing Table** (`MODEL_PRICING`): Input/output cost per 1M tokens for 10 known cloud models
- **Global Constants**:
  - `TIMEOUT_LOCAL_SECONDS = 180` (3 min warmup for local models)
  - `TIMEOUT_CLOUD_SECONDS = 30
  - `DEFAULT_MAX_CONTEXT_TOKENS = 8192`
  - `CONTEXT_COMPACT_THRESHOLD_RATIO = 0.70` (compact at 70% utilization)
  - TEXT_DENSITY_OCR_THRESHOLD = 0.30 (>30% text density → OCR path)
  - `DEFAULT_SYSTEM_PROMPT` = "do not use markdown in your response."
  - `DATA_DIR`, `SESSIONS_DIR` paths defined

---

### 3.3 `app/config/env_manager.py` — Environment Manager
- **Status**: ✅ Complete
- Reads `.env` from CWD or project root at startup
- Detects **placeholder values** (empty strings, `"your_api_key_here"`, `"sk-..."`, `null`, `none`, etc.) and reports them as `empty_or_placeholder` rather than valid configurations
- `update_key(provider_id, key_or_url)` writes directly to `.env` file and updates `os.environ` in real-time — no restart required
- Supports provider ID or raw env variable name lookup
- Local providers (Ollama, Custom) are always marked `configured=True` since they use URL, not API key
- `masked_value` property safely masks keys in UI output (shows first 4 and last 4 chars)

---

### 3.4 `app/providers/base.py` — Provider Abstractions
- **Status**: ✅ Complete
- **`ModelCapabilities`** dataclass: `completion`, `vision`, `tools`, `thinking`, `audio`, `embedding` flags
- **`ModelInfo`** dataclass: full model metadata including `id`, `name`, `provider_id`, `family`, `parameter_size`, `context_length`, `quantization`, `capabilities`, `cost_per_1m_input`, `cost_per_1m_output`, `is_local`, `description`
  - `display_tag` property: renders capability tags (Vision, Thinking, Tools, Local/Free, or cost per M)
- **`StreamChunk`** dataclass: `event_type`, `content`, `metadata` dict — the universal streaming unit
- **`Message`** dataclass: `role`, `content`, optional `images` list (base64 for vision), `metadata` dict
- **`BaseProvider`** ABC: enforces `test_connection()`, `list_models()`, `generate_stream()`, `warmup_model()` across all providers

---

### 3.5 `app/providers/ollama_provider.py` — Ollama Integration
- **Status**: ✅ Complete and functional
- **Connection Test**: `GET /api/tags` — reports model count if successful
- **Model Listing**: Fetches `/api/tags`, filters embedding models (`embed`, `embedding` in name)
  - Detects vision (`capabilities` list or `vis`/`vl` in name), thinking (`reason`/`r1` in name), tools from Ollama metadata
  - Parses parameter size from Ollama `details` or infers from model name tag (e.g., `gemma4:26b` → `26B`)
- **Warmup**: `POST /api/chat` with `num_predict: 1` — times the model load, enforces 3-minute timeout
- **Streaming**: `POST /api/chat` with `stream: true`
  - Parses Ollama NDJSON stream line by line
  - Handles both `message.thinking` field (for models with native thinking) and inline `<think>`/`<thought>` XML tags in `message.content`
  - Tracks `in_thinking_tag` state across chunks for proper split routing to `thought_delta` vs. `content_delta`
  - Emits final `metadata` chunk with: `model`, `provider`, `elapsed_seconds`, `prompt_tokens`, `eval_tokens`, `tokens_per_second`, `done`
- **Timeout**: 120s per stream request (configurable)

---

### 3.6 `app/providers/cloud_providers.py` — Cloud Provider Integration
- **Status**: ✅ Complete
- `OpenAICompatibleProvider`: generic class for any OpenAI-compatible endpoint
- **Providers instantiated via factory `create_cloud_provider()`**: `openai`, `groq`, `deepseek` have hardcoded default model catalogs as fallback if `/models` endpoint returns nothing
- **Connection Test**: `GET /models` — checks HTTP 200 and reports model count
- **Model Listing**: Filters out `embed`, `whisper`, `tts`, `dall-e`, `moderation` from live `/models` response; augments with pricing from `MODEL_PRICING` table
- **Streaming**: Full OpenAI SSE protocol (`data: {...}` lines, terminated by `data: [DONE]`)
  - Handles `delta.reasoning_content` (DeepSeek R1) and `delta.thinking` as `thought_delta` events
  - Tracks token count for `tokens_per_second` calculation
- **Vision Format**: Multi-part content array (`{"type": "text", ...}`, `{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,..."}}`) for vision-capable models
- **Default model catalogs**:
  - OpenAI: `gpt-4o`, `gpt-4o-mini`, `o3-mini`
  - Groq: `llama-3.3-70b-versatile`, `llama-3.1-8b-instant`
  - DeepSeek: `deepseek-chat`, `deepseek-reasoner`
  - Anthropic, OpenRouter, Custom: no hardcoded fallbacks (live fetch only)

---

### 3.7 `app/providers/manager.py` — Provider Manager
- **Status**: ✅ Complete
- Provider instances are **lazy-loaded and cached** in `provider_cache`
- `scan_and_test_all()`: iterates all 7 `SUPPORTED_PROVIDERS`, checks `.env` for each, tests live connectivity, caches model lists
- `ProviderConnectionReport`: rich diagnostic object (provider_id, name, is_local, configured, connected, status_message, empty_or_placeholder, models_count)
- `test_single_provider()`: test + model fetch for a single provider ID
- Model lists are cached in `model_cache` per provider

---

### 3.8 `app/routing/system_scanner.py` — Hardware Scanner
- **Status**: ✅ Complete
- **CPU**: `platform.processor()`, `psutil.cpu_count()` (physical and logical)
- **RAM**: `psutil.virtual_memory()` — total and available in GB
- **GPU/VRAM**: Primary: `torch.cuda.is_available()` + `torch.cuda.get_device_properties()`. Fallback: `nvidia-smi --query-gpu=name,memory.total,memory.free` subprocess (2-second timeout)
- **Parameter size recommendation** based on effective memory (VRAM if available, else available RAM):
  - ≥32 GB → `70B+`
  - ≥20 GB → `27B-35B`
  - ≥12 GB → `14B-20B`
  - ≥6 GB → `7B-9B`
  - <6 GB → `1B-4B`
- `summary` string: compact one-liner with all specs for display

---

### 3.9 `app/routing/smart_assignment.py` — Smart Model Assigner
- **Status**: ✅ Complete
- `TierAssignment` dataclass: `basic_model`, `complex_model`, `vision_model`, `default_model`, `provider_id`, `reasoning`
- **Tier assignment priority**:
  1. Exact match for known models: `gemma4-text:e4b`, `gemma4:26b`, `gemma4-vis:e4b` (original development context)
  2. Vision capability flag or `vis`/`vision` in model name
  3. Parameter count sorting (smallest → `basic`, largest → `complex`)
  4. Thinking/reasoner flag for `complex` tier preference
- `parse_param_num()`: parses `"26B"`, `"8b"`, `"e4b"`, `"400M"` etc. into floats for sorting
- Embedding models (`embed`, `embedding` in name) are excluded from all routing tiers

---

### 3.10 `app/routing/router.py` — Intelligent Router (v0.3.4)
- **Status**: ✅ Complete
- **Dual-Pass Semantic Classification**: Implements fast classification on the latest prompt, with a second pass using full conversation history if the model indicates context is needed (`needs_context`).
- **`RoutingDecision`** dataclass: `tier`, `selected_model`, `confidence`, `reason`, `is_multimodal`, `semantic_check_performed`, `needs_more_context`
- **Priority chain** in `route_prompt()`:

  **Priority 0 — Manual Override** (confidence: 1.0)
  If `override_model` is set, all prompts route here unconditionally.

  **Priority 1 — Multimodal/Vision Gate** (confidence: 0.95)
  If any raw image binary exists in the active context window (`context_has_images()`) OR the current turn has an image, route to vision tier. This persists across turns: a vision-path image in context locks the session to vision-capable models until context is cleared.

  **Priority 2 — Tier 1 Heuristics** (confidence: 0.90–0.95)
  Fast keyword matching:
  - **Simple**: 42 keywords (hello, define, translate, etc.) + word count < 25 + no complexity keywords → `basic` tier
  - **Code**: Code markers (` ``` `, `def `, `class `, `import `, SQL keywords, etc.) → `complex` tier  
  - **Complex**: 35 complexity keywords (prove, derive, algorithm, refactor, etc.) + word count > 20 → `complex` tier

  **Priority 3 — Tier 2 Semantic Classification** (confidence: 0.98)
  Falls through to here only when heuristics are ambiguous. Makes an async LLM call to the `basic_model` with a one-word classification prompt (`"complex"` or `"simple"`). **Fallback**: word count > 40 → complex. If ambiguity is detected, performs second pass using full conversation history for context-aware re-classification.

- Keyword sets: `COMPLEXITY_KEYWORDS` (35 entries), `SIMPLE_KEYWORDS` (42 entries), `CODE_MARKERS` (22 entries)

---

### 3.11 `app/multimodal/context_formatter.py` — Annotated Context Object
- **Status**: ✅ Complete
- `AnnotatedContextObject` dataclass: `type`, `source`, `method`, `confidence`, `content`, `metadata`
- `to_prompt_block()`: formats into an annotated XML-style block:
  ```
  [ATTACHED CONTEXT: /path/to/file.png]
  Method: OCR | Confidence: 0.97
  --- BEGIN CONTENT ---
  [extracted text]
  --- END CONTENT ---
  ```
  Prevents context drift by always labeling the origin and method of injected data.
- `to_json()` and `to_dict()` for API response serialization

---

### 3.12 `app/multimodal/ocr_engine.py` — Triple-Backend OCR
- **Status**: ✅ Complete
- **Hierarchy** (tries in order, uses first successful result):
  1. **PaddleOCR** (primary): angle classification enabled (`use_angle_cls=True`), OpenCV conversion (RGB→BGR, RGBA→BGR), confidence score extracted as `max_conf` across all detected lines
  2. **EasyOCR** (secondary): `verbose=False` to suppress logs, `['en']` language config
  3. **Pytesseract** (fallback): async via `loop.run_in_executor`, returns fixed `0.75` confidence
- All three backends fail gracefully (ImportError silently caught during `__init__`)
- Logging noise from PaddleOCR/PaddlePaddle suppressed globally via `logging.basicConfig(level=logging.ERROR)` and `warnings.filterwarnings("ignore")`
- Returns `("[OCR Engine: Unreadable/No Text. Route to Vision Model]", 0.0, "None")` when all backends fail — this sentinel is detected by callers

---

### 3.13 `app/multimodal/media_router.py` — Media Decision Router
- **Status**: ✅ Complete
- **Text density analysis** via PIL edge detection:
  1. Convert image to grayscale
  2. Apply `ImageFilter.FIND_EDGES`
  3. Binarize at threshold 50
  4. Compute mean pixel intensity ratio
  5. Scale by 3.5 (documents ~0.05–0.25 raw → scaled to 0.4–0.9)
  - Returns 0.0–1.0; 0.20 on error
- **Decision logic** in `decide_route()`:
  1. No vision model configured → force OCR path
  2. Density ≥ 0.30 AND OCR prompt keywords ≥ vision keywords → OCR
  3. Vision prompt keywords > OCR keywords → Vision
  4. Density < 0.30 → Vision
  5. Ambiguous → Vision (confidence: 0.60)
- **OCR prompt keywords** (13): read, transcribe, ocr, extract text, receipt, invoice, etc.
- **Vision prompt keywords** (16): describe, diagram, chart, color, scene, facial, etc.
- Fallback-to-OCR when no vision model: provides contextual reason string

---

### 3.14 `app/multimodal/doc_loader.py` — Document Loader
- **Status**: ✅ Complete
- **Supported file types** (image extensions): `.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`, `.gif`, `.tiff`
- **Supported document types**: `.pdf`, `.docx`, `.txt`, `.md`, `.json`, `.csv`, `.py`, `.html`, `.js`, `.ts`, `.c`, `.cpp`, `.rs`, `.go`, `.yaml`, `.yml`
- **Path validation** (strict absolute-only policy):
  - Windows: must have drive letter (`C:\`) or UNC path; rejects `.`, `~`, relative paths
  - Non-Windows: must be absolute, no leading `.`
  - Raises `PathValidationError` with user-friendly message including correct path format example
- **PDF Hybrid Parser** (`parse_pdf_hybrid()`):
  - Uses `pypdf` for digital text extraction per page
  - Threshold: < 35 alphanumeric characters → page is considered scanned/sparse
  - Scanned pages: rasterized at 2× scale via `pypdfium2`, saved as temp PNG, OCR'd, temp file deleted
  - Embedded images: extracted from each page via `pypdf.page.images`, OCR'd if > 120×60px and OCR result > 15 chars
  - Output: page-by-page annotated content with `[--- Page N of M ---]` headers
- **DOCX**: via `python-docx`, paragraph text joined with double newlines
- **Plain text/code**: UTF-8 read with `errors="replace"` fallback
- `encode_image_base64()`: reads file and returns base64 string for vision model payloads

---

### 3.15 `app/core/context_manager.py` — Context and Memory Manager
- **Status**: ✅ Complete
- **Token estimation**: heuristic `max(1, len(text) // 4)` — ~4 chars per token approximation
- **`context_has_images()`**: exact structural check — returns True only if any `Message.images` is non-null/non-empty. OCR sessions (text-only in `content`) return False, preserving lightweight model routing.
- **Compaction trigger**: auto-compacts when `total_tokens > limit * 0.70` AND message count > 4
- **Semantic compaction** (`force_compact()`):
  1. Keeps most recent 4 messages intact
  2. Builds history text from older messages
  3. Sends to LLM with summarization system prompt
  4. Stores result as `compacted_summary`, injected into `system` message for future inference
  5. **Fallback**: if LLM fails, generates heuristic 160-char snippets per message prefixed with `[CONVERSATION HISTORY SUMMARY - HEURISTIC]`
- `get_context_for_inference()`: assembles final message list: `[system_prompt + compacted_summary] + active_messages`
- Tracks `compaction_history` (list of dicts with token counts before/after each compaction)

---

### 3.16 `app/core/background_tasks.py` — Background Intelligence
- **Status**: ✅ Complete (runs synchronously after inference, not truly async/fire-and-forget yet)
- **`generate_auto_title()`**:
  - Triggered on `turn_count == 1` (first user message only)
  - Sends lightweight LLM call to `basic_model` with `max_tokens=15`, `temperature=0.2`
  - Strips quotes/punctuation from result; enforces 1–6 word length
  - Fallback: first 4 words of user prompt `.title()`-cased
- **`generate_predictive_questions()`**:
  - Runs after every response
  - Sends prompt + response snippet to `basic_model` with `max_tokens=150`, `temperature=0.3`
  - Parses numbered/bulleted list output; filters lines with `?` and length > 5
  - Returns 3–4 questions; fallback to 4 static generic questions
- **Note**: Both tasks run inline (blocking) after the main stream completes. A `status` event is emitted before predictive questions so the UI can show "Generating suggestions..." while waiting.

---

### 3.17 `app/core/orchestrator.py` — Central Decision Engine
- **Status**: ✅ Complete — full end-to-end pipeline
- **`SessionState`** dataclass: `session_id`, `title`, `active_provider_id`, `active_mode`, `override_model`, `has_vision_model`, `turn_count`, `total_tokens_used`, `system_prompt`
- **`extract_file_paths()`**: regex-based path extraction from raw user text — supports quoted paths and Windows/Unix absolute paths (does not extract relative paths)
- **`process_turn_stream()`** — full async generator pipeline:
  1. Guard: tier_assignment + provider must be configured
  2. File path detection (explicit attach or regex from input)
  3. Path validation via `DocumentLoader.validate_and_resolve_path()`
  4. Media branching: image → `MediaRouter.decide_route()` → OCR or Vision; document → `DocumentLoader.load_document_async()`
  5. `AnnotatedContextObject.to_prompt_block()` prepended to prompt
  6. Routing: `IntelligentRouter.route_prompt()` with `has_image` reflecting both current turn and context window
  7. Context assembly + `check_and_compact()`
  8. Provider streaming with chunk forwarding
  9. Post-response: `add_assistant_message()`, token accounting, auto-title (turn 1), predictive questions
  10. Final `metadata` StreamChunk with routing info, suggestions, session title, total token count

---

### 3.18 `app/cli/animations.py` — Loading Animations
- **Status**: ✅ Complete (minimal)
- `LoadingAnimation.run_with_spinner()`: wraps any async coroutine in a Rich `Live` spinner display
- Updates spinner text with elapsed time every 0.1s: `"Loading model 'x'" (12.3s / max 180s)`
- Does not implement its own timeout — relies on caller's `asyncio.wait_for`

---

### 3.19 `app/cli/commands.py` — Slash Command System
- **Status**: ✅ Complete — 13 registered commands (see [Section 6](#6-slash-command-system) for full detail)
- **Known bug**: `/compact` in `commands.py` (line 260) calls `self.orchestrator.context_manager.force_compact()` synchronously, but `force_compact()` is an `async` method that requires `await` and a provider reference. This will raise a TypeError at runtime when called from the CLI.

---

### 3.20 `app/cli/interface.py` — CLI Interface
- **Status**: ✅ Complete — full 5-step interactive lifecycle
- **Step 1 — Initialization**: scans all providers, displays connectivity table, shows detailed warning panel if no connections found
- **Step 2 — Provider Selection**: sortable table (connected first, then local-prioritized), inline key/URL input on failure
- **Step 3 — Model Routing Configuration**:
  - Optional hardware scan for local providers
  - Smart tier assignment display
  - 3-way choice: Accept / Veto & Customize / Select Single Model
  - **Veto mode**: sequential prompts for each of the 4 tiers; `cancel` at any step reverts
- **Step 4 — Model Warmup**: spinner animation, timeout enforcement (180s local, 30s cloud), retry loop
- **Step 5 — Chat Loop**: streaming display with live status updates, thinking traces (magenta), content (cyan), metadata summary, suggested follow-up questions
- **Vision alert banner** shown at chat start if no vision model configured
- **Attachment support**: paste full file paths (quoted or unquoted) inline in chat prompt

---

### 3.21 `app/api/routes.py` — FastAPI API
- **Status**: ✅ Complete — 7 endpoints (see [Section 7](#7-api-endpoints))
- CORS configured with `allow_origins=["*"]` for development
- Shared singleton instances for `env_manager`, `provider_manager`, `orchestrator`
- Auto-configures session on first `/api/chat` call for a provider

---

### 3.22 `app/api/sse_handler.py` — SSE Formatter
- **Status**: ✅ Complete
- `SSEFormatter.format_chunk()`: formats `StreamChunk` → `sse_starlette` compatible dict: `{"event": event_type, "data": json_string}`
- `to_sse_string()`: raw wire format for direct streaming without `sse_starlette`

---

### 3.23 `app/storage/chat_store.py` — Session Persistence
- **Status**: ⚠️ Scaffolded but NOT integrated
- `ChatStore` class fully implemented: `save_session()`, `load_session()`, `list_sessions()`
- Sessions stored as JSON files in `data/sessions/` directory
- **Not wired** into `CLIApp` or the orchestrator — sessions are not saved or loaded anywhere in the current flow. This is dead code from the perspective of the running application.

---

## 4. Feature Deep-Dives

### 4.1 Intelligent Tiered Routing — Full Behaviour

The routing system implements the 3-tier model from the original design spec:

| Tier | Mechanism | Confidence | Fallback |
|------|-----------|------------|----------|
| Override | `override_model != None` | 1.00 | N/A |
| Vision Gate | `context_has_images()` or current image | 0.95 | Uses `vision_model` or `default_model` |
| Heuristic Simple | keyword match + word count < 25 | 0.90 | — |
| Heuristic Code | code marker detection | 0.95 | — |
| Heuristic Complex | complexity keywords + word count > 20 | 0.92 | — |
| Semantic | LLM classify call (basic_model) | 0.98 | word count > 40 → complex |

**Vision context persistence**: once a raw image binary (base64) is stored in any `Message.images` field, `context_has_images()` returns True for ALL subsequent turns until `/clear` is called. This prevents routing a vision-context conversation to a text-only model in later turns.

**OCR exception**: OCR-processed images are stored as text in `Message.content` with `images=None`, so they correctly return `context_has_images() = False`, preserving basic model routing for document analysis sessions.

---

### 4.2 Multimodal Pipeline — OCR vs. Vision Decision

```
Image Uploaded
    │
    ├─ No vision model configured?
    │       → Force OCR (density=1.0, fallback reason)
    │
    ├─ Compute text density (PIL edge detection, scaled ×3.5)
    │
    ├─ Count OCR keywords in prompt (13 keywords)
    ├─ Count vision keywords in prompt (16 keywords)
    │
    ├─ density ≥ 0.15 AND ocr_kws ≥ vision_kws?
    │       → OCR path (run OCREngine, return extracted text)
    │
    ├─ vision_kws > ocr_kws?
    │       → Vision path (base64 encode image)
    │
    ├─ density < 0.30?
    │       → Vision path
    │
    └─ Ambiguous → Vision (confidence: 0.60)
```

**OCR confidence**: the maximum per-line confidence score across all detected text regions from PaddleOCR/EasyOCR. Tesseract always returns 0.75.

---

### 4.3 Semantic Context Compaction

**Trigger**: `total_estimated_tokens > DEFAULT_MAX_CONTEXT_TOKENS × 0.70` AND message count > 4

**Process**:
- All messages except the 4 most recent are condensed
- An LLM call to the active provider summarizes them into bullet points
- Summary is prepended to the system prompt for all future inference
- Original verbose messages are replaced with just the 4 retained messages

**Result**: Long conversations stay within context budget while preserving key information. The compact summary persists across compaction cycles (each new compaction replaces the previous summary).

---

### 4.4 Post-Response Intelligence

Both background tasks are triggered after each complete turn:

**Auto-Titling** (turn 1 only):
- Input: first 150 chars of user prompt
- Output: 2–4 word title
- Displayed in the chat session header and sent in the final `metadata` event

**Predictive Questions** (every turn):
- Input: first 200 chars of user prompt + first 300 chars of response
- Output: 3–4 follow-up questions as a numbered list
- Displayed as "Suggested Follow-Ups" in CLI and in `suggestions` array in the `metadata` event

---

### 4.5 Provider Initialization Flow (CLI)

```
scan_and_test_all()
    │
    For each of 7 SUPPORTED_PROVIDERS:
    │
    ├─ env_manager.get_provider_status() → checks .env
    │       ├─ Not configured (no key) → ProviderConnectionReport(configured=False)
    │       ├─ Placeholder/empty → ProviderConnectionReport(empty_or_placeholder=True)
    │       └─ Configured → proceed to connectivity test
    │
    ├─ provider.test_connection() → live HTTP check
    │       ├─ Success → list_models() → cache models
    │       └─ Failure → ProviderConnectionReport(connected=False)
    │
    └─ Return ProviderConnectionReport list (displayed as table in CLI)
```

---

## 5. SSE Event Protocol

The backend emits 5 event types over the SSE stream:

| Event | Trigger | Payload `content` | Payload `metadata` |
|-------|---------|-------------------|-------------------|
| `status` | Routing/OCR/loading milestones | Human-readable status string | `{}` |
| `thought_delta` | Model reasoning tokens (thinking models) | Incremental thinking text | `{}` |
| `content_delta` | Main response tokens | Incremental response text | `{}` |
| `metadata` | After stream completion | `""` | Full metadata object |
| `error` | Any failure in the pipeline | Error description string | `{}` |

**`metadata` event payload** (complete structure):
```json
{
  "model": "gemma4:26b",
  "provider": "ollama",
  "elapsed_seconds": 14.2,
  "prompt_tokens": 312,
  "eval_tokens": 487,
  "tokens_per_second": 34.3,
  "done": true,
  "routing": {
    "tier": "complex",
    "model": "gemma4:26b",
    "reason": "Semantic Classification: Model determined this is a complex reasoning task.",
    "confidence": 0.98
  },
  "suggestions": [
    "What are the edge cases for this approach?",
    "How does this compare to recursive alternatives?",
    "Can you provide a step-by-step trace with an example?"
  ],
  "session_title": "Binary Search Explained",
  "total_tokens_used": 799
}
```

---

## 6. Slash Command System

All commands dispatched by `CommandHandler`. Available in CLI (`/`-prefixed input).

| Command | Args | Scope | Description | Implementation Status |
|---------|------|-------|-------------|----------------------|
| `/help` | — | all | Filtered command table by current scope | ✅ |
| `/list` | — | all | Provider list (menu) or model list (chat) | ✅ |
| `/list-providers` | — | menu | Provider connectivity table | ✅ |
| `/add-api` | `<provider> <key>` | all | Add/update API key | ✅ |
| `/edit-api` | `provider=<p> key=<k>` | all | Keyword-arg API key edit | ✅ |
| `/set-endpoint` | `<provider> <url>` | all | Set custom base URL | ✅ |
| `/specs` | — | all | Hardware scan table | ✅ |
| `/debug` | — | all | Internal state (session, tokens, tiers, compaction) | ✅ |
| `/route` | — | chat | Current tier assignment display | ✅ |
| `/model` | `<model_name>` or `auto` | chat | Override model / reset to smart routing | ✅ |
| `/compact` | — | chat | Manual context compaction | ⚠️ Bug: calls async method synchronously |
| `/clear` | — | chat | Clear conversation history | ✅ |
| `/back` | — | chat | Return to provider selection | ✅ |
| `/exit` | — | all | Quit (`/bye`, `/close`, `/quit` aliases) | ✅ |

---

## 7. API Endpoints

FastAPI server launched via `python main.py --server [--host] [--port]`.

| Endpoint | Method | Description | Notes |
|----------|--------|-------------|-------|
| `/health` | GET | Version and online status | Returns `{"status": "online", "version": "0.2.0"}` |
| `/api/providers` | GET | All provider statuses and model counts | Triggers full connectivity scan |
| `/api/models` | GET | Model list with smart routing assignment | `?provider_id=ollama` query param |
| `/api/specs` | GET | Full hardware specification JSON | CPU, RAM, GPU, VRAM, recommended limit |
| `/api/config/api-key` | POST | Dynamic API key update | `{provider_id, key_or_url}` body |
| `/api/compact` | POST | Manual context compaction | Returns token counts before/after |
| `/api/chat` | POST | Core SSE chat endpoint | `{prompt, attached_file_path?, provider_id?, model_override?, system_prompt?}` |

> **Note**: The `/health` endpoint hardcodes `"version": "0.2.0"` rather than reading from `app.__version__` (`0.3.3`). This is a minor inconsistency.

---

## 8. Dependencies and Technology Stack

| Component | Library / Tool | Notes |
|-----------|---------------|-------|
| Backend Framework | `FastAPI` + `uvicorn` | Async, SSE streaming via `sse_starlette` |
| CLI UI | `rich` | Tables, panels, spinners, live display, markdown |
| HTTP Client | `httpx` | Async HTTP for all provider calls |
| Data Validation | `pydantic` | FastAPI request/response models |
| OCR (Primary) | `paddleocr` + `paddlepaddle` | Highest accuracy; heaviest dependency |
| OCR (Secondary) | `easyocr` | Good accuracy; lighter alternative |
| OCR (Fallback) | `pytesseract` | System Tesseract binary required |
| Image Processing | `PIL` (Pillow), `cv2` (OpenCV), `numpy` | Edge detection, format conversion |
| PDF Parsing (Digital) | `pypdf` | Digital text extraction |
| PDF Rasterization | `pypdfium2` | Page rendering for scanned PDFs |
| Word Documents | `python-docx` (`docx`) | `.docx` paragraph extraction |
| Hardware Scanning | `psutil`, `platform`, `torch` | RAM/CPU info; GPU via torch.cuda or nvidia-smi |
| GPU Detection | `torch` (optional) | Falls back to nvidia-smi subprocess |
| Env Management | Built-in (`os`, `pathlib`) | No `python-dotenv` dependency |
| Command Parsing | `shlex` | Slash command argument tokenization |

**Notable**: `requirements.txt` lists `platform`, `shlex` as dependencies, but these are Python standard library modules — they don't need to be in `requirements.txt`.

---

## 9. Configuration and Environment

### `.env` File Format
```env
# Local providers (URL-based)
OLLAMA_BASE_URL="http://localhost:11434"
CUSTOM_ENDPOINT_URL="http://localhost:8080/v1"

# Cloud providers (API key-based)
OPENAI_API_KEY="sk-..."
GROQ_API_KEY="gsk_..."
DEEPSEEK_API_KEY="sk-..."
ANTHROPIC_API_KEY="sk-ant-..."
OPENROUTER_API_KEY="sk-or-..."
```

### Key Settings (from `settings.py`)
| Setting | Default | Description |
|---------|---------|-------------|
| `DEFAULT_MAX_CONTEXT_TOKENS` | 8192 | Context window budget |
| `CONTEXT_COMPACT_THRESHOLD_RATIO` | 0.70 | Compact at 70% utilization |
| `TEXT_DENSITY_OCR_THRESHOLD` | 0.30 | Edge density >30% → OCR path |
| `TIMEOUT_LOCAL_SECONDS` | 180 | Model load timeout (local) |
| `TIMEOUT_CLOUD_SECONDS` | 30 | API call timeout (cloud) |
| `DEFAULT_SYSTEM_PROMPT` | `"do not use markdown in your response."` | Default system instruction |

---

## 10. Known Gaps vs. Vision

### Features Built (Backend Infrastructure)
- ✅ Tiered intelligent routing (heuristic + semantic)
- ✅ Hardware-aware model assignment
- ✅ Multimodal OCR / Vision path branching
- ✅ Triple-backend OCR engine (PaddleOCR, EasyOCR, Tesseract)
- ✅ Hybrid PDF parsing (digital + scanned page OCR + embedded image OCR)
- ✅ Semantic context compaction (LLM-based summarization)
- ✅ Predictive follow-up question generation
- ✅ Auto-session titling
- ✅ Full SSE streaming (5 event types)
- ✅ Provider abstraction (7 providers, local + cloud)
- ✅ Dynamic API key management (no restart needed)
- ✅ Hardware scanning (CPU, RAM, GPU/VRAM)
- ✅ Full interactive CLI (5-step setup flow)
- ✅ FastAPI server mode (7 endpoints)
- ✅ Slash command system (14 commands)
- ✅ Session persistence infrastructure (ChatStore — not wired)
- ✅ Annotated Context Object format (prevents context drift)

### Features NOT Yet Built (From Original Vision)
| Missing Feature | Vision Source | Priority |
|----------------|---------------|----------|
| RAG Engine (Vector search + document chunking) | Core to Classroom Mode | High |
| Classroom Mode (RAG-restricted responses) | `proj-concept.md` | High |
| Personal/Exploration Mode (MCP tool integration) | `proj-flow.md` | High |
| MCP integrations (GitHub, StackOverflow, scholarly) | `proj-flow.md` | Medium |
| Practice Workspace (quizzes, flashcards) | `proj-concept.md` | Medium |
| Vault (personal research hub) | `proj-concept.md` | Medium |
| Revision notes system | `proj-concept.md` | Medium |
| Progress tracking | `proj-flow.md` | Medium |
| Web frontend / UI | `proj-flow.md` | High (needed for full platform UX) |
| Session persistence (ChatStore wired) | `chat_store.py` exists | Low (infrastructure ready) |
| User override mid-stream | `backend-guide.md` | Medium |
| `/api/compact` async fix in API | `routes.py` line 142 | Medium |
| `/compact` CLI command async fix | `commands.py` line 260 | Low |
| Version sync (`/health` returns 0.2.0, app is 0.3.3) | `routes.py` line 21 | Low |
| Syllabus upload and indexing UI | Classroom Mode | High |
| Vector database (ChromaDB / Qdrant) | `backend-guide.md` | High (for RAG) |

### Known Bugs
1. **`/compact` CLI command**: `force_compact()` is an `async` method requiring `await` and a `provider` + `model` argument. The CLI command calls it synchronously without arguments, which will raise a `TypeError`. The command is registered and displayed in `/help` but will crash at runtime.
2. **`/api/compact` FastAPI endpoint**: Same issue — calls `force_compact()` without `await` or arguments.
3. **Version mismatch**: `routes.py` hardcodes `version="0.2.0"` in the FastAPI `app` object and `/health` response. The actual application version is `0.3.3`.

---

## 11. Immediate Next Steps

In rough priority order based on vision alignment:

1. **Fix `/compact` async bug** in both CLI (`commands.py`) and API (`routes.py`) — requires passing active `provider` and `model` references and using `await`.
2. **Fix version sync** — `routes.py` should read `from app import __version__` rather than hardcoding `"0.2.0"`.
3. **Wire `ChatStore`** into `CLIApp.run_chat_loop()` and the orchestrator — at minimum, auto-save sessions on `/back` or `/exit`.
4. **Build RAG Engine** — the most critical missing piece for the educational platform vision:
   - Vector database integration (ChromaDB recommended per design spec)
   - Document chunking strategy (chunk size, overlap)
   - Embedding model selection (Ollama embedding models already filtered from routing, could be reused here)
   - Retrieval pipeline wired into orchestrator before inference
5. **Implement Classroom Mode** — the RAG-restricted response mode using uploaded course materials
6. **Add a minimal web frontend** — even a simple HTML/JS SSE client would unlock the full streaming UX as designed
7. **Implement MCP tool integration** for Personal/Exploration Mode (GitHub, StackOverflow, scholarly APIs)

---

## 12. Long-Term Vision Roadmap

Based on `proj-idea/` design documents, the full vision requires:

**Phase 1: RAG & Classroom Mode**
- Vector DB (ChromaDB/Qdrant) integration
- Syllabus upload, chunking, and indexing
- RAG retrieval pipeline in orchestrator
- Classroom Mode toggle (strict RAG-only responses)
- Source citation in responses

**Phase 2: Exploration Mode & MCP**
- MCP server integrations (GitHub, StackOverflow, arXiv/Semantic Scholar)
- Open-domain query pipeline with tool calls
- Personal Mode toggle

**Phase 3: Learning Workspaces**
- Practice Workspace: quiz generation from uploaded materials
- Flashcard generation and spaced repetition
- Vault: personal research note creation and organization
- Revision notes from conversation highlights

**Phase 4: Progress & UX**
- Progress tracking across sessions
- Web frontend (React/Vue with SSE streaming)
- User authentication (for multi-user support)
- Session history browser (ChatStore is already ready for this)
- Mobile app backend support (API already complete)

**Phase 5: Platform Intelligence**
- User override mid-stream (interrupt active inference)
- Streaming thought dropdown UI (thinking model visualization)
- Model performance benchmarking
- Cost tracking and budget alerts
- llama.cpp direct integration (beyond Ollama wrapper)
