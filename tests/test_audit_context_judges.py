import importlib.util
import json
import sys
from pathlib import Path

import pytest


SCRIPTS = Path(__file__).resolve().parents[1]/'scripts'
sys.path.insert(0,str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location('audit_context_judges',
                                              SCRIPTS/'audit_context_judges.py')
judge = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(judge)


def write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value),encoding='utf-8')


def accounted_row(run, **fields):
    write(run/'accounting'/'ledger.json',{'calls':1,'tokens':10,'active_seconds':1.0,
          'inflight':None,'events':[{'usage':{'prompt_tokens':8,'completion_tokens':2,
                                              'total_tokens':10,
                                              'prompt_tokens_details':{'cached_tokens':3}}}]})
    return dict(fields,run_dir=str(run),model_calls='1',agent_decisions='1',summary_calls='0',
                prompt_tokens='8',completion_tokens='2',cached_prompt_tokens='3',
                total_tokens='10',requests_recorded='1',active_seconds='1.0')


def test_bug_result_must_match_exit_and_locked_image(tmp_path):
    case='bug'
    run=tmp_path/'trials'/case/'full_history-s2026'
    write(run/'status.json',{'phase':'finished'})
    write(run/'judge-result.json',{'resolved_ids':[case],'unresolved_ids':[],
          'infra_failure_ids':[],'judge_exit':0,'source_archive_sha256':'source','image_id':'image'})
    (run/'model.patch').write_text('diff --git a/a.py b/a.py\n',encoding='utf-8')
    (run/'judge-console.log').write_text('1 passed',encoding='utf-8')
    prepared=tmp_path/'prepared'
    write(prepared/case/'validation.json',{'source_archive_sha256':'source','image_id':'image'})
    row=accounted_row(run,instance_id=case,benchmark='bugsinpy',status='resolved')
    assert judge.verify_trial(row,prepared)=='resolved'
    write(prepared/case/'validation.json',{'source_archive_sha256':'source','image_id':'other'})
    with pytest.raises(ValueError,match='image lock'):
        judge.verify_trial(row,prepared)


def test_swe_empty_patch_is_valid_failure_but_infra_is_not(tmp_path):
    case='swe-case'
    run=tmp_path/'case-root'/'trials'/case/'sliding_window-s2026'
    write(run/'status.json',{'phase':'budget_exhausted'})
    write(run/'judge-result.json',{'resolved_ids':[],'unresolved_ids':[],
          'empty_patch_ids':[case],'empty_patch_instances':1,'infra_failure_ids':[]})
    (run/'model.patch').write_text('',encoding='utf-8')
    row=accounted_row(run,instance_id=case,benchmark='swebench_verified',status='unresolved')
    assert judge.verify_trial(row)=='empty_patch'
    result=json.loads((run/'judge-result.json').read_text(encoding='utf-8'))
    result['infra_failure_ids']=[case]
    write(run/'judge-result.json',result)
    with pytest.raises(ValueError,match='Infrastructure failure'):
        judge.verify_trial(row)


def test_bugs_prohibited_test_edit_is_counted_as_failure(tmp_path):
    case='bug'
    run=tmp_path/'trials'/case/'full_history-s2026'
    write(run/'status.json',{'phase':'finished'})
    write(run/'judge-result.json',{'resolved_ids':[],'unresolved_ids':[case],
          'infra_failure_ids':[],'reason':'Patch changes tests or renames paths'})
    (run/'model.patch').write_text('diff --git a/tests/test_a.py b/tests/test_a.py\n',encoding='utf-8')
    row=accounted_row(run,instance_id=case,benchmark='bugsinpy',status='unresolved')
    assert judge.verify_trial(row)=='unresolved'


def test_bugs_empty_patch_is_failure_without_judge_log(tmp_path):
    case='bug'
    run=tmp_path/'trials'/case/'sliding_window-s2027'
    write(run/'status.json',{'phase':'budget_exhausted'})
    write(run/'judge-result.json',{'resolved_ids':[],'unresolved_ids':[case],
          'infra_failure_ids':[],'reason':'Empty patch'})
    (run/'model.patch').write_text('',encoding='utf-8')
    row=accounted_row(run,instance_id=case,benchmark='bugsinpy',status='unresolved')
    assert judge.verify_trial(row)=='empty_patch'


def test_ledger_disagreement_rejected(tmp_path):
    run=tmp_path/'run'
    row=accounted_row(run,instance_id='x',benchmark='bugsinpy',status='resolved')
    row['total_tokens']='9'
    with pytest.raises(ValueError,match='accounting differs'):
        judge.verify_accounting(row,run)
