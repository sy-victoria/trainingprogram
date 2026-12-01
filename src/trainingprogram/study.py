"""Explicit full-dataset GGUF study queue; other quantizers remain separate gates."""
from .common import ROOT, data_root, digest, ensure_config, exclusive, read_json, safe_name, sha256, write_json
from .evaluation import dataset, generate, judge, task_filename
from .experiment import managed_service
from .models import quantize
from .reporting import score
from .sandbox import get_sandbox


def plan(study_id, config):
    safe_name(study_id)
    jobs=[]
    variants=next(r['variants'] for r in config['quantization_routes'] if r['backend']=='llama.cpp')
    for model in config['models']:
        size=model.rsplit('-',1)[-1]
        for variant in variants:
            variant='BF16' if variant=='original' else variant
            for benchmark in ('humaneval','mbpp'):
                for sampling in config['sampling']:
                    for seed in sampling['seeds']:
                        name=safe_name(f'{study_id}-{size}-{variant}-{benchmark}-{sampling["name"]}-{seed}')
                        jobs.append(dict(run=name,size=size,variant=variant,benchmark=benchmark,
                            generation=dict(seed=seed,temperature=sampling['temperature'],top_p=sampling['top_p'],
                                            max_tokens=config['generation']['max_tokens'])))
    return jobs


def execute(study_id, config, port=28085):
    jobs=plan(study_id,config)
    folder=data_root()/'studies'/safe_name(study_id)
    source={p.name:sha256(p) for p in sorted((ROOT/'src/trainingprogram').glob('*.py'))}
    datasets={b:dataset(b)['raw_sha256'] for b in ('humaneval','mbpp')}
    with exclusive(data_root()/'.experiment.lock'):
        ensure_config(folder,dict(jobs=jobs,source_hashes=source,datasets=datasets,scope='GGUF route only'))
        get_sandbox().probe()
        state={'status':'running','jobs':{}}
        if (folder/'status.json').exists():
            state=read_json(folder/'status.json'); state['status']='running'
        try:
            groups=list(dict.fromkeys((j['size'],j['variant']) for j in jobs))
            for size,variant in groups:
                group=[j for j in jobs if (j['size'],j['variant'])==(size,variant)]
                pending=[]
                for job in group:
                    run=data_root()/'runs'/job['run']
                    if (run/'config.json').exists():
                        c=read_json(run/'config.json')
                        samples=[run/'samples'/task_filename(i) for i in c['task_ids']]
                        if any(p.exists() and read_json(p)['status']!='generated' for p in samples):
                            raise RuntimeError('Non-generated sample requires audit, not automatic resampling: '+job['run'])
                        if all(p.exists() for p in samples):
                            continue
                    pending.append(job)
                if pending:
                    if variant!='BF16': quantize(size,variant)
                    with managed_service(size,variant,port,timeout=600):
                        for job in pending:
                            state['current']=job['run']; write_json(folder/'status.json',state)
                            generate(job['run'],size,variant,'full',port,benchmark=job['benchmark'],generation=job['generation'])
                            run=data_root()/'runs'/job['run']
                            c=read_json(run/'config.json')
                            if any(read_json(run/'samples'/task_filename(i))['status']!='generated' for i in c['task_ids']):
                                raise RuntimeError('Generation failed; inspect persisted samples: '+job['run'])
                for job in group:
                    state['current']=job['run']; write_json(folder/'status.json',state)
                    judge(job['run'])
                    run=data_root()/'runs'/job['run']
                    judgments={v['task_id']:v for p in (run/'judgments').glob('*.json') for v in [read_json(p)]}
                    result=score(read_json(run/'config.json'),judgments)
                    state['jobs'][job['run']]=result; write_json(folder/'status.json',state)
                    if not result['complete'] or result['infrastructure_errors']:
                        raise RuntimeError('Incomplete judging or infrastructure error: '+job['run'])
            state['status']='complete'
        except BaseException as error:
            state.update(status='stopped',error_type=type(error).__name__,error=str(error))
            raise
        finally:
            write_json(folder/'status.json',state)
    return state
