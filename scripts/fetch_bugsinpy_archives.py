"""Fetch each selected BugsInPy buggy commit from its upstream Git repository.

Run on a network-connected machine. The output tar.gz files contain only source
at the buggy commit; no .git directory, gold patch, or benchmark metadata.
"""
import argparse
import gzip
import json
import re
import subprocess
import time
from pathlib import Path


def fields(path):
    return dict(re.findall(r'^([a-z_]+)="([^"]*)"',path.read_text(),re.MULTILINE))


def command(argv):
    for attempt in range(4):
        result=subprocess.run(argv,check=False)
        if result.returncode==0:return
        if len(argv)>2 and argv[1]=='clone' and (Path(argv[-1])/'.git').exists():
            return  # The requested commit is fetched explicitly below.
        if attempt==3:raise subprocess.CalledProcessError(result.returncode,argv)
        time.sleep(5*(attempt+1))


def archive_commit(repo, commit, paths, destination):
    tar=destination.with_suffix('')
    command(['git','-C',str(repo),'archive','--format=tar','--output='+str(tar),commit,*paths])
    with tar.open('rb') as source,gzip.open(destination,'wb',compresslevel=1) as output:
        while chunk:=source.read(1024*1024):output.write(chunk)
    tar.unlink()


def ensure_commit(repo, commit):
    exists=subprocess.run(['git','-C',str(repo),'cat-file','-e',commit+'^{commit}'],
                          stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    if exists.returncode:
        command(['git','-C',str(repo),'fetch','--filter=blob:none','origin',commit])
    resolved=subprocess.check_output(['git','-C',str(repo),'rev-parse',commit+'^{commit}'],text=True).strip()
    if not resolved.startswith(commit):raise ValueError('Fetched commit differs')
    return resolved


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--bugsinpy-root',type=Path,required=True)
    parser.add_argument('--checkouts',type=Path,required=True)
    parser.add_argument('--archives',type=Path,required=True)
    parser.add_argument('--case-id',action='append')
    args=parser.parse_args()
    cases=[row for row in json.loads(args.manifest.read_text(encoding='utf-8'))['cases']
           if row['benchmark']=='bugsinpy' and (not args.case_id or row['id'] in args.case_id)]
    args.checkouts.mkdir(parents=True,exist_ok=True)
    args.archives.mkdir(parents=True,exist_ok=True)
    for row in cases:
        project,number=row['id'].split('__',1)
        project_root=args.bugsinpy_root/'projects'/project
        info=fields(project_root/'project.info')
        bug=fields(project_root/'bugs'/number/'bug.info')
        commit=bug['buggy_commit_id']
        if commit!=row['buggy_commit']:
            raise ValueError(f'Changed buggy commit for {row["id"]}')
        repo=args.checkouts/project
        if not (repo/'.git').exists():
            command(['git','clone','--filter=blob:none',info['github_url'],str(repo)])
        resolved=ensure_commit(repo,commit)
        archive=args.archives/(row['id']+'.tar.gz')
        if not archive.exists():archive_commit(repo,resolved,[],archive)
        tests_archive=args.archives/(row['id']+'-tests.tar.gz')
        if not tests_archive.exists():
            fixed=bug['fixed_commit_id']
            test_paths=[item for item in bug.get('test_file','').split(';') if item]
            if not test_paths or any(Path(item).is_absolute() or '..' in Path(item).parts
                                     for item in test_paths):
                raise ValueError(f'Invalid official test paths for {row["id"]}')
            fixed_resolved=ensure_commit(repo,fixed)
            archive_commit(repo,fixed_resolved,test_paths,tests_archive)
        print(json.dumps({'case':row['id'],'buggy_commit':resolved,'archive':str(archive),
                          'tests_archive':str(tests_archive)}),flush=True)


if __name__=='__main__':main()
