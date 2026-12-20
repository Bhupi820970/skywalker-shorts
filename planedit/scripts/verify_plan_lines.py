#!/usr/bin/env python3
"""Pre-queue plan-lines check (offline, no Telegram, no secrets).

Usage:
  python3 scripts/verify_plan_lines.py PLAN.json [SUBS.srt|SUBS.ass|SUBS.json] [--opensubtitles] [--json]

Checks every planned dialogue line (dialogue_start_text / dialogue_end_text; raw v2 timeline dialogue_clip blocks too)
against the real subtitles BEFORE a Telegram run is queued, and prints match scores plus the closest real subtitle
lines when a planned line is paraphrased or missing. Music-only / language-free / dialogue-free plans skip the check.
Exit code: 0 = all lines found (or skipped), 1 = at least one line paraphrased/missing, 2 = bad input / no subtitles.
Plans and subtitles are data only: parsed, never executed."""
import os, sys, re, json, difflib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from common import norm, is_language_free

MATCH_MIN = 85      # >= : line found
CLOSE_MIN = 60      # >= : paraphrased / close, below: missing


def _ts(t):
    m = re.fullmatch(r"\s*(?:(\d+):)?(\d{1,2}):(\d{2})(?:[.,](\d+))?\s*", str(t))
    if not m:
        return None
    h, mi, se, fr = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(se) + (float("0." + fr) if fr else 0.0)


def _clean(t):
    t = re.sub(r"\{[^}]*\}|<[^>]+>", "", str(t or ""))
    return re.sub(r"\s+", " ", t.replace("\\N", " ").replace("\\n", " ")).strip()


def parse_srt_text(raw):
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8-sig", "replace")
    raw = raw.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    out = []
    for blk in re.split(r"\n\s*\n", raw):
        ls = [x.strip() for x in blk.split("\n") if x.strip()]
        ti = next((i for i, l in enumerate(ls) if "-->" in l), None)
        if ti is None:
            continue
        a_, b_ = ls[ti].split("-->", 1)
        a, b = _ts(a_.strip()), _ts(b_.strip().split()[0] if b_.strip() else "")
        txt = _clean(" ".join(ls[ti + 1:]))
        if a is not None and txt:
            out.append((a, b if b is not None else a, txt))
    return sorted(out, key=lambda x: x[0])


def parse_ass_text(raw):
    out, fmt = [], None
    for line in raw.replace("\r\n", "\n").split("\n"):
        if line.startswith("Format:") and fmt is None and "Start" in line:
            fmt = [x.strip().lower() for x in line[7:].split(",")]
        elif line.startswith("Dialogue:"):
            parts = line[9:].split(",", (len(fmt) - 1) if fmt else 9)
            try:
                if fmt:
                    a = _ts(parts[fmt.index("start")].strip()); b = _ts(parts[fmt.index("end")].strip()); txt = parts[fmt.index("text")]
                else:
                    a, b, txt = _ts(parts[1].strip()), _ts(parts[2].strip()), parts[-1]
            except (ValueError, IndexError):
                continue
            txt = _clean(txt)
            if a is not None and txt:
                out.append((a, b if b is not None else a, txt))
    return sorted(out, key=lambda x: x[0])


def load_subs(path):
    raw = open(path, "rb").read()
    low = path.lower()
    if low.endswith(".json"):
        data = json.loads(raw.decode("utf-8-sig", "replace"))
        if isinstance(data, dict):
            data = data.get("subs") or data.get("lines") or data.get("cues") or []
        out = []
        for e in data:
            if isinstance(e, (list, tuple)) and len(e) >= 3:
                out.append((float(e[0]), float(e[1]), _clean(e[2])))
            elif isinstance(e, dict):
                a = e.get("start", e.get("t0", 0)); b = e.get("end", e.get("t1", a))
                a = _ts(a) if isinstance(a, str) else float(a); b = _ts(b) if isinstance(b, str) else float(b)
                t = _clean(e.get("text", e.get("line", "")))
                if t:
                    out.append((a or 0.0, b or 0.0, t))
        return sorted([x for x in out if x[2]], key=lambda x: x[0])
    txt = raw.decode("utf-8-sig", "replace")
    if low.endswith((".ass", ".ssa")) or "[Events]" in txt[:4000]:
        return parse_ass_text(txt)
    return parse_srt_text(txt)


