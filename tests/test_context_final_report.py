import json
import hashlib
import sys
from pathlib import Path

import pytest

docx = pytest.importorskip('docx')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from analyze_context_study import paired_strata, seed_summary, write_csv
from build_context_final_report import build, LABELS
from summarize_context_study import summarize


def test_final_report_uses_judged_matrix_and_actual_trace(tmp_path):
    cases = [{'id':'case-short','benchmark':'bugsinpy','difficulty':'short'},
             {'id':'case-long','benchmark':'swebench_verified','difficulty':'long'}]
    manifest = tmp_path/'manifest.json'
    manifest.write_text(json.dumps({'cases':cases}),encoding='utf-8')
    summary_dir, analysis_dir = tmp_path/'summary', tmp_path/'analysis'
    summary_dir.mkdir();analysis_dir.mkdir()
    coverage, trials = [], []
    for case in cases:
        for seed in ('2026','2027','2028'):
            for policy in LABELS:
                status = ('unresolved' if case['id']=='case-long' and policy=='sliding_window'
                          else 'resolved')
                run_dir = tmp_path/'runs'/case['id']/f'{policy}-s{seed}'
                coverage.append({'benchmark':case['benchmark'],'difficulty':case['difficulty'],
                                 'instance_id':case['id'],'seed':seed,'policy':policy,
                                 'status':status,'run_dir':str(run_dir)})
                trials.append({'benchmark':case['benchmark'],'difficulty':case['difficulty'],
                               'instance_id':case['id'],'seed':seed,'policy':policy,
                               'judged':True,'infra_failure':0,'resolved':int(status=='resolved'),
                               'total_tokens':100 if policy=='full_history' else 75,
                               'model_calls':3,'tool_calls':2,'run_dir':str(run_dir)})
    write_csv(summary_dir/'coverage.csv',coverage)
    write_csv(summary_dir/'trials.csv',trials)
    write_csv(summary_dir/'strategy-summary.csv',summarize(trials))
    write_csv(analysis_dir/'seed-summary.csv',seed_summary(coverage,trials))
    write_csv(analysis_dir/'paired-strata.csv',paired_strata(coverage,trials,repeats=100))
    sources={f'{name}_sha256':hashlib.sha256((summary_dir/f'{name}.csv').read_bytes()).hexdigest()
             for name in ('coverage','trials')}
    (analysis_dir/'audit.json').write_text(json.dumps(dict(complete=True,planned=36,**sources)))
    judge_audit=tmp_path/'judge-audit.json'
    judge_audit.write_text(json.dumps(dict(complete=True,planned=36,
                                         verified_judgments=36,**sources)))
    infra=tmp_path/'infra-attempts'
    retry=infra/'case-long'/'attempt1'/'retry-audit.json'
    retry.parent.mkdir(parents=True)
    retry.write_text(json.dumps({'original_relative_path':'swe-gpu6/case-long/history_summary-s2026',
                                 'reason':'read timeout','retry_scope':'entire trial',
                                 'model_calls_reserved':2,'tokens_reserved':1024}))
    output = tmp_path/'teacher.docx'
    result = build(manifest,summary_dir,analysis_dir,judge_audit,output,infra)
    assert result['complete'] and result['planned']==36
    document = docx.Document(output)
    paragraphs = '\n'.join(item.text for item in document.paragraphs)
    assert '研究目的' in paragraphs and '实际运行记录' in paragraphs
    assert 'case-long' in paragraphs and '2026' in paragraphs
    assert '基础设施重试共 1 次' in paragraphs
    assert '预留模型调用 2 次、Token 1,024' in paragraphs
    assert len(document.tables)>=4

    judge_audit.write_text(json.dumps(dict(complete=True,planned=36,
                                         verified_judgments=35,**sources)))
    with pytest.raises(ValueError,match='Not all independent judgments'):
        build(manifest,summary_dir,analysis_dir,judge_audit,tmp_path/'invalid.docx',infra)
