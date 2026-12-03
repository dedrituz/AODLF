"""
FastAPI REST & SSE Application Routes for the AODLF Backend.
"""

from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional
from fastapi import FastAPI, HTTPException, Query, Body
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from app import __version__
from app.api.sse_handler import SSEFormatter
from app.config.env_manager import EnvManager
from app.core.orchestrator import BackendOrchestrator
from app.multimodal.doc_loader import PathValidationError
from app.providers.manager import ProviderManager
from app.routing.smart_assignment import SmartModelAssigner
from app.routing.system_scanner import SystemScanner


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    orchestrator.shutdown()


app = FastAPI(
    title="Automated Open-Domain Learning Framework (AODLF) Backend",
    description="Adaptive modular AI backend with tiered routing, dual-layer RAG, multimodal density branching, and SSE streaming.",
    version=__version__,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Shared singletons
env_manager = EnvManager()
provider_manager = ProviderManager(env_manager=env_manager)
orchestrator = BackendOrchestrator(provider_manager=provider_manager)


# --- Request / Response Models ---

class ChatRequest(BaseModel):
    prompt: str
    attached_file_path: Optional[str] = None
    provider_id: Optional[str] = "ollama"
    model_override: Optional[str] = None
    system_prompt: Optional[str] = None
    learning_mode: Optional[str] = None
    confirm_low_density_ocr: Optional[bool] = None


class ApiKeyUpdateRequest(BaseModel):
    provider_id: str
    key_or_url: str


class RagIngestRequest(BaseModel):
    file_path: str


class LearningModeRequest(BaseModel):
    learning_mode: str


class PromoteImageRequest(BaseModel):
    identifier: str


# --- Endpoints ---

@app.get("/health")
async def health_check():
    return {
        "status": "online",
        "framework": "AODLF",
        "version": __version__
    }


@app.get("/api/providers")
async def get_providers():
    reports = await provider_manager.scan_and_test_all()
    return [
        {
            "provider_id": r.provider_id,
            "name": r.name,
            "is_local": r.is_local,
            "configured": r.configured,
            "connected": r.connected,
            "status_message": r.status_message,
            "empty_or_placeholder": r.empty_or_placeholder,
            "models_count": r.models_count
        }
        for r in reports
    ]


@app.get("/api/models")
async def get_models(provider_id: str = Query("ollama")):
    provider = provider_manager.get_provider(provider_id)
    if not provider:
        raise HTTPException(status_code=404, detail=f"Provider '{provider_id}' not found")

    models = await provider.list_models()
    specs = SystemScanner.scan()
    tier_assignment = SmartModelAssigner.assign_tiers(models, provider_id, specs)

    return {
        "provider_id": provider_id,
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
                    "tools": m.capabilities.tools
                }
            }
            for m in models
        ],
        "smart_routing": tier_assignment.to_dict(),
        "routing_reasoning": tier_assignment.reasoning
    }


@app.get("/api/specs")
async def get_hardware_specs():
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
        "summary": specs.summary
    }


@app.post("/api/config/api-key")
async def update_api_key(req: ApiKeyUpdateRequest):
    success, msg = env_manager.update_key(req.provider_id, req.key_or_url)
    return {"success": success, "message": msg}


@app.post("/api/compact")
async def force_compaction():
    st = orchestrator.session_state
    provider = provider_manager.get_provider(st.active_provider_id)
    ta = orchestrator.tier_assignment
    target_model = st.override_model or (ta.basic_model if ta else None)
    if not provider or not target_model:
        raise HTTPException(
            status_code=400,
            detail="Cannot compact context: active provider or model tier is not configured yet.",
        )

    result = await orchestrator.context_manager.force_compact(provider, target_model)
    return {
        "compacted": result.compacted,
        "original_tokens": result.original_tokens,
        "new_tokens": result.new_tokens,
        "messages_condensed": result.messages_condensed,
        "summary": result.summary,
    }


@app.get("/api/rag/status")
async def get_rag_status():
    await orchestrator.rag_engine.embedder.discover_backend()
    diag = orchestrator.rag_engine.get_diagnostics()
    cm = orchestrator.context_manager
    return {
        **diag,
        "learning_mode": orchestrator.session_state.learning_mode,
        "working_memory_messages": len(cm.messages),
        "working_memory_tokens": cm.get_total_tokens(),
        "max_context_tokens": cm.max_context_tokens,
        "has_compacted_summary": bool(cm.compacted_summary),
    }


@app.post("/api/rag/ingest")
async def ingest_rag_document(req: RagIngestRequest):
    try:
        report, message = await orchestrator.ingest_file_standalone(req.file_path)
    except PathValidationError as pe:
        raise HTTPException(status_code=400, detail=str(pe))
    except Exception as ex:
        raise HTTPException(status_code=500, detail=f"Failed to ingest document: {ex}")

    if not report:
        return {"indexed": False, "message": message}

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


@app.post("/api/rag/mode")
async def set_rag_learning_mode(req: LearningModeRequest):
    try:
        mode = orchestrator.set_learning_mode(req.learning_mode)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    return {"learning_mode": mode}


@app.get("/api/images")
async def get_session_images():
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
        for art in orchestrator.image_registry.get_all()
    ]


@app.post("/api/images/promote")
async def promote_session_image(req: PromoteImageRequest):
    if req.identifier.strip().lower() == "all":
        ocr_imgs = orchestrator.image_registry.get_ocr_only_images()
        promoted_ids = []
        for art in ocr_imgs:
            orchestrator.image_registry.promote_to_vision(art.image_id)
            promoted_ids.append(art.image_id)
        return {"promoted": True, "promoted_ids": promoted_ids}

    art = orchestrator.image_registry.promote_to_vision(req.identifier)
    if not art:
        raise HTTPException(status_code=404, detail=f"Image '{req.identifier}' not found in session registry.")
    return {
        "promoted": True,
        "image_id": art.image_id,
        "file_name": art.file_name,
        "status": art.current_status,
    }


@app.post("/api/chat")
async def chat_endpoint(req: ChatRequest):
    # Ensure provider is configured
    provider_id = req.provider_id or "ollama"
    provider = provider_manager.get_provider(provider_id)
    if not provider:
        raise HTTPException(status_code=400, detail=f"Provider '{provider_id}' is not available.")

    # Check if session needs configuration
    if not orchestrator.tier_assignment or orchestrator.session_state.active_provider_id != provider_id:
        models = await provider.list_models()
        specs = SystemScanner.scan()
        tier_assign = SmartModelAssigner.assign_tiers(models, provider_id, specs)
        orchestrator.configure_session(
            provider_id=provider_id,
            tier_assignment=tier_assign,
            override_model=req.model_override,
            system_prompt=req.system_prompt,
            learning_mode=req.learning_mode,
        )
    else:
        if req.model_override:
            if req.model_override.lower() in ("auto", "smart", "reset"):
                orchestrator.router.clear_override()
                orchestrator.session_state.override_model = None
            else:
                orchestrator.router.set_override_model(req.model_override)
                orchestrator.session_state.override_model = req.model_override
        if req.learning_mode:
            try:
                orchestrator.set_learning_mode(req.learning_mode)
            except ValueError as ve:
                raise HTTPException(status_code=400, detail=str(ve))

    async def event_generator():
        async for chunk in orchestrator.process_turn_stream(
            user_input=req.prompt,
            attached_file_path=req.attached_file_path,
            confirm_low_density_ocr=req.confirm_low_density_ocr,
        ):
            yield SSEFormatter.format_chunk(chunk)

    return EventSourceResponse(event_generator())
