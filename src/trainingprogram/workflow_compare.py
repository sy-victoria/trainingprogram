"""Coursework 2: fixed scheduling versus model scheduling, with shared ACI."""
import json
import time
import ast
import shutil
import httpx
from pathlib import Path
from typing import TypedDict

from langgraph.graph import StateGraph, START, END

from .aci import ACI
from .agent import parse_action, SYSTEM
from .common import write_json, sha256

SOURCE = 'def unique_in_order(items):\n    return sorted(set(items))\n'
TESTS = '''import unittest
from solution import unique_in_order
class Acceptance(unittest.TestCase):
    def test_empty(self): self.assertEqual(unique_in_order([]), [])
    def test_order(self): self.assertEqual(unique_in_order([3,1,3,2,1]), [3,1,2])
    def test_strings(self): self.assertEqual(unique_in_order(['b','a','b']), ['b','a'])
    def test_unique(self): self.assertEqual(unique_in_order([4,2,1]), [4,2,1])
'''
TASK = 'Fix unique_in_order(items) in solution.py: remove duplicates, preserve first occurrence order, and handle empty lists. Do not edit tests. Verify with run_tests.'
PROMPT = SYSTEM.replace('Patches need human approval.', 'Patches are automatically applied within solution.py only.')


class BudgetExceeded(Exception):
    pass


def failure_category(exc):
    if isinstance(exc, BudgetExceeded):
        return 'budget_exhausted'
    if isinstance(exc, httpx.HTTPError):
        return 'model_transport_error'
    if isinstance(exc, (ValueError, KeyError, TypeError)):
        return 'controller_protocol_error'
    return 'infrastructure_error'


def independent_acceptance(trial):
    """Reconstruct trusted tests in a separate directory; never reuse mutable tests."""
    workspace = trial.aci.workspace
    unchanged = sha256(workspace / 'tests/test_solution.py') == trial.test_hash
    source = (workspace / 'solution.py').read_text(encoding='utf-8')
    modified = source != SOURCE
    try:
        parsed = ast.parse(source)
        meaningful = ast.dump(parsed) != ast.dump(ast.parse(SOURCE)) and any(
            isinstance(node, ast.FunctionDef) and node.name == 'unique_in_order' for node in parsed.body)
    except SyntaxError:
        meaningful = False
    judge = trial.root / 'acceptance-workspace'
    (judge / 'tests').mkdir(parents=True)
    (judge / 'tests/test_solution.py').write_text(TESTS, encoding='utf-8')
    shutil.copyfile(workspace / 'solution.py', judge / 'solution.py')
    acceptance = trial.aci.sandbox.run(judge,
        ['python', '-m', 'unittest', 'discover', '-s', 'tests', '-v'], timeout=60)
    return dict(acceptance=acceptance, tests_unchanged=unchanged, source_modified=modified,
                meaningful_source_change=meaningful,
                success=acceptance['returncode'] == 0 and not acceptance.get('timeout')
                        and unchanged and modified and meaningful)


