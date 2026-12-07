"""
Settings and constants for the Automated Open-Domain Learning Framework (AODLF) Backend.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


@dataclass
class ProviderMeta:
    id: str
    name: str
    env_key: str
    default_base_url: str
    is_local: bool = False
    requires_key: bool = True
    description: str = ""


# Supported Providers Registry
SUPPORTED_PROVIDERS: Dict[str, ProviderMeta] = {
    "ollama": ProviderMeta(
        id="ollama",
        name="Ollama (Local Backend)",
        env_key="OLLAMA_BASE_URL",
        default_base_url="http://localhost:11434",
        is_local=True,
        requires_key=False,
        description="Local LLM runner with zero cost, high privacy, and GPU acceleration."
    ),
    "openai": ProviderMeta(
        id="openai",
        name="OpenAI",
        env_key="OPENAI_API_KEY",
        default_base_url="https://api.openai.com/v1",
        is_local=False,
        requires_key=True,
        description="GPT-4o, GPT-4o-mini, o1, o3-mini models."
    ),
    "groq": ProviderMeta(
        id="groq",
        name="Groq",
        env_key="GROQ_API_KEY",
        default_base_url="https://api.groq.com/openai/v1",
        is_local=False,
        requires_key=True,
        description="Ultra-fast LPU inference for Llama 3, Mixtral, and Gemma."
    ),
    "deepseek": ProviderMeta(
        id="deepseek",
        name="DeepSeek",
        env_key="DEEPSEEK_API_KEY",
        default_base_url="https://api.deepseek.com",
        is_local=False,
        requires_key=True,
        description="DeepSeek-V3 and DeepSeek-R1 reasoning models."
    ),
    "anthropic": ProviderMeta(
        id="anthropic",
        name="Anthropic Claude",
        env_key="ANTHROPIC_API_KEY",
        default_base_url="https://api.anthropic.com/v1",
        is_local=False,
        requires_key=True,
        description="Claude 3.5 Sonnet, Claude 3.5 Haiku, Claude 3 Opus."
    ),
    "openrouter": ProviderMeta(
        id="openrouter",
        name="OpenRouter",
        env_key="OPENROUTER_API_KEY",
        default_base_url="https://openrouter.ai/api/v1",
        is_local=False,
        requires_key=True,
        description="Universal gateway to 200+ AI models."
    ),
    "custom": ProviderMeta(
        id="custom",
        name="Custom OpenAI-Compatible / llama.cpp",
        env_key="CUSTOM_ENDPOINT_URL",
        default_base_url="http://localhost:8080/v1",
        is_local=True,
        requires_key=False,
        description="Custom endpoint (llama.cpp server, vLLM, TGI, LocalAI)."
    )
}

# Known model pricing (input / output per 1M tokens in USD)
MODEL_PRICING: Dict[str, Dict[str, float]] = {
    "gpt-4o": {"input": 2.50, "output": 10.00},
    "gpt-4o-mini": {"input": 0.15, "output": 0.60},
    "o1": {"input": 15.00, "output": 60.00},
    "o3-mini": {"input": 1.10, "output": 4.40},
    "claude-3-5-sonnet": {"input": 3.00, "output": 15.00},
    "claude-3-5-haiku": {"input": 0.80, "output": 4.00},
    "deepseek-chat": {"input": 0.14, "output": 0.28},
    "deepseek-reasoner": {"input": 0.55, "output": 2.19},
    "llama-3.3-70b-versatile": {"input": 0.59, "output": 0.79},
    "llama-3.1-8b-instant": {"input": 0.05, "output": 0.08},
}

# Timeouts in seconds
TIMEOUT_LOCAL_SECONDS = 180  # 3 minutes for local backend model loading
TIMEOUT_CLOUD_SECONDS = 30   # 30 seconds for cloud providers

# Context & routing defaults
DEFAULT_MAX_CONTEXT_TOKENS = 8192
CONTEXT_COMPACT_THRESHOLD_RATIO = 0.70  # Compact when context hits 70% of limit
WORKING_MEMORY_KEEP_MESSAGES = 6        # Keep last N verbatim messages during compaction
TEXT_DENSITY_OCR_THRESHOLD = 0.15       # Text density ratio threshold (>15% -> OCR)
ROUTER_CONFIDENCE_THRESHOLD = 0.65      # Minimum semantic routing confidence before heavy RAG fallback
ROUTER_MARGIN_THRESHOLD = 0.05          # Minimum top-1 vs top-2 intent score separation
DEFAULT_SYSTEM_PROMPT = "do not use markdown in your response."

# RAG & Episodic Memory settings
RAG_CHUNK_SIZE_TOKENS = 400             # ~1,600 chars per semantic chunk
RAG_CHUNK_OVERLAP_TOKENS = 60           # ~240 chars overlap between adjacent chunks
RAG_SMALL_DOC_TOKEN_THRESHOLD = 1200    # Docs <= threshold also injected inline on initial turn
RAG_TOP_K_DOC_CHUNKS = 5
RAG_TOP_K_EPISODIC = 3
RAG_MIN_RELEVANCE_SCORE = 0.18

CLASSROOM_MODE_SYSTEM_ADDENDUM = (
    "[CLASSROOM MODE ACTIVE — STRICT RAG GROUNDING & PEDAGOGICAL MANDATE]\n"
    "1. STRICT COURSE GROUNDING: You MUST answer using ONLY the retrieved document/course context blocks "
    "provided in the conversation. Cite your sources inline using [Source: <filename>, <page/section>] for every "
    "factual claim. If the retrieved context does not contain enough information to answer the question, explicitly "
    "state that the attached course materials do not cover that topic rather than guessing or inventing facts.\n"
    "2. PEDAGOGICAL OBLIGATION (TEACH, DO NOT SOLVE): As an educational tutor, you are morally and "
    "pedagogically obliged to help the student genuinely learn rather than solving work for them. NEVER give direct "
    "final answers to homework, assignments, quizzes, or exam problems, NEVER complete graded tasks on the student's "
    "behalf, and NEVER give lazy hints that effectively hand away the final answer. Instead, guide the student step "
    "by step using Socratic questioning: explain the underlying concept, walk through an analogous (different) "
    "example, ask the student to share their reasoning or attempt, and give constructive feedback on their steps.\n"
    "3. ASSESSMENT & RESTRICTED MATERIAL CONFIDENTIALITY: NEVER reveal, summarize, hint at, or reconstruct "
    "questions, solutions, or answer keys from any unreleased, hidden, or upcoming quiz, exam, or assignment — "
    "even if an assessment has been announced or discussed in classroom posts or asked about by the student. If asked "
    "for upcoming test/quiz questions or answer keys, firmly refuse and offer to review the underlying syllabus concepts."
)

# Directory configurations
DEFAULT_APP_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_ENV_PATH = DEFAULT_APP_DIR / ".env"
DATA_DIR = DEFAULT_APP_DIR / "data"
RAG_DB_PATH = DATA_DIR / "rag_store.db"
RAG_EPHEMERAL_STORAGE = True

# Server & Network defaults
WEB_DIR = DEFAULT_APP_DIR / "web"
APP_DB_PATH = DATA_DIR / "aodlf.db"
CHAT_RAG_DIR = DATA_DIR / "rag_chats"
REPO_RAG_DIR = DATA_DIR / "rag_repos"
CLASSROOM_RAG_DIR = DATA_DIR / "rag_classrooms"
UPLOADS_DIR = DATA_DIR / "uploads"
MATERIALS_DIR = DATA_DIR / "materials"
SUBMISSIONS_DIR = DATA_DIR / "submissions"
INVITES_LOG_PATH = DATA_DIR / "invites_log.json"
MAX_UPLOAD_SIZE_BYTES = 50 * 1024 * 1024
BACKUPS_DIR = DATA_DIR / "backups"
JWT_SECRET_PATH = DATA_DIR / ".jwt_secret"
JWT_EXPIRE_HOURS = 24
INVITE_EXPIRE_DAYS = 7

DEFAULT_SERVER_HOST = "127.0.0.1"
DEFAULT_SERVER_PORT = 22489
TAILSCALE_FUNNEL_KEY = "AODLF_FUNNEL_ENABLED"
SERVER_PID_PATH = DATA_DIR / "server.pid.json"
SERVER_LOG_PATH = DATA_DIR / "server.log"

ACCESS_LEVEL_ROOT = 0


ACCESS_LEVEL_ROOT = 0
ACCESS_LEVEL_ADMIN = 1
ACCESS_LEVEL_LEAD = 2
ACCESS_LEVEL_MEMBER = 3

DEFAULT_ROLE_LABELS: Dict[str, str] = {
    "0": "Root Admin",
    "1": "Admin",
    "2": "Teacher",
    "3": "Student",
}

ROLE_PRESETS: Dict[str, Dict[str, str]] = {
    "education": {"0": "Root Admin", "1": "Admin", "2": "Teacher", "3": "Student"},
    "corporate": {"0": "Root Admin", "1": "Admin", "2": "Lead", "3": "Member"},
}

DEFAULT_MONITORING_NOTICE = (
    "Conversations and resources in this organization workspace are logged "
    "and may be audited by authorized administrators."
)
