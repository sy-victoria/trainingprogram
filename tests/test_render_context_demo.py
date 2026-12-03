import importlib.util
import sys
from pathlib import Path

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0,str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location('render_context_demo',
    SCRIPTS / 'render_context_demo.py')
demo = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(demo)


def test_demo_selects_judged_divergence_not_pending_trial():
    coverage = [
        {'instance_id':'case','seed':'2026','policy':'full_history','status':'resolved'},
        {'instance_id':'case','seed':'2026','policy':'sliding_window','status':'unresolved'},
        {'instance_id':'case','seed':'2026','policy':'history_summary','status':'unjudged'},
    ]
    trials = [dict(instance_id=row['instance_id'],seed=row['seed'],policy=row['policy'],
                   total_tokens=100+i) for i,row in enumerate(coverage)]
    selected = demo.choose_pair(coverage,trials)
    assert selected[0] and selected[4] == 'sliding_window'
    assert demo.short('a|b`c') == "a\\|b'c"
    with pytest.raises(ValueError,match='No independently judged pair'):
        demo.choose_pair(coverage,trials,case_id='other')


def test_bug_judge_proof_requires_actual_case_id(tmp_path):
    run = tmp_path/'run'
    run.mkdir()
    (run/'judge-result.json').write_text('{"resolved_ids":[],"unresolved_ids":["case"],'
                                         '"reason":"Empty patch"}',encoding='utf-8')
    assert 'Empty patch' in demo.judge_proof(run,'case','bugsinpy')
    with pytest.raises(ValueError,match='omitted case'):
        demo.judge_proof(run,'different','bugsinpy')


def test_swe_empty_patch_is_a_judged_failure(tmp_path):
    run = tmp_path/'run'
    run.mkdir()
    (run/'judge-result.json').write_text('{"resolved_ids":[],"unresolved_ids":[],'
                                         '"empty_patch_ids":["case"]}',encoding='utf-8')
    assert '空补丁' in demo.judge_proof(run,'case','swebench_verified')