class Trial:
    def __init__(self, root, client, sandbox, conflict=False, seed=2026):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=False)
        workspace = self.root / 'workspace'
        (workspace / 'tests').mkdir(parents=True)
        (workspace / 'solution.py').write_text(SOURCE, encoding='utf-8')
        (workspace / 'tests/test_solution.py').write_text(TESTS, encoding='utf-8')
        self.test_hash = sha256(workspace / 'tests/test_solution.py')
        self.aci = ACI(workspace, self.root / 'journal', sandbox)
        self.client, self.conflict, self.seed = client, conflict, seed
        self.steps = self.calls = 0
        self.total_tokens = 0
        self.events = []
        self.messages = [{'role': 'system', 'content': PROMPT}, {'role': 'user', 'content': TASK}]

    def event(self, kind, **details):
        self.events.append({'index': len(self.events) + 1, 'kind': kind, **details})
        write_json(self.root / 'events.json', self.events)

    def state(self, phase, **details):
        write_json(self.root / 'state.json', dict(phase=phase, tool_calls=self.steps,
                   model_calls=self.calls, updated_at=time.time(), **details))

    def model(self, instruction=None):
        if self.calls >= 12:
            raise BudgetExceeded('model_calls')
        self.calls += 1
        self.state('model_request_reserved')
        if instruction:
            self.messages.append({'role': 'user', 'content': instruction})
        write_json(self.root / 'model' / f'{self.calls:02}-request.json', self.messages)
        response = self.client.chat(self.messages, max_tokens=2048, seed=self.seed, temperature=0)
        write_json(self.root / 'model' / f'{self.calls:02}-response.json', response)
        self.total_tokens += response.get('usage', {}).get('total_tokens', 0)
        self.messages.append({'role': 'assistant', 'content': response['text']})
        return parse_action(response['text'])

    def tool(self, action):
        if self.steps >= 12:
            raise BudgetExceeded('tool_calls')
        self.steps += 1
        self.state('tool_call_reserved')
        try:
            if action['tool'] == 'apply_patch':
                if action['args'].get('path') != 'solution.py':
                    raise ValueError('Only solution.py is writable')
                if self.conflict:
                    self.conflict = False
                    result = {'ok': False, 'code': 'version_conflict',
                              'error': 'File version changed; reread solution.py before retrying.',
                              'simulated': True}
                else:
                    action = {**action, 'prepared': self.aci.prepare_patch(action['args'])}
                    result = {'ok': True, 'result': self.aci.call(action, f'step-{self.steps}')}
            else:
                result = {'ok': True, 'result': self.aci.call(action, f'step-{self.steps}')}
        except (ValueError, KeyError, OSError) as exc:
            result = {'ok': False, 'error': str(exc)}
        self.event('tool', step=self.steps, action=action, result=result)
        self.messages.append({'role': 'user', 'content': json.dumps(result, ensure_ascii=False)[:16000]})
        return result

    def read(self, path):
        return self.tool({'tool': 'read_file', 'args': {'path': path}})

    def patch(self):
        action = self.model('The fixed workflow now requires apply_patch. Return only that action using exact before/after text.')
        if action['tool'] != 'apply_patch':
            raise ValueError('Workflow requires apply_patch; model cannot change schedule')
        return self.tool(action)

    def workflow(self):
        self.read('solution.py')
        self.read('tests/test_solution.py')
        result = self.patch()
        if result.get('code') == 'version_conflict':
            self.event('branch', name='one_conflict_retry')
            self.read('solution.py')
            result = self.patch()
        if not result['ok']:
            return 'patch_failed'
        result = self.tool({'tool': 'run_tests', 'args': {}})
        if not passed(result):
            self.event('branch', name='one_test_failure_retry')
            self.read('solution.py')
            self.patch()
            result = self.tool({'tool': 'run_tests', 'args': {}})
        return 'finished' if passed(result) else 'tests_failed'

    def agent(self):
        class State(TypedDict):
            status: str

        def decide(state):
            action = self.model()
            if action['tool'] == 'finish':
                self.event('finish', action=action)
                return {'status': 'finished'}
            self.tool(action)
            return {'status': 'running'}

        graph = StateGraph(State)
        graph.add_node('decide', decide)
        graph.add_edge(START, 'decide')
        graph.add_conditional_edges('decide', lambda s: END if s['status'] == 'finished' else 'decide')
        return graph.compile().invoke({'status': 'running'}, {'recursion_limit': 30})['status']

    def run(self, version):
        if version not in {'agent', 'workflow'}:
            raise ValueError('Unknown controller')
        started = time.monotonic()
        write_json(self.root / 'config.json', dict(version=version, conflict=self.conflict,
                   seed=self.seed, tool_budget=12, model_budget=12, task=TASK, prompt=PROMPT,
                   schema_version=2, max_tokens=2048, temperature=0,
                   model=getattr(self.client, 'model', 'mock'),
                   initial_source_sha256=sha256(self.aci.workspace / 'solution.py'),
                   tests_sha256=self.test_hash))
        category = None
        self.state('controller_running')
        try:
            status = getattr(self, version)()
        except BudgetExceeded as exc:
            status = 'budget_exhausted:' + str(exc)
            category = failure_category(exc)
        except Exception as exc:
            status = 'error:' + type(exc).__name__
            category = failure_category(exc)
            self.event('error', message=str(exc))
        # Independent acceptance is not a controller tool call.
        self.state('independent_acceptance', controller_status=status)
        try:
            verdict = independent_acceptance(self)
            judge_status = 'passed' if verdict['success'] else 'failed'
        except Exception as exc:
            verdict = dict(success=False, acceptance={'error_type': type(exc).__name__, 'error': str(exc)},
                           tests_unchanged=None, source_modified=None, meaningful_source_change=None)
            judge_status = 'infrastructure_error'
        result = dict(status=status, tool_calls=self.steps, model_calls=self.calls,
                      total_tokens=self.total_tokens, elapsed_s=time.monotonic() - started,
                      controller_failure_category=category, judge_status=judge_status, **verdict)
        write_json(self.root / 'result.json', result)
        self.state('terminal', controller_status=status, judge_status=judge_status)
        return result


def passed(result):
    value = result.get('result', {})
    return result.get('ok') and value.get('returncode') == 0 and not value.get('timeout')
