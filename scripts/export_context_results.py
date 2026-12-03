"""Export a complete public study summary and an optional local raw-evidence ZIP."""
import argparse
import csv
import hashlib
import json
import shutil
import subprocess
import zipfile
from pathlib import Path

from analyze_context_study import audit, read_csv


def digest(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024*1024),b''):
            value.update(chunk)
    return value.hexdigest()


def audit_sources(summary, analysis, judge_audit, expected):
    coverage = read_csv(summary/'coverage.csv')
    trials = read_csv(summary/'trials.csv')
    result = audit(coverage,trials)
    if result['planned'] != expected or len(trials) != expected:
        raise ValueError('Observed result count differs from the frozen matrix')
    hashes = {f'{name}_sha256':digest(summary/f'{name}.csv')
              for name in ('coverage','trials')}
    for path in (analysis/'audit.json',judge_audit):
        record = json.loads(path.read_text(encoding='utf-8'))
        if (not record.get('complete') or record.get('planned') != expected
                or any(record.get(key) != value for key,value in hashes.items())):
            raise ValueError(f'Incomplete or stale audit: {path}')
    judged = json.loads(judge_audit.read_text(encoding='utf-8'))
    if judged.get('verified_judgments') != expected:
        raise ValueError('Independent judge audit has missing trials')
    return coverage,trials,hashes


def public_path(row):
    return f"raw/{row['benchmark']}/{row['instance_id']}/{row['policy']}-s{row['seed']}"


def write_public_csv(source, output):
    rows = read_csv(source)
    for row in rows:
        if row.get('run_dir'):
            row['run_dir'] = public_path(row)
    if not rows:
        raise ValueError(f'Cannot export empty CSV: {source}')
    with output.open('w',newline='',encoding='utf-8-sig') as stream:
        writer = csv.DictWriter(stream,fieldnames=list(rows[0]))
        writer.writeheader();writer.writerows(rows)


def raw_files(run, benchmark):
    fixed = ['status.json','controller/config.json','accounting/ledger.json',
             'model.patch','prediction.jsonl','judge-result.json']
    for name in fixed:
        path = run/name
        if path.exists():
            yield name,path
    patterns = ['accounting/requests/*.json','accounting/model/*.json',
                'workspace/control/operations/*.json','workspace/langgraph/model_steps/*.json',
                'workspace/langgraph/summaries/*.json','workspace/langgraph/tool_errors/*.json']
    for pattern in patterns:
        for path in sorted(run.glob(pattern)):
            yield path.relative_to(run).as_posix(),path
    if benchmark == 'bugsinpy':
        path = run/'judge-console.log'
        if path.exists():
            yield 'judge-console.log',path
    elif benchmark == 'swebench_verified':
        judge = run.parents[2]/'judge'/run.name
        for pattern in ('logs/evaluation/**/report.json',
                        'logs/evaluation/**/test_output.txt'):
            for path in sorted(judge.glob(pattern)):
                yield 'judge/'+path.relative_to(judge).as_posix(),path


def provenance_rows(trials):
    output = []
    for row in trials:
        run = Path(row['run_dir'])
        files = dict(raw_files(run,row['benchmark']))
        for required in ('status.json','controller/config.json','accounting/ledger.json',
                         'model.patch','judge-result.json'):
            if required not in files:
                raise ValueError(f'Missing raw evidence {required}: {run}')
        output.append({'instance_id':row['instance_id'],'seed':row['seed'],
                       'policy':row['policy'],'benchmark':row['benchmark'],
                       'run_dir':public_path(row),
                       'status_sha256':digest(files['status.json']),
                       'config_sha256':digest(files['controller/config.json']),
                       'ledger_sha256':digest(files['accounting/ledger.json']),
                       'patch_sha256':digest(files['model.patch']),
                       'judge_sha256':digest(files['judge-result.json']),
                       'raw_file_count':len(files)})
    return output


def infrastructure_attempts(folder):
    if folder is None:
        return []
    output = []
    for path in sorted(Path(folder).glob('**/retry-audit.json')):
        entry = json.loads(path.read_text(encoding='utf-8'))
        if entry.get('retry_scope') != 'entire trial' or not entry.get('reason'):
            raise ValueError(f'Incomplete infrastructure retry audit: {path}')
        relative = Path(entry.get('archived_relative_path',''))
        if (relative.is_absolute() or not relative.parts or relative.parts[0] != 'infra-attempts'
                or '..' in relative.parts or (Path(folder).parent/relative).resolve() != path.parent.resolve()):
            raise ValueError(f'Infrastructure retry path differs from archive: {path}')
        ledger = path.parent/'accounting'/'ledger.json'
        if not ledger.exists():
            raise ValueError(f'Infrastructure retry lost original ledger: {path}')
        output.append({**entry,'retry_audit_sha256':digest(path),
                       'original_ledger_sha256':digest(ledger)})
    return output


