"""Edit mode for a queue item: ALWAYS music_only.

Owner rule (Nov 18 2026): no character voice or dialogue anywhere, in any
format (action, love/romance, gta6, ...). The source audio is dropped
completely and only our song plays. Legacy overrides ("dialogue_bed",
"two_act") from old queue items, SKY_EDIT_MODE or --edit-mode are mapped
to music_only so no path can bring source speech back.
"""
from __future__ import annotations

import hashlib

MODE = "music_only"


def item_mode_bucket(item_id: str) -> int:
    """Stable 0-3 bucket from the queue item id (sha1, not Python hash())."""
    return int(hashlib.sha1((item_id or "").encode("utf-8")).hexdigest()[:8], 16) % 4


def dialogue_edit_wanted(item: dict | None, env: str | None = None) -> bool:
    """Dialogue-first ref edit (BiBi Nov 24 2026: "same as reference: starting m bolne ka, baad m edit wala").
    ONE switch: SKY_DIALOGUE_EDIT=1 makes it the default for every item (the pipeline falls back to the song-only
    edit when the source has no usable dialogue); an item can still opt out with "dialogue_edit": false.
    SKY_DIALOGUE_EDIT=0 turns it off everywhere. Unset: only items with "dialogue_edit": true."""
    v = (item or {}).get("dialogue_edit")
    flag = None if v is None else ((v.strip().lower() in ("1", "true", "yes")) if isinstance(v, str) else bool(v))
    env = (env or "").strip()
    if env == "0":
        return False
    if env == "1":
        return flag is not False
    return bool(flag)


def default_edit_mode(item_id: str, fmt: str | None = None) -> str:
    return MODE


def choose_edit_mode(item_id: str, override: str | None = None, *,
                     iconic_hook: bool = False, fmt: str | None = None) -> str:
    """Every format, every override: music_only (song only, no source audio)."""
    return MODE


# BiBi Dec 8 2026 (t633u): "phale badhiya line wale scenes, baad m last m flashback 9-10 seconds" - never the old
# "action first, someone talks in the middle, action again" edit. Only games and sports may still be song-only
# (their official clips often have no real conversation), everything else is dialogue-first or no video.
SONG_ONLY_PILLARS = frozenset({"game", "games", "gaming", "gta", "gta6", "sport", "sports", "esports"})
DIALOGUE_FIRST_MODES = frozenset({"two_act", "dialogue_drop"})


def song_only_allowed(item: dict | None, fmt: str | None = None) -> bool:
    it = item or {}
    if str(fmt or it.get("edit_format") or "").lower() == "gta6":
        return True
    if str(it.get("pillar") or "").lower() in SONG_ONLY_PILLARS:
        return True
    kind = str(it.get("content_kind") or "").lower()
    if any(k in kind for k in ("gameplay", "game trailer", "sports", "match highlight")):
        return True
    import re as _re
    tags = " ".join(str(t) for t in (it.get("tags") or []))
    blob = " ".join([tags, str(it.get("slug") or ""), str(it.get("words") or "")]).lower()
    return bool(_re.search(r"\b(gta ?(v|5|6|vi)?|gaming|gameplay|videogame|esports|nba|nfl|fifa|cricket|football)\b", blob))


def dialogue_first_required(item: dict | None, env: str | None = None, fmt: str | None = None) -> bool:
    return dialogue_edit_wanted(item, env) and not song_only_allowed(item, fmt)


def edit_order_problems(edl: list[dict] | None, act2_min: float = 9.0, act2_max: float = 10.4) -> list[str]:
    """What is wrong with a plan's ORDER (empty list = OK): it must open on dialogue (act 1), keep every dialogue
    shot before the montage (no talk in the middle of action), and end on ONE montage (act 2) of act2_min-act2_max s."""
    shots = [it for it in (edl or []) if float(it.get("visible") or 0) > 0 and it.get("act") in (1, 2)]
    bad = []
    if not shots or not any(it.get("act") == 1 for it in shots):
        return ["no dialogue act (song-only / action-only edit)"]
    if shots[0].get("act") != 1:
        bad.append("opens on action, not on the dialogue scene")
    first2 = next((i for i, it in enumerate(shots) if it.get("act") == 2), None)
    if first2 is None:
        bad.append("no ending montage after the dialogue")
    elif any(it.get("act") == 1 for it in shots[first2:]):
        bad.append("dialogue comes back after the montage started (action -> talk -> action)")
    a2 = sum(float(it.get("visible") or 0) for it in shots if it.get("act") == 2)
    if first2 is not None and not (act2_min - 0.35 <= a2 <= act2_max + 0.35):
        bad.append(f"ending montage {a2:.1f}s (want {act2_min:.0f}-{act2_max:.0f}s)")
    return bad


def result_edit_mode(r: dict | None) -> str:
    lay = (r or {}).get("layout") or {}
    return str(lay.get("edit_mode") or (r or {}).get("edit_mode") or "")
