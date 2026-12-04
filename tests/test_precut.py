"""1st pre-cut: speech-ordered bundle + reused box transcript (BiBi Dec 4, t128u)."""
import json, os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = (ROOT / "scripts" / "render_item.py").read_text()


def _ns(tmp_path, probe):
    block = SRC[SRC.index("PRECUT_BASE = ("):SRC.index("def download_scene_bundle(")]
    class S:
        @staticmethod
        def _probe_duration(p):
            return probe
    ns = {"json": json, "os": os, "Path": Path, "sourcing": S, "item": {}}
    exec(block, ns)
    return ns


U = "https://github.com/x/y/releases/download/sources/"


def test_order_talk_first_then_action(tmp_path):
    ns = _ns(tmp_path, 0)
    ns["_SPEECH"].update({"a.mp4": {"ok": True, "words": [], "speech_s": 120},
                          "b.mp4": {"ok": True, "words": [], "speech_s": 3},
                          "c.mp4": {"ok": True, "words": [], "speech_s": 60}})
    out = ns["_precut_order"]([U + "c.mp4", U + "b.mp4", U + "x.mp4", U + "a.mp4"])
    assert [u.rsplit("/", 1)[-1] for u in out] == ["a.mp4", "b.mp4", "x.mp4", "c.mp4"]


def test_unknown_clips_keep_order(tmp_path):
    ns = _ns(tmp_path, 0)
    ns["_SPEECH"].update({"x.mp4": None, "y.mp4": None})
    assert ns["_precut_order"]([U + "x.mp4", U + "y.mp4"]) == [U + "x.mp4", U + "y.mp4"]


def test_transcript_offsets_and_cap(tmp_path):
    ns = _ns(tmp_path, 15.0)   # bundle trimmed to 15 s
    w = lambda s, e, t: {"start": s, "end": e, "word": t, "prob": 1}
    ns["_SPEECH"].update({
        "a.mp4": {"ok": True, "model": "small", "language": "en", "words": [w(1, 2, "hi"), w(9.9, 10.5, "cut")],
                  "segments": [{"start": 1, "end": 2, "text": "hi"}]},
        "b.mp4": {"ok": True, "model": "small", "language": "en", "words": [w(1, 2, "yo"), w(6, 7, "late")],
                  "segments": [{"start": 1, "end": 2, "text": "yo"}]}})
    ns["BUNDLE_PARTS"][:] = [("a.mp4", 10.0), ("b.mp4", 10.0)]
    src = tmp_path / "src.mp4"
    ns["_build_precut_transcript"](src)
    t = ns["PRECUT_TRANSCRIPT"]
    assert [(x["word"], x["start"]) for x in t["words"]] == [("hi", 1.0), ("yo", 11.0)]
    assert t["source"] == str(src.resolve()) and t["model"] == "small" and len(t["segments"]) == 2


def test_missing_scan_means_no_reuse(tmp_path):
    ns = _ns(tmp_path, 20.0)
    ns["_SPEECH"].update({"a.mp4": {"ok": True, "model": "small", "words": []}, "b.mp4": None})
    ns["BUNDLE_PARTS"][:] = [("a.mp4", 10.0), ("b.mp4", 10.0)]
    ns["_build_precut_transcript"](tmp_path / "s.mp4")
    assert ns["PRECUT_TRANSCRIPT"] == {}


def test_reuse_wired_before_pipeline():
    assert 'precut transcript reused' in SRC and 'not env.get("SKY_WHISPER_LANG")' in SRC
    assert "urls = _precut_order(urls)" in SRC and "_build_precut_transcript(src)" in SRC
