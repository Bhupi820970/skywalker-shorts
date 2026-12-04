"""Free fallback LLM when every Gemini key/model is rate-limited (BiBi Dec 4).

GitHub Models via the workflow's own token (needs `permissions: models: read`).
No extra secret. Images (jpg/png) are sent inline; video parts are skipped.
Never raises; returns parsed JSON / text or None.
"""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

URL = "https://models.github.ai/inference/chat/completions"
MODELS = [m.strip() for m in os.environ.get("SKY_GHM_MODELS", "openai/gpt-4.1-mini,openai/gpt-4.1,openai/gpt-4o-mini").split(",") if m.strip()]
MAX_CALLS = int(os.environ.get("SKY_GHM_MAX_CALLS", "40"))
_calls = 0


def _token() -> str:
    if os.environ.get("SKY_GHM_OFF") == "1":
        return ""
    return os.environ.get("GH_MODELS_TOKEN") or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""


def available() -> bool:
    return bool(_token())


def _content(prompt: str, images: list | None) -> list | str:
    imgs = []
    for p in images or []:
        low = str(p).lower()
        if not p or not Path(p).exists() or not low.endswith((".jpg", ".jpeg", ".png", ".webp")):
            continue
        mime = "image/png" if low.endswith(".png") else "image/webp" if low.endswith(".webp") else "image/jpeg"
        data = base64.b64encode(Path(p).read_bytes()).decode()
        imgs.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}", "detail": "low"}})
    if not imgs:
        return prompt
    return [{"type": "text", "text": prompt}] + imgs[:10]


def _chat(messages: list, *, json_mode: bool, temperature: float, timeout: float, purpose: str) -> str | None:
    global _calls
    tok = _token()
    if not tok or _calls >= MAX_CALLS:
        return None
    _calls += 1
    for model in MODELS:
        body = {"model": model, "messages": messages, "temperature": temperature}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        req = urllib.request.Request(URL, data=json.dumps(body).encode(), method="POST", headers={
            "Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode())
            txt = (((d.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            if txt:
                print(f"  ghmodels[{purpose}]: ok via {model} in {time.time() - t0:.1f}s")
                return txt
        except urllib.error.HTTPError as e:
            print(f"  ghmodels[{purpose}]: {model} HTTP {e.code}; next model")
            if e.code in (401, 403) and model == MODELS[0]:
                continue
        except Exception as e:
            print(f"  ghmodels[{purpose}]: {model} {type(e).__name__}; next model")
    return None


def generate_json(prompt: str, images: list | None = None, *, purpose: str = "",
                  temperature: float = 0.6, timeout: float = 90.0):
    msgs = [{"role": "system", "content": "Reply with valid JSON only."},
            {"role": "user", "content": _content(prompt, images)}]
    txt = _chat(msgs, json_mode=True, temperature=temperature, timeout=timeout, purpose=purpose)
    if not txt:
        return None
    if txt.startswith("```"):
        txt = txt.strip("`").split("\n", 1)[-1].rsplit("```", 1)[0]
    try:
        return json.loads(txt)
    except Exception:
        print(f"  ghmodels[{purpose}]: bad JSON")
        return None


def generate_text(prompt: str, *, purpose: str = "", timeout: float = 90.0) -> str | None:
    return _chat([{"role": "user", "content": prompt}], json_mode=False, temperature=0.7,
                 timeout=timeout, purpose=purpose)
