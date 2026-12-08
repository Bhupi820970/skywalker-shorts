import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_lead_clip_leaves_room_for_flashback_clip():
    import sourcing as ri
    assert ri.bundle_lead_max([180, 127]) == 150      # shrek2 demo: 2nd clip keeps 60 s, not ~30 s
    assert ri.bundle_lead_max([180, 40]) == 170       # short 2nd clip keeps all of it
    assert ri.bundle_lead_max([120, 60]) is None      # fits the cap: no trim
    assert ri.bundle_lead_max([200]) is None          # single clip: no flashback clip to protect
