import anthropic
import pytest
from google import genai


@pytest.fixture(autouse=True)
def block_real_api_clients(monkeypatch):
    """Tests must never call an API: creating a real client fails immediately."""

    def forbidden(*args, **kwargs):
        raise RuntimeError("tests must not create a real API client; pass a mock")

    monkeypatch.setattr(anthropic, "Anthropic", forbidden)
    monkeypatch.setattr(anthropic, "AsyncAnthropic", forbidden)
    monkeypatch.setattr(genai, "Client", forbidden)
