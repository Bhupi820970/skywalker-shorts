"""Plan = DATA only. Extract JSON from text, validate against schema, dedupe vs history. Never executed."""
import json, os, re
import jsonschema
from common import ROOT, norm

SCHEMA = json.load(open(os.path.join(ROOT, "schemas", "plan.schema.json")))
SCHEMA2 = json.load(open(os.path.join(ROOT, "schemas", "plan_v2.schema.json")))

def extract_json(text):
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    cands = [m.group(1)] if m else []
    s, e = text.find("{"), text.rfind("}")
    if s >= 0 and e > s:
        cands.append(text[s:e + 1])
    for c in cands:
        c = c.replace("\u201c", '"').replace("\u201d", '"').replace("\u2019", "'")
        try:
            return json.loads(c)
        except Exception:
            continue
    return None

GRADES = {
    "anime_vibrant_sharp": ",eq=contrast=1.10:saturation=1.35:gamma=0.97",
    "dark_teal_gold": ",eq=contrast=1.08:saturation=1.12:gamma=0.97,colorbalance=rs=0.05:bs=-0.06:rh=-0.04:bh=0.05",
    "icy_blue_dark": ",eq=contrast=1.10:saturation=0.85:brightness=-0.03,colorbalance=rs=-0.05:bs=0.07:rm=-0.03:bm=0.04",
    "muted_minimal": ",eq=contrast=1.03:saturation=0.75",
    "hdr_gaming": ",eq=contrast=1.15:saturation=1.30:gamma=0.95",
    "natural_clean": ",eq=contrast=1.03:saturation=1.05",
}

