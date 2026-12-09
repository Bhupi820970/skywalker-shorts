"""Backup LLMs when every Gemini key/model fails (BiBi Dec 4, 2026).

Order: OpenRouter free models (text + images), then Groq (text only, very fast).
Keys come only from env (GitHub Secrets): OPENROUTER_API_KEY[_2], GROQ_API_KEY[_2].
Video inputs are not supported here (caller keeps Gemini/heuristics for those).
Never raises; returns parsed JSON / text or None. Never logs a key.
"""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

OR_URL = "https://openrouter.ai/api/v1/chat/completions"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
OR_MODELS = [m for m in os.environ.get("SKY_OR_MODELS", "google/gemma-4-31b-it:free,nvidia/nemotron-3.5-super-vl:free,google/gemma-4-26b-a4b-it:free,nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free").split(",") if m]
GROQ_VISION_MODELS = [m for m in os.environ.get("SKY_GROQ_VISION_MODELS", "meta-llama/llama-4-scout-17b-16e-instruct,meta-llama/llama-4-maverick-17b-128e-instruct").split(",") if m]
GROQ_MODELS = [m for m in os.environ.get("SKY_GROQ_MODELS", "openai/gpt-oss-120b,qwen/qwen3.8-27b,openai/gpt-oss-20b").split(",") if m]
MAX_HTTP = int(os.environ.get("SKY_BACKUP_MAX_HTTP", "60"))
_http = 0
_dead: set[str] = set()   # (provider|slot) auth-failed this process
_cool: dict[str, float] = {}
_gone: set[str] = set()    # tag|model that answered 404 (model not served): never retried this run
_busy_until = 0.0          # every backup model was busy (429) twice in a row: skip backup calls until then
BUSY_S = float(os.environ.get("SKY_BACKUP_BUSY_S", "300"))


def _keys(prefix: str) -> list[tuple[str, str]]:
    out = []
    for name in (prefix, prefix + "_2", prefix + "_3", prefix + "_4"):
        v = (os.environ.get(name) or "").strip()
        if v:
            out.append((name, v))
    return out


def available() -> bool:
    if os.environ.get("SKY_BACKUP_OFF") == "1":
        return False
    return bool(_keys("OPENROUTER_API_KEY") or _keys("GROQ_API_KEY"))


def _image_parts(images) -> list[dict]:
    parts = []
    for p in images or []:
        low = str(p).lower()
        if not p or not Path(p).exists() or not low.endswith((".jpg", ".jpeg", ".png", ".webp")):
            continue
        mime = "image/png" if low.endswith(".png") else "image/webp" if low.endswith(".webp") else "image/jpeg"
        parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(Path(p).read_bytes()).decode()}"}})
    return parts[:8]


