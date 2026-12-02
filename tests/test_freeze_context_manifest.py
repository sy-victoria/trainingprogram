import importlib.util
from pathlib import Path

import pytest


MODULE = Path(__file__).resolve().parents[1] / "scripts" / "freeze_context_manifest.py"
spec = importlib.util.spec_from_file_location("freeze_context_manifest", MODULE)
freeze = importlib.util.module_from_spec(spec)
spec.loader.exec_module(freeze)


def case(name, difficulty="short"):
    return {"id": name, "difficulty": difficulty, "buggy_commit": name + "-commit"}


def proof(status, commit=None):
    return {"status": status, "source_commit": commit, "evidence_sha256": "evidence"}


def test_replacements_follow_public_order_and_require_evidence():
    primary = [case("original")]
    ordered = [case("candidate-1"), case("candidate-2"), case("candidate-3")]
    records = {
        "original": [proof("invalid_environment")],
        "candidate-1": [proof("preparation_failed")],
        "candidate-2": [proof("validated", "candidate-2-commit")],
        "candidate-3": [proof("validated", "candidate-3-commit")],
    }
    chosen, inspected = freeze.choose(primary, ordered, records)
    assert chosen["original"]["replacement"] == "candidate-2"
    assert [x["candidate"] for x in inspected] == ["candidate-1", "candidate-2"]
    del records["candidate-1"]
    with pytest.raises(ValueError, match="Unexamined ranked candidate"):
        freeze.choose(primary, ordered, records)


def test_frozen_manifest_refuses_changed_content(tmp_path):
    output = tmp_path / "manifest.json"
    freeze.write_locked(output, {"cases": [1]})
    freeze.write_locked(output, {"cases": [1]})
    with pytest.raises(ValueError, match="Frozen output already exists"):
        freeze.write_locked(output, {"cases": [2]})
