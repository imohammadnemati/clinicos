"""
Google Gemini adapter.

The application depends on this provider through the internal BaseLLMProvider
interface. No other provider is configured or used as a fallback.
"""
import logging
from typing import Optional

from google import genai
from google.genai import types

from .base_provider import BaseLLMProvider
from config import GEMINI_API_KEY, GEMINI_MODEL, GEMINI_MAX_TOKENS, GEMINI_TEMPERATURE

logger = logging.getLogger(__name__)


class GeminiProvider(BaseLLMProvider):
    """Single-provider Gemini adapter with an async SDK client."""

    def __init__(self, api_key: Optional[str] = None, client=None):
        self.api_key = (api_key if api_key is not None else GEMINI_API_KEY).strip()
        if client is None and not self.api_key:
            raise RuntimeError("GEMINI_API_KEY is required; AI generation is disabled.")
        self.client = client or genai.Client(api_key=self.api_key).aio
        self.model_name = GEMINI_MODEL
        self.default_max_tokens = GEMINI_MAX_TOKENS

    async def generate(self, prompt: str, task: str = "conversation", **kwargs) -> str:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("Gemini prompt must be a non-empty string.")

        # Task remains part of the internal abstraction. All tasks use the
        # configured Gemini model; task never selects another provider.
        temperature = kwargs.get("temperature", GEMINI_TEMPERATURE)
        max_tokens = kwargs.get("max_tokens", self.default_max_tokens)
        response = await self.client.models.generate_content(
            model=self.model_name,
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=temperature,
                max_output_tokens=max_tokens,
            ),
        )
        text = getattr(response, "text", None)
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError(f"Gemini returned an empty response for task={task}.")
        return text.strip()

    async def health_check(self) -> bool:
        try:
            await self.generate("Reply with OK.", task="health_check", max_tokens=8)
            return True
        except Exception:
            logger.exception("Gemini health check failed")
            return False

    async def aclose(self) -> None:
        close = getattr(self.client, "aclose", None)
        if close:
            await close()
