# AODLF — Automated Open-Domain Learning Framework

> **v0.3.5** · Python · FastAPI · Ollama · Dual-Layer RAG · Multi-Provider AI Backend

An adaptive, modular AI orchestration backend designed to evolve into a full educational platform. At its current stage, it provides a sophisticated AI chat and document-grounded learning backend with capability-aware smart routing, hierarchical multi-model delegation, dual-layer hybrid RAG with Classroom & Exploration modes, dynamic multimodal projection, and support for both local and cloud inference providers.

---

## Overview

AODLF (Automated Open-Domain Learning Framework) is built around the idea that an AI assistant for learning should be *intelligent about resources*: routing simple questions to fast models, complex reasoning to powerful ones, delegating upward/laterally mid-turn when a model needs visual or deeper reasoning help, and indexing attached study materials and past turns into a hybrid RAG store. The platform now supports switching live between **Classroom Mode** (strict RAG-grounded responses with inline source citations) and **Exploration Mode** (open-domain inquiry augmented with RAG and episodic memory), built atop a modular provider and streaming infrastructure.

---

## Current Features

- **Capability-Filtered, Hardware-Aware Smart Assignment** — Filters out non-generative models (embeddings, decision/classifier, rerank, TTS/ASR) via explicit capability metadata, scans local CPU/RAM/GPU VRAM, and automatically maps generative models across Basic, Complex, Vision, and Default tiers using parameter count, disk footprint (`size_bytes`), and memory budgets — with zero hardcoded model IDs.
- **Intelligent Tiered & Hierarchical Multi-Model Delegation** — Combines fast keyword heuristics with asynchronous LLM-based semantic classification, plus an acyclic DAG controller (`basic`/`default` → `vision` / `complex`) allowing models to deliberate and escalate mid-turn (`[[DELEGATE:...]]`) without loops or downward hops.
- **Dual-Layer Hybrid RAG & Classroom Mode** — Structure-aware chunking (`SmartChunker` for PDF pages, Markdown headings, and code symbols), 3-tier embeddings (Ollama `/api/embed` → OpenAI `text-embedding-3-small` → deterministic 512-d NumPy N-gram hash), and Hybrid Dense Cosine + Okapi BM25 + RRF retrieval across both attached documents and evicted episodic conversation turns. Switch between `exploration` and strict citation-grounded `classroom` modes via `/mode` or `POST /api/rag/mode`.
- **Ephemeral Session RAG Lifecycle** — Uses SQLite (`data/rag_store.db`) during active sessions to keep large documents out of RAM while guaranteeing zero persistent residue via crash-protected startup cleanup, cascading `/clear`, and CLI/FastAPI/`atexit` shutdown purges.
- **Dynamic Multimodal Context Projection & Low-Density Safeguards** — Decouples attached images (`ImageRegistry`) from static working memory so text-only and vision models can alternate freely in the same session without payload errors. Measures true edge text density (`TEXT_DENSITY_OCR_THRESHOLD = 0.15`), confirms OCR fallback interactively on low-density images before sending to text-only models, and supports 3-path OCR-to-Vision promotion (manual `/promote-image`, prompt visual-intent detection, and autonomous `[[ATTACH_IMAGE:...]]` / `[[DELEGATE:vision:...]]` interception).
- **Non-Destructive Cumulative Compaction** — Archives evicted conversation turns verbatim into Episodic RAG before rolling older turns into a cumulative summary within token budgets.
- **Hybrid Inference & Dynamic Configuration** — Supports local models via Ollama and custom OpenAI-compatible endpoints (llama.cpp, vLLM) alongside OpenAI, Groq, DeepSeek, Anthropic, and OpenRouter, with live API key and endpoint updates without restarting.
- **Real-Time 6-Channel SSE Streaming** — Emits `status`, `warning`, `thought_delta`, `content_delta`, `metadata`, and `error` events over Server-Sent Events, including interactive confirmation metadata and full delegation/RAG diagnostics.

---

## Supported Providers

| Provider | Type | Notes |
|----------|------|-------|
| Ollama | Local | Default; no API key required (`/api/tags` & `/api/show` capability inspection) |
| Custom (llama.cpp / vLLM / etc.) | Local | Any OpenAI-compatible endpoint |
| OpenAI | Cloud | GPT-4o, GPT-4o-mini, o3-mini |
| Groq | Cloud | Ultra-fast LPU inference |
| DeepSeek | Cloud | DeepSeek-V3, DeepSeek-R1 (with thinking traces) |
| Anthropic | Cloud | Claude 3.5 Sonnet, Haiku, Opus |
| OpenRouter | Cloud | Gateway to 200+ models |

