"""Keep SSH model tunnels alive and resume only preflight-safe study stoppages.

The local JSON config is deliberately outside Git. It contains exact controller
commands, initial PIDs, run roots and tunnel endpoints. Unknown failures stop
that controller and remain for manual audit; no uncertain model request is retried.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def save(path, value):
    path = Path(path)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temp.replace(path)


def alive(pid, argv=None):
    if not pid:
        return False
    try:
        import psutil
    except ImportError:
        return False
    try:
        process = psutil.Process(pid)
        if not process.is_running() or process.status() == psutil.STATUS_ZOMBIE:
            return False
        if argv is None:
            return True
        actual = process.cmdline()
        expected = list(argv)
        return (len(actual) == len(expected)
                and os.path.normcase(actual[0]) == os.path.normcase(expected[0])
                and actual[1:] == expected[1:])
    except (OSError, psutil.Error):
        return False


def healthy(port):
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3) as response:
            return json.load(response).get('status') == 'ok'
    except (OSError, ValueError):
        return False


def start(argv, cwd, out_path, err_path):
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    with open(out_path, 'ab', buffering=0) as output, open(err_path, 'ab', buffering=0) as error:
        return subprocess.Popen(argv, cwd=cwd, stdout=output, stderr=error,
                                creationflags=flags, stdin=subprocess.DEVNULL).pid


def preflight_safe(error_log):
    """Return true only when the failed model call never sent a generation request."""
    path = Path(error_log)
    for _ in range(3):
        if not path.exists():
            return False
        text = path.read_text(encoding='utf-8', errors='replace')
        boundary = text.rfind('\n$ ')
        tail = text[boundary:] if boundary >= 0 else text
        marker = 'ModelPreflightUnavailable:'
        if marker in tail:
            return not re.search(r'(?:RuntimeError|ValueError|JSONDecodeError|HTTPStatusError):',
                                 tail[tail.rfind(marker) + len(marker):])
        matches = re.findall(r'^RuntimeError: .+?; see (.+?console\.log)\s*$', tail, re.M)
        if not matches:
            return False
        path = Path(matches[-1].strip())
    return False


def completed(controller):
    root = Path(controller['run_root'])
    return len(list(root.rglob('judge-result.json'))) == controller['expected_judgments']


def tick(config, state):
    changed = False
    for tunnel in state['tunnels']:
        if healthy(tunnel['port']):
            continue
        if alive(tunnel['pid'], tunnel['argv']):
            continue  # The SSH process may still be connecting; do not duplicate it.
        tunnel['attempts'] += 1
        tunnel['pid'] = start(tunnel['argv'], config['cwd'],
                              tunnel['out_log'], tunnel['err_log'])
        changed = True
    if not all(healthy(tunnel['port']) for tunnel in state['tunnels']):
        return changed
    for controller in state['controllers']:
        if controller.get('terminal') or alive(controller['pid'], controller['argv']):
            continue
        if time.time() < controller.get('next_retry_at', 0):
            continue
        if completed(controller):
            controller['terminal'] = 'complete'
        elif preflight_safe(controller['err_log']):
            controller['attempts'] += 1
            controller['next_retry_at'] = time.time() + min(
                300, 20 * 2 ** min(controller['attempts'], 4))
            base = Path(config['state_path']).parent / 'watch'
            controller['out_log'] = str(base / f"{controller['name']}-retry-{controller['attempts']}.out.log")
            controller['err_log'] = str(base / f"{controller['name']}-retry-{controller['attempts']}.err.log")
            controller['pid'] = start(controller['argv'], config['cwd'],
                                      controller['out_log'], controller['err_log'])
        else:
            controller['terminal'] = 'needs_audit'
        changed = True
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--poll-seconds', type=int, default=20)
    args = parser.parse_args()
    config = read(args.config)
    state_path = Path(config['state_path'])
    state = read(state_path) if state_path.exists() else {
        'tunnels': config['tunnels'], 'controllers': config['controllers']}
    if not state_path.exists():
        save(state_path, state)
    while True:
        if tick(config, state):
            save(state_path, state)
            print(json.dumps({'tunnels': [(x['port'], x['pid']) for x in state['tunnels']],
                              'controllers': [(x['name'], x['pid'], x.get('terminal'))
                                              for x in state['controllers']]}), flush=True)
        if all(x.get('terminal') for x in state['controllers']):
            break
        time.sleep(args.poll_seconds)
    if any(x['terminal'] != 'complete' for x in state['controllers']):
        sys.exit(2)


if __name__ == '__main__':
    main()
