"""
Agent Orchestrator v2: Plan → QueryTransform → RAGRetrieve → Synthesize
Now wired to:
  - RAGPipeline  (chunking, hybrid search, reranking)
  - LangSmith    (full trace per invocation)
  - Multi-LLM    (Anthropic, OpenAI, Gemini)
"""
import asyncio
import json
import logging
import re
import time
import uuid
from typing import AsyncGenerator, Dict, List, Optional

from app.core.config import settings
from app.core.models import Message, StreamChunk
from app.observability.langsmith_tracer import tracer
from app.observability.metrics import RAGMetrics
from app.rag.pipeline import RAGContext, RAGPipeline
from app.services.llm_provider import LLMMessage, get_llm_provider

logger = logging.getLogger(__name__)

ANALYST_SYSTEM = """You are Copilot Analyst — a world-class data analyst AI.

You receive:
1. A list of indexed files and their schemas
2. Retrieved data context (real chunks from the files)
3. The user's question

Your response rules:
- Start with a 1-2 sentence executive summary
- Use Markdown tables for any tabular comparison
- Use bullet points for lists of findings
- Include specific numbers and metrics from the data
- Always state which files were referenced
- Indicate confidence level when making inferences
- If data is insufficient, say so clearly

When you have a clear structured result, output a JSON block:
```json
{
  "type": "table",
  "title": "descriptive title",
  "columns": ["col1", "col2"],
  "rows": [["val1", "val2"]],
  "files_used": ["file.csv"],
  "confidence": 0.92
}
```

Be precise, professional, and data-driven."""

PLANNER_SYSTEM = """You are a data analysis query planner.
Given the user question and available files, output ONLY valid JSON:
{
  "steps": ["list of analysis steps"],
  "relevant_files": ["most relevant file names"],
  "search_queries": ["2-4 specific retrieval queries"],
  "analysis_type": "summary|comparison|trend|anomaly|lookup|general",
  "complexity": "simple|medium|complex"
}
No markdown, no explanation — only the JSON object."""


