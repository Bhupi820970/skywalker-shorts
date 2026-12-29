"""Render a reference-style edit from a template (templates/*.json) and a shot map.
shot map item: {"src": path, "t": start_sec_in_src, "cx": 0..1 horizontal crop centre, "zoom": >=1} ; or {"src": ref_path, "t": ref_t, "ref": true}
Usage: tpl_render.py template.json shotmap.json audio.(wav|m4a) out.mp4"""
import json, os, subprocess, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT_DIR = os.path.join(ROOT, "fonts")

def sh(cmd): subprocess.run(cmd, check=True)

def ass_c(hexrgb, a=0):
    h = hexrgb.lstrip("#"); return f"&H{a:02X}{h[4:6]}{h[2:4]}{h[0:2]}"

def ts(t):
    t = max(0, t); h = int(t // 3600); m = int(t % 3600 // 60); s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"

def esc(t): return t.replace("{", "(").replace("}", ")")

def grade_vf(g):
    vf = [f"eq=contrast={g.get('contrast',1.1)}:saturation={g.get('saturation',1)}:brightness={g.get('brightness',0)}"]
    tint = g.get("tint")
    if tint == "teal_orange": vf.append("colorbalance=rs=-0.06:bs=0.08:rh=0.08:bh=-0.06")
    elif tint == "warm": vf.append("colorbalance=rs=0.05:bs=-0.05:rm=0.04:bm=-0.03")
    vf.append("unsharp=5:5:0.6")
    if g.get("vignette"): vf.append("vignette=PI/4.5")
    return ",".join(vf)

def shot_vf(W, H, d, cx, zoom, push, shake, flash, whip, flip=False, cy=0.5):
    z0 = max(1.0, zoom); p = push or 0.0
    vf = (["hflip"] if flip else []) + [f"scale='max({W}*{z0},iw*{H}*{z0}/ih)':'max({H}*{z0},ih*{W}*{z0}/iw)':flags=lanczos,setsar=1"]
    if p: vf.append(f"scale=w='trunc(iw*(1+{p}*t/{d:.3f})/2)*2':h='trunc(ih*(1+{p}*t/{d:.3f})/2)*2':eval=frame:flags=bicubic")
    sx = "+18*sin(t*47)" if shake else ""; sy = "+12*cos(t*39)" if shake else ""
    vf.append(f"crop={W}:{H}:x='max(0,min(iw-{W},iw*{cx}-{W}/2{sx}))':y='max(0,min(ih-{H},(ih-{H})*{cy}{sy}))'")
    vf.append("setsar=1")
    if whip: vf.append("gblur=sigma=18:steps=1:enable='lt(t,0.12)'")
    if flash: vf.append("fade=t=in:st=0:d=0.14:color=white")
    return ",".join(vf)

def yavg(path, t, d, vf=""):
    """Mean luma (0-255) of 3 frames inside [t, t+d] (after optional filter)."""
    import re
    vals = []
    for k in (0.2, 0.5, 0.8):
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t + d * k:.3f}", "-i", path, "-frames:v", "1",
                            "-vf", (vf + "," if vf else "") + "scale=320:-2,signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-",
                            "-f", "null", "-"], capture_output=True, text=True)
        m = re.search(r"YAVG=([\d.]+)", r.stdout)
        if m: vals.append(float(m.group(1)))
    return sum(vals) / len(vals) if vals else None

def match_eq(ref, s, m, d, gv):
    """Brightness/gamma so this shot looks as bright as the same shot in the reference (refs are already graded)."""
    if not ref or not os.path.exists(ref): return ""
    a = yavg(ref, s["t0"], d); b = yavg(m["src"], m["t"], d, gv)
    if a is None or b is None or b < 1: return ""
    g = max(0.6, min(2.2, (max(a, 4) / max(b, 4)) ** 0.85))          # gamma lifts shadows/mids without clipping highlights
    return f",eq=gamma={g:.3f}"

def word_steps(line):
    ws = line["text"].split(); return [ws[:k] + ["\x00"] + ws[k:] for k in range(1, len(ws) + 1)]

