"""Cross-check each context-study CSV outcome against its independent judge."""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from analyze_context_study import audit, read_csv


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def verify_accounting(row,run):
    ledger = read(run/'accounting'/'ledger.json')
    events = ledger['events']
    calls = int(row['model_calls'])
    if ledger.get('inflight') is not None or ledger['calls'] != calls or len(events) != calls:
        raise ValueError(f'Model call ledger incomplete or inconsistent: {run}')
    totals = [event['usage'] for event in events]
    prompt = sum(x.get('prompt_tokens',0) for x in totals)
    completion = sum(x.get('completion_tokens',0) for x in totals)
    cached = sum(x.get('prompt_tokens_details',{}).get('cached_tokens',0) for x in totals)
    token_total = sum(x.get('total_tokens',0) for x in totals)
    if (ledger['tokens'] != token_total or token_total != prompt + completion
            or prompt != int(row['prompt_tokens'])
            or completion != int(row['completion_tokens'])
            or cached != int(row['cached_prompt_tokens'])
            or token_total != int(row['total_tokens'])
            or calls != int(row['agent_decisions']) + int(row['summary_calls'])
            or calls != int(row['requests_recorded'])
            or abs(ledger['active_seconds'] - float(row['active_seconds'])) > .002):
        raise ValueError(f'Token, request or time accounting differs from CSV: {run}')


def verify_trial(row, prepared=None):
    case = row['instance_id']
    run = Path(row['run_dir'])
    result = read(run/'judge-result.json')
    status = read(run/'status.json')
    if status.get('phase') not in {'finished','budget_exhausted'}:
        raise ValueError(f'Nonterminal Agent status: {run}')
    verify_accounting(row,run)
    if case in result.get('infra_failure_ids',[]):
        raise ValueError(f'Infrastructure failure: {run}')
    if case in result.get('ambiguous_failure_ids',[]) + result.get('error_ids',[]):
        raise ValueError(f'Ambiguous or errored judge: {run}')
    resolved = case in result.get('resolved_ids',[])
    unresolved = case in result.get('unresolved_ids',[])
    empty = case in result.get('empty_patch_ids',[])
    bugs_empty = (row['benchmark'] == 'bugsinpy' and unresolved
                  and result.get('reason') == 'Empty patch')
    if sum((resolved,unresolved,empty)) != 1:
        raise ValueError(f'Judge must classify case exactly once: {run}')
    if row['status'] != ('resolved' if resolved else 'unresolved'):
        raise ValueError(f'CSV and judge disagree: {run}')
    patch = run/'model.patch'
    if (not patch.exists() or (resolved and not patch.stat().st_size)
            or ((empty or bugs_empty) and patch.stat().st_size)):
        raise ValueError(f'Patch size contradicts judge: {run}')
    if row['benchmark'] == 'bugsinpy':
        if bugs_empty:
            if result.get('judge_exit') is not None:
                raise ValueError(f'Bugs empty patch was unexpectedly executed: {run}')
        elif result.get('reason') == 'Patch changes tests or renames paths':
            if resolved or result.get('judge_exit') is not None:
                raise ValueError(f'Prohibited Bugs patch has inconsistent judge: {run}')
        elif resolved != (result.get('judge_exit') == 0):
            raise ValueError(f'Bugs judge exit contradicts outcome: {run}')
        elif not (run/'judge-console.log').exists():
            raise ValueError(f'Bugs judge execution log absent: {run}')
        if prepared is not None and not (empty or bugs_empty):
            validation = read(Path(prepared)/case/'validation.json')
            if (result.get('source_archive_sha256') != validation['source_archive_sha256']
                    or result.get('image_id') != validation['image_id']):
                raise ValueError(f'Bugs source or image lock differs: {run}')
    elif row['benchmark'] == 'swebench_verified':
        if result.get('empty_patch_instances',0) and not empty:
            raise ValueError(f'SWE empty-patch count contradicts IDs: {run}')
        if not empty:
            case_root = run.parents[2]
            reports = list((case_root/'judge'/run.name/'logs'/'evaluation').glob('**/report.json'))
            if len(reports) != 1:
                raise ValueError(f'Expected one official SWE report: {run}')
            detail = read(reports[0])[case]
            if detail.get('resolved') is not resolved:
                raise ValueError(f'Official SWE report contradicts summary: {run}')
            if resolved:
                tests = detail['tests_status']
                if (not detail.get('patch_successfully_applied')
                        or tests['FAIL_TO_PASS']['failure'] or tests['PASS_TO_PASS']['failure']):
                    raise ValueError(f'SWE resolved without required tests: {run}')
    else:
        raise ValueError(f'Unknown benchmark: {row["benchmark"]}')
    return 'empty_patch' if empty or bugs_empty else ('resolved' if resolved else 'unresolved')


def verify(summary, prepared=None, allow_partial=False):
    coverage = read_csv(Path(summary)/'coverage.csv')
    trials = read_csv(Path(summary)/'trials.csv')
    gate = audit(coverage,trials,allow_partial=allow_partial)
    coverage_map = {(x['instance_id'],x['seed'],x['policy']):x for x in coverage}
    counted = Counter()
    for trial in trials:
        key = (trial['instance_id'],trial['seed'],trial['policy'])
        row = dict(trial,status=coverage_map[key]['status'])
        if row['status'] in {'resolved','unresolved'}:
            counted[verify_trial(row,prepared)] += 1
    if counted['resolved'] != gate['status_counts']['resolved'] or (
            counted['unresolved'] + counted['empty_patch'] != gate['status_counts']['unresolved']):
        raise ValueError('Per-trial evidence count differs from coverage')
    return {'planned':gate['planned'],'complete':gate['complete'],
            'coverage_sha256':hashlib.sha256((Path(summary)/'coverage.csv').read_bytes()).hexdigest(),
            'trials_sha256':hashlib.sha256((Path(summary)/'trials.csv').read_bytes()).hexdigest(),
            'verified_judgments':sum(counted.values()),'categories':dict(counted)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--summary',type=Path,required=True)
    parser.add_argument('--prepared',type=Path)
    parser.add_argument('--allow-partial',action='store_true')
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    result = verify(args.summary,args.prepared,args.allow_partial)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False))


if __name__ == '__main__':
    main()
