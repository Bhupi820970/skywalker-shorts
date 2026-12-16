"""Template demo: every shot comes from original sources fetched through Telegram (vault first, then userbot).
PLAN MODE (no API anywhere): each template shot may carry "src" (key into template["sources"], default "main")
and "ts" (exact second in that source). Such shots are cut exactly there. Shots without "ts" are matched
against every source the template lists. No Gemini, no random filler.
Reference video is used ONLY for fingerprints + audio, never for footage.
Env: TPL_KEY (decrypt step), ONLY (template name or empty = all), MAX_EXTRA (extra fetches per template)."""
import os, sys, json, glob, asyncio, subprocess, hashlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tg_common import log, note
import tg_source as S, tpl_match as M, tpl_render as R, tpl_locate as L, tpl_sync as Y
W = os.path.abspath("tplwork"); os.makedirs(W + "/out", exist_ok=True)
REF = W + "/ref"; MAX_EXTRA = int(os.environ.get("MAX_EXTRA", "8"))

def skey(i): return hashlib.sha1(json.dumps([i.get("title"), i.get("season"), i.get("episode")]).encode()).hexdigest()[:8]

def fetch(info, state):
    try:
        p = asyncio.run(S.fetch_file(info, info.get("episode") if info.get("type") != "movie" else None, state))
    except Exception as e:
        log(f"F:err {type(e).__name__}"); note(fetch_err=str(e)[:200]); p = None
    json.dump(state, open(S.STATE, "w"), indent=1)
    if p:
        q = f"{W}/s_{skey(info)}{os.path.splitext(p)[1]}"; os.replace(p, q); p = q
    log(f"F:{skey(info)} {'ok' if p else 'none'}"); return p

async def _stream_cut(si, jobs, state):
    import tgstream
    r = await S.fetch_file(si, si.get("episode") if si.get("type") != "movie" else None, state, want_msg=True)
    if not r: return []
    c, m = r
    try:
        ext = os.path.splitext(getattr(m.file, "name", None) or "x.mkv")[1] or ".mkv"
        return await tgstream.cut_many(c, m, jobs, ext)
    finally:
        await c.disconnect()

