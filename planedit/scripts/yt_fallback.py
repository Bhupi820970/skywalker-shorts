"""YouTube scene-clip fallback for planedit when Telegram vault/bots cannot deliver media.

Flow:
  1. Check the repo's `sources` GitHub release for an already-vetted clip matching the plan
     (either the plan's exact opaque asset `pe_<hash>_h264.mp4` or an existing `<slug>_scene*_h264.mp4`).
  2. If not on the release yet, try a quick direct yt-dlp fetch (clean >=720p/1080p scene clip,
     45s-900s, skipping trailers/teasers/fan-edits/shorts) and vet frames with source_qc.
  3. If the runner hits a bot wall, queue an encrypted request in `planedit/data/yt_requests.enc`
     (encrypted with BOX_YT_KEY so no titles appear in git). The box downloader service fulfills
     pending requests using yt-dlp and uploads `pe_<hash>_h264.mp4` to the `sources` release.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
REQ_FILE = ROOT / "data" / "yt_requests.enc"
GH_REPO = os.environ.get("SKY_GH_REPO") or os.environ.get("GITHUB_REPOSITORY") or "Bhupi820970/skywalker-shorts"

BAD_TITLE_RE = re.compile(
    r"\b(trailer|teaser|promo|tv[ _-]?spot|review|explained|reaction|breakdown|ending explained|"
    r"behind the scenes|bloopers|interview|podcast|gameplay|walkthrough|fan[ _-]?edit|amv|gmvs?|"
    r"shorts?|status|whatsapp|tiktok|reels?|hindi|dubbed|tamil|telugu|urdu|farsi|persian|arabic)\b",
    re.I,
)
SCENE_ASSET_RX = re.compile(r"^([a-z0-9]+)_scene(\d+)_h264\.mp4$")
MIN_DUR = 45.0
MAX_DUR = 960.0


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())


def _scene_hint(plan: dict) -> str:
    for sc in (plan.get("scenes") or []):
        if not isinstance(sc, dict):
            continue
        for k in ("dialogue_start_text", "description", "scene", "label"):
            v = str(sc.get(k) or "").strip()
            if v:
                words = [w for w in re.findall(r"[A-Za-z0-9']+", v) if len(w) > 2][:6]
                if words:
                    return " ".join(words)
    return ""


def asset_name_for_plan(plan: dict) -> str:
    """Opaque deterministic asset filename for the `sources` release (no title leaked)."""
    key = "|".join([
        _norm(plan.get("title") or ""),
        str(plan.get("year") or ""),
        _norm(_scene_hint(plan))[:48],
    ])
    h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
    return f"pe_{h}_h264.mp4"


def build_queries(plan: dict) -> list[str]:
    title = str(plan.get("title") or "").strip()
    yr = str(plan.get("year") or "").strip()
    hint = _scene_hint(plan)
    out = []
    if title and hint:
        out.append(f"{title} {hint} scene 1080p")
    if title and yr:
        out.append(f"{title} {yr} official scene clip 1080p")
    if title:
        out.append(f"{title} best scene official clip 1080p")
    return out


# ---------------- encrypted request queue (BOX_YT_KEY) ----------------

def _box_key(key_path: str | None = None) -> bytes | None:
    raw = os.environ.get("BOX_YT_KEY", "").strip()
    if not raw and key_path and os.path.exists(key_path):
        raw = open(key_path, "r", encoding="utf-8").read().strip()
    if not raw:
        default_p = "/workspace/.keys/sky_yt.key"
        if os.path.exists(default_p):
            raw = open(default_p, "r", encoding="utf-8").read().strip()
    if not raw:
        return None
    try:
        k = base64.b64decode(raw)
        return k if len(k) == 32 else hashlib.sha256(k).digest()
    except Exception:
        return hashlib.sha256(raw.encode("utf-8")).digest()


def _enc(obj: dict, key: bytes) -> bytes:
    from nacl.secret import SecretBox
    return base64.b64encode(SecretBox(key).encrypt(json.dumps(obj, ensure_ascii=False).encode("utf-8")))


def _dec(blob: bytes, key: bytes) -> dict:
    from nacl.secret import SecretBox
    return json.loads(SecretBox(key).decrypt(base64.b64decode(blob)).decode("utf-8"))


def load_requests(req_path: Path | str = REQ_FILE, key_path: str | None = None) -> dict:
    p = Path(req_path)
    key = _box_key(key_path)
    if not key or not p.exists():
        return {"items": {}}
    try:
        d = _dec(p.read_bytes(), key)
        return d if isinstance(d, dict) and isinstance(d.get("items"), dict) else {"items": {}}
    except Exception:
        return {"items": {}}


def save_requests(data: dict, req_path: Path | str = REQ_FILE, key_path: str | None = None) -> bool:
    key = _box_key(key_path)
    if not key:
        return False
    p = Path(req_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(_enc(data, key))
    return True


def queue_request(plan: dict, req_path: Path | str = REQ_FILE) -> bool:
    """Record a pending YouTube scene-clip request for the box downloader (encrypted)."""
    asset = asset_name_for_plan(plan)
    data = load_requests(req_path)
    items = data.setdefault("items", {})
    prev = items.get(asset) or {}
    if prev.get("status") == "done":
        return True
    items[asset] = {
        "asset": asset,
        "title": str(plan.get("title") or "").strip(),
        "year": str(plan.get("year") or "").strip(),
        "queries": build_queries(plan),
        "status": "pending",
        "tries": int(prev.get("tries") or 0),
        "updated_at": int(time.time()),
    }
    # keep at most 120 recent items
    if len(items) > 120:
        keep = sorted(items.items(), key=lambda kv: int((kv[1] or {}).get("updated_at") or 0))[-120:]
        data["items"] = dict(keep)
    return save_requests(data, req_path)


# ---------------- GitHub `sources` release lookup & download ----------------

def _gh_token() -> str:
    return (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()


def list_release_assets(repo: str = GH_REPO) -> dict[str, str]:
    """Return {asset_name: browser_download_url} for the `sources` release."""
    tok = _gh_token()
    url = f"https://api.github.com/repos/{repo}/releases/tags/sources"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "skywalker-planedit"})
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            rel = json.loads(r.read().decode("utf-8", "replace"))
        return {a["name"]: a.get("browser_download_url") or "" for a in (rel.get("assets") or []) if a.get("name")}
    except Exception:
        pass
    try:
        r = subprocess.run(
            ["gh", "release", "view", "sources", "-R", repo, "--json", "assets"],
            capture_output=True, text=True, timeout=25,
        )
        if r.returncode == 0 and r.stdout.strip():
            rel = json.loads(r.stdout)
            return {a["name"]: a.get("url") or "" for a in (rel.get("assets") or []) if a.get("name")}
    except Exception:
        pass
    return {}


def find_existing_asset(plan: dict, assets: dict[str, str] | None = None) -> tuple[str | None, str | None]:
    """Find exact plan asset or an existing matching `<slug>_scene*_h264.mp4` on `sources` release."""
    assets = list_release_assets() if assets is None else assets
    if not assets:
        return None, None
    exact = asset_name_for_plan(plan)
    if exact in assets:
        return exact, assets[exact]
    pslug = _slug(plan.get("title") or "")
    if len(pslug) < 4:
        return None, None
    matches = []
    for name, dl_url in assets.items():
        m = SCENE_ASSET_RX.match(name)
        if not m:
            continue
        aslug = m.group(1)
        if aslug == pslug or (len(pslug) >= 6 and (aslug.startswith(pslug) or pslug.startswith(aslug))):
            matches.append((int(m.group(2)), name, dl_url))
    if matches:
        matches.sort()
        _, name, dl_url = matches[0]
        return name, dl_url
    return None, None


def download_release_asset(asset_name: str, dl_url: str | None, out_path: str, repo: str = GH_REPO) -> bool:
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    if dl_url:
        try:
            req = urllib.request.Request(dl_url, headers={"User-Agent": "skywalker-planedit"})
            tok = _gh_token()
            if tok:
                req.add_header("Authorization", f"Bearer {tok}")
            with urllib.request.urlopen(req, timeout=180) as r, open(out_path, "wb") as fh:
                while True:
                    chunk = r.read(1 << 18)
                    if not chunk:
                        break
                    fh.write(chunk)
            if os.path.exists(out_path) and os.path.getsize(out_path) > 500_000:
                return True
        except Exception:
            pass
    try:
        r = subprocess.run(
            ["gh", "release", "download", "sources", "-R", repo, "-p", asset_name, "-O", out_path, "--clobber"],
            capture_output=True, text=True, timeout=180,
        )
        return r.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 500_000
    except Exception:
        return False


# ---------------- yt-dlp clean scene download + QC ----------------

def _ytdlp_bin() -> str:
    for p in ("/home/box/.local/bin/yt-dlp", "yt-dlp"):
        if os.path.exists(p) or p == "yt-dlp":
            return p
    return "yt-dlp"


def _extra_ytdlp_args() -> list[str]:
    args: list[str] = []
    js_rt = os.environ.get("SKY_YTDLP_JS_RUNTIME", "").strip()
    if not js_rt and os.path.exists("/home/box/.deno/bin/deno"):
        js_rt = "deno:/home/box/.deno/bin/deno"
    if js_rt:
        args += ["--js-runtimes", js_rt, "--remote-components", "ejs:github"]
    br = os.environ.get("SKY_YTDLP_BROWSER", "").strip()
    if not br and os.path.isdir("/home/box/chrome-profile/Fork-2"):
        br = "chrome:/home/box/chrome-profile/Fork-2"
    if br:
        args += ["--cookies-from-browser", br]
    return args


def _vet_clip(path: str, title: str = "") -> bool:
    if not os.path.exists(path) or os.path.getsize(path) < 500_000:
        return False
    try:
        pr = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=width,height,codec_type", "-of", "json", path],
            text=True, timeout=30,
        )
        info = json.loads(pr)
        dur = float((info.get("format") or {}).get("duration") or 0)
        if not (MIN_DUR <= dur <= MAX_DUR):
            return False
        vs = [s for s in (info.get("streams") or []) if s.get("codec_type") == "video"]
        aus = [s for s in (info.get("streams") or []) if s.get("codec_type") == "audio"]
        if not vs or not aus:
            return False
        w, h = int(vs[0].get("width") or 0), int(vs[0].get("height") or 0)
        if not (h >= 700 or w >= 1200) or w < h:   # landscape >=720p/1080p only
            return False
    except Exception:
        return False
    try:
        import source_qc as SQ
        ok, _ = SQ.check_source(path, title)
        if not ok:
            return False
        # Sparse source_qc samples can miss burned-in English lines.
        # Reject a fallback clip when a real Latin subtitle line shows up on 2+ frames.
        if _latin_hardsub_hits(path, SQ) >= 2:
            return False
    except Exception:
        pass
    return True


def _latin_hardsub_hits(path: str, SQ) -> int:
    dur = 0.0
    try:
        dur = float(SQ._duration(path) or 0)
    except Exception:
        return 0
    if dur <= 0:
        return 0
    lang = SQ._langs()
    hits = 0
    tmp = None
    try:
        import tempfile
        tmp = tempfile.mkdtemp(prefix="yt_hs_")
        t = 4.0
        n = 0
        while t < dur - 1 and n < 24:
            fp = os.path.join(tmp, f"f{n}.jpg")
            if SQ._grab(path, t, fp):
                info = SQ.inspect_image(fp, lang)
                if info and SQ._latin_subtitle_line(info.get("text") or ""):
                    hits += 1
                    if hits >= 2:
                        return hits
            t += 8.0
            n += 1
    except Exception:
        return hits
    finally:
        if tmp:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
    return hits


def download_clean_scene(queries: list[str], out_path: str, use_box_auth: bool = False) -> bool:
    """Search YouTube (and Dailymotion fallback) via yt-dlp for one clean landscape scene clip."""
    ytdlp = _ytdlp_bin()
    extra = _extra_ytdlp_args() if use_box_auth else []
    prefixes = ["ytsearch5"] + ([] if use_box_auth else ["dmsearch3"])
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    seen: set[str] = set()
    for q in queries[:3]:
        for pfx in prefixes:
            try:
                r = subprocess.run(
                    [ytdlp, "--flat-playlist", "-J", "--no-warnings", *extra, f"{pfx}:{q}"],
                    capture_output=True, text=True, timeout=60,
                )
                if r.returncode != 0 or not r.stdout.strip():
                    continue
                entries = (json.loads(r.stdout) or {}).get("entries") or []
            except Exception:
                continue
            for e in entries[:5]:
                if not isinstance(e, dict):
                    continue
                u = e.get("webpage_url") or e.get("url") or ""
                if u and not u.startswith("http"):
                    u = f"https://www.youtube.com/watch?v={u}"
                if not u or u in seen:
                    continue
                seen.add(u)
                t = str(e.get("title") or "")
                dur = float(e.get("duration") or 0)
                if BAD_TITLE_RE.search(t):
                    continue
                if dur and not (MIN_DUR <= dur <= MAX_DUR):
                    continue
                if os.path.exists(out_path):
                    os.remove(out_path)
                fmt = "bv*[height>=720][height<=2160]+ba/b[height>=720][height<=2160]"
                cmd = [
                    ytdlp, "--no-playlist", "--no-warnings", "--no-part",
                    "-f", fmt, "-S", "res:1080,vcodec:h264,acodec:m4a",
                    "--merge-output-format", "mp4",
                    "-o", out_path, *extra, u,
                ]
                try:
                    dl = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
                except Exception:
                    continue
                if dl.returncode == 0 and _vet_clip(out_path, t):
                    return True
                if os.path.exists(out_path):
                    os.remove(out_path)
    return False


def resolve_for_plan(plan: dict, out_path: str) -> tuple[bool, str]:
    """Try to resolve a clean scene clip for `plan` when Telegram fetch fails.

    Returns (ok, status) where status is:
      - 'release': downloaded from `sources` release
      - 'direct':  downloaded directly via yt-dlp
      - 'queued':  encrypted request written to data/yt_requests.enc for the box downloader
      - 'none':    nothing available and no BOX_YT_KEY configured
    """
    name, dl_url = find_existing_asset(plan)
    if name and download_release_asset(name, dl_url, out_path):
        if _vet_clip(out_path, name):
            return True, "release"
        if os.path.exists(out_path):
            os.remove(out_path)
    if download_clean_scene(build_queries(plan), out_path, use_box_auth=False):
        return True, "direct"
    if queue_request(plan):
        return False, "queued"
    return False, "none"


def fulfill_box_requests(repo_dir: str | Path = REPO, work_dir: str | Path = "/tmp/pe_yt_box", max_per_cycle: int = 3) -> int:
    """Box-side worker: fulfill pending encrypted requests in planedit/data/yt_requests.enc."""
    repo_dir = Path(repo_dir)
    req_path = repo_dir / "planedit" / "data" / "yt_requests.enc"
    if not req_path.exists():
        return 0
    data = load_requests(req_path)
    items = data.get("items") or {}
    if not items:
        return 0
    existing = list_release_assets()
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    uploaded = 0
    changed = False
    for asset, rec in list(items.items()):
        if uploaded >= max_per_cycle:
            break
        if not isinstance(rec, dict) or rec.get("status") != "pending":
            continue
        if asset in existing:
            rec["status"] = "done"
            rec["updated_at"] = int(time.time())
            changed = True
            continue
        if int(rec.get("tries") or 0) >= 3:
            rec["status"] = "failed"
            changed = True
            continue
        out_p = str(work / asset)
        rec["tries"] = int(rec.get("tries") or 0) + 1
        rec["updated_at"] = int(time.time())
        changed = True
        ok = download_clean_scene(rec.get("queries") or [], out_p, use_box_auth=True)
        if ok:
            up = subprocess.run(
                ["gh", "release", "upload", "sources", out_p, "-R", GH_REPO, "--clobber"],
                capture_output=True, text=True, timeout=180,
            )
            if os.path.exists(out_p):
                os.remove(out_p)
            if up.returncode == 0:
                rec["status"] = "done"
                uploaded += 1
    if changed:
        save_requests(data, req_path)
    return uploaded