class AgentOrchestrator:
    def __init__(self, rag_pipeline: RAGPipeline):
        self._rag = rag_pipeline

    async def stream_response(
        self,
        user_message: str,
        history: List[Message],
        llm_provider: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> AsyncGenerator[StreamChunk, None]:
        sid = session_id or str(uuid.uuid4())
        provider_name = llm_provider or settings.LLM_PROVIDER
        llm = get_llm_provider(provider_name)

        metrics = RAGMetrics(session_id=sid, query=user_message, llm_provider=provider_name)

        metrics.run_id = tracer.start_run(
            name="copilot_analyst_chat",
            run_type="chain",
            inputs={"query": user_message, "session_id": sid},
            tags=[provider_name, settings.RETRIEVAL_MODE],
            metadata={"session_id": sid},
        )

        # Step 1: Plan
        yield StreamChunk(type="status", content="Analyzing your question...")
        metrics.begin_step("plan")
        plan = await self._plan(user_message, llm)
        logger.info(f"Plan: {plan}")
        metrics.end_step(analysis_type=plan.get("analysis_type", "general"))

        # Step 2: Retrieve
        queries = plan.get("search_queries", [user_message])
        yield StreamChunk(
            type="status",
            content=f"Retrieving context ({len(queries)} queries, {settings.RETRIEVAL_MODE} mode)..."
        )
        metrics.begin_step("retrieve")

        all_contexts = []
        for q in queries:
            ctx = await self._rag.retrieve(q, top_k=settings.TOP_K_RETRIEVAL)
            all_contexts.append(ctx)

        merged_context = self._merge_contexts(all_contexts)
        metrics.end_step()
        metrics.log_retrieval_step(
            queries=queries,
            chunks_retrieved=len(merged_context.chunks),
            files_used=merged_context.files_used,
            retrieval_mode=settings.RETRIEVAL_MODE,
            retrieval_ms=sum(c.retrieval_ms for c in all_contexts),
        )

        yield StreamChunk(
            type="status",
            content=f"Synthesizing answer from {len(merged_context.files_used)} file(s)..."
        )

        file_summary = self._build_file_summary()

        # Step 3: Synthesize
        metrics.begin_step("synthesize")
        messages = self._build_messages(user_message, history, merged_context, file_summary)
        full_response = ""
        llm_start = time.time()

        async for token in llm.stream_chat(messages, system=ANALYST_SYSTEM):
            full_response += token
            yield StreamChunk(type="text", content=token)

        llm_ms = int((time.time() - llm_start) * 1000)
        metrics.end_step(llm_ms=llm_ms)
        metrics.log_llm_step(
            prompt_preview=messages[-1].content[:300] if messages else "",
            output_preview=full_response[:300],
            tokens_estimate=len(full_response) // 4,
            llm_ms=llm_ms,
        )

        # Step 4: Extract structured results
        structured = self._extract_structured(full_response, merged_context.files_used)
        if structured:
            metrics.structured_results = 1
            yield StreamChunk(type="structured", data=structured)

        # Step 5: Done
        run_id = metrics.log_to_langsmith(full_response)
        total_ms = sum(
            (s.duration_ms for s in metrics.steps), 0
        )
        yield StreamChunk(
            type="done",
            data={
                "files_analyzed": merged_context.files_used,
                "chunks_retrieved": len(merged_context.chunks),
                "queries_used": merged_context.queries_used,
                "retrieval_mode": settings.RETRIEVAL_MODE,
                "duration_ms": total_ms,
                "langsmith_run_id": run_id,
            }
        )

    async def _plan(self, query: str, llm) -> Dict:
        file_context = self._build_file_summary()
        prompt = f"Available files:\n{file_context}\n\nUser question: {query}"
        try:
            resp = await llm.chat(
                [LLMMessage(role="user", content=prompt)],
                system=PLANNER_SYSTEM,
            )
            clean = re.sub(r"```json|```", "", resp).strip()
            return json.loads(clean)
        except Exception as e:
            logger.warning(f"Planner failed ({e}); using default")
            return {
                "steps": ["retrieve", "synthesize"],
                "search_queries": [query],
                "analysis_type": "general",
                "complexity": "medium",
            }

    def _merge_contexts(self, contexts: List[RAGContext]) -> RAGContext:
        from app.rag.pipeline import RAGContext as RC
        seen_ids = set()
        merged_chunks = []
        all_files = set()
        all_queries = []

        for ctx in contexts:
            all_files.update(ctx.files_used)
            all_queries.extend(ctx.queries_used)
            for r in ctx.chunks:
                cid = r.chunk.id
                if cid not in seen_ids:
                    seen_ids.add(cid)
                    merged_chunks.append(r)

        merged_chunks.sort(key=lambda r: r.score, reverse=True)
        merged_chunks = merged_chunks[:settings.TOP_K_RERANK]

        ctx_text = "\n\n---\n\n".join(
            f"[FILE: {r.chunk.file_name}]\n{r.chunk.text}"
            for r in merged_chunks
        )
        return RC(
            text=ctx_text or "No relevant context found.",
            chunks=merged_chunks,
            files_used=list(all_files),
            queries_used=list(dict.fromkeys(all_queries)),
            retrieval_ms=sum(c.retrieval_ms for c in contexts),
        )

    def _build_file_summary(self) -> str:
        summaries = self._rag.get_file_summaries()
        if not summaries:
            return "No files indexed yet."
        lines = []
        for s in summaries:
            line = f"- {s['name']} ({s.get('file_type','?')})"
            if s.get("row_count"):
                line += f" | {s['row_count']} rows"
            if s.get("columns"):
                line += f" | cols: {', '.join(str(c) for c in s['columns'][:6])}"
            lines.append(line)
        return "\n".join(lines)

    def _build_messages(self, user_message, history, context, file_summary):
        messages = []
        for msg in history[-6:]:
            messages.append(LLMMessage(role=msg.role, content=msg.content))
        user_turn = (
            f"## Available Files\n{file_summary}\n\n"
            f"## Retrieved Context\n{context.text}\n\n"
            f"## Question\n{user_message}"
        )
        messages.append(LLMMessage(role="user", content=user_turn))
        return messages

    def _extract_structured(self, response_text, files_used):
        pattern = r"```json\s*([\s\S]*?)```"
        matches = re.findall(pattern, response_text)
        if not matches:
            return None
        try:
            data = json.loads(matches[-1])
            if not data.get("files_used"):
                data["files_used"] = files_used
            return data
        except Exception:
            return None