---

## Usage

### Quick Start

**Windows:**
```bat
run.bat
```

**Linux / macOS:**
```bash
./run.sh
```

> If startup takes a while, it is likely that EasyOCR (or an OCR backend) is loading models into memory on first run. This is a one-time initialization cost per session.

---

### CLI Mode (Default)

Launches the interactive terminal interface. This is the primary way to use AODLF.

```bash
python main.py
```

The CLI walks you through a 5-step setup on each launch:

1. **Initialization** — Scans all configured providers and tests connectivity.
2. **Provider Selection** — Choose from any connected local or cloud provider.
3. **Model Routing Setup** — Inspect generative models (with parameter size, disk footprint, and capabilities) and review auto-suggested tier assignments (Basic / Complex / Vision). Accept, customize per-tier, or select a single fixed model.
4. **Model Warmup** — Verifies the model is loaded and ready (with a live timer spinner).
5. **Chat** — Stream responses with live status updates, low-density image safeguard prompts, optional thinking traces, hierarchical delegation hop trails, and RAG/context usage metrics.

#### Attaching Files, RAG & Multimodal Controls

Paste a full absolute path (quoted or unquoted) anywhere in your message, or pre-index files directly without sending a chat turn:

```
You: /attach "C:\Users\me\Documents\lecture_notes.pdf"
You: /mode classroom
You: Summarize the key algorithms in this document "C:\Users\me\Documents\lecture_notes.pdf"
You: What does this diagram show? C:\Users\me\Desktop\circuit.png
You: /rag
You: /images
You: /promote-image circuit.png
```

---

### API Server Mode

Runs a FastAPI backend for integration with web or mobile frontends.

```bash
python main.py --server --host 127.0.0.1 --port 8000
```

Interactive API documentation is available at `http://127.0.0.1:8000/docs`.

#### API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/health` | GET | Service availability and synced version check (`v0.3.5`) |
| `/api/providers` | GET | All provider statuses and model counts |
| `/api/models` | GET | Generative model list with `size_bytes`, `size_gb`, capabilities & smart routing tiers |
| `/api/specs` | GET | Local hardware specifications |
| `/api/config/api-key` | POST | Dynamically update an API key or endpoint URL |
| `/api/compact` | POST | Manually trigger cumulative context compaction & Episodic RAG archival |
| `/api/rag/status` | GET | Inspect active RAG backend, indexed documents, episodic memory & learning mode |
| `/api/rag/ingest` | POST | Standalone ingestion of a document or OCR image into RAG |
| `/api/rag/mode` | POST | Switch learning mode (`"exploration"` or `"classroom"`) |
| `/api/images` | GET | List dynamically tracked session images, densities, OCR & promotion states |
| `/api/images/promote` | POST | Promote an OCR-only image (`image_id`, filename, or `"all"`) to direct Vision |
| `/api/chat` | POST | Core chat endpoint — streams 6 SSE event types (`learning_mode` & `confirm_low_density_ocr` supported) |

---

### CLI Commands

Type any command at the prompt during a session:

| Command | Aliases | Description |
|---------|---------|-------------|
| `/help` | — | Show available commands for the current mode |
| `/list` | `/providers` | List providers (in menu) or models with sizes, tiers & capabilities (in chat/selection) |
| `/list-providers` | — | List all configured inference providers and connectivity status |
| `/add-api <provider> <key>` | — | Add or update an API key |
| `/edit-api provider=<p> key=<k>` | — | Edit an API key using keyword arguments |
| `/set-endpoint <provider> <url>` | — | Set a custom base URL for a provider |
| `/specs` | `/scan` | Display scanned hardware specs and VRAM/RAM details |
| `/debug` | — | Inspect internal state: session info, tiers, tokens, RAG stats, and image registry |
| `/route` | — | View the current smart routing tier configuration |
| `/model <name \| auto>` | — | Override the active model or reset to smart routing |
| `/mode <exploration \| classroom>` | — | Switch between open Exploration and strict RAG Classroom mode |
| `/attach <absolute_path>` | `/index` | Pre-index a document or OCR image into the RAG store |
| `/rag` | `/docs`, `/context` | Inspect indexed documents, embedding backend, and episodic memory |
| `/images` | — | List tracked images, text densities, OCR status, and promotion states |
| `/promote-image <id \| file \| all>` | — | Upgrade OCR-only image(s) to direct Vision attachment |
| `/compact` | — | Manually force cumulative compaction & archive turns to Episodic RAG |
| `/clear` | — | Clear chat history, images, episodic memory, and the RAG store |
| `/back` | — | Return to provider selection |
| `/exit` | `/bye`, `/close`, `/quit` | Exit the application (cleans up ephemeral RAG storage) |

