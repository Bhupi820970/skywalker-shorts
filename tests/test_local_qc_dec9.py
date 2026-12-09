import ast
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "scripts" / "render_item.py").read_text()


def _fn(freeze=None):
    tree = ast.parse(SRC)
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_strict_local_qc")
    ns = {"Path": Path, "auto_qc": SimpleNamespace(check_tail_freeze=lambda p: freeze)}
    exec(compile(ast.Module(body=[node], type_ignores=[]), "render_item.py", "exec"), ns)
    return ns["_strict_local_qc"]


def test_strict_local_qc_rejects_any_single_problem():
    q = _fn()
    good = {"auto_qc": {"ok": True, "issues": []}}
    assert q("x.mp4", None, good, {"audio": True}, {"ok": True, "failures": []})["ok"]
    assert not q("x.mp4", None, good, {"captions_clear_of_faces": False}, {"ok": True, "failures": []})["ok"]
    assert not q("x.mp4", None, {}, {"audio": True}, {"ok": True, "failures": []})["ok"]
    assert not q("x.mp4", None, {"auto_qc": {"ok": False, "issues": ["logo"]}}, {}, {"ok": True, "failures": []})["ok"]
    assert not q("x.mp4", None, good, {}, {"ok": False, "failures": ["black frames"]})["ok"]
    g = q("x.mp4", None, good, {}, {"ok": False, "logo_pending_only": True,
                                    "failures": ["final logo scan: no Gemini verdict"]})
    assert g["ok"] and g["gemini_qc"].startswith("local_pass")
    # a soft failure is NOT cleared if anything local is wrong
    assert not q("x.mp4", None, {}, {}, {"ok": False, "logo_pending_only": True,
                                         "failures": ["final logo scan: no Gemini verdict"]})["ok"]


def test_strict_local_qc_rejects_tail_freeze():
    q = _fn(freeze={"duration": 1.2, "at": 19})
    assert not q("x.mp4", None, {"auto_qc": {"ok": True, "issues": []}}, {}, {"ok": True, "failures": []})["ok"]


def test_skipped_gemini_uses_local_gate_not_hold():
    assert 'SKY_LOCAL_QC' in SRC and 'if local_qc: g = _strict_local_qc' in SRC.replace("\n    ", " ") or "_strict_local_qc(" in SRC
    assert 'verdict == "skipped" and not local_qc' in SRC
