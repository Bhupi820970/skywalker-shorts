"""Find every reference shot inside the full source movie, robust to zoom/crop, colour grade, glow text and mirroring.
No API: a local CLIP image model picks candidate seconds, SIFT feature matching (RANSAC) verifies the exact frame,
then a 24 fps pass picks the exact start frame. Same output format as tpl_match.match()."""
import subprocess, numpy as np, cv2, os
GW, GH = 480, 270           # stored source frames (grey) for SIFT
SFPS = 2.0                  # stored frames per second
CFPS = 1.0                  # CLIP frames per second
_sift = cv2.SIFT_create(nfeatures=900)
_bf = cv2.BFMatcher(cv2.NORM_L2)

def _clip():
    import torch, open_clip
    torch.set_num_threads(max(1, os.cpu_count() or 2))
    m, _, pre = open_clip.create_model_and_transforms("ViT-B-32", pretrained="laion2b_s34b_b79k")
    m.eval(); return m, pre, torch

def _embed(m, pre, torch, imgs):
    from PIL import Image
    out = []
    with torch.no_grad():
        for i in range(0, len(imgs), 64):
            x = torch.stack([pre(Image.fromarray(cv2.cvtColor(a, cv2.COLOR_BGR2RGB))) for a in imgs[i:i + 64]])
            e = m.encode_image(x); e = e / e.norm(dim=-1, keepdim=True); out.append(e.numpy().astype(np.float32))
    return np.concatenate(out) if out else np.zeros((0, 512), np.float32)

def _frame(path, t, w, h, grey=False):
    b = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0, t):.3f}", "-i", path, "-frames:v", "1",
                        "-vf", f"scale={w}:{h}:flags=area,format={'gray' if grey else 'bgr24'}", "-f", "rawvideo", "-"], capture_output=True).stdout
    n = w * h * (1 if grey else 3)
    return None if len(b) < n else np.frombuffer(b[:n], np.uint8).reshape((h, w) if grey else (h, w, 3))

def _feats(img):
    k, d = _sift.detectAndCompute(img, None)
    return (np.float32([p.pt for p in k]) if k else np.zeros((0, 2), np.float32)), d

def _inliers(fa, fb):
    (ka, da), (kb, db) = fa, fb
    if da is None or db is None or len(da) < 8 or len(db) < 8: return 0
    ms = _bf.knnMatch(da, db, k=2)
    good = [m[0] for m in ms if len(m) == 2 and m[0].distance < 0.78 * m[1].distance]
    if len(good) < 8: return len(good) // 3
    A = np.float32([ka[g.queryIdx] for g in good]); B = np.float32([kb[g.trainIdx] for g in good])
    M, inl = cv2.estimateAffinePartial2D(A, B, method=cv2.RANSAC, ransacReprojThreshold=4.0)
    return int(inl.sum()) if inl is not None else 0

def _ref_img(ref, t, RW, RH):
    w = 400; h = int(w * RH / RW)
    a = _frame(ref, t, w, h)
    if a is None: return None, None
    g = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
    g[: int(h * 0.09)] = 0                          # title bar
    return a, g