def export(manifest, replacement_audit, shards, summary, analysis,
           judge_audit, public_dir, raw_zip=None, infra_attempts=None):
    specification = json.loads(manifest.read_text(encoding='utf-8'))
    planned = len(specification['cases']) * 3 * 6
    coverage,trials,hashes = audit_sources(summary,analysis,judge_audit,planned)
    if len(coverage) != planned:
        raise ValueError('Coverage matrix has wrong size')
    if raw_zip is not None and raw_zip.exists():
        raise ValueError(f'Raw ZIP already exists: {raw_zip}')
    if public_dir.exists() and any(public_dir.iterdir()):
        raise ValueError(f'Public export directory must be empty: {public_dir}')
    provenance = provenance_rows(trials)
    retries = infrastructure_attempts(infra_attempts)
    configs = {}
    for row in trials:
        config = json.loads((Path(row['run_dir']).parents[2]/'config.json').read_text(encoding='utf-8'))
        if config['manifest_sha256'] != digest(manifest):
            raise ValueError(f'Run root does not match frozen manifest: {row["run_dir"]}')
        shared = {key:config[key] for key in ('model','model_sha256','seeds','policies',
                                             'generation','limits','implementation_hashes')}
        previous = configs.setdefault(row['benchmark'],shared)
        if shared != previous:
            raise ValueError(f'Run root configuration differs: {row["run_dir"]}')
    model_hashes = {value['model_sha256'] for value in configs.values()}
    if len(model_hashes) != 1:
        raise ValueError('Benchmarks used different model artifacts')
    public_dir.mkdir(parents=True,exist_ok=True)
    for source,name in ((manifest,'manifest.json'),
                        (replacement_audit,'replacement-audit.json'),
                        (shards,'shards.json'),(judge_audit,'judge-audit.json')):
        shutil.copyfile(source,public_dir/name)
    for name in ('coverage.csv','trials.csv','strategy-summary.csv','paired-differences.csv'):
        write_public_csv(summary/name,public_dir/name)
    for name in ('seed-summary.csv','paired-strata.csv'):
        write_public_csv(analysis/name,public_dir/name)
    shutil.copyfile(analysis/'audit.json',public_dir/'analysis-audit.json')
    for benchmark,config in configs.items():
        (public_dir/f'config-{benchmark}.json').write_text(
            json.dumps(config,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    with (public_dir/'provenance.csv').open('w',newline='',encoding='utf-8-sig') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(provenance[0]))
        writer.writeheader();writer.writerows(provenance)
    source_commit = subprocess.run(['git','rev-parse','HEAD'],capture_output=True,text=True,
                                   check=True).stdout.strip()
    metadata={'planned':planned,'source_commit':source_commit,
              'manifest_sha256':digest(manifest),'input_csv_sha256':hashes,
              'model_sha256':next(iter(model_hashes)),
              'infrastructure_retry_attempts':len(retries),
              'raw_evidence':'Separate local ZIP; public CSV paths are relative and contain no workstation paths'}
    (public_dir/'export.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2)+'\n',
                                          encoding='utf-8')
    (public_dir/'infra-retries.json').write_text(
        json.dumps(retries,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    if raw_zip is not None:
        raw_zip.parent.mkdir(parents=True,exist_ok=True)
        with zipfile.ZipFile(raw_zip,'w',compression=zipfile.ZIP_DEFLATED,
                             compresslevel=6,allowZip64=True) as archive:
            for row in trials:
                for name,path in raw_files(Path(row['run_dir']),row['benchmark']):
                    archive.write(path,f'{public_path(row)}/{name}')
            if infra_attempts is not None:
                folder = Path(infra_attempts)
                for record in retries:
                    attempt = folder.parent/record['archived_relative_path']
                    if not attempt.resolve().is_relative_to(folder.resolve()):
                        raise ValueError(f'Infrastructure attempt escaped archive root: {attempt}')
                    for pattern in ('retry-audit.json','console.log','accounting/ledger.json',
                                    'accounting/requests/*.json','accounting/model/*.json',
                                    'workspace/langgraph/model_steps/*.json',
                                    'workspace/langgraph/summaries/*.json'):
                        for path in sorted(attempt.glob(pattern)):
                            archive.write(path,record['archived_relative_path']+'/'
                                          +path.relative_to(attempt).as_posix())
    return metadata


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--replacement-audit',type=Path,required=True)
    parser.add_argument('--shards',type=Path,required=True)
    parser.add_argument('--summary',type=Path,required=True)
    parser.add_argument('--analysis',type=Path,required=True)
    parser.add_argument('--judge-audit',type=Path,required=True)
    parser.add_argument('--public-dir',type=Path,required=True)
    parser.add_argument('--raw-zip',type=Path)
    parser.add_argument('--infra-attempts',type=Path)
    args=parser.parse_args()
    print(json.dumps(export(args.manifest,args.replacement_audit,args.shards,
        args.summary,args.analysis,args.judge_audit,args.public_dir,args.raw_zip,
        args.infra_attempts),
        ensure_ascii=False))


if __name__=='__main__':main()
