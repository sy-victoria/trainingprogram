"""List deterministic same-difficulty BugsInPy replacement candidates.

Selection is based only on public metadata and patch size, never Agent output.
Candidates must still pass source provenance and red/green validation.
"""
import argparse
import json
import re
from pathlib import Path

from prepare_context_benchmarks import complexity, order


def candidates(root, manifest):
    selected={case['id'] for case in json.loads(manifest.read_text())['cases']}
    result=[]
    for info in root.glob('projects/*/bugs/*/bug.info'):
        patch=info.with_name('bug_patch.txt')
        runner=info.with_name('run_test.sh')
        if not patch.exists() or not runner.exists():
            continue
        fields=dict(re.findall(r'^([a-z_]+)="([^"]*)"',
                               info.read_text(encoding='utf-8',errors='replace'),re.MULTILINE))
        if not fields.get('python_version','').startswith('3.8.'):
            continue
        commit=fields.get('buggy_commit_id','')
        if not re.fullmatch('[0-9a-f]{40}',commit):
            continue
        case=info.parts[-4]+'__'+info.parent.name
        if case in selected:
            continue
        result.append({'id':case,'difficulty':complexity(
            patch.read_text(encoding='utf-8',errors='replace')),
            'buggy_commit':commit,'python_version':fields['python_version']})
    return sorted(result,key=order)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bugsinpy-root',type=Path,required=True)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--difficulty',choices=['short','medium','long'])
    args=parser.parse_args()
    rows=candidates(args.bugsinpy_root,args.manifest)
    for row in rows:
        if args.difficulty is None or row['difficulty']==args.difficulty:
            print(json.dumps(row))


if __name__=='__main__':main()
