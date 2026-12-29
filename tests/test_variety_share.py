from datetime import datetime, timedelta, timezone

import variety

IST = timezone(timedelta(hours=5, minutes=30))


def _ctx(cats):
    base = datetime(2026, 12, 12, 6, 30, tzinfo=IST)
    return [{"id": f"x{i}", "dt": base - timedelta(days=1, hours=3 * i), "franchise": f"f{i}", "category": c}
            for i, c in enumerate(cats)]


def test_anime_and_movie_beat_cartoon_when_cartoon_heavy():
    ctx = _ctx(["cartoon", "cartoon", "movie", "cartoon", "anime", "movie", "cartoon", "movie"])
    dt = datetime(2026, 12, 12, 13, 30, tzinfo=IST)
    pa = variety.penalty("newanime", "anime", dt, ctx)
    pm = variety.penalty("newmovie", "movie", dt, ctx)
    pc = variety.penalty("newcartoon", "cartoon", dt, ctx)
    assert pa < pc and pm < pc


def test_share_penalty_zero_under_target():
    assert variety.share_penalty("anime", _ctx(["movie", "cartoon", "movie", "tv"])) == 0.0
    assert variety.share_penalty("cartoon", _ctx(["anime", "movie", "cartoon"])) > 0
