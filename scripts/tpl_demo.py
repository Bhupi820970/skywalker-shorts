"""Template demo: every shot comes from original sources fetched through Telegram (vault first, then userbot).
Shots not in the main source -> Gemini names the episode/movie from a frame -> fetch it -> match.
Reference video is used ONLY for fingerprints + audio, never for footage.
Env: TPL_KEY (decrypt step), ONLY (template name or empty = all), MAX_EXTRA (extra fetches per template)."""
import os, sys, json, glob, asyncio, subprocess, hashlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tg_common import log, note, gemini_json
import tg_source as S, tpl_match as M, tpl_render as R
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

def guess(ref, shots, idx, main):
    """Ask Gemini which episode/movie each unmatched shot is from."""
    asks = {}
    for i in idx:
        s = shots[i]; im = f"{W}/q{i}.jpg"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{(s['t0']+s['t1'])/2:.2f}", "-i", ref, "-frames:v", "1", "-q:v", "3", im], check=True)
        prompt = (f"This frame is from a fan edit built mostly from {main['title']}"
                  + (f" season {main.get('season')} episode {main.get('episode')}" if main.get("type") != "movie" else f" ({main.get('year')})")
                  + ". Identify exactly which source it comes from (it may be a different episode/season or a different film). "
                  "Return JSON: {\"guesses\":[{\"title\":\"official English title\",\"year\":first-release-year-int,\"type\":\"movie|series\","
                  "\"season\":int-or-null,\"episode\":int-or-null,\"conf\":0-1}]} with your best 2 guesses, most likely first.")
        try: g = gemini_json(prompt, 0.2, images=[im]).get("guesses", [])[:2]
        except Exception: g = []
        for r, x in enumerate(g):
            if not x.get("title"): continue
            if x.get("type") == "series" and not (x.get("season") and x.get("episode")): continue
            info = {"title": x["title"], "year": x.get("year"), "type": x.get("type") or "movie",
                    "season": x.get("season"), "episode": x.get("episode")}
            k = skey(info); a = asks.setdefault(k, {"info": info, "score": 0.0, "shots": set()})
            a["score"] += float(x.get("conf") or 0.5) * (1.0 if r == 0 else 0.5); a["shots"].add(i)
    return sorted(asks.values(), key=lambda a: -a["score"])

def filler(src, n_need, used, dur):
    """Last resort: unused moments of the main source (never reference footage)."""
    out, t = [], dur * 0.12; step = max(6.0, dur * 0.76 / max(1, n_need * 2))
    while len(out) < n_need and t < dur * 0.9:
        if all(abs(t - u) > 8 for u in used): out.append(t); used.append(t)
        t += step
    return out

def main():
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
        main_src = fetch(info, state)
        if not main_src: rep[name] = {"error": "main source not found"}; continue
        keep.append(main_src)
        for i, x in enumerate(M.match(ref, tpl, main_src, log=log)):
            if x: smap[i] = x
        tried = {skey(info)}; extra = 0
        miss = [i for i, x in enumerate(smap) if not x]; log(f"M:main {len(shots)-len(miss)}/{len(shots)}")
        if miss:
            for a in guess(ref, shots, miss, info):
                miss = [i for i, x in enumerate(smap) if not x]
                if not miss or extra >= MAX_EXTRA: break
                k = skey(a["info"])
                if k in tried or not (a["shots"] & set(miss)): continue
                tried.add(k); extra += 1
                p = fetch(a["info"], state)
                if not p: continue
                got = 0
                for i, x in enumerate(M.match(ref, tpl, p, log=log, only=miss)):
                    if x: smap[i] = x; got += 1
                log(f"M:extra {k} +{got}")
                if got: keep.append(p)
                else: os.remove(p)
                df = subprocess.run(["df", "--output=avail", "-B1G", W], capture_output=True, text=True).stdout.split()[-1]
                if int(df) < 12: log("D:low"); break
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
        if miss:
            dur = float(S.probe(main_src)["format"]["duration"])
            used = [x["t"] for x in smap if x and x["src"] == main_src]
            for i, t in zip(miss, filler(main_src, len(miss), used, dur)):
                smap[i] = {"src": main_src, "t": t, "cx": 0.5, "zoom": 1.0, "filler": True}
        full = smap + [{} for s in tpl["shots"] if s["t0"] >= tpl["outro"]["t0"] - 0.01]
        rep[name] = {"shots": len(shots), "exact": sum(1 for x in smap if x and not x.get("filler")),
                     "filler_at": [shots[i]["t0"] for i, x in enumerate(smap) if x and x.get("filler") and not x.get("ext")],
                     "extended": sum(1 for x in smap if x and x.get("ext")),
                     "extra_fetched": extra}
        log(f"M:{name} {rep[name]['exact']}/{len(shots)}")
        mp = f"{W}/{name}.map.json"; json.dump(full, open(mp, "w"))
        aud = f"{W}/{name}.m4a"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", ref, "-vn", "-c:a", "aac", "-b:a", "256k", aud], check=True)
        try: R.main(tp, mp, aud, f"{W}/out/demo-{name}.mp4", ref)
        except Exception as e: rep[name]["render_error"] = str(e)[-300:]; log("R:err")
        for p in keep:
            if os.path.exists(p): os.remove(p)
    json.dump(rep, open(W + "/out/report.json", "w"), indent=1)
    S.save_and_backup()
    from tg_common import NOTES
    json.dump(NOTES, open(W + "/notes.json", "w"), indent=1, default=str)

if __name__ == "__main__":
    main()
