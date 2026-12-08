import sourcing


def test_swapped_stock_item_drops_old_title_clips():
    it = {"id": "stock-strangerthings-07", "stock_topic": "backup-strangerthings",
          "sources": ["https://github.com/x/y/releases/download/sources/dune_scene1_h264.mp4"],
          "fallback_mp4": ["https://github.com/x/y/releases/download/sources/dune_scene1_h264.mp4"],
          "swapped_to": "dune"}
    assert sourcing.source_matches_topic(it, "dune_scene3_h264.mp4")
    assert not sourcing.source_matches_topic(it, "strangerthings_scene6_h264.mp4")


def test_unswapped_stock_item_keeps_its_topic():
    it = {"id": "stock-strangerthings-07", "sources": [], "fallback_mp4": []}
    assert sourcing.source_matches_topic(it, "strangerthings_scene6_h264.mp4")
