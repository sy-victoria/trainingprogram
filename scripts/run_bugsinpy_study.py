"""Run the same six LangGraph policies on red/green validated BugsInPy cases."""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from trainingprogram.agent_context import CONTEXT_POLICIES
from trainingprogram.common import ensure_config, read_json, write_json

SEEDS=(2026,2027,2028)


def implementation_hashes():
    files=[*sorted((ROOT/'src/trainingprogram').glob('*.py')),
           ROOT/'scripts/run_swe_agent.py',Path(__file__)]
    return {str(path.relative_to(ROOT)):hashlib.sha256(path.read_bytes()).hexdigest()
            for path in files}


def call(argv, log, timeout=None):
    log.parent.mkdir(parents=True,exist_ok=True)
    with log.open('a',encoding='utf-8') as output:
        output.write('\n$ '+json.dumps([str(x) for x in argv])+'\n')
        output.flush()
        try:
            return subprocess.run([str(x) for x in argv],stdout=output,
                                  stderr=subprocess.STDOUT,timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            output.write('\nHOST TIMEOUT\n')
            return 124


def judge(run, validation):
    result_file=run/'judge-result.json'
    if result_file.exists():return read_json(result_file)
    case=validation['case']
    patch=run/'model.patch'
    if not patch.exists():raise RuntimeError('No exported patch')
    text=patch.read_text(encoding='utf-8')
    paths=re.findall(r'^diff --git a/(.*?) b/(.*?)$',text,re.MULTILINE)
    if any(a!=b or a.startswith(('tests/','test/')) or '/tests/' in '/'+a
           or Path(a).name.startswith('test_')
           for a,b in paths):
        result={'resolved_ids':[],'unresolved_ids':[case],
                'infra_failure_ids':[],'reason':'Patch changes tests or renames paths'}
        write_json(result_file,result);return result
    if not paths:
        result={'resolved_ids':[],'unresolved_ids':[case],
                'infra_failure_ids':[],'reason':'Empty patch'}
        write_json(result_file,result);return result
    command='cd /testbed && git apply --check /opt/model.patch && git apply /opt/model.patch && timeout 300 bash /opt/bugsinpy/run_test.sh'
    name='tp-bug-judge-'+re.sub(r'[^a-z0-9-]','-',case.lower()+'-'+run.name)[:45]
    cmd=['docker','run','--rm','--name',name,'--network','none','--memory','8g',
         '--memory-swap','8g','--cpus','2','--pids-limit','512','--cap-drop','ALL',
         '--security-opt','no-new-privileges','-v',f'{patch.resolve()}:/opt/model.patch:ro',
         '--entrypoint','/bin/bash',validation['image_id'],'-lc',command]
    exit_code=call(cmd,run/'judge-console.log',timeout=330)
    if exit_code==124:
        call(['docker','rm','-f',name],run/'judge-console.log',timeout=30)
    infrastructure=exit_code in {124,125,126,127}
    result={'resolved_ids':[case] if exit_code==0 else [],
            'unresolved_ids':[] if exit_code==0 or infrastructure else [case],
            'infra_failure_ids':[case] if infrastructure else [],
            'judge_exit':exit_code,'judge':'BugsInPy public regression test in isolated image',
            'source_archive_sha256':validation['source_archive_sha256'],
            'image_id':validation['image_id']}
    write_json(result_file,result)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--prepared',type=Path,required=True)
    parser.add_argument('--run-root',type=Path,required=True)
    parser.add_argument('--base-url',required=True)
    parser.add_argument('--model',required=True)
    parser.add_argument('--model-sha256',required=True)
    parser.add_argument('--case-id',action='append')
    parser.add_argument('--seed',type=int,action='append')
    parser.add_argument('--policy',choices=CONTEXT_POLICIES,action='append')
    args=parser.parse_args()
    if len(args.model_sha256)!=64 or any(c not in '0123456789abcdef' for c in args.model_sha256):
        raise ValueError('Exact model artifact SHA-256 required')
    ensure_config(args.run_root,{'manifest_sha256':hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
        'model':args.model,'model_sha256':args.model_sha256,'seeds':SEEDS,
        'policies':CONTEXT_POLICIES,
        'generation':{'temperature':0.2,'top_p':0.95,'max_tokens':2048,'context_tokens':16384},
        'limits':{'agent_decisions':30,'total_model_calls':60,'total_tokens':300000,
                  'active_seconds':1800},'judge':'BugsInPy validated regression tests',
        'implementation_hashes':implementation_hashes()})
    rows=read_json(args.manifest)['cases']
    for row in rows:
        if row['benchmark']!='bugsinpy' or (args.case_id and row['id'] not in args.case_id):continue
        case=row['id']
        prepared=args.prepared/case
        validation=read_json(prepared/'validation.json')
        if validation['status']!='validated' or validation['source_commit']!=row['buggy_commit']:
            raise RuntimeError(f'Unvalidated BugsInPy case: {case}')
        issue=prepared/'public-issue.json'
        ensure_config(args.run_root/'prepared-locks'/case,
            {'validation_sha256':hashlib.sha256((prepared/'validation.json').read_bytes()).hexdigest(),
             'issue_sha256':hashlib.sha256(issue.read_bytes()).hexdigest()})
        for seed in args.seed or SEEDS:
            for policy in args.policy or CONTEXT_POLICIES:
                run=args.run_root/'trials'/case/f'{policy}-s{seed}'
                status=run/'status.json'
                if not status.exists() or read_json(status)['phase'] not in {'finished','budget_exhausted'}:
                    cmd=[sys.executable,ROOT/'scripts/run_swe_agent.py',
                         '--framework','langgraph','--issue',issue,'--run-dir',run,
                         '--base-url',args.base_url,'--model',args.model,
                         '--context-policy',policy,'--seed',seed,
                         '--temperature','0.2','--top-p','0.95','--max-tokens','2048',
                         '--context-tokens','16384','--max-calls','60','--max-steps','30',
                         '--max-total-tokens','300000','--max-active-seconds','1800',
                         '--memory-gib','8','--policy','fixed_policy']
                    code=call(cmd,run/'console.log')
                    if code and (not status.exists() or read_json(status)['phase']!='budget_exhausted'):
                        raise RuntimeError(f'Agent failed; see {run / "console.log"}')
                result=judge(run,validation)
                print(json.dumps({'case':case,'seed':seed,'policy':policy,
                    'phase':read_json(status)['phase'],'resolved':case in result['resolved_ids']}),flush=True)


if __name__=='__main__':main()
