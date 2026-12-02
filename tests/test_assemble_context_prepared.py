import importlib.util
import json
from pathlib import Path

import pytest


MODULE = Path(__file__).resolve().parents[1] / "scripts" / "assemble_context_prepared.py"
spec = importlib.util.spec_from_file_location("assemble_context_prepared", MODULE)
assemble = importlib.util.module_from_spec(spec)
spec.loader.exec_module(assemble)


def test_select_requires_validated_matching_case(tmp_path):
    case = {"id": "a", "buggy_commit": "commit"}
    source = tmp_path / "prepared" / "a"
    source.mkdir(parents=True)
    (source / "validation.json").write_text(
        json.dumps({"status": "validated", "source_commit": "commit",
                    "image_id": "sha256:image"}), encoding="utf-8")
    (source / "public-issue.json").write_text(
        json.dumps({"instance_id": "a", "image": "sha256:image"}), encoding="utf-8")
    assert assemble.select_prepared(case, [tmp_path / "prepared"]) == source
    (source / "public-issue.json").write_text(
        json.dumps({"instance_id": "a", "image": "different"}), encoding="utf-8")
    with pytest.raises(ValueError, match="image mismatch"):
        assemble.select_prepared(case, [tmp_path / "prepared"])


def test_existing_prepared_file_cannot_be_silently_replaced(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    source.write_text("frozen", encoding="utf-8")
    assemble.copy_locked(source, target)
    assemble.copy_locked(source, target)
    target.write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="differs"):
        assemble.copy_locked(source, target)
