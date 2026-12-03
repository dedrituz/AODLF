# AODLF Implementation Tracker

> **Last Updated:** 20 November 2026, 15:45 IST
> **Version:** v0.3.5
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

- **Classroom Mode** — RAG-restricted responses grounded strictly in uploaded syllabus/course materials with inline source citations (`[Source: <filename>, <page/section>]`)
- **Personal/Exploration Mode** — Open-domain inquiry augmented with RAG context, planned to integrate external MCP-backed tools (GitHub, StackOverflow, scholarly databases)

Supporting these modes are three planned workspaces:
- **Practice Workspace** — Quizzes, flashcards
- **Exploration Workspace** — Open-domain inquiry
- **Vault** — Organized personal research and revision notes hub

The platform's architectural philosophy (as described in `proj-idea/backend-guide.md`) centers on:
- **Modular Decoder Pattern**: All media types as "plugins" with a standard `decode()` interface returning Annotated Context Objects
- **Event-Driven Streaming (SSE)**: Multi-channel real-time status, warning, thinking, response, and metadata streams
- **Provider Abstraction**: Unified inference interface for seamless local/cloud switching with capability verification
- **Tiered Complexity & Hierarchical Routing**: 3-tier routing (heuristic → lightweight semantic classifier → execution) paired with acyclic model-deliberated delegation
- **Dual-Layer Hybrid RAG & Ephemeral Lifecycle**: Structure-aware document RAG + episodic conversation memory backed by dense cosine + Okapi BM25 + RRF search
- **Dynamic Modality Projection**: Late binding of raw images vs. OCR text proxies per target model capability

**Current Status**: The core backend infrastructure, **Dual-Layer Hybrid RAG Engine**, **Classroom Mode** (strict RAG-grounded citations) & **Exploration Mode**, **Dynamic Multimodal Context Projection** (`ImageRegistry` + low-density safeguards + 3-path OCR-to-Vision promotion), **Capability-Based Hardware-Aware Smart Model Assignment**, and **Hierarchical Multi-Model Delegation** (DAG-enforced) are now implemented and verified. What remains unbuilt are Exploration Mode MCP tool integrations, the Practice Workspace (quizzes/flashcards), Vault & revision notes, progress tracking, a web frontend/UI, and wired cross-session persistence (`ChatStore` remains intentionally deferred; RAG uses ephemeral session-scoped SQLite storage).

---

## 2. Architecture Overview

```
AODLF/
├── main.py                          # Entry point: CLI or FastAPI server
├── run.bat / run.sh                 # Quick launch scripts
├── requirements.txt                 # Python dependencies
├── .env                             # API keys and endpoint config (gitignored)
├── data/                            # Ephemeral runtime data dir (gitignored; rag_store.db auto-purged)
│
└── app/
    ├── __init__.py                  # Version declaration (v0.3.5)
    ├── api/
    │   ├── routes.py                # FastAPI routes (12 endpoints + lifespan shutdown hook)
    │   └── sse_handler.py           # SSE StreamChunk → wire format formatter
    ├── cli/
    │   ├── interface.py             # Full interactive CLI lifecycle (5-step flow + low-density prompt + hop trail)
    │   ├── commands.py              # Slash command dispatcher and handlers (19 registered commands)
    │   └── animations.py            # Rich spinner/loading animation wrapper
    ├── config/
    │   ├── settings.py              # Constants, provider registry, pricing table, RAG & mode settings
    │   └── env_manager.py           # .env read/write, key validation, placeholder detection
    ├── core/
    │   ├── orchestrator.py          # Central Decision Engine (9-stage RAG, safeguard & hierarchical stream pipeline)
    │   ├── context_manager.py       # Dual-layer working memory, cumulative compaction & modality projection
    │   └── background_tasks.py      # Auto-titling + predictive follow-up question generator
    ├── multimodal/
    │   ├── image_store.py           # ImageArtifact & ImageRegistry (decoupled session image state)
    │   ├── media_router.py          # True edge-density measurement, visual intent & OCR/Vision branching
    │   ├── ocr_engine.py            # Multi-backend OCR (EasyOCR → Tesseract; PaddleOCR stubbed/commented)
    │   ├── doc_loader.py            # Document parser (PDF hybrid, DOCX, plain text, code)
    │   └── context_formatter.py     # AnnotatedContextObject data class + RAG/media prompt block formatter
    ├── providers/
    │   ├── base.py                  # Abstract base: BaseProvider, ModelInfo, Message, StreamChunk, capability helpers
    │   ├── manager.py               # Provider discovery, caching, connection testing
    │   ├── ollama_provider.py       # Ollama local integration (/api/tags, /api/show vision/caps, streaming)
    │   └── cloud_providers.py       # OpenAI-compatible cloud providers (OpenAI, Groq, DeepSeek, etc.)
    ├── rag/
    │   ├── __init__.py              # RAG package exports
    │   ├── chunker.py               # SmartChunker & DocumentOverview (PDF pages, Markdown headings, code symbols)
    │   ├── embedder.py              # 3-tier EmbeddingEngine (Ollama /api/embed → OpenAI → 512-d hash)
    │   ├── vector_store.py          # HybridVectorStore (SQLite + NumPy Dense Cosine + Okapi BM25 + RRF + ephemeral lifecycle)
    │   └── engine.py                # RAGEngine coordinator (doc ingestion, adjacent chunk merge, episodic recall)
    ├── routing/
    │   ├── __init__.py              # Routing package exports
    │   ├── hierarchy.py             # HierarchicalModelController DAG, directive parsers & zero-delay prefix check
    │   ├── router.py                # IntelligentRouter: heuristic + dual-pass semantic classification
    │   ├── smart_assignment.py      # SmartModelAssigner: capability-filtered, memory-budgeted tier mapping
    │   └── system_scanner.py        # Hardware scanner (CPU, RAM, GPU/VRAM via torch/nvidia-smi)
    └── storage/
        └── chat_store.py            # JSON-based session persistence (intentionally deferred; not wired into CLI/API)
```

**Data Flow (Single Request — `BackendOrchestrator.process_turn_stream()`):**
```
User Input
    → 1. Detect & validate file paths (DocumentLoader.validate_and_resolve_path) + strip path noise
    → 2. Stage images (_stage_image_attachment → OCR or Vision) & ingest docs into RAGEngine
         └─ Small docs (<= 1200 tokens) also added inline for current turn
    → 3. Decoupled IntelligentRouter.route_prompt() + MediaRouter.prompt_needs_visual_inspection()
         └─ Preliminary provider.model_supports_vision(selected_model) check
    → 4. If target is text-only & candidate images exist:
         ├─ High-density (>= 0.15): auto-OCR & index into RAG
         └─ Low-density unconfirmed (< 0.15): emit warning / interactive safeguard (OCR / Vision / Cancel)
    → 5. Commit staged images to ImageRegistry + index readable OCR into RAG
         └─ Retroactive prompt-intent OCR-to-Vision promotion if vision model active
    → 6. Hybrid RAG retrieval: Document chunks (RAGEngine.retrieve_document_context)
         + Episodic memory outside working window (RAGEngine.retrieve_episodic_memory)
    → 7. Store clean user message in ContextManager + check_and_compact() (archives evicted turns)
    → 8. Instantiate HierarchicalModelController + late modality projection (get_context_for_inference)
         └─ _stream_with_hierarchical_interceptor(): streams SSE chunks while intercepting
            [[DELEGATE:...]] / [[ATTACH_IMAGE:...]] for DAG-enforced model hops or vision promotion
    → 9. Persist assistant message, vision summary & turn in Episodic RAG
         ├─ Generate auto-title (turn 1 only)
         └─ Emit final metadata StreamChunk (routing, delegation, multimodal, rag, session_title, total_tokens_used)
```

---

## 3. Module-by-Module Implementation Status

### 3.1 `app/__init__.py` — Version Declaration
- **Status**: ✅ Complete
- Declares `__version__ = "0.3.5"` — consumed dynamically by the CLI banner (`app/cli/interface.py`), FastAPI app & `/health` endpoint (`app/api/routes.py`), and server startup message (`main.py`).