def normalize_v2(p):
    """v2 modular plan -> internal model used by fetch/render (data only)."""
    jsonschema.validate(p, SCHEMA2)
    src = {s["id"]: s for s in p["sources"]}
    ct = "series" if p["content_type"] in ("series", "anime", "cartoon") and any(s.get("episode") is not None for s in p["sources"]) else "movie"
    def ep(sid): return (src.get(sid) or {}).get("episode") if ct == "series" else None
    tl = sorted(p["timeline"], key=lambda b: b["order"])
    scenes, moments, montage = [], [], None
    for b in tl:
        if b["type"] == "dialogue_clip" and b.get("dialogue_start"):
            scenes.append({"block_order": b["order"], "episode": ep(b.get("source_id")), "dialogue_start_text": b["dialogue_start"],
                           "dialogue_end_text": b.get("dialogue_end") or b["dialogue_start"], "order": len(scenes) + 1,
                           "approx_time": b.get("approx_time"), "pad": b.get("pad_sec") or [0.7, 1.5],
                           "bracket_note": b.get("context_bracket_note"), "transition_out": b.get("transition_out"),
                           "frame_mode": b.get("frame_mode") or (p.get("layout") or {}).get("frame_mode"),
                           "crop_focus": b.get("crop_focus") or (p.get("layout") or {}).get("crop_focus") or "auto_face",
                           "max_clip_sec": b.get("max_clip_sec"), "post_hold_sec": b.get("post_dialogue_hold_sec")})
        elif b["type"] == "beat_montage" and montage is None:
            montage = b
            for c in b.get("overlay_voiceover_cues") or []:
                moments.append({"episode": ep(c.get("source_id")), "timestamp_or_dialogue": c.get("approx_time") or c["dialogue_start"],
                                "dialogue": c["dialogue_start"]})
            for sl in b.get("shot_list") or []:
                moments.append({"episode": ep(sl.get("source_id")), "timestamp_or_dialogue": sl["approx_time"], "hold_sec": sl.get("hold_sec"),
                                "slow_mo": sl.get("slow_mo"),
                                # BiBi Dec 18: never zoom / flash / strobe / glitch in his edits -> clean cut or crossfade only
                                "zoom": "none", "transition": "crossfade" if sl.get("transition") == "crossfade" else "cut",
                                "fx": "none"})
            ap = b.get("approx_time")
            if ap and not b.get("shot_list"):   # pull montage shots around this time (±window)
                hh, mm, ss = (int(x) for x in ap.split(":")); base = hh * 3600 + mm * 60 + ss
                for k in range(-3, 5):
                    t = max(0, base + k * 9)
                    moments.append({"episode": ep((b.get("source_ids") or [None])[0]), "timestamp_or_dialogue": f"{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}"})
    mode = p.get("mode") or "standard"
    if mode == "music_only":    # BiBi Dec 18: YT-anime style (scenes + beat montage on the song, no dialogue)
        if montage is None or not [m_ for m_ in moments if not m_.get("dialogue")]:
            raise ValueError("music_only plan needs a beat_montage with shot_list or approx_time")
        scenes = []
    elif not scenes: raise ValueError("v2 plan has no dialogue_clip")
    a = p["audio"]; ce = p.get("caption_engine") or {}; lay = p.get("layout") or {}; cg = p.get("color_grade") or {}
    fx = {"zoom_in_beat": "zoom_on_beat", "flash_on_kick": "beat_flash", "camera_shake": "zoom_on_beat", "zoom_shake": "zoom_on_beat",
          "velocity_ramp": "speed_ramp", "speed_ramp": "speed_ramp"}
    effects = sorted({fx[e] for e in (montage or {}).get("effects", []) if e in fx})
    hw = ce.get("highlight_words") or []
    hcol = {k.upper(): v for k, v in hw.items()} if isinstance(hw, dict) else {}
    hlist = list(hw.keys()) if isinstance(hw, dict) else list(hw)
    sea = next((s.get("season") for s in p["sources"] if s.get("season") is not None), None)
    return {
        "language_free": p.get("language_free") is True,
        "v": 2, "job_id": p["job_id"], "history_key": p["history_key"],
        "date": p["job_id"][-10:] if re.search(r"\d{4}-\d{2}-\d{2}$", p["job_id"]) else __import__("datetime").date.today().isoformat(),
        "content_type": ct, "kind": p["content_type"], "category": p.get("category"),
        # BiBi Dec 21: anime may use Japanese audio + English soft subtitles (ESUB) when no English-audio file exists
        "allow_jpn_esub": str(p.get("content_type") or "").lower() == "anime" or str(p.get("category") or "").lower() == "anime" or p.get("allow_jpn_esub") is True, "title": p["title"], "year": p.get("year"), "season": sea,
        "sources": p["sources"],
        "search_queries": [x.get("search_query") for x in p["sources"] if x.get("search_query")],
        "episodes": sorted({s["episode"] for s in p["sources"] if s.get("episode") is not None}) if ct == "series" else [],
        "scenes": scenes, "mode": mode,
        "flashback": {"present": montage is not None, "block_order": (montage or {}).get("order"), "moments": moments, "style": "fast_cuts" if (montage or {}).get("cut_on_beats", True) else "desaturated",
                      "start_at": "beat_drop", "duration_sec": (montage or {}).get("duration_sec"),
                      "title_cards": (montage or {}).get("title_cards") or [], "voiceover": True},
        "song": {"catalog_id": a["song_id"], "name": a.get("song_name"), "mood": a.get("song_mood"), "start_sec": a.get("song_start_sec"), "beat_drop_sec": a.get("beat_drop_sec")},
        "audio": {"dialogue_db": a.get("dialogue_vol_db") if a.get("dialogue_vol_db") is not None else -18,
                  "montage_db": a.get("montage_vol_db") if a.get("montage_vol_db") is not None else -3,
                  "drop_order": a.get("beat_drop_sync_block_order")},
        "caption": {"style": ce.get("style") or "serif_keyword_glow", "highlight_words": hlist, "highlight_colors": hcol, 
                    "fx": ce.get("caption_fx") or "minimal_pro", "hook_text": lay.get("pov_header_text") or "", "hook_sec": lay.get("pov_header_duration_sec") or 3.2},
        "effects": effects, "grade": cg.get("lut_preset") or "punchy_cinematic",
        "sharpen": cg.get("sharpen_strength") if cg.get("sharpen_strength") is not None else 0.6,
        "frame_mode": "zoom_crop" if lay.get("frame_mode") in ("fullscreen", "zoom_crop") else "landscape",   # default: full-width landscape, never cropped
        "top_hook": {"text": lay.get("top_bar_text") or lay.get("top_hook_text"), "style": lay.get("top_hook_style") or "white_box_above_video",
                     "duration": lay.get("top_hook_duration_sec") or "full_video"} if (lay.get("top_bar_text") or lay.get("top_hook_text")) else None,
        "publish_meta": p.get("publish_meta"), "background": "blur",   # BiBi Dec 21: Skywalker always uses the blurred video background
        "exact_cuts": p.get("exact_cuts") if isinstance(p.get("exact_cuts"), list) else None,
        "drop_grade": p.get("drop_grade") or (montage or {}).get("drop_grade"),
        "drop_grade_at_sec": p.get("drop_grade_at_sec") if p.get("drop_grade_at_sec") is not None else (montage or {}).get("drop_grade_at_sec"),
    }

def validate(plan):
    if "timeline" in plan:
        return normalize_v2(plan)
    if "job_id" in plan:
        if plan.get("v") == 2:
            if not isinstance(plan.get("title"), str) or not isinstance(plan.get("scenes"), list):
                raise ValueError("invalid normalized v2 plan")
            return plan
        return normalize_v2(plan)
    jsonschema.validate(plan, SCHEMA)
    orders = sorted(s["order"] for s in plan["scenes"])
    if orders != list(range(1, len(orders) + 1)):
        raise ValueError("scene order must be 1..n")
    if plan["content_type"] != "movie":
        if plan.get("season") is None or not plan.get("episodes"):
            raise ValueError("series needs season + episodes")
    return plan

def scene_keys(plan):
    if plan.get("history_key"): return [norm(plan["history_key"])]
    base = norm(plan["title"]) + "|" + str(plan.get("year") or "")
    return [base + "|" + str(s.get("episode") or "") + "|" + norm(s["dialogue_start_text"])[:60] for s in plan["scenes"]]

def is_duplicate(plan, history):
    done = set(history.get("scene_keys", []))
    return any(k in done for k in scene_keys(plan))

def add_history(plan, history):
    history.setdefault("scene_keys", []).extend(scene_keys(plan))
    history.setdefault("items", []).append({"date": plan["date"], "title": plan["title"], "year": plan.get("year"),
                                            "season": plan.get("season"), "episodes": plan.get("episodes", [])})
    return history
