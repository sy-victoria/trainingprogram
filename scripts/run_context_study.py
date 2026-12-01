"""Run the locked six-policy SWE-bench matrix and its independent official judge.

The controller receives only a public issue JSON. Gold patches and test metadata
remain in the trusted study process and are never mounted in task containers.
Every trial is a separate directory; reruns resume the same controller state.
"""
import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from trainingprogram.agent_context import CONTEXT_POLICIES
from trainingprogram.common import ensure_config, read_json, write_json
from trainingprogram.swe_tasks import load_verified, public_issue

ROOT = Path(__file__).resolve().parents[1]
SEEDS = (2026, 2027, 2028)


def implementation_hashes():
    files = [*sorted((ROOT / 'src/trainingprogram').glob('*.py')),
             ROOT / 'scripts/run_swe_agent.py', Path(__file__)]
    return {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in files}


def command(argv, log):
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('a', encoding='utf-8') as stream:
        stream.write('\n$ ' + json.dumps([str(x) for x in argv]) + '\n')
        stream.flush()
        return subprocess.run([str(x) for x in argv], stdout=stream,
                              stderr=subprocess.STDOUT, check=False).returncode


def image_digest(tag):
    inspect = subprocess.run(['docker', 'image', 'inspect', tag, '--format', '{{json .RepoDigests}}'],
                             capture_output=True, text=True, check=True)
    candidates = json.loads(inspect.stdout)
    repo = tag.rsplit(':', 1)[0]
    matching = [item for item in candidates if item.startswith(repo + '@sha256:')]
    if len(matching) != 1:
        raise RuntimeError(f'No unique digest for {tag}: {candidates}')
    return matching[0]


def judge(run, case_id, dataset, worker, root):
    prediction = run / 'prediction.jsonl'
    if not prediction.exists():
        raise RuntimeError(f'Missing prediction for {run}')
    run_id = 'ctx_' + case_id.replace('-', '_').replace('__', '_') + '_' + run.name
    report = root / 'judge' / run.name / 'logs/evaluation' / run_id / 'results.json'
    if report.exists():
        return read_json(report)
    output = root / 'judge' / run.name
    output.mkdir(parents=True, exist_ok=True)
    cmd = ['docker', 'run', '--rm', '-v', '/var/run/docker.sock:/var/run/docker.sock',
           '-v', f'{dataset.resolve()}:/input/verified.json:ro',
           '-v', f'{prediction.resolve()}:/input/prediction.jsonl:ro',
           '-v', f'{output.resolve()}:/results', worker,
           '--dataset_name', '/input/verified.json', '--predictions_path', '/input/prediction.jsonl',
           '--instance_ids', case_id, '--max_workers', '1', '--run_id', run_id]
    if command(cmd, output / 'judge-console.log') or not report.exists():
        raise RuntimeError(f'Official judge failed for {run}; see {output / "judge-console.log"}')
    return read_json(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--dataset', type=Path, required=True)
    parser.add_argument('--dataset-manifest', type=Path, required=True)
    parser.add_argument('--run-root', type=Path, required=True)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--model', required=True)
    parser.add_argument('--model-sha256',required=True)
    parser.add_argument('--worker', default='trainingprogram-swebench:02e7a74')
    parser.add_argument('--case-id', action='append')
    parser.add_argument('--seed', type=int, action='append')
    parser.add_argument('--policy', choices=CONTEXT_POLICIES, action='append')
    parser.add_argument('--skip-judge', action='store_true')
    args = parser.parse_args()
    rows = read_json(args.manifest)['cases']
    selected = [row for row in rows if row['benchmark'] == 'swebench_verified' and
                (args.case_id is None or row['id'] in args.case_id)]
    if not selected:
        raise ValueError('No SWE-bench cases selected')
    dataset = load_verified(args.dataset, args.dataset_manifest)
    root = args.run_root.resolve()
    if len(args.model_sha256)!=64 or any(c not in '0123456789abcdef' for c in args.model_sha256):
        raise ValueError('Exact model artifact SHA-256 required')
    ensure_config(root,{'manifest_sha256':hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
        'dataset_manifest_sha256':hashlib.sha256(args.dataset_manifest.read_bytes()).hexdigest(),
        'model':args.model,'model_sha256':args.model_sha256,
        'seeds':SEEDS,'policies':CONTEXT_POLICIES,
        'generation':{'temperature':0.2,'top_p':0.95,'max_tokens':2048,'context_tokens':16384},
        'limits':{'agent_decisions':30,'total_model_calls':60,'total_tokens':300000,
        'active_seconds':1800},'judge_worker':args.worker,
        'implementation_hashes':implementation_hashes()})
    for row in selected:
        case_id = row['id']
        instance = dataset[case_id]
        tag = instance['image']
        try:
            pinned = image_digest(tag)
        except (subprocess.CalledProcessError, RuntimeError):
            # Epoch's published images use the same task IDs and evaluation
            # scripts, with smaller shared layers. The image digest is locked
            # per trial; the official tag is a local alias for the judge.
            epoch = 'ghcr.io/epoch-research/swe-bench.eval.x86_64.' + case_id + ':latest'
            try:
                pinned = image_digest(epoch)
            except (subprocess.CalledProcessError, RuntimeError):
                if command(['docker', 'pull', epoch], root / 'images' / f'{case_id}.log'):
                    raise RuntimeError(f'Image pull failed: {epoch}')
                pinned = image_digest(epoch)
            if command(['docker', 'tag', epoch, tag], root / 'images' / f'{case_id}.log'):
                raise RuntimeError(f'Judge image alias failed: {case_id}')
        issue = public_issue(instance, pinned)
        ensure_config(root / 'image-locks' / case_id,
                      {'image': pinned, 'issue': issue})
        issue_path = root / 'public-issues' / f'{case_id}.json'
        issue_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(issue_path, issue)
        for seed in args.seed or SEEDS:
            for policy in args.policy or CONTEXT_POLICIES:
                run = root / 'trials' / case_id / f'{policy}-s{seed}'
                status = run / 'status.json'
                if not status.exists() or read_json(status).get('phase') not in {'finished', 'budget_exhausted'}:
                    cmd = [sys.executable, ROOT / 'scripts/run_swe_agent.py',
                           '--framework', 'langgraph', '--issue', issue_path, '--run-dir', run,
                           '--base-url', args.base_url, '--model', args.model,
                           '--context-policy', policy, '--seed', seed,
                           '--temperature', '0.2', '--top-p', '0.95', '--max-tokens', '2048',
                           '--context-tokens', '16384', '--max-calls', '60', '--max-steps', '30',
                           '--max-total-tokens', '300000', '--max-active-seconds', '1800',
                           '--memory-gib', '8', '--policy', 'fixed_policy']
                    returncode = command(cmd, run / 'console.log')
                    if returncode and (not status.exists() or read_json(status).get('phase') != 'budget_exhausted'):
                        raise RuntimeError(f'Agent failed; see {run / "console.log"}')
                if not args.skip_judge:
                    result = judge(run, case_id, args.dataset, args.worker, root)
                    write_json(run / 'judge-result.json', result)
                print(json.dumps({'case': case_id, 'seed': seed, 'policy': policy,
                    'phase': read_json(status)['phase'],
                    'resolved': (None if args.skip_judge else case_id in result['resolved_ids'])}), flush=True)


if __name__ == '__main__':
    main()
