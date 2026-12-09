"""9 Dec 2026: a stream-copy trim rewrote a clip video-first; concat demuxer joins by track index,
so the next (audio-first) clip lost its picture -> merged bundle 'source 306s' for a 210 s bundle."""
import subprocess
from pathlib import Path

import pytest

import sourcing


def _mk(path: Path, seconds: float, audio_first: bool) -> None:
    maps = ["-map", "0:a:0", "-map", "1:v:0"] if audio_first else ["-map", "1:v:0", "-map", "0:a:0"]
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error",
         "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={seconds}",
         "-f", "lavfi", "-i", f"testsrc=size=1280x720:rate=24:duration={seconds}",
         *maps, "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
         "-video_track_timescale", "90000", str(path)],
        check=True,
    )


def _durs(path: Path) -> dict:
    o = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "csv=p=0", str(path)],
        text=True)
    out = {}
    for line in o.splitlines():
        t, d = line.split(",")[:2]
        out[t] = float(d)
    return out


def _concat(parts, dest: Path) -> None:
    lst = dest.with_suffix(".txt")
    lst.write_text("".join(f"file '{p}'\n" for p in parts))
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-c", "copy", str(dest)], check=True)


def test_trim_keeps_audio_first(tmp_path):
    a = tmp_path / "a.mp4"
    _mk(a, 30, audio_first=True)
    assert sourcing.stream_order(a)[:2] == ["audio", "video"]
    assert sourcing.trim_source_length(a, 15.0)
    assert sourcing.stream_order(a)[:2] == ["audio", "video"]


def test_audio_first_fixes_video_first_clip(tmp_path):
    b = tmp_path / "b.mp4"
    _mk(b, 20, audio_first=False)
    assert sourcing.stream_order(b)[:2] == ["video", "audio"]
    assert sourcing.audio_first(b)
    assert sourcing.stream_order(b)[:2] == ["audio", "video"]


def test_trimmed_lead_plus_second_clip_keeps_both_pictures(tmp_path):
    a = tmp_path / "lead.mp4"
    b = tmp_path / "second.mp4"
    _mk(a, 30, audio_first=True)
    _mk(b, 20, audio_first=True)
    sourcing.trim_source_length(a, 15.0)
    sourcing.audio_first(a)
    sourcing.audio_first(b)
    m = tmp_path / "merged.mp4"
    _concat([a, b], m)
    d = _durs(m)
    assert d["video"] == pytest.approx(35.0, abs=0.3)
    assert d["audio"] == pytest.approx(35.0, abs=0.3)
    err = subprocess.run(["ffmpeg", "-v", "error", "-i", str(m), "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    assert err.strip() == ""
