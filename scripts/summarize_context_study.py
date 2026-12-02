"""Produce auditable per-trial and paired context-strategy summaries."""
import argparse
import csv
import hashlib
import json
import statistics
from collections import defaultdict
from pathlib import Path


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def collect(manifest, root):
    cases={row['id']:row for row in read(manifest)['cases']}
    rows=[]
    for status_path in sorted((root/'trials').glob('*/*/status.json')):
        run=status_path.parent
        case=cases[run.parent.name]
        config=read(run/'controller/config.json')
        ledger=read(run/'accounting/ledger.json')
        judge=read(run/'judge-result.json') if (run/'judge-result.json').exists() else None
        operations=list((run/'workspace/control/operations').glob('*.json'))
        requests=list((run/'accounting/requests').glob('*.json'))
        decisions=[p for p in (run/'workspace/langgraph/model_steps').glob('*.json')
                   if 'response' in read(p)]
        summaries=[p for p in (run/'workspace/langgraph/summaries').glob('*.json')
                   if 'response' in read(p)]
        usage=[event.get('usage',{}) for event in ledger.get('events',[])]
        row={'benchmark':case['benchmark'],'difficulty':case['difficulty'],
             'instance_id':case['id'],'policy':config['context_policy'],'seed':config['seed'],
             'phase':read(status_path)['phase'],'judged':judge is not None,
             'resolved':int(case['id'] in judge['resolved_ids']) if judge else '',
             'infra_failure':int(case['id'] in judge['infra_failure_ids']) if judge else '',
             'model_calls':ledger['calls'],'agent_decisions':len(decisions),
             'summary_calls':len(summaries),
             'prompt_tokens':sum(e.get('prompt_tokens',0) for e in usage),
             'completion_tokens':sum(e.get('completion_tokens',0) for e in usage),
             'cached_prompt_tokens':sum(e.get('prompt_tokens_details',{}).get('cached_tokens',0)
                                        for e in usage),
             'total_tokens':ledger['tokens'],'active_seconds':round(ledger['active_seconds'],3),
             'tool_calls':len(operations),'requests_recorded':len(requests),
             'patch_bytes':(run/'model.patch').stat().st_size if (run/'model.patch').exists() else 0,
             'run_dir':str(run)}
        rows.append(row)
    return rows


def collect_roots(manifest, roots):
    """Merge distributed runs only when their shared experiment settings match."""
    roots = [Path(root) for root in roots]
    if not roots:
        raise ValueError('At least one run root is required')
    baseline = None
    manifest_hash = hashlib.sha256(Path(manifest).read_bytes()).hexdigest()
    rows = []
    seen = set()
    for root in roots:
        config = read(root / 'config.json')
        if config['manifest_sha256'] != manifest_hash:
            raise ValueError(f'Manifest does not match run configuration: {root}')
        shared = {key: config[key] for key in
                  ('manifest_sha256', 'model', 'model_sha256', 'seeds',
                   'policies', 'generation', 'limits')}
        if baseline is None:
            baseline = (shared, config['implementation_hashes'])
        else:
            if shared != baseline[0]:
                raise ValueError(f'Run configuration differs: {root}')
            for path in set(config['implementation_hashes']) & set(baseline[1]):
                if config['implementation_hashes'][path] != baseline[1][path]:
                    raise ValueError(f'Implementation differs in {path}: {root}')
        for row in collect(manifest, root):
            key = (row['instance_id'], row['seed'], row['policy'])
            if key in seen:
                raise ValueError(f'Duplicate trial {key} in {root}')
            seen.add(key)
            rows.append(row)
    return rows


def expand_roots(explicit, parents):
    roots = list(explicit or [])
    for parent in parents or []:
        roots.extend(sorted(path for path in Path(parent).iterdir()
                            if path.is_dir() and (path / 'config.json').exists()))
    if not roots:
        raise ValueError('Provide at least one --run-root or a populated --run-root-parent')
    return roots