def line_text(line, words_shown, H, base):
    fs = int(base * line["size"] * 1.25 * 2.1)  # 1080-wide frame
    font = line.get("font") or None
    ws = line["text"].split()
    fs = min(fs, int(1000 / (max(1, len(line["text"])) * 0.66)))   # whole line always fits inside the frame
    vis = " ".join(ws[:words_shown]); hid = " ".join(ws[words_shown:])
    head = (f"{{\\fn{font}}}" if font else "") + f"{{\\fs{fs}}}"
    body = esc(vis) + (f"{{\\alpha&HFF&}} {esc(hid)}" if hid else "")
    return head + body

def build_ass(tpl, path):
    W, H = tpl["size"]; base = tpl.get("cap_size", 32) * 1.0
    font = tpl.get("font", "Montserrat")
    hdr = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Glow,{font},40,&H00FFFFFF,&H00FFFFFF,&H00FFFFFF,&H00000000,1,0,0,0,100,100,2,0,1,7,0,5,40,40,0,1
Style: Txt,{font},40,&H00F2F2F2,&H00F2F2F2,&H00101010,&H80000000,1,0,0,0,100,100,2,0,1,2.2,1.5,5,40,40,0,1
Style: Bar,Poppins,40,&H00000000,&H00000000,&H00FFFFFF,&H00FFFFFF,1,1,0,0,100,100,0,0,3,0,0,8,0,0,6,1
Style: Big,{font},120,&H00FFFFFF,&H00FFFFFF,&H00FFFFFF,&H00000000,1,0,0,0,100,100,4,0,1,8,0,5,20,20,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    def emit(t0, t1, lines, y, layer_glow=1, layer_txt=2):
        # each line positioned; glow layer (blurred coloured outline) + crisp text layer
        n = len(lines); gap = 0.066 * 1350
        for i, (ln, shown) in enumerate(lines):
            yy = y * H + (i - (n - 1) / 2) * gap * max(1.0, ln["size"])
            txt = line_text(ln, shown, H, base)
            pos = f"{{\\an5\\pos({W/2:.0f},{yy:.0f})}}"
            g = ln.get("glow") or ln["color"]
            ev.append(f"Dialogue: {layer_txt},{ts(t0)},{ts(t1)},Txt,,0,0,0,,{pos}{{\\1c{ass_c(ln['color'] if ln['color']!='#FFFFFF' else '#FFFFFF')}\\3c&H101010&}}{txt}")
    sc = tpl.get("speech_captions") if tpl.get("_landscape") else None
    if sc:   # BiBi Dec 16: small white words inside the picture bottom, each word appears when it is spoken
        cx, cy = W / 2, tpl["_cap_bottom"]; fs = 46
        for c in sc:
            ws = []
            for w, a, b in c["words"]:
                if b - a > 1.0: a = b - 0.7          # a word stretched over a pause: start it when it is actually said
                ws.append((esc(w.upper()), a, b))
            t1 = c["t1"]
            for k, (w, a, b) in enumerate(ws):
                # BiBi Dec 16: words only while the character speaks; gone in pauses
                e = min(ws[k + 1][1], b + 0.3) if k + 1 < len(ws) else min(t1, b + 0.35)
                if e <= a: continue
                vis = " ".join(x[0] for x in ws[:k + 1]); hid = " ".join(x[0] for x in ws[k + 1:])
                body = vis + (f"{{\\alpha&HFF&}} {hid}" if hid else "")
                ev.append(f"Dialogue: 2,{ts(a)},{ts(e)},Txt,,0,0,0,,{{\\an2\\pos({cx:.0f},{cy:.0f})\\fs{fs}\\bord3\\shad1\\1c&HFFFFFF&\\3c&H000000&\\q0}}{body}")
    for c in ([] if sc else tpl["captions"]):
        t0, t1, lines = c["t0"], c["t1"], c["lines"]
        if c.get("reveal", "word") == "none":
            emit(t0, t1, [(l, 99) for l in lines], c["y"]); continue
        if c.get("reveal") == "line":
            step = min(0.45, (t1 - t0) * 0.5 / max(1, len(lines)))
            for k in range(1, len(lines) + 1):
                a = t0 + (k - 1) * step; b = t0 + k * step if k < len(lines) else t1
                emit(a, b, [(l, 99 if j < k else 0) for j, l in enumerate(lines)], c["y"])
            continue
        allw = [(li, wi) for li, l in enumerate(lines) for wi in range(len(l["text"].split()))]
        reveal_t = min((t1 - t0) * 0.85, 0.42 * len(allw)); step = reveal_t / max(1, len(allw))
        for k in range(1, len(allw) + 1):
            a = t0 + (k - 1) * step; b = t0 + k * step if k < len(allw) else t1
            shown = []
            for li, l in enumerate(lines):
                cnt = sum(1 for (x, _) in allw[:k] if x == li); shown.append((l, cnt))
            emit(a, b, shown, c["y"])
    bt = None if tpl.get("_landscape") else tpl.get("big_title")
    if bt:
        btxt = esc(bt['text']).replace(' THE ', ' THE\\N', 1)
        fs = int(175 * 0.8); by = tpl.get("_big_y", 0.42) * H
        ev.append(f"Dialogue: 4,{ts(bt['t0'])},{ts(bt['t1'])},Big,,0,0,0,,{{\\an5\\pos({W/2:.0f},{by:.0f})\\fs{fs}\\bord2\\1c{ass_c(bt['color'])}\\3c&H000000&\\fad(120,200)}}{btxt}")
    tb = tpl.get("title_bar")
    if tb:
        fs = int(tb["h"] * 1350 * 0.62)
        ev.append(f"Dialogue: 5,{ts(0)},{ts(tpl['outro']['t0'])},Bar,,0,0,0,,{{\\an5\\pos({W/2:.0f},{tpl.get('_bar_top',0)+tb['h']*1350*0.5:.0f})\\fn{tb.get('font','Montserrat')}\\fs{fs}\\i0\\bord0\\1c&H000000&}}{esc(tb['text'])}")
    o = tpl["outro"]
    if not tpl.get("_landscape"): col = o.get("color", "#D8D8D8")
    fs = int((70 if o["style"] == "smoke_metal" else 60) * H / 1350)
    if not tpl.get("_landscape"): ev.append(f"Dialogue: 6,{ts(o['t0'])},{ts(tpl['duration'])},Glow,,0,0,0,,{{\\an5\\pos({W/2:.0f},{H*0.48:.0f})\\fs{fs}\\blur12\\3c{ass_c(col)}\\1c{ass_c(col)}\\fad(250,300)}}{o['text']}")
    if not tpl.get("_landscape"): ev.append(f"Dialogue: 7,{ts(o['t0'])},{ts(tpl['duration'])},Txt,,0,0,0,,{{\\an5\\pos({W/2:.0f},{H*0.48:.0f})\\fs{fs}\\1c&HFFFFFF&\\bord1\\fad(250,300)}}{o['text']}")
    open(path, "w").write(hdr + "\n".join(ev) + "\n")

