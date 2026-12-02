"""Check paired reporting with infrastructure and zero-token edge cases."""
import importlib.util
import hashlib
import json
from pathlib import Path

import pytest


MODULE = Path(__file__).resolve().parents[1] / 'scripts' / 'summarize_context_study.py'
spec = importlib.util.spec_from_file_location('context_summary', MODULE)
summary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(summary)


def row(case, policy, resolved, tokens, *, infra=False):
    return {'benchmark': 'bugsinpy', 'difficulty': 'medium',
            'instance_id': case, 'seed': 2026, 'policy': policy,
            'judged': True, 'infra_failure': int(infra), 'resolved': resolved,
            'total_tokens': tokens, 'model_calls': 3, 'tool_calls': 2}


def test_paired_excludes_infrastructure_and_uses_point_difference():
    rows = [row('a', 'full_history', 0, 100),
            row('a', 'sliding_window', 1, 50),
            row('b', 'full_history', 1, 100),
            row('b', 'sliding_window', 0, 10, infra=True)]
    comparison = summary.paired(rows)
    assert comparison[0]['paired_runs'] == 1
    assert comparison[0]['resolved_delta_pp'] == 100
    assert comparison[0]['token_ratio'] == .5


def test_zero_token_baseline_has_no_ratio():
    rows = [row('a', 'full_history', 0, 0),
            row('a', 'structured_memory', 0, 0)]
    comparison = summary.paired(rows)
    assert comparison[0]['paired_runs'] == 1
    assert comparison[0]['token_ratio'] == ''


def test_group_means_exclude_infrastructure_failures():
    rows=[row('a','full_history',1,100),
          row('b','full_history',0,10000,infra=True)]
    group=next(r for r in summary.summarize(rows) if r['benchmark']=='all')
    assert group['runs']==2
    assert group['valid_judgements']==1
    assert group['infra_failures']==1
    assert group['mean_tokens']==100
    assert group['resolve_rate']==1


def test_distributed_roots_require_matching_provenance_and_unique_trials(tmp_path, monkeypatch):
    roots = [tmp_path / 'one', tmp_path / 'two']
    manifest = tmp_path / 'manifest.json'
    manifest.write_text('{"cases": []}', encoding='utf-8')
    manifest_hash = hashlib.sha256(manifest.read_bytes()).hexdigest()
    config = {'manifest_sha256': manifest_hash, 'model': 'qwen', 'model_sha256': 'weight',
              'seeds': [2026], 'policies': ['full_history'],
              'generation': {'temperature': .2}, 'limits': {'agent_decisions': 30},
              'implementation_hashes': {'src/agent.py': 'same'}}
    for root in roots:
        root.mkdir()
        (root / 'config.json').write_text(json.dumps(config), encoding='utf-8')
    cases = {roots[0]: [row('a', 'full_history', 1, 10)],
             roots[1]: [row('b', 'full_history', 0, 20)]}
    monkeypatch.setattr(summary, 'collect', lambda manifest, root: cases[root])
    assert len(summary.collect_roots(manifest, roots)) == 2
    cases[roots[1]] = [row('a', 'full_history', 0, 20)]
    with pytest.raises(ValueError, match='Duplicate trial'):
        summary.collect_roots(manifest, roots)
    changed = dict(config, model_sha256='another-weight')
    (roots[1] / 'config.json').write_text(json.dumps(changed), encoding='utf-8')
    with pytest.raises(ValueError, match='Run configuration differs'):
        summary.collect_roots(manifest, roots)
    (roots[1] / 'config.json').write_text(json.dumps(config), encoding='utf-8')
    manifest.write_text('{"cases": [1]}', encoding='utf-8')
    with pytest.raises(ValueError, match='Manifest does not match'):
        summary.collect_roots(manifest, roots)


def test_coverage_keeps_missing_and_infrastructure_runs_out_of_success(tmp_path):
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'cases': [
        {'id': 'a', 'benchmark': 'bugsinpy', 'difficulty': 'short'}]}), encoding='utf-8')
    passed = dict(row('a', 'full_history', 1, 10), run_dir='passed')
    failed_infra = dict(row('a', 'sliding_window', 0, 0, infra=True), run_dir='infra')
    result = summary.coverage(manifest, [passed, failed_infra], [2026, 2027],
                              ['full_history', 'sliding_window'])
    assert [item['status'] for item in result] == [
        'resolved', 'infra_failure', 'missing', 'missing']


def test_expands_only_configured_case_roots(tmp_path):
    parent = tmp_path / 'swe'
    configured = parent / 'case-a'
    configured.mkdir(parents=True)
    (configured / 'config.json').write_text('{}', encoding='utf-8')
    (parent / 'scratch').mkdir()
    direct = tmp_path / 'bugs'
    assert summary.expand_roots([direct], [parent]) == [direct, configured]
    with pytest.raises(ValueError, match='Provide at least one'):
        summary.expand_roots([], [parent / 'scratch'])
