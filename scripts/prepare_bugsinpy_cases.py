"""Build isolated BugsInPy images from pinned buggy-source archives; validate red/green.

Archive names are <project>__<bug-id>.tar.gz and must have been produced by
the exact commit in the project's official GitHub URL, by git archive or codeload.
The gold patch is used only by this trusted preparation script, never by Agent.
"""
import argparse
import hashlib
import json
import re
import subprocess
import tarfile
import traceback
from pathlib import Path

BASE = ('mcr.microsoft.com/devcontainers/python@sha256:'
        '5a161dc794ee27b91b218d7f352910e197e4cbe4ea5d3ff9c70695b4f4633139')
WINDOWS_ONLY = re.compile(r'^(?:pywin32|pypiwin32)(?:[=<>!~\[]|\s|$)',re.IGNORECASE)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run(command, *, input=None, timeout=3600):
    return subprocess.run(command, input=input, text=True, encoding='utf-8',
                          errors='replace', stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=timeout)


def unpack(archive, destination):
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, 'r:gz') as source:
        for item in source.getmembers():
            path=Path(item.name)
            if path.is_absolute() or '..' in path.parts:
                raise ValueError('Unsafe source archive member')
        source.extractall(destination, filter='data')


def linux_requirements(raw):
    encoding='utf-16' if raw.startswith((b'\xff\xfe',b'\xfe\xff')) else 'utf-8-sig'
    lines=raw.decode(encoding).replace('\r\n','\n').splitlines()
    excluded=[line for line in lines if WINDOWS_ONLY.match(line.strip())]
    filtered=[line for line in lines if not WINDOWS_ONLY.match(line.strip())]
    return ('\n'.join(filtered)+'\n').encode(),excluded


