"""1st edit-ready gate (BiBi t194u): a clip enters the Skywalker pool only if the edit can use it.

A Skywalker edit needs, per title:
  * a TALK clip  - English, one speech stretch >= 10 s (word gaps <= 6 s) with >= 20 clear words (act 1)
  * an ACTION clip - >= 12 s with nobody talking, so the act 2 montage gets >= 7 s of clean footage
A clip that is neither is junk and is never uploaded. Runs on the box (faster-whisper); where whisper is
missing the gate returns 'unknown' and the render-time checks still apply.
"""
from __future__ import annotations
import subprocess
from pathlib import Path

ACTION_MIN_QUIET_S = 12.0
_MODEL = None


def best_talk(words, gap=6.0, min_prob=0.35):
    ws = [w for w in (words or []) if float(w.get("prob", 1)) >= min_prob
          and sum(c.isascii() for c in str(w.get("word", ""))) >= 0.9 * max(1, len(str(w.get("word", ""))))]
    best, i = (0.0, 0), 0
    for j in range(1, len(ws) + 1):
        if j == len(ws) or ws[j]["start"] - ws[j - 1]["end"] > gap:
            span, n = ws[j - 1]["end"] - ws[i]["start"], j - i
            best = max(best, (round(span, 1), n))
            i = j
    return best


def quiet_seconds(data, pad=0.3):
    dur = float((data or {}).get("duration") or 0)
    iv = sorted((max(0.0, float(w["start"]) - pad), float(w["end"]) + pad) for w in (data or {}).get("words") or [])
    covered, cur = 0.0, None
    for a, b in iv:
        if cur and a <= cur[1]:
            cur[1] = max(cur[1], b)
        else:
            if cur:
                covered += min(cur[1], dur) - cur[0]
            cur = [a, b]
    if cur:
        covered += max(0.0, min(cur[1], dur) - cur[0])
    return max(0.0, dur - covered)


def clip_kind(data):
    """('talk'|'action', None) for a useful clip, else (None, reason)."""
    lang = str((data or {}).get("language") or "").lower()
    words = (data or {}).get("words") or []
    if lang and not lang.startswith("en") and len(words) >= 12:
        return None, f"non-English audio ({lang})"
    span, n = best_talk(words)
    if span >= 10.0 and n >= 20:
        return "talk", None
    q = quiet_seconds(data)
    if q >= ACTION_MIN_QUIET_S:
        return "action", None
    return None, f"no conversation (best {span:.0f}s / {n} words) and only {q:.0f}s clean action"


def transcribe(p: Path, max_s: int = 180) -> dict | None:
    global _MODEL
    try:
        import numpy as np
        from faster_whisper import WhisperModel
    except Exception:
        return None
    if _MODEL is None:
        _MODEL = WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=4)
    pcm = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(p), "-t", str(max_s), "-ac", "1", "-ar", "16000",
                          "-f", "s16le", "-"], capture_output=True, timeout=600).stdout
    audio = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
    segs, info = _MODEL.transcribe(audio, beam_size=5, word_timestamps=True, vad_filter=True)
    words = [{"start": round(w.start, 3), "end": round(w.end, 3), "word": w.word, "prob": round(w.probability, 3)}
             for s in segs for w in (s.words or [])]
    return {"language": info.language, "duration": round(len(audio) / 16000.0, 2), "words": words}


def check(p: Path) -> tuple[str, str | None]:
    """('talk'|'action'|'unknown', None) to keep, or ('', reason) to reject."""
    try:
        data = transcribe(p)
    except Exception as e:
        return "unknown", None if "faster_whisper" in str(e) else None
    if data is None:
        return "unknown", None
    kind, why = clip_kind(data)
    return (kind, None) if kind else ("", why)
