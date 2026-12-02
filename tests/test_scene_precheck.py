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
