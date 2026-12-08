from pathlib import Path
import dialogue

ROOT = Path(__file__).resolve().parents[1]


def test_foreign_speech_is_rejected_not_translated(monkeypatch):
    monkeypatch.delenv("SKY_WHISPER_LANG", raising=False)
    w = [{"word": "x"}] * 30
    assert dialogue.is_foreign_speech({"language": "ja", "words": w})
    assert not dialogue.is_foreign_speech({"language": "en", "words": w})
    assert not dialogue.is_foreign_speech({"language": "ja", "words": w[:3]})  # action clip, almost no speech
    assert 'task="translate"' not in (ROOT / "dialogue.py").read_text()


def test_pipeline_and_fetch_reject_non_english_audio():
    assert "non-English audio" in (ROOT / "pipeline.py").read_text()
    src = (ROOT / "scripts" / "clip_fetch.py").read_text()
    assert "foreign_audio(part)" in src and "english dub" in src
    assert '"non-english audio"' in (ROOT / "scripts" / "render_item.py").read_text()
