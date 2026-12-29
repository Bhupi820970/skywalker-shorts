import scene_precheck as sp


def _run(n_distinct, n_dupes=0, n_text=0, short=0):
    spans, frames, t = [], {}, 0.0
    kinds = ["d%d" % i for i in range(n_distinct)] + ["d0"] * n_dupes + ["text"] * n_text
    for k in kinds:
        spans.append((t, t + 2.0)); frames[round(t + 1.0, 3)] = k; t += 2.0
    for _ in range(short):
        spans.append((t, t + 0.3)); frames[round(t + 0.15, 3)] = "s%d" % t; t += 0.3
    detect = lambda f: ["text_overlay"] if f == "text" else []
    return sp.evaluate(spans, frames, detect, lambda f: f, lambda a, b: a == b)


def test_enough_distinct_passes():
    assert _run(12)["reason"] == ""


def test_duplicates_do_not_count():
    i = _run(8, n_dupes=10)
    assert i["distinct"] == 8 and i["reason"]


def test_text_and_short_shots_excluded():
    i = _run(11, n_text=5, short=9)
    assert i["clean"] == 11 and i["shots"] == 16 and i["reason"]


def test_subtitle_rows_catches_sparse_centred_lines():
    import scene_precheck as sp
    line = (0.42, 0.86, 0.16, 0.04)  # centred, one line high, same baseline
    hits = [(36, [line]), (37, [line]), (106, [line]), (268, [line])]
    assert sp.subtitle_rows(hits, 300) == 3


def test_subtitle_rows_ignores_signs_nameplates_and_end_cards():
    import scene_precheck as sp
    plate = (0.42, 0.86, 0.16, 0.04)
    hits = [(t, [plate]) for t in range(14, 31)]                       # nameplate on screen 17 s
    hits += [(50, [(0.10, 0.80, 0.30, 0.04)])]                          # off-centre sign
    hits += [(80, [(0.45, 0.80, 0.10, 0.20)])]                          # tall blob, not a line
    hits += [(120, [(0.42, 0.95, 0.16, 0.04)]), (200, [(0.42, 0.75, 0.16, 0.04)])]  # different rows
    hits += [(t, [plate]) for t in (290, 292, 294)]                     # end card in the tail
    assert sp.subtitle_rows(hits, 300) == 1
