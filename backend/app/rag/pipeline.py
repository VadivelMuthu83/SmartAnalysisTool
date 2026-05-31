"""
RAG Pipeline v2
================
Orchestrates: Parse → Chunk → Embed → Index → QueryTransform → Retrieve → Rerank → Context

Now distinguishes TWO types of content in KNOWLEDGE_PATH:
  1. CDH Data Files   (CSV/JSON/XLSX/Parquet) → CDHFileParser → aggregated + tagged
  2. Knowledge Articles (PDF/DOCX/MD/HTML/TXT) → KnowledgeArticleParser → section-chunked

Both are indexed into the same VectorStore but with different metadata tags,
enabling filtered retrieval ("only KB articles" vs "only IH data").
"""
import asyncio
import logging
import time
from typing import AsyncGenerator, Dict, List, Optional, Set

from app.core.config import settings
from app.parsers.file_parser import FileParser, ParsedFile
from app.rag.chunker import Chunk, get_chunker
from app.rag.query_transformer import QueryTransformer
from app.rag.reranker import get_reranker
from app.rag.vector_store import SearchResult, VectorStore
from app.services.file_source import FileInfo, get_file_source

logger = logging.getLogger(__name__)

# Document extensions → use KnowledgeArticleParser
DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".doc", ".html", ".htm", ".md", ".txt"}

# Data extensions → use CDHFileParser (or base FileParser)
DATA_EXTENSIONS = {".csv", ".tsv", ".xlsx", ".xls", ".parquet", ".json", ".jsonl", ".zip"}


class RAGContext:
    def __init__(self, text: str, chunks: List[SearchResult],
                 files_used: List[str], queries_used: List[str], retrieval_ms: int):
        self.text = text
        self.chunks = chunks
        self.files_used = files_used
        self.queries_used = queries_used
        self.retrieval_ms = retrieval_ms

    def to_dict(self) -> Dict:
        return {
            "files_used":      self.files_used,
            "chunk_count":     len(self.chunks),
            "queries_used":    self.queries_used,
            "retrieval_ms":    self.retrieval_ms,
        }