---

### 3.2 `app/config/settings.py` — Global Settings
- **Status**: ✅ Complete
- **Supported Providers Registry** (`SUPPORTED_PROVIDERS`): 7 providers — `ollama`, `openai`, `groq`, `deepseek`, `anthropic`, `openrouter`, `custom`
- Each `ProviderMeta` carries: `id`, `name`, `env_key`, `default_base_url`, `is_local`, `requires_key`, `description`
- **Model Pricing Table** (`MODEL_PRICING`): Input/output cost per 1M tokens for 10 known cloud models
- **Global & RAG Constants**:
  - `TIMEOUT_LOCAL_SECONDS = 180` (3 min warmup for local models)
  - `TIMEOUT_CLOUD_SECONDS = 30`
  - `DEFAULT_MAX_CONTEXT_TOKENS = 8192`
  - `CONTEXT_COMPACT_THRESHOLD_RATIO = 0.70` (compact at 70% utilization)
  - `WORKING_MEMORY_KEEP_MESSAGES = 6` (retain last 6 verbatim messages during compaction)
  - `TEXT_DENSITY_OCR_THRESHOLD = 0.15` (>15% edge density → OCR path)
  - `DEFAULT_SYSTEM_PROMPT = "do not use markdown in your response."`
  - `RAG_CHUNK_SIZE_TOKENS = 400`, `RAG_CHUNK_OVERLAP_TOKENS = 60`, `RAG_SMALL_DOC_TOKEN_THRESHOLD = 1200`
  - `RAG_TOP_K_DOC_CHUNKS = 5`, `RAG_TOP_K_EPISODIC = 3`, `RAG_MIN_RELEVANCE_SCORE = 0.18`
  - `CLASSROOM_MODE_SYSTEM_ADDENDUM` (enforces strict RAG grounding & `[Source: <filename>, <page/section>]` citations)
  - `DATA_DIR`, `SESSIONS_DIR`, `RAG_DB_PATH = DATA_DIR / "rag_store.db"`, `RAG_EPHEMERAL_STORAGE = True`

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

### 3.4 `app/providers/base.py` — Provider Abstractions & Capability Helpers
- **Status**: ✅ Complete
- **Non-Generative Filtering**: `NON_GENERATIVE_CATEGORY_STEMS` (`embed`, `embedding`, `rerank`, `reward`, `decision`, `classifier`, `classify`, `discriminator`, `moderation`), `NON_GENERATIVE_CATEGORY_TOKENS` (`tts`, `asr`, `stt`), and `is_non_generative_category()` exclude non-chat models without hardcoding model IDs.
- **`ModelCapabilities`** dataclass: `completion`, `vision`, `tools`, `thinking`, `audio`, `embedding` flags plus `supports_generation` property (`False` if `embedding`, `True` if `thinking`, else `bool(completion)`).
- **`ModelInfo`** dataclass: full model metadata including `id`, `name`, `provider_id`, `family`, `parameter_size`, `context_length`, `quantization`, `capabilities`, `cost_per_1m_input`, `cost_per_1m_output`, `is_local`, `description`, and `size_bytes`.
  - `size_gb` and `size_display` (`GB` / `MB` / `"Cloud"` / `"N/A"`) properties.
  - `display_tag` property: renders `"Completion"`, `"Vision"`, `"Thinking"`, `"Tools"`, and `"Local/Free"` or cost per M.
- **`StreamChunk`** dataclass: `event_type` (`"status"`, `"warning"`, `"thought_delta"`, `"content_delta"`, `"metadata"`, `"error"`), `content`, `metadata` dict.
- **`Message`** dataclass: `role`, `content`, optional `images` list (base64 for vision), `metadata` dict.
- **`BaseProvider`** ABC: enforces `test_connection()`, `list_models()`, `generate_stream()`, `warmup_model()`, and provides `model_supports_vision()`, `_heuristic_vision_check()`, and `_heuristic_thinking_check()`.

---

### 3.5 `app/providers/ollama_provider.py` — Ollama Integration
- **Status**: ✅ Complete and functional
- **Connection Test**: `GET /api/tags` — reports model count if successful
- **Model Listing**: Fetches `/api/tags`, parses `"size"` into `size_bytes` and reads explicit `"capabilities"` (falling back to `POST /api/show` and checking `"projector_info"` if `/api/tags` omits capabilities):
  - When capability metadata is present, derives `completion`, `thinking`, `vision`, `tools`, `audio`, `embedding` directly from Ollama capabilities.
  - When absent, excludes `is_non_generative_category()` / embeddings and infers `thinking` and `vision` via heuristics.
  - Filters out any model where `not capabilities.supports_generation` (e.g., embedding and decision-only models).
  - Parses parameter size from Ollama `details` or infers from model name tag (e.g., `gemma4:26b` → `26B`).
- **Vision Verification & Fail-Safe**: `model_supports_vision()` checks `_model_vision_cache` or `POST /api/show` (`capabilities` / `projector_info`); `generate_stream()` double-checks vision support before attaching `"images"` so text-only models never receive image payloads.
- **Warmup**: `POST /api/chat` with `num_predict: 1` — times the model load, enforces 3-minute timeout
- **Streaming**: `POST /api/chat` with `stream: true`, parsing NDJSON for `message.thinking`, `<think>`/`<thought>` tags, `content_delta`, and final `metadata`.
- **Timeout**: 120s per stream request

---

### 3.6 `app/providers/cloud_providers.py` — Cloud Provider Integration
- **Status**: ✅ Complete
- `OpenAICompatibleProvider`: generic class for any OpenAI-compatible endpoint
- **Providers instantiated via factory `create_cloud_provider()`**: `openai`, `groq`, `deepseek` have hardcoded default model catalogs as fallback if `/models` endpoint returns nothing
- **Connection Test**: `GET /models` — checks HTTP 200 and reports model count
- **Model Listing**: Parses optional `"capabilities"` and `"size"` fields from `/models`; when absent, filters out `is_non_generative_category()` and cloud media-only markers (`whisper`, `dall-e`, `transcribe`), infers `thinking` via `_heuristic_thinking_check()`, enforces `capabilities.supports_generation` on both live and default models, and augments with `MODEL_PRICING`.
- **Vision Verification & Fail-Safe**: `model_supports_vision()` inspects `_model_vision_cache`, `default_models`, or `_heuristic_vision_check()`; `generate_stream()` strips `image_url` parts when targeting text-only models.
- **Streaming**: Full OpenAI SSE protocol (`data: {...}` lines, terminated by `data: [DONE]`), handling `delta.reasoning_content` and `delta.thinking` as `thought_delta`.
- **Default model catalogs**:
  - OpenAI: `gpt-4o`, `gpt-4o-mini`, `o3-mini`
  - Groq: `llama-3.3-70b-versatile`, `llama-3.1-8b-instant`
  - DeepSeek: `deepseek-chat`, `deepseek-reasoner`
  - Anthropic, OpenRouter, Custom: live fetch only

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
- **Zero Hardcoded Model Names**: Removed all hardcoded model IDs; evaluates models dynamically by capability, parameter count, footprint (`size_bytes`), pricing, and machine memory.
- **`TierAssignment`** dataclass: `basic_model`, `complex_model`, `vision_model`, `default_model`, `provider_id`, `reasoning`
- **Capability Filtering**: `is_eligible_model()` enforces `model.capabilities.supports_generation` and `not is_non_generative_category(model.id)` across all tiers (Basic, Complex, Vision, Default).
- **Hardware Memory Budgets** (`_compute_memory_budgets()`): computes `fast_mem_gb` (VRAM or 85% available RAM) and `max_runnable_gb` (VRAM + `max(ram_available, ram_total * 0.75)`).
- **Parameter & Footprint Ranking**: `parse_param_num()` (`_PARAM_SIZE_RE`) and `_effective_param_num()` (falls back to `size_gb / 0.7`):
  - **Basic Tier**: smallest/cheapest eligible generative model fitting `fast_mem_gb`, using `size_bytes` as tie-breaker (`_basic_sort_key`).
  - **Vision Tier**: fastest eligible vision-capable generative model ranked by `_basic_sort_key`.
  - **Complex Tier**: highest-capacity `thinking` (or largest generative) model within `max_runnable_gb`, ranked by `_complex_sort_key` (`parameter_size`, `size_bytes`, `context_length`), falling back to smallest candidate if all models exceed machine memory.
  - **Default Tier**: set to `basic_candidate`.