---

## Configuration

Create a `.env` file in the project root to configure providers:

```env
# Local providers (optional — Ollama defaults to http://localhost:11434)
OLLAMA_BASE_URL="http://localhost:11434"
CUSTOM_ENDPOINT_URL="http://localhost:8080/v1"

# Cloud providers (add any you want to use)
OPENAI_API_KEY="sk-..."
GROQ_API_KEY="gsk_..."
DEEPSEEK_API_KEY="sk-..."
ANTHROPIC_API_KEY="sk-ant-..."
OPENROUTER_API_KEY="sk-or-..."
```

Keys can also be added or updated live using `/add-api`, `/edit-api`, `/set-endpoint`, or `POST /api/config/api-key` — no restart required.

---

## Installation

```bash
pip install -r requirements.txt
```

> For OCR support, at least one OCR backend (EasyOCR or Tesseract) must be available. The system gracefully checks available backends and preserves Vision fallback when OCR cannot extract readable text.

---

## Project Status

AODLF has completed its core orchestration, capability-aware routing, hierarchical delegation, and dual-layer RAG milestones. Exploration-mode MCP tool integrations, learning workspaces (Practice & Vault), and a web frontend are planned for upcoming development phases.

### What's Working
- Capability-filtered, footprint & hardware-aware smart tier assignment across all 7 providers
- Acyclic hierarchical multi-model delegation (`basic` → `vision` / `complex`) with anti-loop protection
- Dual-layer hybrid RAG (`SmartChunker`, 3-tier `EmbeddingEngine`, `HybridVectorStore`, `RAGEngine`) with ephemeral SQLite cleanup
- Classroom Mode (strict RAG grounding with inline citations) and Exploration Mode switching
- Dynamic multimodal context projection (`ImageRegistry`), low-density safeguards, and 3-path OCR-to-Vision promotion
- Non-destructive cumulative context compaction with verbatim Episodic RAG archival (fixed async `/compact` & `/api/compact`)
- Complete interactive CLI (19 commands) and FastAPI SSE server (12 endpoints, synced `v0.3.5`)

### Immediate Next Steps
- Re-wire `BackgroundIntelligence.generate_predictive_questions()` into the v0.3.5 orchestrator stream
- Develop a web frontend / SSE client supporting interactive `warning` confirmations, RAG inspection, and mode toggles
- Implement MCP tool integrations for Exploration Mode (GitHub, StackOverflow, scholarly APIs)
- Wire optional persistent session/Vault storage (`ChatStore` is scaffolded for future cross-session persistence)

### Eventual Vision
The platform is designed to evolve into a full AI learning environment with two modes:

- **Classroom Mode** — RAG-restricted responses from uploaded syllabus and course materials, ensuring factual accuracy and citations within a defined knowledge boundary.
- **Exploration Mode** — Open-domain inquiry powered by RAG and external MCP tools (GitHub, StackOverflow, scholarly databases).

Supporting both modes will be a **Practice Workspace** (quizzes, flashcards), an **Exploration Workspace**, and a **Vault** — a personal hub for organizing research notes and revision materials.

For a full breakdown of what is implemented, how each module works, known caveats, and the complete development roadmap, see [`implementation_tracker.md`](implementation_tracker.md).

---

## Tech Stack

| Component | Technology |
|-----------|-----------|
| Backend Framework | FastAPI + Uvicorn |
| CLI Interface | Rich |
| HTTP Client | HTTPX (async) |
| Hybrid RAG Search | SQLite + NumPy (Dense Cosine + Okapi BM25 + RRF) |
| Embeddings | Ollama `/api/embed` → OpenAI `text-embedding-3-small` → Local 512-d Hash |
| OCR | EasyOCR / Pytesseract (PaddleOCR optional) |
| Image Processing | Pillow, OpenCV, NumPy |
| PDF & Document Parsing | pypdf + pypdfium2 + python-docx |
| GPU Detection | PyTorch CUDA / nvidia-smi |
| Streaming Protocol | Server-Sent Events (SSE) via sse-starlette |
