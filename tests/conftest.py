import pytest


@pytest.fixture(autouse=True)
def _no_llm_backup(monkeypatch):
    """Tests never hit the real OpenRouter/Groq backup (keys may exist in the box env)."""
    monkeypatch.setenv("SKY_BACKUP_OFF", "1")
