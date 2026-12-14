import asyncio
import pytest
from llm.ai_service import GeminiAIService

class FakeProvider:
    def __init__(self): self.calls=[]
    async def generate(self,prompt,**kwargs):
        self.calls.append((prompt,kwargs))
        return "gemini response"
    async def aclose(self): self.closed=True

@pytest.mark.asyncio
async def test_ai_service_delegates_to_single_gemini_provider():
    provider=FakeProvider()
    service=GeminiAIService(provider=provider)
    result=await service.generate("hello",task="facts_extraction")
    assert result=="gemini response"
    assert len(provider.calls)==1
    assert provider.calls[0][1]["task"]=="facts_extraction"

@pytest.mark.asyncio
async def test_ai_service_fails_closed_without_gemini_key():
    service=GeminiAIService(api_key="")
    with pytest.raises(RuntimeError,match="GEMINI_API_KEY"):
        await service.generate("hello")

@pytest.mark.asyncio
async def test_ai_service_does_not_fallback_after_provider_failure():
    class BrokenProvider:
        async def generate(self,prompt,**kwargs): raise RuntimeError("Gemini unavailable")
    service=GeminiAIService(provider=BrokenProvider())
    with pytest.raises(RuntimeError,match="Gemini unavailable"):
        await service.generate("hello")


@pytest.mark.asyncio
async def test_ai_service_times_out_slow_gemini_requests():
    class SlowProvider:
        async def generate(self, prompt, **kwargs):
            await asyncio.sleep(0.1)
            return "too late"

    service = GeminiAIService(provider=SlowProvider(), request_timeout_seconds=0.01)
    with pytest.raises(asyncio.TimeoutError):
        await service.generate("hello")
