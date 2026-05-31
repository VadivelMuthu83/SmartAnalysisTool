"""
Central configuration — driven entirely by environment variables.

Supports TWO naming conventions for LangSmith (both work):
  LANGSMITH_API_KEY      ← your convention  (preferred)
  LANGCHAIN_API_KEY      ← LangChain standard (also accepted as alias)

Supports TWO naming conventions for RAG paths:
  KNOWLEDGE_PATH         ← your convention  → maps to LOCAL_FILES_PATH
  RAG_STORE_PATH         ← your convention  → maps to INDEX_DIR
  EMBEDDING_MODEL        ← your convention  → maps to EMBEDDING_MODEL_LOCAL
"""
import os
from typing import List, Optional

from pydantic_settings import BaseSettings


def _first(*values):
    """Return the first non-None, non-empty value."""
    for v in values:
        if v:
            return v
    return None


class Settings(BaseSettings):

    # ─── App ──────────────────────────────────────────────────────────────────
    APP_NAME: str = "Copilot Analyst"
    APP_VERSION: str = "2.0.0"
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"
    CORS_ORIGINS: List[str] = ["http://localhost:3000", "http://localhost:5173"]

    # ─── File Source ──────────────────────────────────────────────────────────
    FILE_SOURCE: str = "local"               # "local" | "s3" | "polaris"
    MAX_FILE_SIZE_MB: int = 500

    # Path to knowledge/data files.
    # Accepts:  KNOWLEDGE_PATH  (your convention)
    #        or LOCAL_FILES_PATH (original name)
    KNOWLEDGE_PATH: Optional[str] = None
    LOCAL_FILES_PATH: str = "./sample-data"

    @property
    def files_path(self) -> str:
        return self.KNOWLEDGE_PATH or self.LOCAL_FILES_PATH

    # ─── AWS S3 ───────────────────────────────────────────────────────────────
    AWS_ACCESS_KEY_ID: Optional[str] = None
    AWS_SECRET_ACCESS_KEY: Optional[str] = None
    AWS_REGION: str = "us-east-1"
    S3_BUCKET: Optional[str] = None
    S3_PREFIX: str = ""

    # ─── LLM Providers ────────────────────────────────────────────────────────
    LLM_PROVIDER: str = "anthropic"          # "openai" | "anthropic" | "gemini"

    OPENAI_API_KEY: Optional[str] = None
    OPENAI_MODEL: str = "gpt-4o"

    ANTHROPIC_API_KEY: Optional[str] = None
    ANTHROPIC_MODEL: str = "claude-sonnet-4-20250514"

    GEMINI_API_KEY: Optional[str] = None
    GEMINI_MODEL: str = "gemini-1.5-pro"

    # ─── Embeddings ───────────────────────────────────────────────────────────
    EMBEDDING_PROVIDER: str = "local"        # "local" | "openai"

    # Accepts:  EMBEDDING_MODEL        (your convention)
    #        or EMBEDDING_MODEL_LOCAL  (original name)
    EMBEDDING_MODEL: Optional[str] = None
    EMBEDDING_MODEL_LOCAL: str = "all-MiniLM-L6-v2"

    @property
    def embedding_model_name(self) -> str:
        return self.EMBEDDING_MODEL or self.EMBEDDING_MODEL_LOCAL

    EMBEDDING_MODEL_OPENAI: str = "text-embedding-3-small"
    EMBEDDING_DIMENSION: int = 384

    # ─── RAG Pipeline ─────────────────────────────────────────────────────────
    RAG_ENABLED: bool = True
    CHUNK_SIZE: int = 800
    CHUNK_OVERLAP: int = 150
    CHUNK_STRATEGY: str = "recursive"        # "fixed" | "recursive" | "semantic"
    TOP_K_RETRIEVAL: int = 8
    TOP_K_RERANK: int = 4
    RETRIEVAL_MODE: str = "hybrid"           # "semantic" | "bm25" | "hybrid"
    HYBRID_ALPHA: float = 0.6

    RERANKER_ENABLED: bool = False
    RERANKER_PROVIDER: str = "cross-encoder" # "cross-encoder" | "cohere"
    RERANKER_MODEL: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    COHERE_API_KEY: Optional[str] = None

    # Vector index persistence path.
    # Accepts:  RAG_STORE_PATH  (your convention)
    #        or INDEX_DIR       (original name)
    RAG_STORE_PATH: Optional[str] = None
    INDEX_DIR: str = "./index"

    @property
    def index_dir(self) -> str:
        return self.RAG_STORE_PATH or self.INDEX_DIR

    INDEX_PERSIST: bool = True
    QUERY_EXPANSION_ENABLED: bool = True
    HYDE_ENABLED: bool = False
    MAX_CONTEXT_TOKENS: int = 6000

    # ─── LangSmith Observability ──────────────────────────────────────────────
    # Accepts BOTH naming conventions — whichever is set wins.
    #
    #   Your convention     LangChain standard
    #   ─────────────────   ──────────────────
    #   LANGSMITH_TRACING   LANGCHAIN_TRACING_V2
    #   LANGSMITH_API_KEY   LANGCHAIN_API_KEY
    #   LANGSMITH_PROJECT   LANGCHAIN_PROJECT
    #   LANGSMITH_ENDPOINT  LANGCHAIN_ENDPOINT

    LANGSMITH_TRACING: bool = False
    LANGCHAIN_TRACING_V2: bool = False

    LANGSMITH_API_KEY: Optional[str] = None
    LANGCHAIN_API_KEY: Optional[str] = None

    LANGSMITH_PROJECT: str = "copilot-analyst"
    LANGCHAIN_PROJECT: str = "copilot-analyst"

    LANGSMITH_ENDPOINT: str = "https://api.smith.langchain.com"
    LANGCHAIN_ENDPOINT: str = "https://api.smith.langchain.com"

    # Resolved properties (prefer LANGSMITH_* if set)
    @property
    def tracing_enabled(self) -> bool:
        return self.LANGSMITH_TRACING or self.LANGCHAIN_TRACING_V2

    @property
    def langsmith_api_key(self) -> Optional[str]:
        return self.LANGSMITH_API_KEY or self.LANGCHAIN_API_KEY

    @property
    def langsmith_project(self) -> str:
        if self.LANGSMITH_PROJECT != "copilot-analyst":
            return self.LANGSMITH_PROJECT
        return self.LANGCHAIN_PROJECT

    @property
    def langsmith_endpoint(self) -> str:
        return self.LANGSMITH_ENDPOINT or self.LANGCHAIN_ENDPOINT

    # ─── Snowflake Polaris ────────────────────────────────────────────────────
    POLARIS_ENABLED: bool = False
    POLARIS_URI: Optional[str] = None
    POLARIS_CREDENTIAL: Optional[str] = None
    POLARIS_WAREHOUSE: Optional[str] = None
    POLARIS_NAMESPACE: Optional[str] = None
    POLARIS_CATALOG_NAME: str = "polaris"

    # ─── Performance ──────────────────────────────────────────────────────────
    MAX_WORKERS: int = 4
    REQUEST_TIMEOUT_SECONDS: int = 120
    STREAMING_ENABLED: bool = True
    PROCESSING_MODE: str = "async"
    BATCH_EMBED_SIZE: int = 64

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = True
        # Allow extra env vars (e.g. OS-level vars) without crashing
        extra = "ignore"


settings = Settings()
