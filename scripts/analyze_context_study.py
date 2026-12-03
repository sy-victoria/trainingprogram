"""Audit a completed context study and calculate paired, stratified results.

Inputs are the CSV files produced by summarize_context_study.py. Partial runs
are rejected by default so a teacher-facing table cannot silently omit cases.
"""
import argparse
import csv
import hashlib
import json
import random
import statistics
from collections import defaultdict
from pathlib import Path


VALID = {'resolved', 'unresolved'}


def read_csv(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def write_csv(path, rows):
    if not rows:
        raise ValueError(f'No rows to write: {path}')
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def audit(coverage, trials, allow_partial=False):
    keys = [(r['instance_id'], r['seed'], r['policy']) for r in coverage]
    if len(keys) != len(set(keys)):
        raise ValueError('Coverage contains duplicate case/seed/policy keys')
    counts = {status: sum(r['status'] == status for r in coverage)
              for status in ('resolved', 'unresolved', 'infra_failure', 'unjudged', 'missing')}
    unknown = sorted({r['status'] for r in coverage} - set(counts))
    if unknown:
        raise ValueError(f'Unknown coverage status: {unknown}')
    trial_keys = [(r['instance_id'], r['seed'], r['policy']) for r in trials]
    if len(trial_keys) != len(set(trial_keys)) or not set(trial_keys) <= set(keys):
        raise ValueError('Trial keys are duplicate or absent from coverage')
    expected_trials = counts['resolved'] + counts['unresolved'] + counts['infra_failure'] + counts['unjudged']
    if len(trials) != expected_trials:
        raise ValueError(f'Trial count {len(trials)} != coverage entries {expected_trials}')
    if not allow_partial and any(counts[s] for s in ('infra_failure', 'unjudged', 'missing')):
        raise ValueError(f'Formal matrix incomplete: {counts}')
    return {'planned': len(coverage), 'recorded': len(trials), 'status_counts': counts,
            'complete': not any(counts[s] for s in ('infra_failure', 'unjudged', 'missing'))}


def seed_summary(coverage, trials):
    metrics = {(r['instance_id'], r['seed'], r['policy']): r for r in trials}
    groups = defaultdict(list)
    for row in coverage:
        groups[(row['benchmark'], row['difficulty'], row['seed'], row['policy'])].append(row)
        groups[('all', 'all', row['seed'], row['policy'])].append(row)
    output = []
    for (benchmark, difficulty, seed, policy), sample in sorted(groups.items()):
        judged = [r for r in sample if r['status'] in VALID]
        records = [metrics[(r['instance_id'], r['seed'], r['policy'])] for r in judged]
        output.append({'benchmark': benchmark, 'difficulty': difficulty, 'seed': seed,
                       'policy': policy, 'planned': len(sample), 'judged': len(judged),
                       'resolved': sum(r['status'] == 'resolved' for r in judged),
                       'pass_rate': sum(r['status'] == 'resolved' for r in judged) / len(judged) if judged else '',
                       'mean_tokens': statistics.mean(int(r['total_tokens']) for r in records) if records else '',
                       'mean_model_calls': statistics.mean(int(r['model_calls']) for r in records) if records else '',
                       'mean_tool_calls': statistics.mean(int(r['tool_calls']) for r in records) if records else ''})
    return output


def paired_strata(coverage, trials, bootstrap_seed=314159, repeats=2000):
    metrics = {(r['instance_id'], r['seed'], r['policy']): r for r in trials}
    by_key = {(r['instance_id'], r['seed'], r['policy']): r for r in coverage if r['status'] in VALID}
    policies = sorted({r['policy'] for r in coverage} - {'full_history'})
    strata = sorted({(r['benchmark'], r['difficulty']) for r in coverage})
    output = []
    for benchmark, difficulty in [('all', 'all')] + strata:
        for policy in policies:
            per_case = defaultdict(list)
            for (case, seed, kind), baseline in by_key.items():
                if kind != 'full_history':
                    continue
                if benchmark != 'all' and (baseline['benchmark'], baseline['difficulty']) != (benchmark, difficulty):
                    continue
                other = by_key.get((case, seed, policy))
                if other is None:
                    continue
                b, o = metrics[(case, seed, kind)], metrics[(case, seed, policy)]
                per_case[case].append((int(other['status'] == 'resolved') - int(baseline['status'] == 'resolved'),
                                       int(o['total_tokens']) - int(b['total_tokens']),
                                       int(o['model_calls']) - int(b['model_calls']),
                                       int(o['tool_calls']) - int(b['tool_calls'])))
            if not per_case:
                continue
            case_values = [tuple(statistics.mean(values[i] for values in records)
                                 for i in range(4)) for records in per_case.values()]
            all_pairs = [values for records in per_case.values() for values in records]
            rng = random.Random(bootstrap_seed)
            ci = []
            for column in range(2):
                draws = sorted(statistics.mean(rng.choice(case_values)[column]
                                                for _ in case_values) for _ in range(repeats))
                ci.append((draws[int(.025 * repeats)], draws[min(repeats - 1, int(.975 * repeats))]))
            output.append({'benchmark': benchmark, 'difficulty': difficulty, 'policy': policy,
                           'paired_cases': len(per_case), 'paired_runs': len(all_pairs),
                           'resolved_delta_pp': 100 * statistics.mean(x[0] for x in all_pairs),
                           'resolved_delta_ci_low_pp': 100 * ci[0][0],
                           'resolved_delta_ci_high_pp': 100 * ci[0][1],
                           'token_delta': statistics.mean(x[1] for x in all_pairs),
                           'token_delta_ci_low': ci[1][0], 'token_delta_ci_high': ci[1][1],
                           'model_call_delta': statistics.mean(x[2] for x in all_pairs),
                           'tool_call_delta': statistics.mean(x[3] for x in all_pairs)})
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--summary', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--allow-partial', action='store_true', help='Label incomplete interim results explicitly')
    args = parser.parse_args()
    coverage = read_csv(args.summary / 'coverage.csv')
    trials = read_csv(args.summary / 'trials.csv')
    result = audit(coverage, trials, args.allow_partial)
    result['coverage_sha256'] = hashlib.sha256(
        (args.summary / 'coverage.csv').read_bytes()).hexdigest()
    result['trials_sha256'] = hashlib.sha256(
        (args.summary / 'trials.csv').read_bytes()).hexdigest()
    args.output.mkdir(parents=True, exist_ok=True)
    write_csv(args.output / 'seed-summary.csv', seed_summary(coverage, trials))
    comparisons = paired_strata(coverage, trials)
    if comparisons:
        write_csv(args.output / 'paired-strata.csv', comparisons)
    (args.output / 'audit.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
