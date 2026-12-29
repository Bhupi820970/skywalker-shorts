"""Auto-discovery: official-only, trailer skip, logo skip, never unofficial."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))
import discover_links as d
import submit_link

IST = timezone(timedelta(hours=5, minutes=30))


def test_official_match_is_strict():
    official = d.official_names(ROOT)
    assert d.is_known_official("Universal Pictures", official=official)
    assert d.is_known_official("GKIDS Films", official=official)
    assert d.is_known_official("GKIDS Films", official=official)
    assert d.is_known_official("Warner Bros. Pictures", official=official)
    assert d.is_known_official("Aniplex USA", official=official)
    assert d.is_known_official("Prime Video", official=official)
    assert not d.is_known_official("Anime Recaps", official=official)
    assert not d.is_known_official("UniversalFanClips", official=official)
    assert not d.is_known_official("Best Scene Clips", official=official)
    assert not d.is_known_official("", official=official)
    # A verified-looking unknown name is still rejected
    assert not d.is_known_official("Verified Film Uploads", official=official)


def test_stamped_official_channels_are_marked_but_still_official():
    official = d.official_names(ROOT)
    assert d.is_known_official("Crunchyroll", official=official)
    assert d.is_stamped_channel("Crunchyroll")
    assert d.is_stamped_channel("Muse Asia")
    assert d.is_stamped_channel("Ani-One Asia")
    assert not d.is_stamped_channel("Universal Pictures")
    assert not d.is_stamped_channel("GKIDS Films")


def test_filter_drops_trailers_and_unofficial():
    official = {"universalpictures", "gkidsfilms", "warnerbrospictures"}
    entries = [
        {"id": "yt:tr", "url": "https://www.youtube.com/watch?v=trailer12",
         "title": "Official Trailer", "channel": "Universal Pictures", "handle": "", "duration": 120},
        {"id": "yt:fan", "url": "https://www.youtube.com/watch?v=fanclip99",
         "title": "Fight scene no logo", "channel": "Anime Recaps", "handle": "", "duration": 40},
        {"id": "yt:ok", "url": "https://www.youtube.com/watch?v=officialok",
         "title": "Official fight scene", "channel": "GKIDS Films", "handle": "", "duration": 45},
        {"id": "yt:short", "url": "https://www.youtube.com/watch?v=tooshort1",
         "title": "Official scene", "channel": "Universal Pictures", "handle": "", "duration": 8},
    ]
    kept = d.filter_official_candidates(entries, official=official, deny=set(), seen=set())
    urls = [c["url"] for c in kept]
    assert urls == ["https://www.youtube.com/watch?v=officialok"]
    assert not kept[0]["stamped"]


def test_logo_skips_to_next_official_never_unofficial():
    cands = [
        {"url": "https://www.youtube.com/watch?v=logoclip1", "channel": "Universal Pictures",
         "title": "Scene 1", "id": "yt:logo", "stamped": False},
        {"url": "https://www.youtube.com/watch?v=cleanclip1", "channel": "GKIDS Films",
         "title": "Scene 2", "id": "yt:clean", "stamped": False},
        {"url": "https://www.youtube.com/watch?v=fanclip01", "channel": "Anime Recaps",
         "title": "Clean fan upload", "id": "yt:fan", "stamped": False},
    ]

    def check(url):
        if "logoclip1" in url:
            return d.SampleResult(False, "logo/watermark")
        return d.SampleResult(True)

    pick, skipped = d.pick_clean_official(cands, check=check)
    assert pick is not None
    assert "cleanclip1" in pick["url"]
    assert any(s.get("skip") == "logo/watermark" for s in skipped)
    assert all("fanclip" not in (s.get("url") or "") or s.get("skip") for s in skipped)

    # Only a logo'd official clip + a clean unofficial: accept nothing
    only = [cands[0], cands[2]]
    pick2, _ = d.pick_clean_official(only, check=check)
    assert pick2 is None


def test_stamped_channel_is_skipped_for_another_official():
    cands = [
        {"url": "https://www.youtube.com/watch?v=crunchy01", "channel": "Crunchyroll",
         "title": "Official scene", "id": "yt:cr", "stamped": True},
        {"url": "https://www.youtube.com/watch?v=netflix01", "channel": "Universal Pictures",
         "title": "Official scene", "id": "yt:nf", "stamped": False},
    ]
    calls = []

    def check(url):
        calls.append(url)
        return d.SampleResult(True)

    pick, skipped = d.pick_clean_official(cands, check=check)
    assert pick["url"].endswith("netflix01")
    assert "crunchy01" not in calls  # no need to sample a known logo-burn channel
    assert any("logo-burn" in (s.get("skip") or "") for s in skipped)


def test_discovery_queues_accepted_link(tmp_path, monkeypatch):
    monkeypatch.setenv("SKY_ROOT", str(tmp_path))
    (tmp_path / "queue").mkdir()
    (tmp_path / "results").mkdir()
    (tmp_path / "links").mkdir()
    (tmp_path / "config").mkdir()
    (tmp_path / "links" / "requests.json").write_text(json.dumps({"requests": []}))
    req = {
        "slug": "vinlandsaga",
        "words": "VINLAND SAGA",
        "hook": "Why Thorfinn dropped his daggers forever",
        "title": "Vinland Saga",
        "official_channels": ["Universal Pictures"],
        "search_queries": ["Vinland Saga official scene clip"],
        "x_handles": [],
        "x_urls": [],
    }
    official_url = "https://www.youtube.com/watch?v=officialvs1"
    fan_url = "https://www.youtube.com/watch?v=fanuploadvs"
    logo_url = "https://www.youtube.com/watch?v=logoclipvs"

    def collect(_req):
        return d.filter_official_candidates([
            {"id": "yt:logo", "url": logo_url, "title": "Official scene",
             "channel": "Universal Pictures", "handle": "", "duration": 50},
            {"id": "yt:fan", "url": fan_url, "title": "Official scene no logo",
             "channel": "Anime Recaps", "handle": "", "duration": 50},
            {"id": "yt:ok", "url": official_url, "title": "Official fight scene",
             "channel": "GKIDS Films", "handle": "", "duration": 50},
        ], official=d.official_names(ROOT), deny=set(), seen=set())

    def check(url):
        if "logoclipvs" in url:
            return d.SampleResult(False, "logo/watermark")
        return d.SampleResult(True)

    # Pin "now" so the next free official slot is deterministic (20:30)
    now = datetime(2026, 11, 17, 16, 0, tzinfo=IST)
    monkeypatch.setattr(submit_link, "next_free_slot", lambda root, min_ahead_hours=3, **k: "2026-11-17T20:30:00+05:30")
    out = d.run_discovery(
        tmp_path, max_accept=2, dry_run=False,
        topics=[req], collect=collect, check=check,
    )
    assert out["queued_ids"] == ["20261117-2030-vinlandsaga"]
    assert official_url in out["accepted"][0]["url"]
    queued = json.loads((tmp_path / "queue" / "2026-11-17.json").read_text())
    assert queued[0]["source_url"] == official_url
    assert queued[0]["content_kind"] == "best scene"
    assert "trailer" not in queued[0]["fallback_asset"]
    reqs = json.loads((tmp_path / "links" / "requests.json").read_text())["requests"]
    assert reqs[-1]["status"] == "queued"
    assert reqs[-1]["url"] == official_url
    # second run must not queue the same official URL again
    out2 = d.run_discovery(
        tmp_path, max_accept=2, dry_run=False,
        topics=[req], collect=collect, check=check,
    )
    assert out2["queued_ids"] == []
    assert not any("fanuploadvs" in (a.get("url") or "") for a in out["accepted"])


def test_max_accept_and_dry_run(tmp_path, monkeypatch):
    (tmp_path / "queue").mkdir()
    (tmp_path / "results").mkdir()
    (tmp_path / "links").mkdir()
    (tmp_path / "links" / "requests.json").write_text(json.dumps({"requests": []}))

    def collect(req):
        slug = req["slug"]
        return [{
            "id": f"yt:{slug}",
            "url": f"https://www.youtube.com/watch?v={slug}clip12",
            "title": "Official scene",
            "channel": "Universal Pictures",
            "handle": "",
            "duration": 40,
            "stamped": False,
        }]

    topics = [
        {"slug": "titleone", "words": "TITLE ONE", "hook": "Why this warrior put the sword down",
         "title": "Title One", "official_channels": ["Universal Pictures"], "search_queries": [],
         "x_handles": [], "x_urls": []},
        {"slug": "titletwo", "words": "TITLE TWO", "hook": "Why the hero walked into the fire",
         "title": "Title Two", "official_channels": ["Universal Pictures"], "search_queries": [],
         "x_handles": [], "x_urls": []},
    ]
    out = d.run_discovery(
        tmp_path, max_accept=1, dry_run=True,
        topics=topics, collect=collect, check=lambda u: d.SampleResult(True),
    )
    assert len(out["accepted"]) == 1
    assert out["queued_ids"] == []
    assert list((tmp_path / "queue").glob("*.json")) == []


def test_rockstar_is_official():
    official = d.official_names(ROOT)
    assert d.is_known_official("Rockstar Games", official=official)
    assert d.is_known_official("Rockstar Games", "rockstargames", official=official)


def test_gta6_seeds_only_after_launch(monkeypatch):
    from datetime import datetime, timezone
    import edit_format
    used = set()
    monkeypatch.setattr(edit_format, "gta6_has_launched", lambda now=None, root=None: False)
    seeds = d._format_seed_topics(ROOT, used)
    assert any(t.get("edit_format") == "love" or t.get("pillar") == "romance" for t in seeds)
    assert not any(t.get("edit_format") == "gta6" for t in seeds)
    dropped = d._drop_unlaunched_gta(
        seeds + [{"slug": "gta6", "words": "GTA 6", "edit_format": "gta6"}],
        ROOT,
    )
    assert all("gta" not in (t.get("slug") or "") for t in dropped)

    monkeypatch.setattr(edit_format, "gta6_has_launched", lambda now=None, root=None: True)
    seeds2 = d._format_seed_topics(ROOT, set())
    assert any(t.get("edit_format") == "gta6" for t in seeds2)
    gta = next(t for t in seeds2 if t.get("edit_format") == "gta6")
    assert "Rockstar Games" in gta["official_channels"]
    assert any("gameplay" in q.lower() for q in gta["search_queries"])
    assert all("trailer" not in q.lower() for q in gta["search_queries"])


def test_filter_drops_sub_1080_keeps_next_official():
    official = {"universalpictures", "gkidsfilms"}
    entries = [
        {"id": "yt:low", "url": "https://www.youtube.com/watch?v=lowres7201",
         "title": "Official scene 720p", "channel": "Universal Pictures", "handle": "",
         "duration": 40, "width": 1280, "height": 720},
        {"id": "yt:ok", "url": "https://www.youtube.com/watch?v=official1080",
         "title": "Official fight scene", "channel": "GKIDS Films", "handle": "",
         "duration": 45, "width": 1920, "height": 1080},
        {"id": "yt:fan", "url": "https://www.youtube.com/watch?v=fan1080xx",
         "title": "Fight scene 4k", "channel": "Anime Recaps", "handle": "",
         "duration": 40, "width": 3840, "height": 2160},
    ]
    kept = d.filter_official_candidates(entries, official=official, deny=set(), seen=set())
    urls = [c["url"] for c in kept]
    assert urls == ["https://www.youtube.com/watch?v=official1080"]


def test_pick_clean_skips_720_and_takes_next_official_1080():
    cands = [
        {"url": "https://www.youtube.com/watch?v=lowres7201", "channel": "Universal Pictures",
         "title": "Scene 1", "id": "yt:low", "stamped": False, "width": 1280, "height": 720},
        {"url": "https://www.youtube.com/watch?v=official1080", "channel": "GKIDS Films",
         "title": "Scene 2", "id": "yt:ok", "stamped": False, "width": 1920, "height": 1080},
    ]
    pick, skipped = d.pick_clean_official(cands, check=lambda url: d.SampleResult(True))
    assert pick is not None
    assert "official1080" in pick["url"]
    assert any(s.get("skip", "").startswith("below 1080p") for s in skipped)


def test_filter_drops_explicit_official_clip():
    official = {"universalpictures"}
    entries = [
        {"id": "yt:sex", "url": "https://www.youtube.com/watch?v=explicit001",
         "title": "Official uncensored sex scene", "channel": "Universal Pictures", "handle": "",
         "duration": 40, "width": 1920, "height": 1080},
        {"id": "yt:cute", "url": "https://www.youtube.com/watch?v=officialcute",
         "title": "Official romance scene almost-kiss", "channel": "Universal Pictures", "handle": "",
         "duration": 40, "width": 1920, "height": 1080},
    ]
    kept = d.filter_official_candidates(entries, official=official, deny=set(), seen=set())
    urls = [c["url"] for c in kept]
    assert urls == ["https://www.youtube.com/watch?v=officialcute"]


def test_collect_candidates_tries_x_before_youtube():
    official = {"gkidsfilms", "universalpictures"}
    order = []

    def x_search(handle, title, n=6):
        order.append(("x", handle, title))
        return [{
            "id": "x:111", "url": "https://x.com/GKIDSFilms/status/111",
            "title": "Suzume official scene", "channel": "GKIDS Films",
            "handle": "GKIDSFilms", "duration": 40, "width": 1920, "height": 1080,
            "platform": "x",
        }]

    def yt(query, n=6):
        order.append(("yt", query))
        return [{
            "id": "yt:abc", "url": "https://www.youtube.com/watch?v=officialabc",
            "title": "Suzume official scene", "channel": "GKIDS Films",
            "handle": "", "duration": 45, "width": 1920, "height": 1080,
            "platform": "youtube",
        }]

    req = {"words": "SUZUME", "slug": "suzume", "x_handles": ["GKIDSFilms"],
           "official_channels": ["GKIDS Films"],
           "search_queries": ["SUZUME official scene clip"]}
    kept = d.collect_candidates(
        req, official, set(), yt=yt, x_profile=lambda h, n=8: [],
        x_search=x_search, probe=lambda u: None,
    )
    assert order[0][0] == "x"
    assert any(k[0] == "yt" for k in order)
    assert kept[0]["url"].startswith("https://x.com/")
    stats = d.collect_candidates.last_x_stats
    assert stats["x_total"] >= 1
    assert stats["x_pass_1080"] >= 1


def test_x_720p_does_not_pass_1080_floor_in_filter():
    official = {"gkidsfilms"}
    entries = [
        {"id": "x:720", "url": "https://x.com/GKIDSFilms/status/720",
         "title": "Suzume scene", "channel": "GKIDS Films", "handle": "GKIDSFilms",
         "duration": 40, "width": 1280, "height": 720, "platform": "x"},
        {"id": "x:1080", "url": "https://x.com/GKIDSFilms/status/1080",
         "title": "Suzume scene 2", "channel": "GKIDS Films", "handle": "GKIDSFilms",
         "duration": 40, "width": 1920, "height": 1080, "platform": "x"},
    ]
    kept = d.filter_official_candidates(entries, official=official, deny=set(), seen=set())
    assert [c["url"] for c in kept] == ["https://x.com/GKIDSFilms/status/1080"]
    stats = d.sourcing.x_resolution_stats(entries) if False else __import__("sourcing").x_resolution_stats(entries)
    assert stats["x_below_1080"] == 1 and stats["x_pass_1080"] == 1


def test_new_release_clip_rejects_trailers_keeps_episode():
    assert d.is_new_release_clip("Episode 5 official clip")
    assert d.is_new_release_clip("The film is out now — official scene")
    assert not d.is_new_release_clip("Official Trailer")
    assert not d.is_new_release_clip("Teaser starts now")


def test_collect_new_releases_only_last_24h_official(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "REPO", tmp_path)
    (tmp_path / "config").mkdir()
    (tmp_path / "results").mkdir()
    (tmp_path / "queue").mkdir()
    now = datetime.now(d.IST)
    fresh_ts = int((now - timedelta(hours=3)).timestamp())
    old_ts = int((now - timedelta(hours=48)).timestamp())

    def list_channel(url, n=8):
        return [
            {"id": "yt:new", "url": "https://www.youtube.com/watch?v=newscene1",
             "title": "Suzume Episode 1 official clip", "channel": "GKIDS Films",
             "handle": "", "duration": 40, "timestamp": fresh_ts, "width": 1920, "height": 1080},
            {"id": "yt:old", "url": "https://www.youtube.com/watch?v=oldscene1",
             "title": "Suzume official clip", "channel": "GKIDS Films",
             "handle": "", "duration": 40, "timestamp": old_ts, "width": 1920, "height": 1080},
            {"id": "yt:tr", "url": "https://www.youtube.com/watch?v=trailernow",
             "title": "Official Trailer is out now", "channel": "GKIDS Films",
             "handle": "", "duration": 120, "timestamp": fresh_ts, "width": 1920, "height": 1080},
        ]

    kept = d.collect_new_releases(
        tmp_path, now=now, since_hours=24,
        list_channel=list_channel, x_profile=lambda h, n=8: [],
    )
    urls = [c["url"] for c in kept]
    assert urls == ["https://www.youtube.com/watch?v=newscene1"]
    assert kept[0]["new_release"] is True
