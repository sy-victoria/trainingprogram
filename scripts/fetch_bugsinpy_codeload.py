"""Fetch commit-locked BugsInPy source and fixed-commit tests via GitHub codeload.

This is a fallback for machines where git clone of large histories is unreliable.
Each output archive strips codeload's repository prefix and preserves Git modes.
"""
import argparse
import hashlib
import json
import re
import tarfile
import tempfile
import time
import urllib.request
import urllib.error
from pathlib import Path


def fields(path):
    return dict(re.findall(r'^([a-z_]+)="([^"]*)"',path.read_text(),re.MULTILINE))


def archive(url, commit, paths, destination, *, max_download_seconds=900):
    if not re.fullmatch(r'[0-9a-f]{7,40}',commit):raise ValueError('Invalid commit')
    if not url.startswith('https://github.com/'):
        raise ValueError('Only GitHub project sources are supported')
    repository=url.removeprefix('https://github.com/').rstrip('/').removesuffix('.git')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repository):
        raise ValueError('Invalid GitHub repository')
    endpoint='https://codeload.github.com/'+repository+'/tar.gz/'+commit
    deadline=time.monotonic()+max_download_seconds
    for attempt in range(4):
        downloaded=None
        try:
            if time.monotonic()>deadline:
                raise TimeoutError(f'Archive download exceeded {max_download_seconds}s: {endpoint}')
            with (urllib.request.urlopen(endpoint,timeout=60) as response,
                  tempfile.NamedTemporaryFile(delete=False) as temp):
                downloaded=Path(temp.name)
                while block:=response.read(1024*1024):
                    if time.monotonic()>deadline:
                        raise TimeoutError(f'Archive download exceeded {max_download_seconds}s: {endpoint}')
                    temp.write(block)
            break
        except urllib.error.HTTPError as error:
            if downloaded is not None:downloaded.unlink(missing_ok=True)
            if error.code == 404:
                raise FileNotFoundError(f'Commit archive unavailable: {endpoint}') from error
            if attempt==3:raise
            time.sleep(5*(attempt+1))
        except Exception:
            if downloaded is not None:downloaded.unlink(missing_ok=True)
            if attempt==3 or time.monotonic()>deadline:raise
            time.sleep(5*(attempt+1))
    if downloaded is None:raise RuntimeError('Archive download produced no file')
    selected=set(paths)
    seen=set()
    destination.parent.mkdir(parents=True,exist_ok=True)
    staged=destination.with_suffix('.tmp')
    try:
        with (tarfile.open(downloaded,'r:gz') as source,
              tarfile.open(staged,'w:gz',compresslevel=1) as output):
            for item in source:
                pieces=Path(item.name).parts
                if len(pieces)<2:continue
                relative=Path(*pieces[1:]).as_posix()
                if relative.startswith('../') or relative.startswith('/'):
                    raise ValueError('Unsafe codeload member')
                if selected and relative not in selected and not any(
                        path.startswith(relative+'/') for path in selected):
                    continue
                item.name=relative
                if item.isfile():
                    output.addfile(item,source.extractfile(item))
                else:
                    output.addfile(item)
                if relative in selected:seen.add(relative)
        if selected!=seen:
            raise ValueError(f'Official fixed-commit test paths missing: {sorted(selected-seen)}')
        staged.replace(destination)
    finally:
        downloaded.unlink(missing_ok=True)
        staged.unlink(missing_ok=True)
    return hashlib.sha256(destination.read_bytes()).hexdigest()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--bugsinpy-root',type=Path,required=True)
    parser.add_argument('--archives',type=Path,required=True)
    parser.add_argument('--case-id',action='append')
    parser.add_argument('--continue-on-error',action='store_true',
                        help='Log individual archive failures and continue other cases')
    parser.add_argument('--max-download-seconds',type=int,default=900)
    args=parser.parse_args()
    rows=json.loads(args.manifest.read_text(encoding='utf-8'))['cases']
    for row in rows:
        if row['benchmark']!='bugsinpy' or (args.case_id and row['id'] not in args.case_id):continue
        project,number=row['id'].split('__',1)
        root=args.bugsinpy_root/'projects'/project
        info=fields(root/'project.info')
        bug=fields(root/'bugs'/number/'bug.info')
        if bug['buggy_commit_id']!=row['buggy_commit']:
            raise ValueError('Changed bug commit')
        source=args.archives/(row['id']+'.tar.gz')
        tests=args.archives/(row['id']+'-tests.tar.gz')
        try:
            if not source.exists():archive(info['github_url'],bug['buggy_commit_id'],[],source,
                                           max_download_seconds=args.max_download_seconds)
            test_paths=[item for item in bug.get('test_file','').split(';') if item]
            if not test_paths:raise ValueError('No official test files')
            if not tests.exists():archive(info['github_url'],bug['fixed_commit_id'],test_paths,tests,
                                          max_download_seconds=args.max_download_seconds)
            print(json.dumps({'case':row['id'],'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
                              'tests_sha256':hashlib.sha256(tests.read_bytes()).hexdigest()}),flush=True)
        except Exception as error:
            if not args.continue_on_error:raise
            print(json.dumps({'case':row['id'],'error_type':type(error).__name__,
                              'error':str(error)}),flush=True)


if __name__=='__main__':main()