def prepare(row, bugs_root, archives, output):
    case=row['id']
    project,number=case.split('__',1)
    bug=bugs_root/'projects'/project/'bugs'/number
    info=dict(re.findall(r'^([a-z_]+)="([^"]*)"', (bug/'bug.info').read_text(), re.MULTILINE))
    project_info=dict(re.findall(r'^([a-z_]+)="([^"]*)"',
                                 (bugs_root/'projects'/project/'project.info').read_text(),re.MULTILINE))
    if info['buggy_commit_id']!=row['buggy_commit']:
        raise ValueError('Bug metadata commit changed')
    archive=archives/(case+'.tar.gz')
    tests_archive=archives/(case+'-tests.tar.gz')
    if not archive.exists():
        raise FileNotFoundError(f'Missing {archive}; archive {info["buggy_commit_id"]} from {project_info["github_url"]}')
    if not tests_archive.exists():
        raise FileNotFoundError(f'Missing {tests_archive}; fetch the official tests from {info["fixed_commit_id"]}')
    target=output/case
    context=target/'build-context'
    if not (context/'Dockerfile').exists():
        unpack(archive,context/'source')
        unpack(tests_archive,context/'source')
        for name in ('requirements.txt','setup.sh','run_test.sh'):
            source=bug/name
            if name=='requirements.txt' and source.exists():
                filtered,excluded=linux_requirements(source.read_bytes())
                (context/name).write_bytes(filtered)
                (context/'requirements-filter.json').write_text(
                    json.dumps({'original_sha256':sha256(source),
                                'installed_sha256':hashlib.sha256(filtered).hexdigest(),
                                'excluded_windows_only':excluded},indent=2)+'\n',encoding='utf-8')
            else:
                (context/name).write_bytes(source.read_bytes().replace(b'\r\n',b'\n') if source.exists() else b'')
        dockerfile='''FROM {base}\nCOPY source/ /testbed/\nCOPY requirements.txt setup.sh run_test.sh /opt/bugsinpy/\nWORKDIR /testbed\nRUN python -m pip install --no-cache-dir pytest==7.4.4 && \\\n    (test ! -s /opt/bugsinpy/requirements.txt || python -m pip install --no-cache-dir -r /opt/bugsinpy/requirements.txt) && \\\n    (test ! -s /opt/bugsinpy/setup.sh || bash /opt/bugsinpy/setup.sh) && \\\n    git init && git config user.name Benchmark && git config user.email benchmark@example.invalid && \\\n    git add . && git commit -qm baseline\nENV PYTHONUNBUFFERED=1\nCMD ["sleep","infinity"]\n'''.format(base=BASE)
        dockerfile=dockerfile.replace(
            'RUN python -m pip install --no-cache-dir pytest==7.4.4 && ',
            'RUN python -m pip install --no-cache-dir pytest==7.4.4 setuptools==58.0.4 && '
            '(test ! -f /testbed/requirements.txt || '
            'python -m pip install --no-cache-dir -r /testbed/requirements.txt) && '
            '(test ! -f /testbed/test_requirements.txt || '
            'python -m pip install --no-cache-dir -r /testbed/test_requirements.txt) && ')
        dockerfile=dockerfile.replace(
            'python -m pip install --no-cache-dir -r /opt/bugsinpy/requirements.txt',
            'python -m pip install --no-cache-dir --use-deprecated=legacy-resolver -r /opt/bugsinpy/requirements.txt')
        dockerfile=dockerfile.replace('bash /opt/bugsinpy/setup.sh','bash -e /opt/bugsinpy/setup.sh')
        (context/'Dockerfile').write_text(dockerfile,encoding='utf-8')
    tag='trainingprogram-bugsinpy:'+case.lower().replace('__','-')
    built=run(['docker','build','-t',tag,str(context)])
    (target/'build.log').write_text(built.stdout,encoding='utf-8')
    if built.returncode:raise RuntimeError(f'Build failed: {target / "build.log"}')
    image_id=run(['docker','image','inspect',tag,'--format','{{.Id}}'])
    if image_id.returncode:raise RuntimeError(image_id.stdout)
    image_id=image_id.stdout.strip()
    head=run(['docker','run','--rm','--entrypoint','git',image_id,
              '-C','/testbed','rev-parse','HEAD'])
    if head.returncode:raise RuntimeError(head.stdout)
    limits=['--network','none','--memory','8g','--memory-swap','8g',
            '--cpus','2','--pids-limit','512','--cap-drop','ALL',
            '--security-opt','no-new-privileges']
    baseline=run(['docker','run','--rm',*limits,'--entrypoint','/bin/bash',image_id,
                  '-lc','cd /testbed && timeout 240 bash /opt/bugsinpy/run_test.sh'],timeout=300)
    (target/'baseline-test.log').write_text(baseline.stdout,encoding='utf-8')
    gold=bug/'bug_patch.txt'
    gold_normalized=target/'gold-normalized.patch'
    gold_normalized.write_bytes(gold.read_bytes().replace(b'\r\n',b'\n'))
    gold_test=run(['docker','run','--rm',*limits,'--entrypoint','/bin/bash',
                   '-v',f'{gold_normalized.resolve()}:/opt/gold.patch:ro',image_id,
                   '-lc','cd /testbed && git apply /opt/gold.patch && timeout 240 bash /opt/bugsinpy/run_test.sh'],timeout=300)
    (target/'gold-test.log').write_text(gold_test.stdout,encoding='utf-8')
    status='validated' if baseline.returncode!=0 and gold_test.returncode==0 else 'invalid_environment'
    record={'case':case,'status':status,'source_url':project_info['github_url'],
            'source_commit':info['buggy_commit_id'],'source_archive_sha256':sha256(archive),
            'official_tests_archive_sha256':sha256(tests_archive),
            'bugsinpy_metadata_sha256':sha256(bug/'bug.info'),
            'gold_patch_sha256':sha256(gold),'gold_normalized_sha256':sha256(gold_normalized),
            'base_image':BASE,'image_id':image_id,
            'image_head':head.stdout.strip(),'baseline_exit':baseline.returncode,
            'gold_exit':gold_test.returncode}
    if (context/'requirements-filter.json').exists():
        record['requirements_filter']=json.loads((context/'requirements-filter.json').read_text())
    (target/'validation.json').write_text(json.dumps(record,indent=2)+'\n',encoding='utf-8')
    if status!='validated':raise RuntimeError(f'Red/green validation failed for {case}: {target}')
    issue={'instance_id':case,'repo':project_info['github_url'],'base_commit':head.stdout.strip(),
           'image':image_id,'problem_statement':
           'Repair the repository bug demonstrated by the public regression test. '
           'Inspect the source and test; fix production code without changing tests. '
           'The benchmark test command is: '+(bug/'run_test.sh').read_text(encoding='utf-8').strip()}
    (target/'public-issue.json').write_text(json.dumps(issue,indent=2)+'\n',encoding='utf-8')
    return record


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--bugsinpy-root',type=Path,required=True)
    parser.add_argument('--archives',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--case-id',action='append')
    parser.add_argument('--continue-on-error',action='store_true',
                        help='Record invalid environments and continue to the next case')
    args=parser.parse_args()
    rows=json.loads(args.manifest.read_text(encoding='utf-8'))['cases']
    for row in rows:
        if row['benchmark']!='bugsinpy' or (args.case_id and row['id'] not in args.case_id):continue
        try:
            print(json.dumps(prepare(row,args.bugsinpy_root,args.archives,args.output)),flush=True)
        except Exception as error:
            if not args.continue_on_error:raise
            target=args.output/row['id']
            target.mkdir(parents=True,exist_ok=True)
            failure={'case':row['id'],'status':'preparation_failed',
                     'error_type':type(error).__name__,'error':str(error),
                     'traceback':traceback.format_exc()}
            (target/'preparation-failure.json').write_text(
                json.dumps(failure,indent=2)+'\n',encoding='utf-8')
            print(json.dumps({k:v for k,v in failure.items() if k!='traceback'}),flush=True)


if __name__=='__main__':main()
