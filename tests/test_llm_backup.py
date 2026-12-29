import json

import llm_backup


def test_off_switch_and_no_keys(monkeypatch):
    monkeypatch.setenv("SKY_BACKUP_OFF", "1")
    assert not llm_backup.available()
    assert llm_backup.generate_json("x") is None


def test_parse_json_variants():
    assert llm_backup._parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert llm_backup._parse_json('<think>hmm</think>{"a": 2}') == {"a": 2}
    assert llm_backup._parse_json('Sure: [1, 2]') == [1, 2]
    assert llm_backup._parse_json("nope") is None


def test_video_input_skipped(monkeypatch, tmp_path):
    monkeypatch.setenv("SKY_BACKUP_OFF", "0")
    monkeypatch.setenv("GROQ_API_KEY", "k")
    v = tmp_path / "a.mp4"; v.write_bytes(b"x")
    assert llm_backup.generate_json("x", [str(v)]) is None


def test_text_prefers_groq_then_falls_through(monkeypatch):
    monkeypatch.setenv("SKY_BACKUP_OFF", "0")
    for k in ("OPENROUTER_API_KEY", "OPENROUTER_API_KEY_2", "OPENROUTER_API_KEY_3", "GROQ_API_KEY_2", "GROQ_API_KEY_3"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("OPENROUTER_API_KEY", "o")
    seen = []

    def fake_post(url, key, body, timeout):
        seen.append(url)
        if "groq" in url:
            return ("http", 429)
        return ("ok", json.dumps({"hook": "ok"}))
    monkeypatch.setattr(llm_backup, "_post", fake_post)
    monkeypatch.setattr(llm_backup, "_http", 0)
    monkeypatch.setattr(llm_backup, "_cool", {})
    monkeypatch.setattr(llm_backup, "_dead", set())
    assert llm_backup.generate_json("x") == {"hook": "ok"}
    assert "groq" in seen[0] and "openrouter" in seen[-1]
