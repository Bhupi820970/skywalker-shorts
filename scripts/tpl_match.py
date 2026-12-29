"""Find each reference shot inside the original source (visual fingerprint match).
match(ref_mp4, tpl, src_mp4) -> list of shot-map items for tpl_render."""
import subprocess, json, numpy as np, cv2
FW, FH = 384, 216          # source analysis size
G = 24                     # fingerprint grid

def frames(path, fps, w, h, ss=0, t=None):
    cmd = ["ffmpeg", "-v", "error", "-ss", str(ss), "-i", path]
    if t: cmd += ["-t", str(t)]
    cmd += ["-vf", f"fps={fps},scale={w}:{h}:flags=area,format=gray", "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE); n = w * h
    while True:
        b = p.stdout.read(n)
        if len(b) < n: break
        yield np.frombuffer(b, np.uint8).reshape(h, w)
    p.wait()

def frames_bgr(path, w, h, ss=0):
    """One colour frame (BGR) at ss, for the colour check."""
    b = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(ss), "-i", path, "-frames:v", "1",
                        "-vf", f"scale={w}:{h}:flags=area,format=bgr24", "-f", "rawvideo", "-"], capture_output=True).stdout
    return np.frombuffer(b, np.uint8).reshape(h, w, 3) if len(b) == w * h * 3 else None

def mask_for(h):
    m = np.ones((G, G), np.float32)
    m[: int(G * 0.09)] = 0                 # title bar
    m[int(G * 0.50): int(G * 0.80)] = 0     # caption band
    return m

def fp(img, m, blur=True):
    if blur: img = cv2.GaussianBlur(img, (0, 0), 1.2)
    v = cv2.resize(img, (G, G), interpolation=cv2.INTER_AREA).astype(np.float32)
    v = v[m > 0]; v -= v.mean(); n = np.linalg.norm(v); return v / n if n > 1e-6 else v

def crops(W, H, aspect):
    out = []
    for s in (1.0, 0.86, 0.74, 0.62):
        ch = H * s; cw = ch * aspect
        if cw > W: cw = W; ch = cw / aspect
        for cx in np.linspace(cw / 2 / W, 1 - cw / 2 / W, 9):
            x0 = int(cx * W - cw / 2); y0 = int((H - ch) / 2)
            out.append((s, float(cx), x0, y0, int(cw), int(ch)))
    return out

def refine(ref, src, s, st, crop, flip, aspect, m, fps=24.0):
    d = min(1.6, s["t1"] - s["t0"]); _, cx, x0, y0, cw, ch = crop
    rv = [fp(f, m) for f in frames(ref, fps, 240, int(240 / aspect), ss=s["t0"], t=d)]
    a = max(0.0, st - 0.7); sv = []
    for f in frames(src, fps, FW, FH, ss=a, t=d + 1.4):
        c = f[y0:y0 + ch, x0:x0 + cw]
        if flip: c = np.ascontiguousarray(c[:, ::-1])
        sv.append(fp(c, m))
    if len(rv) < 3 or len(sv) < len(rv): return st
    R = np.stack(rv); S = np.stack(sv); best = (-9, st)
    for o in range(0, len(sv) - len(rv) + 1):
        sc = float((R * S[o:o + len(rv)]).sum(1).mean())
        if sc > best[0]: best = (sc, a + o / fps)
    return best[1]

def colour_check(ref, src, s, st, crop, flip):
    """Colour histogram agreement between the reference shot and the matched source moment (0..1)."""
    s_, cx, x0, y0, cw, ch = crop; d = s["t1"] - s["t0"]; vals = []
    for f in (0.3, 0.7):
        a = frames_bgr(ref, 240, 240, ss=s["t0"] + d * f)
        b = frames_bgr(src, FW, FH, ss=max(0.0, st + d * f))
        if a is None or b is None: continue
        b = b[y0:y0 + ch, x0:x0 + cw]
        if flip: b = b[:, ::-1]
        h = [cv2.calcHist([cv2.cvtColor(np.ascontiguousarray(x), cv2.COLOR_BGR2HSV)], [0, 1], None, [16, 8], [0, 180, 0, 256]) for x in (a, b)]
        for x in h: cv2.normalize(x, x)
        vals.append(cv2.compareHist(h[0], h[1], cv2.HISTCMP_CORREL))
    return float(np.mean(vals)) if vals else 0.0

def match(ref, tpl, src, log=print, fps=4.0, thr=0.68, only=None):
    RW, RH = tpl["size"]; aspect = RW / RH; m = mask_for(RH)
    shots = [s for s in tpl["shots"] if s["t0"] < tpl["outro"]["t0"] - 0.01]
    want = set(range(len(shots))) if only is None else set(only)
    # reference fingerprints: 3 samples per shot
    rf = []; meta = []
    for i, s in enumerate(shots):
        d = s["t1"] - s["t0"]
        if i not in want: continue
        for k, f in enumerate((0.3, 0.5, 0.7)):
            t = s["t0"] + d * f
            img = next(frames(ref, 1, 240, int(240 / aspect), ss=t, t=0.5), None)
            if img is None: continue
            rf.append(fp(img, m)); meta.append((i, k))
    R = np.stack(rf)                       # (n, D)
    cs = crops(FW, FH, aspect)
    best = {}                              # (shot,k) -> (score, t, crop_idx, flip)
    for fi, img in enumerate(frames(src, fps, FW, FH)):
        t = fi / fps
        img = cv2.GaussianBlur(img, (0, 0), 1.2); vecs = []
        for (s_, cx, x0, y0, cw, ch) in cs:
            c = img[y0:y0 + ch, x0:x0 + cw]
            vecs.append(fp(c, m, False)); vecs.append(fp(np.ascontiguousarray(c[:, ::-1]), m, False))
        S = R @ np.stack(vecs).T           # (n, 2*len(cs))
        j = S.argmax(1); sc = S[np.arange(len(R)), j]
        for r in np.nonzero(sc > thr - 0.1)[0]:
            key = meta[r]
            if sc[r] > best.get(key, (0,))[0]: best[key] = (float(sc[r]), t, int(j[r]) // 2, int(j[r]) % 2)
        if fi % 4000 == 0: log(f"M:{fi}")
    res = []
    for i, s in enumerate(shots):
        if i not in want: res.append(None); continue
        d = s["t1"] - s["t0"]
        cand = [(best[(i, k)], k) for k in range(3) if (i, k) in best]
        # need agreement: two samples within the same moment, or one very strong
        ok = None
        for (b, k) in sorted(cand, reverse=True):
            st = b[1] - d * (0.3, 0.5, 0.7)[k]
            agree = sum(1 for (b2, k2) in cand if abs((b2[1] - d * (0.3, 0.5, 0.7)[k2]) - st) < 1.0)
            if (agree >= 2 and b[0] > thr) or b[0] > thr + 0.22:
                ok = (b, st); break
        if ok:
            (sc, _, ci, flip), st = ok
            s_, cx, *_ = cs[ci]
            st = refine(ref, src, s, st, cs[ci], flip, aspect, m)
            cv_ = colour_check(ref, src, s, st, cs[ci], flip)
            if cv_ < 0.45:                  # dark-scene look-alike, wrong shot: reject (BiBi Dec 16)
                log(f"M:rej {i} {cv_:.2f}"); res.append(None); continue
            res.append({"src": src, "t": max(0.0, st), "cx": cx, "zoom": round(1 / s_, 3), "flip": bool(flip), "score": round(sc, 3)})
        else:
            res.append(None)
    return res
