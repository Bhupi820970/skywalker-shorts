import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def test_404_model_stays_gone_after_busy_retry(monkeypatch):
    monkeypatch.delenv("SKY_BACKUP_OFF", raising=False)
    for pre in ("OPENROUTER_API_KEY", "GROQ_API_KEY"):
        for suf in ("", "_2", "_3", "_4"):
            monkeypatch.delenv(pre + suf, raising=False)
    lb = importlib.reload(importlib.import_module("llm_backup"))
    monkeypatch.setenv("GROQ_API_KEY", "x")
    monkeypatch.setenv("SKY_BACKUP_RETRY_WAIT", "0")
    calls = []

    def post(url, key, body, timeout):
        calls.append(body["model"])
        return ("http", 404)
    monkeypatch.setattr(lb, "_post", post)
    assert lb.generate_json("hi", purpose="t") is None
    n = len(calls)
    assert n == len(lb.GROQ_MODELS)           # each dead model asked once, not again after the busy retry
    assert lb.generate_json("hi", purpose="t") is None
    assert len(calls) == n                     # run-wide busy skip: no more calls


def test_busy_skip_expires(monkeypatch):
    monkeypatch.delenv("SKY_BACKUP_OFF", raising=False)
    for pre in ("OPENROUTER_API_KEY", "GROQ_API_KEY"):
        for suf in ("", "_2", "_3", "_4"):
            monkeypatch.delenv(pre + suf, raising=False)
    lb = importlib.reload(importlib.import_module("llm_backup"))
    monkeypatch.setenv("GROQ_API_KEY", "x")
    monkeypatch.setenv("SKY_BACKUP_RETRY_WAIT", "0")
    monkeypatch.setattr(lb, "_post", lambda *a: ("http", 429))
    assert lb.generate_json("hi", purpose="t") is None
    assert lb._busy_until > 0
    lb._busy_until = 0
    monkeypatch.setattr(lb, "_post", lambda *a: ("ok", '{"a": 1}'))
    assert lb.generate_json("hi", purpose="t") == {"a": 1}


def test_stab_parallel_uses_cores():
    assert "os.cpu_count()" in (ROOT / "pipeline.py").read_text()