def summarize(rows):
    groups=defaultdict(list)
    for row in rows:
        groups[(row['benchmark'],row['difficulty'],row['policy'])].append(row)
        groups[('all','all',row['policy'])].append(row)
    output=[]
    for (benchmark,difficulty,policy),sample in sorted(groups.items()):
        judged=[r for r in sample if r['judged'] and not r['infra_failure']]
        output.append({'benchmark':benchmark,'difficulty':difficulty,'policy':policy,
            'runs':len(sample),'valid_judgements':len(judged),
            'infra_failures':sum(bool(r['infra_failure']) for r in sample),
            'unjudged':sum(not r['judged'] for r in sample),
            'resolved':sum(r['resolved'] for r in judged),
            'resolve_rate':(sum(r['resolved'] for r in judged)/len(judged)) if judged else '',
            'mean_tokens':statistics.mean(r['total_tokens'] for r in judged) if judged else '',
            'median_tokens':statistics.median(r['total_tokens'] for r in judged) if judged else '',
            'mean_calls':statistics.mean(r['model_calls'] for r in judged) if judged else '',
            'mean_tool_calls':statistics.mean(r['tool_calls'] for r in judged) if judged else ''})
    return output


def paired(rows):
    index={(r['instance_id'],r['seed'],r['policy']):r for r in rows if r['judged'] and not r['infra_failure']}
    comparison=[]
    for policy in sorted({r['policy'] for r in rows}-{'full_history'}):
        pairs=[]
        for (case,seed,kind),baseline in index.items():
            if kind!='full_history':continue
            other=index.get((case,seed,policy))
            if other:pairs.append((baseline,other))
        if not pairs:continue
        ratios=[o['total_tokens']/b['total_tokens'] for b,o in pairs if b['total_tokens']]
        comparison.append({'policy':policy,'paired_runs':len(pairs),
            'resolved_delta_pp':100*statistics.mean(o['resolved']-b['resolved'] for b,o in pairs),
            'token_delta':statistics.mean(o['total_tokens']-b['total_tokens'] for b,o in pairs),
            'token_ratio':statistics.mean(ratios) if ratios else '',
            'model_call_delta':statistics.mean(o['model_calls']-b['model_calls'] for b,o in pairs),
            'tool_call_delta':statistics.mean(o['tool_calls']-b['tool_calls'] for b,o in pairs)})
    return comparison


def coverage(manifest, rows, seeds, policies):
    index = {(row['instance_id'], row['seed'], row['policy']): row for row in rows}
    result = []
    for case in read(manifest)['cases']:
        for seed in seeds:
            for policy in policies:
                row = index.get((case['id'], seed, policy))
                status = ('missing' if row is None else
                          'unjudged' if not row['judged'] else
                          'infra_failure' if row['infra_failure'] else
                          'resolved' if row['resolved'] else 'unresolved')
                result.append({'benchmark': case['benchmark'], 'difficulty': case['difficulty'],
                               'instance_id': case['id'], 'seed': seed,
                               'policy': policy, 'status': status,
                               'run_dir': row['run_dir'] if row else ''})
    return result


def write_csv(path,rows):
    if not rows:return
    with path.open('w',newline='',encoding='utf-8-sig') as output:
        writer=csv.DictWriter(output,fieldnames=list(rows[0]))
        writer.writeheader();writer.writerows(rows)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--run-root',type=Path,action='append',
                        help='Repeat for each independent run directory')
    parser.add_argument('--run-root-parent',type=Path,action='append',
                        help='Repeat for directories containing per-case run roots')
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    roots=expand_roots(args.run_root,args.run_root_parent)
    rows=collect_roots(args.manifest,roots)
    config=read(roots[0]/'config.json')
    matrix=coverage(args.manifest,rows,config['seeds'],config['policies'])
    write_csv(args.output/'trials.csv',rows)
    write_csv(args.output/'strategy-summary.csv',summarize(rows))
    write_csv(args.output/'paired-differences.csv',paired(rows))
    write_csv(args.output/'coverage.csv',matrix)
    print(json.dumps({'trials':len(rows),'judged':sum(r['judged'] for r in rows),
        'resolved':sum(r['resolved'] for r in rows if r['judged']),
        'coverage':{status:sum(item['status']==status for item in matrix)
                    for status in ('resolved','unresolved','infra_failure','unjudged','missing')}}))


if __name__=='__main__':main()
