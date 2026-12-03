import importlib.util
import json
from pathlib import Path

import pytest


MODULE = Path(__file__).resolve().parents[1] / "scripts" / "run_context_queue.py"
spec = importlib.util.spec_from_file_location("context_queue", MODULE)
queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue)


def test_queue_respects_frozen_case_order(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"cases": [
        {"id": "a", "benchmark": "swebench_verified"},
        {"id": "b", "benchmark": "bugsinpy"},
        {"id": "c", "benchmark": "swebench_verified"}]}), encoding="utf-8")
    assert queue.select_cases(manifest, start_at="c") == ["c"]
    assert queue.select_cases(manifest, case_ids=["c", "a"]) == ["a", "c"]
    with pytest.raises(ValueError, match="absent"):
        queue.select_cases(manifest, case_ids=["missing"])


def test_queue_requires_every_independent_judgment(tmp_path):
    case = "issue-a"
    queue.SEEDS = (2026,)
    queue.CONTEXT_POLICIES = ("full_history", "sliding_window")
    for policy in queue.CONTEXT_POLICIES:
        run = tmp_path / "trials" / case / f"{policy}-s2026"
        run.mkdir(parents=True)
        (run / "status.json").write_text('{"phase":"finished"}', encoding="utf-8")
        (run / "judge-result.json").write_text(
            json.dumps({"resolved_ids": [case], "unresolved_ids": [],
                        "infra_failure_ids": []}), encoding="utf-8")
    queue.verify_case(tmp_path, case)
    (tmp_path / "trials" / case / "sliding_window-s2026" / "judge-result.json").write_text(
        json.dumps({"resolved_ids": [], "unresolved_ids": [],
                    "empty_patch_ids": [case], "infra_failure_ids": []}), encoding="utf-8")
    queue.verify_case(tmp_path, case)
    (tmp_path / "trials" / case / "sliding_window-s2026" / "judge-result.json").unlink()
    with pytest.raises(RuntimeError, match="Incomplete judgments"):
        queue.verify_case(tmp_path, case)