LAND = os.environ.get("TPL_LANDSCAPE", "1") != "0"   # BiBi Dec 15: full landscape picture like Skywalker, nothing cut

def lift_eq(m, d):
    """Light touch only: lift a genuinely dark source a little, never darken."""
    b = yavg(m["src"], m["t"], d)
    if b is None or b >= 92: return ""
    return f",eq=gamma={min(1.6, (92 / max(b, 8)) ** 0.55):.3f}"

def main(tpl_p, map_p, audio, out, ref=None):
    tpl = json.load(open(tpl_p)); smap = json.load(open(map_p))
    if LAND:
        W, H = 1080, 1920; VW, VH = 1080, 608; top = (H - VH) // 2       # 16:9 band in the middle of a 9:16 frame
        end = tpl["outro"]["t0"]                                          # no "SKYWALKER" outro card
        bar_h = int(tpl["title_bar"]["h"] * 1350) if tpl.get("title_bar") else 0
        cap_y = (top + VH + 150) / H                                       # captions in the black area under the picture
        for c in tpl["captions"]: c["y"] = cap_y
        tpl.update(size=[W, H], _landscape=True, _big_y=(top - bar_h - 120) / H, _bar_top=top - bar_h, _cap_bottom=top + VH - 34)
        # BiBi Dec 16: bright HDR-style look, rich colour, open shadows - never dark
        gvf = ("eq=contrast=1.07:saturation=1.22:gamma=1.06,"
               "curves=master='0/0 0.12/0.15 0.5/0.56 0.85/0.9 1/1',unsharp=5:5:0.5")
    else:
        W, H = tpl["size"]; VW, VH = W, H; top = 0; end = tpl["duration"]; bar_h = 0
        gvf = grade_vf(tpl.get("grade", {}))
    tmp = tempfile.mkdtemp(prefix="tpl"); parts = []
    mfrom = tpl.get("montage_from", 1e9); flashes = set(round(x, 2) for x in tpl.get("flash_at", []))
    fx = tpl.get("montage_fx", {})
    for i, (s, m) in enumerate(zip(tpl["shots"], smap)):
        d = s["t1"] - s["t0"]; p = os.path.join(tmp, f"s{i:03d}.mp4")
        if s["t0"] >= tpl["outro"]["t0"] - 0.01:
            if LAND: continue
            sh(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c=0x0b0d10:s={W}x{H}:d={d:.3f}:r=30",
                "-vf", "noise=alls=18:allf=t,gblur=sigma=40,eq=brightness=0.04,vignette", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", p])
            parts.append(p); continue
        mont = s["t0"] >= mfrom - 0.01
        if LAND:   # hard cuts only: no push-in, shake, white flash or whip blur
            vf = (("hflip," if m.get("flip") else "") + f"scale={VW}:{VH}:force_original_aspect_ratio=decrease:flags=lanczos,"
                  f"pad={VW}:{VH}:(ow-iw)/2:(oh-ih)/2:black,setsar=1")      # whole picture, never cropped
        else:
            vf = shot_vf(W, H, d, m.get("cx", 0.5), m.get("zoom", 1.0),
                         0.0 if mont or m.get("ref") else tpl.get("push_in", 0.05),
                         mont and fx.get("shake"), (mont and fx.get("flash") and i % 2 == 0) or round(s["t0"], 2) in flashes,
                         mont and fx.get("whip"), m.get("flip", False), m.get("cy", 0.5))
        gv = gvf if not m.get("ref") else "unsharp=5:5:0.4"
        if LAND and not m.get("ref"): gv += lift_eq(m, d)
        sh(["ffmpeg", "-y", "-v", "error", "-ss", f"{m['t']:.3f}", "-i", m["src"], "-t", f"{d:.3f}", "-an",
            "-vf", f"{vf},{gv},fps=30,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", p])
        parts.append(p)
    lst = os.path.join(tmp, "l.txt"); open(lst, "w").write("".join(f"file '{p}'\n" for p in parts))
    cat = os.path.join(tmp, "cat.mp4"); sh(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", cat])
    ass = os.path.join(tmp, "c.ass"); build_ass(tpl, ass)
    v = "[0:v]" + (f"pad={W}:{H}:0:{top}:black," if LAND else "")
    if tpl.get("title_bar"):
        v += f"drawbox=x=0:y={top - bar_h if LAND else 0}:w=iw:h={bar_h if LAND else int(tpl['title_bar']['h']*H)}:color=white:t=fill:enable='lt(t,{tpl['outro']['t0']})',"
    v += f"subtitles='{ass}':fontsdir='{FONT_DIR}'[v]"
    af = f"afade=t=out:st={max(0, end - 1.2):.3f}:d=1.2"
    sh(["ffmpeg", "-y", "-v", "error", "-i", cat, "-i", audio, "-filter_complex", v + f";[1:a]{af}[a]",
        "-map", "[v]", "-map", "[a]", "-t", f"{end:.3f}",
        "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out])
    print("OK", out)

if __name__ == "__main__":
    main(*sys.argv[1:5])
