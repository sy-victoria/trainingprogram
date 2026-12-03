"""Run pre-registered SWE-bench cases sequentially on one model endpoint.

Each case has a separate immutable run root. A failed runner or incomplete
judgment stops the queue; rerunning the command resumes completed checkpoints.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from trainingprogram.agent_context import CONTEXT_POLICIES
from trainingprogram.common import read_json, write_json

SEEDS = (2026, 2027, 2028)


def select_cases(manifest, start_at=None, case_ids=None):
    if start_at and case_ids:
        raise ValueError('Use either --start-at or --case-id')
    cases = [row["id"] for row in read_json(manifest)["cases"]
             if row["benchmark"] == "swebench_verified"]
    if case_ids:
        missing = set(case_ids) - set(cases)
        if missing:
            raise ValueError(f"Cases absent from frozen manifest: {sorted(missing)}")
        return [case for case in cases if case in case_ids]
    if start_at:
        if start_at not in cases:
            raise ValueError(f"Start case absent from frozen manifest: {start_at}")
        cases = cases[cases.index(start_at):]
    return cases


def verify_case(case_root, case):
    expected = {(seed, policy) for seed in SEEDS for policy in CONTEXT_POLICIES}
    found = set()
    for seed, policy in expected:
        run = case_root / "trials" / case / f"{policy}-s{seed}"
        status_file = run / "status.json"
        result_file = run / "judge-result.json"
        if not status_file.exists() or not result_file.exists():
            continue
        status, result = read_json(status_file), read_json(result_file)
        if status["phase"] not in {"finished", "budget_exhausted"}:
            continue
        if case in result.get("infra_failure_ids", []):
            raise RuntimeError(f"Infrastructure failure in {run}")
        if case not in (result.get("resolved_ids", []) + result.get("unresolved_ids", [])
                        + result.get("empty_patch_ids", [])):
            raise RuntimeError(f"Judgment missing case ID in {run}")
        found.add((seed, policy))
    if found != expected:
        raise RuntimeError(f"Incomplete judgments for {case}: {len(found)}/{len(expected)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--run-root-parent", type=Path, required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--model-sha256", required=True)
    parser.add_argument("--start-at")
    parser.add_argument("--case-id", action="append")
    args = parser.parse_args()
    cases = select_cases(args.manifest, args.start_at, args.case_id)
    args.run_root_parent.mkdir(parents=True, exist_ok=True)
    for case in cases:
        case_root = args.run_root_parent / case
        case_root.mkdir(parents=True, exist_ok=True)
        command = [sys.executable, str(ROOT / "scripts" / "run_context_study.py"),
                   "--manifest", str(args.manifest), "--dataset", str(args.dataset),
                   "--dataset-manifest", str(args.dataset_manifest),
                   "--run-root", str(case_root), "--base-url", args.base_url,
                   "--model", args.model, "--model-sha256", args.model_sha256,
                   "--case-id", case]
        with (case_root / "queue-console.log").open("a", encoding="utf-8") as log:
            log.write("\n$ " + json.dumps(command) + "\n")
            log.flush()
            code = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT).returncode
        if code:
            raise RuntimeError(f"Runner failed for {case}; see {case_root / 'queue-console.log'}")
        verify_case(case_root, case)
        write_json(case_root / "queue-complete.json",
                   {"case": case, "judgments": len(SEEDS) * len(CONTEXT_POLICIES)})
        print(json.dumps({"case": case, "judgments": 18}), flush=True)


if __name__ == "__main__":
    main()
