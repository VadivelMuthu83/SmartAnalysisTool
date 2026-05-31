"""
LLM provider abstraction.
Supports Anthropic Claude, OpenAI (v2.x API), Google Gemini.
Falls back to MockProvider when no API key is set.
"""
import asyncio
import logging
from abc import ABC, abstractmethod
from typing import AsyncGenerator, Dict, List, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)


class LLMMessage:
    def __init__(self, role: str, content: str):
        self.role    = role      # "user" | "assistant" | "system"
        self.content = content


class LLMProvider(ABC):
    @abstractmethod
    async def chat(self, messages: List[LLMMessage],
                   system: Optional[str] = None) -> str: ...

    @abstractmethod
    async def stream_chat(self, messages: List[LLMMessage],
                          system: Optional[str] = None) -> AsyncGenerator[str, None]: ...


# ─── Anthropic ────────────────────────────────────────────────────────────────

class AnthropicProvider(LLMProvider):
    def __init__(self):
        import anthropic
        self.client = anthropic.AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)
        self.model  = settings.ANTHROPIC_MODEL

    def _msgs(self, messages: List[LLMMessage]) -> List[Dict]:
        out = []
        for m in messages:
            role = "assistant" if m.role == "assistant" else "user"
            out.append({"role": role, "content": m.content})
        return out

    async def chat(self, messages: List[LLMMessage],
                   system: Optional[str] = None) -> str:
        kw = {"model": self.model, "max_tokens": 4096,
              "messages": self._msgs(messages)}
        if system:
            kw["system"] = system
        resp = await self.client.messages.create(**kw)
        return resp.content[0].text

    async def stream_chat(self, messages: List[LLMMessage],
                          system: Optional[str] = None) -> AsyncGenerator[str, None]:
        kw = {"model": self.model, "max_tokens": 4096,
              "messages": self._msgs(messages)}
        if system:
            kw["system"] = system
        async with self.client.messages.stream(**kw) as stream:
            async for text in stream.text_stream:
                yield text


# ─── OpenAI (v2.x API) ────────────────────────────────────────────────────────

class OpenAIProvider(LLMProvider):
    def __init__(self):
        # openai v2.x uses openai.AsyncOpenAI — same import, updated internally
        from openai import AsyncOpenAI
        self.client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)
        self.model  = settings.OPENAI_MODEL

    def _msgs(self, messages: List[LLMMessage],
               system: Optional[str]) -> List[Dict]:
        out = []
        if system:
            out.append({"role": "system", "content": system})
        for m in messages:
            out.append({"role": m.role, "content": m.content})
        return out

    async def chat(self, messages: List[LLMMessage],
                   system: Optional[str] = None) -> str:
        resp = await self.client.chat.completions.create(
            model=self.model,
            messages=self._msgs(messages, system),
            max_tokens=4096,
        )
        return resp.choices[0].message.content

    async def stream_chat(self, messages: List[LLMMessage],
                          system: Optional[str] = None) -> AsyncGenerator[str, None]:
        stream = await self.client.chat.completions.create(
            model=self.model,
            messages=self._msgs(messages, system),
            max_tokens=4096,
            stream=True,
        )
        async for chunk in stream:
            delta = chunk.choices[0].delta.content
            if delta:
                yield delta


# ─── Gemini ───────────────────────────────────────────────────────────────────

class GeminiProvider(LLMProvider):
    def __init__(self):
        import google.generativeai as genai
        genai.configure(api_key=settings.GEMINI_API_KEY)
        self._genai     = genai
        self.model_name = settings.GEMINI_MODEL

    def _contents(self, messages: List[LLMMessage],
                  system: Optional[str]) -> List[Dict]:
        out = []
        if system:
            out.append({"role": "user",  "parts": [{"text": f"[System]: {system}"}]})
            out.append({"role": "model", "parts": [{"text": "Understood."}]})
        for m in messages:
            role = "model" if m.role == "assistant" else "user"
            out.append({"role": role, "parts": [{"text": m.content}]})
        return out

    async def chat(self, messages: List[LLMMessage],
                   system: Optional[str] = None) -> str:
        model = self._genai.GenerativeModel(self.model_name)
        resp  = await asyncio.to_thread(
            model.generate_content, self._contents(messages, system)
        )
        return resp.text

    async def stream_chat(self, messages: List[LLMMessage],
                          system: Optional[str] = None) -> AsyncGenerator[str, None]:
        model    = self._genai.GenerativeModel(self.model_name)
        contents = self._contents(messages, system)
        stream   = await asyncio.to_thread(
            model.generate_content, contents, stream=True
        )
        for chunk in stream:
            if chunk.text:
                yield chunk.text


# ─── Mock (no key) ────────────────────────────────────────────────────────────

class MockProvider(LLMProvider):
    async def chat(self, messages: List[LLMMessage],
                   system: Optional[str] = None) -> str:
        return (
            "**Demo mode** — no LLM API key configured.\n\n"
            "Set one of these in `.env`:\n"
            "- `ANTHROPIC_API_KEY` with `LLM_PROVIDER=anthropic`\n"
            "- `OPENAI_API_KEY` with `LLM_PROVIDER=openai`\n"
            "- `GEMINI_API_KEY` with `LLM_PROVIDER=gemini`\n\n"
            "| File | Status |\n|------|--------|\n| sample-data/ | indexed |\n"
        )

    async def stream_chat(self, messages: List[LLMMessage],
                          system: Optional[str] = None) -> AsyncGenerator[str, None]:
        for word in (await self.chat(messages, system)).split(" "):
            yield word + " "
            await asyncio.sleep(0.02)


# ─── Factory ──────────────────────────────────────────────────────────────────

def get_llm_provider(provider: Optional[str] = None) -> LLMProvider:
    name = (provider or settings.LLM_PROVIDER).lower()
    try:
        if name == "anthropic":
            if not settings.ANTHROPIC_API_KEY:
                logger.warning("ANTHROPIC_API_KEY not set — using mock")
                return MockProvider()
            return AnthropicProvider()
        elif name == "openai":
            if not settings.OPENAI_API_KEY:
                logger.warning("OPENAI_API_KEY not set — using mock")
                return MockProvider()
            return OpenAIProvider()
        elif name == "gemini":
            if not settings.GEMINI_API_KEY:
                logger.warning("GEMINI_API_KEY not set — using mock")
                return MockProvider()
            return GeminiProvider()
        else:
            logger.warning(f"Unknown LLM_PROVIDER '{name}' — using mock")
            return MockProvider()
    except Exception as e:
        logger.error(f"LLM provider '{name}' init failed: {e} — using mock")
        return MockProvider()