def _post(url: str, key: str, body: dict, timeout: float):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "skywalker-shorts/1.0 (+https://github.com/Bhupi820970/skywalker-shorts)",
        "HTTP-Referer": "https://github.com/Bhupi820970/skywalker-shorts", "X-Title": "skywalker-shorts"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
        d = json.loads(raw)
        txt = (((d.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        return ("ok", txt) if txt else ("err", "empty answer")
    except urllib.error.HTTPError as e:
        return ("http", e.code)
    except Exception as e:
        return ("err", type(e).__name__)


def _chat(prompt: str, images, *, json_mode: bool, temperature: float, timeout: float, purpose: str) -> str | None:
    global _http
    if not available():
        return None
    imgs = _image_parts(images)
    want_img = bool(images) and bool(imgs)
    orp = [("openrouter", OR_URL, n, k, m, True) for n, k in _keys("OPENROUTER_API_KEY") for m in OR_MODELS]
    grp = [("groq", GROQ_URL, n, k, m, False) for n, k in _keys("GROQ_API_KEY") for m in GROQ_MODELS]
    # Text: Groq first (sub-second). Images: Groq vision (fast, max 5 images) then OpenRouter vision.
    grv = [("groq", GROQ_URL, n, k, m, True) for n, k in _keys("GROQ_API_KEY") for m in GROQ_VISION_MODELS] \
        if len(imgs) <= 5 else []
    plans = (grv + orp) if want_img else grp + orp
    sysmsg = "Reply with one valid JSON object or array only, no prose." if json_mode else "Answer briefly."
    content = ([{"type": "text", "text": prompt}] + imgs) if want_img else prompt
    for prov, url, name, key, model, _vision in plans:
        tag = f"{prov}|{name}"
        if tag in _dead or f"{tag}|{model}" in _gone or _cool.get(f"{tag}|{model}", 0) > time.time() \
                or _http >= MAX_HTTP:
            continue
        body = {"model": model, "temperature": temperature,
                "messages": [{"role": "system", "content": sysmsg}, {"role": "user", "content": content}]}
        if json_mode and prov == "groq":
            body["response_format"] = {"type": "json_object"}
        _http += 1
        t0 = time.time()
        kind, val = _post(url, key, body, timeout)
        slot = name.replace("_API_KEY", "").lower()
        if kind == "ok":
            print(f"  backup[{purpose}]: ok via {slot}/{model} in {time.time() - t0:.1f}s")
            return val
        if kind == "http" and val in (401, 403):
            _dead.add(tag)
            print(f"  backup[{purpose}]: {slot} HTTP {val} (auth); skipping key")
            continue
        if kind == "http" and val in (429, 503, 502):
            _cool[f"{tag}|{model}"] = time.time() + 60
        elif kind == "http" and val == 404:  # model not served: don't ask it again this run (survives the busy retry)
            _gone.add(f"{tag}|{model}")
        print(f"  backup[{purpose}]: {slot}/{model} {'HTTP ' + str(val) if kind == 'http' else val}; next")
    return None


def _parse_json(txt: str):
    t = txt.strip()
    if "</think>" in t:
        t = t.split("</think>", 1)[1].strip()
    if t.startswith("```"):
        t = t.strip("`").split("\n", 1)[-1].rsplit("```", 1)[0]
    try:
        return json.loads(t)
    except Exception:
        pass
    for o, c in (("{", "}"), ("[", "]")):
        i, j = t.find(o), t.rfind(c)
        if i != -1 and j > i:
            try:
                return json.loads(t[i:j + 1])
            except Exception:
                continue
    return None


def generate_json(prompt: str, images=None, *, purpose: str = "", temperature: float = 0.6, timeout: float = 90.0):
    vids = [p for p in (images or []) if str(p).lower().endswith((".mp4", ".mov", ".webm", ".mkv"))]
    if vids:
        # Backup models cannot watch video: send the frame sheet(s) instead (BiBi Dec 5, 2026: never stall on QC).
        images = [p for p in images if p not in vids]
        if not _image_parts(images):
            print(f"  backup[{purpose}]: video-only input and no frames; skipped")
            return None
        prompt += ("\n\nNOTE: you cannot play the video or hear audio. You get a contact sheet of frames from it; "
                   "judge everything visible from the frames and the subtitle text above, and score audio criteria "
                   "neutrally (7) unless the text shows a problem.")
        print(f"  backup[{purpose}]: video dropped, judging from frame sheet")
    global _busy_until
    if time.time() < _busy_until:
        # speed (BIBI Dec 9): all backup models were just busy; don't spend 25 s + dozens of calls per step again
        print(f"  backup[{purpose}]: all backup models busy a moment ago; skipped for {_busy_until - time.time():.0f}s more")
        return None
    for _ in range(2):
        txt = _chat(prompt, images, json_mode=True, temperature=temperature, timeout=timeout, purpose=purpose)
        if not txt:
            # every backup model busy (free-tier 429): wait once and try again before giving up
            time.sleep(int(os.environ.get("SKY_BACKUP_RETRY_WAIT", "25")))
            _cool.clear()
            txt = _chat(prompt, images, json_mode=True, temperature=temperature, timeout=timeout, purpose=purpose)
        if not txt:
            _busy_until = time.time() + BUSY_S
            return None
        out = _parse_json(txt)
        if out is not None:
            return out
        print(f"  backup[{purpose}]: answer was not JSON; retrying once")
    return None


def generate_text(prompt: str, *, purpose: str = "", timeout: float = 90.0) -> str | None:
    return _chat(prompt, None, json_mode=False, temperature=0.7, timeout=timeout, purpose=purpose)