---

### 3.10 `app/routing/router.py` — Intelligent Router
- **Status**: ✅ Complete
- **Dual-Pass Semantic Classification**: Implements fast classification on the latest prompt, with a second pass flag (`needs_context`) when the model indicates ambiguity (`needs_more_context` in `RoutingDecision`).
- **`RoutingDecision`** dataclass: `tier`, `selected_model`, `confidence`, `reason`, `is_multimodal`, `semantic_check_performed`, `needs_more_context`
- **Priority chain** in `route_prompt()`:

  **Priority 0 — Manual Override** (confidence: 1.0)
  If `override_model` is set, all prompts route here unconditionally.

  **Priority 1 — Multimodal/Vision Gate** (confidence: 0.95)
  Decoupled from permanent historical image lock-in: triggers when `has_image=True` (`turn_requires_vision` in the orchestrator — i.e., a newly attached Vision-path image OR a visual follow-up query matched by `MediaRouter.prompt_needs_visual_inspection()`). Text-only follow-ups on OCR or previously summarized images route freely to text tiers.

  **Priority 2 — Tier 1 Heuristics** (confidence: 0.90–0.95)
  Fast keyword matching:
  - **Simple**: 19 keywords (`SIMPLE_KEYWORDS`) + word count < 25 + no complexity keywords → `basic` tier
  - **Code**: 20 code markers (`CODE_MARKERS`) → `complex` tier
  - **Complex**: 30 complexity keywords (`COMPLEXITY_KEYWORDS`) + word count > 20 → `complex` tier

  **Priority 3 — Tier 2 Semantic Classification** (confidence: 0.98)
  Makes an async LLM call to `basic_model` (`"complex"` or `"simple"`, optionally `|needs_context`). **Fallback**: word count > 40 → complex.

---

### 3.11 `app/routing/hierarchy.py` — Hierarchical Multi-Model Delegation
- **Status**: ✅ Complete
- **`TIER_RANK`**: `{"default": 0, "basic": 0, "vision": 1, "complex": 1}`
- **Dataclasses**: `DelegationDirective`, `ModelHop`, `DelegationTargetInfo`
- **Directive Parsers & Zero-Delay Prefix Check**:
  - `ATTACH_IMAGE_DIRECTIVE_RE` / `parse_attach_image_directive()` (`[[ATTACH_IMAGE:<id>]]`)
  - `DELEGATE_DIRECTIVE_RE` / `parse_delegate_directive()` (`[[DELEGATE:<tier>[:<ref>][|<reason>]]]`)
  - `could_be_directive_prefix()`: buffers only while the stream prefix could complete into a directive, allowing ordinary prose to stream immediately without latency.
- **`HierarchicalModelController`**: Enforces a strictly acyclic Directed Acyclic Graph (DAG) with `max_switches = 2`:
  - Blocks returning to any previously visited tier or model (`basic` and `default` are linked in `visited_tiers` when sharing a model).
  - Blocks downward tier transitions (`target_rank < current_rank`).
  - Allows upward and parallel lateral transitions (e.g., `basic → vision → complex`, `basic → complex → vision`, `vision → complex`).
  - Requires `not current_supports_vision`, active session images, and a configured `vision_model` for `vision` hops.
  - Disables switching when manual override (`initial_tier == "override"`) is active.
  - Serializes full hop audit trail via `to_metadata()`.

---

### 3.12 `app/multimodal/context_formatter.py` — Annotated Context Object
- **Status**: ✅ Complete
- `AnnotatedContextObject` dataclass: `type`, `source`, `method` (`"OCR"`, `"Vision"`, `"DOC_LOADER"`, `"RAG"`, `"RAG_MEMORY"`), `confidence`, `content`, `metadata`
- `to_prompt_block()`: selects contextual headers (`[RECALLED EPISODIC MEMORY: ...]`, `[RETRIEVED RAG CONTEXT: ...]`, `[ATTACHED DOCUMENT CONTEXT: ...]`, `[ATTACHED CONTEXT: ...]`) and renders metadata (`Method`, `Confidence`, `Page`, `Section`, `Chunk N/M`, `Turns`, `Role: Document Overview`).
- `to_json()` and `to_dict()` for API response serialization

---

### 3.13 `app/multimodal/image_store.py` — Dynamic Session Image Registry
- **Status**: ✅ Complete
- **`ImageArtifact`** dataclass: decouples `image_id`, `file_path`, `file_name`, `base64_data`, `text_density`, `original_method` (`"Vision"` or `"OCR"`), `turn_index`, `ocr_text`, `ocr_confidence`, `ocr_engine_name`, `promoted_to_vision`, `low_density_ocr_confirmed`, and `vision_summary`.
  - `should_attach_for_vision`: `True` when `original_method == "Vision"` or `promoted_to_vision`.
  - `is_ocr_only`: `True` when `original_method == "OCR"` and not `promoted_to_vision`.
  - `current_status`: `"promoted_to_vision"`, `"vision_attached"`, or `"ocr_only"`.
  - `has_readable_ocr`: validates non-empty OCR text without engine/error sentinels.
- **`ImageRegistry`**: manages deterministic `img_<sha256[:12]>` IDs, duplicate path merging, resolution by ID/filename/stem (`find_by_id_or_name()`), `promote_to_vision()`, `update_ocr()`, `set_vision_summary()`, and `clear()`.

---

### 3.14 `app/multimodal/ocr_engine.py` — Multi-Backend OCR
- **Status**: ✅ Complete (EasyOCR + Tesseract active; PaddleOCR block currently commented out)
- **Hierarchy** (tries in order, uses first successful result):
  1. **PaddleOCR** (currently commented out in `__init__` as `# paddle non-functional`)
  2. **EasyOCR** (active primary): `verbose=False`, `['en']` language config, returns `max_conf`
  3. **Pytesseract** (fallback): async via `loop.run_in_executor`, returns fixed `0.75` confidence
- Logging noise suppressed globally via `logging.basicConfig(level=logging.ERROR)` and `warnings.filterwarnings("ignore")`
- Returns `("[OCR Engine: Unreadable/No Text. Route to Vision Model]", 0.0, "None")` when all active backends fail (or a 2-tuple error on missing/corrupt image files).

---

### 3.15 `app/multimodal/media_router.py` — Media Decision Router
- **Status**: ✅ Complete
- **Text density analysis** via PIL edge detection (`estimate_text_density()`): grayscale → `FIND_EDGES` → threshold 50 → mean pixel ratio × 3.5 (clamped to `[0.0, 1.0]`, 0.20 on error). Always measured even when `has_vision_model=False` (removed silent `density=1.0` bypass).
- **Explicit Visual Intent & Override**:
  - `EXPLICIT_VISION_OVERRIDE_PHRASES` (15 phrases: `"use vision"`, `"switch to vision"`, `"raw pixels"`, `"visually inspect"`, etc.) checked upfront in both `prompt_needs_visual_inspection()` and `decide_route()`.
  - Expanded `VISION_PROMPT_KEYWORDS` and `VISUAL_FOLLOWUP_PHRASES` covering visual formats, diagrams, layouts, and natural image-identification phrasings (`"what the image is"`, `"describe the image"`, `"screenshot"`, `"flowchart"`, etc.), carefully excluding bare ambiguous CS tokens (`"see"`, `"image"`, `"map"`, `"object"`, `"expression"`, `"pattern"`).
  - `OCR_PROMPT_KEYWORDS` (14 entries).
