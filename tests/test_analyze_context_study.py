"""Formal-analysis gates and paired statistics use the frozen matrix denominator."""
import importlib.util
from pathlib import Path

import pytest


PATH = Path(__file__).resolve().parents[1] / 'scripts' / 'analyze_context_study.py'
SPEC = importlib.util.spec_from_file_location('analyze_context_study', PATH)
analysis = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(analysis)


def fixture_rows():
    coverage = []
    trials = []
    for case in ('short_case', 'long_case'):
        difficulty = case.split('_')[0]
        for seed in ('2026', '2027'):
            for policy in ('full_history', 'sliding_window'):
                status = ('unresolved' if case == 'long_case' and policy == 'sliding_window'
                          else 'resolved')
                coverage.append({'benchmark': 'bugsinpy', 'difficulty': difficulty,
                                 'instance_id': case, 'seed': seed, 'policy': policy,
                                 'status': status})
                trials.append({'instance_id': case, 'seed': seed, 'policy': policy,
                               'total_tokens': 100 if policy == 'full_history' else 50,
                               'model_calls': 3 if policy == 'full_history' else 2,
                               'tool_calls': 4 if policy == 'full_history' else 3})
    return coverage, trials


def test_complete_matrix_and_paired_strata():
    coverage, trials = fixture_rows()
    assert analysis.audit(coverage, trials)['complete']
    comparison = next(r for r in analysis.paired_strata(coverage, trials, repeats=200)
                      if r['benchmark'] == 'all')
    assert comparison['paired_cases'] == 2
    assert comparison['paired_runs'] == 4
    assert comparison['resolved_delta_pp'] == -50
    assert comparison['token_delta'] == -50
    assert comparison['model_call_delta'] == -1
    seeds = [r for r in analysis.seed_summary(coverage, trials)
             if r['benchmark'] == 'all' and r['policy'] == 'sliding_window']
    assert len(seeds) == 2
    assert all(r['pass_rate'] == .5 and r['planned'] == 2 for r in seeds)


def test_incomplete_matrix_rejected_but_interim_labeled():
    coverage, trials = fixture_rows()
    coverage[-1]['status'] = 'missing'
    trials.pop()
    with pytest.raises(ValueError, match='incomplete'):
        analysis.audit(coverage, trials)
    interim = analysis.audit(coverage, trials, allow_partial=True)
    assert interim['planned'] == 8
    assert interim['status_counts']['missing'] == 1
    assert not interim['complete']


def test_duplicate_or_unlisted_trial_rejected():
    coverage, trials = fixture_rows()
    with pytest.raises(ValueError, match='duplicate'):
        analysis.audit(coverage + [coverage[0]], trials)
    with pytest.raises(ValueError, match='duplicate or absent'):
        analysis.audit(coverage, trials + [trials[0]])
