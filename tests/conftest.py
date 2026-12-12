import anthropic
import pytest


@pytest.fixture(autouse=True)
def block_real_api_client(monkeypatch):
    """Tests must never call the API: creating a real client fails immediately."""

    def forbidden(*args, **kwargs):
        raise RuntimeError("tests must not create a real Anthropic client; pass a mock")

    monkeypatch.setattr(anthropic, "Anthropic", forbidden)
    monkeypatch.setattr(anthropic, "AsyncAnthropic", forbidden)
