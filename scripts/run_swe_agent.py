"""Run one native framework against a public issue and isolated task container.

This controller never loads the trusted benchmark dataset or gold patches.
Invoke with each framework's own locked Python environment.
"""
import argparse
import importlib.metadata
import json
import platform
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'src'))
from trainingprogram.agent_backend import CountedChatBackend
from trainingprogram.agent_gateway import model_gateway
from trainingprogram.agent_ledger import AgentLedger, BudgetExceeded
from trainingprogram.common import ensure_config, read_json, write_json, sha256
from trainingprogram.swe_tools import ToolRuntime
from trainingprogram.swe_workspace import DockerWorkspace
from trainingprogram.agent_context import CONTEXT_POLICIES


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--framework',choices=['langgraph','qwen-agent','deepagents'],required=True)
    parser.add_argument('--issue',type=Path,required=True,help='Public allowlisted issue JSON, not the dataset')
    parser.add_argument('--run-dir',type=Path,required=True)
    parser.add_argument('--base-url',required=True)
    parser.add_argument('--model',required=True,help='Exact artifact alias returned by the inference service')
    parser.add_argument('--context-policy',choices=CONTEXT_POLICIES,default='structured_memory')
    parser.add_argument('--seed',type=int,default=2026)
    parser.add_argument('--temperature',type=float,default=.2)
    parser.add_argument('--top-p',type=float,default=.95)
    parser.add_argument('--max-tokens',type=int,default=4096)
    parser.add_argument('--context-tokens',type=int,default=8192)
    parser.add_argument('--max-calls',type=int,default=100)
    parser.add_argument('--max-steps',type=int,default=30,help='Agent decision steps; summary calls are separate')
    parser.add_argument('--max-total-tokens',type=int,default=100000)
    parser.add_argument('--max-active-seconds',type=int,default=1800)
    parser.add_argument('--memory-gib',type=int,default=8)
    parser.add_argument('--policy',choices=['interactive','fixed_policy'],default='interactive')
    parser.add_argument('--decision',type=Path,help='Approval decision JSON with sequence, decision, reviewer, feedback')
    args=parser.parse_args()
    issue=read_json(args.issue)
    if set(issue)!={'instance_id','repo','base_commit','problem_statement','image'}:
        raise ValueError('Issue input must contain only the five public fields')
    folder=args.run_dir.resolve()
    package={'langgraph':'langgraph','qwen-agent':'qwen-agent','deepagents':'deepagents'}[args.framework]
    config={k:v for k,v in vars(args).items() if k not in {'decision','run_dir','issue','base_url'}}
    packages={d.metadata['Name']:d.version for d in importlib.metadata.distributions()}
    root=Path(__file__).resolve().parents[1]
    source_hashes={str(p.relative_to(root)):sha256(p) for p in sorted((root/'src/trainingprogram').glob('*.py'))}
    source_hashes['scripts/run_swe_agent.py']=sha256(Path(__file__))
    config.update(issue=issue,framework_version=importlib.metadata.version(package),packages=packages,source_hashes=source_hashes)
    ensure_config(folder/'controller',config)
    write_json(folder/'controller/environment.json',{'python':sys.version,'platform':platform.platform(),
        'packages':packages})
    ledger=AgentLedger(folder/'accounting',dict(max_calls=args.max_calls,
        max_total_tokens=args.max_total_tokens,max_active_seconds=args.max_active_seconds))
    backend=CountedChatBackend(args.base_url,args.model,ledger,seed=args.seed,temperature=args.temperature,
        top_p=args.top_p,max_output_tokens=args.max_tokens,context_tokens=args.context_tokens)
    workspace=DockerWorkspace(folder/'workspace',issue,memory_gib=args.memory_gib)
    runtime=ToolRuntime(workspace,ledger,args.policy)
    decision=read_json(args.decision) if args.decision else None
    workspace.start()
    try:
        if args.framework=='qwen-agent':
            from trainingprogram.qwen_swe import run_qwen
            with model_gateway(backend) as gateway:
                state=run_qwen(runtime,backend,gateway,decision)
        elif args.framework=='langgraph':
            from trainingprogram.langgraph_swe import run_langgraph
            state=run_langgraph(runtime,backend,decision,context_policy=args.context_policy,max_steps=args.max_steps)
        else:
            from trainingprogram.deep_swe import run_deep
            state=run_deep(runtime,backend,decision)
        patch=workspace.patch()
        (folder/'model.patch').write_text(patch,encoding='utf-8',newline='\n')
        write_json(folder/'status.json',{'phase':state['phase'],'awaiting_approval':state.get('awaiting_approval',False),
            'instance_id':issue['instance_id'],'framework':args.framework,'judged':False})
        if state['phase']=='finished':
            prediction={'instance_id':issue['instance_id'],'model_name_or_path':args.framework+'/'+args.model,
                        'model_patch':patch}
            (folder/'prediction.jsonl').write_text(json.dumps(prediction)+'\n',encoding='utf-8')
        print(json.dumps(read_json(folder/'status.json'),ensure_ascii=False))
    except BaseException as error:
        write_json(folder/'failure.json',{'type':type(error).__name__,'message':str(error),
            'traceback':traceback.format_exc(),'judged':False})
        if isinstance(error,BudgetExceeded):
            # A budget stop is a real agent outcome, not grounds to discard its
            # patch or sample a new answer. Export for independent evaluation,
            # while retaining the non-success terminal state.
            try:
                patch=workspace.patch()
                (folder/'model.patch').write_text(patch,encoding='utf-8',newline='\n')
                prediction={'instance_id':issue['instance_id'],
                    'model_name_or_path':args.framework+'/'+args.model,'model_patch':patch}
                (folder/'prediction.jsonl').write_text(json.dumps(prediction)+'\n',encoding='utf-8')
                write_json(folder/'status.json',{'phase':'budget_exhausted','judged':False,
                    'instance_id':issue['instance_id'],'framework':args.framework,'reason':str(error)})
            except Exception as export_error:
                write_json(folder/'patch-export-error.json',{'type':type(export_error).__name__,
                    'message':str(export_error)})
        raise
    finally:
        workspace.stop()


if __name__=='__main__':
    main()
