import numpy as np
import gemini
import overlay_guard as og


def test_quota_storm_marks_dry_and_skips(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMINI_API_KEY_1", "x")
    monkeypatch.setenv("GEMINI_CALL_MAX_HTTP", "3")
    state = {}
    monkeypatch.setattr(gemini, "_budget", lambda: dict(state))
    monkeypatch.setattr(gemini, "_save_budget", lambda b: state.update(b))
    monkeypatch.setattr(gemini, "available", lambda: True)
    monkeypatch.setattr(gemini, "_attempt_order", lambda b: [("GEMINI_API_KEY_1", "x", "m1")])
    monkeypatch.setattr(gemini, "_log", lambda *a, **k: None)
    monkeypatch.setattr(gemini.time, "sleep", lambda s: None)
    calls = []
    monkeypatch.setattr(gemini, "_post", lambda *a: calls.append(1) or ("http", 429, b"quota"))
    assert gemini._gemini_json("p", purpose="scenes") is None
    assert state.get("dry_until", 0) > gemini.time.time()
    n = len(calls)
    assert gemini._gemini_json("p", purpose="scenes") is None
    assert len(calls) == n  # skipped straight away


def test_faded_corner_logo_is_caught():
    rng = np.random.default_rng(1)
    frames = []
    for i in range(6):
        f = rng.integers(0, 255, (270, 480, 3)).astype(np.float32)
        f = np.repeat(np.repeat(f[::30, ::30], 30, 0), 30, 1)[:270, :480]  # moving blocky picture
        f[10:40, 450:466] = f[10:40, 450:466] * 0.5 + 60  # semi-transparent box
        f[10:40, 450] = f[10:40, 465] = 255
        f[10, 450:466] = f[39, 450:466] = 255
        frames.append(f.astype(np.uint8))
    assert og.assess_frames(frames) == "logo/watermark"
