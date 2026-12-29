import importlib
import os

import pytest


def _p(monkeypatch, parts, expand):
    monkeypatch.setenv("SKY_BUNDLE_PARTS", parts)
    monkeypatch.setenv("SKY_ACT2_EXPAND", expand)
    import pipeline
    return pipeline


def test_part_of(monkeypatch):
    p = _p(monkeypatch, "[[0, 100], [100, 180]]", "0")
    parts = p._bundle_parts()
    assert parts == [(0.0, 100.0), (100.0, 180.0)]
    assert p._part_of(5.0, parts) == 0
    assert p._part_of(120.0, parts) == 1


def test_no_second_clip_expand_raises(monkeypatch):
    p = _p(monkeypatch, "[[0, 100]]", "1")
    with pytest.raises(SystemExit) as e:
        p._no_second_clip(1)
    assert "too short" in str(e.value)


def test_no_second_clip_falls_back(monkeypatch):
    p = _p(monkeypatch, "[[0, 100]]", "0")
    assert p._no_second_clip(1) is None
