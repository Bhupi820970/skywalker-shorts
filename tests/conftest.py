import pytest


@pytest.fixture(autouse=True)
def _no_llm_backup(monkeypatch):
    """Tests never hit the real OpenRouter/Groq backup (keys may exist in the box env)."""
    monkeypatch.setenv("SKY_BACKUP_OFF", "1")


@pytest.fixture(autouse=True)
def _fresh_llm_backup_state():
    """Run-wide backup skip state (_busy_until, _gone) must not leak between tests."""
    import sys
    lb = sys.modules.get("llm_backup")
    if lb is not None:
        lb._busy_until = 0.0
        lb._gone.clear()
        lb._cool.clear()
    yield
