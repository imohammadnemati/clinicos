"""Domain-facing AI service backed exclusively by Google Gemini."""
import logging
from llm.providers.base_provider import BaseLLMProvider
from llm.providers.gemini_provider import GeminiProvider
logger=logging.getLogger(__name__)

class GeminiAIService:
    """Stable application interface; no provider routing, scoring, or fallback."""
    def __init__(self,api_key=None,provider:BaseLLMProvider=None):
        self._provider=provider if provider is not None else (GeminiProvider(api_key=api_key) if api_key else None)
    async def generate(self,prompt:str,task:str="conversation",**kwargs)->str:
        if self._provider is None:
            raise RuntimeError("GEMINI_API_KEY is not configured; AI generation is unavailable.")
        logger.debug("Generating AI response via Gemini for task=%s",task)
        return await self._provider.generate(prompt,task=task,**kwargs)
    async def aclose(self)->None:
        close=getattr(self._provider,"aclose",None)
        if close is not None: await close()
