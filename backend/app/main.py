"""
Copilot Analyst v2 — FastAPI Application
"""
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import chat, files, health
from app.api.cdh_chat import router as cdh_router
from app.api.observability import router as obs_router
from app.api.polaris import router as polaris_router
from app.cdh.cdh_parser import CDHFileParser
from app.core.config import settings
from app.core.logging import setup_logging
from app.rag.pipeline import RAGPipeline
from app.services.index_service import ChunkRecord, IndexService
from app.services.llm_provider import get_llm_provider

setup_logging()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(f"Starting Copilot Analyst v{settings.APP_VERSION}")
    logger.info(f"LLM         : {settings.LLM_PROVIDER}")
    logger.info(f"RAG mode    : {settings.RETRIEVAL_MODE}")

    # ── Resolve and log file path ─────────────────────────────────────────────
    raw_path = settings.files_path          # e.g. "./sample-data"
    abs_path = Path(raw_path).resolve()     # absolute path from cwd
    logger.info(f"Files path  : {raw_path}")
    logger.info(f"Files abs   : {abs_path}")
    logger.info(f"Path exists : {abs_path.exists()}")

    if not abs_path.exists():
        # Try to find sample-data relative to this file's location
        # (handles running uvicorn from any directory)
        this_dir    = Path(__file__).parent          # app/
        backend_dir = this_dir.parent                # backend/
        project_dir = backend_dir.parent             # copilot-analyst/
        candidate   = project_dir / "sample-data"

        if candidate.exists():
            logger.warning(
                f"⚠  '{raw_path}' not found relative to cwd. "
                f"Auto-resolved to: {candidate}"
            )
            # Override settings at runtime
            import app.core.config as _cfg
            _cfg.settings.LOCAL_FILES_PATH = str(candidate)
            _cfg.settings.KNOWLEDGE_PATH   = str(candidate)
            abs_path = candidate
        else:
            logger.error(
                f"❌ No data files found.\n"
                f"   Checked: {abs_path}\n"
                f"   Also checked: {candidate}\n"
                f"   Fix: set KNOWLEDGE_PATH=<absolute path to your data folder> in .env"
            )

    logger.info(f"Index dir   : {settings.index_dir}")
    logger.info(f"Embed model : {settings.embedding_model_name}")
    logger.info(f"LangSmith   : {'enabled' if settings.tracing_enabled else 'disabled'}")
    logger.info(f"Polaris     : {'enabled' if settings.POLARIS_ENABLED else 'disabled'}")

    # ── LLM callable ─────────────────────────────────────────────────────────
    llm = get_llm_provider()
    async def llm_callable(prompt: str) -> str:
        from app.services.llm_provider import LLMMessage
        return await llm.chat([LLMMessage(role="user", content=prompt)])

    # ── RAG Pipeline ─────────────────────────────────────────────────────────
    rag_pipeline = RAGPipeline()
    rag_pipeline._parser = CDHFileParser(
        chunk_size=settings.CHUNK_SIZE,
        chunk_overlap=settings.CHUNK_OVERLAP,
    )
    await rag_pipeline.initialize(llm_callable=llm_callable)

    if not rag_pipeline.is_ready:
        try:
            stats = await rag_pipeline.index_all()
            logger.info(f"RAG index built: {stats}")
        except Exception as e:
            logger.warning(f"Initial indexing failed: {e} — use POST /api/files/refresh to retry")

    # ── IndexService shim ────────────────────────────────────────────────────
    index_service = IndexService()
    index_service._rag_pipeline = rag_pipeline
    _sync_index_service(index_service, rag_pipeline)

    app.state.rag_pipeline  = rag_pipeline
    app.state.index_service = index_service

    logger.info(
        f"✅ Startup complete — "
        f"{len(rag_pipeline._parsed_files)} files, "
        f"{rag_pipeline._vector_store.chunk_count} chunks"
    )
    yield

    logger.info("Shutting down…")


def _sync_index_service(index_service: IndexService, rag_pipeline: RAGPipeline):
    """Sync the backward-compat shim from the live pipeline state."""
    index_service.parsed_files = rag_pipeline._parsed_files
    index_service.chunks = [
        ChunkRecord(
            chunk_id=i,
            file_name=c.file_name,
            file_type=c.file_type,
            text=c.text,
            metadata=c.metadata,
        )
        for i, c in enumerate(rag_pipeline._vector_store.get_chunks())
    ]


app = FastAPI(
    title="Copilot Analyst — Pega CDH",
    description="AI chat for Pega CDH file analysis",
    version=settings.APP_VERSION,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router,  prefix="/api", tags=["health"])
app.include_router(chat.router,    prefix="/api", tags=["chat"])
app.include_router(files.router,   prefix="/api", tags=["files"])
app.include_router(cdh_router,     prefix="/api", tags=["cdh"])
app.include_router(obs_router,     prefix="/api", tags=["observability"])
app.include_router(polaris_router, prefix="/api", tags=["polaris"])


@app.get("/")
async def root():
    return {
        "app":             settings.APP_NAME,
        "version":         settings.APP_VERSION,
        "rag_mode":        settings.RETRIEVAL_MODE,
        "llm_provider":    settings.LLM_PROVIDER,
        "files_path":      settings.files_path,
        "files_path_abs":  str(Path(settings.files_path).resolve()),
        "index_dir":       settings.index_dir,
        "embedding_model": settings.embedding_model_name,
        "langsmith":       settings.tracing_enabled,
        "polaris":         settings.POLARIS_ENABLED,
        "cdh_mode":        True,
    }
