import subprocess
from pathlib import Path

import pytest

import logo_guard
import sky_ai
import sky_logo


def test_box_bottom_centre_small_and_inside_guard():
    for W, H in [(1080, 1920), (2160, 3840)]:
        x, y, bw, bh, *_ = sky_logo.box(W, H)
        assert abs((x + bw / 2) - W / 2) <= 2
        assert bh / H < 0.04 and bw / W < 0.40
        x0, y0, x1, y1 = sky_logo.LOGO_BOX
        assert x0 * W <= x and (x + bw) <= x1 * W and y0 * H <= y and (y + bh) <= y1 * H


def test_more_transparent_than_vice_cartel():
    assert sky_logo.GLASS < 0.60 and sky_logo.EDGE < 0.38 and sky_logo.HEIGHT < 0.034


def test_own_mark_never_a_logo_hit():
    assert not logo_guard.real_hit("faint SKYWALKER text at bottom centre")
    assert logo_guard.real_hit("Netflix logo top right")
    assert sky_ai.own_mark("SKYWALKER watermark")
    assert not sky_ai.own_mark("Crunchyroll watermark")
    g = sky_logo.guard_box()
    assert g["t0"] < 0 and g["t1"] > 1e6


@pytest.mark.skipif(subprocess.run(["which", "ffmpeg"], capture_output=True).returncode != 0, reason="no ffmpeg")
def test_apply_keeps_size_and_duration(tmp_path):
    v = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=540x960:rate=30",
                    "-f", "lavfi", "-i", "sine", "-t", "1.5", "-pix_fmt", "yuv420p", "-shortest", str(v)], check=True)
    assert sky_logo.apply(v, tmp_path)
    assert sky_logo._wh(v) == (540, 960)
    assert abs(sky_logo._dur(v) - 1.5) < 0.25
