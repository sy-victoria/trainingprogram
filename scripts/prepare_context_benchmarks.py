"""Build a deterministic candidate list; never put reference patches in Agent input."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re


def patch_size(patch):
    files=sum(line.startswith('diff --git ') for line in patch.splitlines())
    changed=sum(line.startswith(('+','-')) and not line.startswith(('+++','---'))
                for line in patch.splitlines())
    return files,changed


def complexity(patch):
    files,lines=patch_size(patch)
    if files==1 and lines<=20:return 'short'
    if files<=3 and lines<=80:return 'medium'
    return 'long'


def order(row):
    return hashlib.sha256(('context-study-2026:'+row['id']).encode()).hexdigest()


def balanced(rows,targets):
    chosen=[]
    for level,number in targets.items():
        groups=defaultdict(list)
        for row in rows:
            if row['difficulty']==level:groups[row['repo']].append(row)
        for group in groups.values():group.sort(key=order)
        picks=[]
        while len(picks)<number and any(groups.values()):
            for repo in sorted(groups,key=lambda name:(len([r for r in picks if r['repo']==name]),name)):
                if groups[repo] and len(picks)<number:picks.append(groups[repo].pop(0))
        if len(picks)!=number:raise ValueError(f'Only {len(picks)} eligible {level} cases; need {number}')
        chosen.extend(picks)
    return chosen


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--swe-json',type=Path,required=True)
    parser.add_argument('--bugsinpy-root',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    swe=json.loads(args.swe_json.read_text(encoding='utf-8'))
    levels={'<15 min fix':'short','15 min - 1 hour':'medium','1-4 hours':'long','>4 hours':'long'}
    swe_rows=[{'benchmark':'swebench_verified','id':r['instance_id'],'repo':r['repo'],
        'difficulty':levels[r['difficulty']]} for r in swe if r['difficulty'] in levels and r.get('image')]
    selected_swe=balanced(swe_rows,{'short':10,'medium':15,'long':15})
    bugs=[]
    for info in args.bugsinpy_root.glob('projects/*/bugs/*/bug.info'):
        patch=info.with_name('bug_patch.txt')
        runner=info.with_name('run_test.sh')
        if not patch.exists() or not runner.exists():continue
        content=info.read_text(encoding='utf-8',errors='replace')
        fields=dict(re.findall(r'^([a-z_]+)="([^"]*)"',content,re.MULTILINE))
        if not {'python_version','buggy_commit_id','fixed_commit_id'}<=fields.keys():continue
        if not fields['python_version'].startswith('3.8.'):
            continue  # One Python runtime across the second benchmark.
        source=patch.read_text(encoding='utf-8',errors='replace')
        project=info.parts[-4]
        bugs.append({'benchmark':'bugsinpy','id':project+'__'+info.parent.name,
            'repo':project,'difficulty':complexity(source),'python_version':fields['python_version'],
            'buggy_commit':fields['buggy_commit_id']})
    selected_bugs=balanced(bugs,{'short':10,'medium':5,'long':5})
    manifest={'status':'candidates_unverified','selection_seed':'context-study-2026',
        'counts':{'swebench_verified':40,'bugsinpy':20},'cases':selected_swe+selected_bugs,
        'note':'Difficulty is selection metadata; source patches and hidden test metadata are excluded.'}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'selected':len(manifest['cases']),
        'available_swe':dict(Counter(r['difficulty'] for r in swe_rows)),
        'available_bugs':dict(Counter(r['difficulty'] for r in bugs)),
        'bug_python':dict(Counter(r['python_version'] for r in bugs)),
        'bug_by_level_python':{str(key):value for key,value in
            Counter((r['difficulty'],r['python_version']) for r in bugs).items()}},indent=2))


if __name__=='__main__':main()
