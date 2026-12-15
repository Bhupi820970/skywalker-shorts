"""Template demo: fetch original source (vault first), match reference shots, render with reference audio.
Env: TPL_KEY (decrypts tpl-ref blob), ONLY (template name or empty = all)."""
import os, sys, json, glob, asyncio, subprocess
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tg_common import log, note
import tg_source as S, tpl_match as M, tpl_render as R
W = os.path.abspath("tplwork"); os.makedirs(W + "/out", exist_ok=True)
REF = W + "/ref"

def main():
    srcs = json.load(open(REF + "/sources.json"))
    state = S.jload(S.STATE, {}) if hasattr(S, "STATE") else {}
    only = os.environ.get("ONLY", "").strip()
    rep = {}
    for tp in sorted(glob.glob("templates/*.json")):
        tpl = json.load(open(tp)); name = tpl["name"]
        if only and only != name: continue
        ref = f"{REF}/{tpl['ref']}.mp4"; info = srcs[tpl["ref"]]; log(f"T:{name}")
        src = None
        try:
            src = asyncio.run(S.fetch_file(info, info.get("episode") or 1, state))
        except Exception as e: log(f"F:err {type(e).__name__}")
        if hasattr(S, "save_state"): S.save_state(state)
        else: json.dump(state, open("config/tg_source_state.json", "w"), indent=1)
        if src:
            v = os.path.join(W, f"src_{tpl['ref']}.mp4")      # light proxy for fast matching / cutting
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-map", "0:v:0", "-an", "-vf", "scale=-2:1080",
                            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "14", v], check=True)
            os.remove(src); src = v
            smap = M.match(ref, tpl, src, log=log)
        else:
            log("F:none"); smap = [{"src": ref, "t": s["t0"], "ref": True, "zoom": 1.1, "cy": 0.35}
                                   for s in tpl["shots"] if s["t0"] < tpl["outro"]["t0"] - 0.01]
        smap += [{} for s in tpl["shots"] if s["t0"] >= tpl["outro"]["t0"] - 0.01]
        hit = sum(1 for x in smap if x and not x.get("ref")); tot = sum(1 for x in smap if x)
        log(f"M:{name} {hit}/{tot}"); rep[name] = {"matched": hit, "total": tot,
            "fallback_at": [s["t0"] for s, x in zip(tpl["shots"], smap) if x.get("ref")]}
        mp = f"{W}/{name}.map.json"; json.dump(smap, open(mp, "w"))
        aud = f"{W}/{name}.m4a"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", ref, "-vn", "-c:a", "aac", "-b:a", "256k", aud], check=True)
        R.main(tp, mp, aud, f"{W}/out/demo-{name}.mp4")
        if src and os.path.exists(src): os.remove(src)
    json.dump(rep, open(W + "/out/report.json", "w"), indent=1); print(json.dumps(rep))

if __name__ == "__main__":
    main()