def plan_lines(plan):
    """[(order, which, text, episode)] for every planned dialogue line, raw v2 or normalized."""
    out = []
    if isinstance(plan.get("timeline"), list):
        n = 0
        for b in sorted([b for b in plan["timeline"] if isinstance(b, dict)], key=lambda b: b.get("order", 0)):
            if b.get("type") != "dialogue_clip":
                continue
            n += 1
            st = str(b.get("dialogue_start") or "").strip()
            en = str(b.get("dialogue_end") or "").strip()
            if st:
                out.append((n, "start", st))
            if en and norm(en) != norm(st):
                out.append((n, "end", en))
        return out
    for s in sorted([s for s in (plan.get("scenes") or []) if isinstance(s, dict)], key=lambda s: s.get("order", 0)):
        st = str(s.get("dialogue_start_text") or "").strip()
        en = str(s.get("dialogue_end_text") or "").strip()
        if st:
            out.append((s.get("order"), "start", st))
        if en and norm(en) != norm(st):
            out.append((s.get("order"), "end", en))
    return out


def best_match(lines, text):
    """best score over windows of 1-3 consecutive cues + the closest window text"""
    try:
        from rapidfuzz import fuzz
        ratio = lambda a, b: fuzz.ratio(a, b)
        partial = lambda a, b: fuzz.partial_ratio(a, b)
    except Exception:
        ratio = lambda a, b: difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() * 100
        def partial(a, b):
            if len(a) > len(b):
                a, b = b, a
            best = 0.0
            for i in range(0, max(1, len(b) - len(a) + 1)):
                best = max(best, difflib.SequenceMatcher(None, a, b[i:i + len(a)], autojunk=False).ratio() * 100)
            return best
    c = norm(text)
    best = (0.0, None)
    for i in range(len(lines)):
        for k in (1, 2, 3):
            if i + k > len(lines):
                break
            txt = norm(" ".join(l[2] for l in lines[i:i + k]))
            if not txt:
                continue
            sc = partial(c, txt) if len(c) < len(txt) else ratio(c, txt)
            if sc > best[0]:
                best = (sc, (i, i + k - 1))
    closest = " ".join(l[2] for l in lines[best[1][0]:best[1][1] + 1]) if best[1] else ""
    at = lines[best[1][0]][0] if best[1] else None
    return round(float(best[0]), 1), closest, at


def verify(plan, lines):
    rows = []
    for order, which, text in plan_lines(plan):
        sc, closest, at = best_match(lines, text)
        status = "found" if sc >= MATCH_MIN else ("paraphrased" if sc >= CLOSE_MIN else "missing")
        rows.append({"scene": order, "which": which, "planned": text, "score": sc, "status": status,
                     "closest": closest, "closest_at_sec": None if at is None else round(at, 2)})
    return rows


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    flags = {a for a in argv if a.startswith("--")}
    if not args:
        print(__doc__); return 2
    try:
        raw = open(args[0], encoding="utf-8-sig").read()
        plan = json.loads(raw)
    except Exception as e:
        print(f"PL:badplan:{type(e).__name__}"); return 2
    if is_language_free(plan) and not plan_lines(plan):
        print("PL:skip:language_free"); return 0
    if is_language_free(plan):
        print("PL:skip:language_free"); return 0
    lines, src = [], None
    if len(args) > 1:
        try:
            lines = load_subs(args[1]); src = "file"
        except Exception as e:
            print(f"PL:badsubs:{type(e).__name__}"); return 2
    elif "--opensubtitles" in flags:
        try:
            import opensubtitles as OS
            from plan_tools import validate
            try:
                p2 = validate(plan)
            except Exception:
                p2 = plan
            lines = OS.fetch_subs(p2) or []; src = "opensubtitles"
        except Exception as e:
            print(f"PL:os:{type(e).__name__}"); return 2
    if not lines:
        print("PL:nosubs"); return 2
    rows = verify(plan, lines)
    bad = [r for r in rows if r["status"] != "found"]
    if "--json" in flags:
        print(json.dumps({"subs_source": src, "subs_cues": len(lines), "lines": rows, "ok": not bad}, ensure_ascii=False, indent=1))
    else:
        print(f"PL:cues={len(lines)} lines={len(rows)}")
        for r in rows:
            t = "" if r["closest_at_sec"] is None else f" @ {int(r['closest_at_sec'] // 60)}:{int(r['closest_at_sec'] % 60):02d}"
            print(f"  scene {r['scene']} {r['which']}: {r['status']} score={r['score']} | planned: {r['planned']}")
            if r["status"] != "found":
                print(f"      closest real line{t}: {r['closest']}")
        print("PL:ok" if not bad else f"PL:bad={len(bad)}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