- **Decision logic** in `decide_route()`:
  1. If `has_vision_model=False`: auto-OCR only when `density >= 0.15` (`TEXT_DENSITY_OCR_THRESHOLD`); low-density images return `method="Vision", needs_vision_model=True` to trigger user confirmation safeguards.
  2. Explicit vision override phrases → Vision (`confidence: 0.98`).
  3. `density >= 0.15` AND `ocr_kw_count >= vision_kw_count` → OCR (`extract_ocr_for_image()`).
  4. `vision_kw_count > ocr_kw_count` → Vision (`confidence: 0.92`).
  5. `density < 0.15` → Vision (`confidence: 0.85`).
  6. Ambiguous → Vision (`confidence: 0.60`).

---

### 3.16 `app/multimodal/doc_loader.py` — Document Loader
- **Status**: ✅ Complete
- **Supported file types** (image extensions): `.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`, `.gif`, `.tiff`
- **Supported document types**: `.pdf`, `.docx`, `.txt`, `.md`, `.json`, `.csv`, `.py`, `.html`, `.js`, `.ts`, `.c`, `.cpp`, `.rs`, `.go`, `.yaml`, `.yml`
- **Path validation** (strict absolute-only policy):
  - Windows: must have drive letter (`C:\`) or UNC path; rejects `.`, `~`, relative paths
  - Non-Windows: must be absolute, no leading `.`
  - Raises `PathValidationError` with user-friendly message including correct path format example
- **PDF Hybrid Parser** (`parse_pdf_hybrid()`):
  - Uses `pypdf` for digital text extraction per page
  - Threshold: `< 35` alphanumeric characters → page is considered scanned/sparse
  - Scanned pages: rasterized at 2× scale via `pypdfium2`, saved as temp PNG, OCR'd, temp file deleted
  - Embedded images: extracted from each page via `pypdf.page.images`, OCR'd if `> 120×60px` and OCR result `> 15` chars
  - Output: page-by-page annotated content with `--- Page N of M ---` headers
  - **Note**: Lines 125 & 154 unpack 2 values from `_ocr_engine.extract_text()` whereas `OCREngine.extract_text()` returns 3 values; the `try/except` catches the mismatch silently.
- **DOCX**: via `python-docx`, paragraph text joined with double newlines
- **Plain text/code**: UTF-8 read with `errors="replace"` fallback
- `encode_image_base64()`: reads file and returns base64 string for vision model payloads

---

### 3.17 `app/rag/chunker.py` — Structure-Aware Chunker
- **Status**: ✅ Complete
- **`SmartChunker`**: splits `AnnotatedContextObject` payloads into `DocumentChunk` records (`RAG_CHUNK_SIZE_TOKENS = 400`, `RAG_CHUNK_OVERLAP_TOKENS = 60`):
  - **PDF**: preserves `--- Page X of Y ---` markers and extracts per-page citations and headings.
  - **Markdown / Prose / DOCX**: splits along `#`–`####` Markdown heading boundaries and paragraph/sentence/char limits.
  - **Code** (`.py`, `.js`, `.ts`, `.c`, `.cpp`, `.rs`, `.go`, `.java`): chunks along top-level symbol boundaries (`def`, `class`, `function`, `struct`, `impl`, etc.) with `start_line` / `end_line` tracking.
- **`DocumentOverview`**: generates deterministic `doc_id` (`compute_doc_id()`), headings/symbols list (up to 15), total tokens, page count, and opening excerpt preview (`summary_preview`) for broad queries.

---

### 3.18 `app/rag/embedder.py` — 3-Tier Embedding Engine
- **Status**: ✅ Complete
- **`EmbeddingEngine`**: discovers and runs embeddings across 3 automatic tiers with SHA-256 in-memory vector caching (`_cache`) and explicit constructor overrides (`_explicit_ollama_url` / `_explicit_openai_key`):
  1. **Tier 1 — Local Ollama (`POST /api/embed`)**: discovers installed embedding models and prioritizes lightweight dedicated models (`nomic-embed-text`, `all-minilm`, `bge-small`, etc.) over heavy multi-billion-parameter models (`:7b`, `:8b`, `:14b`, `:32b`, `-large`).
  2. **Tier 2 — Cloud OpenAI (`POST /embeddings`)**: uses `text-embedding-3-small` when a valid `OPENAI_API_KEY` is configured.
  3. **Tier 3 — Local Deterministic Hash (`local-ngram-hash-512d`, `LOCAL_HASH_DIM = 512`)**: zero-dependency pure-NumPy L2-normalized signed CRC32 feature hashing over word unigrams, bigrams, and character 3–5 grams.

---

### 3.19 `app/rag/vector_store.py` — Hybrid Vector Store & Ephemeral Lifecycle
- **Status**: ✅ Complete
- **`HybridVectorStore`** & **`ScoredItem`**: combines SQLite persistence (`documents` and `doc_chunks` tables with `ON DELETE CASCADE`) with fast in-memory NumPy/token search caches for both active documents (`search_documents()`) and episodic turns (`add_episodic_item()`, `search_episodic()`).
- **Hybrid Ranking (`_hybrid_rank()`)**:
  - Dense cosine similarity (with deterministic 512-d hash fallback if stored chunk dimensions differ from the current embedder)
  - Okapi BM25 (`tokenize_bm25()` splits `camelCase` and `snake_case`, filters stopwords)
  - Weighted score + Reciprocal Rank Fusion (RRF): `0.85 * (0.60 * dense + 0.40 * bm25) + 0.15 * rrf_norm`
- **Ephemeral Storage Lifecycle** (`ephemeral = RAG_EPHEMERAL_STORAGE = True`):
  - **Startup Crash-Protection**: deletes any orphaned `.db`, `-wal`, `-shm`, or `-journal` files on `__init__`.
  - **Cascading Clear**: `clear_documents(..., delete_persistent=True)` and `reset_all()` wipe SQLite rows alongside RAM caches.
  - **Shutdown & `atexit` Cleanup**: `cleanup_storage()` closes SQLite and unlinks `.db` + sidecars via a weakref-backed `atexit` hook.

---

### 3.20 `app/rag/engine.py` — Unified RAG Coordinator
- **Status**: ✅ Complete
- **`RAGEngine`** & **`DocumentIngestionReport`**:
  - `ingest_document()`: computes content-addressed `doc_id`, checks SQLite cache (`get_cached_document`), or chunks, embeds, and stores new documents; marks `is_small_doc` (`<= 1200` tokens).
  - `retrieve_document_context()`: cleans raw file path noise from BM25 queries (`_clean_search_query()`), injects `DocumentOverview` context on broad queries (`_is_broad_query()`), lowers score floor in `classroom` mode or broad queries (`0.05` vs `0.18`), and merges consecutive chunks (`_merge_adjacent_hits()`).
  - Episodic Memory: `index_conversation_turn()`, `index_compacted_summary()`, `retrieve_episodic_memory()` (excludes turn indices still active in working memory).
  - Diagnostics & Lifecycle: `get_diagnostics()`, `clear(delete_persistent=True)`, `shutdown()`.

---

### 3.21 `app/core/context_manager.py` — Dual-Layer Context & Memory Manager
- **Status**: ✅ Complete
- **Clean Working Memory**: stores raw user prompts in `messages` without polluting history with full document dumps or transient RAG blocks; tracks `turn_index` and `image_ids`.
- **Learning Modes (`set_learning_mode()`)**: supports `"exploration"` and `"classroom"` (injects `CLASSROOM_MODE_SYSTEM_ADDENDUM` into system text).
- **Non-Destructive Cumulative Compaction (`force_compact()`)**:
  1. Retains up to `WORKING_MEMORY_KEEP_MESSAGES` (`6`) recent messages (condensing at least 2).
  2. Archives evicted turns verbatim into Episodic RAG (`_archive_messages_to_episodic_rag()`).
  3. Cumulatively merges evicted turns into any existing `compacted_summary` via LLM (with heuristic fallback) and indexes the summary in Episodic RAG.
  4. Auto-triggers in `check_and_compact()` when tokens exceed 70% of budget (`> 2` messages) OR active messages exceed `12` at `> 50%` token budget.
- **Late Modality Projection (`_project_message_for_model()` & `get_context_for_inference()`)**:
  - **Text-only models (`supports_vision=False`)**: strips `Message.images = None` and injects OCR proxies or `[Attached Image: ... raw pixels omitted ...]` + prior `vision_summary`.
  - **Vision models (`supports_vision=True`)**: re-attaches `base64_data` for `should_attach_for_vision` artifacts (including promoted images whose original turn was compacted out of working memory) and injects `[DYNAMIC IMAGE ACCESS]` guidance for OCR-only images.
- **Delegation & Budgeted RAG Packing**: injects `[HIERARCHICAL MODEL DELEGATION]` and `[DELEGATION HANDOFF CONTEXT]` when `delegation_targets` / `handoff_notes` are provided, and packs direct/RAG/episodic `AnnotatedContextObject` blocks within `max_context_tokens` without mutating stored messages.
- **Cascading Clear**: `clear_history(clear_documents=True, clear_images=True)` resets working memory, rolling summary, `ImageRegistry`, episodic RAG, and persistent SQLite document/chunk tables.

---

### 3.22 `app/core/background_tasks.py` — Background Intelligence
- **Status**: ✅ Partially wired (`generate_auto_title` active; `generate_predictive_questions` implemented & awaiting re-wiring)
- **`generate_auto_title()`**:
  - Triggered on `turn_count == 1` inside `BackendOrchestrator.process_turn_stream()`
  - Sends lightweight LLM call to `basic_model` with `max_tokens=15`, `temperature=0.2`; fallback is first 4 words `.title()`-cased
- **`generate_predictive_questions()`**:
  - Fully implemented (3–4 follow-up questions with 4 static fallbacks), and `CLIApp.run_chat_loop()` renders `suggestions` if present in `metadata`.
  - Currently **not invoked** inside `BackendOrchestrator.process_turn_stream()` following the v0.3.5 pipeline rework.

---

### 3.23 `app/core/orchestrator.py` — Central Decision Engine
- **Status**: ✅ Complete — full end-to-end pipeline
- **`SessionState`** dataclass: `session_id`, `title`, `active_provider_id`, `active_mode`, `learning_mode` (`"exploration"` / `"classroom"`), `override_model`, `has_vision_model`, `turn_count`, `total_tokens_used`, `system_prompt`
- **File & Standalone Ingestion**: `extract_file_paths()`, `strip_file_paths_from_query()`, `ingest_file_standalone()` (shared by CLI `/attach` and FastAPI `/api/rag/ingest`)
- **Multimodal & Hierarchical Streaming Helpers**:
  - `_stage_image_attachment()`, `_index_ocr_artifact_to_rag()`, `_promote_matching_ocr_images()`, `_promote_images_for_delegation()`
  - `_stream_with_hierarchical_interceptor()`: intercepts `[[ATTACH_IMAGE:...]]` and `[[DELEGATE:...]]` directives without delaying normal prose, executes DAG-validated model transitions or self-promotion (max 1 self-promotion, max 1 blocked-delegation recovery retry)
- **Low-Density Safeguard**: verifies `await provider.model_supports_vision(selected_model)`; when targeting a text-only model with unconfirmed low-density (`< 0.15`) images, supports `confirm_low_density_ocr` (API), `low_density_callback` (CLI), or emits SSE `event: warning` requiring confirmation without mutating working memory on cancel
- **Lifecycle**: `shutdown()` clears context/images and removes ephemeral SQLite storage

---

### 3.24 `app/cli/animations.py` — Loading Animations
- **Status**: ✅ Complete (minimal)
- `LoadingAnimation.run_with_spinner()`: wraps any async coroutine in a Rich `Live` spinner display
- Updates spinner text with elapsed time every 0.1s: `"Loading model 'x'" (12.3s / max 180s)`
- Does not implement its own timeout — relies on caller's `asyncio.wait_for`

---

### 3.25 `app/cli/commands.py` — Slash Command System
- **Status**: ✅ Complete — 19 registered commands (plus aliases; see [Section 6](#6-slash-command-system))
- **`/compact` fixed**: properly `await`s `self.orchestrator.context_manager.force_compact(provider, target_model)` with active provider and model.
- **New RAG & Multimodal Commands**: `/mode`, `/attach` (`/index`), `/rag` (`/docs`, `/context`), `/images`, `/promote-image`.
- **Enhanced `/list`, `/debug`, `/clear`**: `/list` displays `parameter_size (size_display)`; `/debug` includes learning mode, RAG embedding model, indexed docs, episodic turns, and dynamic images; `/clear` cascades to images, episodic memory, and SQLite RAG tables.

---

### 3.26 `app/cli/interface.py` — CLI Interface
- **Status**: ✅ Complete — full 5-step interactive lifecycle
- **Step 1 — Initialization**: scans all providers, displays connectivity table, shows detailed warning panel if no connections found
- **Step 2 — Provider Selection**: sortable table (connected first, then local-prioritized), inline key/URL input on failure
- **Step 3 — Model Routing Configuration**:
  - Displays `"Size"` column (`m.size_display`) alongside Parameters, Context Window, Pricing, and Capabilities
  - Optional hardware scan for local providers, smart tier assignment display, 3-way choice (Accept / Veto & Customize / Select Single Model)
- **Step 4 — Model Warmup**: spinner animation, timeout enforcement (180s local, 30s cloud), retry loop
- **Step 5 — Chat Loop**:
  - Interactive `low_density_callback` panel allowing OCR-only confirmation, Vision model switch, or Cancel
  - Cleanly terminates active `Thinking Process:` blocks with a newline when mid-turn `status` or `warning` chunks arrive
  - Renders full delegation hop trail (`Model: basic_model [basic] -> vision_model [vision]`) and RAG/mode/context footer (`Mode: ... | RAG: X doc, Y mem | Ctx: Z tok`)
- **Clean Exit**: `start_cli()` wraps `asyncio.run(app.main_loop())` in `try ... finally: app.orchestrator.shutdown()` so ephemeral DB files are purged on `/exit`, `/bye`, `/quit`, `/close`, and `Ctrl+C`.

---

### 3.27 `app/api/routes.py` — FastAPI API
- **Status**: ✅ Complete — 12 endpoints (see [Section 7](#7-api-endpoints))
- CORS configured with `allow_origins=["*"]` for development
- `version=__version__` (`0.3.5`) synchronized across FastAPI `app` metadata and `GET /health`
- `lifespan` async context manager calls `orchestrator.shutdown()` on server exit
- Shared singleton instances for `env_manager`, `provider_manager`, `orchestrator`
- Auto-configures session on first `/api/chat` call (respecting `learning_mode`, `model_override`, and `confirm_low_density_ocr`)
- **Fixed `/api/compact`**: properly `await`s `force_compact(provider, target_model)` with active provider/model validation.

---

### 3.28 `app/api/sse_handler.py` — SSE Formatter
- **Status**: ✅ Complete
- `SSEFormatter.format_chunk()`: formats `StreamChunk` → `sse_starlette` compatible dict: `{"event": event_type, "data": json_string}`
- `to_sse_string()`: raw wire format for direct streaming without `sse_starlette`

---

### 3.29 `app/storage/chat_store.py` — Session Persistence
- **Status**: ⚠️ Scaffolded & intentionally deferred
- `ChatStore` class implemented: `save_session()`, `load_session()`, `list_sessions()` storing JSON files in `data/sessions/`
- Intentionally **not wired** into `CLIApp` or `BackendOrchestrator` yet; cross-session storage is deferred while active sessions use the ephemeral hybrid RAG store.

---

## 4. Feature Deep-Dives

### 4.1 Intelligent Tiered Routing & Capability-Based Assignment

The routing system maps available generative models and routes each turn dynamically:

| Tier / Gate | Mechanism | Confidence | Notes |
|-------------|-----------|------------|-------|
| Override | `override_model != None` | 1.00 | Disables hierarchical delegation |
| Vision Gate | `turn_requires_vision` (new Vision-path image or visual follow-up intent) | 0.95 | Decoupled from permanent historical image lock-in |
| Heuristic Simple | 19 `SIMPLE_KEYWORDS` + word count < 25 + no complexity keywords | 0.90 | Routes to `basic_model` |
| Heuristic Code | 20 `CODE_MARKERS` or ```` ``` ```` | 0.95 | Routes to `complex_model` |
| Heuristic Complex | 30 `COMPLEXITY_KEYWORDS` + word count > 20 | 0.92 | Routes to `complex_model` |
| Semantic | Async LLM classify call (`basic_model`) | 0.98 | Fallback: `word count > 40` → complex |

**Capability Filtering & Memory Budgeting (`SmartModelAssigner`)**:
- Excludes embedding models and non-generative categories (`decision`, `rerank`, `reward`, `classifier`, `moderation`, `tts`, `asr`, `stt`) via `ModelCapabilities.supports_generation` and `is_non_generative_category()`.
- Ranks **Basic** and **Vision** tiers toward models fitting `fast_mem_gb` (VRAM or 85% available RAM) with lowest parameter count and smallest `size_bytes` footprint.
- Ranks **Complex** tier toward `thinking` / largest-capacity models fitting `max_runnable_gb` (VRAM + RAM headroom).

---

### 4.2 Hierarchical Multi-Model Delegation (DAG)

```
Tier Graph Ranks:
  Rank 0: default, basic
  Rank 1: vision, complex

Permitted Transitions (max_switches = 2):
  basic  ──▶ vision  ──▶ complex
  basic  ──▶ complex ──▶ vision
  vision ──▶ complex

Blocked:
  - Returning to any visited tier or model (basic & default linked if identical)
  - Downward hops (e.g., complex → basic, vision → basic)
  - Hopping to vision when current model already supports vision, no session images exist, or vision_model is None
  - Any delegation while manual override is active
```

- **Zero-Delay Prefix Interception**: `_stream_with_hierarchical_interceptor()` uses `could_be_directive_prefix()` so prose streams token-by-token without buffering, while `[[DELEGATE:<tier>[:<ref>][|<reason>]]]` and `[[ATTACH_IMAGE:<id>]]` directives are intercepted silently.
- **Blocked Recovery**: If a model emits a disallowed hop (e.g., `complex → basic`), the orchestrator emits a `status` notice, injects a recovery instruction into `handoff_notes`, and performs 1 clean recovery pass without leaking directives.

---

### 4.3 Multimodal Pipeline — Late Projection, Safeguards & Promotion

```
Image Attached
    │
    ├─ Measure real edge text density (PIL FIND_EDGES × 3.5)
    │
    ├─ Has vision model?
    │   ├─ No & density >= 0.15 → OCR path (auto-index to RAG)
    │   ├─ No & density < 0.15  → Needs confirmation safeguard
    │   └─ Yes → Explicit vision phrase / vision keywords > OCR keywords / density < 0.15 → Vision path
    │            Else (density >= 0.15 & OCR keywords >= vision keywords) → OCR path
    │
    └─ Store in ImageRegistry (decoupled from working-memory Message.images)
        ├─ If routed to Text-Only model & unconfirmed low-density (< 0.15):
        │     ├─ Cancel → abort turn without mutating context
        │     ├─ Vision → switch to vision_model
        │     └─ Confirm OCR → run OCR, mark confirmed, index to RAG, proceed
        │
        └─ Late Projection per target model:
              ├─ Text-only → omit raw pixels; inject OCR text or visual summary proxy
              └─ Vision    → attach raw pixels for Vision-path & promoted images;
                             allow OCR-to-Vision promotion via:
                             (1) Manual: /promote-image or POST /api/images/promote
                             (2) Prompt-Intent: MediaRouter.prompt_needs_visual_inspection()
                             (3) Self-Promotion / Delegation: [[ATTACH_IMAGE:...]] / [[DELEGATE:vision:...]]
```

---

### 4.4 Dual-Layer Hybrid RAG & Ephemeral Storage Lifecycle

- **Document RAG**: Attached documents and readable OCR artifacts are chunked structurally (`SmartChunker`, 400 tokens / 60 overlap), embedded via 3-tier `EmbeddingEngine` (Ollama `/api/embed` → OpenAI `text-embedding-3-small` → 512-d local N-gram hash), and cached in SQLite (`data/rag_store.db`). Small documents (`<= 1200` tokens) are also injected inline on their attachment turn.
- **Hybrid Scoring**: Dense Cosine Similarity + Okapi BM25 + Reciprocal Rank Fusion (`0.85 * (0.60 * dense + 0.40 * bm25) + 0.15 * rrf_norm`), with automatic consecutive-chunk merging (`_merge_adjacent_hits()`) and `DocumentOverview` injection for broad queries.
- **Learning Modes**:
  - `exploration` (default): open-domain inference augmented by retrieved RAG + episodic context.
  - `classroom`: injects `CLASSROOM_MODE_SYSTEM_ADDENDUM` and lowers chunk retrieval floor to `0.05`, enforcing strict material grounding and inline `[Source: <filename>, <page/section>]` citations.
- **Hybrid Ephemeral Storage (`RAG_EPHEMERAL_STORAGE = True`)**: SQLite stores document chunks/embeddings during the session to avoid RAM bloat, while guaranteeing **zero persistent residue** via:
  1. Startup purge of orphaned `.db` / `-wal` / `-shm` / `-journal` files
  2. Full SQLite row deletion on `/clear` (`clear_history(clear_documents=True)`)
  3. Shutdown cleanup via CLI `finally: app.orchestrator.shutdown()`, FastAPI `lifespan`, and weakref `atexit` hook

---

### 4.5 Non-Destructive Cumulative Context Compaction

**Trigger**: `(total_tokens > limit * 0.70 AND len(messages) > 2)` OR `(len(messages) > 12 AND total_tokens > limit * 0.50)`

**Process**:
1. Retains the most recent `WORKING_MEMORY_KEEP_MESSAGES = 6` messages verbatim (condensing at least 2).
2. Archives evicted turns verbatim into Episodic RAG (`_archive_messages_to_episodic_rag()`), making older details recallable via `retrieve_episodic_memory()`.
3. Merges newly evicted turns into any existing `compacted_summary` via LLM summarization (or cumulative heuristic snippet fallback) and indexes the summary segment in Episodic RAG.
4. Injects `[CUMULATIVE CONVERSATION SUMMARY]` into system context without overwriting prior session summaries.

---

### 4.6 Post-Response Intelligence

- **Auto-Titling** (turn 1 only, active): sends first 150 chars of user prompt to `basic_model` (`max_tokens=15`, `temperature=0.2`) to produce a 2–4 word session title (fallback: first 4 words `.title()`-cased).
- **Predictive Questions** (implemented in `BackgroundIntelligence.generate_predictive_questions()`, awaiting re-wiring in `orchestrator.py`): generates 3–4 follow-up questions rendered by the CLI when `suggestions` is present in `metadata`.

---

### 4.7 Provider Initialization Flow (CLI)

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

The backend emits **6 event types** over the SSE stream (`StreamChunk`):

| Event | Trigger | Payload `content` | Payload `metadata` |
|-------|---------|-------------------|-------------------|
| `status` | Ingestion, RAG recall, routing, delegation, compaction milestones | Human-readable status string | `{}` |
| `warning` | Low text-density image (`< 0.15`) sent to text-only model without confirmation | Warning explanation string | `{"requires_confirmation": true, "action": "confirm_low_density_ocr", "model": ..., "available_vision_model": ..., "images": [...]}` |
| `thought_delta` | Model reasoning tokens (thinking models) | Incremental thinking text | `{}` |
| `content_delta` | Main response tokens | Incremental response text | `{}` |
| `metadata` | After stream completion | `""` | Full metadata object |
| `error` | Validation or inference pipeline failure | Error description string | `{}` |

**`metadata` event payload** (matching `BackendOrchestrator.process_turn_stream()`):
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
    "initial_tier": "basic",
    "initial_model": "gemma4-t-e4b:latest",
    "reason": "Heuristic: Simple query (what is).",
    "confidence": 0.90,
    "supports_vision": false
  },
  "delegation": {
    "switched": true,
    "hop_count": 1,
    "initial_tier": "basic",
    "initial_model": "gemma4-t-e4b:latest",
    "final_tier": "complex",
    "final_model": "gemma4:26b",
    "visited_tiers": ["basic", "complex", "default"],
    "hops": [
      {
        "from_tier": "basic",
        "from_model": "gemma4-t-e4b:latest",
        "to_tier": "complex",
        "to_model": "gemma4:26b",
        "trigger": "model_deliberation",
        "reason": "Requires formal proof",
        "promoted_image_ids": []
      }
    ]
  },
  "multimodal": {
    "registered_images": 1,
    "promoted_this_turn": [],
    "target_supports_vision": false
  },
  "rag": {
    "learning_mode": "classroom",
    "indexed_documents": 1,
    "retrieved_doc_chunks": 3,
    "direct_doc_blocks": 0,
    "recalled_episodic_turns": 1,
    "active_context_tokens": 640,
    "embedding_model": "nomic-embed-text-v2-moe:latest"
  },
  "session_title": "Algorithm Complexity Proof",
  "total_tokens_used": 799
}
```

---

## 6. Slash Command System

All **19 registered commands** (plus aliases) dispatched by `CommandHandler` in `app/cli/commands.py`:

| Command | Aliases | Args | Scope | Description | Status |
|---------|---------|------|-------|-------------|--------|
| `/help` | — | — | all | Filtered command table by current scope | ✅ |
| `/list` | `/providers` | — | all | Provider list (menu) or models with sizes & tiers (chat/selection) | ✅ |
| `/list-providers` | — | — | menu | Provider connectivity table | ✅ |
| `/add-api` | — | `<provider> <key>` | all | Add/update API key in `.env` | ✅ |
| `/edit-api` | — | `provider=<p> key=<k>` | all | Keyword-arg API key edit | ✅ |
| `/set-endpoint` | — | `<provider> <url>` | all | Set custom base URL for a provider | ✅ |
| `/specs` | `/scan` | — | all | Hardware scan table (CPU, RAM, GPU/VRAM) | ✅ |
| `/debug` | — | — | all | Internal state (session, tiers, RAG, images, tokens) | ✅ |
| `/route` | — | — | chat | Current smart routing tier assignment display | ✅ |
| `/model` | — | `<model_name>` or `auto` | chat | Override active model / reset to smart routing | ✅ |
| `/mode` | — | `<exploration\|classroom>` | chat | Switch between Exploration and strict RAG Classroom mode | ✅ |
| `/attach` | `/index` | `<absolute_path>` | chat | Pre-index a document or OCR image into RAG | ✅ |
| `/rag` | `/docs`, `/context` | — | chat | Inspect indexed documents, embedder, and episodic memory | ✅ |
| `/images` | — | — | chat | List tracked images, densities, OCR status, and promotion state | ✅ |
| `/promote-image` | — | `<id\|filename\|all>` | chat | Upgrade OCR-only image(s) to direct visual attachment | ✅ |
| `/compact` | — | — | chat | Force cumulative compaction & archive to Episodic RAG | ✅ |
| `/clear` | — | — | chat | Clear working history, images, episodic memory & SQLite RAG store | ✅ |
| `/back` | — | — | chat | Return to provider selection menu | ✅ |
| `/exit` | `/bye`, `/close`, `/quit` | — | all | Quit application (triggers ephemeral DB cleanup) | ✅ |

---

## 7. API Endpoints

FastAPI server launched via `python main.py --server [--host] [--port]` with a `lifespan` shutdown hook calling `orchestrator.shutdown()`.

| Endpoint | Method | Description | Notes |
|----------|--------|-------------|-------|
| `/health` | GET | Version and online status | Returns `{"status": "online", "framework": "AODLF", "version": "0.3.5"}` |
| `/api/providers` | GET | All provider statuses and model counts | Triggers full connectivity scan |
| `/api/models` | GET | Generative model list with sizes, capabilities & smart routing | `?provider_id=ollama` query param; includes `size_bytes`, `size_gb`, `capabilities.completion` |
| `/api/specs` | GET | Full hardware specification JSON | CPU, RAM, GPU, VRAM, recommended limit |
| `/api/config/api-key` | POST | Dynamic API key / endpoint update | `{provider_id, key_or_url}` body |
| `/api/compact` | POST | Manual cumulative context compaction | Awaits `force_compact(provider, target_model)` |
| `/api/rag/status` | GET | RAG diagnostics & working-memory metrics | Embedding backend, indexed docs, episodic counts, learning mode |
| `/api/rag/ingest` | POST | Standalone file ingestion into RAG | `{file_path}` body; supports documents and OCR images |
| `/api/rag/mode` | POST | Set active learning mode | `{learning_mode}` (`"exploration"` or `"classroom"`) |
| `/api/images` | GET | List tracked session `ImageArtifact` metadata | Returns IDs, paths, densities, routes, OCR & promotion states |
| `/api/images/promote` | POST | Promote OCR-only image(s) for Vision models | `{identifier}` (`image_id`, filename, stem, or `"all"`) |
| `/api/chat` | POST | Core SSE chat endpoint | `{prompt, attached_file_path?, provider_id?, model_override?, system_prompt?, learning_mode?, confirm_low_density_ocr?}` |

---

## 8. Dependencies and Technology Stack

| Component | Library / Tool | Notes |
|-----------|---------------|-------|
| Backend Framework | `FastAPI` + `uvicorn` | Async REST + `lifespan` hook; SSE streaming via `sse_starlette` |
| CLI UI | `rich` | Tables, panels, spinners, live display |
| HTTP Client | `httpx` | Async HTTP for provider inference, `/api/show`, and `/api/embed` calls |
| Data Validation | `pydantic` | FastAPI request/response schemas |
| Hybrid RAG & Storage | `sqlite3` (stdlib) + `numpy` | Ephemeral SQLite doc/chunk store + dense cosine + Okapi BM25 + RRF |
| Embeddings | Ollama `/api/embed` / OpenAI `/embeddings` / NumPy | 3-tier discovery with deterministic 512-d N-gram feature hash fallback |
| OCR (Primary Active) | `easyocr` | Secondary engine in code (`PaddleOCR` currently commented out in `ocr_engine.py`) |
| OCR (Fallback) | `pytesseract` | System Tesseract binary required |
| OCR (Stubbed) | `paddleocr` + `paddlepaddle` | Listed in `requirements.txt`, currently commented out in `OCREngine.__init__` |
| Image Processing | `PIL` (Pillow), `cv2` (OpenCV), `numpy` | Edge detection, format conversion |
| PDF Parsing (Digital) | `pypdf` | Digital text extraction + embedded image extraction |
| PDF Rasterization | `pypdfium2` | Page rendering for scanned PDFs |
| Word Documents | `python-docx` (`docx`) | `.docx` paragraph extraction |
| Hardware Scanning | `psutil`, `platform`, `torch` | RAM/CPU info; GPU via `torch.cuda` or `nvidia-smi` |
| Env & Command Parsing | Built-in (`os`, `pathlib`, `shlex`) | No `python-dotenv` dependency |

**Note on `requirements.txt`**: Lists Python standard library modules (`platform`, `shlex`), which do not need external pip installation.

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

### Key Settings (from `app/config/settings.py`)
| Setting | Default | Description |
|---------|---------|-------------|
| `DEFAULT_MAX_CONTEXT_TOKENS` | `8192` | Context window budget |
| `CONTEXT_COMPACT_THRESHOLD_RATIO` | `0.70` | Auto-compact at 70% token utilization |
| `WORKING_MEMORY_KEEP_MESSAGES` | `6` | Verbatim recent messages retained during compaction |
| `TEXT_DENSITY_OCR_THRESHOLD` | `0.15` | Edge density >= 15% → OCR path |
| `TIMEOUT_LOCAL_SECONDS` | `180` | Model load timeout (local) |
| `TIMEOUT_CLOUD_SECONDS` | `30` | API call timeout (cloud) |
| `DEFAULT_SYSTEM_PROMPT` | `"do not use markdown in your response."` | Default system instruction |
| `RAG_CHUNK_SIZE_TOKENS` | `400` | Target semantic chunk size (~1,600 chars) |
| `RAG_CHUNK_OVERLAP_TOKENS` | `60` | Overlap between adjacent chunks (~240 chars) |
| `RAG_SMALL_DOC_TOKEN_THRESHOLD` | `1200` | Small docs also injected inline on initial turn |
| `RAG_TOP_K_DOC_CHUNKS` | `5` | Max document chunks retrieved per turn |
| `RAG_TOP_K_EPISODIC` | `3` | Max episodic memory turns recalled per turn |
| `RAG_MIN_RELEVANCE_SCORE` | `0.18` | Default hybrid score floor (`0.05` in Classroom / broad queries) |
| `RAG_DB_PATH` | `data/rag_store.db` | Ephemeral session SQLite database path |
| `RAG_EPHEMERAL_STORAGE` | `True` | Auto-purge DB on startup, `/clear`, and shutdown |

---

## 10. Known Gaps vs. Vision

### Features Built
- ✅ Tiered intelligent routing (heuristics + semantic classification)
- ✅ Capability-filtered, footprint & hardware-aware model assignment (zero hardcoded models)
- ✅ Acyclic Hierarchical Multi-Model Delegation (`basic`/`default`/`vision`/`complex` DAG with loop & downward guards)
- ✅ Dual-layer Hybrid RAG Engine (`SmartChunker`, 3-tier `EmbeddingEngine`, `HybridVectorStore` Dense + BM25 + RRF, `RAGEngine`)
- ✅ Ephemeral session RAG lifecycle (crash-protected startup purge, cascading `/clear`, CLI/FastAPI/`atexit` cleanup)
- ✅ Classroom Mode (strict RAG-grounded citations) & Exploration Mode switching (`/mode`, `/api/rag/mode`)
- ✅ Dynamic Multimodal Context Projection (`ImageRegistry` + late binding + low-density safeguard + 3-path OCR-to-Vision promotion)
- ✅ Live vision capability verification (`/api/show` & model catalogs) with text-only payload fail-safes
- ✅ Hybrid PDF parsing (digital + scanned page rasterization + embedded image extraction)
- ✅ Non-destructive cumulative context compaction + verbatim Episodic RAG archival
- ✅ Fixed `/compact` & `/api/compact` async invocation
- ✅ Version synchronization across CLI, FastAPI `app`, and `/health` (`v0.3.5`)
- ✅ Auto-session titling (turn 1)
- ✅ Full SSE streaming (6 event types including `warning` safeguard)
- ✅ Provider abstraction (7 providers, local + cloud) & dynamic API key management
- ✅ Hardware scanning (CPU, RAM, GPU/VRAM)
- ✅ Full interactive CLI (5-step setup flow + 19 slash commands) & FastAPI server (12 endpoints)
- ✅ Annotated Context Object format (RAG, Episodic Memory, Document, Media blocks)
- ✅ Session persistence infrastructure (`ChatStore` scaffolded; intentionally deferred)

### Features NOT Yet Built (From Original Vision)
| Missing Feature | Vision Source | Priority |
|----------------|---------------|----------|
| Personal/Exploration Mode (MCP tool integration) | `proj-flow.md` | High |
| MCP integrations (GitHub, StackOverflow, scholarly) | `proj-flow.md` | Medium |
| Practice Workspace (quizzes, flashcards) | `proj-concept.md` | Medium |
| Vault (personal research hub) | `proj-concept.md` | Medium |
| Revision notes system | `proj-concept.md` | Medium |
| Progress tracking | `proj-flow.md` | Medium |
| Web frontend / UI | `proj-flow.md` | High (needed for full platform UX) |
| Cross-session persistence (`ChatStore` + optional persistent Vault RAG) | `chat_store.py` exists | Low (intentionally deferred) |
| User override mid-stream | `backend-guide.md` | Medium |

### Minor Caveats / Known Rough Edges
1. **Predictive follow-up questions paused in orchestrator**: `BackgroundIntelligence.generate_predictive_questions()` is implemented and `CLIApp.run_chat_loop()` renders `suggestions`, but `BackendOrchestrator.process_turn_stream()` currently emits only `generate_auto_title()` and does not populate `"suggestions"` in final metadata.
2. **Router second-pass history forwarding**: In `app/routing/router.py`, `_semantic_classify(..., use_history=True)` frames its prompt around conversation history, though it does not yet serialize `history` messages into the classifier payload.
3. **Hybrid PDF scanned-page OCR tuple unpacking**: `app/multimodal/doc_loader.py` lines 125 and 154 unpack 2 values from `OCREngine.extract_text()` while `ocr_engine.py` returns a 3-tuple `(text, conf, engine_name)`, causing scanned-PDF OCR blocks inside `try/except` to fall back silently; additionally, PaddleOCR is commented out in `ocr_engine.py`.
4. **`requirements.txt` stdlib entries**: Lists `platform` and `shlex` which belong to the Python standard library.

---

## 11. Immediate Next Steps

In rough priority order based on vision alignment:

1. **Re-wire `generate_predictive_questions()`** in `BackendOrchestrator.process_turn_stream()` (and optionally run background tasks non-blockingly) so `suggestions` populate in SSE `metadata`.
2. **Fix minor `doc_loader.py` OCR unpacking & router history forwarding**: unpack 3-tuple from `OCREngine.extract_text()` in `parse_pdf_hybrid()` and serialize recent `history` snippets in `IntelligentRouter._semantic_classify(..., use_history=True)`.
3. **Add a minimal web frontend** — an HTML/JS or React/Vue SSE client handling all 6 SSE event types (including interactive `event: warning` low-density confirmations, file attachment/RAG ingestion, and Classroom/Exploration mode toggles).
4. **Implement MCP tool integration** for Exploration Mode (GitHub, StackOverflow, scholarly APIs).
5. **Wire `ChatStore` & persistent Vault storage** once cross-session persistence is ready to replace ephemeral-only mode.

---

## 12. Long-Term Vision Roadmap

Based on `proj-idea/` design documents:

**Phase 1: RAG & Classroom Mode (Core Backend Complete)**
- [x] Embedded hybrid vector/BM25 store (SQLite + NumPy, zero external server required; optional ChromaDB/Qdrant migration later)
- [x] Syllabus/document upload, structure-aware chunking, and 3-tier embedding indexing
- [x] Dual-layer RAG retrieval pipeline wired into orchestrator
- [x] Classroom Mode toggle (`/mode classroom`, `/api/rag/mode`)
- [x] Source citation prompt enforcement (`[Source: <filename>, <page/section>]`)
- [ ] Web UI syllabus upload and document browser

**Phase 2: Exploration Mode & MCP**
- [ ] MCP server integrations (GitHub, StackOverflow, arXiv/Semantic Scholar)
- [ ] Open-domain query pipeline with tool calls
- [x] Exploration Mode toggle (`/mode exploration`)

**Phase 3: Learning Workspaces**
- [ ] Practice Workspace: quiz generation from uploaded materials
- [ ] Flashcard generation and spaced repetition
- [ ] Vault: personal research note creation and persistent vector indexing
- [ ] Revision notes from conversation highlights

**Phase 4: Progress & UX**
- [ ] Progress tracking across sessions
- [ ] Web frontend (React/Vue with SSE streaming)
- [ ] User authentication (for multi-user support)
- [ ] Session history browser (`ChatStore` already scaffolded)
- [ ] Mobile app backend support (API endpoints ready)

**Phase 5: Platform Intelligence**
- [ ] User override mid-stream (interrupt active inference)
- [ ] Streaming thought dropdown UI (thinking model visualization)
- [ ] Model performance benchmarking
- [ ] Cost tracking and budget alerts
- [ ] llama.cpp direct integration (beyond OpenAI-compatible wrapper)
