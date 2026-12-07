"""Ops code (incl. agents) must never read the answer key, the simulator's hidden world, or the
data files, and must never import simulator or evaluation code."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_IMPORTS = ("eval", "simulators", "datagen")
FORBIDDEN_STRINGS = ("answer_key", "world_private", "data/synthetic", "verify_plants")


def py_files(pkg):
    return [p for p in (ROOT / pkg).rglob("*.py")]


def test_ops_never_imports_simulators_or_eval():
    for f in py_files("ops"):
        tree = ast.parse(f.read_text())
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for n in names:
                assert n.split(".")[0] not in FORBIDDEN_IMPORTS, f"{f}: imports {n}"


def test_ops_never_references_hidden_data():
    for f in py_files("ops"):
        text = f.read_text()
        for s in FORBIDDEN_STRINGS:
            assert s not in text, f"{f}: references {s}"


def test_simulators_never_import_eval():
    for f in py_files("simulators"):
        text = f.read_text()
        assert "answer_key" not in text and "from eval" not in text and "import eval" not in text, f