def main():
    os.makedirs(os.path.dirname(S.STATE), exist_ok=True)
    srcs = json.load(open(REF + "/sources.json"))
    state = S.jload(S.STATE, {})
    try: asyncio.run(S.ledger_restore(state))
    except Exception: log("L:rx")
    only = os.environ.get("ONLY", "").strip(); rep = {}
    for tp in sorted(glob.glob("templates/*.json")):
        tpl = json.load(open(tp)); name = tpl["name"]
        if only and only != name: continue
        ref = f"{REF}/{tpl['ref']}.mp4"; info = srcs[tpl["ref"]]; log(f"T:{name}")
        shots = [s for s in tpl["shots"] if s["t0"] < tpl["outro"]["t0"] - 0.01]
        smap = [None] * len(shots); keep = []
        plan_srcs = {"main": info}; plan_srcs.update(tpl.get("sources") or {})
        paths = {}
        if tpl.get("srt") and os.environ.get("SYNC", "1") != "0":   # exact dialogue seconds from the movie's own audio
            try:
                si = plan_srcs["main"]
                Y.sync(si, tpl, shots, lambda: S.fetch_file(si, si.get("episode") if si.get("type") != "movie" else None, state, want_msg=True), W, log=log)
                json.dump(state, open(S.STATE, "w"), indent=1)
            except Exception as e: log(f"Y:err {type(e).__name__} {str(e)[:150]}"); note(sync_err=str(e)[:200])
        # FAST PATH: a source whose every shot already has an exact second is never downloaded whole;
        # only those seconds are pulled from Telegram (tgstream). Telegram caps non-Premium speed, so this is minutes not hours.
        for k, si in plan_srcs.items():
            idx = [i for i, s in enumerate(shots) if s.get("src", "main") == k]
            if not idx or any(shots[i].get("ts") is None for i in idx): continue
            # plan seconds can be a little off: pull a safety window (win sec before and after) and pin the exact frame inside it
            wins = {i: float(shots[i].get("win", 0) or 0) for i in idx}
            jobs = [(max(0.0, float(shots[i]["ts"]) - wins[i]), shots[i]["t1"] - shots[i]["t0"] + 0.15 + 2 * wins[i], f"{W}/{name}_{k}_{i:03d}.mp4") for i in idx]
            try:
                made = set(asyncio.run(_stream_cut(si, jobs, state)))
            except Exception as e:
                log(f"S:err {type(e).__name__}"); note(stream_err=str(e)[:200]); made = set()
            if os.environ.get("KEEP_CLIPS") == "1" and made:   # save the cut windows once, so exact frames can be fixed into the plan file
                try:
                    tb = f"{W}/out/clips-{name}-{k}.tar"; subprocess.run(["tar", "-cf", tb, "-C", W, *[os.path.basename(x) for x in sorted(made)]], check=True)
                    subprocess.run("gh release view tpl-clips >/dev/null 2>&1 || gh release create tpl-clips --title tpl-clips --notes 'cut windows' --prerelease", shell=True, timeout=120)
                    subprocess.run(["gh", "release", "upload", "tpl-clips", tb, "--clobber"], timeout=1200); os.remove(tb); log("U:clips")
                except Exception as e: log(f"U:clips-x {type(e).__name__}")
            for i, (_, _, out) in zip(idx, jobs):
                if out in made:
                    s = shots[i]; a0 = jobs[idx.index(i)][0]; off, fl = float(s["ts"]) - a0, bool(s.get("flip", False))
                    if wins[i] > 0:
                        try:
                            off, _, f2 = L.pin(ref, tpl, i, out, off, log=log); fl = fl or f2
                        except Exception as e: log(f"PIN:err {type(e).__name__}")
                    smap[i] = {"src": out, "t": round(off, 3), "cx": float(s.get("cx", 0.5)), "zoom": float(s.get("zoom", 1.0)), "flip": fl,
                               "score": 9.0, "plan": True, "key": k, "ts0": round(a0 + off, 3)}
            json.dump(state, open(S.STATE, "w"), indent=1)
            log(f"S:{k} {sum(1 for i in idx if smap[i])}/{len(idx)}")
        for k, si in plan_srcs.items():
            if all(smap[i] for i, s in enumerate(shots) if s.get("src", "main") == k) and \
               (k != "main" or all(smap)): continue          # everything from this source already cut: no full download
            p = fetch(si, state)
            if p: paths[k] = p; keep.append(p)
            else: log(f"F:missing {k}"); note(missing_source=k)
        if not paths and not all(smap): rep[name] = {"error": "sources not found"}; continue
        main_src = paths.get("main"); extra = len(paths)
        for i, s in enumerate(shots):
            if not smap[i] and s.get("ts") is not None and paths.get(s.get("src", "main")):
                smap[i] = {"src": paths[s.get("src", "main")], "t": float(s["ts"]),
                           "cx": float(s.get("cx", 0.5)), "zoom": float(s.get("zoom", 1.0)), "flip": bool(s.get("flip", False)), "score": 9.0, "plan": True}
        log(f"P:plan {sum(1 for x in smap if x)}/{len(shots)}")
        for k, p in paths.items():
            miss = [i for i, x in enumerate(smap) if not x]
            if not miss: break
            for i, x in enumerate(L.locate(ref, tpl, p, log=log, only=miss)):
                if x and not smap[i]: smap[i] = x
            log(f"M:{k} {len(shots)-len([i for i, x in enumerate(smap) if not x])}/{len(shots)}")
        # never the same source moment twice: keep the stronger match, the other is re-filled below
        for i in range(len(smap)):
            for j in range(i):
                a, b = smap[i], smap[j]
                if a and b and a["src"] == b["src"] and abs(a["t"] - b["t"]) < 1.2 and not (i == j + 1 and abs((b["t"] + shots[j]["t1"] - shots[j]["t0"]) - a["t"]) < 0.4):
                    if a.get("score", 0) > b.get("score", 0): smap[j] = None
                    else: smap[i] = None; break
        # no random filler: continue the neighbouring matched shot (same character, same scene)
        def taken(src, t, d, me):
            return any(x and k != me and x["src"] == src and t < x["t"] + (shots[k]["t1"] - shots[k]["t0"]) and x["t"] < t + d for k, x in enumerate(smap))
        for _ in range(3):
            for i in [i for i, x in enumerate(smap) if not x]:
                d = shots[i]["t1"] - shots[i]["t0"]
                for k, off in ((i - 1, None), (i + 1, None)):
                    if 0 <= k < len(smap) and smap[k] and not smap[k].get("filler"):
                        nb = smap[k]; dk = shots[k]["t1"] - shots[k]["t0"]
                        t = nb["t"] + dk if k < i else nb["t"] - d
                        if t >= 0 and not taken(nb["src"], t, d, i):
                            smap[i] = dict(nb, t=round(t, 2), filler=True, ext=True); break
        miss = [i for i, x in enumerate(smap) if not x]
        if miss: log(f"X:unplanned {[shots[i]['t0'] for i in miss]}"); note(unplanned=[shots[i]["t0"] for i in miss])
        for i in miss:   # never stop: continue the previous shot's moment (same scene), never a random cut
            j = i - 1
            while j >= 0 and not smap[j]: j -= 1
            if j < 0:
                j = next(k for k, x in enumerate(smap) if x); smap[i] = dict(smap[j], t=max(0.0, smap[j]["t"] - (shots[i]["t1"] - shots[i]["t0"])), ext=True)
            else:
                smap[i] = dict(smap[j], t=smap[j]["t"] + (shots[j]["t1"] - shots[j]["t0"]), ext=True)
        full = smap + [{} for s in tpl["shots"] if s["t0"] >= tpl["outro"]["t0"] - 0.01]
        rep[name] = {"shots": len(shots), "exact": sum(1 for x in smap if x and not x.get("filler")), "unplanned_at": [shots[i]["t0"] for i in miss],
                     "filler_at": [shots[i]["t0"] for i, x in enumerate(smap) if x and x.get("filler") and not x.get("ext")],
                     "extended": sum(1 for x in smap if x and x.get("ext")),
                     "extra_fetched": extra}
        log(f"M:{name} {rep[name]['exact']}/{len(shots)}")
        mp = f"{W}/{name}.map.json"; json.dump(full, open(mp, "w"))
        inv = {v: k for k, v in paths.items()}   # plan file record: which source + exact second for every shot
        json.dump({"sources": plan_srcs, "shots": [dict(t0=shots[i]["t0"], t1=shots[i]["t1"], src=x.get("key") or inv.get(x.get("src"), "main"),
                   ts=round(x.get("ts0", x["t"]), 2), cx=x.get("cx", 0.5), zoom=x.get("zoom", 1.0), flip=bool(x.get("flip", False)), how=("plan" if x.get("plan") else "ext" if x.get("ext") else "match"))
                   for i, x in enumerate(smap)]}, open(f"{W}/out/plan-{name}.json", "w"), indent=1)
        aud = f"{W}/{name}.m4a"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", ref, "-vn", "-c:a", "aac", "-b:a", "256k", aud], check=True)
        try: R.main(tp, mp, aud, f"{W}/out/demo-{name}.mp4", ref)
        except Exception as e: rep[name]["render_error"] = str(e)[-300:]; log("R:err")
        for p in keep:
            if os.path.exists(p): os.remove(p)
        # upload this template's plan + demo right away (a later timeout must not lose them)
        try:
            subprocess.run("gh release view tpl-demo >/dev/null 2>&1 || gh release create tpl-demo --title tpl-demo --notes 'template demos' --prerelease", shell=True, timeout=120)
            up = [f for f in (f"{W}/out/plan-{name}.json", f"{W}/out/demo-{name}.mp4") if os.path.exists(f)]
            if up: subprocess.run(["gh", "release", "upload", "tpl-demo", *up, "--clobber"], timeout=900); log(f"U:{name}")
        except Exception: log("U:x")
    json.dump(rep, open(W + "/out/report.json", "w"), indent=1)
    S.save_and_backup()
    from tg_common import NOTES
    json.dump(NOTES, open(W + "/notes.json", "w"), indent=1, default=str)

if __name__ == "__main__":
    main()
