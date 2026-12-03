import importlib.util
import os
from pathlib import Path


SPEC = importlib.util.spec_from_file_location('watch_context_matrix',
    Path(__file__).resolve().parents[1] / 'scripts' / 'watch_context_matrix.py')
watch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(watch)


def test_restart_only_after_safe_model_preflight(tmp_path):
    console = tmp_path/'console.log'
    error = tmp_path/'queue.err.log'
    error.write_text(f'RuntimeError: Agent failed; see {console}\n', encoding='utf-8')
    console.write_text('\n$ run\nModelPreflightUnavailable: Model identity preflight unavailable\n'
                       'During task with name model\n', encoding='utf-8')
    assert watch.preflight_safe(error)
    console.write_text(console.read_text(encoding='utf-8') +
                       '\n$ run\nRuntimeError: Previous model outcome uncertain\n', encoding='utf-8')
    assert not watch.preflight_safe(error)
    error.write_text('RuntimeError: Agent failed; no console path\n', encoding='utf-8')
    assert not watch.preflight_safe(error)
    error.write_text('ModelPreflightRejected: Token-count preflight HTTP 500\n', encoding='utf-8')
    assert not watch.preflight_safe(error)


def test_completion_requires_all_judge_files(tmp_path):
    root = tmp_path/'runs'
    (root/'trials'/'a'/'full_history-s2026').mkdir(parents=True)
    (root/'trials'/'a'/'full_history-s2026'/'judge-result.json').write_text('{}')
    assert not watch.completed({'run_root':str(root),'expected_judgments':2})
    assert watch.completed({'run_root':str(root),'expected_judgments':1})


def test_pid_reuse_does_not_count_as_original_process():
    assert watch.alive(os.getpid())
    assert not watch.alive(os.getpid(), ['C:/not-the-current-program/ssh.exe'])


def test_tick_restarts_only_safe_controller_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(watch, 'healthy', lambda port: True)
    monkeypatch.setattr(watch, 'alive', lambda pid, argv=None: False)
    monkeypatch.setattr(watch, 'completed', lambda controller: False)
    launches = []
    monkeypatch.setattr(watch, 'start', lambda *args: launches.append(args) or 1234)
    state = {'tunnels':[{'port':28109,'pid':50,'attempts':0}],
             'controllers':[{'name':'safe','pid':10,'attempts':0,'argv':['python','queue.py'],
                             'run_root':str(tmp_path),'expected_judgments':1,
                             'err_log':str(tmp_path/'safe.err'), 'out_log':str(tmp_path/'safe.out')},
                            {'name':'uncertain','pid':20,'attempts':0,'argv':['python','queue.py'],
                             'run_root':str(tmp_path),'expected_judgments':1,
                             'err_log':str(tmp_path/'bad.err'), 'out_log':str(tmp_path/'bad.out')}]}
    monkeypatch.setattr(watch, 'preflight_safe', lambda path: Path(path).name == 'safe.err')
    config = {'cwd':str(tmp_path),'state_path':str(tmp_path/'watch-state.json')}
    assert watch.tick(config, state)
    assert len(launches) == 1
    assert state['controllers'][0]['pid'] == 1234
    assert state['controllers'][0]['attempts'] == 1
    assert state['controllers'][1]['terminal'] == 'needs_audit'
    assert not watch.tick(config, state)  # retry backoff prevents a tight loop
    assert len(launches) == 1


def test_tick_replaces_dead_tunnel_before_any_controller_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(watch,'healthy',lambda port: False)
    monkeypatch.setattr(watch,'alive',lambda pid,argv=None: False)
    launches=[]
    monkeypatch.setattr(watch,'start',lambda *args: launches.append(args) or 555)
    state={'tunnels':[{'port':28110,'pid':43524,'argv':['ssh.exe','-N'],
                       'attempts':0,'out_log':str(tmp_path/'out'),
                       'err_log':str(tmp_path/'err')}],
           'controllers':[{'name':'queue','pid':0,'argv':['python','queue.py']} ]}
    assert watch.tick({'cwd':str(tmp_path),'state_path':str(tmp_path/'state.json')},state)
    assert state['tunnels'][0]['pid']==555 and state['tunnels'][0]['attempts']==1
    assert state['controllers'][0]['pid']==0
    assert len(launches)==1
