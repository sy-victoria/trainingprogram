import hashlib
import json
import sys
import zipfile
from pathlib import Path

import pytest


sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from analyze_context_study import write_csv
from export_context_results import export


def write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value),encoding='utf-8')


def test_export_scrubs_paths_and_packages_locked_evidence(tmp_path):
    cases=[{'id':'case-bug','benchmark':'bugsinpy'},
           {'id':'case-swe','benchmark':'swebench_verified'}]
    manifest=tmp_path/'manifest.json'
    write(manifest,{'cases':cases})
    manifest_hash=hashlib.sha256(manifest.read_bytes()).hexdigest()
    replacement=tmp_path/'replacement.json';write(replacement,{})
    shards=tmp_path/'shards.json';write(shards,{})
    summary=tmp_path/'summary';summary.mkdir()
    analysis=tmp_path/'analysis';analysis.mkdir()
    coverage=[];trials=[]
    policies=('full_history','sliding_window','history_summary',
              'tool_output_pruning','history_retrieval','structured_memory')
    for case in cases:
        root=tmp_path/'private-runs'/case['id']
        write(root/'config.json',{'manifest_sha256':manifest_hash,'model':'m',
            'model_sha256':'f'*64,'seeds':[2026,2027,2028], 'policies':policies,
            'generation':{'temperature':.2},'limits':{'max_steps':30},
            'implementation_hashes':{'agent.py':'a'*64}})
        for seed in (2026,2027,2028):
            for policy in policies:
                run=root/'trials'/case['id']/f'{policy}-s{seed}'
                write(run/'status.json',{'phase':'finished'})
                write(run/'controller/config.json',{'policy':policy,'seed':seed})
                write(run/'accounting/ledger.json',{'calls':1,'tokens':10})
                write(run/'judge-result.json',{'resolved_ids':[case['id']]})
                (run/'model.patch').write_text('patch',encoding='utf-8')
                key={'instance_id':case['id'],'seed':str(seed),'policy':policy,
                     'benchmark':case['benchmark'],'run_dir':str(run)}
                trials.append(key)
                coverage.append(dict(key,status='resolved'))
    write_csv(summary/'coverage.csv',coverage)
    write_csv(summary/'trials.csv',trials)
    write_csv(summary/'strategy-summary.csv',[{'policy':'full_history','resolved':36}])
    write_csv(summary/'paired-differences.csv',[{'policy':'sliding_window','delta':0}])
    write_csv(analysis/'seed-summary.csv',[{'seed':2026,'policy':'full_history'}])
    write_csv(analysis/'paired-strata.csv',[{'policy':'sliding_window','delta':0}])
    hashes={f'{name}_sha256':hashlib.sha256((summary/f'{name}.csv').read_bytes()).hexdigest()
            for name in ('coverage','trials')}
    write(analysis/'audit.json',dict(planned=36,complete=True,**hashes))
    judge=tmp_path/'judge-audit.json'
    write(judge,dict(planned=36,complete=True,verified_judgments=36,**hashes))
    infra=tmp_path/'infra-attempts'
    attempt=infra/'case-swe'/'attempt1'
    write(attempt/'retry-audit.json',{'retry_scope':'entire trial','reason':'read timeout',
          'archived_relative_path':'infra-attempts/case-swe/attempt1','retry_number':1})
    write(attempt/'accounting/ledger.json',{'calls':1,'inflight':{'id':1}})
    public=tmp_path/'public';raw=tmp_path/'raw.zip'
    metadata=export(manifest,replacement,shards,summary,analysis,judge,public,raw,infra)
    assert metadata['planned']==36 and metadata['model_sha256']=='f'*64
    assert metadata['infrastructure_retry_attempts']==1
    assert len(json.loads((public/'infra-retries.json').read_text()))==1
    assert str(tmp_path) not in (public/'trials.csv').read_text(encoding='utf-8-sig')
    assert 'raw/bugsinpy/case-bug/full_history-s2026' in (public/'trials.csv').read_text(encoding='utf-8-sig')
    with zipfile.ZipFile(raw) as archive:
        assert len(archive.namelist())==36*5+2
    with pytest.raises(ValueError,match='must be empty'):
        export(manifest,replacement,shards,summary,analysis,judge,public)
