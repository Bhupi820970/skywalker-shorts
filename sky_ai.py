"""Gemini-powered helpers for one Skywalker render (scene pick, metadata, QC judge).

All functions degrade gracefully: they return None when Gemini is missing,
over budget, or misbehaves, and the caller keeps the existing heuristics.
Budget per video: meta 1 + scenes 1 + QC up to 3 (shared counter, max 5).
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import gemini
import hook_text
import perf

BANNED = [
    "full movie", "leaked", "leak", "camrip", "free download", "download link", "fair use",
    "no copyright", "copyright free", "sub4sub", "subscribe for subscribe", "nsfw", "porn",
    "nude", "xxx", "telegram link", "watch free", "hdcam", "torrent",
]


def banned_hits(*texts: str) -> list[str]:
    blob = " ".join(t or "" for t in texts).lower()
    return [w for w in BANNED if re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", blob)]


def _trend_brief(trends: dict) -> str:
    if not trends:
        return "(no trend data yet)"
    keep = {k: trends.get(k) for k in ("hook_styles", "title_patterns", "caption_styles", "hashtags", "best_length_s",
                                       "avoid", "song_picks") if trends.get(k)}
    return json.dumps(keep, ensure_ascii=False)[:1800]


# ------------------------------------------------------------------ hook + title from the chosen clip

import hashlib
import os

FALLBACK_HOOKS = [
    "{who} just crossed the line", "Nobody saw this coming", "Watch the last two seconds", "This look says everything",
    "{who} has one rule", "Wait for {who}'s next move", "This changes everything for {who}", "{who} is not here to talk",
    "One mistake changed everything", "{who} finally snaps", "Things get worse from here", "Was this the real plan?",
    "This scene gave me chills", "{who} saw it coming", "Nobody walks away from this", "Pay attention to the ending",
]


def film_name(item: dict) -> str:
    m = re.search(r"official (.+?) (trailer|teaser|promo)", item.get("description") or "", re.I)
    if m:
        return m.group(1).strip()
    w = (item.get("words") or "").strip()
    return w.title() if w else ""


def recent_openers(repo: Path, iid: str, n: int = 10) -> list[str]:
    rows = []
    for p in (repo / "results").glob("*.json"):
        try:
            r = json.loads(p.read_text())
        except Exception:
            continue
        if r.get("id") == iid or r.get("status") != "done":
            continue
        h = r.get("hook") or (r.get("title") or "").split(" 💀")[0]
        rows.append((r.get("slot") or "", hook_text.opener(h)))
    rows.sort()
    return [o for _, o in rows[-n:] if o]


def hook_errors(hook: str, avoid: list[str]) -> list[str]:
    errs = []
    n = len((hook or "").split())
    if not (3 <= n <= 7):
        errs.append(f"hook has {n} words (need 3-7)")
    errs += hook_text.hook_language_errors(hook, label="hook") + hook_text.template_errors(hook)
    if hook_text.opener(hook) in set(avoid or []):
        errs.append(f"hook opener '{hook_text.opener(hook)}' used in the last 10 videos")
    if banned_hits(hook):
        errs.append("banned words")
    if PROFANITY.search(hook or ""):
        errs.append("profanity in hook")
    return errs


# ------------------------------------------------------------------ savage hook (BiBi Nov 24: like ref1 "Money Really Talks")
SAVAGE_EXAMPLES = ["Money Really Talks", "Winter Came For Them", "He Owns This Room", "Nobody Leaves This Table",
                   "Power Never Asks Twice", "She Already Knew Everything"]
SAVAGE_SOFT = re.compile(r"(?i)\b(why|how|watch|scene|moment|edit|clip|trailer|look at|wait for|you won'?t believe|"
                         r"just|really cool|amazing|epic|insane)\b")


def savage_hook_errors(hook: str, avoid: list[str] | None = None) -> list[str]:
    """Savage bar line = every normal hook rule (hook_errors: 3-7 words, English, no banned templates / openers,
    no profanity) PLUS 3-5 words, a statement (no question / ellipsis / exclamation spam), no soft filler words."""
    errs = list(hook_errors(hook, avoid or []))
    words = (hook or "").replace('"', " ").split()
    if not (3 <= len(words) <= 5):
        errs.append(f"savage hook needs 3-5 words (has {len(words)})")
    if re.search(r"[?]|\.\.|!!", hook or ""):
        errs.append("savage hook is a flat statement (no question / ellipsis)")
    if SAVAGE_SOFT.search(hook or ""):
        errs.append("savage hook has a soft / generic word")
    return errs


def savage_wanted(edl: list | None) -> bool:
    """Dialogue edits (and every item once BiBi's SKY_DIALOGUE_EDIT=1 switch is on) get the savage bar line."""
    if os.environ.get("SKY_DIALOGUE_EDIT", "").strip() == "1":
        return True
    return any(e.get("act") == 1 for e in (edl or []))


def pick_savage_hook(cands: list[str], avoid: list[str]) -> str | None:
    for h in cands:
        h = " ".join(str(h or "").split()).strip(" .")
        if h and not savage_hook_errors(h, avoid):
            return h
    return None


def _savage_note(savage: bool) -> str:
    if not savage:
        return ""
    return ("THIS IS A DIALOGUE EDIT: the hook must be SAVAGE like the reference edit's bar line \"Money Really Talks\": "
            "3-5 words, a cold flat statement with attitude (power, threat or the reveal of THIS scene), Title Case, "
            "no question, no 'watch' / 'why' / 'this scene' / 'moment', no praise. Examples of the tone (do not copy "
            "them, write one for THIS scene): " + "; ".join(f'"{x}"' for x in SAVAGE_EXAMPLES) + ". "
            "Also give hook_alts = 3 more savage options for this scene.")


def _clip_dialogue(edl: list, transcript: dict) -> list[str]:
    lines = []
    words = transcript.get("words") or []
    for e in edl:
        if e.get("scene") == "end" or e.get("act") == 2:  # act 2 is song only: its lines are not heard
            continue
        s0 = float(e.get("src_start") or 0)
        s1 = s0 + float(e.get("visible") or e.get("src_dur") or 0)
        ws = [w.get("word", "").strip() for w in words if s0 <= float(w.get("start", -1)) < s1]
        if ws:
            lines.append(" ".join(ws))
    return lines


PROFANITY = re.compile(r"(?<![a-z])(shit\w*|fuck\w*|bitch\w*|damn\w*|ass|asshole|bastard|crap|dick|piss\w*)(?![a-z])", re.I)


def fallback_hook(item: dict, dialogue: list[str], avoid: list[str]) -> str:
    """Content-based, varied fallback (never a template): a short spoken line from the clip, else a seeded pool.
    A quoted line must be a clean, complete sentence (capitalised start, no profanity), not a clipped fragment."""
    for ln in sorted(dialogue, key=len):
        t = " ".join(re.sub(r"[^A-Za-z0-9' ?!]", " ", ln).split())
        n = len(t.split())
        # Only a complete spoken sentence (ends with . ! ?) of 4-7 words; clipped fragments look broken on the bar.
        complete = ln.strip().endswith((".", "!", "?")) and t.split()[-1].lower() not in ("i", "a", "the", "to", "and")
        if 4 <= n <= 7 and complete and t.isascii() and t[:1].isupper() and not PROFANITY.search(t):
            cand = f'"{t.rstrip(".")}"'
            if not hook_errors(cand, avoid):
                return cand
    who = film_name(item) or "He"
    who = who.split(":")[0].strip()
    if len(who.split()) > 3:
        who = "He"
    seed = int(hashlib.sha1((item.get("id") or "x").encode()).hexdigest(), 16)
    # Prefer openers that historically performed (views), with exploration via seed walk.
    try:
        _perf = perf.load_perf()
    except Exception:
        _perf = {}
    ranked = []
    for k in range(len(FALLBACK_HOOKS)):
        h = FALLBACK_HOOKS[(seed + k) % len(FALLBACK_HOOKS)].format(who=who)
        if hook_errors(h, avoid):
            continue
        bonus = 0.0
        if _perf:
            try:
                bonus = float(perf.hook_opener_penalty(_perf, h))
            except Exception:
                bonus = 0.0
        ranked.append((bonus, -k, h))
    if ranked:
        ranked.sort(reverse=True)
        return ranked[0][2]
    return "Nobody was ready for this"



def _catalog_hook_for(item: dict) -> str:
    """Scene hook from topic_catalog for this item's topic, if it is specific and passes the hook bar."""
    slug = ""
    for key in ("topic_id", "slug"):
        if item.get(key):
            slug = str(item[key]).replace("backup-", "")
            break
    if not slug:
        fa = str(item.get("fallback_asset") or "")
        slug = fa.split("_scene")[0] if "_scene" in fa else ""
    if not slug:
        iid = str(item.get("id") or "")
        parts = iid.split("-")
        slug = parts[-1] if parts else ""
    try:
        cat = json.loads((Path(__file__).resolve().parent / "config" / "topic_catalog.json").read_text())
    except Exception:
        return ""
    for row in cat.get("items") or []:
        if row.get("slug") == slug:
            h = " ".join(str(row.get("hook") or "").split())
            if h and not h.lower().startswith("watch ") and not hook_errors(h, []):
                return h
    return ""


def _seeded_fallback(item: dict, avoid: list[str]) -> str:
    """Seeded pool line only (no quoted dialogue fragment)."""
    return fallback_hook(item, [], avoid)

def queue_hook_meta(item: dict, dialogue: list[str], avoid: list[str]) -> dict:
    """Keep a queue hook that already passes the bar when Gemini is unavailable.

    A rate-limit must not replace a specific English hook with a generic pool line.
    A banned or Hinglish queue hook still falls through to the seeded fallback.
    """
    queued = " ".join((item.get("hook") or "").split())
    # 16 Dec review: "Watch <film>" is a placeholder, not a hook. It fails the
    # savage bar on dialogue edits and gets replaced by a quoted spoken line,
    # and those fragments mostly stayed under ~150 views. Use the topic's own
    # catalog hook when it is specific; never quote a random line for these.
    placeholder = queued.lower().startswith("watch ")
    if placeholder:
        queued = _catalog_hook_for(item) or ""
        if not queued:
            hook = _seeded_fallback(item, avoid)
            film = film_name(item)
            tags = [t for t in (item.get("tags") or []) if t not in ("edit", "shorts", "trending")][:2] + ["movieedit"]
            title = f"{hook} | {film}" if film else hook
            return {
                "hook": hook,
                "title": build_title(title, tags),
                "hashtags": tags,
                "description": build_description(hook, item, tags),
                "source": "fallback",
            }
    if queued and not hook_errors(queued, avoid):
        title = " ".join((item.get("title") or "").split())
        desc = (item.get("description") or "").strip()
        title_bad = (
            placeholder
            or not title
            or bool(hook_text.template_errors(title, label="title"))
            or bool(hook_text.hook_language_errors(title, label="title"))
            or bool(banned_hits(title))
        )
        tags = [t for t in (item.get("tags") or []) if t not in ("edit", "shorts", "trending")][:3]
        if title_bad or not desc:
            film = film_name(item)
            built = f"{queued.strip(chr(34))} | {film}" if film else queued
            title = build_title(built, tags or ["movieedit"])
            desc = build_description(queued, item, tags or ["movieedit"])
        return {
            "hook": queued,
            "title": title,
            "description": desc,
            "hashtags": tags,
            "source": "queue",
        }
    hook = fallback_hook(item, dialogue, avoid)
    film = film_name(item)
    tags = [t for t in (item.get("tags") or []) if t not in ("edit", "shorts", "trending")][:2] + ["movieedit"]
    title = f"{hook.strip(chr(34))} | {film}" if film else hook
    return {
        "hook": hook,
        "title": build_title(title, tags),
        "hashtags": tags,
        "description": build_description(hook, item, tags),
        "source": "fallback",
    }


def build_title(title: str, hashtags: list[str]) -> str:
    title = " ".join((title or "").split())[:70].rstrip(" |-")
    tags = [t for t in hashtags if t][:3]
    return (title + " " + " ".join("#" + t for t in tags)).strip()


def build_description(hook: str, item: dict, hashtags: list[str], extra: str = "") -> str:
    film = film_name(item)
    src = next((ln for ln in (item.get("description") or "").split("\n") if ln.startswith("Source:")), "")
    if not src and item.get("source_url"):
        src = (f"Source: official trailer ({item['source_url']}). All rights to the film/series belong to their owners; "
               f"short commentary edit.")
    first = hook.strip('"').rstrip(".!?") + "."
    body = f"{first} {extra.strip()} " if extra else f"{first} "
    body += f"From the official {film} trailer. Edit by Skywalker." if film else "Edit by Skywalker."
    tags = list(dict.fromkeys(hashtags + ["shorts", "edit"]))[:6]
    return body.strip() + "\n" + src + "\n" + " ".join("#" + t for t in tags)


def _context_line(item: dict) -> str:
    """Film/scene context without any old template hook sentence (so Gemini cannot paraphrase it)."""
    first = (item.get("description") or "").split("\n")[0]
    parts = [p for p in re.split(r"(?<=\.)\s+", first) if p and not hook_text.TEMPLATE_RE.search(p)
             and p.strip(". ").lower() != (item.get("hook") or "").strip(". ").lower()]
    return " ".join(parts)[:300]


def clip_hook_meta(mezz: Path, edl: list, transcript: dict, work: Path, iid: str) -> dict | None:
    """Gemini looks at frames of the CHOSEN shots + their dialogue + film context and writes the hook bar
    text, title, description line and hashtags. Cached per item (one call per render job). Never a template."""
    ip = os.environ.get("SKY_ITEM_JSON")
    if not ip or not Path(ip).exists():
        return None
    ctx = json.loads(Path(ip).read_text())
    item, avoid, trends = ctx.get("item") or {}, ctx.get("avoid_openers") or [], ctx.get("trends") or {}
    cache = Path(os.environ.get("SKY_ROOT") or work) / f"gemini_hook_{iid or 'x'}.json"
    if cache.exists():
        try:
            c = json.loads(cache.read_text())
            same_footage = str(c.get("_words") or "") in ("", str(item.get("words") or ""))
            if (same_footage and c.get("hook") and not hook_errors(c["hook"], avoid)
                    and not (savage_wanted(edl) and savage_hook_errors(c["hook"], avoid))):
                print("  gemini[hook]: cached")
                return c
        except Exception:
            pass
    dialogue = _clip_dialogue(edl, transcript)
    shots = [e for e in edl if e.get("scene") != "end"]
    frames = []
    tdir = work / "gem_hook"
    tdir.mkdir(parents=True, exist_ok=True)
    pick = shots if len(shots) <= 10 else [shots[round(i * (len(shots) - 1) / 9)] for i in range(10)]
    for i, e in enumerate(pick):
        t = float(e.get("src_start") or 0) + float(e.get("visible") or 1) / 2
        f = tdir / f"h{i:02d}.jpg"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(mezz), "-frames:v", "1",
                        "-vf", "scale=288:-2", str(f)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        frames.append(f)
    sheet = _tile(frames, work / "gem_hook_sheet.jpg")
    film = film_name(item)
    savage = savage_wanted(edl)
    out = None
    if sheet:
        format_note = ""
        try:
            import edit_format
            fmt = edit_format.infer_format(item, pillar=str(item.get("pillar") or ""), text=" ".join([
                item.get("hook") or "", item.get("title") or "", item.get("words") or "",
            ]))
            format_note = edit_format.hook_prompt_addon(fmt)
        except Exception:
            format_note = ""
        prompt = f"""You write the on-screen hook for a viral YouTube Short edit of the official "{film}" trailer.
The contact sheet shows the shots that ARE in this edit, in order (yellow numbers). Spoken dialogue in the edit, in order:
{json.dumps(dialogue, ensure_ascii=False)[:1500]}
Context: {_context_line(item)} | tags: {', '.join((item.get('tags') or [])[:8])}
Pillar: {item.get('pillar')} | audience: {item.get('market')}
What is trending for hooks/titles right now: {_trend_brief(trends)}

Write ONE hook for the white bar on top of the video: 3-7 words, PURE ENGLISH, scroll-stopping and SPECIFIC to what
these shots and lines actually show (a character, a moment, a line, a stake). Look at the faces, action and
the dialogue first; avoid vague praise like "never backs down" or "changes everything". Pick the best style for this clip:
curiosity gap, shock, bold claim, emotional line, question, or quoting/teasing the key dialogue (translate to English).
What works on our channel and the fastest-growing edit channels right now: a specific character-obsession hook
("Why Jinshi cannot stop watching her"), a comedy entrance ("Gru arrives to steal the show"), a tight moment hook
("Watch the last two seconds"), curiosity gaps, contradictions, sharp questions, or a quoted/teased line of dialogue.
Bar text is read in under 1 second: short, concrete words. Do not write generic "aura" praise.
FORBIDDEN: "The reason why...", "<Name>'s aura in this scene is ...", repeating the same hook twice in the title,
generic templates, emoji, hashtags, Hindi/Hinglish words.
Do NOT start with any of these openers (used recently): {avoid}.
{format_note}
{_savage_note(savage)}
Then write 5 DIFFERENT title candidates for this Short and rank them by click potential like the top movie/anime
edit channels (character-focused, emotional, curiosity): styles like "Why <character> cannot stop watching her",
"<Character> entering the scene is peak ...", "Watch the last two seconds", "Nobody suspected <character> was this dangerous",
"<Character> did not expect this from <other>", "The moment <character> ...". Each: pure English, max 62 chars, punchy, names the
character/actor or film, never "The reason why", never "aura in this scene is", no emoji, no hashtags, no plain announcement like "<Actor> is the new <X>", and do not repeat the hook on both sides of a pipe.
Give each a click_score 0-100 (honest: would a scroller tap it?). Also a one-sentence English description line about
this exact moment, and 3 relevant lowercase hashtags (film, character/actor, genre; no '#').
Return JSON: {{"hook": str, "titles": [{{"title": str, "click_score": n}}, ...5], "line": str,
"hashtags": [str, str, str], "style": str{', "hook_alts": [str, str, str]' if savage else ''}}}"""
        out = gemini.generate_json(prompt, [sheet], purpose="hook", temperature=0.9)
    meta = None
    if isinstance(out, dict):
        hook = " ".join(str(out.get("hook") or "").split()).strip(" .")
        if savage:
            alts = [x for x in (out.get("hook_alts") or []) if isinstance(x, str)]
            sv = pick_savage_hook([hook] + alts, avoid)
            if sv:
                hook = sv
                print(f"  savage hook: {hook!r}")
            else:
                print(f"  savage hook candidates failed the savage check; normal hook rules apply: {hook!r}")
        cands = []
        for c in (out.get("titles") or []):
            if isinstance(c, dict) and c.get("title"):
                try:
                    sc = float(c.get("click_score") or 0)
                except Exception:
                    sc = 0.0
                cands.append({"title": " ".join(str(c["title"]).split()).strip(' "'), "click_score": sc})
        if out.get("title"):
            cands.append({"title": " ".join(str(out["title"]).split()), "click_score": 0.0})
        cands.sort(key=lambda c: -c["click_score"])
        ok_c = [c for c in cands if len(c["title"]) <= 66 and not hook_text.template_errors(c["title"], label="title")
                and not hook_text.hook_language_errors(c["title"], label="title")
                and not banned_hits(c["title"]) and not PROFANITY.search(c["title"])]
        title = ok_c[0]["title"] if ok_c else ""
        print(f"  title candidates: {json.dumps(cands, ensure_ascii=False)}")
        tags = [re.sub(r"[^a-z0-9]", "", str(t).lower().lstrip("#")) for t in (out.get("hashtags") or [])]
        tags = [t for t in tags if t][:3]
        errs = hook_errors(hook, avoid) + hook_text.hook_language_errors(title, label="title") \
            + hook_text.template_errors(title, label="title") + (["empty title"] if not title else []) \
            + (["banned words"] if banned_hits(title, out.get("line") or "") else [])
        if errs:
            print("  gemini hook rejected:", "; ".join(errs))
        else:
            meta = {"hook": hook, "title": build_title(title, tags), "hashtags": tags,
                    "description": build_description(hook, item, tags, str(out.get("line") or "")),
                    "style": out.get("style"), "source": "gemini", "title_candidates": cands}
    if not meta:
        meta = queue_hook_meta(item, dialogue, avoid)
    if meta.get("source") == "gemini":  # a fallback is never cached: the next attempt asks Gemini again (budget allowing)
        cache.write_text(json.dumps(dict(meta, _words=str(item.get("words") or "")), ensure_ascii=False))
    return meta


# ------------------------------------------------------------------ scenes

def _tile(frames: list[Path], dst: Path, cols: int = 5, w: int = 288) -> Path | None:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return None
    ims = []
    for f in frames:
        try:
            ims.append(Image.open(f).convert("RGB"))
        except Exception:
            ims.append(Image.new("RGB", (w, w * 9 // 16)))
    if not ims:
        return None
    h = w * 9 // 16
    rows = (len(ims) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * w, rows * h), (0, 0, 0))
    dr = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype(str(Path(__file__).parent / "fonts" / "Anton-Regular.ttf"), 26)
    except Exception:
        font = None
    for i, im in enumerate(ims):
        im.thumbnail((w, h))
        x, y = (i % cols) * w, (i // cols) * h
        sheet.paste(im, (x, y))
        dr.rectangle([x, y, x + 44, y + 32], fill=(255, 255, 0))
        dr.text((x + 4, y + 1), str(i), fill=(0, 0, 0), font=font)
    sheet.save(dst, quality=80)
    return dst


def rank_scenes(mezz: Path, scenes: list[dict], transcript: dict, hook: str, work: Path,
                cache: Path | None = None, lines: list[dict] | None = None,
                act1_target: float = 13.0, mode: str = "music_only",
                songs: list[dict] | None = None) -> dict | None:
    """Score usable scenes 0-10 for a hooky edit and flag text/logo cards. One Gemini call."""
    kept = [s for s in scenes if not s.get("skip")]
    if len(kept) < 3:
        return None
    key = "|".join(f"{float(s['start']):.2f}-{float(s['end']):.2f}" for s in kept) + f"|L{len(lines or [])}|M{mode}|S{len(songs or [])}"
    if cache and cache.exists():
        try:
            c = json.loads(cache.read_text())
            if c.get("key") == key:
                print("  gemini[scenes]: cached")
                return c["ranks"]
        except Exception:
            pass
    kept = sorted(kept, key=lambda s: float(s.get("score") or 0), reverse=True)[:40]
    kept = sorted(kept, key=lambda s: float(s["start"]))
    tdir = work / "gem_thumbs"
    tdir.mkdir(parents=True, exist_ok=True)
    frames = []
    for i, s in enumerate(kept):
        t = (float(s["start"]) + float(s["end"])) / 2
        f = tdir / f"s{i:02d}.jpg"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(mezz), "-frames:v", "1",
                        "-vf", "scale=288:-2", str(f)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        frames.append(f)
    sheet = _tile(frames, work / "gem_scenes.jpg")
    if not sheet:
        return None
    spoken = lines  # act-1 candidate dicts from the caller; do not overwrite
    shot_lines = []
    for i, s in enumerate(kept):
        words = [w.get("word", "") for w in (transcript.get("words") or [])
                 if float(s["start"]) <= float(w.get("start", -1)) < float(s["end"])]
        shot_lines.append(f"{i}: {float(s['start']):.1f}-{float(s['end']):.1f}s speech=\"{' '.join(words)[:80]}\"")
    prompt = f"""You are the editor of a viral YouTube Shorts trailer edit. Hook on screen: "{hook}".
The contact sheet shows candidate shots, each labelled with a yellow index number (one frame per shot).
Shot list with time ranges and spoken words:
{chr(10).join(shot_lines)}

Score every shot 0-10 for how strongly it supports the hook and keeps viewers watching (faces, emotion, action, reveals,
iconic moments, clear spoken lines). Also set card=true if the frame is mostly a studio/distributor LOGO, title card,
date/"coming soon" card, rating card, credits, or on-screen text/typography rather than story footage.
{_arrangement_brief(spoken, act1_target, mode)}
{_song_brief(songs)}
Return JSON: {{"shots": [{{"i": int, "score": number, "card": bool}}], "act1": [line ids in play order],
"act2": [shot indexes for the hype part, best first], "iconic_hook": bool,
"song": "exact file name from the library", "song_alts": ["backup file", "backup file"],
"song_drop": seconds into the chosen song where the drop should hit (one of its highs) or null{_dialogue_json(mode)}}}"""
    out = gemini.generate_json(prompt, [sheet], purpose="scenes", temperature=0.2)
    if not isinstance(out, dict) or not isinstance(out.get("shots"), list):
        return None
    ranks = {}
    for r in out["shots"]:
        try:
            i = int(r.get("i"))
            s = kept[i]
        except Exception:
            continue
        ranks[f"{float(s['start']):.2f}-{float(s['end']):.2f}"] = {
            "score": max(0.0, min(10.0, float(r.get("score") or 0))), "card": bool(r.get("card"))}
    arr = {"act1": [], "act2": [], "iconic_hook": bool(out.get("iconic_hook")),
           "song": None, "song_alts": [], "song_drop": None}
    allowed = {s.get("file") for s in (songs or []) if s.get("file")}
    song = out.get("song")
    if isinstance(song, dict):
        song = song.get("file") or song.get("name")
    if isinstance(song, str) and song in allowed:
        arr["song"] = song
        try:
            if out.get("song_drop") is not None:
                arr["song_drop"] = round(float(out.get("song_drop")), 2)
        except Exception:
            pass
    alts = out.get("song_alts") or []
    if isinstance(alts, str):
        alts = [alts]
    for a in alts:
        if isinstance(a, dict):
            a = a.get("file") or a.get("name")
        if isinstance(a, str) and a in allowed and a != arr.get("song") and a not in arr["song_alts"]:
            arr["song_alts"].append(a)
    ids = {int(l["id"]) for l in (spoken or [])}
    for x in out.get("act1") or []:
        try:
            if int(x) in ids and int(x) not in arr["act1"]:
                arr["act1"].append(int(x))
        except Exception:
            pass
    for x in out.get("act2") or []:
        try:
            s2 = kept[int(x)]
            arr["act2"].append(f"{float(s2['start']):.2f}-{float(s2['end']):.2f}")
        except Exception:
            pass
    if mode == "dialogue_drop":
        parse_dialogue_plan(out, spoken, arr)
        arr["scenes_connect"] = bool(out.get("scenes_connect"))
        try:
            arr["engage"] = max(0.0, min(10.0, float(out.get("engage"))))
        except Exception:
            arr["engage"] = None
        arr["lead"] = str(out.get("lead") or "")[:60]
        arr["lead_shots"] = []
        if arr["lead"]:
            for x in out.get("lead_shots") or []:
                try:
                    s3 = kept[int(x)]
                    k3 = f"{float(s3['start']):.2f}-{float(s3['end']):.2f}"
                    if k3 not in arr["lead_shots"]:
                        arr["lead_shots"].append(k3)
                except Exception:
                    pass
    ranks["_arrangement"] = arr
    if cache:
        cache.write_text(json.dumps({"key": key, "ranks": ranks}))
    return ranks


def _arrangement_brief(lines: list[dict] | None, act1_target: float, mode: str = "music_only") -> str:
    ls = "\n".join(
        f'L{l["id"]}: {float(l["start"]):.1f}-{float(l["end"]):.1f}s "{l["text"][:90]}"'
        for l in (lines or [])[:40]
    )
    if mode == "dialogue_drop" and lines:
        return dialogue_ref_brief(lines, act1_target)
    if mode != "two_act":
        extra = ""
        if ls:
            extra = (
                "Candidate spoken lines (id: source time, text):\n"
                f"{ls}\n"
                "ONLY if one of those lines is a genuinely iconic, scroll-stopping hook on its own "
                "(a famous or shocking line, not ordinary trailer chatter), set iconic_hook=true and "
                "act1 to that 1-2 line id(s). Otherwise iconic_hook=false and act1=[].\n"
            )
        return (
            "\nDefault structure for this Short: a song-only edit. Hype song from second 0 over the best "
            "action/visual shots cut on the beat. NO character voice, NO dialogue subtitles. Score shots for "
            "spectacle, action, and hook power (faces, reveals, motion — not talking heads).\n"
            "act2 = 8-14 shot indexes from the contact sheet with the strongest action/visuals/reveals, "
            "best first (that first shot is the cold open).\n"
            f"{extra}"
        )
    if not lines:
        return ""
    return f"""
You also ARRANGE the Short in two acts. ACT 1 (first ~{act1_target:.0f}s): only the characters talking, no music, so
pick the spoken lines that tell a mini-story and make people curious (setup, tension, a strong last line that leads
into the hype). ACT 2: the hype song at full volume over the best action/visual shots cut on the beat, no dialogue.
Candidate spoken lines (id: source time, text):
{ls}
act1 = 1-4 line ids in the order they should play (total about {act1_target:.0f}s of speech, story order usually best).
act2 = 8-14 shot indexes from the contact sheet with the strongest action/visuals/reveals (no talking heads), best first.
iconic_hook = true only if the opening line itself is a genuinely iconic hook."""

# ------------------------------------------------------------------ dialogue edit plan (BiBi Nov 24: refs decide)
CAP_COLORS = ("gold", "green", "red", "blue", "pink", "orange", "white")
CAP_REVEALS = ("pop", "typewriter")


def dialogue_ref_brief(lines: list[dict] | None, act1_target: float) -> str:
    """The two reference edits broken down for Gemini; it chooses scenes, punch line, montage and caption accents."""
    if not lines:
        return ""
    ls = "\n".join(f'L{l["id"]}: {float(l["start"]):.1f}-{float(l["end"]):.1f}s "{l["text"][:110]}"'
                   for l in (lines or [])[:40])
    return f"""
This Short is a DIALOGUE EDIT made exactly like two reference edits the owner loves:
- REF 1 ("Money Really Talks", 60 s): one continuous, tense, slow-burn conversation (0-54 s): a man reads a
  woman (power / money / control). Shots 1-4 s, straight cuts on speaker changes, a dark ducked bed under crisp
  voices. The last line is a short PUNCH line ("...you have a lot of money"); the beat drops exactly on it, then a
  5 s montage of the same man (0.2-0.6 s shots, every cut on a kick, flash, zoom, shake).
- REF 2 (Game of Thrones, 46 s): Walder Frey's threat speech, then Arya's REVEAL "Winter came for House Frey"
  (0-28 s, slow, quiet, menacing). The drop lands on the reveal line, then a 14 s kick-cut montage of the Stark
  story (heroes, swords, iconic faces), then a short outro.
What they share: ONE scene of 2-3 characters, a power / threat / reveal exchange that builds tension slowly (no
action, no shouting crowd, no narration, no song lyrics), every line a complete thought, story order, ending on the
strongest short line (the PUNCH line, 2-8 words) - the drop hits right after it.
Candidate spoken lines (id: source time, text):
{ls}
BiBi's 3 newer references (John Wick "I'm back", Endgame "and you weren't there", JJK "which girl in our class")
are each ONE gripping scene: every line pulls the viewer to the next one, a clear emotion (threat, grief, anger,
love, revenge) and a short unforgettable last line. That is the bar.
act1 = 2-8 line ids in play order (about {act1_target:.0f}s of speech) from 1 or 2 REAL conversations of this
source, each conversation one continuous sitting kept whole and in story order (never invent a scene,
never split one sitting into two, the picture must match the spoken line), the punch line LAST. One scene is perfectly fine.
Use a 2nd scene ONLY if the 1st scene sets up the 2nd scene's lines so both read as ONE story (the viewer
understands why the 2nd scene's line hits harder because of the 1st); otherwise use one scene only.
scenes_connect = true only if act1 uses 2 scenes AND they connect like that; false otherwise.
engage = 0-10: how gripping act1 is compared with those references (7+ = as engaging as them; ordinary chat,
exposition, small talk or a weak last line = 5 or less).
lead = the name of the main character of these conversations (the named lead), or "" if there is none.
lead_shots = contact-sheet shot indexes where ONLY that lead is on screen (no other actor in frame); [] if none.
punch_line = the id of that last line.
act2 = 12-30 montage hero shot indexes from the contact sheet (the same title: iconic faces, heroes, action,
reveals, no talking heads, no cards), best first; the first one hits on the drop.
captions = one entry per act1 line: {{"line": id, "reveal": "typewriter" for slow dramatic / menacing / reveal
lines (and usually the punch line) or "pop" for normal talk, "accent": [{{"word": a word from that line,
"color": "gold"|"green"|"red"|"blue"|"pink"|"orange"}}]}}. Accent only the 1-2 words that carry the meaning, coloured
by meaning: money / riches / power -> green or gold, violence / death / threat -> red, hero names / cold / calm ->
blue, love / loss -> pink. Fillers (the, you, a, is...) are never accents; a line may have no accent."""


def _dialogue_json(mode: str) -> str:
    if mode != "dialogue_drop":
        return ""
    return (',\n"punch_line": line id, "scenes_connect": bool, "engage": number, "lead": str, "lead_shots": [shot indexes], '
            '"captions": [{"line": id, "reveal": "pop"|"typewriter", '
            '"accent": [{"word": str, "color": str}]}]')


def parse_dialogue_plan(out: dict, lines: list[dict] | None, arr: dict) -> dict:
    """Validate Gemini's dialogue plan into arr (punch line last in act 1, caption plan keyed by source time).
    Anything invalid is dropped; the caption code falls back to its own rules for lines without a plan."""
    by_id = {int(l["id"]): l for l in (lines or []) if "id" in l}
    try:
        pl = int(out.get("punch_line"))
    except Exception:
        pl = None
    if pl is not None and pl in by_id:
        arr["punch_line"] = pl
        if pl in arr.get("act1", []):
            arr["act1"] = [x for x in arr["act1"] if x != pl] + [pl]
    plan = []
    for c in out.get("captions") or []:
        if not isinstance(c, dict):
            continue
        try:
            lid = int(str(c.get("line")).lstrip("Ll"))
        except Exception:
            continue
        if lid not in by_id or (arr.get("act1") and lid not in arr["act1"]):
            continue
        line = by_id[lid]
        words = {re.sub(r"[^a-z0-9']", "", w.lower()).replace("'", "") for w in str(line["text"]).split()}
        reveal = str(c.get("reveal") or "").strip().lower()
        reveal = reveal if reveal in CAP_REVEALS else None
        acc = []
        for a in (c.get("accent") or [])[:3]:
            if not isinstance(a, dict):
                continue
            w = re.sub(r"[^a-z0-9']", "", str(a.get("word") or "").lower()).replace("'", "")
            col = str(a.get("color") or "").strip().lower()
            if w and w in words and col in CAP_COLORS and len(w) >= 2:
                acc.append({"word": w, "color": col})
        if reveal is None and not acc:
            continue
        plan.append({"line": lid, "src": [float(line["start"]), float(line["end"])],
                     "reveal": reveal or "pop", "accent": acc})
    if plan:
        arr["caption_plan"] = plan
    return arr


def _song_brief(songs: list[dict] | None) -> str:
    if not songs:
        return ""
    rows = []
    for s in songs[:300]:
        rows.append(
            f'{s.get("file")}: "{s.get("title") or ""}" / {s.get("artist") or ""} | '
            f'{s.get("genre") or ""} {s.get("mood") or ""} bpm={s.get("bpm")} energy={s.get("energy")} '
            f'pillars={",".join(s.get("pillars") or [])} cat={s.get("cat") or ""}'
            + (" PRIORITY" if s.get("priority") else "")
            + (f' drop={s.get("drop_t")} highs={s.get("highs")}' if s.get("highs") else
               (f' drop={s.get("drop_t")}' if s.get("drop_t") is not None else ""))
        )
    return (
        "\nPick the ONE library song that best matches this trailer's mood, genre and energy "
        "(hype/dark/epic/fun/romance, plus language/market if obvious). Then name 2 backups. "
        "Use the exact file name from this list. Prefer a pillar fit. Do not invent a file name.\n"
        "Songs marked PRIORITY are the owner's hand-picked tracks: pick one of them whenever its cat fits "
        "(action/hiphop for action edits, love for romance). Never pick a phonk/action song for a love edit.\n"
        "Also set song_drop = the second in that song (its drop or one of its highs) that should hit on the "
        "strongest cut; the edit starts on it so the hype lands from second 0.\n"
        "Library (already excluding recently used songs):\n" + "\n".join(rows)
    )




def apply_scene_ranks(scenes: list[dict], ranks: dict, min_keep_s: float = 34.0) -> int:
    """Blend Gemini scores into heuristic scores; skip flagged cards only if enough footage stays."""
    if not ranks:
        return 0
    changed = 0
    kept_dur = sum(float(s["end"]) - float(s["start"]) for s in scenes if not s.get("skip"))
    for s in scenes:
        if s.get("skip"):
            continue
        r = ranks.get(f"{float(s['start']):.2f}-{float(s['end']):.2f}")
        if not r:
            continue
        d = float(s["end"]) - float(s["start"])
        if r.get("card"):  # logos/cards are a hard rule: never kept to pad footage
            s["skip"] = True
            s["reason"] = s["card_reason"] = "gemini_card"
            s["score"] = 0
            kept_dur -= d
            changed += 1
            continue
        g = float(r.get("score") or 5.0)
        s["gemini"] = g
        s["score"] = float(s.get("score") or 0) * (0.55 + 0.09 * g)
        changed += 1
    return changed


# ------------------------------------------------------------------ QC judge

def sample_frames(video: Path, work: Path, n: int = 8) -> Path | None:
    try:
        dur = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                             "-of", "csv=p=0", str(video)], text=True).strip())
    except Exception:
        return None
    fdir = work / "gem_qc"
    fdir.mkdir(parents=True, exist_ok=True)
    frames = []
    for i in range(n):
        t = 0.6 + (dur - 1.2) * i / max(1, n - 1)
        f = fdir / f"q{i:02d}.jpg"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
                        "-vf", "scale=270:-2", str(f)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        frames.append(f)
    try:
        from PIL import Image
        ims = [Image.open(f).convert("RGB") for f in frames if f.exists()]
        if not ims:
            return None
        w, h = ims[0].size
        sheet = Image.new("RGB", (w * len(ims), h), (40, 40, 40))
        for i, im in enumerate(ims):
            sheet.paste(im.resize((w, h)), (i * w, 0))
        dst = work / "gem_qc_sheet.jpg"
        sheet.save(dst, quality=82)
        return dst
    except Exception:
        return None


def subtitle_text(work: Path) -> str:
    p = work / "lowerthirds.ass"
    if not p.exists():
        return ""
    out = []
    for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        if ln.startswith("Dialogue:"):
            txt = ln.split(",", 9)[-1]
            out.append(re.sub(r"\{[^}]*\}", "", txt).replace("\\N", " ").strip())
    return " / ".join(x for x in out if x)[:1500]


def no_banner_expected(expected: str) -> str:
    """User (Nov 28): no white hook bar on screen; the frame must be clean."""
    expected = re.sub(r"a tight WHITE bar with black italic English hook text.*?movie frame",
                      "NO banner and NO hook text on screen (clean frame): the full, uncropped landscape movie frame",
                      expected, count=1, flags=re.S)
    expected = expected.replace("The bar is a band at the top; ", "").replace(", scaled to fit under the bar without cropping", ", scaled to fit without cropping")
    return expected + " A white bar or hook text on screen is a DEFECT now."


def qc_audio_mode(ac_mode: str = "", layout_mode: str = "", edit_format: str = "") -> str:
    """Which QC audio rule to apply. Owner rule: no dialogue anywhere, so song-only - except the opt-in riyio-style
    dialogue edit (BiBi Nov 24 2026), which is judged as a dialogue -> drop -> montage edit."""
    if "dialogue_drop" in (ac_mode, layout_mode):
        return "dialogue_drop"
    return "music_only"


QC_KEYS = ("hook", "title", "speech_clarity", "shake", "crop", "length", "layout", "clean_footage", "captions",
           "post_worthy")


def _qc_proxy(video: Path, work: Path) -> Path | None:
    """Small 360x640 copy with audio (~1-2 MB) so Gemini can watch AND listen to the final cut inline."""
    dst = work / "gem_qc_proxy.mp4"
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-vf", "scale=360:-2,fps=12",
                        "-c:v", "libx264", "-preset", "veryfast", "-b:v", "350k", "-c:a", "aac", "-b:a", "64k",
                        "-ac", "1", str(dst)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size > 15_000_000:
        return None
    return dst


def qc_judge(video: Path, work: Path, hook: str, title: str, description: str) -> dict | None:
    """Final judge: Gemini WATCHES and LISTENS to the finished cut (low-res proxy with audio) plus an 8-frame sheet,
    and returns pass/fail with scores. One Gemini call."""
    sheet = sample_frames(video, work)
    proxy = _qc_proxy(video, work)
    if not sheet and not proxy:
        return None
    subs = subtitle_text(work)
    try:
        dur = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                             "-of", "csv=p=0", str(video)], text=True).strip())
    except Exception:
        dur = 0.0
    ac = {}
    try:
        ac = json.loads((work / "audio_check.json").read_text())
    except Exception:
        pass
    lay_mode, fmt = "", ""
    try:
        lay = json.loads((work / "layout.json").read_text())
        lay_mode = str(lay.get("edit_mode") or "")
        fmt = str(lay.get("edit_format") or "")
    except Exception:
        pass
    mode = qc_audio_mode(ac.get("mode") or "", lay_mode, fmt)
    story_caps = False
    try:
        story_caps = bool(lay.get("story_captions"))
    except Exception:
        pass
    if mode == "music_only":
        expected = (
            "Expected: a tight WHITE bar with black italic English hook text in its own band at the TOP of the frame, "
            "directly ABOVE (never over) the full, uncropped landscape movie frame. The picture is vertically centered "
            "in the frame, scaled to fit under the bar without cropping; blur or letterbox fills the leftover space "
            "above and below the picture. This is a SONG-ONLY edit: our song (hype for action, soft romantic for love "
            "edits) plays at full level "
            "from second 0 over beat-cut action/visuals. There is NO character voice, NO trailer audio, and NO "
            "lower-third dialogue subtitles (that is correct — do not reject for missing dialogue or captions). "
            "Nothing else is written on the footage. The first shot should be the strongest hook visual."
        )
        if story_caps:
            expected = expected.replace(
                "Nothing else is written on the footage.",
                "This edit ALSO has intended neon story captions: short big Anton words (bright neon key words, small "
                "white fillers, black shadow) popping in on the beat BESIDE faces inside the picture. They are part of "
                "the approved style: do not reject or lower layout/clean_footage for them; only penalise them if they "
                "cover a face, run off the picture, or quote song lyrics.")
        speech_crit = (
            "speech_clarity (10 if there is no leftover trailer voice/SFX under the song and the song is clean and loud; "
            "low only if character dialogue or trailer music is still mixed in)"
        )
        cap_crit = ("captions (10 if there are no dialogue subtitles — they are not used in song-only edits; "
                    "low only if leftover or garbled subs appear)")
        reject_bits = "logo/title card, cropped picture, leftover trailer voice under the song, non-English hook/title, a different film"
    elif mode == "dialogue_drop":
        expected = (
            "Expected: a tight WHITE bar with black italic English hook text in its own band at the TOP, directly ABOVE "
            "(never over) the full landscape movie frame, picture vertically centered with blur above and below. "
            "This is a DIALOGUE edit (approved style): ACT 1 (the first ~60-85%) is one or two real dialogue "
            "conversations - the characters' original voices crystal clear, with the song's intro quietly under the "
            "lines. A short white flash and whoosh between two conversations is intended. Captions are one bold "
            "typography style per video (it changes between videos: e.g. condensed caps, serif, script, outline, "
            "accent-colour key words), 1-5 words at a time, inside the picture BESIDE the speaker, never covering "
            "a face, no box behind them, showing EXACTLY what the characters say, in sync. Then the beat drops on "
            "the last punch line with a white flash and a very fast montage of the same title (a cut on every kick) "
            "plays with the song at full level, no dialogue and no captions; the last few seconds may show only "
            "the lead character. No end card. Do not reject for having dialogue, captions, flashes or fast cuts."
        )
        speech_crit = ("speech_clarity (every spoken line clear over the quiet bed; low if the bed buries the voices or "
                       "a voice leaks into the montage after the drop)")
        cap_crit = ("captions (10 = they match the spoken words and are in sync; 0 if they show song lyrics / sung "
                    "words, garbage, or words nobody says)")
        reject_bits = ("logo/title card, cropped picture, muddy/inaudible dialogue, captions that are song lyrics or do "
                       "not match the dialogue, captions covering a face, non-English hook/title, a different film")
    elif mode == "dialogue_bed":
        expected = (
            "Expected: a tight WHITE bar with black italic English hook text sitting directly ABOVE (never over) the full, uncropped "
            "landscape movie frame. This is a ROMANCE / dialogue-bed edit: KEEP the original character dialogue. "
            "A soft instrumental love bed should sit quietly under speech (about 18-22 dB under) and rise to its normal "
            "level only when nobody is talking. Do NOT reject this for having dialogue, and do NOT apply the song-only rule."
        )
        speech_crit = (
            "speech_clarity (spoken lines clear and still present; music ducked under speech and at normal level in the gaps; "
            "low only if dialogue is missing, muted, or the bed buries the lines)"
        )
        cap_crit = "captions (subtitles real dialogue and in sync, or absent if the clip has no speech)"
        reject_bits = "logo/title card, cropped picture, muddy/inaudible dialogue, non-English hook/title, a different film, sexual/explicit content"
    else:
        expected = (
            "Expected: a tight WHITE bar with black italic English hook text sitting directly ABOVE (never over) the full, uncropped "
            "landscape movie frame. The bar is a band at the top; the picture is vertically centered in the frame "
            "and scaled to fit underneath without cropping (blur or letterbox above and below the picture). "
            "Only lower-third dialogue subtitles under the picture; nothing else on the footage. "
            "Audio structure: ACT 1 (opening, about 30%, never more than ~38%) = only the characters talking, crystal clear, NO song; "
            "ACT 2 = the hype song at full level over beat-cut action, no dialogue. The song must start once and never pop in and out between lines."
        )
        speech_crit = "speech_clarity (every spoken line clear, no music under act-1 dialogue, song never toggling in/out, no muddy mix)"
        cap_crit = "captions (subtitles real dialogue and in sync)"
        reject_bits = "logo/title card, cropped picture, muddy/inaudible dialogue, garbage captions, non-English hook/title, a different film"
    cap_ok = " except the intended neon story captions" if story_caps else ""
    if mode == "dialogue_drop":
        cap_ok = " except the intended dialogue captions under the speaker"
    # BiBi Nov 24 ref-edit techniques: intended style, not defects
    if os.environ.get("SKY_BANNER", "0") != "1":
        expected = no_banner_expected(expected)
    expected += (" Intended style effects (never a defect): a slow push-in (up to ~5%) on dialogue / slow shots, "
                 "quick zoom pushes with motion blur, a short shake on the hits, a tiny colour split and single-frame "
                 "light flashes on montage beats, and a split-second of silence with a rising sub-bass right before "
                 "the drop.")
    prompt = f"""You are the final quality judge for a YouTube Short (vertical 9:16, {dur:.1f}s) before it is published.
You get the finished video itself (watch it AND listen to it) plus an image of 8 frames sampled across it.
{expected}
Hook in the white bar: "{hook}"
Title: "{title}"
Description: "{description[:300]}"
Burned subtitles: "{subs}"
Measured audio: {json.dumps(ac)[:400]}

Score 0-10 each:
hook (scroll-stopping, specific to this clip, pure English, readable in 1s),
title (curiosity/emotion, character-focused, English, would you tap it),
{speech_crit},
shake (10 = steady; low if footage is jittery/handheld-shaky in a distracting way),
crop (10 = full uncropped frame; low if faces/heads are cut by a zoom or the picture is cropped),
length (pacing fits {dur:.0f}s; no dead air, no abrupt cut-off),
layout (white bar at the top ABOVE the uncropped frame, never covering it; picture vertically centered with blur above and below; nothing else written on the footage{cap_ok}),
clean_footage (no studio logo intro, title/date/rating card, watermark, or repeated shot; ANY streamer/studio
logo or corner bug - Netflix N / NETFLIX / SUBSCRIBE card, Crunchyroll, Prime Video, Disney+, HBO, Hulu, Aniplex, Toho,
channel watermark, show-title text - in ANY frame means clean_footage <= 2 and reject=true),
{cap_crit},
post_worthy (overall: would a top edit channel post this as is?).
Set reject=true for any clear hard failure ({reject_bits}) or if it is simply not post-worthy.
Return JSON: {{"scores": {{"hook": n, "title": n, "speech_clarity": n, "shake": n, "crop": n, "length": n,
"layout": n, "clean_footage": n, "captions": n, "post_worthy": n}}, "logos_seen": [str], "reject": bool, "reasons": [str],
"captions_are_lyrics": bool}}
captions_are_lyrics = true only if burned captions show song lyrics / sung words instead of what a character says.
logos_seen lists every logo/watermark/corner bug/brand text you saw anywhere (empty list if none). The faint see-through "SKYWALKER" glass text near the bottom centre is OUR OWN channel mark: never list it, never reject for it."""
    media = [p for p in (proxy, sheet) if p]
    out = gemini.generate_json(prompt, media, purpose="qc", temperature=0.1, timeout=150.0)
    if not isinstance(out, dict):
        return None
    sc = out.get("scores") or {}
    scores = {}
    for k in QC_KEYS:
        try:
            if sc.get(k) is not None:
                scores[k] = float(sc.get(k))
        except Exception:
            pass
    hard = {"speech_clarity": 5, "crop": 5, "layout": 5, "clean_footage": 9, "shake": 4, "hook": 5}
    if mode == "music_only":
        # Missing dialogue/subtitles is the point of a song-only edit.
        hard.pop("speech_clarity", None)
        skip = {"captions"}
    elif mode == "dialogue_bed":
        skip = set()
    elif mode == "dialogue_drop":
        skip = set()
        hard["captions"] = 5
    else:
        skip = set()
    low = [k for k, v in scores.items() if k not in skip and v < hard.get(k, 4)]
    if scores.get("post_worthy") is not None and scores["post_worthy"] < 6:
        low.append("post_worthy")
    logos = [str(x)[:80] for x in (out.get("logos_seen") or []) if str(x).strip() and not own_mark(x)]
    reasons = [str(r)[:200] for r in (out.get("reasons") or [])][:6]
    if logos or logo_mentioned([r for r in reasons if not own_mark(r)]):
        low.append("logo")
    lyr = out.get("captions_are_lyrics")
    if (lyr.strip().lower() == "true") if isinstance(lyr, str) else bool(lyr):
        low.append("captions_lyrics")
        reasons = ["captions show song lyrics, not the character's dialogue"] + reasons
    reject = bool(out.get("reject")) or bool(low)
    if logos:
        reasons = [f"logo seen: {', '.join(logos)[:160]}"] + reasons
    return {"pass": not reject, "scores": scores, "reasons": reasons[:6],
            "low": low, "logos_seen": logos, "watched_video": bool(proxy)}


_LOGO_WORDS = ("netflix", "crunchyroll", "prime video", "disney+", "hbo", "hulu", "aniplex", "toho", "watermark",
               "subscribe", "corner bug", "logo")
_NEG = ("no ", "without ", "free of ", "absence of ", "not ", "zero ")


def own_mark(text) -> bool:
    """Our own SKYWALKER glass logo (sky_logo.py) is never a third-party logo."""
    return "skywalker" in str(text or "").lower()


def logo_mentioned(reasons: list[str]) -> bool:
    """True if a QC reason reports a logo/watermark (e.g. 'Netflix Subscribe watermark in the first frames')."""
    for r in reasons or []:
        low = str(r).lower()
        for w in _LOGO_WORDS:
            i = low.find(w)
            while i >= 0:
                if not any(n in low[max(0, i - 24):i] for n in _NEG):
                    return True
                i = low.find(w, i + 1)
    return False
