import pytest

from llm.providers.gemini_provider import GeminiProvider


class FakeModels:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    async def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


class FakeClient:
    def __init__(self, response=None, error=None):
        self.models = FakeModels(response=response, error=error)
        self.closed = False

    async def aclose(self):
        self.closed = True


class FakeResponse:
    text = "  Gemini response  "


@pytest.mark.asyncio
async def test_gemini_provider_uses_configured_single_model():
    client = FakeClient(response=FakeResponse())
    provider = GeminiProvider(api_key="test-key", client=client)

    result = await provider.generate("hello", task="conversation")

    assert result == "Gemini response"
    assert len(client.models.calls) == 1
    assert client.models.calls[0]["model"] == provider.model_name
    assert client.models.calls[0]["contents"] == "hello"


@pytest.mark.asyncio
async def test_gemini_provider_propagates_failure_without_fallback():
    client = FakeClient(error=RuntimeError("Gemini unavailable"))
    provider = GeminiProvider(api_key="test-key", client=client)

    with pytest.raises(RuntimeError, match="Gemini unavailable"):
        await provider.generate("hello", task="facial_analysis")

    # Exactly one Gemini request: no provider or model fallback is attempted.
    assert len(client.models.calls) == 1


@pytest.mark.asyncio
async def test_gemini_provider_rejects_empty_response():
    class EmptyResponse:
        text = "  "

    provider = GeminiProvider(api_key="test-key", client=FakeClient(response=EmptyResponse()))

    with pytest.raises(RuntimeError, match="empty response"):
        await provider.generate("hello")


def test_gemini_provider_requires_api_key_without_injected_client():
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        GeminiProvider(api_key="")


@pytest.mark.asyncio
async def test_gemini_provider_closes_injected_async_client():
    client = FakeClient()
    provider = GeminiProvider(api_key="test-key", client=client)

    await provider.aclose()

    assert client.closed is True


@pytest.mark.asyncio
async def test_gemini_provider_closes_both_owned_sdk_clients(monkeypatch):
    class OwnedAsyncClient:
        def __init__(self):
            self.models = FakeModels(response=FakeResponse())
            self.closed = False

        async def aclose(self):
            self.closed = True

    class OwnedSyncClient:
        def __init__(self, api_key):
            self.api_key = api_key
            self.aio = OwnedAsyncClient()
            self.closed = False

        def close(self):
            self.closed = True

    created = {}

    def fake_client_factory(api_key):
        created["client"] = OwnedSyncClient(api_key)
        return created["client"]

    monkeypatch.setattr("llm.providers.gemini_provider.genai.Client", fake_client_factory)
    provider = GeminiProvider(api_key="test-key")

    await provider.aclose()

    assert created["client"].aio.closed is True
    assert created["client"].closed is True

def test_legacy_provider_names_are_rejected_by_health_scoring():
    from llm.scoring_engine import ScoringEngine

    engine = ScoringEngine()
    engine.success("gemini")
    assert engine.get_score("gemini") == 101

    with pytest.raises(ValueError, match="Gemini only"):
        engine.get_score("openai")


def test_cost_manager_is_gemini_only(monkeypatch):
    from llm import cost_manager
    from llm.cost_manager import CostManager

    monkeypatch.setattr(cost_manager, "REDIS_URL", "")
    manager = CostManager()

    assert manager.get_daily_spend("gemini") == 0.0
    with pytest.raises(ValueError, match="Gemini only"):
        manager.record_usage("openrouter", 0.01)

