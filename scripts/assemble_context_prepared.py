"""Assemble only red/green validated BugsInPy inputs for a frozen manifest."""
import argparse
import hashlib
import json
import shutil
from pathlib import Path


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def select_prepared(case, roots):
    for root in roots:
        directory = Path(root) / case["id"]
        validation = directory / "validation.json"
        issue = directory / "public-issue.json"
        if not validation.exists() or not issue.exists():
            continue
        record = json.loads(validation.read_text(encoding="utf-8"))
        public = json.loads(issue.read_text(encoding="utf-8"))
        if record.get("status") != "validated":
            continue
        if record.get("source_commit") != case["buggy_commit"]:
            raise ValueError(f"Validated commit mismatch for {case['id']}")
        if public.get("instance_id") != case["id"]:
            raise ValueError(f"Public issue ID mismatch for {case['id']}")
        if public.get("image") != record.get("image_id"):
            raise ValueError(f"Public issue image mismatch for {case['id']}")
        return directory
    raise ValueError(f"No validated prepared input for {case['id']}")


def copy_locked(source, target):
    if target.exists():
        if target.read_bytes() != source.read_bytes():
            raise ValueError(f"Existing prepared file differs: {target}")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--prepared-root", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    bugs = [case for case in manifest["cases"] if case["benchmark"] == "bugsinpy"]
    if len(bugs) != 20:
        raise ValueError("Expected exactly 20 frozen BugsInPy cases")
    provenance = {"manifest_sha256": digest(args.manifest), "cases": []}
    for case in bugs:
        directory = select_prepared(case, args.prepared_root)
        target = args.output / case["id"]
        for name in ("validation.json", "public-issue.json"):
            copy_locked(directory / name, target / name)
        provenance["cases"].append({
            "id": case["id"], "selected_root": str(directory.parent),
            "validation_sha256": digest(target / "validation.json"),
            "issue_sha256": digest(target / "public-issue.json"),
        })
    lock = args.output / "assembly-lock.json"
    encoded = (json.dumps(provenance, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    if lock.exists() and lock.read_bytes() != encoded:
        raise ValueError("Existing assembly provenance differs")
    lock.write_bytes(encoded)
    print(json.dumps({"cases": len(bugs), "manifest_sha256": provenance["manifest_sha256"],
                      "output": str(args.output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