class RAGPipeline:
    def __init__(self):
        self._vector_store    = VectorStore()
        self._parser          = FileParser(            # replaced by CDHFileParser in main.py
            chunk_size=settings.CHUNK_SIZE,
            chunk_overlap=settings.CHUNK_OVERLAP,
        )
        self._kb_parser       = None                   # set lazily
        self._chunker         = get_chunker(settings.CHUNK_STRATEGY)
        self._reranker        = get_reranker()
        self._query_transformer: Optional[QueryTransformer] = None
        self._parsed_files:   List[ParsedFile] = []
        self._ready           = False

    # ── Initialisation ────────────────────────────────────────────────────────

    async def initialize(self, llm_callable=None):
        self._query_transformer = QueryTransformer(llm_callable)
        await self._vector_store.initialize()

        # Lazy-load KnowledgeArticleParser
        try:
            from app.cdh.knowledge_articles import KnowledgeArticleParser
            self._kb_parser = KnowledgeArticleParser(
                chunk_size=settings.CHUNK_SIZE,
                chunk_overlap=settings.CHUNK_OVERLAP,
            )
            logger.info("KnowledgeArticleParser ready")
        except Exception as e:
            logger.warning(f"KnowledgeArticleParser unavailable: {e}")

        if self._vector_store.chunk_count > 0:
            logger.info(f"RAG restored from disk: {self._vector_store.chunk_count} chunks")
            self._ready = True

    # ── Indexing ──────────────────────────────────────────────────────────────

    async def index_all(self) -> Dict:
        t0 = time.time()
        source = get_file_source()
        file_list: List[FileInfo] = source.list_files()
        logger.info(f"Indexing {len(file_list)} files from {settings.files_path} …")

        self._parsed_files = []
        all_chunks: List[Chunk] = []
        max_bytes = settings.MAX_FILE_SIZE_MB * 1024 * 1024

        sem = asyncio.Semaphore(settings.MAX_WORKERS)

        async def process(fi: FileInfo):
            async with sem:
                await self._index_file(source, fi, all_chunks, max_bytes)

        await asyncio.gather(
            *[process(fi) for fi in file_list if self._can_parse(fi.name)],
            return_exceptions=True,
        )

        await self._vector_store.build(all_chunks)
        self._ready = True

        elapsed = int((time.time() - t0) * 1000)
        stats = {
            "files_parsed":  len(self._parsed_files),
            "total_chunks":  len(all_chunks),
            "index_time_ms": elapsed,
            "files_path":    settings.files_path,
            "index_dir":     settings.index_dir,
            "embed_model":   settings.embedding_model_name,
        }
        logger.info(f"Indexing complete: {stats}")
        return stats

    def _can_parse(self, filename: str) -> bool:
        from pathlib import Path
        ext = Path(filename).suffix.lower()
        return ext in DATA_EXTENSIONS or ext in DOCUMENT_EXTENSIONS

    async def _index_file(self, source, fi: FileInfo, all_chunks: List[Chunk], max_bytes: int):
        from pathlib import Path
        ext = Path(fi.name).suffix.lower()

        if fi.size > max_bytes:
            logger.warning(f"Skipping large file ({fi.size}B): {fi.name}")
            return

        try:
            content = await asyncio.to_thread(source.read_file, fi.path)

            if ext in DOCUMENT_EXTENSIONS and self._kb_parser is not None:
                # ── Knowledge article path ──────────────────────────────────
                chunk_dicts = await asyncio.to_thread(
                    self._kb_parser.parse, content, fi.name
                )
                for i, cd in enumerate(chunk_dicts):
                    all_chunks.append(Chunk(
                        text=cd["text"],
                        chunk_index=i,
                        start_char=0,
                        end_char=len(cd["text"]),
                        file_name=fi.name,
                        file_type=cd["metadata"].get("article_type", "document"),
                        metadata=cd["metadata"],
                    ))
                # Create a synthetic ParsedFile for the files panel
                self._parsed_files.append(ParsedFile(
                    name=fi.name,
                    file_type=cd["metadata"].get("article_type", "document") if chunk_dicts else "document",
                    text_chunks=[cd["text"] for cd in chunk_dicts],
                    summary=f"KB Article | {len(chunk_dicts)} chunks",
                ))
                logger.info(f"KB article indexed: {fi.name} → {len(chunk_dicts)} chunks")

            else:
                # ── Data file path (CDHFileParser / base FileParser) ─────────
                parsed_list = await asyncio.to_thread(
                    self._parser.parse_bytes, content, fi.name
                )
                for pf in parsed_list:
                    self._parsed_files.append(pf)
                    for j, text_chunk in enumerate(pf.text_chunks):
                        meta = {"row_count": pf.row_count, "columns": pf.columns,
                                "summary": pf.summary, "is_kb_article": False}
                        # Carry CDH metadata if CDHFileParser attached it
                        if hasattr(pf, "cdh_metadata"):
                            meta.update(pf.cdh_metadata)
                        sub_chunks = self._chunker.chunk(
                            text=text_chunk,
                            file_name=pf.name,
                            file_type=pf.file_type,
                            metadata=meta,
                        )
                        all_chunks.extend(sub_chunks)

        except Exception as e:
            logger.error(f"Error indexing {fi.name}: {e}", exc_info=True)

    # ── Retrieval ─────────────────────────────────────────────────────────────

    async def retrieve(
        self,
        query: str,
        top_k: Optional[int] = None,
        filter_files: Optional[List[str]] = None,
        kb_only: bool = False,          # True = only knowledge articles
        data_only: bool = False,         # True = only data files
    ) -> RAGContext:
        t0 = time.time()
        k  = top_k or settings.TOP_K_RETRIEVAL

        if not self._ready or self._vector_store.chunk_count == 0:
            return RAGContext(
                text="No files indexed yet. Add files to KNOWLEDGE_PATH and restart.",
                chunks=[], files_used=[], queries_used=[query], retrieval_ms=0,
            )

        # Query expansion
        queries = await self._query_transformer.expand(query, n=3)

        # HyDE
        hyde_doc = await self._query_transformer.hyde(query)
        if hyde_doc:
            queries = [hyde_doc] + queries

        # Search
        all_results: List[SearchResult] = []
        for q in queries:
            results = await self._vector_store.search(q, top_k=k)
            all_results.extend(results)

        # Deduplicate
        seen: Set[str] = set()
        unique: List[SearchResult] = []
        for r in all_results:
            cid = r.chunk.id
            if cid not in seen:
                seen.add(cid)
                unique.append(r)

        # Optional type filter
        if kb_only:
            unique = [r for r in unique if r.chunk.metadata.get("is_kb_article", False)]
        elif data_only:
            unique = [r for r in unique if not r.chunk.metadata.get("is_kb_article", False)]

        if filter_files:
            unique = [r for r in unique if r.chunk.file_name in filter_files]

        # Rerank
        final = await self._reranker.rerank(query, unique, top_k=settings.TOP_K_RERANK)

        # Format context
        context_text = self._format_context(final)
        files_used = list({r.chunk.file_name for r in final})

        retrieval_ms = int((time.time() - t0) * 1000)
        return RAGContext(
            text=context_text,
            chunks=final,
            files_used=files_used,
            queries_used=queries,
            retrieval_ms=retrieval_ms,
        )

    def _format_context(self, results: List[SearchResult]) -> str:
        if not results:
            return "No relevant context found."
        parts = []
        total = 0
        for i, r in enumerate(results):
            is_kb = r.chunk.metadata.get("is_kb_article", False)
            art_type = r.chunk.metadata.get("article_type", r.chunk.file_type)
            section  = r.chunk.metadata.get("section", "")
            header = (
                f"[SOURCE {i+1}]"
                f" {'KB Article' if is_kb else 'Data'}"
                f" | Type: {art_type}"
                f" | File: {r.chunk.file_name}"
                + (f" | Section: {section}" if section else "")
                + f" | Score: {r.score:.3f}"
            )
            block = f"{header}\n{r.chunk.text}"
            if total + len(block) > settings.MAX_CONTEXT_TOKENS:
                remaining = settings.MAX_CONTEXT_TOKENS - total
                if remaining > 200:
                    parts.append(block[:remaining] + "\n…[truncated]")
                break
            parts.append(block)
            total += len(block)
        return "\n\n---\n\n".join(parts)

    # ── Accessors ─────────────────────────────────────────────────────────────

    def get_file_summaries(self) -> List[Dict]:
        return [pf.to_dict() for pf in self._parsed_files]

    @property
    def chunk_count(self) -> int:
        return self._vector_store.chunk_count

    @property
    def is_ready(self) -> bool:
        return self._ready