def locate(ref, tpl, src, log=print, only=None):
    RW, RH = tpl["size"]
    shots = [s for s in tpl["shots"] if s["t0"] < tpl["outro"]["t0"] - 0.01]
    want = list(range(len(shots))) if only is None else sorted(only)
    # reference samples: 3 per shot (colour for CLIP, grey+flipped grey for SIFT)
    samp = []
    for i in want:
        s = shots[i]; d = s["t1"] - s["t0"]
        for f in ((0.5,) if d < 0.5 else (0.25, 0.5, 0.75)):
            a, g = _ref_img(ref, s["t0"] + d * f, RW, RH)
            if a is None: continue
            samp.append({"i": i, "off": d * f, "col": a[int(a.shape[0] * 0.09):], "f": _feats(g), "ff": _feats(np.ascontiguousarray(g[:, ::-1]))})
    m, pre, torch = _clip()
    R = _embed(m, pre, torch, [x["col"] for x in samp])
    # one pass over the whole source: grey frames for SIFT at 2 fps, CLIP crops at 1 fps
    cmd = ["ffmpeg", "-v", "error", "-i", src, "-vf", f"fps={SFPS},scale={GW}:{GH}:flags=area,format=bgr24", "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE); n = GW * GH * 3
    grey, best, batch, bt = [], np.full((len(samp), 0), -1.0, np.float32), [], []
    sims = []; times = []
    def flush():
        if not batch: return
        E = _embed(m, pre, torch, batch)                # (k*3, 512)
        S = (R @ E.T).reshape(len(samp), -1, 3).max(2)  # best crop per frame
        sims.append(S); times.extend(bt); batch.clear(); bt.clear()
    fi = 0
    step = int(round(SFPS / CFPS))
    while True:
        b = p.stdout.read(n)
        if len(b) < n: break
        img = np.frombuffer(b, np.uint8).reshape(GH, GW, 3)
        grey.append(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
        if fi % step == 0:
            cw = int(GH * 0.9)                           # portrait-ish crops: centre wide, centre tight, full
            x0 = (GW - cw) // 2; tw = int(GH * 0.55 * 0.9); tx = (GW - tw) // 2; ty = int(GH * 0.2)
            batch += [img, img[:, x0:x0 + cw], img[ty:ty + int(GH * 0.55), tx:tx + tw]]; bt.append(fi / SFPS)
            if len(batch) >= 192: flush()
        fi += 1
        if fi % 3000 == 0: log(f"L:{int(fi / SFPS)}s")
    p.wait(); flush()
    if not sims: return [None] * len(shots)
    S = np.concatenate(sims, 1); T = np.array(times)
    log(f"L:scan {len(grey)} frames")
    fc = {}
    def feats(j):
        if j not in fc: fc[j] = _feats(grey[j])
        return fc[j]
    res = [None] * len(shots)
    for i in want:
        idx = [k for k, x in enumerate(samp) if x["i"] == i]
        if not idx: continue
        cands = []
        for k in idx:
            top = np.argsort(-S[k])[:14]
            cands += [(float(T[t]) - samp[k]["off"], float(S[k, t])) for t in top]
        # verify each candidate start with SIFT on all samples of this shot (both mirror states)
        scored = []
        seen = []
        for st, cs in sorted(cands, key=lambda x: -x[1]):
            if any(abs(st - q) < 0.6 for q in seen): continue
            seen.append(st); tot = [0, 0]
            for k in idx:
                for fl, key in ((0, "f"), (1, "ff")):
                    bestk = 0
                    for dj in (-1, 0, 1):
                        j = int(round((st + samp[k]["off"]) * SFPS)) + dj
                        if 0 <= j < len(grey): bestk = max(bestk, _inliers(samp[k][key], feats(j)))
                    tot[fl] += bestk
            fl = int(tot[1] > tot[0])
            scored.append((tot[fl] / len(idx), cs, st, fl))
        if not scored: continue
        scored.sort(reverse=True)
        inl, cs, st, fl = scored[0]
        ok = inl >= 14 or (inl >= 9 and cs >= 0.82)
        log(f"L:{i} inl={inl:.0f} clip={cs:.2f} t={st:.1f} {'ok' if ok else 'rej'}")
        if not ok: continue
        # exact start frame: 24 fps around the found moment, SIFT on the middle sample
        k = idx[len(idx) // 2]; key = "ff" if fl else "f"
        a = max(0.0, st + samp[k]["off"] - 0.7)
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{a:.3f}", "-i", src, "-t", "1.4", "-vf",
                              f"fps=24,scale={GW}:{GH}:flags=area,format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
        fr = [np.frombuffer(raw[q:q + GW * GH], np.uint8).reshape(GH, GW) for q in range(0, len(raw) - GW * GH + 1, GW * GH)]
        if fr:
            sc = [_inliers(samp[k][key], _feats(f)) for f in fr]
            q = int(np.argmax(sc))
            if sc[q] >= inl * 0.8: st = a + q / 24.0 - samp[k]["off"]
        res[i] = {"src": src, "t": max(0.0, st), "cx": 0.5, "zoom": 1.0, "flip": bool(fl), "score": round(float(inl), 1)}
    return res

def pin(ref, tpl, i, clip, guess, log=print):
    """A plan-file second can be a little off. `clip` is the source cut from (ts - win) to (ts + d + win);
    find the exact frame where reference shot i starts inside it. Returns offset in seconds inside clip (or guess)."""
    RW, RH = tpl["size"]; s = tpl["shots"][i]; d = s["t1"] - s["t0"]
    samp = []
    for f in ((0.5,) if d < 0.5 else (0.25, 0.5, 0.75)):
        a, g = _ref_img(ref, s["t0"] + d * f, RW, RH)
        if a is not None: samp.append((d * f, _feats(g), _feats(np.ascontiguousarray(g[:, ::-1]))))
    if not samp: return guess, 0, False
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", clip, "-vf", f"fps=8,scale={GW}:{GH}:flags=area,format=gray",
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    fr = [np.frombuffer(raw[q:q + GW * GH], np.uint8).reshape(GH, GW) for q in range(0, len(raw) - GW * GH + 1, GW * GH)]
    if not fr: return guess, 0, False
    F = [None] * len(fr)
    def ft(j):
        if F[j] is None: F[j] = _feats(fr[j])
        return F[j]
    best = (-1, guess, 0)
    for j in range(len(fr)):            # candidate start = frame j minus first sample offset
        st = j / 8.0 - samp[0][0]
        if st < -0.2: continue
        tot = [0, 0]
        for off, fa, fb in samp:
            k = int(round((st + off) * 8))
            if 0 <= k < len(fr):
                g = ft(k); tot[0] += _inliers(fa, g); tot[1] += _inliers(fb, g)
        fl = int(tot[1] > tot[0]); sc = tot[fl] / len(samp)
        if sc > best[0]: best = (sc, st, fl)
    sc, st, fl = best
    ok = sc >= 12
    if ok:   # exact frame at 24 fps
        off, fa, fb = samp[len(samp) // 2]; key = fb if fl else fa
        a = max(0.0, st + off - 0.3)
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{a:.3f}", "-i", clip, "-t", "0.6", "-vf",
                              f"fps=24,scale={GW}:{GH}:flags=area,format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
        f2 = [np.frombuffer(raw[q:q + GW * GH], np.uint8).reshape(GH, GW) for q in range(0, len(raw) - GW * GH + 1, GW * GH)]
        if f2:
            v = [_inliers(key, _feats(f)) for f in f2]; q = int(np.argmax(v))
            if v[q] >= sc * 0.8: st = a + q / 24.0 - off
    log(f"PIN:{i} sc={sc:.0f} off={st - guess:+.2f} {'ok' if ok else 'keep'}")
    return (max(0.0, st) if ok else guess), sc, bool(fl) if ok else False
