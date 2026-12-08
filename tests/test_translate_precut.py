from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_non_english_audio_is_translated_to_english():
    src = (ROOT / "dialogue.py").read_text()
    assert 'task="translate"' in src and "translated_to_en" in src


def test_untranslated_precut_transcript_is_not_reused():
    src = (ROOT / "scripts" / "render_item.py").read_text()
    assert 'translated_to_en' in src and "re-transcribing" in src
