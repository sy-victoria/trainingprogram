"""Freeze a 60-case manifest after evidence-based BugsInPy substitutions."""
import argparse
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from list_bugs_replacements import candidates


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def evidence(prepared_roots, fetch_logs):
    """Map case ID to the strongest available validation or failure record."""
    records = defaultdict(list)
    for root in prepared_roots:
        for directory in Path(root).iterdir():
            if not directory.is_dir():
                continue
            for name in ("validation.json", "preparation-failure.json"):
                path = directory / name
                if path.exists():
                    item = json.loads(path.read_text(encoding="utf-8"))
                    records[directory.name].append({
                        "status": item["status"], "source_commit": item.get("source_commit"),
                        "evidence_sha256": sha(path), "evidence_file": name,
                    })
    for log in fetch_logs:
        for line in Path(log).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if "error" in item:
                records[item["case"]].append({
                    "status": "source_fetch_failed", "error_type": item["error_type"],
                    "error": item["error"], "evidence_sha256": sha(log),
                    "evidence_file": Path(log).name,
                })
    return records


def classify(case, records):
    entries = records.get(case["id"], [])
    validated = [x for x in entries if x["status"] == "validated"]
    if validated:
        if any(x["source_commit"] != case["buggy_commit"] for x in validated):
            raise ValueError(f"Validated source commit differs: {case['id']}")
        return "validated", validated[0]
    failed = [x for x in entries if x["status"] in {
        "invalid_environment", "preparation_failed", "source_fetch_failed"}]
    if failed:
        return "failed", failed[0]
    return "unknown", None


def choose(primary, ordered_candidates, records):
    """Replace each invalid original with the first eligible same-stratum case."""
    failed_by_level = defaultdict(list)
    for case in primary:
        status, proof = classify(case, records)
        if status == "unknown":
            raise ValueError(f"No validation or failure evidence: {case['id']}")
        if status == "failed":
            failed_by_level[case["difficulty"]].append((case, proof))
    chosen = {}
    audit = []
    for level, originals in failed_by_level.items():
        valid = []
        for candidate in (x for x in ordered_candidates if x["difficulty"] == level):
            status, proof = classify(candidate, records)
            if status == "unknown":
                raise ValueError(f"Unexamined ranked candidate: {candidate['id']}")
            audit.append({"candidate": candidate["id"], "difficulty": level,
                          "outcome": status, "evidence": proof})
            if status == "validated":
                valid.append(candidate)
            if len(valid) == len(originals):
                break
        if len(valid) != len(originals):
            raise ValueError(f"Insufficient validated {level} replacements: "
                             f"{len(valid)}/{len(originals)}")
        for (original, proof), replacement in zip(originals, valid):
            chosen[original["id"]] = {
                "original": original["id"], "replacement": replacement["id"],
                "difficulty": level, "original_failure": proof}
    return chosen, audit


def write_locked(path, value):
    encoded = (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    if path.exists() and path.read_bytes() != encoded:
        raise ValueError(f"Frozen output already exists with different content: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encoded)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--bugsinpy-root", type=Path, required=True)
    parser.add_argument("--prepared-root", type=Path, action="append", required=True)
    parser.add_argument("--fetch-log", type=Path, action="append", default=[])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--audit", type=Path, required=True)
    args = parser.parse_args()
    original = json.loads(args.manifest.read_text(encoding="utf-8"))
    primary = [x for x in original["cases"] if x["benchmark"] == "bugsinpy"]
    if len(primary) != 20 or len(original["cases"]) != 60:
        raise ValueError("Expected the frozen 40 SWE + 20 BugsInPy candidate manifest")
    records = evidence(args.prepared_root, args.fetch_log)
    replacements, inspected = choose(primary, candidates(args.bugsinpy_root, args.manifest), records)
    ranked = {x["id"]: x for x in candidates(args.bugsinpy_root, args.manifest)}
    cases = []
    for case in original["cases"]:
        if case["id"] not in replacements:
            cases.append(case)
            continue
        candidate = ranked[replacements[case["id"]]["replacement"]]
        cases.append({"benchmark": "bugsinpy", "id": candidate["id"],
                      "repo": candidate["id"].split("__")[0],
                      "difficulty": case["difficulty"],
                      "python_version": candidate["python_version"],
                      "buggy_commit": candidate["buggy_commit"]})
    if len(cases) != 60 or len({x["id"] for x in cases}) != 60:
        raise ValueError("Replacement did not preserve 60 unique tasks")
    manifest = dict(original, status="red_green_validated_with_replacements",
                    cases=cases, candidate_manifest_sha256=sha(args.manifest),
                    replacements=list(replacements.values()))
    audit = {"candidate_manifest_sha256": sha(args.manifest),
             "selection": "First red/green validated candidate in public metadata order, "
                          "within each original difficulty stratum",
             "inspected_candidates": inspected,
             "replacements": list(replacements.values())}
    write_locked(args.output, manifest)
    write_locked(args.audit, audit)
    print(json.dumps({"output": str(args.output), "sha256": sha(args.output),
                      "replacements": len(replacements)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
