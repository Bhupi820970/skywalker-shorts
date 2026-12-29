"""BiBi Dec 8 2026 (John Wick / Vinland Saga reference): many caption styles inside ONE video, the style changes
every line, words appear as they are spoken, key word in an accent colour + glow, centred, never on a face, R00 never."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import caption_rotation as CR
import ref_caption_styles as RS
import typo_caps as TC

LAY = {"plate_x": 0, "plate_y": 300, "plate_w": 1080, "plate_h": 1320}
LINES = ["Baba Yaga", "it was just a car", "a final gift from my wife", "and your son", "took that from me",
         "stole that from me", "killed that from me", "people keep asking if", "i haven't had an answer",
         "but now yeah", "i'm thinking i'm back", "human being like you", "it's a gold bracelet",
         "i don't deserve it", "just a dog", "you took everything", "now i'm back"]


def _groups():
    out, t = [], 0.3
    for ln in LINES:
        ws = ln.split()
        g = {"start": t, "end": t + 0.35 * len(ws) + 0.5,
             "words": [{"word": w, "s": t + 0.35 * j, "e": t + 0.35 * j + 0.3} for j, w in enumerate(ws)]}
        out.append(g)
        t = g["end"] + 0.05
    return out


def test_ten_styles_all_used_before_repeat_never_twice_in_a_row():
    assert len(RS.STYLES) == 10 and "R00" not in RS.STYLES
    seq = RS.sequence(40, "john-wick")
    assert sorted(seq[:10]) == sorted(RS.STYLES)
    assert all(a != b for a, b in zip(seq, seq[1:]))
    assert RS.sequence(15, "a") != RS.sequence(15, "b")      # every video gets its own mix


def test_default_style_is_the_reference_mix(monkeypatch):
    monkeypatch.delenv("CAPTION_STYLE", raising=False)
    monkeypatch.delenv("SKY_REF_CAPTIONS", raising=False)
    pat = CR.pick_style("action", "vid-1", {"cycle": [], "history": []})
    assert pat["id"] == "REF" and pat["per_line"] and pat["id"] in CR.ALLOWED
    monkeypatch.setenv("CAPTION_STYLE", "R00")
    assert CR.pick_style("action", "vid-1", {"cycle": [], "history": []})["id"] != "R00"


def test_events_change_style_every_line_centred_and_off_faces(tmp_path, monkeypatch):
    monkeypatch.delenv("CAPTION_STYLE", raising=False)
    face = (390, 520, 300, 360)
    pat = CR.pick_style("action", "vid-2", {"cycle": [], "history": []})
    ev = TC.make_events(_groups(), pat, LAY, lambda t: [face])
    assert len(ev) >= len(LINES) - 1
    styles = [e["style"] for e in ev]
    assert len(set(styles)) >= 9 and all(a != b for a, b in zip(styles, styles[1:]))
    for e in ev:
        assert e["look"] == "ref" and TC._overlap((e["x"], e["y"], e["w"], e["h"]), face) == 0
        assert abs(e["x"] + e["w"] / 2 - 540) <= 4                    # centred like the reference
        assert LAY["plate_y"] <= e["y"] and e["y"] + e["h"] <= LAY["plate_y"] + LAY["plate_h"]
        words = [w for l in e["lines"] for w in l["words"]]
        assert sum(w["key"] for w in words) >= 1                      # accent word(s) on every line
        assert all(w["s"] >= e["start"] - 0.01 for w in words)        # each word appears when it is spoken
    assert len({str(w["c"]) for e in ev for l in e["lines"] for w in l["words"] if w["key"]}) >= 3   # several accent colours
    TC.write_ass(ev, pat, tmp_path / "c.ass")
    txt = (tmp_path / "c.ass").read_text()
    assert "\\blur0" in txt and "\\fn" in txt and "\\blur6" not in txt   # sharp, no glow


def test_face_everywhere_means_no_caption_on_it():
    full = (0, 300, 1080, 1320)
    pat = {**CR.STYLES["REF"], "seed": "x"}
    ev = TC.make_events(_groups()[:3], pat, LAY, lambda t: [full], place=lambda bw, bh, lay, f, l: ((0, 300, bw, bh), "left"))
    assert ev == []


def test_remotion_overlay_has_the_reference_renderer():
    src = (ROOT / "remotion" / "src" / "SkyCaptions.tsx").read_text()
    assert "RefCaption" in src and "cap.look === 'ref'" in src
    for f in set(RS.FONT_FILES.values()):
        assert (ROOT / "remotion" / "public" / "fonts" / Path(f).name).exists(), f
